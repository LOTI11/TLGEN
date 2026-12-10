"""Verifica delle istruzioni dell'utente sulla test list generata (approccio ibrido).

Alla fine della generazione si vede quali istruzioni sono state rispettate e quali no:

1. una chiamata scompone le istruzioni in voci singole e dice, per ognuna, se è misurabile
   con un controllo semplice (lunghezza dei titoli, numero di casi aggiunti o tolti) o no;
2. le voci misurabili le controlla il codice, sui casi realmente generati;
3. le altre le valuta il modello ("giudice") leggendo titoli, scenari e condizioni dei casi.

L'esito è solo una segnalazione: nessuna correzione automatica. Ogni voce diventa una riga del
Report (categoria ``istruzione_utente``) con esito, evidenza e suggerimento.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from models.llm_schemas import (
    InstructionCheckKind,
    InstructionItem,
    InstructionItemsResponse,
    InstructionJudgeResponse,
    InstructionVerdictStatus,
)
from services.json_generation import JsonGenerationError, request_json
from services.llm_types import JsonLlmClient, StatusCallback
from services.processing_report import make_item
from services.prompt_builder import (
    build_instruction_items_prompt,
    build_instruction_judge_prompt,
)

CHECK_THINKING_BUDGET = 4096
METHOD_CODE = "Controllo automatico"
METHOD_MODEL = "Valutazione del modello"
# Esempi di titoli fuori limite mostrati nell'evidenza.
MAX_EXAMPLES = 3
# Testo dei casi mostrato al giudice (titoli, scenari e condizioni, non gli step interi).
JUDGE_TEXT_CHARS = 160
JUDGE_MAX_CONDITIONS = 3

STATUS_LABELS = {
    InstructionVerdictStatus.RISPETTATA: "Rispettata",
    InstructionVerdictStatus.PARZIALE: "Parzialmente rispettata",
    InstructionVerdictStatus.NON_RISPETTATA: "Non rispettata",
    InstructionVerdictStatus.NON_VERIFICATA: "Non verificata",
}


@dataclass(frozen=True)
class InstructionOutcome:
    id: str
    text: str
    status: InstructionVerdictStatus
    evidence: str
    suggestion: str
    method: str  # METHOD_CODE o METHOD_MODEL


# ---------------------------------------------------------------- controlli del codice


def _examples(titles: Sequence[str]) -> str:
    return "; ".join(f"«{t}» ({len(t)})" for t in titles[:MAX_EXAMPLES])


def _check_title_length(
    item: InstructionItem, cases: Sequence[Mapping[str, Any]], minimum: bool
) -> InstructionOutcome | None:
    limit = item.value
    titles = [str(c.get("test_case_title") or "") for c in cases]
    if not limit or not titles:
        return None
    ok = [len(t) >= limit if minimum else len(t) <= limit for t in titles]
    good = sum(ok)
    wording = "almeno" if minimum else "al massimo"
    evidence = f"{good}/{len(titles)} titoli hanno {wording} {limit} caratteri."
    if good == len(titles):
        status, suggestion = InstructionVerdictStatus.RISPETTATA, ""
    else:
        bad = [t for t, fine in zip(titles, ok) if not fine]
        bad.sort(key=len, reverse=not minimum)
        evidence += f" Fuori limite, ad esempio: {_examples(bad)}."
        status = InstructionVerdictStatus.PARZIALE if good else InstructionVerdictStatus.NON_RISPETTATA
        suggestion = "Rigenera la test list o correggi a mano i titoli indicati."
    return InstructionOutcome(item.id, item.text, status, evidence, suggestion, METHOD_CODE)


def _check_added(
    item: InstructionItem, cases: Sequence[Mapping[str, Any]]
) -> InstructionOutcome:
    added = sum(1 for c in cases if c.get("origin") == "instructions")
    wanted = item.value
    if wanted is None:
        status = InstructionVerdictStatus.RISPETTATA if added else InstructionVerdictStatus.NON_RISPETTATA
        evidence = f"{added} casi aggiunti dalle istruzioni."
    else:
        if added == wanted:
            status = InstructionVerdictStatus.RISPETTATA
        elif added == 0:
            status = InstructionVerdictStatus.NON_RISPETTATA
        else:
            status = InstructionVerdictStatus.PARZIALE
        evidence = f"{added} casi aggiunti su {wanted} richiesti."
    suggestion = (
        "" if status is InstructionVerdictStatus.RISPETTATA
        else "Rigenera la test list oppure aggiungi i casi mancanti a mano."
    )
    return InstructionOutcome(item.id, item.text, status, evidence, suggestion, METHOD_CODE)


def _check_removed(
    item: InstructionItem, instruction_actions: Mapping[str, Any]
) -> InstructionOutcome | None:
    wanted = item.value
    if wanted is None:  # senza un numero serve capire quali casi: lo valuta il modello
        return None
    removed = len(instruction_actions.get("removed") or [])
    if removed == wanted:
        status = InstructionVerdictStatus.RISPETTATA
    elif removed == 0:
        status = InstructionVerdictStatus.NON_RISPETTATA
    else:
        status = InstructionVerdictStatus.PARZIALE
    suggestion = (
        "" if status is InstructionVerdictStatus.RISPETTATA
        else "Controlla la test list e togli a mano i casi che non dovevano esserci."
    )
    return InstructionOutcome(
        item.id, item.text, status, f"{removed} casi tolti su {wanted} richiesti.", suggestion, METHOD_CODE
    )


def check_item(
    item: InstructionItem,
    test_cases: Sequence[Mapping[str, Any]],
    instruction_actions: Mapping[str, Any],
) -> InstructionOutcome | None:
    """Esito di una voce misurabile; ``None`` se non si può controllare da codice."""
    kind = item.kind
    if kind is InstructionCheckKind.TITOLO_LUNGHEZZA_MIN:
        return _check_title_length(item, test_cases, minimum=True)
    if kind is InstructionCheckKind.TITOLO_LUNGHEZZA_MAX:
        return _check_title_length(item, test_cases, minimum=False)
    if kind is InstructionCheckKind.CASI_AGGIUNTI:
        return _check_added(item, test_cases)
    if kind is InstructionCheckKind.CASI_RIMOSSI:
        return _check_removed(item, instruction_actions)
    return None


# ---------------------------------------------------------------- giudice


def _short(text: Any) -> str:
    value = str(text or "").strip()
    return value if len(value) <= JUDGE_TEXT_CHARS else value[: JUDGE_TEXT_CHARS - 1] + "…"


def judge_payload(test_cases: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Casi come li vede il giudice: titolo, scenario, condizioni, tipo e numero di step."""
    return [
        {
            "ref": f"T{n}",
            "title": str(case.get("test_case_title") or ""),
            "scenario": _short(case.get("scenario_test_case")),
            "requirement": _short(case.get("test_case_macro_funzionalita")),
            "type": case.get("test_type"),
            "steps": len(case.get("steps") or []),
            "origin": case.get("origin") or "requirement",
        }
        for n, case in enumerate(test_cases, start=1)
    ]


# ---------------------------------------------------------------- verifica


def verify_instructions(
    instructions: str,
    test_cases: Sequence[Mapping[str, Any]],
    instruction_actions: Mapping[str, Any],
    llm: JsonLlmClient,
    on_status: StatusCallback | None = None,
) -> tuple[list[InstructionOutcome], list[str]]:
    """Esito di ogni istruzione dell'utente e token usati (una riga per chiamata)."""
    usage: list[str] = []

    def status(message: str) -> None:
        if on_status:
            on_status(message)

    status("Verifica istruzioni · suddivisione delle istruzioni…")
    parsed_items: list[InstructionItemsResponse] = []

    def check_items(data: Any) -> None:
        try:
            response = InstructionItemsResponse.model_validate(data)
        except ValidationError as exc:
            raise JsonGenerationError(f"voci non valide: {exc}") from exc
        if any(not item.text.strip() for item in response.items):
            raise JsonGenerationError("voce senza testo")
        parsed_items[:] = [response]

    _, result = request_json(
        llm,
        build_instruction_items_prompt(instructions),
        schema=InstructionItemsResponse,
        thinking_budget=CHECK_THINKING_BUDGET,
        check=check_items,
        on_status=on_status,
    )
    usage.append(result.usage())
    items = parsed_items[0].items
    for number, item in enumerate(items, start=1):
        item.id = f"I{number}"  # ids assigned by the code: unique and predictable

    outcomes: dict[str, InstructionOutcome] = {}
    pending: list[InstructionItem] = []
    for item in items:
        outcome = check_item(item, test_cases, instruction_actions)
        if outcome is None:
            pending.append(item)
        else:
            outcomes[item.id] = outcome

    if pending:
        status(f"Verifica istruzioni · il modello valuta {len(pending)} istruzioni…")
        verdicts: dict[str, Any] = {}
        payload = [{"id": item.id, "text": item.text} for item in pending]

        def check_verdicts(data: Any) -> None:
            try:
                response = InstructionJudgeResponse.model_validate(data)
            except ValidationError as exc:
                raise JsonGenerationError(f"valutazioni non valide: {exc}") from exc
            verdicts.clear()
            verdicts.update({v.id.strip(): v for v in response.verdicts})

        _, result = request_json(
            llm,
            build_instruction_judge_prompt(payload, judge_payload(test_cases)),
            schema=InstructionJudgeResponse,
            thinking_budget=CHECK_THINKING_BUDGET,
            check=check_verdicts,
            on_status=on_status,
        )
        usage.append(result.usage())
        for item in pending:
            verdict = verdicts.get(item.id)
            if verdict is None:
                outcomes[item.id] = InstructionOutcome(
                    item.id, item.text, InstructionVerdictStatus.NON_VERIFICATA,
                    "Il modello non ha valutato questa istruzione.", "Controllala a mano nella test list.",
                    METHOD_MODEL,
                )
            else:
                outcomes[item.id] = InstructionOutcome(
                    item.id, item.text, verdict.status, verdict.evidence.strip(),
                    verdict.suggestion.strip(), METHOD_MODEL,
                )
    return [outcomes[item.id] for item in items], usage


def outcome_items(outcomes: Sequence[InstructionOutcome]) -> list[dict[str, Any]]:
    """Voci del Report (una per istruzione, anche quelle rispettate)."""
    return [
        make_item(
            "istruzione_utente",
            requirement=o.text,
            requirement_source=o.method,
            decision=STATUS_LABELS[o.status],
            reason=o.evidence,
            suggestion=o.suggestion,
            status=o.status.value,
        )
        for o in outcomes
    ]


def summarize(outcomes: Sequence[InstructionOutcome]) -> str:
    """«3 rispettate, 1 non rispettata»: per il dettaglio dello stage."""
    counts = Counter(o.status for o in outcomes)
    parts = [
        f"{counts[status]} {STATUS_LABELS[status].lower()}"
        for status in InstructionVerdictStatus
        if counts[status]
    ]
    return ", ".join(parts)
