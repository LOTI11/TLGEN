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

import copy
import json
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from frontend.config import PIPELINE_STAGES, PROGRESS_STEP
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
from services import doc_cache
from services.cancellation import CancelToken, CancellableLlm, PipelineCancelled
from services.completeness_check import check_completeness
from services.input_preparation import (
    DocumentReadError,
    SourceDocument,
    read_documents_tolerant,
    save_requirements_text,
)
from services.image_description import make_office_reader
from services.json_generation import (
    REQUIREMENTS_JSON_FILE,
    TEST_CASES_JSON_FILE,
    JsonGenerationError,
    write_text,
)
from services.llm_types import IncompleteResponseError
from services.pdf_transcription import make_pdf_reader
from services.processing_report import read_error_item, read_fallback_item, save_report
from services.prompt_builder import (
    CONSOLIDATION_PROMPT_TEMPLATE,
    IMAGE_DESCRIPTION_PROMPT_TEMPLATE,
    OUTLINE_PROMPT_TEMPLATE,
    PDF_TRANSCRIPTION_PROMPT_TEMPLATE,
    REQUIREMENTS_PROMPT_TEMPLATE,
    TEST_CASES_PROMPT_TEMPLATE,
    UI_PROMPT_TEMPLATE,
    InitiativeData,
    PromptBuildError,
    build_requirements_prompt,
)
from services.requirements_consolidation import consolidate_requirements
from services.requirements_extraction import extract_requirements
from services.test_boost import bucket_summary, run_boost
from services.test_case_generation import allocate_targets, generate_test_list, plan_user_stories
from services.test_list_export import ExportError, export_test_list
from services.ui_analysis import UI_SPEC_JSON_FILE, UiAnalysisError, analyze_ui, prepare_ui_files

# A stage worker receives a "report progress" callback and returns the final detail text.
StageWorker = Callable[[Callable[[str], None]], str]

# Stages whose result is stored (a Retry reuses it): they are the ones that call Gemini.
# Value: the AppState fields the stage fills.
_STAGE_ATTRS: dict[str, tuple[str, ...]] = {
    "inputs": ("requirements_text", "source_texts"),
    "requirements": ("requirements_json",),
    "consolidate": ("requirements_json",),
    "ui": ("ui_spec_json",),
    "test_cases": ("test_cases_json",),
}

# PDFs, Word and Excel files that need Gemini (transcription, images) are read this many at a time.
TRANSCRIPTION_WORKERS = 3
# With at least this many documents each one is analyzed by its own request, in parallel,
# and the consolidation stage compares them afterwards.
EXTRACT_PER_DOCUMENT_MIN_DOCS = 2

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

    def __init__(self, state: AppState | None = None) -> None:
        self.state = state
        self.token = CancelToken(HEARTBEAT_TIMEOUT_SECONDS)
        self.thread: threading.Thread | None = None
        self.current_stage = ""  # stage that is running: the tokens are counted on it
        self._llm: CancellableLlm | None = None
        self._llm_lock = threading.Lock()
        self._usage_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def llm(self) -> CancellableLlm:
        """Gemini client of this run (created once, on first use; safe from several threads)."""
        with self._llm_lock:
            if self._llm is None:
                from services.gemini_service import GeminiService  # lazy: heavy Google SDK import

                self._llm = CancellableLlm(GeminiService(), self.token, self._record_usage)
            return self._llm

    def _record_usage(self, result: Any) -> None:
        if self.state is None:
            return
        with self._usage_lock:
            usage = self.state.stage_usage.setdefault(
                self.current_stage or "other", {"input": 0, "output": 0, "reasoning": 0, "requests": 0}
            )
            usage["input"] += getattr(result, "prompt_tokens", None) or 0
            usage["output"] += getattr(result, "output_tokens", None) or 0
            usage["reasoning"] += getattr(result, "thoughts_tokens", None) or 0
            usage["requests"] += 1

    def cancel(self) -> None:
        self.token.cancel()


def is_generating(state: AppState) -> bool:
    run = state.runner
    return run is not None and run.running


def on_generate_clicked() -> None:
    """Generate Test List: a fresh run (nothing is reused) on the Generation screen."""
    reset_pipeline()
    get_state().generation_pending = True
    go_to(PROGRESS_STEP)


def prepare_retry(state: AppState) -> None:
    """Get ready to run again, keeping the stored results of the stages that finished."""
    reset_pipeline(keep_snapshots=True, state=state)
    state.resume = True
    state.generation_pending = True


def on_retry_clicked() -> None:
    """Retry: restart, reusing the stages that already finished and are still valid."""
    prepare_retry(get_state())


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
    # The stages that apply are known now: the first paint shows only those.
    state.active_stages = tuple(active_stage_keys(state))
    run = PipelineRun(state)
    state.runner = run
    run.thread = threading.Thread(
        target=_pipeline_thread, args=(state, run), daemon=True, name="tlgen-pipeline"
    )
    run.thread.start()


# ------------------------------------------------------- stages that apply, Retry


def active_stage_keys(state: AppState) -> list[str]:
    """Stages that make sense for this run: no Boost when it is off, no UI without designs, ..."""
    keys = [key for key, _, _ in PIPELINE_STAGES]
    if len(selected_documents(state)) < EXTRACT_PER_DOCUMENT_MIN_DOCS:
        keys.remove("consolidate")  # nothing to compare with a single document
    if not selected_documents(state, group=UI_DESIGNS):
        keys.remove("ui")
    if not state.test_boost or state.titles_only:  # the Boost completes steps: none to complete
        keys.remove("boost")
    return keys


def _file_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _stage_fingerprints(state: AppState) -> dict[str, str]:
    """Fingerprint of everything each cacheable stage depends on (chained: a change propagates)."""
    initiative = _initiative_data(state)
    docs = [part for name, data in sorted(state.uploaded_documents.items()) for part in (name, data)]
    designs = [part for name, data in sorted(state.uploaded_ui.items()) for part in (name, data)]
    model = doc_cache.model_name()
    prompts = {
        "inputs": (PDF_TRANSCRIPTION_PROMPT_TEMPLATE, IMAGE_DESCRIPTION_PROMPT_TEMPLATE),
        "requirements": (REQUIREMENTS_PROMPT_TEMPLATE,),
        "consolidate": (CONSOLIDATION_PROMPT_TEMPLATE,),
        "ui": (UI_PROMPT_TEMPLATE,),
        "test_cases": (OUTLINE_PROMPT_TEMPLATE, TEST_CASES_PROMPT_TEMPLATE),
    }
    own: dict[str, list[bytes | str]] = {
        "inputs": [*docs],
        "requirements": [initiative.id, initiative.epic, initiative.requirement_id],
        "consolidate": [],
        "ui": [*designs],
        "test_cases": [
            initiative.name, initiative.id, initiative.epic, initiative.requirement_id,
            str(state.test_count), state.test_count_mode, state.test_instructions,
            str(state.titles_only), str(state.screen_checks),
        ],
    }
    fingerprints: dict[str, str] = {}
    previous = ""
    for key in _STAGE_ATTRS:
        previous = doc_cache.make_key(
            previous, model, key, *own[key], *(_file_bytes(path) for path in prompts[key])
        )
        fingerprints[key] = previous
    return fingerprints


def _first_stage_to_rerun(state: AppState, active: list[str], fingerprints: dict[str, str]) -> str | None:
    """First cacheable stage whose stored result is missing or no longer valid."""
    for key in active:
        if key in _STAGE_ATTRS:
            snapshot = state.stage_snapshots.get(key)
            if not snapshot or snapshot["fp"] != fingerprints[key]:
                return key
    return None


def _stage_label(key: str) -> str:
    return next((label for k, label, _ in PIPELINE_STAGES if k == key), key)


def _retry_note(state: AppState, active: list[str], fingerprints: dict[str, str]) -> str:
    now = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    first = _first_stage_to_rerun(state, active, fingerprints)
    reusable = [k for k in active if k in _STAGE_ATTRS and (first is None or active.index(k) < active.index(first))]
    if first is None:
        point = state.stopped_at or "export"
        return f"Retry at {now} · resuming from: {_stage_label(point)} ({len(reusable)} stages reused)"
    if not reusable:
        return f"Retry at {now} · nothing to reuse, restarting from: {_stage_label(first)}"
    return f"Retry at {now} · resuming from: {_stage_label(first)} ({len(reusable)} stages reused)"


def _restore_files(state: AppState, key: str) -> None:
    """Rewrite the files the later stages read (a reused stage does not produce them again)."""
    if key == "inputs":
        save_requirements_text(state.requirements_text)
    elif key in ("requirements", "consolidate"):
        write_text(REQUIREMENTS_JSON_FILE, state.requirements_json)
    elif key == "ui" and state.ui_spec_json:
        write_text(UI_SPEC_JSON_FILE, state.ui_spec_json)
    elif key == "test_cases":
        write_text(TEST_CASES_JSON_FILE, state.test_cases_json)


def _reuse_stage(state: AppState, key: str, fingerprint: str) -> bool:
    """Restore the stored result of ``key`` if it is still valid; return whether it was reused."""
    snapshot = state.stage_snapshots.get(key)
    if not snapshot or snapshot["fp"] != fingerprint:
        return False
    for attribute, value in snapshot["attrs"].items():
        setattr(state, attribute, copy.deepcopy(value))
    state.report_items.extend(copy.deepcopy(snapshot["report"]))
    state.warnings.extend(snapshot["warnings"])
    _restore_files(state, key)
    set_stage_status(key, STAGE_DONE, f"Reused from the previous run · {snapshot['detail']}", state)
    return True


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
    active = active_stage_keys(state)
    state.active_stages = tuple(active)
    fingerprints = _stage_fingerprints(state)
    reuse = state.resume
    if reuse:
        state.retry_note = _retry_note(state, active, fingerprints)
    for key, worker in stages:
        if key not in active:
            continue
        if reuse and key in _STAGE_ATTRS:
            if _reuse_stage(state, key, fingerprints[key]):
                continue
            reuse = False  # from here on every stage runs again
        if not _run_stage(state, run, key, worker, fingerprints.get(key)):
            return


def _run_stage(
    state: AppState, run: PipelineRun, key: str, worker: StageWorker, fingerprint: str | None = None
) -> bool:
    """Run one stage updating its status; return False if it failed or was stopped.

    A cacheable stage that finishes leaves a snapshot (its results and what it added to the
    report and the warnings) so that a Retry can reuse it.
    """

    def report(detail: str) -> None:
        run.token.raise_if_cancelled()
        set_stage_status(key, STAGE_RUNNING, detail, state)

    run.current_stage = key
    reports_before, warnings_before = len(state.report_items), len(state.warnings)
    try:
        report("Starting…")
        detail = worker(report)
        run.token.raise_if_cancelled()
    except PipelineCancelled as exc:
        state.stopped_at = key
        set_stage_status(key, STAGE_CANCELLED, str(exc) or "Stopped", state)
        return False
    except _STAGE_ERRORS as exc:
        state.stopped_at = key
        set_stage_status(key, STAGE_ERROR, str(exc), state)
        return False
    except Exception as exc:  # Gemini/network errors: show them instead of losing the run
        state.stopped_at = key
        set_stage_status(key, STAGE_ERROR, f"{type(exc).__name__}: {exc}", state)
        return False
    if fingerprint is not None and key in _STAGE_ATTRS:
        state.stage_snapshots[key] = {
            "fp": fingerprint,
            "detail": detail,
            "attrs": {a: copy.deepcopy(getattr(state, a)) for a in _STAGE_ATTRS[key]},
            "report": copy.deepcopy(state.report_items[reports_before:]),
            "warnings": list(state.warnings[warnings_before:]),
        }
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
    # PDFs are transcribed by Gemini (text, tables, images). Word and Excel text is read by code;
    # Gemini only describes their images (the ones that pass the size/duplicate/limit filters).
    pdf_reader = make_pdf_reader(
        lambda: _connect_gemini(state, report),
        report,
        lambda name, reason: state.report_items.append(read_fallback_item(name, reason)),
    )
    office_reader = make_office_reader(
        lambda: _connect_gemini(state, report), report, state.report_items.append
    )
    texts, skipped = read_documents_tolerant(
        documents,
        lambda index, total, name: report(f"Reading {index}/{total}: {name}"),
        readers={".pdf": pdf_reader, ".docx": office_reader, ".xlsx": office_reader},
        max_workers=TRANSCRIPTION_WORKERS,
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
    per_document = len(state.source_texts) >= EXTRACT_PER_DOCUMENT_MIN_DOCS
    result = extract_requirements(
        state.source_texts, _initiative_data(state), gemini, report, per_document=per_document
    )
    state.requirements_json = result.text
    count = len(result.data["requirements"])
    # What the documents contain but the requirements do not (checked by code, no Gemini).
    issues = check_completeness(state.source_texts, result.data["requirements"])
    state.report_items.extend(issues)
    if issues:
        save_report(state.report_items)
    how = (
        [f"{result.parts} documents analyzed in parallel"] if per_document else _requests(result.parts)
    )
    checks = [f"{len(issues)} points to check (see the Report)"] if issues else []
    return " · ".join([f"{count} requirements", "JSON saved", *how, *checks, _elapsed(started)])


def _work_consolidate(state: AppState, report: Callable[[str], None]) -> str:
    """Consolidation stage: merge similar requirements of different documents.

    Each document is analyzed on its own, so with two or more documents this stage compares
    their requirements and unifies the ones that describe the same behavior. With a single
    document there is nothing to compare.
    """
    if len(state.source_texts) < EXTRACT_PER_DOCUMENT_MIN_DOCS:
        return "Single document · nothing to merge"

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
    """Stage 5: case list and steps for each user story, checked against the standard.

    With "only titles" the stage stops at the case list: no steps and no description.
    """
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
        titles_only=state.titles_only,
        screen_checks=state.screen_checks and bool(state.ui_spec_json),
    )
    state.test_cases_json = result.text
    if result.warnings:
        state.warnings.append(
            f"Test cases: {len(result.warnings)} points to review:\n"
            + "\n".join(f"- {w}" for w in result.warnings)
        )
    cases = result.data["test_cases"]
    steps = sum(len(c["steps"]) for c in cases)
    screens = sum(1 for c in cases if c.get("origin") == "screen")
    extra = [f"{screens} screen checks"] if screens else []
    failed = (
        [f"{len(result.failed_stories)} user stories NOT generated (see the warnings)"]
        if result.failed_stories
        else []
    )
    return " · ".join(
        [
            f"{len(cases) - screens} test cases",
            *extra,
            "titles only (no steps)" if state.titles_only else f"{steps} steps",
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
    if not state.test_boost or state.titles_only:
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
