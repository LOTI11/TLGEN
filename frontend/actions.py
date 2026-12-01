"""CTA handlers: the integration point between the UI and the backend services.

All pipeline stages are connected: inputs, prompt1, requirements, consolidate, ui, prompt2
(plan), test_cases, boost (only when Test Boost is on), export. Each one is a ``_work_*``
function run through ``_run_stage``.

The pipeline runs in a background thread (``PipelineRun``), not in the Streamlit script:
the page stays responsive, shows the progress by reading the state, and the Stop button
can close the Gemini requests in flight (``services.cancellation``). The thread never
calls Streamlit: it only reads and writes the ``AppState`` it is given.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path

from frontend.config import PROGRESS_STEP
from frontend.documents import UI_DESIGNS, read_document_bytes, selected_documents
from frontend.state import (
    STAGE_CANCELLED,
    STAGE_DONE,
    STAGE_ERROR,
    STAGE_RUNNING,
    AppState,
    get_state,
    go_to,
    reset_pipeline,
    set_stage_status,
)
from services.cancellation import CancelToken, CancellableLlm, PipelineCancelled
from services.input_preparation import (
    DocumentReadError,
    SourceDocument,
    read_documents_tolerant,
    save_requirements_text,
)
from services.json_generation import JsonGenerationError
from services.llm_types import IncompleteResponseError
from services.pdf_transcription import make_pdf_reader
from services.processing_report import read_error_item, read_fallback_item, save_report
from services.prompt_builder import InitiativeData, PromptBuildError, build_requirements_prompt
from services.requirements_consolidation import consolidate_requirements
from services.requirements_extraction import extract_requirements
from services.test_boost import bucket_summary, run_boost
from services.test_case_generation import allocate_targets, generate_test_list, plan_user_stories
from services.test_list_export import ExportError, export_test_list
from services.ui_analysis import UiAnalysisError, analyze_ui, prepare_ui_files

# A stage worker receives a "report progress" callback and returns the final detail text.
StageWorker = Callable[[Callable[[str], None]], str]

# Without a sign of life from the page for this long (tab closed, connection lost) the run
# stops by itself. Browsers slow the timers of hidden tabs to about one a minute.
HEARTBEAT_TIMEOUT_SECONDS = 300.0

# Errors that a stage may raise and that must be shown to the user.
_STAGE_ERRORS = (
    DocumentReadError,
    PromptBuildError,
    JsonGenerationError,
    IncompleteResponseError,
    UiAnalysisError,
    ExportError,
    OSError,
)


class PipelineRun:
    """One background run of the pipeline: its thread, its stop signal and its Gemini client."""

    def __init__(self) -> None:
        self.token = CancelToken(HEARTBEAT_TIMEOUT_SECONDS)
        self.thread: threading.Thread | None = None
        self._llm: CancellableLlm | None = None

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def llm(self) -> CancellableLlm:
        """Gemini client of this run (created once, on first use)."""
        if self._llm is None:
            from services.gemini_service import GeminiService  # lazy: heavy Google SDK import

            self._llm = CancellableLlm(GeminiService(), self.token)
        return self._llm

    def cancel(self) -> None:
        self.token.cancel()


def is_generating(state: AppState) -> bool:
    run = state.runner
    return run is not None and run.running


def on_generate_clicked() -> None:
    """Generate Test List: reset progress and move to the Generation screen."""
    reset_pipeline()
    get_state().generation_pending = True
    go_to(PROGRESS_STEP)


def on_stop_clicked() -> None:
    """Stop button: no further request is sent and the one in flight is closed."""
    run = get_state().runner
    if run is not None:
        run.cancel()


def start_generation(state: AppState) -> None:
    """Start the pipeline in a background thread, once per click."""
    if not state.generation_pending:
        return
    state.generation_pending = False
    run = PipelineRun()
    state.runner = run
    run.thread = threading.Thread(
        target=_pipeline_thread, args=(state, run), daemon=True, name="tlgen-pipeline"
    )
    run.thread.start()


def _pipeline_thread(state: AppState, run: PipelineRun) -> None:
    stages: tuple[tuple[str, StageWorker], ...] = (
        ("inputs", lambda report: _work_prepare_inputs(state, report)),
        ("prompt1", lambda report: _work_write_prompt1(state)),
        ("requirements", lambda report: _work_generate_requirements(state, report)),
        ("consolidate", lambda report: _work_consolidate(state, report)),
        ("ui", lambda report: _work_analyze_ui(state, report)),
        ("prompt2", lambda report: _work_plan_test_cases(state)),
        ("test_cases", lambda report: _work_generate_test_cases(state, report)),
        ("boost", lambda report: _work_boost(state, report)),
        ("export", lambda report: _work_export(state, report)),
    )
    for key, worker in stages:
        if not _run_stage(state, run, key, worker):
            return


def _run_stage(state: AppState, run: PipelineRun, key: str, worker: StageWorker) -> bool:
    """Run one stage updating its status; return False if it failed or was stopped."""

    def report(detail: str) -> None:
        run.token.raise_if_cancelled()
        set_stage_status(key, STAGE_RUNNING, detail, state)

    try:
        report("Starting…")
        detail = worker(report)
        run.token.raise_if_cancelled()
    except PipelineCancelled as exc:
        set_stage_status(key, STAGE_CANCELLED, str(exc) or "Stopped", state)
        return False
    except _STAGE_ERRORS as exc:
        set_stage_status(key, STAGE_ERROR, str(exc), state)
        return False
    except Exception as exc:  # Gemini/network errors: show them instead of losing the run
        set_stage_status(key, STAGE_ERROR, f"{type(exc).__name__}: {exc}", state)
        return False
    set_stage_status(key, STAGE_DONE, detail, state)
    return True


def _connect_gemini(state: AppState, report: Callable[[str], None]):
    report("Connecting to Gemini…")
    try:
        run = state.runner
        if run is not None:
            return run.llm()
        from services.gemini_service import GeminiService  # no run: direct use (tests, scripts)

        return GeminiService()
    except Exception as exc:  # missing credentials / invalid .env configuration
        raise JsonGenerationError(f"Configurazione Gemini non valida: {exc}") from exc


def _initiative_data(state: AppState) -> InitiativeData:
    """Initiative fields typed by the user, in the shape the prompt builder expects."""
    initiative = state.initiative
    return InitiativeData(
        name=initiative["name"],
        id=initiative["id"],
        epic=initiative["epic"],
        requirement_id=initiative["requirement_id"],
    )


def _elapsed(started: float) -> str:
    return f"{time.monotonic() - started:.0f}s"


def _requests(parts: int) -> list[str]:
    return [f"split into {parts} requests"] if parts > 1 else []


def _work_prepare_inputs(state: AppState, report: Callable[[str], None]) -> str:
    """Stage 1: read the selected user stories (one text per document)."""
    documents = [
        SourceDocument(ref.name, read_document_bytes(ref, state))
        for ref in selected_documents(state)
    ]
    # PDFs are transcribed by Gemini (text, tables, images); Word and Excel are read by code.
    pdf_reader = make_pdf_reader(
        lambda: _connect_gemini(state, report),
        report,
        lambda name, reason: state.report_items.append(
            read_fallback_item(name, reason)
        ),
    )
    texts, skipped = read_documents_tolerant(
        documents,
        lambda index, total, name: report(f"Reading {index}/{total}: {name}"),
        readers={".pdf": pdf_reader},
    )
    # Unreadable PDF/Word/Excel files are left out and listed in the Report.
    state.report_items.extend(read_error_item(name, message) for name, message in skipped)
    text = "\n".join(texts)
    save_requirements_text(text)
    state.source_texts = texts
    state.requirements_text = text
    left_out = [f"{len(skipped)} not readable (see the Report)"] if skipped else []
    return " · ".join([f"{len(texts)} documents read", f"{len(text):,} characters", *left_out])


def _work_write_prompt1(state: AppState) -> str:
    """Stage 2: merge the Prompt 1 template with the requirements text."""
    prompt = build_requirements_prompt(state.requirements_text, _initiative_data(state))
    state.requirements_prompt = prompt
    return f"Prompt generated · {len(prompt):,} characters"


def _work_generate_requirements(state: AppState, report: Callable[[str], None]) -> str:
    """Stage 3: extract the requirements (split by documents if the answer is too long)."""
    gemini = _connect_gemini(state, report)
    started = time.monotonic()
    result = extract_requirements(state.source_texts, _initiative_data(state), gemini, report)
    state.requirements_json = result.text
    count = len(result.data["requirements"])
    return " · ".join(
        [f"{count} requirements", "JSON saved", *_requests(result.parts), _elapsed(started)]
    )


def _work_consolidate(state: AppState, report: Callable[[str], None]) -> str:
    """Consolidation stage: merge similar requirements of different documents.

    Only with at least one PDF/Word/Excel document selected; with Markdown only the
    requirements are left exactly as extracted and the stage is skipped.
    """
    names = [ref.name for ref in selected_documents(state)]
    if all(Path(name).suffix.lower() == ".md" for name in names):
        return "Markdown only · skipped"

    gemini = _connect_gemini(state, report)
    started = time.monotonic()
    result = consolidate_requirements(json.loads(state.requirements_json), gemini, report)
    state.requirements_json = result.text
    state.report_items.extend(result.report)
    save_report(state.report_items)
    return " · ".join(
        [
            f"{result.merged_groups} merges ({result.removed} duplicate requirements removed)",
            f"{len(result.data['requirements'])} requirements",
            _elapsed(started),
        ]
    )


def _work_analyze_ui(state: AppState, report: Callable[[str], None]) -> str:
    """UI stage: send all the selected Figma designs to Gemini and save the UI spec.

    Optional: without UI designs the stage is skipped and the test cases use the
    user stories only.
    """
    state.ui_spec_json = ""
    refs = selected_documents(state, group=UI_DESIGNS)
    if not refs:
        return "No UI designs selected · skipped"

    report(f"Checking {len(refs)} UI designs…")
    files = prepare_ui_files(
        [SourceDocument(ref.name, read_document_bytes(ref, state, UI_DESIGNS)) for ref in refs]
    )
    gemini = _connect_gemini(state, report)
    started = time.monotonic()
    result = analyze_ui(files, state.requirements_json, gemini, on_status=report)
    state.ui_spec_json = result.text
    open_points = result.data.get("open_points") or []
    if open_points:
        state.warnings.append(
            f"UI designs: {len(open_points)} open points (unreadable text or uncertain "
            "links to the user stories). See the UI spec JSON in the Analyze UI designs stage."
        )
    screens = len(result.data.get("screens") or [])
    return " · ".join(
        [
            f"{len(files)} designs analyzed",
            f"{screens} screens",
            *_requests(result.parts),
            _elapsed(started),
        ]
    )


def _plan(state: AppState):
    stories = plan_user_stories(
        json.loads(state.requirements_json),
        json.loads(state.ui_spec_json) if state.ui_spec_json else None,
    )
    allocate_targets(stories, state.test_count, state.test_count_mode)
    return stories


def _work_plan_test_cases(state: AppState) -> str:
    """Stage 4: split the work by user story; the plan is shown to the user."""
    stories = _plan(state)
    if not stories:
        raise JsonGenerationError("Il JSON dei requisiti non contiene requisiti.")
    lines = [
        f"{n}. {s.label} · {len(s.requirements)} requirements · "
        f"{len((s.ui_spec or {}).get('screens') or [])} UI screens"
        + (f" · {s.target} test cases requested" if s.target is not None else "")
        for n, s in enumerate(stories, start=1)
    ]
    state.test_cases_prompt = "\n".join(lines)
    with_ui = sum(1 for s in stories if s.ui_spec)
    return f"{len(stories)} user stories · {with_ui} with UI screens"


def _work_generate_test_cases(state: AppState, report: Callable[[str], None]) -> str:
    """Stage 5: case list and steps for each user story, checked against the standard."""
    gemini = _connect_gemini(state, report)
    started = time.monotonic()
    result = generate_test_list(
        json.loads(state.requirements_json),
        json.loads(state.ui_spec_json) if state.ui_spec_json else None,
        _initiative_data(state),
        gemini,
        state.test_count,
        state.test_count_mode,
        on_status=report,
        instructions=state.test_instructions,
    )
    state.test_cases_json = result.text
    if result.warnings:
        state.warnings.append(
            f"Test cases: {len(result.warnings)} points to review:\n"
            + "\n".join(f"- {w}" for w in result.warnings)
        )
    cases = result.data["test_cases"]
    steps = sum(len(c["steps"]) for c in cases)
    failed = (
        [f"{len(result.failed_stories)} user stories NOT generated (see the warnings)"]
        if result.failed_stories
        else []
    )
    return " · ".join(
        [
            f"{len(cases)} test cases",
            f"{steps} steps",
            f"{result.stories} user stories",
            *failed,
            f"{result.calls} requests",
            _elapsed(started),
        ]
    )


def _work_boost(state: AppState, report: Callable[[str], None]) -> str:
    """Test Boost stage: complete the short cases to meet the step distribution.

    Off: nothing changes and the export uses the test cases as generated. On: the
    completed test list replaces the JSON read by the export (the generated one is
    kept in test_cases_pre_boost.json, the added steps in boost_report.json).
    """
    state.boost_report_json = ""
    if not state.test_boost:
        return "Off · skipped"
    report("Completing the cases below their step range…")
    result, _ = run_boost(
        json.loads(state.test_cases_json),
        json.loads(state.ui_spec_json) if state.ui_spec_json else None,
    )
    state.boost_report_json = json.dumps(result.to_json(), indent=2, ensure_ascii=False)
    missed = [b for b in result.buckets if not b.met]
    if missed or result.warnings:
        state.warnings.append(
            "Test Boost: the step distribution is NOT fully met.\n"
            + "\n".join(
                f"- {b.bucket.label} steps: {b.actual} cases out of {b.target} required" for b in missed
            )
            + ("\n" if missed and result.warnings else "")
            + "\n".join(f"- {w}" for w in result.warnings)
        )
    return " · ".join(
        [
            bucket_summary(result),
            f"{result.added_steps:,} steps added",
            "distribution met" if result.met else "distribution NOT met",
        ]
    )


def _work_export(state: AppState, report: Callable[[str], None]) -> str:
    """Stage 6: import the test cases into the XLSM template."""
    report("Writing the Excel file…")
    output_file = export_test_list()
    state.export_file = str(output_file)
    return f"{output_file.name} · {output_file.stat().st_size / 1024:,.0f} KB"
