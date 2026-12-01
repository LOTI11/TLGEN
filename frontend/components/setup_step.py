from __future__ import annotations

from frontend.components.initiative_step import render_initiative_card
from frontend.components.test_data_step import (
    render_test_data_card,
    render_test_instructions_card,
)
from frontend.state import AppState
from frontend.ui import step_title


def render_setup_step(state: AppState) -> None:
    """Screen 2: the initiative, the number of tests and how to set the tests up."""
    step_title(
        "Initiative & Tests",
        ":material/assignment:",
        "Describe the initiative, how many tests it requires and how they should be set up.",
    )
    render_initiative_card(state)
    render_test_data_card(state)
    render_test_instructions_card(state)
