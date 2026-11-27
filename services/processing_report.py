"""Report delle problematiche individuate nell'elaborazione dei documenti.

Ogni voce è un dizionario con i campi di ``FIELDS`` (stringhe vuote se non disponibili),
raggruppabile per ``category``. Il Report viene mostrato nell'ultima schermata e salvato
in ``data/input/jsonAI/report.json``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from services.json_generation import DATA_INPUT, save_json

REPORT_JSON_FILE = DATA_INPUT / "jsonAI" / "report.json"

# Categorie: chiave (usata dal modello e nel JSON) -> (titolo, descrizione).
CATEGORIES: dict[str, tuple[str, str]] = {
    "conflitto_fonti": (
        "Conflitti tra fonti",
        "Informazioni differenti tra un documento .md e un altro documento: vale il .md.",
    ),
    "conflitto_secondari": (
        "Conflitti tra documenti secondari",
        "Informazioni incompatibili tra documenti non .md, non risolvibili con un .md.",
    ),
    "possibile_duplicato": (
        "Possibili duplicati",
        "Requisiti molto simili ma non abbastanza certi per essere uniti automaticamente.",
    ),
    "ambiguo": (
        "Informazioni ambigue",
        "Informazioni non associabili con sufficiente certezza a uno specifico requisito.",
    ),
    "non_utilizzato": (
        "Informazioni non utilizzate",
        "Informazioni dei documenti non integrate perché poco affidabili, pertinenti o coerenti.",
    ),
    "errore_elaborazione": (
        "Errori di elaborazione documenti",
        "Documenti non leggibili o senza contenuto estraibile.",
    ),
}

FIELDS = (
    "category",
    "requirement",
    "requirement_source",
    "sources",
    "primary_value",
    "other_value",
    "decision",
    "reason",
)

NO_ISSUES_TEXT = "Nessuna problematica rilevata durante l'elaborazione."


def make_item(
    category: str,
    *,
    requirement: str = "",
    requirement_source: str = "",
    sources: Sequence[str] = (),
    primary_value: str = "",
    other_value: str = "",
    decision: str = "",
    reason: str = "",
) -> dict[str, Any]:
    if category not in CATEGORIES:
        raise ValueError(f"Categoria di Report sconosciuta: {category}")
    return {
        "category": category,
        "requirement": requirement,
        "requirement_source": requirement_source,
        "sources": list(sources),
        "primary_value": primary_value,
        "other_value": other_value,
        "decision": decision,
        "reason": reason,
    }


def read_error_item(document_name: str, message: str) -> dict[str, Any]:
    return make_item(
        "errore_elaborazione",
        sources=[document_name],
        decision="Documento escluso dall'elaborazione",
        reason=message,
    )


def read_fallback_item(document_name: str, reason: str) -> dict[str, Any]:
    """PDF che Gemini non ha trascritto: letto con l'estrazione standard del testo."""
    return make_item(
        "errore_elaborazione",
        sources=[document_name],
        decision="Letto con l'estrazione standard del testo (senza Gemini): tabelle e immagini potrebbero mancare",
        reason=reason,
    )


def group_by_category(items: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Voci raggruppate per categoria, nell'ordine di ``CATEGORIES`` (solo categorie non vuote)."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for key in CATEGORIES:
        selected = [item for item in items if item.get("category") == key]
        if selected:
            grouped[key] = selected
    return grouped


def save_report(items: Sequence[dict[str, Any]], json_file: Path = REPORT_JSON_FILE) -> None:
    save_json({"issues": list(items)}, json_file)
