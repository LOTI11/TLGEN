"""Verifica delle istruzioni dell'utente: controlli del codice + valutazione del modello."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from frontend import actions
from frontend.state import AppState
from models.llm_schemas import InstructionCheckKind, InstructionItem, InstructionVerdictStatus
from services.instructions_check import (
    METHOD_CODE,
    METHOD_MODEL,
    check_item,
    judge_payload,
    outcome_items,
    summarize,
    verify_instructions,
)
from services.llm_types import LlmResult
from services.processing_report import CATEGORIES

R = InstructionVerdictStatus


def _case(title, origin=None, steps=2):
    case = {"test_case_title": title, "scenario_test_case": f"Scenario {title}", "steps": [{}] * steps}
    if origin:
        case["origin"] = origin
    return case


def _item(kind, value=None, text="istruzione"):
    return InstructionItem(id="I1", text=text, kind=kind, value=value)


# ------------------------------------------------------------ controlli del codice


def test_title_minimum_length_all_respect_it():
    outcome = check_item(_item(InstructionCheckKind.TITOLO_LUNGHEZZA_MIN, 5), [_case("abcdef"), _case("ghijkl")], {})
    assert outcome.status is R.RISPETTATA and outcome.method == METHOD_CODE
    assert "2/2" in outcome.evidence


def test_title_minimum_length_partial_lists_the_shortest_examples():
    cases = [_case("lungo abbastanza"), _case("corto"), _case("brv")]
    outcome = check_item(_item(InstructionCheckKind.TITOLO_LUNGHEZZA_MIN, 10), cases, {})
    assert outcome.status is R.PARZIALE
    assert "1/3" in outcome.evidence and outcome.evidence.index("brv") < outcome.evidence.index("corto")
    assert outcome.suggestion


def test_title_maximum_length_none_respect_it():
    outcome = check_item(_item(InstructionCheckKind.TITOLO_LUNGHEZZA_MAX, 3), [_case("troppo lungo")], {})
    assert outcome.status is R.NON_RISPETTATA


def test_title_checks_without_a_number_go_to_the_model():
    assert check_item(_item(InstructionCheckKind.TITOLO_LUNGHEZZA_MIN, None), [_case("x")], {}) is None
    assert check_item(_item(InstructionCheckKind.ALTRO), [_case("x")], {}) is None


@pytest.mark.parametrize(
    ("added", "wanted", "status"),
    [(5, 5, R.RISPETTATA), (3, 5, R.PARZIALE), (0, 5, R.NON_RISPETTATA), (7, 5, R.PARZIALE), (2, None, R.RISPETTATA)],
)
def test_added_cases_are_counted_in_the_final_list(added, wanted, status):
    cases = [_case("normale")] + [_case(f"dummy {n}", origin="instructions") for n in range(added)]
    assert check_item(_item(InstructionCheckKind.CASI_AGGIUNTI, wanted), cases, {}).status is status


def test_removed_cases_use_the_actions_of_the_instructions_pass():
    actions_done = {"removed": [{"test_case_title": "a"}, {"test_case_title": "b"}]}
    assert check_item(_item(InstructionCheckKind.CASI_RIMOSSI, 2), [], actions_done).status is R.RISPETTATA
    assert check_item(_item(InstructionCheckKind.CASI_RIMOSSI, 3), [], actions_done).status is R.PARZIALE
    assert check_item(_item(InstructionCheckKind.CASI_RIMOSSI, 1), [], {}).status is R.NON_RISPETTATA
    assert check_item(_item(InstructionCheckKind.CASI_RIMOSSI, None), [], actions_done) is None


def test_the_judge_sees_titles_scenarios_and_the_number_of_steps_not_the_steps():
    payload = judge_payload([_case("Titolo", steps=7)])
    assert payload[0]["ref"] == "T1" and payload[0]["steps"] == 7 and payload[0]["origin"] == "requirement"
    assert "step_name" not in json.dumps(payload)


# ------------------------------------------------------------ verifica completa


class FakeLlm:
    def __init__(self, items, verdicts=None):
        self.items = items
        self.verdicts = verdicts or []
        self.prompts: list[str] = []

    def generate_json(self, prompt, *, files=(), schema=None, thinking_budget=None, on_status=None):
        self.prompts.append(prompt)
        if "PASSAGGIO DI SCOMPOSIZIONE" in prompt:
            return LlmResult(json.dumps({"items": self.items}))
        return LlmResult(json.dumps({"verdicts": self.verdicts}))


def _raw(text, kind="altro", value=None):
    return {"id": "x", "text": text, "kind": kind, "value": value}


CASES = [_case("Titolo abbastanza lungo uno"), _case("Titolo abbastanza lungo due"), _case("Dummy 1", origin="instructions")]


def test_hybrid_checks_by_code_what_it_can_and_asks_the_model_for_the_rest():
    llm = FakeLlm(
        [_raw("Titoli di almeno 10 caratteri", "titolo_lunghezza_min", 10), _raw("Priorità ai casi negativi")],
        [{"id": "I2", "status": "parziale", "evidence": "1 caso negativo su 3 (T3)", "suggestion": "Riformula"}],
    )
    outcomes, usage = verify_instructions("istruzioni", CASES, {}, llm)
    assert [(o.id, o.status, o.method) for o in outcomes] == [
        ("I1", R.PARZIALE, METHOD_CODE), ("I2", R.PARZIALE, METHOD_MODEL),
    ]  # "Dummy 1" is only 7 characters long
    assert len(llm.prompts) == 2 and len(usage) == 2
    judge_prompt = llm.prompts[1]
    assert "Priorità ai casi negativi" in judge_prompt and "Titoli di almeno 10" not in judge_prompt


def test_without_pending_instructions_the_judge_is_not_called():
    llm = FakeLlm([_raw("Aggiungi 1 caso dummy", "casi_aggiunti", 1)])
    outcomes, usage = verify_instructions("istruzioni", CASES, {}, llm)
    assert outcomes[0].status is R.RISPETTATA
    assert len(llm.prompts) == 1 and len(usage) == 1


def test_an_instruction_the_model_did_not_judge_is_marked_as_not_verified():
    llm = FakeLlm([_raw("Stile formale")], verdicts=[])
    outcomes, _ = verify_instructions("istruzioni", CASES, {}, llm)
    assert outcomes[0].status is R.NON_VERIFICATA and outcomes[0].method == METHOD_MODEL


def test_the_ids_are_assigned_by_the_code_even_if_the_model_repeats_them():
    llm = FakeLlm([_raw("a"), _raw("b")], [
        {"id": "I1", "status": "rispettata", "evidence": "ok", "suggestion": ""},
        {"id": "I2", "status": "non_rispettata", "evidence": "no", "suggestion": "rigenera"},
    ])
    outcomes, _ = verify_instructions("istruzioni", CASES, {}, llm)
    assert [(o.id, o.status) for o in outcomes] == [("I1", R.RISPETTATA), ("I2", R.NON_RISPETTATA)]


def test_report_items_carry_status_evidence_and_suggestion():
    llm = FakeLlm([_raw("Aggiungi 5 casi dummy", "casi_aggiunti", 5)])
    outcomes, _ = verify_instructions("istruzioni", CASES, {}, llm)
    [item] = outcome_items(outcomes)
    assert item["category"] == "istruzione_utente" and "istruzione_utente" in CATEGORIES
    assert item["requirement"] == "Aggiungi 5 casi dummy"
    assert item["decision"] == "Parzialmente rispettata" and item["status"] == "parziale"
    assert item["reason"] == "1 casi aggiunti su 5 richiesti."
    assert item["requirement_source"] == METHOD_CODE and item["suggestion"]
    assert summarize(outcomes) == "1 parzialmente rispettata"


# ------------------------------------------------------------ collegamento nella pipeline


def _result(cases=CASES, actions_done=None):
    return SimpleNamespace(data={"test_cases": cases}, instruction_actions=actions_done or {})


def test_the_stage_adds_one_report_item_per_instruction_without_stopping(monkeypatch):
    monkeypatch.setattr(actions, "save_report", lambda items: None)
    state = AppState()
    state.test_instructions = "Aggiungi 1 caso dummy"
    llm = FakeLlm([_raw("Aggiungi 1 caso dummy", "casi_aggiunti", 1)])
    summary = actions._verify_instructions(state, llm, lambda message: None, _result())
    assert summary == "1 rispettata"
    assert [i["status"] for i in state.report_items] == ["rispettata"]


def test_no_instructions_means_no_check():
    state = AppState()
    llm = FakeLlm([])
    assert actions._verify_instructions(state, llm, lambda message: None, _result()) == ""
    assert llm.prompts == [] and state.report_items == []


def test_a_failing_check_only_adds_a_warning(monkeypatch):
    monkeypatch.setattr(actions, "save_report", lambda items: None)

    class Broken:
        def generate_json(self, *args, **kwargs):
            raise RuntimeError("rete non disponibile")

    state = AppState()
    state.test_instructions = "Qualunque istruzione"
    assert actions._verify_instructions(state, Broken(), lambda message: None, _result()) == ""
    assert state.report_items == [] and "Verifica delle istruzioni non riuscita" in state.warnings[0]
