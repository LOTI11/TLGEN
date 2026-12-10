"""Small shared UI helpers (layout only, no state or business logic)."""

from __future__ import annotations

import re

import streamlit as st
from streamlit.delta_generator import DeltaGenerator

from frontend.config import INITIATIVE_LABELS, INITIATIVE_REQUIRED


def card(name: str) -> DeltaGenerator:
    """Bordered card; the key exposes a ``.st-key-card-<name>`` class for the CSS."""
    return st.container(border=True, key=f"card-{name}")


def step_title(title: str, icon: str, caption: str | None = None) -> None:
    st.subheader(title, icon=icon)
    if caption:
        st.caption(caption)


_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|~<>$])")


def escape_markdown(value: str) -> str:
    """Text shown literally by ``st.markdown`` (special characters escaped)."""
    return _MARKDOWN_SPECIAL.sub(lambda m: "\\" + m.group(1), value)


def labeled_value(container: DeltaGenerator, label: str, value: str) -> None:
    """Read-only 'label / value' pair; the value is shown literally (no Markdown)."""
    escaped = _MARKDOWN_SPECIAL.sub(lambda m: "\\" + m.group(1), value) if value else "—"
    with container.container(gap=None):
        st.caption(label)
        st.markdown(f"**{escaped}**")


def initiative_grid(mark_required: bool = False) -> list[tuple[DeltaGenerator, str, str]]:
    """Grid for the initiative fields: (column, state key, label).

    The required fields (name and ID) are the first row, the optional ones the second row.
    ``mark_required`` adds an asterisk to the label of the required ones.
    """
    fields = list(INITIATIVE_LABELS.items())
    required = [f for f in fields if f[0] in INITIATIVE_REQUIRED]
    optional = [f for f in fields if f[0] not in INITIATIVE_REQUIRED]
    cells: list[tuple[DeltaGenerator, str, str]] = []
    for row in (required, optional):
        for col, (key, label) in zip(st.columns(len(row), gap="large"), row):
            cells.append((col, key, f"{label} *" if mark_required and key in INITIATIVE_REQUIRED else label))
    return cells
