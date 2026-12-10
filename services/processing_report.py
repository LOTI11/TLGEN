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
        "Conflitti risolti per priorità",
        "Informazioni incompatibili tra fonti di livello diverso: vale la fonte più prioritaria "
        "(Confluence > Jira > documenti generali).",
    ),
    "conflitto_secondari": (
        "Conflitti non risolti",
        "Informazioni incompatibili tra fonti dello stesso livello: nessuna scelta automatica, "
        "il valore contestato non è stato inserito nel requisito.",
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
    "requisito_non_coperto": (
        "Requisiti non coperti",
        "Requisiti per cui non è stato generato nessun caso di test (poco chiari o incompleti).",
    ),
    "istruzione_utente": (
        "Esito delle istruzioni dell'utente",
        "Ogni istruzione scritta per la generazione dei casi, con l'esito: rispettata, "
        "parzialmente rispettata, non rispettata o non verificata.",
    ),
    "avviso_fonte": (
        "Avvisi sulle fonti",
        "User Story il cui nome file non contiene l'ID Jira o Confluence: il campo resta vuoto.",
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
    "primary_source",
    "other_source",
    "decision",
    "reason",
    "suggestion",
    "status",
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
    primary_source: str = "",
    other_source: str = "",
    decision: str = "",
    reason: str = "",
    suggestion: str = "",
    status: str = "",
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
        "primary_source": primary_source,
        "other_source": other_source,
        "decision": decision,
        "reason": reason,
        "suggestion": suggestion,
        "status": status,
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


# Esiti delle istruzioni utente (status del report) -> testo mostrato.
_INSTRUCTION_STATUS = {
    "rispettata": "Rispettata",
    "parziale": "Parzialmente rispettata",
    "non_rispettata": "Non rispettata",
    "non_verificata": "Non verificata",
}

# Colonne della tabella di ogni categoria: (intestazione, campo della voce). I campi
# vuoti in tutte le righe non vengono mostrati.
_CONFLICT_COLUMNS = (
    ("Requisito", "requirement"),
    ("Fonte del requisito", "requirement_source"),
    ("Valore prioritario", "primary_value"),
    ("Altro valore", "other_value"),
    ("Documenti coinvolti", "sources"),
    ("Decisione", "decision"),
    ("Motivazione", "reason"),
)
_COLUMNS_BY_CATEGORY = {
    "conflitto_fonti": _CONFLICT_COLUMNS,
    "conflitto_secondari": _CONFLICT_COLUMNS,
    "requisito_non_coperto": (
        ("Requisito", "requirement"),
        ("Fonte", "requirement_source"),
        ("Motivo", "reason"),
        ("Suggerimento", "suggestion"),
    ),
    "istruzione_utente": (
        ("Istruzione", "requirement"),
        ("Esito", "status"),
        ("Motivazione", "reason"),
        ("Suggerimento", "suggestion"),
    ),
}
_DEFAULT_COLUMNS = (
    ("Requisito", "requirement"),
    ("Fonte del requisito", "requirement_source"),
    ("Documenti coinvolti", "sources"),
    ("Decisione", "decision"),
    ("Motivazione", "reason"),
    ("Suggerimento", "suggestion"),
)


def _cell(item: dict, field_name: str) -> str:
    value = item.get(field_name)
    if field_name == "sources":
        return ", ".join(value or [])
    if field_name == "status":
        return _INSTRUCTION_STATUS.get(str(value), str(value or ""))
    return str(value or "")


def report_rows(category: str, items: list[dict]) -> list[dict[str, str]]:
    """Righe della tabella di una categoria: tutte le voci, solo le colonne con contenuto."""
    columns = _COLUMNS_BY_CATEGORY.get(category, _DEFAULT_COLUMNS)
    used = [(label, name) for label, name in columns if any(_cell(i, name) for i in items)]
    return [{label: _cell(item, name) for label, name in used} for item in items]
