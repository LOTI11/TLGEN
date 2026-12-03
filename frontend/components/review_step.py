from __future__ import annotations

import streamlit as st

from frontend.components.documents_step import group_badge, render_documents_table
from frontend.documents import UI_DESIGNS, USER_STORIES, selected_documents
from frontend.state import AppState
from frontend.ui import card, initiative_grid, labeled_value, step_title


def render_review_step(state: AppState) -> None:
    step_title(
        "Review",
        ":material/rule:",
        "Check the information below before generating the Test List.",
    )

    with card("review-initiative"):
        st.markdown("#### Initiative")
        for col, key, label in initiative_grid():
            labeled_value(col, label, state.initiative[key])

    with card("review-test-data"):
        st.markdown("#### Test Data")
        count_col, mode_col, titles_col, screens_col, boost_col = st.columns(5)
        labeled_value(count_col, "Numero di test necessari", str(state.test_count))
        labeled_value(mode_col, "Come usare il numero", state.test_count_mode.capitalize())
        labeled_value(titles_col, "Solo titoli (senza step)", "Attivo" if state.titles_only else "Disattivo")
        labeled_value(
            screens_col,
            "Verifiche schermate (oltre il numero)",
            "Attivo" if state.screen_checks and state.uploaded_ui else "Disattivo",
        )
        labeled_value(
            boost_col,
            "Test Boost",
            "Attivo" if state.test_boost and not state.titles_only else "Disattivo",
        )

    if state.test_instructions.strip():
        with card("review-test-instructions"):
            st.markdown("#### Istruzioni per i test")
            st.text(state.test_instructions.strip())

    with card("review-documents"):
        docs = selected_documents(state, group=USER_STORIES)
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown(f"#### Requirements · {len(docs)}")
            st.space("stretch")
            group_badge(USER_STORIES)
        if docs:
            render_documents_table(docs)
        else:
            st.caption("No requirements documents uploaded.")

    with card("review-ui"):
        designs = selected_documents(state, group=UI_DESIGNS)
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown(f"#### UI designs · {len(designs)}")
            st.space("stretch")
            group_badge(UI_DESIGNS)
        if designs:
            render_documents_table(designs)
        else:
            st.caption("No UI designs: the test cases will use the requirements only.")
