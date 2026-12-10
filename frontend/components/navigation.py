from __future__ import annotations

import streamlit as st

from frontend.actions import on_generate_clicked
from frontend.config import PROGRESS_STEP, REVIEW_STEP
from frontend.state import AppState, go_to
from frontend.validation import validate_step


def render_navigation(state: AppState, locked: bool = False) -> None:
    """Barra Indietro / Continua / Genera. ``locked`` disattiva Indietro (generazione in corso)."""
    st.space("small")
    has_next = state.step != PROGRESS_STEP
    alignment = "distribute" if has_next else "left"
    errors: list[str] = []

    with st.container(
        horizontal=True, horizontal_alignment=alignment, vertical_alignment="center"
    ):
        # A different key while locked: the same slot is redrawn once the run ends.
        if st.button(
            "Indietro",
            icon=":material/arrow_back:",
            key="btn_back_locked" if locked else "btn_back",
            disabled=state.step == 0 or locked,
            help="Disponibile al termine della generazione." if locked else None,
        ):
            go_to(state.step - 1)
            st.rerun()

        if state.step == REVIEW_STEP:
            st.button(
                "Genera la Test List",
                icon=":material/auto_awesome:",
                key="btn_generate",
                type="primary",
                on_click=on_generate_clicked,
            )
        elif has_next and st.button(
            "Continua",
            icon=":material/arrow_forward:",
            icon_position="right",
            key="btn_continue",
            type="primary",
        ):
            errors = validate_step(state, state.step)
            if not errors:
                state.documents_checked = False
                go_to(state.step + 1)
                st.rerun()
            if state.step == 0 and not state.documents_checked:
                state.documents_checked = True
                st.rerun()  # redraw the screen: the notices about what is missing appear now

    if state.step == 0 and state.documents_checked and not errors:
        errors = validate_step(state, 0)

    if errors:
        st.error(
            "\n".join(f"- {message}" for message in errors),
            title="Completa le informazioni obbligatorie",
            icon=":material/error:",
        )
