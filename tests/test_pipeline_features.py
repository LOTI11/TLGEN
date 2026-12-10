"""Retry that resumes, stages that apply, token usage and extraction per document."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import frontend.actions as actions  # noqa: E402
from frontend.components.progress_step import _pipeline_bar, _usage_text  # noqa: E402
from frontend.config import PIPELINE_STAGES, STEPS  # noqa: E402
from frontend.state import STAGE_DONE, AppState, reset_pipeline, visible_stages  # noqa: E402
from models.llm_schemas import RequirementsResponse  # noqa: E402
from services.json_generation import JsonGenerationError  # noqa: E402
from services.llm_types import LlmResult  # noqa: E402
from services.prompt_builder import InitiativeData  # noqa: E402
from services.requirements_extraction import extract_requirements  # noqa: E402

APP = str(ROOT / "app.py")
STATE_KEY = "tlgen"

_ALL_WORKERS = (
    "_work_prepare_inputs",
    "_work_write_prompt1",
    "_work_generate_requirements",
    "_work_consolidate",
    "_work_analyze_ui",
    "_work_plan_test_cases",
    "_work_generate_test_cases",
    "_work_boost",
    "_work_export",
)


def _state(docs: int = 2, ui: bool = False, boost: bool = False) -> AppState:
    state = AppState()
    for n in range(docs):
        state.uploaded_documents[f"doc{n}.md"] = f"# Documento {n}".encode()
    if ui:
        state.uploaded_ui["home.png"] = b"png"
    state.test_boost = boost
    state.initiative.update(name="Iniziativa", id="INI-1", epic="EPIC-1", requirement_id="UR-1")
    state.test_count = 10
    return state


@pytest.fixture
def workers(monkeypatch):
    """Stub every stage: records the calls; the test_cases stage can be made to fail."""
    calls: list[str] = []
    behaviour = {"fail_test_cases": False}

    def make(name: str):
        def run(state, report=None):
            calls.append(name)
            if name == "_work_prepare_inputs":
                state.requirements_text = "text"
                state.source_texts = ["a", "b"]
                state.report_items.append({"category": "errore_elaborazione", "note": "inputs"})
            elif name == "_work_generate_requirements":
                state.requirements_json = '{"requirements": [1]}'
            elif name == "_work_consolidate":
                state.requirements_json = '{"requirements": [1, 2]}'
            elif name == "_work_generate_test_cases":
                if behaviour["fail_test_cases"]:
                    raise JsonGenerationError("boom")
                state.test_cases_json = '{"test_cases": []}'
                state.warnings.append("warning of the test cases")
            return f"{name} ok"

        return run

    for name in _ALL_WORKERS:
        monkeypatch.setattr(actions, name, make(name))
    monkeypatch.setattr(actions, "_restore_files", lambda state, key: calls.append(f"restore:{key}"))
    return calls, behaviour


def _run(state: AppState) -> None:
    actions.start_generation(state)
    state.runner.thread.join(10)
    assert not state.runner.running


# ------------------------------------------------------------- Retry that resumes


def test_retry_reuses_the_finished_stages_and_says_where_it_resumes(workers):
    calls, behaviour = workers
    state = _state()
    behaviour["fail_test_cases"] = True
    state.generation_pending = True
    _run(state)
    assert state.stage_status["test_cases"] == "error" and state.stopped_at == "test_cases"
    assert {"inputs", "requirements", "consolidate"} <= set(state.stage_snapshots)
    assert "test_cases" not in state.stage_snapshots
    first_calls = list(calls)

    behaviour["fail_test_cases"] = False
    actions.prepare_retry(state)
    _run(state)
    new_calls = calls[len(first_calls):]
    # the Gemini stages already done are not called again; the cheap local ones run again
    assert "_work_prepare_inputs" not in new_calls
    assert "_work_generate_requirements" not in new_calls
    assert "_work_consolidate" not in new_calls
    assert "_work_generate_test_cases" in new_calls and "_work_write_prompt1" in new_calls
    assert state.retry_note.startswith("Nuovo tentativo alle ")
    assert "riparte da: Generazione casi di test" in state.retry_note
    assert "3 fasi riutilizzate" in state.retry_note
    assert state.stage_detail["requirements"].startswith("Riutilizzato dall'esecuzione precedente")
    assert all(state.stage_status[k] == STAGE_DONE for k in state.active_stages)
    # the results of the reused stages are back, without duplicated report items or warnings
    assert state.requirements_json == '{"requirements": [1, 2]}'
    assert [i["note"] for i in state.report_items] == ["inputs"]
    assert state.warnings == ["warning of the test cases"]


def test_retry_note_carries_the_current_date_and_time(workers):
    import re

    calls, behaviour = workers
    state = _state()
    behaviour["fail_test_cases"] = True
    state.generation_pending = True
    _run(state)
    behaviour["fail_test_cases"] = False
    actions.prepare_retry(state)
    _run(state)
    assert re.match(r"Nuovo tentativo alle \d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2} · ", state.retry_note)


def test_a_changed_input_invalidates_the_stages_that_depend_on_it(workers):
    calls, behaviour = workers
    state = _state()
    behaviour["fail_test_cases"] = True
    state.generation_pending = True
    _run(state)
    first_calls = len(calls)

    state.initiative["id"] = "INI-2"  # used by the requirements prompt
    behaviour["fail_test_cases"] = False
    actions.prepare_retry(state)
    _run(state)
    new_calls = calls[first_calls:]
    assert "_work_prepare_inputs" not in new_calls  # documents did not change: reused
    assert "_work_generate_requirements" in new_calls and "_work_consolidate" in new_calls
    assert "riparte da: Generazione requisiti (1 fasi riutilizzate)" in state.retry_note


def test_changed_documents_restart_from_the_beginning(workers):
    calls, behaviour = workers
    state = _state()
    state.generation_pending = True
    _run(state)
    state.uploaded_documents["doc0.md"] = b"# Another content"
    actions.prepare_retry(state)
    _run(state)
    assert calls.count("_work_prepare_inputs") == 2
    assert "niente da riutilizzare, riparte da: Preparazione input" in state.retry_note


def test_a_fresh_generate_does_not_reuse_anything(workers):
    calls, _ = workers
    state = _state()
    state.generation_pending = True
    _run(state)
    reset_pipeline(state=state)  # what "Generate Test List" does
    state.generation_pending = True
    _run(state)
    assert calls.count("_work_prepare_inputs") == 2 and calls.count("_work_generate_requirements") == 2
    assert state.retry_note == ""


def test_reused_stages_rewrite_the_files_the_next_stages_read(workers):
    calls, behaviour = workers
    state = _state()
    behaviour["fail_test_cases"] = True
    state.generation_pending = True
    _run(state)
    behaviour["fail_test_cases"] = False
    actions.prepare_retry(state)
    _run(state)
    assert "restore:inputs" in calls and "restore:requirements" in calls and "restore:consolidate" in calls


def test_restore_files_writes_the_stored_results(tmp_path, monkeypatch):
    written = {}
    monkeypatch.setattr(actions, "write_text", lambda path, text: written.__setitem__(path.name, text))
    monkeypatch.setattr(actions, "save_requirements_text", lambda text: written.__setitem__("req_text", text))
    monkeypatch.setattr(actions, "REQUIREMENTS_JSON_FILE", tmp_path / "requirements.json")
    monkeypatch.setattr(actions, "TEST_CASES_JSON_FILE", tmp_path / "test_cases.json")
    monkeypatch.setattr(actions, "UI_SPEC_JSON_FILE", tmp_path / "ui_spec.json")
    state = AppState(requirements_text="t", requirements_json="R", ui_spec_json="U", test_cases_json="T")
    for key in ("inputs", "requirements", "consolidate", "ui", "test_cases"):
        actions._restore_files(state, key)
    assert written == {"req_text": "t", "requirements.json": "R", "ui_spec.json": "U", "test_cases.json": "T"}


# ------------------------------------------------------------ stages that apply


def test_only_the_stages_that_apply_are_active():
    keys = lambda state: actions.active_stage_keys(state)  # noqa: E731
    one_doc = keys(_state(docs=1))
    assert "consolidate" not in one_doc and "ui" not in one_doc and "boost" not in one_doc
    full = keys(_state(docs=2, ui=True, boost=True))
    assert full == [key for key, _, _ in PIPELINE_STAGES]


def test_the_step_bar_and_the_list_show_only_the_active_stages():
    state = _state(docs=1)
    state.active_stages = tuple(actions.active_stage_keys(state))
    labels = [label for _, label, _ in visible_stages(state)]
    assert "Test Boost" not in labels and "Consolidate requirements" not in labels
    assert _pipeline_bar(state).count("tl-pipe-step ") == len(labels)
    assert len(visible_stages(AppState())) == len(PIPELINE_STAGES)  # before the run: all of them


# ------------------------------------------------------------------ token usage


def test_tokens_are_counted_on_the_stage_that_is_running():
    state = _state()
    run = actions.PipelineRun(state)
    run.current_stage = "requirements"
    run._record_usage(LlmResult("x", prompt_tokens=100, output_tokens=20, thoughts_tokens=5))
    run._record_usage(LlmResult("x", prompt_tokens=50, output_tokens=10, thoughts_tokens=None))
    run.current_stage = "ui"
    run._record_usage(LlmResult("x", prompt_tokens=7))
    assert state.stage_usage["requirements"] == {"input": 150, "output": 30, "reasoning": 5, "requests": 2}
    assert state.stage_usage["ui"]["requests"] == 1
    assert _usage_text(state.stage_usage["requirements"]) == (
        "token: input 150 · output 30 · ragionamento 5 · 2 richieste"
    )
    assert _usage_text({}) == "" and _usage_text(None) == ""


def test_truncated_requests_are_counted_too():
    from services.cancellation import CancellableLlm, CancelToken
    from services.llm_types import TruncatedResponseError

    seen = []

    class Truncating:
        def generate_json(self, prompt, **kwargs):
            raise TruncatedResponseError(LlmResult("", "MAX_TOKENS", 1000, 65000, 0))

    client = CancellableLlm(Truncating(), CancelToken(), seen.append)
    with pytest.raises(TruncatedResponseError):
        client.generate_json("p")
    assert seen and seen[0].output_tokens == 65000  # the tokens were spent even if cut off


# ------------------------------------------------- extraction per document


class _ExtractionLlm:
    def __init__(self, barrier: threading.Barrier | None = None):
        self.prompts: list[str] = []
        self.schemas: list = []
        self.barrier = barrier
        self.lock = threading.Lock()

    def generate_json(self, prompt, *, schema=None, **kwargs):
        if self.barrier:
            self.barrier.wait()  # the requests must overlap to pass
        name = next(line for line in prompt.splitlines() if line.startswith("# FILE: ")).split(": ", 1)[1]
        with self.lock:
            self.prompts.append(prompt)
            self.schemas.append(schema)
        requirement = {
            "source": "CONFLUENCE", "source_id": name, "iniziativa_id": None, "epic_id": None,
            "user_requirement_id": None, "jira_id": None, "confluence_id": None, "title": f"R {name}",
            "description": "d", "acceptance_criteria": [], "business_rules": [], "systems": [],
            "platforms": [], "source_reference": None,
        }
        return LlmResult(json.dumps({"source_files": [{"file_name": name}], "requirements": [requirement]}))


def _texts(*names: str) -> list[str]:
    return [f"\n# FILE: {n}\n\ncontent of {n}\n\n# FINE FILE: {n}\n" for n in names]


def _extract(tmp_path, texts, llm, **kwargs):
    return extract_requirements(
        texts, InitiativeData(), llm, json_file=tmp_path / "req.json", raw_file=tmp_path / "raw.txt",
        prompt_file=None, raw_dir=tmp_path / "raw", **kwargs,
    )


def test_each_document_is_analyzed_by_its_own_request_in_parallel(tmp_path):
    llm = _ExtractionLlm(threading.Barrier(3, timeout=5))
    result = _extract(tmp_path, _texts("a.md", "b.pdf", "c.docx"), llm, per_document=True, max_workers=3)
    assert result.parts == 3 and len(llm.prompts) == 3
    assert all(schema is RequirementsResponse for schema in llm.schemas)
    # one document per prompt, results merged in the order of the documents
    assert all(sum(p.count("# FILE: ") for p in [prompt]) == 1 for prompt in llm.prompts)
    assert [r["source_id"] for r in result.data["requirements"]] == ["a.md", "b.pdf", "c.docx"]
    assert [f["file_name"] for f in result.data["source_files"]] == ["a.md", "b.pdf", "c.docx"]
    assert len(list((tmp_path / "raw").glob("*.json"))) == 3


def test_a_single_document_or_the_combined_mode_makes_one_request(tmp_path):
    llm = _ExtractionLlm()
    _extract(tmp_path, _texts("a.md"), llm, per_document=True)
    assert len(llm.prompts) == 1
    llm = _ExtractionLlm()
    # combined mode: the model answers one JSON for all the documents (this fake sees the first)
    result = _extract(tmp_path, _texts("a.md", "b.md"), llm, per_document=False)
    assert len(llm.prompts) == 1 and "# FILE: b.md" in llm.prompts[0] and result.parts == 1


def test_an_error_in_one_document_fails_the_stage(tmp_path):
    class Failing(_ExtractionLlm):
        def generate_json(self, prompt, **kwargs):
            if "b.md" in prompt:
                return LlmResult("not json")
            return super().generate_json(prompt, **kwargs)

    with pytest.raises(JsonGenerationError):
        _extract(tmp_path, _texts("a.md", "b.md"), Failing(), per_document=True)


# ----------------------------------------------------------------- screens


def _app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    return at


def test_documents_screen_shows_the_check_of_each_file():
    at = _app()
    state = at.session_state[STATE_KEY]
    state.uploaded_documents["modello.md"] = (
        "# Titolo\n\n- Inserire il diagramma\n- Descrizione generale della feature\n"
        "(Nice to have: altro)\n\nEsempio: [nome feature]\n\n- Inserire altro\n"
    ).encode()
    state.uploaded_documents["vero.md"] = (
        "# Pagamento\n\nIl sistema deve permettere all'utente di annullare il pagamento prima della conferma "
        "definitiva e mostrare un messaggio di conferma con il riepilogo dell'operazione annullata.\n"
    ).encode()
    at.run()
    assert not at.exception
    captions = [c.value for c in at.caption]
    assert any("template vuoto" in str(e.value) for e in at.get("html"))  # file note under the document
    assert sum("caratteri" in c for c in captions) == 2
    assert state.inspections["modello.md"].warnings and not state.inspections["vero.md"].warnings


def test_generation_screen_shows_the_retry_label_usage_and_hides_inactive_stages():
    at = _app()
    state = at.session_state[STATE_KEY]
    state.step = len(STEPS) - 1
    state.active_stages = tuple(k for k, _, _ in PIPELINE_STAGES if k not in ("boost", "ui", "consolidate"))
    state.retry_note = "Nuovo tentativo alle 02/12/2026 14:35:07 · riparte da: Generazione casi di test (3 fasi riutilizzate)"
    state.stage_usage["requirements"] = {"input": 3636, "output": 1157, "reasoning": 2522, "requests": 2}
    at.run()
    assert not at.exception
    assert any("Nuovo tentativo alle 02/12/2026 14:35:07" in i.value for i in at.info)
    html_blocks = " ".join(str(e.value) for e in at.get("html") if hasattr(e, "value"))
    assert "token: input 3,636" in html_blocks
    assert "Test Boost" not in html_blocks and "Analisi design UI" not in html_blocks


# ----------------------------------------------------- only titles (no steps)


def test_titles_only_removes_the_boost_and_relabels_the_test_cases_stage():
    state = _state(docs=2, ui=True, boost=True)
    assert "boost" in actions.active_stage_keys(state)
    state.titles_only = True
    assert "boost" not in actions.active_stage_keys(state)
    state.active_stages = tuple(actions.active_stage_keys(state))
    labels = {key: label for key, label, _ in visible_stages(state)}
    assert labels["test_cases"] == "Generazione titoli dei casi di test" and "boost" not in labels
    assert labels["requirements"] == "Generazione requisiti"  # the other stages are untouched


def test_titles_only_is_part_of_the_test_cases_fingerprint():
    state = _state()
    before = actions._stage_fingerprints(state)
    state.titles_only = True
    after = actions._stage_fingerprints(state)
    assert before["requirements"] == after["requirements"] and before["consolidate"] == after["consolidate"]
    assert before["test_cases"] != after["test_cases"]  # a Retry must not reuse the full test cases


# ------------------------------------------- stages known before the first paint


def test_the_active_stages_are_set_before_the_run_thread_even_starts(monkeypatch):
    seen = {}

    def fake_thread(state, run):
        seen["at_start"] = state.active_stages

    monkeypatch.setattr(actions, "_pipeline_thread", fake_thread)
    state = _state(docs=1)
    state.generation_pending = True
    actions.start_generation(state)
    state.runner.thread.join(5)
    assert state.active_stages == tuple(actions.active_stage_keys(state))
    assert "boost" not in state.active_stages and "ui" not in state.active_stages
    assert seen["at_start"] == state.active_stages  # already set when the thread begins


def test_screen_2_has_the_titles_only_toggle_and_it_disables_the_boost():
    at = _app()
    state = at.session_state[STATE_KEY]
    state.uploaded_documents["a.md"] = b"# A"
    state.step = 1
    at.run()
    assert at.toggle(key="titles_only_input").value is False
    assert not at.toggle(key="test_boost_input").disabled
    at.toggle(key="titles_only_input").set_value(True).run()
    assert state.titles_only is True and at.toggle(key="test_boost_input").disabled


def test_review_shows_the_titles_only_choice():
    at = _app()
    state = at.session_state[STATE_KEY]
    state.uploaded_documents["a.md"] = b"# A"
    state.titles_only = True
    state.step = 2
    at.run()
    assert not at.exception
    values = [m.value for m in at.markdown]
    assert any("Solo titoli" in v for v in values) or any("Solo titoli" in c.value for c in at.caption)


# ------------------------------------------------------------ screen checks UI


def test_screen_checks_toggle_needs_ui_designs():
    at = _app()
    state = at.session_state[STATE_KEY]
    state.uploaded_documents["a.md"] = b"# A"
    state.step = 1
    at.run()
    assert at.toggle(key="screen_checks_input").disabled  # no UI designs uploaded
    state.uploaded_ui["home.png"] = b"png"
    at.run()
    assert not at.toggle(key="screen_checks_input").disabled
    at.toggle(key="screen_checks_input").set_value(True).run()
    assert state.screen_checks is True


def test_screen_checks_are_part_of_the_test_cases_fingerprint():
    state = _state()
    before = actions._stage_fingerprints(state)
    state.screen_checks = True
    after = actions._stage_fingerprints(state)
    assert before["requirements"] == after["requirements"]
    assert before["test_cases"] != after["test_cases"]


def test_the_count_summary_shows_the_requirement_cases_the_screen_checks_and_the_total():
    at = _app()
    state = at.session_state[STATE_KEY]
    state.step = len(STEPS) - 1
    state.test_count = 3
    state.test_count_enabled = True
    state.stage_status = {key: STAGE_DONE for key, _, _ in PIPELINE_STAGES}
    state.test_cases_json = json.dumps(
        {"test_cases": [{}, {}, {}, {"origin": "screen"}, {"origin": "screen"}]}
    )
    at.run()
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Generati (requisiti)"] == "3" and metrics["Differenza"] == "+0"  # not 5 / +2
    assert metrics["Verifiche schermate"] == "2" and metrics["Totale generati"] == "5"  # what the Excel holds
    assert any("Totale generati: 5 = 3 dai requisiti + 2 verifiche schermate" in c.value for c in at.caption)


def test_without_screen_checks_the_summary_keeps_its_three_numbers():
    at = _app()
    state = at.session_state[STATE_KEY]
    state.step = len(STEPS) - 1
    state.test_count = 3
    state.test_count_enabled = True
    state.stage_status = {key: STAGE_DONE for key, _, _ in PIPELINE_STAGES}
    state.test_cases_json = json.dumps({"test_cases": [{}, {}, {}]})
    at.run()
    assert {m.label for m in at.metric} == {"Desiderati", "Generati", "Differenza"}
