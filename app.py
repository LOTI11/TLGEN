"""Entry point: streamlit run app.py"""

from __future__ import annotations

import streamlit as st

from frontend.actions import is_generating
from frontend.components.documents_step import render_documents_step
from frontend.components.header import render_header, render_stepper
from frontend.components.navigation import render_navigation
from frontend.components.progress_step import render_progress_step
from frontend.components.review_step import render_review_step
from frontend.components.setup_step import render_setup_step
from frontend.config import APP_TITLE, PROGRESS_STEP
from frontend.state import get_state
from frontend.styles import inject_css

STEP_RENDERERS = (
    render_documents_step,
    render_setup_step,
    render_review_step,
    render_progress_step,
)


def main() -> None:
    st.set_page_config(
        page_title=APP_TITLE, page_icon=":material/checklist:", layout="wide"
    )
    inject_css()
    state = get_state()
    render_header()
    render_stepper(state.step)
    # Two alternating slots: consecutive screens never share a position. A container
    # drawn over the previous screen's container inherits its elements (shown as stale
    # until the script ends, i.e. for the whole generation); the slot of the previous
    # screen is instead replaced by an empty element, which wipes it at once.
    slots = (st.empty(), st.empty())
    with slots[state.step % 2].container(key=f"step-{state.step}"):
        # The key changes with the step so the CSS can replay a soft entrance animation.
        body = st.container(key=f"step-body-{state.step}")
        nav = st.empty()  # reserved below the body so it can be redrawn after a run

    # Validation needs the values written by the widgets of this run. On the last screen
    # the body starts the pipeline thread, so Back is locked only while it is running.
    with body:
        STEP_RENDERERS[state.step](state)
    with nav.container():
        render_navigation(state, locked=state.step == PROGRESS_STEP and is_generating(state))


main()
