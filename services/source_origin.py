"""Origine dei documenti di requisiti: generale, User Story Jira o User Story Confluence.

L'origine la decide il canale di caricamento scelto dall'utente (non l'estensione del file) e
determina come si valorizzano ``source``, ``jira_id`` e ``confluence_id`` dei requisiti. Gli
identificativi si ricavano dal nome del file (es. ``ONP-35194- CAMBIO PIANO.md`` -> ``ONP-35194``);
se il nome non ne contiene uno il campo resta vuoto e viene prodotto un avviso.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from enum import Enum
from typing import Any


class SourceOrigin(str, Enum):
    GENERALE = "generale"
    JIRA = "jira"
    CONFLUENCE = "confluence"


# Etichetta italiana mostrata all'utente e valore del campo ``source`` dei requisiti.
ORIGIN_LABELS: dict[SourceOrigin, str] = {
    SourceOrigin.GENERALE: "Documento generale",
    SourceOrigin.JIRA: "User Story Jira",
    SourceOrigin.CONFLUENCE: "User Story Confluence",
}
ORIGIN_SOURCE_VALUES: dict[SourceOrigin, str] = {
    SourceOrigin.GENERALE: "GENERALE",
    SourceOrigin.JIRA: "JIRA",
    SourceOrigin.CONFLUENCE: "CONFLUENCE",
}
# Campo del requisito che contiene l'ID della User Story, per origine.
ORIGIN_ID_FIELDS: dict[SourceOrigin, str] = {
    SourceOrigin.JIRA: "jira_id",
    SourceOrigin.CONFLUENCE: "confluence_id",
}

# Chiave tipo ONP-35194; il nome file può avere spazi dopo il trattino ("ONP- 41080").
_ID_PATTERN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,10})-\s?(\d+)(?!\d)")


def parse_origin(value: str | None) -> SourceOrigin:
    try:
        return SourceOrigin(value)
    except ValueError:
        return SourceOrigin.GENERALE


def story_id_from_filename(name: str) -> str | None:
    """ID della User Story ricavato dal nome del file (``None`` se assente)."""
    match = _ID_PATTERN.search(name)
    return f"{match.group(1).upper()}-{match.group(2)}" if match else None


def missing_id_warning(name: str, origin: SourceOrigin) -> str | None:
    """Avviso per una User Story il cui nome file non contiene l'ID (``None`` se tutto ok)."""
    if origin not in ORIGIN_ID_FIELDS or story_id_from_filename(name):
        return None
    return (
        f"Nome file senza ID {ORIGIN_LABELS[origin].removeprefix('User Story ')} "
        "(es. ONP-12345): il campo ID resterà vuoto."
    )


def apply_origins(
    requirements: Sequence[dict[str, Any]], origins: Mapping[str, str]
) -> list[tuple[str, SourceOrigin]]:
    """Imposta ``source`` e l'ID Jira/Confluence di ogni requisito in base al documento d'origine.

    ``origins`` associa il nome del documento (``source_id`` del requisito) alla sua origine.
    Modifica i requisiti sul posto. Restituisce le User Story senza ID nel nome del file
    (nome, origine), da segnalare nel Report.
    """
    missing: dict[str, SourceOrigin] = {}
    for requirement in requirements:
        name = str(requirement.get("source_id") or "")
        origin = parse_origin(origins.get(name))
        requirement["source"] = ORIGIN_SOURCE_VALUES[origin]
        field = ORIGIN_ID_FIELDS.get(origin)
        if field is None:
            continue
        story_id = story_id_from_filename(name)
        if story_id:
            requirement[field] = story_id
        elif not requirement.get(field):  # l'ID trovato dal modello nel testo vale come ripiego
            missing[name] = origin
    return list(missing.items())
