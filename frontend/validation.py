"""UI-level validation. Each function returns a list of user-facing errors."""

from __future__ import annotations

from frontend.config import INITIATIVE_LABELS
from frontend.state import AppState

__all__ = ["INITIATIVE_LABELS", "validate_step"]


def selected_document_count(state: AppState) -> int:
    """Selected user stories (the UI designs are optional and not counted)."""
    return len(state.uploaded_documents)


def validate_documents(state: AppState) -> list[str]:
    if selected_document_count(state) == 0:
        return [
            "Upload at least one requirements document (.md, .pdf, .docx, .xlsx): "
            "the UI designs alone are not enough."
        ]
    return []


def validate_initiative(state: AppState) -> list[str]:
    return [
        f"“{label}” is required."
        for key, label in INITIATIVE_LABELS.items()
        if not state.initiative[key].strip()
    ]


def validate_test_data(state: AppState) -> list[str]:
    if state.test_count < 1:
        return ["Enter the number of tests required (at least 1)."]
    return []


def validate_setup(state: AppState) -> list[str]:
    """Initiative & Tests screen: the initiative fields and the number of tests."""
    return validate_initiative(state) + validate_test_data(state)


def validate_review(state: AppState) -> list[str]:
    return []


VALIDATORS = (
    validate_documents,
    validate_setup,
    validate_review,
)


def validate_step(state: AppState, step: int) -> list[str]:
    return VALIDATORS[step](state)
