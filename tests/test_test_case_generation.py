"""Test list generation in several requests (fake model, no Gemini calls)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dev.import_test_cases_xlsm import load_test_cases  # noqa: E402
from models.TestCase import TestCase  # noqa: E402
from models.llm_schemas import DetailCase, CaseKind  # noqa: E402
from services.json_generation import JsonGenerationError  # noqa: E402
from services.llm_types import LlmResult, TruncatedResponseError  # noqa: E402
from services.prompt_builder import InitiativeData  # noqa: E402
from services.requirements_extraction import extract_requirements  # noqa: E402
import services.test_case_generation as generation  # noqa: E402
from services.test_case_generation import (  # noqa: E402
    allocate_targets,
    check_standards,
    generate_test_list,
    plan_user_stories,
    ui_for_story,
)

INITIATIVE = InitiativeData(name="Gestione abbonamento", id="111", epic="onp-222", requirement_id="333")


def _requirement(source_id, title, criteria=1, confluence_id=None):
    return {
        "source": "CONFLUENCE",
        "source_id": source_id,
        "iniziativa_id": "111",
        "epic_id": "onp-222",
        "user_requirement_id": "333",
        "jira_id": None,
        "confluence_id": confluence_id,
        "title": title,
        "description": f"Descrizione di {title}",
        "acceptance_criteria": [f"criterio {i}" for i in range(criteria)],
        "business_rules": [],
        "systems": [],
        "platforms": ["APP"],
        "source_reference": None,
    }


REQUIREMENTS = {
    "source_files": [{"file_name": "ONP-1 Cambio piano.md"}, {"file_name": "ONP-2 Disattiva.md"}],
    "requirements": [
        _requirement("ONP-1 Cambio piano.md", "Selezione piano", criteria=3, confluence_id="CONF-9"),
        _requirement("ONP-2 Disattiva.md", "Disattivazione"),
        _requirement("ONP-1 Cambio piano.md", "Riepilogo piano"),
    ],
}


def _section(prompt: str, title: str):
    match = re.search(re.escape(title) + r"\n=+\n\n(.*)\n", prompt)
    return json.loads(match.group(1)) if match else None


def _steps(test_type: str, internal_ref: bool = False):
    steps = [
        ("Attività Preliminari e/o Precondizioni", "Utente con abbonamento attivo"),
        ("Stato Base", "Post-login"),
        ("Azione", "Tap sulla CTA 'Cambia piano'" + (" su S3" if internal_ref else "")),
        ("Verifica interna", "Verificare la schermata 'Riepilogo'"),
    ]
    if test_type == "Integrato":
        steps.append(("Verifica esterna", "azione_servizio_ver.esterna"))
    return [
        {
            "step_number": 10 + i,  # wrong on purpose: the code renumbers 1..n
            "step_type": kind,
            "step_name": f"Step {i}",
            "actions_and_data": action,
            "expected_result": "Risultato verificabile",
        }
        for i, (kind, action) in enumerate(steps)
    ]


class FakeModel:
    """Answers like Gemini would, based on the kind of prompt (case list or steps)."""

    def __init__(self, cases_per_requirement=1, test_type="Funzionale"):
        self.cases_per_requirement = cases_per_requirement
        self.test_type = test_type
        self.prompts: list[str] = []
        self.truncate_outline_once = False
        self.truncate_detail_over = None  # truncate detail requests with more cases than this
        self.bad_steps_times = 0  # first N detail answers have an internal reference
        self.skip_refs: set[str] = set()  # requirement refs left without cases (first time)
        self.explain_skipped = False  # the model says why it left them without cases
        # Answer of the global instructions pass (cases to add / remove).
        self.instruction_answer: dict | None = {"add": [], "remove": [], "notes": []}
        self.skip_always: set[str] = set()  # refs never covered, not even in the extra request
        self.granular_extra = 0  # new cases per requirement when asked to split the grouped ones
        self._granular_serial = 0

    def generate_json(self, prompt, *, files=(), schema=None, thinking_budget=None, on_status=None):
        self.prompts.append(prompt)
        if "PASSAGGIO ISTRUZIONI DI AGGIUNTA E RIMOZIONE" in prompt:
            if self.instruction_answer is None:
                raise RuntimeError("rete non disponibile")
            return LlmResult(json.dumps(self.instruction_answer))
        if "SGRANULATURA" in prompt:
            requirements = _section(prompt, "REQUISITI DELLA USER STORY")
            cases = []
            for r in requirements:
                for _ in range(self.granular_extra):
                    self._granular_serial += 1
                    cases.append(
                        {
                            "requirement_ref": r["ref"],
                            "test_case_title": f"{r['title']} sgranulato {self._granular_serial}",
                            "scenario_test_case": f"Scenario sgranulato {self._granular_serial}",
                            "test_type": self.test_type,
                            "covered_conditions": r["acceptance_criteria"],
                        }
                    )
            return LlmResult(json.dumps({"test_cases": cases, "not_covered": []}))
        if "FASE 1 di 2" in prompt:
            requirements = _section(prompt, "REQUISITI DELLA USER STORY")
            if self.truncate_outline_once and len(requirements) > 1:
                self.truncate_outline_once = False
                raise TruncatedResponseError(LlmResult("{", "MAX_TOKENS"))
            cases = [
                {
                    "requirement_ref": r["ref"],
                    "test_case_title": f"{r['title']} caso {n}",
                    "scenario_test_case": f"Scenario {r['title']} {n}",
                    "test_type": self.test_type,
                    "covered_conditions": r["acceptance_criteria"],
                }
                for r in requirements
                if r["ref"] not in self.skip_refs | self.skip_always
                for n in range(1, self.cases_per_requirement + 1)
            ]
            not_covered = [
                {"requirement_ref": ref, "reason": "Descrizione troppo generica", "suggestion": "Aggiungere i criteri"}
                for ref in sorted(self.skip_refs | self.skip_always)
                if self.explain_skipped
            ]
            self.skip_refs = set()
            return LlmResult(json.dumps({"test_cases": cases, "not_covered": not_covered}))

        cases = _section(prompt, "CASI DA DETTAGLIARE")
        if self.truncate_detail_over is not None and len(cases) > self.truncate_detail_over:
            raise TruncatedResponseError(LlmResult("{", "MAX_TOKENS"))
        bad = self.bad_steps_times > 0
        self.bad_steps_times -= 1
        return LlmResult(
            json.dumps(
                {
                    "test_cases": [
                        {
                            "case_ref": c["case_ref"],
                            "description_notes": f"Scopo di {c['test_case_title']}",
                            "steps": _steps(c["test_type"], internal_ref=bad),
                        }
                        for c in cases
                    ]
                }
            )
        )

    def kinds(self):
        return [
            "istruzioni" if "PASSAGGIO ISTRUZIONI" in p
            else "sgranulatura" if "SGRANULATURA" in p
            else "elenco" if "FASE 1 di 2" in p
            else "step"
            for p in self.prompts
        ]


def _generate(tmp_path, model, requirements=REQUIREMENTS, ui=None, target=None):
    return generate_test_list(
        requirements,
        ui,
        INITIATIVE,
        model,
        target,
        json_file=tmp_path / "test_cases.json",
        prompt_dir=tmp_path / "prompts",
        raw_dir=tmp_path / "raw",
        partial_file=tmp_path / "partial.json",
    )


# ------------------------------------------------------------------ piano


def test_requirements_are_grouped_by_user_story_in_order():
    stories = plan_user_stories(REQUIREMENTS)
    assert [s.label for s in stories] == ["ONP-1 Cambio piano", "ONP-2 Disattiva"]
    assert [len(s.requirements) for s in stories] == [2, 1]
    assert [r["ref"] for r in stories[0].payload()] == ["R1", "R2"]
    assert "iniziativa_id" not in stories[0].payload()[0]  # the model does not need them


def test_desired_number_is_split_by_complexity_and_without_it_nobody_has_a_target():
    stories = plan_user_stories(REQUIREMENTS)
    allocate_targets(stories, 10)
    assert sum(s.target for s in stories) == 10
    assert stories[0].target > stories[1].target >= 1
    allocate_targets(stories, None)
    assert [s.target for s in stories] == [None, None]


def test_ui_screens_are_filtered_by_user_story_and_compacted():
    ui = {
        "screens": [
            {"screen_id": "S1", "name": "Piani", "state": "default",
             "requirement_source_ids": ["ONP-1 Cambio piano.md"], "source_file": "05.pdf", "page": 2,
             "elements": [{"label": "Continua", "notes": None}],
             "navigation": [{"trigger_label": "Continua", "target_screen_id": "S2"},
                            {"trigger_label": "Esci", "target_screen_id": "S9"}]},
            {"screen_id": "S2", "name": "Riepilogo", "state": "errore", "requirement_source_ids": []},
            {"screen_id": "S3", "name": "Disattiva", "requirement_source_ids": ["ONP-2 Disattiva"]},
            {"screen_id": "S9", "name": "Home", "requirement_source_ids": []},
        ],
        "flows": [{"name": "Cambio", "screen_ids": ["S1", "S2"],
                   "requirement_source_ids": ["onp-1 cambio piano"], "description": "x"}],
    }
    first = ui_for_story(ui, "ONP-1 Cambio piano.md")
    assert [s["name"] for s in first["screens"]] == ["Piani", "Riepilogo"]  # S2 through the flow
    assert first["screens"][0] == {
        "name": "Piani",
        "state": "default",
        "elements": [{"label": "Continua"}],
        "navigation": [
            {"trigger_label": "Continua", "target_screen": "Riepilogo (errore)"},
            {"trigger_label": "Esci", "target_screen": "Home"},  # screen outside the story
        ],
    }
    assert first["flows"] == [{"name": "Cambio", "screens": ["Piani", "Riepilogo (errore)"], "description": "x"}]
    assert not re.search(r"\bS\d+\b", json.dumps(first))  # no screen id reaches the model
    assert [s["name"] for s in ui_for_story(ui, "ONP-2 Disattiva.md")["screens"]] == ["Disattiva"]
    assert ui_for_story(ui, "ONP-9 Altro.md") is None
    assert ui_for_story(None, "ONP-1 Cambio piano.md") is None


# ------------------------------------------------------------------ generazione


def test_full_run_fills_traceability_from_the_requirement(tmp_path):
    model = FakeModel(test_type="Funzionale")
    report = _generate(tmp_path, model)
    cases = report.data["test_cases"]
    assert len(cases) == 3
    assert model.kinds() == ["elenco", "step", "elenco", "step"]
    first = cases[0]
    assert first["initiative_id"] == "111"
    assert first["user_requirement_id"] == "333"
    assert first["epic_id"] == "onp-222"
    assert first["macro_area"] == "Gestione abbonamento"
    assert first["requirement_use_case"] == "ONP-1 Cambio piano"
    assert first["id3"] == "CONF-9"
    assert cases[1]["id3"] == ""
    assert first["scenario_functionality"] == "Scenario"
    assert first["estimated_duration"] == "00:20"
    assert first["level"] == ""
    assert first["test_case_macro_funzionalita"] == "Selezione piano"
    assert first["description_notes"] == "Scopo di Selezione piano caso 1"
    assert [s["step_number"] for s in first["steps"]] == [1, 2, 3, 4]
    assert report.warnings == []


def test_result_is_accepted_by_the_excel_export_loader(tmp_path):
    _generate(tmp_path, FakeModel(test_type="Integrato"))
    loaded = load_test_cases(tmp_path / "test_cases.json")
    assert len(loaded) == 3
    assert all(isinstance(c, TestCase) for c in loaded)
    assert loaded[0].steps[-1].step_type.value == "Verifica esterna"


def test_partial_file_and_debug_files_are_written(tmp_path):
    _generate(tmp_path, FakeModel())
    assert len(json.loads((tmp_path / "partial.json").read_text(encoding="utf-8"))["test_cases"]) == 3
    assert len(list((tmp_path / "prompts").glob("*.md"))) == 4
    assert len(list((tmp_path / "raw").glob("*.json"))) == 4


def test_step_prompts_name_requirements_by_title_not_by_ref(tmp_path):
    model = FakeModel()
    _generate(tmp_path, model)
    detail = next(p for p in model.prompts if "FASE 2 di 2" in p)
    cases = _section(detail, "CASI DA DETTAGLIARE")
    assert cases[0]["requirement_title"] == "Selezione piano"
    assert "requirement_ref" not in cases[0]
    assert all("ref" not in r for r in _section(detail, "REQUISITI DELLA USER STORY"))


def test_steps_are_requested_in_batches(tmp_path):
    model = FakeModel(cases_per_requirement=6)  # 12 cases for the first user story
    report = _generate(tmp_path, model)
    assert len(report.data["test_cases"]) == 18
    sizes = [len(_section(p, "CASI DA DETTAGLIARE")) for p in model.prompts if "FASE 2 di 2" in p]
    assert sizes == [5, 5, 2, 5, 1]


def test_truncated_step_answers_are_split_until_they_fit(tmp_path):
    model = FakeModel(cases_per_requirement=3)
    model.truncate_detail_over = 2
    report = _generate(tmp_path, model)
    assert len(report.data["test_cases"]) == 9
    assert all(c["steps"] for c in report.data["test_cases"])


def test_truncated_case_list_is_split_by_requirement(tmp_path):
    model = FakeModel()
    model.truncate_outline_once = True
    report = _generate(tmp_path, model)
    assert len(report.data["test_cases"]) == 3
    assert model.kinds()[:3] == ["elenco", "elenco", "elenco"]


def test_non_compliant_cases_are_regenerated_with_the_errors(tmp_path):
    model = FakeModel()
    model.bad_steps_times = 1  # the first answer mentions "S3"
    report = _generate(tmp_path, model)
    fixes = [p for p in model.prompts if "CORREZIONI RICHIESTE" in p]
    assert fixes and "riferimento interno ('S3')" in fixes[0]
    assert report.warnings == []
    assert "S3" not in json.dumps(report.data)


def test_cases_still_wrong_after_the_retries_are_kept_with_a_warning(tmp_path):
    model = FakeModel()
    model.bad_steps_times = 100
    report = _generate(tmp_path, model)
    assert len(report.data["test_cases"]) == 3
    assert len(report.warnings) == 3
    assert "riferimento interno" in report.warnings[0]


def test_uncovered_requirements_get_their_own_case_list(tmp_path):
    model = FakeModel()
    model.skip_refs = {"R2"}  # the first case list forgets the second requirement
    report = _generate(tmp_path, model)
    assert len(report.data["test_cases"]) == 3
    follow_up = model.prompts[1]
    assert "FASE 1 di 2" in follow_up
    assert [r["ref"] for r in _section(follow_up, "REQUISITI DELLA USER STORY")] == ["R2"]
    assert "- Selezione piano caso 1" in follow_up  # no duplicates of what exists


def test_desired_number_passes_the_story_target_to_the_case_list(tmp_path):
    model = FakeModel()
    _generate(tmp_path, model, target=5)
    outline_prompts = [p for p in model.prompts if "NUMERO_CASI_TEST:" in p]
    targets = [int(re.search(r"NUMERO_CASI_TEST: (\d+)", p).group(1)) for p in outline_prompts]
    assert sum(targets) == 5


def test_only_the_story_screens_reach_its_prompts(tmp_path):
    ui = {
        "screens": [
            {"screen_id": "S1", "name": "Piani", "requirement_source_ids": ["ONP-1 Cambio piano.md"]},
            {"screen_id": "S9", "name": "Disattiva", "requirement_source_ids": ["ONP-2 Disattiva.md"]},
        ]
    }
    model = FakeModel()
    _generate(tmp_path, model, ui=ui)
    first_story = model.prompts[0]
    assert '"name":"Piani"' in first_story and '"name":"Disattiva"' not in first_story
    assert "USO DELLA SPECIFICA UI" in first_story


def test_wrong_case_refs_are_asked_again(tmp_path):
    model = FakeModel()
    original = model.generate_json
    answers = {"n": 0}

    def flaky(prompt, **kwargs):
        result = original(prompt, **kwargs)
        if "FASE 2 di 2" in prompt and answers["n"] == 0:
            answers["n"] += 1
            return LlmResult(json.dumps({"test_cases": []}))
        return result

    model.generate_json = flaky
    report = _generate(tmp_path, model)
    assert len(report.data["test_cases"]) == 3


def test_several_requirement_refs_keep_the_first_valid_one(tmp_path):
    model = FakeModel()
    original = model.generate_json

    def multi_ref(prompt, **kwargs):
        result = original(prompt, **kwargs)
        if "FASE 1 di 2" in prompt:
            data = json.loads(result.text)
            for case in data["test_cases"]:
                case["requirement_ref"] = f"R9, {case['requirement_ref']} e R1"  # R9 does not exist
            return LlmResult(json.dumps(data))
        return result

    model.generate_json = multi_ref
    report = _generate(tmp_path, model)
    titles = [c["test_case_macro_funzionalita"] for c in report.data["test_cases"]]
    assert titles == ["Selezione piano", "Riepilogo piano", "Disattivazione"]


def test_a_failing_user_story_does_not_stop_the_others(tmp_path):
    model = FakeModel()
    original = model.generate_json

    def broken_second_story(prompt, **kwargs):
        if "Descrizione di Disattivazione" in prompt:  # data of the second user story only
            return LlmResult("not json")
        return original(prompt, **kwargs)

    model.generate_json = broken_second_story
    report = _generate(tmp_path, model)
    assert len(report.data["test_cases"]) == 2  # first user story only
    assert report.failed_stories == ["ONP-2 Disattiva"]
    assert report.warnings[0].startswith("USER STORY NON GENERATA: ONP-2 Disattiva")
    assert len(json.loads((tmp_path / "test_cases.json").read_text(encoding="utf-8"))["test_cases"]) == 2


def test_no_requirements_is_an_error(tmp_path):
    with pytest.raises(JsonGenerationError):
        _generate(tmp_path, FakeModel(), requirements={"requirements": []})


# ------------------------------------------------------------------ standard


def _case(steps, notes="Scopo"):
    return DetailCase.model_validate({"case_ref": "C1", "description_notes": notes, "steps": steps})


def test_compliant_case_has_no_issues():
    assert check_standards(_case(_steps("Funzionale")), CaseKind.FUNZIONALE) == []
    assert check_standards(_case(_steps("Integrato")), CaseKind.INTEGRATO) == []


def test_external_check_must_match_the_test_type():
    assert any("Integrato" in i for i in check_standards(_case(_steps("Funzionale")), CaseKind.INTEGRATO))
    assert any("Funzionale" in i for i in check_standards(_case(_steps("Integrato")), CaseKind.FUNZIONALE))


def test_order_and_required_step_types():
    steps = _steps("Funzionale")
    issues = check_standards(_case([steps[1], steps[0], steps[2]]), CaseKind.FUNZIONALE)
    assert any("primo step" in i for i in issues)
    assert any("Verifica interna" in i for i in issues)
    double_base = [steps[0], steps[1], steps[1], steps[2], steps[3]]
    assert any("esattamente uno" in i for i in check_standards(_case(double_base), CaseKind.FUNZIONALE))


def test_empty_fields_and_internal_refs_are_reported():
    steps = _steps("Funzionale")
    steps[2]["expected_result"] = " "
    steps[3]["actions_and_data"] = "Verificare la schermata P2-S14"
    issues = check_standards(_case(steps, notes=""), CaseKind.FUNZIONALE)
    assert "description_notes è vuoto." in issues
    assert "step 3: expected_result è vuoto." in issues
    assert any("P2-S14" in i for i in issues)
    assert check_standards(_case([]), CaseKind.FUNZIONALE) == ["il caso non ha step."]
    notes = check_standards(_case(_steps("Funzionale"), notes="Come da requisito R1."), CaseKind.FUNZIONALE)
    assert any("description_notes" in i and "'R1'" in i for i in notes)


# ------------------------------------------------------------------ requisiti


class FakeRequirementsModel:
    def __init__(self, truncate_over=None):
        self.truncate_over = truncate_over
        self.prompts = []

    def generate_json(self, prompt, *, files=(), schema=None, thinking_budget=None, on_status=None):
        self.prompts.append(prompt)
        names = re.findall(r"# FILE: (.+)", prompt)
        if self.truncate_over is not None and len(names) > self.truncate_over:
            raise TruncatedResponseError(LlmResult("{", "MAX_TOKENS"))
        return LlmResult(
            json.dumps(
                {
                    "source_files": [{"file_name": n} for n in names],
                    "requirements": [_requirement(n, f"Req {n}") for n in names],
                }
            )
        )


def _documents(*names):
    return [f"\n# FILE: {n}\n\ntesto\n\n# FINE FILE: {n}\n" for n in names]


def test_requirements_in_one_request(tmp_path):
    model = FakeRequirementsModel()
    result = extract_requirements(
        _documents("a.md", "b.md"), INITIATIVE, model,
        raw_file=tmp_path / "raw.txt", json_file=tmp_path / "req.json", prompt_file=None,
    )
    assert len(model.prompts) == 1
    assert len(result.data["requirements"]) == 2


def test_truncated_requirements_are_split_by_documents(tmp_path):
    model = FakeRequirementsModel(truncate_over=1)
    result = extract_requirements(
        _documents("a.md", "b.md", "c.md"), INITIATIVE, model,
        raw_file=tmp_path / "raw.txt", json_file=tmp_path / "req.json", prompt_file=None,
    )
    assert result.parts == 3
    assert [f["file_name"] for f in result.data["source_files"]] == ["a.md", "b.md", "c.md"]
    assert len(result.data["requirements"]) == 3
    assert json.loads((tmp_path / "req.json").read_text(encoding="utf-8")) == result.data


def test_module_constants_keep_answers_far_from_the_limit():
    # 5 cases x 25 steps x ~110 tokens + reasoning budget must stay under 65,535 tokens.
    assert generation.DETAIL_BATCH_SIZE * 25 * 110 + generation.DETAIL_THINKING_BUDGET < 65535 / 2


# ------------------------------------------------------- solo titoli (senza step)


def test_titles_only_stops_at_the_case_list_without_steps_or_description(tmp_path):
    model = FakeModel(test_type="Funzionale")
    report = generate_test_list(
        REQUIREMENTS, None, INITIATIVE, model, None, titles_only=True,
        json_file=tmp_path / "test_cases.json", prompt_dir=tmp_path / "prompts",
        raw_dir=tmp_path / "raw", partial_file=tmp_path / "partial.json",
    )
    cases = report.data["test_cases"]
    assert len(cases) == 3
    assert model.kinds() == ["elenco", "elenco"]  # one case list per user story, no step request
    assert report.calls == 2
    for case in cases:
        assert case["steps"] == [] and case["description_notes"] is None
        assert case["test_case_title"] and case["scenario_test_case"]
    first = cases[0]  # the traceability is still filled from the requirement
    assert first["initiative_id"] == "111" and first["epic_id"] == "onp-222"
    assert first["requirement_use_case"] == "ONP-1 Cambio piano" and first["id3"] == "CONF-9"
    # what the Excel export reads is valid without steps
    exported = load_test_cases(tmp_path / "test_cases.json")
    assert all(isinstance(c, TestCase) and c.steps == [] for c in exported)


def test_titles_only_keeps_the_user_instructions_in_the_case_list_prompt(tmp_path):
    model = FakeModel()
    generate_test_list(
        REQUIREMENTS, None, INITIATIVE, model, None, titles_only=True,
        instructions="Dai priorità ai casi negativi", json_file=tmp_path / "t.json",
        prompt_dir=tmp_path / "p", raw_dir=tmp_path / "r", partial_file=tmp_path / "x.json",
    )
    assert all("Dai priorità ai casi negativi" in p for p in model.prompts)


def _dummy(title):
    return {"requirement_ref": "", "test_case_title": title, "scenario_test_case": f"Scenario {title}",
            "test_type": "Funzionale", "covered_conditions": ["richiesto dall'utente"]}


def _with_instructions(tmp_path, model, instructions, titles_only=False):
    return generate_test_list(
        REQUIREMENTS, None, INITIATIVE, model, None, titles_only=titles_only,
        instructions=instructions, json_file=tmp_path / "t.json",
        prompt_dir=tmp_path / "p", raw_dir=tmp_path / "r", partial_file=tmp_path / "x.json",
    )


def test_no_instructions_means_no_instructions_request(tmp_path):
    model = FakeModel()
    report = _generate(tmp_path, model)
    assert "istruzioni" not in model.kinds() and report.instruction_actions == {}


def test_instructions_add_cases_without_a_requirement_and_with_steps(tmp_path):
    model = FakeModel()
    model.instruction_answer = {
        "add": [_dummy("Dummy argomento Y 1"), _dummy("Dummy argomento Y 2")],
        "remove": [],
        "notes": ["Aggiunti 2 casi dummy"],
    }
    report = _with_instructions(tmp_path, model, "Aggiungi 2 casi dummy sull'argomento Y")
    cases = report.data["test_cases"]
    dummy = [c for c in cases if c.get("origin") == "instructions"]
    assert [c["test_case_title"] for c in dummy] == ["Dummy argomento Y 1", "Dummy argomento Y 2"]
    assert all(c["steps"] for c in dummy)  # they go through the steps phase like the others
    assert dummy[0]["requirement_use_case"] == "Istruzioni utente"
    assert dummy[0]["initiative_id"] == cases[0]["initiative_id"]
    assert len(cases) == 3 + 2  # the three requirement cases are untouched
    assert report.instruction_actions["added"] == ["Dummy argomento Y 1", "Dummy argomento Y 2"]
    assert report.instruction_actions["notes"] == ["Aggiunti 2 casi dummy"]
    assert model.kinds().count("istruzioni") == 1  # once for the whole test list, not per story


def test_instructions_can_remove_cases_by_reference(tmp_path):
    model = FakeModel()
    model.instruction_answer = {
        "add": [],
        "remove": [{"case_ref": "T1", "reason": "Togli il primo"}, {"case_ref": "T99", "reason": "inesistente"}],
        "notes": [],
    }
    report = _with_instructions(tmp_path, model, "Togli il primo caso")
    assert len(report.data["test_cases"]) == 2
    assert [r["reason"] for r in report.instruction_actions["removed"]] == ["Togli il primo"]


def test_an_added_case_with_a_title_already_in_the_list_is_not_written_again(tmp_path):
    model = FakeModel()
    model.instruction_answer = {"add": [_dummy("Selezione piano caso 1")], "remove": [], "notes": []}
    report = _with_instructions(tmp_path, model, "Aggiungi un caso")
    assert len(report.data["test_cases"]) == 3 and report.instruction_actions["added"] == []


def test_instruction_cases_with_titles_only_have_no_steps(tmp_path):
    model = FakeModel()
    model.instruction_answer = {"add": [_dummy("Dummy 1")], "remove": [], "notes": []}
    report = _with_instructions(tmp_path, model, "Aggiungi un caso dummy", titles_only=True)
    assert "step" not in model.kinds()
    assert report.data["test_cases"][-1]["origin"] == "instructions"
    assert report.data["test_cases"][-1]["steps"] == []


def test_a_failing_instructions_request_does_not_lose_the_generated_list(tmp_path):
    model = FakeModel()
    model.instruction_answer = None
    report = _with_instructions(tmp_path, model, "Aggiungi 5 casi dummy")
    assert len(report.data["test_cases"]) == 3
    assert any("Istruzioni di aggiunta o rimozione dei casi non applicate" in w for w in report.warnings)


def test_default_run_is_unchanged_by_the_titles_only_option(tmp_path):
    model = FakeModel()
    report = _generate(tmp_path, model)
    assert "step" in model.kinds() and report.data["test_cases"][0]["steps"]


# ------------------------------------------- verifiche delle schermate (UI)

SCREEN_UI = {
    "screens": [
        {"screen_id": "S1", "name": "Riepilogo", "state": "default",
         "requirement_source_ids": ["ONP-1 Cambio piano.md"],
         "elements": [{"label": "Continua"}], "navigation": []},
        {"screen_id": "S2", "name": "Operazione non riuscita", "state": "blocco FM1",
         "requirement_source_ids": ["ONP-1 Cambio piano.md"], "elements": [{"label": "Torna alla Home"}]},
        {"screen_id": "S3", "name": "Operazione non riuscita", "state": "blocco AAX",
         "requirement_source_ids": ["ONP-1 Cambio piano.md"], "elements": [{"label": "Chiudi"}]},
        {"screen_id": "S4", "name": "Operazione eseguita!", "state": "default",
         "requirement_source_ids": ["ONP-1 Cambio piano.md"], "elements": []},
    ],
    "flows": [],
}


class ScreenModel(FakeModel):
    """FakeModel that also answers the screen checks (one check per received screen ref)."""

    def __init__(self, *args, skip=(), bad_refs=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.skip = set(skip)
        self.bad_refs = bad_refs

    def generate_json(self, prompt, **kwargs):
        if "VERIFICA DELLE SCHERMATE" not in prompt:
            return super().generate_json(prompt, **kwargs)
        self.prompts.append(prompt)
        screens = _section(prompt, "SCHERMATE DA VERIFICARE")
        checks = []
        for screen in screens:
            if screen["ref"] in self.skip:
                continue
            name, state = screen["name"], screen.get("state")
            if "non riuscita" in name:
                title = f"Verifica Error Page {name} ({state})"
            elif "eseguita" in name:
                title = f"Verifica Thank You Page {name}"
            else:
                title = f"Verifica schermata {name}"
            checks.append(
                {"screen_ref": "U99" if self.bad_refs else screen["ref"], "test_case_title": title,
                 "scenario_test_case": f"Verifica degli elementi di {name}",
                 "covered_conditions": [e["label"] for e in screen.get("elements", [])] or ["titolo"]}
            )
        return LlmResult(json.dumps({"checks": checks}))

    def kinds(self):
        return [
            "schermate" if "VERIFICA DELLE SCHERMATE" in p else "elenco" if "FASE 1 di 2" in p else "step"
            for p in self.prompts
        ]


def _screens_run(tmp_path, model, ui=SCREEN_UI, titles_only=False, screen_checks=True, requirements=REQUIREMENTS):
    return generate_test_list(
        requirements, ui, INITIATIVE, model, None, titles_only=titles_only,
        screen_checks=screen_checks, json_file=tmp_path / "t.json", prompt_dir=tmp_path / "p",
        raw_dir=tmp_path / "r", partial_file=tmp_path / "x.json",
    )


def test_screen_checks_add_one_case_per_screen_variant_linked_to_the_document(tmp_path):
    model = ScreenModel()
    report = _screens_run(tmp_path, model)
    cases = report.data["test_cases"]
    screens = [c for c in cases if c.get("origin") == "screen"]
    assert [c["test_case_title"] for c in screens] == [
        "Verifica schermata Riepilogo",
        "Verifica Error Page Operazione non riuscita (blocco FM1)",
        "Verifica Error Page Operazione non riuscita (blocco AAX)",  # one case per variant
        "Verifica Thank You Page Operazione eseguita!",
    ]
    assert "schermate" in model.kinds()
    first = screens[0]
    assert first["requirement_use_case"] == "ONP-1 Cambio piano"  # linked to the document
    assert first["test_case_macro_funzionalita"] is None and first["id3"] == ""
    assert first["initiative_id"] == "111" and first["epic_id"] == "onp-222"
    assert first["test_type"] == "Funzionale" and first["steps"]  # the steps are generated as usual
    assert screens[1]["screen"] == "Operazione non riuscita (blocco FM1)"
    # the cases on the requirements are exactly the ones a run without the option makes
    plain = _screens_run(tmp_path, ScreenModel(), screen_checks=False)
    requirement_cases = [c["test_case_title"] for c in cases if c.get("origin") != "screen"]
    assert requirement_cases == [c["test_case_title"] for c in plain.data["test_cases"]]
    assert len(cases) == len(requirement_cases) + 4


def test_a_screen_the_model_skips_gets_a_second_try_and_then_a_warning(tmp_path):
    class SkipsOnce(ScreenModel):
        calls = 0

        def generate_json(self, prompt, **kwargs):
            if "VERIFICA DELLE SCHERMATE" in prompt:
                SkipsOnce.calls += 1
                self.skip = {"U3"} if SkipsOnce.calls == 1 else set()  # answers it the second time
            return super().generate_json(prompt, **kwargs)

    report = _screens_run(tmp_path, SkipsOnce())
    titles = [c["test_case_title"] for c in report.data["test_cases"] if c.get("origin") == "screen"]
    assert len(titles) == 4 and any("AAX" in t for t in titles)  # one per variant, none lost
    assert report.warnings == []

    stubborn = _screens_run(tmp_path, ScreenModel(skip={"U3"}))  # never answers U3
    titles = [c["test_case_title"] for c in stubborn.data["test_cases"] if c.get("origin") == "screen"]
    assert len(titles) == 3
    assert any("nessuna verifica per le schermate Operazione non riuscita (blocco AAX)" in w for w in stubborn.warnings)


def test_the_screen_prompt_gets_the_known_titles_and_the_naming_standard(tmp_path):
    model = ScreenModel()
    _screens_run(tmp_path, model)
    prompt = next(p for p in model.prompts if "VERIFICA DELLE SCHERMATE" in p)
    assert "Verifica Error Page" in prompt and "Verifica Thank You Page" in prompt
    known = prompt.split("CASI GIÀ INDIVIDUATI", 1)[1]
    assert "- Selezione piano caso 1" in known  # titles of the cases already made, to avoid duplicates


def test_a_failing_screen_request_does_not_lose_the_requirement_cases(tmp_path):
    report = _screens_run(tmp_path, ScreenModel(bad_refs=True))
    assert not any(c.get("origin") == "screen" for c in report.data["test_cases"])
    assert len(report.data["test_cases"]) == 3
    assert any("verifiche delle schermate non generate" in w for w in report.warnings)


def test_no_screen_request_without_ui_or_without_the_option(tmp_path):
    for kwargs in ({"ui": None}, {"screen_checks": False}):
        model = ScreenModel()
        report = _screens_run(tmp_path, model, **kwargs)
        assert "schermate" not in model.kinds()
        assert not any(c.get("origin") == "screen" for c in report.data["test_cases"])


def test_screen_checks_work_with_titles_only(tmp_path):
    model = ScreenModel()
    report = _screens_run(tmp_path, model, titles_only=True)
    cases = report.data["test_cases"]
    assert "step" not in model.kinds()
    assert sum(c.get("origin") == "screen" for c in cases) == 4
    assert all(c["steps"] == [] and c["description_notes"] is None for c in cases)
    assert all(isinstance(c, TestCase) for c in load_test_cases(tmp_path / "t.json"))


# --------------------------------- casi univoci e copertura garantita in modalità Preciso

SHARED_UI = {
    "screens": [
        {"screen_id": "S1", "name": "Riepilogo", "state": "default",
         "requirement_source_ids": ["ONP-1 Cambio piano.md", "ONP-2 Disattiva.md"],
         "elements": [{"label": "Continua"}]},
        {"screen_id": "S2", "name": "Operazione non riuscita", "state": "blocco FM1",
         "requirement_source_ids": ["ONP-1 Cambio piano.md", "ONP-2 Disattiva.md"],
         "elements": [{"label": "Torna alla Home"}]},
        {"screen_id": "S3", "name": "Operazione eseguita!", "state": "default",
         "requirement_source_ids": ["ONP-2 Disattiva.md"], "elements": []},
    ],
    "flows": [],
}


def test_a_screen_linked_to_several_documents_is_checked_only_once(tmp_path):
    model = ScreenModel()
    report = _screens_run(tmp_path, model, ui=SHARED_UI)
    screens = [c for c in report.data["test_cases"] if c.get("origin") == "screen"]
    titles = [c["test_case_title"] for c in screens]
    assert len(titles) == 3 and len(set(titles)) == 3  # not 5: S1 and S2 are not rewritten
    by_document = {}
    for case in screens:
        by_document.setdefault(case["requirement_use_case"], []).append(case["screen"])
    assert by_document == {
        "ONP-1 Cambio piano": ["Riepilogo", "Operazione non riuscita (blocco FM1)"],
        "ONP-2 Disattiva": ["Operazione eseguita!"],  # only the screen the first document did not have
    }
    asked = [_section(p, "SCHERMATE DA VERIFICARE") for p in model.prompts if "VERIFICA DELLE SCHERMATE" in p]
    assert [len(a) for a in asked] == [2, 1]


def test_a_case_with_the_same_title_is_not_written_again_for_another_document(tmp_path):
    class SameTitle(FakeModel):
        def generate_json(self, prompt, **kwargs):
            result = super().generate_json(prompt, **kwargs)
            if "FASE 1 di 2" not in prompt:
                return result
            data = json.loads(result.text)
            data["test_cases"][0]["test_case_title"] = "Verifica Comune: Annulla!"  # same in every story
            return LlmResult(json.dumps(data))

    report = _generate(tmp_path, SameTitle())
    titles = [generation.normalize_title(c["test_case_title"]) for c in report.data["test_cases"]]
    assert len(titles) == len(set(titles))
    assert titles.count("verifica comune annulla") == 1
    assert any("1 casi con titolo identico" in w for w in report.warnings)


def test_every_requirement_is_covered_with_a_desired_number(tmp_path):
    model = FakeModel(cases_per_requirement=2)
    model.skip_refs = {"R2"}  # the first answer leaves "Riepilogo piano" without cases
    report = _generate(tmp_path, model, target=12)
    covered = {c["test_case_macro_funzionalita"] for c in report.data["test_cases"]}
    assert {"Selezione piano", "Riepilogo piano", "Disattivazione"} <= covered
    assert not any("nessun caso di test" in w for w in report.warnings)
    assert model.kinds().count("elenco") == 3  # one extra request, only for the uncovered requirement
    assert "REQUISITI DELLA USER STORY" in model.prompts[1]


def test_a_requirement_the_model_never_covers_goes_in_the_uncovered_report(tmp_path):
    model = FakeModel(cases_per_requirement=1)
    model.skip_always = {"R2"}
    report = _generate(tmp_path, model, target=2)
    assert model.kinds().count("elenco") == 3  # the extra request was made and did not help
    assert [u["requirement"] for u in report.uncovered] == ["Riepilogo piano"]
    item = report.uncovered[0]
    assert item["category"] == "requisito_non_coperto"
    assert item["requirement_source"] and item["reason"] and item["suggestion"]


def test_the_reason_given_by_the_model_goes_in_the_uncovered_report(tmp_path):
    model = FakeModel(cases_per_requirement=1)
    model.skip_always = {"R2"}
    model.explain_skipped = True
    report = _generate(tmp_path, model, target=2)
    assert [(u["requirement"], u["reason"], u["suggestion"]) for u in report.uncovered] == [
        ("Riepilogo piano", "Descrizione troppo generica", "Aggiungere i criteri")
    ]


def test_without_a_number_the_uncovered_requirement_still_gets_the_extra_request(tmp_path):
    model = FakeModel(cases_per_requirement=1)
    model.skip_refs = {"R2"}
    report = _generate(tmp_path, model)
    assert report.uncovered == []
    assert model.kinds().count("elenco") == 3


def test_the_desired_number_never_cuts_cases_needed_for_the_coverage(tmp_path):
    model = FakeModel(cases_per_requirement=2)
    report = _generate(tmp_path, model, target=2)  # 3 requirements, 2 cases wanted
    assert len(report.data["test_cases"]) == 6  # nothing is cut: the coverage comes first
    assert report.uncovered == []


def test_normalize_title_ignores_case_accents_and_punctuation():
    assert generation.normalize_title("Verifica  Error-Page: Più dettagli!") == "verifica error page piu dettagli"


def test_application_module_of_the_initiative_goes_in_every_test_case(tmp_path):
    initiative = InitiativeData(name="Gestione abbonamento", id="111", application_module="Pagamenti")
    report = generate_test_list(
        REQUIREMENTS, None, initiative, FakeModel(), None, json_file=tmp_path / "t.json",
        prompt_dir=tmp_path / "p", raw_dir=tmp_path / "r", partial_file=tmp_path / "x.json",
    )
    assert {c["application_module"] for c in report.data["test_cases"]} == {"Pagamenti"}


def test_without_application_module_the_field_stays_empty(tmp_path):
    report = _generate(tmp_path, FakeModel())
    assert {c["application_module"] for c in report.data["test_cases"]} == {None}


# ------------------------------------------------------------------ sgranulatura


def test_cases_are_split_to_get_closer_to_the_desired_number(tmp_path):
    model = FakeModel(cases_per_requirement=1)
    model.granular_extra = 5
    report = _generate(tmp_path, model, target=12)
    assert len(report.data["test_cases"]) == 12
    assert report.granulated == 9
    assert "sgranulatura" in model.kinds()
    prompt = next(p for p in model.prompts if "SGRANULATURA" in p)
    assert "CASI GIÀ INDIVIDUATI IN QUESTA USER STORY" in prompt and "NUMERO_CASI_MANCANTI:" in prompt


def test_splitting_stops_when_the_model_finds_nothing_new(tmp_path):
    model = FakeModel(cases_per_requirement=1)  # the split answers repeat no new case
    report = _generate(tmp_path, model, target=12)
    assert len(report.data["test_cases"]) == 3  # coverage only: no invented cases
    assert report.granulated == 0
    assert model.kinds().count("sgranulatura") == 2  # one round per user story, then it stops


def test_without_a_desired_number_nothing_is_split(tmp_path):
    model = FakeModel(cases_per_requirement=1)
    model.granular_extra = 5
    report = _generate(tmp_path, model, target=None)
    assert "sgranulatura" not in model.kinds()
    assert report.granulated == 0
