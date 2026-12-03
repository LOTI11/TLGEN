from __future__ import annotations

import streamlit as st

from frontend.config import (
    TEST_BOOST_HELP,
    TEST_COUNT_MODE_HELP,
    TEST_COUNT_MODES,
    SCREEN_CHECKS_HELP,
    TITLES_ONLY_HELP,
    TEST_INSTRUCTIONS_HELP,
    TEST_INSTRUCTIONS_MAX_CHARS,
    TEST_INSTRUCTIONS_PLACEHOLDER,
)
from frontend.state import AppState
from frontend.ui import card


def _render_mode_selector(state: AppState) -> None:
    """Indicative (model decides) or precise (exact number) use of the test count."""
    current_label = next(
        label for label, value in TEST_COUNT_MODES.items() if value == state.test_count_mode
    )
    choice = st.segmented_control(
        "Come usare il numero",
        list(TEST_COUNT_MODES),
        default=current_label,
        required=True,
        key="test_count_mode_input",
    )
    state.test_count_mode = TEST_COUNT_MODES[choice or current_label]
    st.caption(TEST_COUNT_MODE_HELP[state.test_count_mode])


def render_test_data_card(state: AppState) -> None:
    """Number of tests, how it is used and Test Boost (part of the Initiative & Tests screen)."""
    with card("test-data"):
        st.markdown("#### Test Data")
        state.test_count = int(
            st.number_input(
                "Numero di test necessari per l'iniziativa",
                min_value=0,
                step=1,
                value=state.test_count,
                key="test_count_input",
                help="Enter at least 1.",
            )
        )
        _render_mode_selector(state)
        state.titles_only = st.toggle(
            "Only titles (without steps)",
            value=state.titles_only,
            key="titles_only_input",
            help="Only the test case titles: no steps and no description.",
        )
        st.caption(TITLES_ONLY_HELP)
        has_designs = bool(state.uploaded_ui)
        state.screen_checks = st.toggle(
            "Add screen checks (in addition to the number)",
            value=state.screen_checks and has_designs,
            key="screen_checks_input",
            disabled=not has_designs,
            help="Needs UI designs: upload them in the Documents step."
            if not has_designs
            else "One extra case per screen or variant of the UI designs.",
        )
        st.caption(SCREEN_CHECKS_HELP)
        state.test_boost = st.toggle(
            "Test Boost",
            value=state.test_boost,
            key="test_boost_input",
            disabled=state.titles_only,
            help="Off: the test cases are exported as the model generates them.",
        )
        st.caption(TEST_BOOST_HELP)


def render_test_instructions_card(state: AppState) -> None:
    """Optional free text telling the model how to set up the tests."""
    with card("test-instructions"):
        st.markdown("#### Istruzioni per i test")
        state.test_instructions = st.text_area(
            "Come impostare i test",
            value=state.test_instructions,
            max_chars=TEST_INSTRUCTIONS_MAX_CHARS,
            height=140,
            placeholder=TEST_INSTRUCTIONS_PLACEHOLDER,
            help=TEST_INSTRUCTIONS_HELP,
            key="test_instructions_input",
            label_visibility="collapsed",
        )
        st.caption(TEST_INSTRUCTIONS_HELP)
