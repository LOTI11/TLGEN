"""UI-level validation. Each function returns a list of user-facing errors."""

from __future__ import annotations

from frontend.config import INITIATIVE_LABELS, INITIATIVE_REQUIRED
from frontend.state import AppState

__all__ = ["INITIATIVE_LABELS", "validate_step"]


def selected_document_count(state: AppState) -> int:
    """Selected requirements documents (the UI designs are optional and not counted)."""
    return len(state.uploaded_documents)


def validate_documents(state: AppState) -> list[str]:
    if selected_document_count(state) == 0:
        return [
            "Carica almeno un documento di requisiti (documento generale, User Story Jira o "
            "User Story Confluence): i soli design UI non bastano."
        ]
    return []


def validate_initiative(state: AppState) -> list[str]:
    return [
        f"“{label}” è obbligatorio."
        for key, label in INITIATIVE_LABELS.items()
        if key in INITIATIVE_REQUIRED and not state.initiative[key].strip()
    ]


def validate_test_data(state: AppState) -> list[str]:
    if state.test_count_enabled and state.test_count < 1:
        return ["Inserisci il numero di test desiderati (almeno 1) oppure disattiva l'opzione."]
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
