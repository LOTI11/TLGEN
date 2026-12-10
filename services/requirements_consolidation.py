"""Consolidamento dei requisiti: unisce quelli simili provenienti da documenti diversi.

Dopo l'estrazione, PDF, Word, Excel e Markdown sono tutti documenti alla pari. Il modello
individua i requisiti che descrivono lo stesso comportamento e propone il testo unito;
il codice applica le unioni (un requisito per gruppo, metadati della fonte prioritaria:
Confluence > Jira > documenti generali) e raccoglie le voci del Report. Il requisito unito conserva in ``merged_from`` i documenti
da cui proviene; i requisiti non toccati restano identici.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from models.llm_schemas import ConsolidationResponse
from services.json_generation import (
    DATA_INPUT,
    REQUIREMENTS_JSON_FILE,
    JsonGenerationError,
    request_json,
    save_json,
)
from services.llm_types import JsonLlmClient, StatusCallback
from services.prompt_builder import CONSOLIDATION_PROMPT_FINAL, build_consolidation_prompt
from services.processing_report import make_item

CONSOLIDATION_THINKING_BUDGET = 8192

# Requisiti come estratti, prima delle unioni (come test_cases_pre_boost.json).
REQUIREMENTS_PRE_CONSOLIDATION_FILE = REQUIREMENTS_JSON_FILE.with_name(
    "requirements_pre_consolidation.json"
)
CONSOLIDATION_RAW_FILE = DATA_INPUT / "consolidation_raw.txt"

# Campi del requisito mostrati al modello.
_PAYLOAD_FIELDS = (
    "source_id",
    "source",  # origine: CONFLUENCE, JIRA o GENERALE (decide la priorità nei conflitti)
    "title",
    "description",
    "acceptance_criteria",
    "business_rules",
    "systems",
    "platforms",
    "source_reference",
)
_MERGED_FIELDS = (
    "title",
    "description",
    "acceptance_criteria",
    "business_rules",
    "systems",
    "platforms",
)


@dataclass(frozen=True)
class ConsolidationResult:
    data: dict[str, Any]
    text: str  # JSON formattato, come salvato su file
    merged_groups: int
    removed: int  # requisiti assorbiti in altri
    report: list[dict[str, Any]]
    usage: str


def _ref(index: int) -> str:
    return f"R{index + 1}"


# Priorità delle fonti nei conflitti e nei metadati del requisito unito (più alto = più prioritaria).
_SOURCE_PRIORITY = {"CONFLUENCE": 3, "JIRA": 2}
_STORY_ID_FIELDS = ("jira_id", "confluence_id")


def source_priority(requirement: dict[str, Any]) -> int:
    """Priorità della fonte del requisito: Confluence > Jira > documento generale."""
    return _SOURCE_PRIORITY.get(str(requirement.get("source") or "").upper(), 1)


def check_groups(response: ConsolidationResponse, count: int) -> None:
    """Le unioni devono riferirsi a requisiti esistenti.

    Un requisito che il modello inserisce in più gruppi non è un errore: i gruppi che si
    sovrappongono vengono riuniti da ``merge_overlapping_groups``.
    """
    valid = {_ref(i) for i in range(count)}
    for group in response.merges:
        refs = group.requirement_refs
        if len(set(refs)) < 2:
            raise JsonGenerationError("un'unione deve riguardare almeno due requisiti diversi")
        unknown = [r for r in refs if r not in valid]
        if unknown:
            raise JsonGenerationError(f"riferimenti inesistenti: {', '.join(unknown)}")
        if not group.merged.title.strip() or not group.merged.description.strip():
            raise JsonGenerationError("requisito unito senza titolo o descrizione")


def _document(requirement: dict[str, Any]) -> str:
    return str(requirement.get("source_id") or "").strip().casefold()


def find_violations(
    response: ConsolidationResponse, requirements: Sequence[dict[str, Any]]
) -> dict[int, list[str]]:
    """Per ogni gruppo di unione (indice) i motivi per cui non rispetta le regole.

    Un'unione è valida se mette insieme requisiti di documenti DIVERSI, al massimo uno per
    documento, e se ogni requisito sta in un solo gruppo. Restituisce {} se sono tutte valide.
    """
    owners: dict[str, list[int]] = {}
    for index, group in enumerate(response.merges):
        for ref in dict.fromkeys(group.requirement_refs):
            owners.setdefault(ref, []).append(index)
    problems: dict[int, list[str]] = {}
    for index, group in enumerate(response.merges):
        refs = list(dict.fromkeys(group.requirement_refs))
        by_document: dict[str, list[str]] = {}
        for ref in refs:
            by_document.setdefault(_document(requirements[int(ref[1:]) - 1]), []).append(ref)
        reasons: list[str] = []
        if len(by_document) < 2:
            reasons.append(
                "tutti i requisiti sono dello stesso documento: i requisiti di uno stesso "
                "documento non si uniscono tra loro"
            )
        else:
            repeated = [", ".join(r) for r in by_document.values() if len(r) > 1]
            if repeated:
                reasons.append(
                    "più requisiti dello stesso documento nel gruppo ("
                    + "; ".join(repeated)
                    + "): al massimo uno per documento"
                )
        shared = sorted({r for r in refs if len(owners[r]) > 1}, key=lambda r: int(r[1:]))
        if shared:
            reasons.append(
                "i requisiti " + ", ".join(shared) + " compaiono anche in altri gruppi: "
                "un requisito sta in un solo gruppo"
            )
        if reasons:
            title = group.merged.title.strip()
            problems[index] = [f"Gruppo «{title}»: {reason}" for reason in reasons]
    return problems


def drop_groups(response: ConsolidationResponse, indexes: Iterable[int]) -> ConsolidationResponse:
    """La risposta senza i gruppi indicati: i loro requisiti restano distinti."""
    dropped = set(indexes)
    kept = [group for i, group in enumerate(response.merges) if i not in dropped]
    return response.model_copy(update={"merges": kept})


def apply_merges(
    requirements: list[dict[str, Any]], response: ConsolidationResponse
) -> tuple[list[dict[str, Any]], int, dict[str, dict[str, Any]]]:
    """Requisiti dopo le unioni (stesso ordine), numero di assorbiti e riferimento → requisito finale.

    Il terzo valore dice, per ogni riferimento originale (R1, ...), quale requisito
    finale lo contiene (lui stesso se non è stato unito).

    Il requisito unito prende i metadati (source, source_id, source_reference, ...) della
    fonte più prioritaria del gruppo (Confluence > Jira > generale; a parità, la prima); gli
    ID Jira e Confluence presenti in uno qualunque dei requisiti uniti vengono conservati
    entrambi. La posizione è quella del primo requisito del gruppo.
    """
    index_of = {_ref(i): i for i in range(len(requirements))}
    replacement: dict[int, dict[str, Any]] = {}
    absorbed: set[int] = set()
    final_of: dict[str, dict[str, Any]] = {}
    for group in response.merges:
        members = sorted(index_of[r] for r in group.requirement_refs)
        primary = max(members, key=lambda i: (source_priority(requirements[i]), -i))
        merged = dict(requirements[primary])
        for id_field in _STORY_ID_FIELDS:
            if not merged.get(id_field):
                merged[id_field] = next(
                    (requirements[i].get(id_field) for i in members if requirements[i].get(id_field)),
                    merged.get(id_field),
                )
        for field_name in _MERGED_FIELDS:
            merged[field_name] = getattr(group.merged, field_name)
        merged["merged_from"] = [
            {
                "source_id": requirements[i].get("source_id"),
                "source": requirements[i].get("source"),
                "source_reference": requirements[i].get("source_reference"),
            }
            for i in members
        ]
        replacement[members[0]] = merged
        absorbed.update(members[1:])
        final_of.update({_ref(i): merged for i in members})
    result = [
        replacement.get(i, requirement)
        for i, requirement in enumerate(requirements)
        if i not in absorbed
    ]
    for i, requirement in enumerate(requirements):
        final_of.setdefault(_ref(i), requirement)
    return result, len(absorbed), final_of


def consolidate_requirements(
    requirements_data: dict[str, Any],
    llm: JsonLlmClient,
    on_status: StatusCallback | None = None,
    raw_file: Path = CONSOLIDATION_RAW_FILE,
    json_file: Path = REQUIREMENTS_JSON_FILE,
    pre_file: Path = REQUIREMENTS_PRE_CONSOLIDATION_FILE,
    prompt_file: Path | None = CONSOLIDATION_PROMPT_FINAL,
) -> ConsolidationResult:
    """Unisce i requisiti simili di documenti diversi; salva il JSON aggiornato.

    Se il modello propone unioni che rompono le regole (requisiti dello stesso documento,
    più di uno per documento, un requisito in più gruppi) gli si chiede una volta di
    correggerle; i gruppi che restano non validi non vengono applicati (i loro requisiti
    restano distinti) e finiscono nel Report come possibili duplicati.
    """
    requirements: list[dict[str, Any]] = list(requirements_data.get("requirements") or [])
    save_json(requirements_data, pre_file)
    payload = [
        {"ref": _ref(i), **{k: r.get(k) for k in _PAYLOAD_FIELDS}}
        for i, r in enumerate(requirements)
    ]

    def ask(corrections: Sequence[str] = ()) -> tuple[ConsolidationResponse, Any]:
        prompt = build_consolidation_prompt(
            payload, output_file=prompt_file, corrections=corrections
        )
        parsed: list[ConsolidationResponse] = []

        def check(data: Any) -> None:
            try:
                response = ConsolidationResponse.model_validate(data)
            except ValidationError as exc:
                raise JsonGenerationError(
                    f"struttura non valida ({exc.error_count()} errori)"
                ) from exc
            check_groups(response, len(requirements))
            parsed[:] = [response]

        _, result = request_json(
            llm,
            prompt,
            schema=ConsolidationResponse,
            thinking_budget=CONSOLIDATION_THINKING_BUDGET,
            raw_file=raw_file,
            check=check,
            on_status=on_status,
        )
        return parsed[0], result

    if on_status:
        on_status(f"Confronto di {len(requirements)} requisiti tra i documenti…")
    response, result = ask()
    usages = [result.usage()]
    problems = find_violations(response, requirements)
    if problems:
        if on_status:
            on_status(f"{len(problems)} gruppi di unione non rispettano le regole: richiesta di correzione al modello…")
        corrections = [reason for reasons in problems.values() for reason in reasons]
        try:
            fixed, retry = ask(corrections)
            usages.append(retry.usage())
            fixed_problems = find_violations(fixed, requirements)
            if len(fixed_problems) <= len(problems):
                response, problems = fixed, fixed_problems
        except JsonGenerationError:
            pass  # the first answer stays: its invalid groups are dropped below
    dropped_report = []
    for index, reasons in problems.items():
        group = response.merges[index]
        refs = list(dict.fromkeys(group.requirement_refs))
        dropped_report.append(
            make_item(
                "possibile_duplicato",
                requirement=group.merged.title.strip(),
                sources=sorted({str(requirements[int(r[1:]) - 1].get("source_id") or "") for r in refs}),
                other_value=", ".join(str(requirements[int(r[1:]) - 1].get("title") or "") for r in refs),
                decision="Requisiti non uniti: restano distinti",
                reason="; ".join(r.split(": ", 1)[-1] for r in reasons),
            )
        )
    response = drop_groups(response, problems)

    merged, removed, final_of = apply_merges(requirements, response)
    data = {**requirements_data, "requirements": merged}
    report = [
        make_item(
            entry.category.value,
            # Title and document of the FINAL requirement; the model's text if the ref is unknown.
            requirement=str(
                final_of.get(entry.requirement_ref.strip(), {}).get("title") or entry.requirement
            ),
            requirement_source=str(
                final_of.get(entry.requirement_ref.strip(), {}).get("source_id") or ""
            ),
            sources=entry.sources,
            primary_value=entry.primary_value,
            other_value=entry.other_value,
            primary_source=entry.primary_source,
            other_source=entry.other_source,
            decision=entry.decision,
            reason=entry.reason,
            suggestion=entry.suggestion,
        )
        for entry in response.report
    ] + dropped_report
    return ConsolidationResult(
        data, save_json(data, json_file), len(response.merges), removed, report, " | ".join(usages)
    )
