"""Prompt construction with the user's initiative data (no LLM calls)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from models.TestCase import TestCase  # noqa: E402
from services.prompt_builder import (  # noqa: E402
    OUTLINE_PROMPT_TEMPLATE,
    REQUIREMENTS_PROMPT_TEMPLATE,
    TEST_CASES_PROMPT_TEMPLATE,
    InitiativeData,
    PromptBuildError,
    _render,
    build_detail_prompt,
    build_outline_prompt,
    build_requirements_prompt,
)

INITIATIVE = InitiativeData(
    name="Gestione abbonamento", id="1234567", epic="EP-100", requirement_id="XX12345"
)
REQUIREMENTS = [{"ref": "R1", "title": "Cambio piano", "acceptance_criteria": ["A"]}]
UI = {"screens": [{"screen_id": "S1", "name": "Home", "elements": [{"label": "Conferma"}]}]}
CASES = [{"case_ref": "C1", "requirement_ref": "R1", "test_case_title": "T", "test_type": "Funzionale"}]


def _requirements_prompt(tmp_path, initiative=INITIATIVE) -> str:
    return build_requirements_prompt("# FILE: a.md\ntext", initiative, output_file=tmp_path / "p1.md")


def _outline(target=None, ui=None, known=()) -> str:
    return build_outline_prompt(REQUIREMENTS, ui, list(known), target, output_file=None)


def _detail(ui=None, corrections=()) -> str:
    return build_detail_prompt(CASES, REQUIREMENTS, ui, corrections, output_file=None)


# ------------------------------------------------------------------ prompt 1


def test_prompt1_receives_user_values_as_json_literals(tmp_path):
    prompt = _requirements_prompt(tmp_path)
    assert 'iniziativa_id: "1234567"' in prompt
    assert 'epic_id: "EP-100"' in prompt
    assert 'user_requirement_id: "XX12345"' in prompt


def test_prompt1_empty_epic_becomes_null(tmp_path):
    prompt = _requirements_prompt(tmp_path, InitiativeData(name="n", id="1", requirement_id="2"))
    assert "epic_id: null" in prompt
    assert 'iniziativa_id: "1"' in prompt


def test_prompt1_without_initiative_uses_null_not_raw_placeholders(tmp_path):
    prompt = _requirements_prompt(tmp_path, None)
    assert "iniziativa_id: null" in prompt
    assert "user_requirement_id: null" in prompt
    assert "{{" not in prompt.split("# FILE: a.md")[0]


def test_user_text_is_escaped_and_never_reexpanded(tmp_path):
    tricky = InitiativeData(id='Say "hi" {{EPIC_ID}} \\ end', epic="EP-9")
    prompt = _requirements_prompt(tmp_path, tricky)
    assert 'iniziativa_id: "Say \\"hi\\" {{EPIC_ID}} \\\\ end"' in prompt


def test_requirements_structure_has_user_requirement_id():
    text = REQUIREMENTS_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    assert '"user_requirement_id": null' in text
    assert text.index('"epic_id": null') < text.index('"user_requirement_id": null')


# ------------------------------------------------------------------ fase A: elenco


def test_outline_template_has_both_mode_blocks():
    text = OUTLINE_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    for mode in ("libero", "obiettivo"):
        assert "{{#MODALITA %s}}" % mode in text
    assert "MODALITÀ: NUMERO LIBERO" in text
    assert "MODALITÀ: NUMERO DESIDERATO" in text


def test_free_outline_has_only_the_impartial_rules():
    prompt = _outline(target=None)
    assert "MODALITÀ: NUMERO LIBERO" in prompt
    assert "MODALITÀ: NUMERO DESIDERATO" not in prompt
    assert "NUMERO_CASI_TEST: null" in prompt
    assert 'MODALITA_NUMERO_CASI_TEST: "libero"' in prompt


def test_target_outline_has_the_story_target_as_a_number_and_puts_coverage_first():
    prompt = _outline(target=7)
    assert "MODALITÀ: NUMERO DESIDERATO" in prompt
    assert "MODALITÀ: NUMERO LIBERO" not in prompt
    assert "NUMERO_CASI_TEST: 7" in prompt
    assert '"7"' not in prompt
    assert 'MODALITA_NUMERO_CASI_TEST: "obiettivo"' in prompt
    assert "la copertura dei requisiti ha sempre la precedenza" in prompt


@pytest.mark.parametrize("target", [0, -3])
def test_outline_without_a_positive_target_is_free(target):
    assert "MODALITÀ: NUMERO LIBERO" in _outline(target=target)


def test_outline_contains_requirements_and_known_titles():
    prompt = _outline(known=["Titolo già usato"])
    assert '"ref":"R1"' in prompt
    assert "- Titolo già usato" in prompt
    assert "CASI GIÀ INDIVIDUATI" in prompt


def test_outline_without_known_titles_says_none():
    assert "Nessuno." in _outline()


def test_outline_ui_blocks_follow_the_spec():
    assert "SPECIFICA UI" not in _outline()
    with_ui = _outline(ui=UI)
    assert "USO DELLA SPECIFICA UI" in with_ui
    assert '"label":"Conferma"' in with_ui


def test_outline_requires_requirements():
    with pytest.raises(PromptBuildError):
        build_outline_prompt([], None, [], None, output_file=None)


# ------------------------------------------------------------------ fase B: step


def test_detail_contains_cases_requirements_and_rules():
    prompt = _detail()
    assert "CASI DA DETTAGLIARE" in prompt
    assert '"case_ref":"C1"' in prompt
    assert '"ref":"R1"' in prompt
    assert "GENERAZIONE DEGLI STEP" in prompt
    assert "VERIFICA ESTERNA" in prompt


def test_detail_ui_blocks_follow_the_spec():
    without = _detail()
    assert "SPECIFICA UI" not in without
    with_ui = _detail(ui=UI)
    assert "USO DELLA SPECIFICA UI" in with_ui
    assert "tra apici singoli" in with_ui


def test_detail_corrections_are_listed():
    prompt = _detail(corrections=["C1: manca lo Stato Base."])
    assert "CORREZIONI RICHIESTE" in prompt
    assert "- C1: manca lo Stato Base." in prompt
    assert "CORREZIONI RICHIESTE" not in _detail()


def test_detail_does_not_ask_the_model_for_traceability_fields():
    text = TEST_CASES_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    for name in ("initiative_id", "epic_id", "user_requirement_id", "macro_area", "1234567"):
        assert name not in text


@pytest.mark.parametrize(
    "prompt_factory",
    [lambda: _outline(), lambda: _outline(target=4, ui=UI), lambda: _detail(), lambda: _detail(ui=UI)],
)
def test_no_marker_is_left_in_the_test_case_prompts(prompt_factory):
    assert not re.search(r"\{\{[#/]?[A-Z_]+[^}]*\}\}", prompt_factory())


def test_inline_blocks_are_rejected(tmp_path):
    template = tmp_path / "bad.md"
    template.write_text("Testo{{#SPECIFICA_UI}} in linea{{/SPECIFICA_UI}}.\n", encoding="utf-8")
    with pytest.raises(PromptBuildError, match="righe proprie"):
        _render(template, "Template di prova", with_ui=True)


# ------------------------------------------------------------------ modello


def test_test_case_model_accepts_the_extra_epic_id_field():
    """epic_id is in the test case JSON; the model ignores it, so the Excel export is unaffected."""
    case = TestCase.model_validate(
        {
            "initiative_id": "1234567",
            "epic_id": "EP-100",
            "requirement_use_case": "doc",
            "id3": "",
            "scenario_functionality": "s",
            "test_case_title": "t",
            "test_type": "Funzionale",
            "level": "",
            "estimated_duration": "00:20",
        }
    )
    assert case.initiative_id == "1234567"
    assert not hasattr(case, "epic_id")


# ------------------------------------------- istruzioni dell'utente sull'impostazione dei test


def test_user_instructions_are_added_as_a_binding_section_in_both_phases():
    requirements = [{"ref": "R1", "title": "T"}]
    cases = [{"case_ref": "C1"}]
    outline = build_outline_prompt(requirements, None, [], None, output_file=None, instructions="Più casi negativi")
    detail = build_detail_prompt(cases, requirements, None, output_file=None, instructions="Più casi negativi")
    for prompt in (outline, detail):
        assert "ISTRUZIONI DELL'UTENTE (DA APPLICARE)" in prompt
        assert "Più casi negativi" in prompt
        assert "VINCOLANTI" in prompt
        assert "priorità INFERIORE" not in prompt  # no longer a hint the model may ignore
        assert "AGGIUNGERE o RIMUOVERE casi" in prompt  # handled by a separate pass


def test_instruction_actions_prompt_has_the_instructions_and_the_existing_cases():
    from services.prompt_builder import build_instruction_actions_prompt

    prompt = build_instruction_actions_prompt(
        "Aggiungi 5 casi dummy", [{"ref": "T1", "test_case_title": "Annulla pagamento"}], output_file=None
    )
    assert "PASSAGGIO ISTRUZIONI DI AGGIUNTA E RIMOZIONE" in prompt
    assert "Aggiungi 5 casi dummy" in prompt
    assert "Annulla pagamento" in prompt and "CASI ESISTENTI" in prompt


def test_instruction_actions_prompt_needs_instructions():
    from services.prompt_builder import PromptBuildError, build_instruction_actions_prompt

    with pytest.raises(PromptBuildError):
        build_instruction_actions_prompt("  ", [], output_file=None)


def test_empty_instructions_leave_the_prompts_unchanged():
    requirements = [{"ref": "R1", "title": "T"}]
    cases = [{"case_ref": "C1"}]
    base_outline = build_outline_prompt(requirements, None, [], None, output_file=None)
    base_detail = build_detail_prompt(cases, requirements, None, output_file=None)
    assert build_outline_prompt(requirements, None, [], None, output_file=None, instructions="  \n ") == base_outline
    assert build_detail_prompt(cases, requirements, None, output_file=None, instructions="") == base_detail
    assert "ISTRUZIONI DELL'UTENTE" not in base_outline + base_detail


def test_instructions_are_limited_in_length():
    from services.prompt_builder import MAX_TEST_INSTRUCTIONS_CHARS

    prompt = build_outline_prompt(
        [{"ref": "R1"}], None, [], None, output_file=None, instructions="x" * (MAX_TEST_INSTRUCTIONS_CHARS + 500)
    )
    assert "x" * MAX_TEST_INSTRUCTIONS_CHARS in prompt
    assert "x" * (MAX_TEST_INSTRUCTIONS_CHARS + 1) not in prompt


def test_precise_outline_prompt_asks_coverage_before_the_number_and_indicative_does_not():
    requirements = [{"ref": "R1", "title": "T"}]
    precise = build_outline_prompt(requirements, None, [], 10, output_file=None)
    indicative = build_outline_prompt(requirements, None, [], None, output_file=None)
    assert "COPERTURA PRIMA DEL NUMERO" in precise and "Assegna PRIMA un caso a ogni requisito" in precise
    assert "COPERTURA PRIMA DEL NUMERO" not in indicative
