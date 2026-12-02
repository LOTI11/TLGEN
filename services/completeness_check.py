"""Controlli di completezza sui requisiti estratti (solo codice, nessuna chiamata a Gemini).

Il modello può omettere dettagli. Qui si verifica ciò che è verificabile con certezza:

- gli identificativi tecnici presenti in un documento (chiavi Jira, percorsi API, costanti
  come ``CHANGE_PLAN``) compaiono almeno una volta nei requisiti;
- ogni documento ha prodotto almeno un requisito.

Ciò che manca viene riportato nel Report ("Informazioni non utilizzate"). Non è una prova
che il requisito sia sbagliato: è un punto da controllare.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from services.processing_report import make_item

MAX_IDS_PER_DOCUMENT = 20

# Chiave Jira/Confluence: almeno due lettere, trattino, almeno tre cifre (esclude UTF-8, ISO-8601).
_JIRA_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d{3,6}\b")
# Percorso API con almeno due segmenti (non preceduto da ':' o '/': esclude gli URL).
_API_PATH = re.compile(r"(?<![\w/:.])/(?:[A-Za-z0-9_\-{}.]+/)+[A-Za-z0-9_\-{}.]+")
# Costante in MAIUSCOLO con almeno un trattino basso (CHANGE_PLAN, IN_PROGRESS).
_CONSTANT = re.compile(r"\b[A-Z]{2,}(?:_[A-Z0-9]+)+\b")

# Sigle seguite da un numero che non sono chiavi Jira (ISO-8601, RFC-2616, SHA-256, ...).
_NOT_JIRA_PREFIXES = {"ISO", "UTF", "RFC", "SHA", "TLS", "SSL", "AES", "RSA", "HTTP", "PCI", "IEC"}

_FILE_HEADER = re.compile(r"^# FILE: (.+)$", re.MULTILINE)


def split_documents(formatted_texts: Sequence[str]) -> dict[str, str]:
    """Nome del documento -> testo, dai testi già racchiusi tra ``# FILE:`` e ``# FINE FILE:``."""
    documents: dict[str, str] = {}
    for text in formatted_texts:
        match = _FILE_HEADER.search(text)
        if match:
            documents[match.group(1).strip()] = text
    return documents


def extract_identifiers(text: str) -> list[str]:
    """Identificativi tecnici del testo, nell'ordine in cui compaiono, senza ripetizioni."""
    found: list[str] = []
    seen: set[str] = set()
    matches = [m for pattern in (_JIRA_KEY, _API_PATH, _CONSTANT) for m in pattern.finditer(text)]
    for match in sorted(matches, key=lambda m: m.start()):
        value = match.group(0).rstrip(".")
        if _JIRA_KEY.fullmatch(value) and value.split("-")[0] in _NOT_JIRA_PREFIXES:
            continue
        if value.casefold() not in seen:
            seen.add(value.casefold())
            found.append(value)
    return found


def _requirements_blob(requirements: Sequence[dict[str, Any]]) -> str:
    """Tutto il testo dei requisiti, in minuscolo e senza escape, per cercarci gli identificativi."""
    parts: list[str] = []
    for requirement in requirements:
        for value in requirement.values():
            if isinstance(value, str):
                parts.append(value)
            elif isinstance(value, list):
                parts.extend(str(item) for item in value)
    return " ".join(parts).replace("\\", "").casefold()


def check_completeness(
    formatted_texts: Sequence[str], requirements: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Voci di Report per gli identificativi non ritrovati e per i documenti senza requisiti."""
    blob = _requirements_blob(requirements)
    produced = {
        str(r.get("source_id") or "").strip().casefold()
        for r in requirements
        if str(r.get("source_id") or "").strip()
    }
    items: list[dict[str, Any]] = []
    for name, text in split_documents(formatted_texts).items():
        if name.strip().casefold() not in produced and Path(name).stem.casefold() not in {
            Path(p).stem.casefold() for p in produced
        }:
            items.append(
                make_item(
                    "non_utilizzato",
                    sources=[name],
                    decision="Nessun requisito estratto dal documento",
                    reason="Il documento non ha prodotto requisiti: verificare che contenga "
                    "requisiti funzionali e non solo un modello o riferimenti.",
                )
            )
            continue
        missing = [i for i in extract_identifiers(text) if i.casefold() not in blob]
        if missing:
            shown = missing[:MAX_IDS_PER_DOCUMENT]
            more = len(missing) - len(shown)
            items.append(
                make_item(
                    "non_utilizzato",
                    sources=[name],
                    other_value=", ".join(shown) + (f" … (+{more})" if more else ""),
                    decision="Identificativi del documento non presenti nei requisiti estratti",
                    reason="Chiavi Jira, percorsi API o costanti compaiono nel documento ma in nessun "
                    "requisito: possibile omissione del modello, da controllare.",
                )
            )
    return items
