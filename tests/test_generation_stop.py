"""Stop of the generation: the pipeline thread, the stop signal and the closing of the requests."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import frontend.actions as actions  # noqa: E402
from frontend.components.progress_step import _pipeline_bar  # noqa: E402
from frontend.config import PIPELINE_STAGES, STEPS  # noqa: E402
from frontend.state import (  # noqa: E402
    STAGE_CANCELLED,
    STAGE_DONE,
    STAGE_PENDING,
    STAGE_RUNNING,
    AppState,
)
from services.cancellation import (  # noqa: E402
    BROWSER_CLOSED_MESSAGE,
    CancelToken,
    PipelineCancelled,
)
from services.gemini_service import GeminiService  # noqa: E402
from services.input_preparation import SourceDocument  # noqa: E402
from services.pdf_transcription import make_pdf_reader  # noqa: E402

APP = str(ROOT / "app.py")
STATE_KEY = "tlgen"


# ------------------------------------------------------------------ stop signal


def test_cancel_token_basics():
    token = CancelToken()
    assert not token.cancelled
    token.cancel("by user")
    assert token.cancelled and token.reason == "by user"
    with pytest.raises(PipelineCancelled, match="by user"):
        token.raise_if_cancelled()


def test_wait_is_interrupted_by_a_stop():
    token = CancelToken()
    threading.Timer(0.2, token.cancel).start()
    started = time.monotonic()
    with pytest.raises(PipelineCancelled):
        token.wait(30)
    assert time.monotonic() - started < 3


def test_run_stops_by_itself_when_the_page_goes_away():
    token = CancelToken(heartbeat_timeout=0.2)
    assert not token.cancelled
    time.sleep(0.4)
    assert token.cancelled and token.reason == BROWSER_CLOSED_MESSAGE


def test_heartbeat_keeps_the_run_alive():
    token = CancelToken(heartbeat_timeout=0.3)
    for _ in range(4):
        time.sleep(0.15)
        token.heartbeat()
    assert not token.cancelled


def test_stop_is_not_swallowed_by_broad_except_exception():
    """A stop must reach the pipeline: e.g. the PDF reader falls back only on real errors."""

    class Stopped:
        def generate_json(self, prompt, **kwargs):
            raise PipelineCancelled("stop")

    from io import BytesIO

    from pypdf import PdfWriter

    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(buffer)
    reader = make_pdf_reader(Stopped)
    with pytest.raises(PipelineCancelled):
        reader(SourceDocument("a.pdf", buffer.getvalue()))


# ------------------------------------------------------------- Gemini requests


def _service(client) -> GeminiService:
    service = GeminiService.__new__(GeminiService)  # no credentials needed
    service.client = client
    service.model = "test-model"
    return service


def test_request_in_flight_is_closed_on_stop():
    release = threading.Event()
    client = Mock()
    client.models.generate_content.side_effect = lambda **kw: release.wait(30)
    service = _service(client)
    token = CancelToken()
    threading.Timer(0.3, token.cancel).start()
    started = time.monotonic()
    with pytest.raises(PipelineCancelled):
        service.generate_json("prompt", cancel=token)
    assert time.monotonic() - started < 5
    client.close.assert_called_once()  # the connection is closed: no more tokens generated
    release.set()


def test_no_request_is_sent_once_stopped():
    client = Mock()
    token = CancelToken()
    token.cancel()
    with pytest.raises(PipelineCancelled):
        _service(client).generate_json("prompt", cancel=token)
    client.models.generate_content.assert_not_called()


def test_quota_wait_is_interrupted_by_a_stop(monkeypatch):
    from google.genai import errors

    client = Mock()
    client.models.generate_content.side_effect = errors.APIError(
        429, {"error": {"message": "quota", "status": "RESOURCE_EXHAUSTED"}}
    )
    token = CancelToken()
    threading.Timer(0.3, token.cancel).start()
    started = time.monotonic()
    with pytest.raises(PipelineCancelled):
        _service(client).generate_json("prompt", cancel=token)  # would wait 20 s before retrying
    assert time.monotonic() - started < 5


def test_without_cancel_the_request_is_a_plain_call():
    client = Mock()
    client.models.generate_content.return_value = SimpleNamespace(
        text="{}", candidates=[], usage_metadata=None
    )
    result = _service(client).generate_json("prompt")
    assert result.text == "{}"
    client.close.assert_not_called()


# ------------------------------------------------------------ pipeline thread


def _stub_workers(monkeypatch, **overrides):
    """Replace every stage with a stub that returns at once (or the given worker)."""
    for name in (
        "_work_prepare_inputs",
        "_work_write_prompt1",
        "_work_generate_requirements",
        "_work_consolidate",
        "_work_analyze_ui",
        "_work_plan_test_cases",
        "_work_generate_test_cases",
        "_work_boost",
        "_work_export",
    ):
        monkeypatch.setattr(actions, name, overrides.get(name, lambda *a, **k: "ok"))


def _started_run(monkeypatch, **overrides) -> tuple[AppState, actions.PipelineRun]:
    _stub_workers(monkeypatch, **overrides)
    state = AppState()
    state.generation_pending = True
    actions.start_generation(state)
    return state, state.runner


def test_pipeline_runs_in_a_background_thread_and_completes(monkeypatch):
    state, run = _started_run(monkeypatch)
    assert not state.generation_pending
    run.thread.join(5)
    assert not run.running and not actions.is_generating(state)
    # only the stages that apply run: no consolidation, UI or Boost without documents/designs/Boost
    assert state.active_stages and "boost" not in state.active_stages
    assert all(state.stage_status[key] == STAGE_DONE for key in state.active_stages)


def test_stop_ends_the_run_and_marks_the_stage_that_was_running(monkeypatch):
    started = threading.Event()

    def slow_requirements(state, report):
        started.set()
        state.runner.token.wait(60)  # a long request, interruptible like the real ones
        return "never"

    state, run = _started_run(monkeypatch, _work_generate_requirements=slow_requirements)
    assert started.wait(5)
    assert state.stage_status["inputs"] == STAGE_DONE
    run.cancel()
    run.thread.join(5)
    assert not run.running
    assert state.stage_status["requirements"] == STAGE_CANCELLED
    # the stages after the stopped one never started
    later = [key for key, _, _ in PIPELINE_STAGES][3:]
    assert all(state.stage_status[key] == STAGE_PENDING for key in later)


def test_stop_between_stages_prevents_the_next_one(monkeypatch):
    calls = []

    def first(state, report):
        state.runner.cancel()  # the user stops while the first stage is finishing
        return "ok"

    state, run = _started_run(
        monkeypatch,
        _work_prepare_inputs=first,
        _work_write_prompt1=lambda *a, **k: calls.append("prompt1"),
    )
    run.thread.join(5)
    assert calls == []
    assert state.stage_status["inputs"] == STAGE_CANCELLED


# ------------------------------------------------------------------- screen


def test_pipeline_bar_marks_done_running_and_pending_points():
    state = AppState()
    keys = [key for key, _, _ in PIPELINE_STAGES]
    state.stage_status[keys[0]] = STAGE_DONE
    state.stage_status[keys[1]] = STAGE_RUNNING
    bar = _pipeline_bar(state)
    assert bar.count('class="tl-pipe-step done"') == 1
    assert bar.count('class="tl-pipe-step running"') == 1
    assert bar.count('class="tl-pipe-step pending"') == len(keys) - 2
    assert 'aria-current="step"' in bar


def _running_app() -> tuple[AppTest, actions.PipelineRun]:
    at = AppTest.from_file(APP, default_timeout=30).run()
    state = at.session_state[STATE_KEY]
    state.step = len(STEPS) - 1
    run = actions.PipelineRun()
    run.thread = threading.Thread(target=lambda: time.sleep(10), daemon=True)
    run.thread.start()
    state.runner = run
    state.stage_status["inputs"] = STAGE_RUNNING
    return at.run(), run


def test_stop_button_is_shown_while_running_and_locks_back():
    at, run = _running_app()
    assert not at.exception
    assert at.button(key="btn_stop").label == "Interrompi la generazione"
    assert at.button(key="btn_back_locked").disabled
    run.cancel()


def test_clicking_stop_cancels_the_run():
    at, run = _running_app()
    at.button(key="btn_stop").click().run()
    assert not at.exception
    assert run.token.cancelled
    assert at.button(key="btn_stop").label == "Interruzione…"
    assert at.button(key="btn_stop").disabled


def test_stopped_generation_offers_retry_and_explains_the_cost():
    at = AppTest.from_file(APP, default_timeout=30).run()
    state = at.session_state[STATE_KEY]
    state.step = len(STEPS) - 1
    state.stage_status["inputs"] = STAGE_DONE
    state.stage_status["requirements"] = STAGE_CANCELLED
    at.run()
    assert not at.exception
    assert not any(b.key == "btn_stop" for b in at.button)
    assert any("Generazione interrotta" in w.value for w in at.warning)
    assert any(b.key == "btn_retry" for b in at.button)
    assert not at.button(key="btn_back").disabled
