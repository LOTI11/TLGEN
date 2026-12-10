from __future__ import annotations

import streamlit as st

from frontend.config import (
    TEST_COUNT_OFF_HELP,
    TEST_COUNT_ON_HELP,
    TEST_COUNT_TITLE,
    TEST_COUNT_TOGGLE_LABEL,
    SCREEN_CHECKS_HELP,
    TITLES_ONLY_HELP,
    TEST_INSTRUCTIONS_HELP,
    TEST_INSTRUCTIONS_TITLE,
    TEST_INSTRUCTIONS_MAX_CHARS,
    TEST_INSTRUCTIONS_PLACEHOLDER,
)
from frontend.state import AppState
from frontend.ui import card


def render_test_count_card(state: AppState) -> None:
    """"Numero di test desiderati": toggle and number (the number is used only when the toggle is on)."""
    with card("test-count-input"):
        st.markdown(f"#### {TEST_COUNT_TITLE}")
        state.test_count_enabled = st.toggle(
            TEST_COUNT_TOGGLE_LABEL,
            value=state.test_count_enabled,
            key="test_count_enabled_input",
        )
        state.test_count = int(
            st.number_input(
                "Numero di test desiderati",
                min_value=0,
                step=1,
                value=state.test_count,
                key="test_count_input",
                disabled=not state.test_count_enabled,
                help="Inserisci almeno 1.",
                label_visibility="collapsed",
            )
        )
        st.caption(TEST_COUNT_ON_HELP)
        st.caption(TEST_COUNT_OFF_HELP)


def render_test_data_card(state: AppState) -> None:
    """Core options of the generation (Initiative & Tests screen); Test Boost is the client plugin's."""
    with card("test-data"):
        st.markdown("#### Test Data")
        state.titles_only = st.toggle(
            "Solo titoli (senza step)",
            value=state.titles_only,
            key="titles_only_input",
            help="Solo i titoli dei casi di test: niente step e niente descrizione.",
        )
        st.caption(TITLES_ONLY_HELP)
        has_designs = bool(state.uploaded_ui)
        state.screen_checks = st.toggle(
            "Aggiungi verifiche delle schermate (oltre al numero)",
            value=state.screen_checks and has_designs,
            key="screen_checks_input",
            disabled=not has_designs,
            help="Servono i design UI: caricali nella schermata Documenti."
            if not has_designs
            else "Un caso in più per ogni schermata o variante dei design UI.",
        )
        st.caption(SCREEN_CHECKS_HELP)


def render_test_instructions_card(state: AppState) -> None:
    """Optional free text telling the model how to set up the tests."""
    with card("test-instructions"):
        st.markdown(f"#### {TEST_INSTRUCTIONS_TITLE}")
        state.test_instructions = st.text_area(
            "Istruzioni per la generazione delle casistiche di test",
            value=state.test_instructions,
            max_chars=TEST_INSTRUCTIONS_MAX_CHARS,
            height=140,
            placeholder=TEST_INSTRUCTIONS_PLACEHOLDER,
            help=TEST_INSTRUCTIONS_HELP,
            key="test_instructions_input",
            label_visibility="collapsed",
        )
        st.caption(TEST_INSTRUCTIONS_HELP)
