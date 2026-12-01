"""Document helpers (uploaded files only, no parsing).

Two groups of documents are handled the same way: the requirements documents
(``.md``, ``.pdf``, ``.docx``, ``.xlsx``; required) and the UI designs exported from
Figma (``.png``/``.pdf``; optional). The files are uploaded by the user and kept in the
session state; nothing is read from the project folders.
"""

from __future__ import annotations

from dataclasses import dataclass

from frontend.config import SUPPORTED_EXTENSIONS, UI_EXTENSIONS
from frontend.state import AppState


@dataclass(frozen=True)
class DocumentRef:
    """A document uploaded by the user."""

    name: str
    size_bytes: int


@dataclass(frozen=True)
class DocumentGroup:
    """One kind of input document: its formats and its state fields."""

    key: str  # "stories" | "ui"; also the prefix of the widget keys
    extensions: tuple[str, ...]
    uploaded_attr: str  # AppState field: uploaded files (name -> bytes)
    nonce_attr: str  # AppState field: resets the file uploader widget

    def uploaded(self, state: AppState) -> dict[str, bytes]:
        return getattr(state, self.uploaded_attr)


USER_STORIES = DocumentGroup("stories", SUPPORTED_EXTENSIONS, "uploaded_documents", "uploader_nonce")
UI_DESIGNS = DocumentGroup("ui", UI_EXTENSIONS, "uploaded_ui", "ui_uploader_nonce")


def format_size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def selected_documents(state: AppState, group: DocumentGroup = USER_STORIES) -> list[DocumentRef]:
    """Documents uploaded for ``group``, in upload order."""
    return [DocumentRef(name, len(data)) for name, data in group.uploaded(state).items()]


def read_document_bytes(ref: DocumentRef, state: AppState, group: DocumentGroup = USER_STORIES) -> bytes:
    """Raw content of an uploaded document."""
    return group.uploaded(state)[ref.name]
