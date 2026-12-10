"""Document helpers (uploaded files only, no parsing).

The requirements documents come from three upload boxes (general documents, Jira User
Stories, Confluence User Stories; at least one file is required) and share the state field
``uploaded_documents``: the box a file was dropped into is its origin (``document_origins``).
The UI designs exported from Figma (``.png``/``.pdf``; optional) have their own field. The
files are uploaded by the user and kept in the session state; nothing is read from the
project folders.
"""

from __future__ import annotations

from dataclasses import dataclass

from frontend.config import GENERAL_EXTENSIONS, STORY_EXTENSIONS, SUPPORTED_EXTENSIONS, UI_EXTENSIONS
from frontend.state import AppState
from services.source_origin import SourceOrigin, parse_origin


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
    origin: SourceOrigin | None = None  # requirements upload box; None = all the documents

    @property
    def is_requirements(self) -> bool:
        return self.uploaded_attr == "uploaded_documents"

    def uploaded(self, state: AppState) -> dict[str, bytes]:
        """Every file of the field this group belongs to (the requirements boxes share it)."""
        return getattr(state, self.uploaded_attr)

    def names(self, state: AppState) -> list[str]:
        """Names of the files that belong to this group, in upload order."""
        if self.origin is None:
            return list(self.uploaded(state))
        return [
            name for name in self.uploaded(state)
            if parse_origin(state.document_origins.get(name)) is self.origin
        ]


# Requirements, all the boxes together (not drawn: used for counts, checks and the pipeline).
REQUIREMENTS = DocumentGroup("requirements", SUPPORTED_EXTENSIONS, "uploaded_documents", "uploader_nonce")
GENERAL_DOCS = DocumentGroup(
    "general", GENERAL_EXTENSIONS, "uploaded_documents", "uploader_nonce", SourceOrigin.GENERALE
)
JIRA_STORIES = DocumentGroup(
    "jira", STORY_EXTENSIONS, "uploaded_documents", "jira_uploader_nonce", SourceOrigin.JIRA
)
CONFLUENCE_STORIES = DocumentGroup(
    "confluence", STORY_EXTENSIONS, "uploaded_documents", "confluence_uploader_nonce", SourceOrigin.CONFLUENCE
)
REQUIREMENT_GROUPS = (GENERAL_DOCS, JIRA_STORIES, CONFLUENCE_STORIES)
UI_DESIGNS = DocumentGroup("ui", UI_EXTENSIONS, "uploaded_ui", "ui_uploader_nonce")


def format_size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def selected_documents(state: AppState, group: DocumentGroup = REQUIREMENTS) -> list[DocumentRef]:
    """Documents uploaded for ``group``, in upload order."""
    uploaded = group.uploaded(state)
    return [DocumentRef(name, len(uploaded[name])) for name in group.names(state)]


def read_document_bytes(ref: DocumentRef, state: AppState, group: DocumentGroup = REQUIREMENTS) -> bytes:
    """Raw content of an uploaded document."""
    return group.uploaded(state)[ref.name]
