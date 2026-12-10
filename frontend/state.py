"""Streamlit session-state management (frontend state only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import streamlit as st

from frontend.config import PIPELINE_STAGES, STEPS

_KEY = "tlgen"

STAGE_PENDING = "pending"
STAGE_RUNNING = "running"
STAGE_DONE = "done"
STAGE_ERROR = "error"
STAGE_CANCELLED = "cancelled"  # stopped by the user


def _initial_stage_status() -> dict[str, str]:
    return {key: STAGE_PENDING for key, _, _ in PIPELINE_STAGES}


@dataclass
class AppState:
    step: int = 0
    uploaded_documents: dict[str, bytes] = field(default_factory=dict)
    uploader_nonce: int = 0  # general documents uploader
    jira_uploader_nonce: int = 0
    confluence_uploader_nonce: int = 0
    # Origin of each requirements document (services.source_origin.SourceOrigin value),
    # decided by the upload box it was dropped into. Shares the keys of uploaded_documents.
    document_origins: dict[str, str] = field(default_factory=dict)
    # UI designs (PNG/PDF exported from Figma): optional, same structure as above.
    uploaded_ui: dict[str, bytes] = field(default_factory=dict)
    ui_uploader_nonce: int = 0
    # Check of each requirements document right after the upload (services.document_inspection).
    inspections: dict[str, Any] = field(default_factory=dict)
    initiative: dict[str, str] = field(
        default_factory=lambda: {
            "name": "",
            "id": "",
            "application_module": "",
            "epic": "",
            "requirement_id": "",
        }
    )
    # Continue was pressed on the Documents screen: only then the notices about what is missing appear.
    documents_checked: bool = False
    test_count: int = 0
    # Toggle "Numero di test desiderati": off = the agent decides how many tests to generate.
    test_count_enabled: bool = False
    # Free-text instructions on how to set up the tests (optional, Initiative & Tests screen).
    test_instructions: str = ""
    # Only the test case titles: no steps, no description (and no Test Boost).
    titles_only: bool = False
    # One extra case per screen/variant of the UI designs, in addition to the requested number.
    screen_checks: bool = False
    # Test Boost: complete the short cases to meet the step distribution (off by default).
    test_boost: bool = False
    # Pipeline progress, to be updated by the backend integration.
    stage_status: dict[str, str] = field(default_factory=_initial_stage_status)
    stage_detail: dict[str, str] = field(default_factory=dict)
    generation_pending: bool = False
    # Background run of the pipeline (frontend.actions.PipelineRun); None when idle.
    runner: Any = None
    # Stages that apply to this run (e.g. no Test Boost when it is off); () = all of them.
    active_stages: tuple[str, ...] = ()
    # Tokens used by each stage: key -> {input, output, reasoning, requests}.
    stage_usage: dict[str, dict[str, int]] = field(default_factory=dict)
    # Results of the finished stages, kept to resume a Retry without paying them again.
    stage_snapshots: dict[str, dict[str, Any]] = field(default_factory=dict)
    resume: bool = False  # the pending run is a Retry that may reuse the snapshots
    retry_note: str = ""  # "Retry at <date time> · resuming from: <stage>"
    stopped_at: str = ""  # key of the stage that failed or was stopped
    # Output of stage 1 (Prepare inputs): input text for Prompt 1, also per document.
    requirements_text: str = ""
    source_texts: list[str] = field(default_factory=list)
    # Output of stage 2 (Write prompt 1): final prompt sent to the model.
    requirements_prompt: str = ""
    # Output of stage 3 (Generate requirements): formatted requirements JSON.
    requirements_json: str = ""
    # Output of the UI stage: formatted UI spec JSON ("" = no UI designs selected).
    ui_spec_json: str = ""
    # Output of stage 4 (Write prompt 2): final prompt for test case generation.
    test_cases_prompt: str = ""
    # Output of stage 5 (Generate test cases): formatted test cases JSON.
    test_cases_json: str = ""
    # Output of the Test Boost stage: report JSON (buckets and added steps); "" = off.
    boost_report_json: str = ""
    # Output of stage 6 (Build Test List): path of the generated XLSM file.
    export_file: str = ""
    # Non-blocking notices for the user (e.g. JSON repaired automatically).
    warnings: list[str] = field(default_factory=list)
    # Report of the issues found while processing the documents (see services.processing_report).
    report_items: list[dict] = field(default_factory=list)


def get_state() -> AppState:
    if _KEY not in st.session_state:
        st.session_state[_KEY] = AppState()
    return st.session_state[_KEY]


def go_to(step: int) -> None:
    get_state().step = max(0, min(step, len(STEPS) - 1))


def set_stage_status(
    stage_key: str, status: str, detail: str = "", state: AppState | None = None
) -> None:
    """Update one pipeline stage (pending/running/done/error/cancelled) and its detail text.

    The pipeline thread passes ``state`` explicitly: it has no Streamlit session context.
    """
    state = state or get_state()
    state.stage_status[stage_key] = status
    state.stage_detail[stage_key] = detail


def visible_stages(state: AppState) -> tuple[tuple[str, str, str], ...]:
    """The pipeline stages that apply to the current run (all of them before it starts)."""
    stages = PIPELINE_STAGES
    if state.active_stages:
        stages = tuple(stage for stage in stages if stage[0] in state.active_stages)
    if state.titles_only:  # the test cases stage only lists the cases
        stages = tuple(
            ("test_cases", "Generazione titoli dei casi di test", "Solo elenco dei casi: niente step e niente descrizione")
            if stage[0] == "test_cases"
            else stage
            for stage in stages
        )
    return stages


def reset_pipeline(keep_snapshots: bool = False, state: AppState | None = None) -> None:
    """Clear the results of the last run; ``keep_snapshots`` keeps them for a Retry to reuse."""
    state = state or get_state()
    if not keep_snapshots:
        state.stage_snapshots = {}
        state.stopped_at = ""
    state.active_stages = ()
    state.stage_usage = {}
    state.retry_note = ""
    state.resume = False
    state.stage_status = _initial_stage_status()
    state.stage_detail = {}
    state.runner = None
    state.requirements_text = ""
    state.source_texts = []
    state.requirements_prompt = ""
    state.requirements_json = ""
    state.ui_spec_json = ""
    state.test_cases_prompt = ""
    state.test_cases_json = ""
    state.boost_report_json = ""
    state.export_file = ""
    state.warnings = []
    state.report_items = []
