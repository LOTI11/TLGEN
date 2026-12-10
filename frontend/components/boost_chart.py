"""Grafico del Test Boost (strip plot): un punto per caso, prima e dopo il Boost.

Funzione del plugin 🧩 OneApp - Poste Italiane: usa solo il report del Boost, nessuna
dipendenza dal resto della pagina. Le linee verticali sono le soglie minime di step.
"""

from __future__ import annotations

from typing import Any

# Un colore per fase, con tinta e luminosità distinte (grigio = modello, blu = dopo il Boost).
COLOR_MODEL = "#6B7280"
COLOR_BOOST = "#2563EB"
LANE_MODEL = "Generati dal modello"
LANE_BOOST = "Dopo il Test Boost"
_GOLDEN = 0.6180339887


def _jitter(index: int, spread: float = 0.26) -> float:
    """Scarto verticale deterministico (±spread) per non sovrapporre i punti."""
    return round(((index * _GOLDEN) % 1 - 0.5) * 2 * spread, 3)


def build_boost_chart(report: dict[str, Any]) -> dict[str, Any] | None:
    """Opzione ECharts dello strip plot; None se il report non ha i dati dei casi."""
    cases = report.get("distribuzione") or []
    if not cases:
        return None
    thresholds = [b for b in report.get("buckets") or [] if "fascia" in b]

    def points(key: str, lane: int) -> list[dict[str, Any]]:
        return [
            {"name": c["caso"], "value": [c[key], lane + _jitter(i + lane * 7)]}
            for i, c in enumerate(cases)
        ]

    def marker(color: str) -> dict[str, Any]:
        return {
            "symbolSize": 11,
            "itemStyle": {"color": color, "opacity": 0.85, "borderColor": "#FFFFFF", "borderWidth": 2},
            "emphasis": {"scale": 1.4},
        }

    top = max((max(c["prima"], c["dopo"]) for c in cases), default=0)
    lines = [
        {
            "xAxis": int(b["fascia"].split()[-1]) + 1,
            "name": b["fascia"],
            "label": {"formatter": "{b}", "color": "#4B5563", "fontSize": 11},
        }
        for b in thresholds
        if b["fascia"].split()[-1].isdigit()
    ]
    return {
        "animationDuration": 500,
        "grid": {"left": 130, "right": 24, "top": 36, "bottom": 40},
        "tooltip": {"trigger": "item", "formatter": "{b}<br/>{a}: {@[0]} step"},
        "legend": {"data": [LANE_MODEL, LANE_BOOST], "top": 0, "textStyle": {"color": "#374151"}},
        "xAxis": {
            "type": "value",
            "min": 0,
            "max": top + 2,
            "name": "Step per caso",
            "nameLocation": "middle",
            "nameGap": 26,
            "splitLine": {"lineStyle": {"color": "#E5E7EB"}},
        },
        "yAxis": {
            "type": "category",
            "data": [LANE_MODEL, LANE_BOOST],
            "axisLine": {"show": False},
            "axisTick": {"show": False},
            "axisLabel": {"color": "#374151"},
        },
        "series": [
            {
                "name": LANE_MODEL,
                "type": "scatter",
                "data": points("prima", 0),
                **marker(COLOR_MODEL),
                "markLine": {
                    "silent": True,
                    "symbol": "none",
                    "lineStyle": {"type": "dashed", "color": "#9CA3AF", "width": 1},
                    "data": lines,
                },
            },
            {"name": LANE_BOOST, "type": "scatter", "data": points("dopo", 1), **marker(COLOR_BOOST)},
        ],
    }
