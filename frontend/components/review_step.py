from __future__ import annotations

import streamlit as st

from frontend.components.documents_step import group_badge, render_documents_table
from frontend.documents import REQUIREMENT_GROUPS, REQUIREMENTS, UI_DESIGNS, selected_documents
from frontend.state import AppState
from frontend.ui import card, initiative_grid, labeled_value, step_title


def render_review_step(state: AppState) -> None:
    step_title(
        "Revisione",
        ":material/rule:",
        "Controlla le informazioni qui sotto prima di generare la Test List.",
    )

    with card("review-initiative"):
        st.markdown("#### 🧩 Dati iniziativa")
        for col, key, label in initiative_grid():
            labeled_value(col, label, state.initiative[key])

    with card("review-test-data"):
        st.markdown("#### Test Data")
        count_col, titles_col, screens_col, boost_col = st.columns(4)
        labeled_value(
            count_col,
            "Numero di test desiderati",
            str(state.test_count) if state.test_count_enabled else "Deciso dall'agente",
        )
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
            st.markdown("#### Istruzioni per la generazione delle casistiche di test")
            st.text(state.test_instructions.strip())

    with card("review-documents"):
        docs = selected_documents(state, group=REQUIREMENTS)
        st.markdown(f"#### Requisiti · {len(docs)}")
        for group in REQUIREMENT_GROUPS:
            group_docs = selected_documents(state, group=group)
            if group_docs:
                group_badge(group)
                render_documents_table(group_docs)
        if not docs:
            st.caption("Nessun documento di requisiti caricato.")

    with card("review-ui"):
        designs = selected_documents(state, group=UI_DESIGNS)
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown(f"#### Design UI · {len(designs)}")
            st.space("stretch")
            group_badge(UI_DESIGNS)
        if designs:
            render_documents_table(designs)
        else:
            st.caption("Nessun design UI: i casi di test useranno solo i requisiti.")
