from __future__ import annotations

import streamlit as st

from frontend.state import AppState
from frontend.ui import card, initiative_grid


def render_initiative_card(state: AppState) -> None:
    """Initiative fields (part of the Initiative & Tests screen)."""
    with card("initiative"):
        st.markdown("#### Initiative")
        for col, key, label in initiative_grid():
            with col:
                state.initiative[key] = st.text_input(
                    label, value=state.initiative[key], key=f"init_{key}"
                )
