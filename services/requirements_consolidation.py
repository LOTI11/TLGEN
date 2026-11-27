"""Consolidamento dei requisiti: unisce quelli simili provenienti da documenti diversi.

Dopo l'estrazione, PDF, Word, Excel e Markdown sono tutti documenti alla pari. Il modello
individua i requisiti che descrivono lo stesso comportamento e propone il testo unito;
il codice applica le unioni (un requisito per gruppo, metadati del documento prioritario)
e raccoglie le voci del Report. Il requisito unito conserva in ``merged_from`` i documenti
da cui proviene; i requisiti non toccati restano identici.
"""

from __future__ import annotations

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


def _is_markdown(requirement: dict[str, Any]) -> bool:
    return str(requirement.get("source_id") or "").lower().endswith(".md")


def check_groups(response: ConsolidationResponse, count: int) -> None:
    """Le unioni devono riferirsi a requisiti esistenti, ognuno in un solo gruppo."""
    valid = {_ref(i) for i in range(count)}
    used: set[str] = set()
    for group in response.merges:
        refs = group.requirement_refs
        if len(set(refs)) < 2:
            raise JsonGenerationError("un'unione deve riguardare almeno due requisiti diversi")
        unknown = [r for r in refs if r not in valid]
        if unknown:
            raise JsonGenerationError(f"riferimenti inesistenti: {', '.join(unknown)}")
        if used & set(refs):
            raise JsonGenerationError("un requisito compare in più unioni")
        used |= set(refs)
        if not group.merged.title.strip() or not group.merged.description.strip():
            raise JsonGenerationError("requisito unito senza titolo o descrizione")


def apply_merges(
    requirements: list[dict[str, Any]], response: ConsolidationResponse
) -> tuple[list[dict[str, Any]], int, dict[str, dict[str, Any]]]:
    """Requisiti dopo le unioni (stesso ordine), numero di assorbiti e riferimento → requisito finale.

    Il terzo valore dice, per ogni riferimento originale (R1, ...), quale requisito
    finale lo contiene (lui stesso se non è stato unito).

    Il requisito unito prende i metadati (ID, source_id, source_reference, ...) del
    documento prioritario, cioè il primo ``.md`` del gruppo, altrimenti il primo; la
    posizione è quella del primo requisito del gruppo.
    """
    index_of = {_ref(i): i for i in range(len(requirements))}
    replacement: dict[int, dict[str, Any]] = {}
    absorbed: set[int] = set()
    final_of: dict[str, dict[str, Any]] = {}
    for group in response.merges:
        members = sorted(index_of[r] for r in group.requirement_refs)
        primary = next((i for i in members if _is_markdown(requirements[i])), members[0])
        merged = dict(requirements[primary])
        for field_name in _MERGED_FIELDS:
            merged[field_name] = getattr(group.merged, field_name)
        merged["merged_from"] = [
            {
                "source_id": requirements[i].get("source_id"),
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
    """Unisce i requisiti simili di documenti diversi; salva il JSON aggiornato."""
    requirements: list[dict[str, Any]] = list(requirements_data.get("requirements") or [])
    save_json(requirements_data, pre_file)
    payload = [
        {"ref": _ref(i), **{k: r.get(k) for k in _PAYLOAD_FIELDS}}
        for i, r in enumerate(requirements)
    ]
    prompt = build_consolidation_prompt(payload, output_file=prompt_file)
    if on_status:
        on_status(f"Comparing {len(requirements)} requirements across documents…")

    parsed: list[ConsolidationResponse] = []

    def check(data: Any) -> None:
        try:
            response = ConsolidationResponse.model_validate(data)
        except ValidationError as exc:
            raise JsonGenerationError(f"struttura non valida ({exc.error_count()} errori)") from exc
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
    response = parsed[0]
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
            decision=entry.decision,
            reason=entry.reason,
        )
        for entry in response.report
    ]
    return ConsolidationResult(
        data, save_json(data, json_file), len(response.merges), removed, report, result.usage()
    )
