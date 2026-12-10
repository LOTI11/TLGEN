from __future__ import annotations

from frontend.components.poste_plugin import render_poste_section
from frontend.components.test_data_step import (
    render_test_count_card,
    render_test_data_card,
    render_test_instructions_card,
)
from frontend.state import AppState
from frontend.ui import step_title


def render_setup_step(state: AppState) -> None:
    """Screen 2: the core settings first, then the client plugin section (🧩)."""
    step_title(
        "Iniziativa e test",
        ":material/assignment:",
        "Imposta quanti test generare, come generarli e, per il cliente, i dati dell'iniziativa.",
    )
    render_test_count_card(state)
    render_test_data_card(state)
    render_test_instructions_card(state)
    render_poste_section(state)
