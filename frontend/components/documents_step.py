from __future__ import annotations

from pathlib import Path

import streamlit as st

from frontend.documents import (
    UI_DESIGNS,
    USER_STORIES,
    DocumentGroup,
    DocumentRef,
    format_size,
    selected_documents,
)
from frontend.state import AppState
from frontend.ui import card, step_title
from services.document_inspection import DocumentInspection, inspect_document

_FILE_ICONS = {
    ".md": ":material/description:",
    ".docx": ":material/article:",
    ".xlsx": ":material/table_chart:",
    ".png": ":material/image:",
    ".pdf": ":material/picture_as_pdf:",
}

# Per group: box title, icon, caption, badge label and badge colour. The badge tells the
# requirements files from the UI files wherever a file is listed.
_GROUP_TEXT = {
    "stories": (
        "Requirements",
        ":material/description:",
        "Required. The functional source of the requirements and of the test cases "
        "(Markdown, PDF, Word and Excel documents are treated alike).",
        "Requirements",
        "blue",
    ),
    "ui": (
        "UI designs",
        ":material/palette:",
        "Optional. Screens exported from Figma: several PNG and PDF files are analyzed together.",
        "UI",
        "violet",
    ),
}


def _icon(name: str) -> str:
    return _FILE_ICONS.get(Path(name).suffix.lower(), ":material/draft:")


def _prefix(group: DocumentGroup) -> str:
    """Widget-key prefix: none for the requirements, ``ui_`` for the UI designs."""
    return "" if group is USER_STORIES else f"{group.key}_"


def group_badge(group: DocumentGroup) -> None:
    _, icon, _, label, color = _GROUP_TEXT[group.key]
    st.badge(label, icon=icon, color=color)


def render_documents_table(docs: list[DocumentRef]) -> None:
    st.dataframe(
        [
            {
                "Document": d.name,
                "Type": Path(d.name).suffix.lstrip(".").upper(),
                "Size": format_size(d.size_bytes),
            }
            for d in docs
        ],
        hide_index=True,
        width="stretch",
        alt="Table of the selected documents with type and size",
    )


# ---------------------------------------------------------------- input boxes


def _uploader_key(state: AppState, group: DocumentGroup) -> str:
    return f"{_prefix(group)}uploader_{getattr(state, group.nonce_attr)}"


def _store_uploads(state: AppState, group: DocumentGroup) -> None:
    files = st.session_state.get(_uploader_key(state, group)) or []
    uploaded = group.uploaded(state)
    for f in files:
        uploaded[f.name] = f.getvalue()
        state.inspections.pop(f.name, None)  # a new file with the same name: check it again
    # Reset the widget; the files now live in the state and in the selected list.
    setattr(state, group.nonce_attr, getattr(state, group.nonce_attr) + 1)


def _render_input_box(state: AppState, group: DocumentGroup) -> None:
    title, icon, caption, _, _ = _GROUP_TEXT[group.key]
    with card(f"{_prefix(group)}input"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown(f"#### {icon} {title}")
            st.space("stretch")
            group_badge(group)
        st.caption(caption)
        st.file_uploader(
            f"Upload {title.lower()} (" + ", ".join(f".{e}" for e in group.extensions) + ")",
            type=list(group.extensions),
            accept_multiple_files=True,
            key=_uploader_key(state, group),
            on_change=_store_uploads,
            args=(state, group),
        )


# ---------------------------------------------------------------- selected list


def _remove(state: AppState, group: DocumentGroup, ref: DocumentRef) -> None:
    """Callback of the Remove button: drop an uploaded document."""
    group.uploaded(state).pop(ref.name, None)
    if group is USER_STORIES:
        state.inspections.pop(ref.name, None)


def _inspection(state: AppState, group: DocumentGroup, doc: DocumentRef) -> DocumentInspection | None:
    """Local check of a requirements document (computed once, right after the upload)."""
    if group is not USER_STORIES:
        return None
    if doc.name not in state.inspections:
        state.inspections[doc.name] = inspect_document(doc.name, group.uploaded(state)[doc.name])
    return state.inspections[doc.name]


def _render_selected_rows(state: AppState, group: DocumentGroup, docs: list[DocumentRef]) -> None:
    for index, doc in enumerate(docs):
        with st.container(key=f"docrow-{_prefix(group)}selected-{index}"):
            name_col, info_col, btn_col = st.columns([6, 3, 1.6], vertical_alignment="center")
            name_col.write(f"{_icon(doc.name)} {doc.name}")
            inspection = _inspection(state, group, doc)
            if inspection is not None:
                if inspection.summary:
                    name_col.caption(inspection.summary)
                if inspection.error:
                    name_col.caption(f":red[:material/error:] {inspection.error} It will be left out.")
                for warning in inspection.warnings:
                    name_col.caption(f":orange[:material/warning:] {warning}")
            with info_col, st.container(horizontal=True, vertical_alignment="center"):
                group_badge(group)
                st.caption(format_size(doc.size_bytes))
            btn_col.button(
                "Remove",
                key=f"{_prefix(group)}rm_upload_{doc.name}",
                icon=":material/close:",
                type="tertiary",
                help=f"Remove {doc.name}",
                on_click=_remove,
                args=(state, group, doc),
            )


def _render_selected(state: AppState) -> None:
    stories = selected_documents(state, group=USER_STORIES)
    designs = selected_documents(state, group=UI_DESIGNS)
    with card("selected"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown("#### Selected documents")
            st.space("stretch")
            st.badge(
                f"{len(stories)} requirements {'document' if len(stories) == 1 else 'documents'}",
                icon=":material/description:",
                color="blue" if stories else "gray",
            )
            st.badge(
                f"{len(designs)} UI {'design' if len(designs) == 1 else 'designs'}",
                icon=":material/palette:",
                color="violet" if designs else "gray",
            )
        if not stories and not designs:
            st.caption("No documents uploaded. Upload at least one requirements document.")
            return
        _render_selected_rows(state, USER_STORIES, stories)
        _render_selected_rows(state, UI_DESIGNS, designs)
        if not designs:
            st.caption("No UI designs: the test cases will use the requirements only.")


def render_documents_step(state: AppState) -> None:
    step_title(
        "Documents",
        ":material/folder_open:",
        "Upload the requirements documents and, optionally, the UI designs used to generate the Test List.",
    )
    stories_col, ui_col = st.columns(2, gap="large")
    with stories_col:
        _render_input_box(state, USER_STORIES)
    with ui_col:
        _render_input_box(state, UI_DESIGNS)
    # Drawn after the boxes so it reflects the uploads of this run.
    _render_selected(state)
