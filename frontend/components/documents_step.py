from __future__ import annotations

import html
import re
from pathlib import Path

import streamlit as st

from frontend.documents import (
    REQUIREMENT_GROUPS,
    UI_DESIGNS,
    DocumentGroup,
    DocumentRef,
    format_size,
    selected_documents,
)
from frontend.state import AppState
from frontend.ui import card, step_title
from services.document_inspection import DocumentInspection, inspect_document
from services.ui_pdf_check import check_ui_pdf
from services.source_origin import missing_id_warning

_FILE_ICONS = {
    ".md": ":material/description:",
    ".docx": ":material/article:",
    ".xlsx": ":material/table_chart:",
    ".png": ":material/image:",
    ".pdf": ":material/picture_as_pdf:",
}

# Per group: box title, icon, caption, badge label and badge colour. The badge tells the three
# kinds of requirements documents and the UI files apart wherever a file is listed.
_GROUP_TEXT = {
    "general": (
        "PDF, Word, Excel",
        ":material/description:",
        "Documenti dei requisiti non legati a una User Story: dei requisiti si identifica "
        "solo la fonte.",
        "PDF, Word, Excel",
        "blue",
    ),
    "jira": (
        "User Story Jira",
        ":material/task_alt:",
        "File .md (o PDF) delle User Story Jira. L'ID Jira si ricava dal nome del file "
        "(es. ONP-12345).",
        "Jira",
        "orange",
    ),
    "confluence": (
        "User Story Confluence",
        ":material/article:",
        "File .md (o PDF) delle User Story Confluence. L'ID Confluence si ricava dal nome del "
        "file (es. ONP-12345).",
        "Confluence",
        "green",
    ),
    "ui": (
        "Design UI",
        ":material/palette:",
        "Facoltativo. Schermate esportate da Figma: più file PNG e PDF vengono analizzati insieme.",
        "UI",
        "violet",
    ),
}


def _icon(name: str) -> str:
    return _FILE_ICONS.get(Path(name).suffix.lower(), ":material/draft:")


def _prefix(group: DocumentGroup) -> str:
    """Widget-key prefix of the group (one per upload box)."""
    return f"{group.key}_"


# Label of a general document: its file format, not the generic group name.
_FORMAT_LABELS = {".pdf": "PDF", ".docx": "Word", ".xlsx": "Excel"}


def group_badge(group: DocumentGroup, name: str | None = None) -> None:
    """Badge of a group; for a general document ``name`` shows its format (PDF, Word, Excel)."""
    _, icon, _, label, color = _GROUP_TEXT[group.key]
    if name is not None and group.key == "general":
        label = _FORMAT_LABELS.get(Path(name).suffix.lower(), label)
    st.badge(label, icon=icon, color=color)


def render_documents_table(docs: list[DocumentRef]) -> None:
    st.dataframe(
        [
            {
                "Documento": d.name,
                "Tipo": Path(d.name).suffix.lstrip(".").upper(),
                "Dimensione": format_size(d.size_bytes),
            }
            for d in docs
        ],
        hide_index=True,
        width="stretch",
        alt="Tabella dei documenti selezionati con tipo e dimensione",
    )


# ---------------------------------------------------------------- banner and file notes

_NOTE_GLYPHS = {"error": "!", "warning": "!"}


def _note_html(kind: str, text: str, css_class: str) -> str:
    """Single self-contained block: coloured dot with the glyph + text, vertically centred."""
    safe = html.escape(text)
    safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
    return (
        f'<div class="tl-note {css_class} {kind}" role="alert">'
        f'<span class="tl-note-dot" aria-hidden="true">{_NOTE_GLYPHS[kind]}</span>'
        f'<span class="tl-note-text">{safe}</span></div>'
    )


def _banner(key: str, text: str) -> None:
    """Soft red notice for a missing kind of document (styled in styles.css)."""
    st.html(_note_html("error", text, "tl-banner"))


def _file_note(container, kind: str, key: str, text: str) -> None:
    """Problem of a single file ("error" or "warning"), readable but not dominant."""
    container.html(_note_html(kind, text, "tl-filenote"))


def _ui_pdf_problem(state: AppState, doc: DocumentRef) -> str | None:
    """Message when a PDF uploaded as UI design has no images or vector graphics (checked once)."""
    if Path(doc.name).suffix.lower() != ".pdf":
        return None
    key = f"ui:{doc.name}"
    if key not in state.inspections:
        state.inspections[key] = check_ui_pdf(UI_DESIGNS.uploaded(state)[doc.name])
    return state.inspections[key].message or None


# ---------------------------------------------------------------- input boxes


def _uploader_key(state: AppState, group: DocumentGroup) -> str:
    return f"{_prefix(group)}uploader_{getattr(state, group.nonce_attr)}"


def _store_uploads(state: AppState, group: DocumentGroup) -> None:
    files = st.session_state.get(_uploader_key(state, group)) or []
    uploaded = group.uploaded(state)
    for f in files:
        uploaded[f.name] = f.getvalue()
        if group.origin is not None:  # the box a file is dropped into decides its origin
            state.document_origins[f.name] = group.origin.value
        state.inspections.pop(f.name, None)  # a new file with the same name: check it again
        state.inspections.pop(f"ui:{f.name}", None)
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
            f"Carica {title.lower()} (" + ", ".join(f".{e}" for e in group.extensions) + ")",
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
    if group.is_requirements:
        state.document_origins.pop(ref.name, None)
        state.inspections.pop(ref.name, None)
    else:
        state.inspections.pop(f"ui:{ref.name}", None)


def _inspection(state: AppState, group: DocumentGroup, doc: DocumentRef) -> DocumentInspection | None:
    """Local check of a requirements document (computed once, right after the upload)."""
    if not group.is_requirements:
        return None
    if doc.name not in state.inspections:
        state.inspections[doc.name] = inspect_document(doc.name, group.uploaded(state)[doc.name])
    return state.inspections[doc.name]


def _render_selected_rows(state: AppState, group: DocumentGroup, docs: list[DocumentRef]) -> None:
    for index, doc in enumerate(docs):
        with st.container(key=f"docrow-{_prefix(group)}selected-{index}"):
            name_col, info_col, btn_col = st.columns([6, 3, 1.6], vertical_alignment="center")
            name_col.write(f"{_icon(doc.name)} {doc.name}")
            note_key = f"{_prefix(group)}{index}"
            inspection = _inspection(state, group, doc)
            if inspection is not None and inspection.summary:
                name_col.caption(inspection.summary)
            if group.origin is not None and (warning := missing_id_warning(doc.name, group.origin)):
                _file_note(name_col, "warning", f"{note_key}-id", warning)
            if inspection is not None:
                if inspection.error:
                    _file_note(name_col, "error", f"{note_key}-err", f"{inspection.error} Verrà escluso.")
                for n, warning in enumerate(inspection.warnings):
                    _file_note(name_col, "warning", f"{note_key}-w{n}", warning)
            if group is UI_DESIGNS and (problem := _ui_pdf_problem(state, doc)):
                _file_note(name_col, "warning", f"{note_key}-ui", problem)
            with info_col, st.container(horizontal=True, vertical_alignment="center"):
                group_badge(group, doc.name)
                st.caption(format_size(doc.size_bytes))
            btn_col.button(
                "Rimuovi",
                key=f"{_prefix(group)}rm_upload_{doc.name}",
                icon=":material/close:",
                type="tertiary",
                help=f"Rimuovi {doc.name}",
                on_click=_remove,
                args=(state, group, doc),
            )


def _render_selected(state: AppState) -> None:
    designs = selected_documents(state, group=UI_DESIGNS)
    by_group = [(group, selected_documents(state, group=group)) for group in REQUIREMENT_GROUPS]
    total = sum(len(docs) for _, docs in by_group)
    with card("selected"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown("#### Documenti selezionati")
            st.space("stretch")
            for group, docs in by_group:
                _, icon, _, label, color = _GROUP_TEXT[group.key]
                st.badge(f"{len(docs)} {label}", icon=icon, color=color if docs else "gray")
            st.badge(
                f"{len(designs)} design UI",
                icon=":material/palette:",
                color="violet" if designs else "gray",
            )
        if not total and not designs:
            st.caption("Nessun documento caricato. Carica almeno un documento di requisiti.")
            return
        for group, docs in by_group:
            _render_selected_rows(state, group, docs)
        _render_selected_rows(state, UI_DESIGNS, designs)


def render_documents_step(state: AppState) -> None:
    step_title(
        "Documenti",
        ":material/folder_open:",
        "Carica i documenti dei requisiti (generali, User Story Jira, User Story Confluence) e, "
        "facoltativamente, i design UI usati per generare la Test List.",
    )
    if state.documents_checked and not state.uploaded_documents:
        _banner(
            "requirements",
            "**Nessun documento di requisiti.** Carica almeno un documento generale o una "
            "User Story Jira o Confluence: senza requisiti non si può generare la Test List.",
        )
    if state.documents_checked and not state.uploaded_ui:
        _banner(
            "ui",
            "**Nessun design UI.** Senza design i casi di test useranno solo i requisiti.",
        )
    columns = st.columns(len(REQUIREMENT_GROUPS), gap="large")
    for column, group in zip(columns, REQUIREMENT_GROUPS):
        with column:
            _render_input_box(state, group)
    _render_input_box(state, UI_DESIGNS)
    # Drawn after the boxes so it reflects the uploads of this run.
    _render_selected(state)
