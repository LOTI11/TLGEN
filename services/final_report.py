"""Report testuale finale (Markdown) dell'elaborazione, scaricabile a fine generazione.

Funzione pura: riceve i dati già calcolati dalla pipeline e restituisce il testo. Non
legge file né stato dell'applicazione.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from services.processing_report import CATEGORIES, NO_ISSUES_TEXT, group_by_category, report_rows

REPORT_FILE_NAME = "report_finale.md"
REPORT_MIME_TYPE = "text/markdown"
_CONFLICT_CATEGORIES = ("conflitto_fonti", "conflitto_secondari")
_FIRST_SECTIONS = ("istruzione_utente", "requisito_non_coperto", *_CONFLICT_CATEGORIES)


def _clean(value: Any) -> str:
    """Testo adatto a una cella di tabella Markdown."""
    return " ".join(str(value).split()).replace("|", "\\|")


def table(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Tabella Markdown dalle righe (stesse chiavi); lista vuota se non ci sono righe."""
    if not rows:
        return []
    headers = list(rows[0])
    lines = [
        "| " + " | ".join(_clean(h) for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines += ["| " + " | ".join(_clean(row.get(h, "")) for h in headers) + " |" for row in rows]
    return lines + [""]


def _counts(test_cases_json: str) -> tuple[int, int] | None:
    try:
        items = json.loads(test_cases_json).get("test_cases")
    except (ValueError, AttributeError):
        return None
    if not isinstance(items, list):
        return None
    screens = sum(1 for item in items if isinstance(item, dict) and item.get("origin") == "screen")
    return len(items) - screens, screens


def _tests_section(
    test_cases_json: str, enabled: bool, requested: int
) -> list[str]:
    counts = _counts(test_cases_json)
    if counts is None:
        return []
    generated, screens = counts
    lines = ["## Numero di test", ""]
    if enabled:
        lines.append(f"- Desiderati: {requested}")
    lines.append(f"- Generati dai requisiti: {generated}")
    if enabled:
        lines.append(f"- Differenza: {generated - requested:+d}")
    else:
        lines.append("- Nessun numero indicato: l'agente ha deciso quanti test servono per coprire i requisiti.")
    if screens:
        lines += [f"- Verifiche schermate: {screens}", f"- Totale generati: {generated + screens}"]
    return lines + [""]


def _boost_section(boost: Mapping[str, Any] | None) -> list[str]:
    if not boost:
        return []
    buckets = boost.get("buckets") or []
    warnings = boost.get("avvisi") or []
    met = all(b["ottenuto"] >= b["obiettivo"] for b in buckets) and not warnings
    lines = [
        "## Test Boost",
        "",
        f"Soglie minime di step: **{'rispettate' if met else 'non rispettate'}**. "
        f"Step generati dal modello: {boost.get('step_reali', 0)}; step aggiunti: {boost.get('step_aggiunti', 0)}.",
        "",
    ]
    bands = boost.get("fasce_esclusive") or []
    if bands:
        lines += table(
            [{"Step per caso": b["fascia"], "Casi": b["casi"], "Quota": f"{b['percentuale']:.1f}%"} for b in bands]
        )
        lines += ["Soglie minime (un caso conta in tutte le soglie che raggiunge):", ""]
    lines += table(
        [
            {
                "Soglia": b["fascia"],
                "Minimo richiesto": b["obiettivo"],
                "Ottenuti": b["ottenuto"],
                "Quota": f"{b['percentuale']:.1f}%",
            }
            for b in buckets
        ]
    )
    if warnings:
        lines += ["Avvisi del Test Boost:", "", *[f"- {_clean(w)}" for w in warnings], ""]
    return lines


def build_final_report(
    *,
    initiative: Mapping[str, str],
    test_cases_json: str,
    test_count_enabled: bool,
    test_count: int,
    report_items: Sequence[dict[str, Any]],
    warnings: Sequence[str],
    boost_report_json: str = "",
    generated_at: datetime | None = None,
) -> str:
    """Report finale in Markdown: numeri, istruzioni, requisiti non coperti, conflitti, Boost."""
    when = (generated_at or datetime.now()).strftime("%d/%m/%Y %H:%M")
    name = initiative.get("name") or "iniziativa"
    ident = initiative.get("id") or ""
    lines = [f"# Report finale · {name}" + (f" ({ident})" if ident else ""), "", f"Generato il {when}.", ""]
    lines += _tests_section(test_cases_json, test_count_enabled, test_count)

    grouped = group_by_category(list(report_items))
    ordered = [k for k in _FIRST_SECTIONS if k in grouped] + [k for k in grouped if k not in _FIRST_SECTIONS]
    if not ordered:
        lines += ["## Segnalazioni", "", NO_ISSUES_TEXT, ""]
    for key in ordered:
        title, description = CATEGORIES[key]
        lines += [f"## {title} ({len(grouped[key])})", "", description, ""]
        lines += table(report_rows(key, grouped[key]))

    if warnings:
        lines += ["## Avvisi della generazione", "", *[f"- {_clean(w)}" for w in warnings], ""]
    try:
        boost = json.loads(boost_report_json) if boost_report_json else None
    except ValueError:
        boost = None
    lines += _boost_section(boost)
    return "\n".join(lines).rstrip("\n") + "\n"
