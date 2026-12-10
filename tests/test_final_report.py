from __future__ import annotations

import json
from datetime import datetime

from services.final_report import build_final_report, table
from services.processing_report import make_item

BOOST = json.dumps(
    {
        "buckets": [{"fascia": "Oltre 25", "obiettivo": 2, "ottenuto": 1, "percentuale": 10.0}],
        "step_reali": 10,
        "step_aggiunti": 5,
        "avvisi": ["'Caso 1': 20 step, sotto la soglia di 26"],
    }
)


def _report(**kwargs) -> str:
    base = dict(
        initiative={"name": "Abbonamenti", "id": "ONP-1"},
        test_cases_json=json.dumps({"test_cases": [{}, {}, {"origin": "screen"}]}),
        test_count_enabled=True,
        test_count=5,
        report_items=[],
        warnings=[],
        generated_at=datetime(2026, 12, 10, 9, 30),
    )
    return build_final_report(**{**base, **kwargs})


def test_report_starts_with_initiative_and_counts():
    text = _report()
    assert text.startswith("# Report finale · Abbonamenti (ONP-1)")
    assert "Generato il 10/12/2026 09:30." in text
    assert "- Desiderati: 5" in text and "- Generati dai requisiti: 2" in text
    assert "- Differenza: -3" in text and "- Totale generati: 3" in text
    assert "Nessuna problematica rilevata" in text


def test_report_sections_follow_the_priority_order():
    items = [
        make_item("errore_elaborazione", sources=["rotto.pdf"], reason="nessun testo"),
        make_item("requisito_non_coperto", requirement="Req 1", reason="poco chiaro", suggestion="Chiarire"),
        make_item("istruzione_utente", requirement="Solo 3 test", status="non_rispettata", reason="ne servono di più"),
    ]
    text = _report(report_items=items, warnings=["avviso uno"])
    positions = [
        text.index(f"## {title}")
        for title in ("Esito delle istruzioni", "Requisiti non coperti", "Errori di elaborazione", "Avvisi della generazione")
    ]
    assert positions == sorted(positions)
    assert "| Solo 3 test | Non rispettata | ne servono di più |" in text
    assert "- avviso uno" in text


def test_report_includes_the_boost_table_and_warnings():
    text = _report(boost_report_json=BOOST)
    assert "Soglie minime di step: **non rispettate**" in text
    assert "| Oltre 25 | 2 | 1 | 10.0% |" in text
    assert "sotto la soglia di 26" in text


def test_table_escapes_pipes_and_line_breaks():
    lines = table([{"A": "x|y", "B": "riga\nuno"}])
    assert lines[2] == "| x\\|y | riga uno |"
    assert table([]) == []


def test_without_requested_count_the_report_says_the_agent_decided():
    text = _report(test_count_enabled=False)
    assert "Desiderati" not in text and "Nessun numero indicato" in text
