"""🧩 OneApp - Poste Italiane: the client-specific part of the generation settings.

Everything here belongs to the future client plugin: the initiative data and Test Boost. The
core screen only calls ``render_poste_section``; keeping the client UI in one module is what
will let it move into a plugin without touching the core.
"""

from __future__ import annotations

import streamlit as st

from frontend.config import (
    INITIATIVE_REQUIRED_NOTE,
    POSTE_PLUGIN_CAPTION,
    POSTE_PLUGIN_TITLE,
    TEST_BOOST_HELP,
)
from frontend.state import AppState
from frontend.ui import card, initiative_grid


def render_initiative_card(state: AppState) -> None:
    """Initiative data: name and ID are required, the rest is optional."""
    with card("initiative"):
        st.markdown("#### Dati iniziativa")
        st.caption(INITIATIVE_REQUIRED_NOTE)
        for col, key, label in initiative_grid(mark_required=True):
            with col:
                state.initiative[key] = st.text_input(
                    label, value=state.initiative[key], key=f"init_{key}"
                )


def render_test_boost_card(state: AppState) -> None:
    """Test Boost: completes the short cases with the steps of the client library."""
    with card("test-boost"):
        st.markdown("#### Test Boost")
        state.test_boost = st.toggle(
            "Attiva Test Boost",
            value=state.test_boost,
            key="test_boost_input",
            disabled=state.titles_only,
            help="Disattivo: i casi di test vengono esportati come li genera il modello.",
        )
        st.caption(
            "Non disponibile con l'opzione «Solo titoli»." if state.titles_only else TEST_BOOST_HELP
        )


def render_poste_section(state: AppState) -> None:
    """The whole client section, visually separated from the core settings."""
    with st.container(key="plugin-poste"):
        st.markdown(f"### {POSTE_PLUGIN_TITLE}")
        st.caption(POSTE_PLUGIN_CAPTION)
        render_initiative_card(state)
        render_test_boost_card(state)
