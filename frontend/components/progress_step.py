from __future__ import annotations

import html
import json
from pathlib import Path

import streamlit as st

from frontend.actions import is_generating, on_retry_clicked, on_stop_clicked, start_generation
from frontend.state import (
    STAGE_CANCELLED,
    STAGE_DONE,
    STAGE_ERROR,
    STAGE_PENDING,
    STAGE_RUNNING,
    AppState,
    visible_stages,
)
from frontend.ui import card, escape_markdown, labeled_value, step_title
from services.processing_report import CATEGORIES, NO_ISSUES_TEXT, group_by_category
from services.test_list_export import XLSM_MIME_TYPE

# Seconds between two redraws of the live board while the pipeline runs.
POLL_SECONDS = 1.5

# status -> (label, glyph shown in the circle; None = stage number)
_STATUS_DISPLAY = {
    STAGE_PENDING: ("Waiting", None),
    STAGE_RUNNING: ("In progress", None),
    STAGE_DONE: ("Completed", "✓"),
    STAGE_ERROR: ("Error", "!"),
    STAGE_CANCELLED: ("Stopped", "■"),
}

# Stage key -> (expander title, state attribute holding the output, code language).
# Add an entry here when a new stage produces a result to inspect.
STAGE_OUTPUTS: dict[str, tuple[str, str, str | None]] = {
    "inputs": ("Prepared input (requirements text)", "requirements_text", None),
    "prompt1": ("Prompt 1 (final prompt)", "requirements_prompt", None),
    "requirements": ("Requirements (JSON)", "requirements_json", "json"),
    "ui": ("UI spec from Figma (JSON)", "ui_spec_json", "json"),
    "prompt2": ("Plan by user story", "test_cases_prompt", None),
    "test_cases": ("Test cases (JSON)", "test_cases_json", "json"),
    "boost": ("Test Boost report: buckets and added steps (JSON)", "boost_report_json", "json"),
}


def _usage_text(usage: dict[str, int] | None) -> str:
    """«tokens: input 3,636 · output 1,157 · reasoning 2,522 · 2 requests» ("" without requests)."""
    if not usage or not usage.get("requests"):
        return ""
    requests = usage["requests"]
    return (
        f"tokens: input {usage['input']:,} · output {usage['output']:,} · "
        f"reasoning {usage['reasoning']:,} · {requests} request{'s' if requests != 1 else ''}"
    )


def _stage_card(
    number: int, label: str, description: str, status: str, detail: str, usage: str = ""
) -> str:
    status_label, glyph = _STATUS_DISPLAY[status]
    detail_html = f'<div class="tl-stage-detail">{html.escape(detail)}</div>' if detail else ""
    usage_html = f'<div class="tl-stage-usage">{html.escape(usage)}</div>' if usage else ""
    return (
        f'<div class="tl-stage {status}">'
        f'<div class="tl-stage-dot">{glyph or number}</div>'
        f'<div class="tl-stage-body"><div class="tl-stage-title">{html.escape(label)}</div>'
        f'<div class="tl-stage-desc">{html.escape(description)}</div>{detail_html}{usage_html}</div>'
        f'<div class="tl-stage-pill">{status_label}</div></div>'
    )


def _pipeline_bar(state: AppState) -> str:
    """Step bar of the pipeline: one point per stage, the current one slightly enlarged."""
    items = []
    for number, (key, label, _) in enumerate(visible_stages(state), start=1):
        status = state.stage_status[key]
        glyph = _STATUS_DISPLAY[status][1] or number
        current = ' aria-current="step"' if status == STAGE_RUNNING else ""
        items.append(
            f'<div class="tl-pipe-step {status}" role="listitem"{current}>'
            f'<div class="tl-pipe-dot">{glyph}</div>'
            f'<div class="tl-pipe-label">{html.escape(label)}</div></div>'
        )
    return (
        f'<div class="tl-pipe" role="list" aria-label="Generation progress">{"".join(items)}</div>'
    )


def _total_usage(state: AppState) -> dict[str, int]:
    total = {"input": 0, "output": 0, "reasoning": 0, "requests": 0}
    for usage in state.stage_usage.values():
        for field_name in total:
            total[field_name] += usage.get(field_name, 0)
    return total


def _active_statuses(state: AppState) -> list[str]:
    return [state.stage_status[key] for key, _, _ in visible_stages(state)]


def _render_stage_list(state: AppState) -> None:
    """One card per stage, with its result (collapsible) as soon as it exists."""
    for number, (key, label, description) in enumerate(visible_stages(state), start=1):
        with st.container(key=f"stage-{key}"):
            st.html(
                _stage_card(
                    number,
                    label,
                    description,
                    state.stage_status[key],
                    state.stage_detail.get(key, ""),
                    _usage_text(state.stage_usage.get(key)),
                )
            )
            if key in STAGE_OUTPUTS:
                title, attribute, language = STAGE_OUTPUTS[key]
                content = getattr(state, attribute)
                if content:
                    with st.expander(title):
                        st.code(content, language=language, wrap_lines=True, height=300)


def _render_board(state: AppState) -> None:
    """Step bar, progress line with the Stop button, and the list of stages."""
    if state.retry_note:
        st.info(state.retry_note, icon=":material/replay:")
    st.html(_pipeline_bar(state))
    stages = visible_stages(state)
    done = sum(state.stage_status[key] == STAGE_DONE for key, _, _ in stages)
    totals = _total_usage(state)
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption(
            f"{done} of {len(stages)} stages completed"
            + (f" · total tokens: input {totals['input']:,} · output {totals['output']:,} "
               f"· reasoning {totals['reasoning']:,}" if totals["requests"] else "")
        )
        st.space("stretch")
        if is_generating(state):
            stopping = state.runner.token.cancelled
            st.button(
                "Stopping…" if stopping else "Stop generation",
                icon=":material/stop_circle:",
                key="btn_stop",
                disabled=stopping,
                on_click=on_stop_clicked,
                help="Stops the flow and closes every request to Gemini, so no more cost is generated.",
            )
    _render_stage_list(state)


def _render_live(state: AppState) -> None:
    """The board, redrawn every few seconds while the pipeline runs in its thread."""
    running = is_generating(state)

    @st.fragment(run_every=POLL_SECONDS if running else None)
    def live() -> None:
        if state.runner is not None:
            state.runner.token.heartbeat()  # the page is open: the run may go on
        _render_board(state)
        if running and not is_generating(state):
            st.rerun()  # the run just ended: redraw the whole page (actions, summaries, report)

    live()


def render_progress_step(state: AppState) -> None:
    step_title(
        "Generation",
        ":material/rocket_launch:",
        "Follow the progress of each stage. You can stop the generation at any time.",
    )
    start_generation(state)
    if state.runner is not None:
        state.runner.token.heartbeat()
    _render_live(state)
    if is_generating(state):
        return  # warnings, summaries and report appear when the run ends

    for warning in state.warnings:
        st.warning(warning, icon=":material/warning:")

    statuses = _active_statuses(state)
    if any(s == STAGE_ERROR for s in statuses):
        _render_retry(
            "Fix the issue above, then retry: the stages already completed are reused "
            "(Back lets you change the input)."
        )
    elif any(s == STAGE_CANCELLED for s in statuses):
        st.warning(
            "Generation stopped: no further request is sent and the one in progress was closed. "
            "Requests already completed are still billed.",
            icon=":material/stop_circle:",
        )
        _render_retry(
            "Retry resumes from where it stopped and reuses the stages already completed, "
            "or go Back to change the input."
        )
    elif all(s == STAGE_DONE for s in statuses):
        _render_completion(state)
    _render_test_count_summary(state)
    _render_boost_summary(state)
    _render_report(state)


def _render_report_item(item: dict) -> None:
    """One issue: requirement and documents on top, the two values side by side, then decision."""
    with st.container(border=True):
        requirement = item.get("requirement") or ""
        source = item.get("requirement_source") or ""
        sources = ", ".join(item.get("sources") or [])
        if requirement:
            st.markdown(f"**{escape_markdown(requirement)}**")
            st.caption(
                f"Requisito · {escape_markdown(source)}" if source else "Requisito"
            )
        if sources:
            st.caption(f"Documenti coinvolti: {escape_markdown(sources)}")
        primary, other = item.get("primary_value") or "", item.get("other_value") or ""
        if primary or other:
            primary_col, other_col = st.columns(2)
            labeled_value(primary_col, "Documento prioritario", primary)
            labeled_value(other_col, "Altro documento", other)
        if item.get("decision"):
            st.markdown(f"**Decisione:** {escape_markdown(item['decision'])}")
        if item.get("reason"):
            st.caption(f"Motivazione: {escape_markdown(item['reason'])}")


def _render_report(state: AppState) -> None:
    """Report: issues found while processing the documents, grouped by type."""
    finished = all(s == STAGE_DONE for s in _active_statuses(state))
    if not state.report_items and not finished:
        return
    with card("report"):
        st.markdown("#### Report")
        if not state.report_items:
            st.info(NO_ISSUES_TEXT, icon=":material/check_circle:")
            return
        for key, items in group_by_category(state.report_items).items():
            title, description = CATEGORIES[key]
            with st.expander(f"{title} · {len(items)}"):
                st.caption(description)
                for item in items:
                    _render_report_item(item)


def _render_boost_summary(state: AppState) -> None:
    """Test Boost: required vs obtained cases for each step bucket."""
    if not state.boost_report_json:
        return
    try:
        report = json.loads(state.boost_report_json)
    except ValueError:
        return
    buckets = report.get("buckets") or []
    met = all(b["ottenuto"] >= b["obiettivo"] for b in buckets) and not report.get("avvisi")
    with card("boost-summary"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown("#### Step distribution (Test Boost)")
            st.space("stretch")
            st.badge(
                "Met" if met else "Not met",
                icon=":material/check_circle:" if met else ":material/warning:",
                color="green" if met else "orange",
            )
        st.table(
            [
                {
                    "Steps": b["fascia"],
                    "Required": b["obiettivo"],
                    "Obtained": b["ottenuto"],
                    "Share": f"{b['percentuale']:.1f}%",
                }
                for b in buckets
            ],
            hide_index=True,
            alt="Required and obtained test cases for each step bucket",
        )
        real, added = report.get("step_reali", 0), report.get("step_aggiunti", 0)
        st.caption(
            f"{real:,} steps generated by the model · {added:,} steps added from "
            "parser/boost/boostSteps.json. The added steps are listed in the report above."
        )


def _test_case_counts(state: AppState) -> tuple[int, int] | None:
    """(cases on the requirements, screen checks) of the generated JSON; None if not available."""
    if not state.test_cases_json:
        return None
    try:
        items = json.loads(state.test_cases_json).get("test_cases")
    except (ValueError, AttributeError):
        return None
    if not isinstance(items, list):
        return None
    screens = sum(1 for item in items if isinstance(item, dict) and item.get("origin") == "screen")
    return len(items) - screens, screens


def _generated_test_count(state: AppState) -> int | None:
    """Number of test cases on the requirements (the screen checks are in addition)."""
    counts = _test_case_counts(state)
    return None if counts is None else counts[0]


def _render_test_count_summary(state: AppState) -> None:
    """Requested (guideline) vs generated number of test cases."""
    generated = _generated_test_count(state)
    if generated is None:
        return
    requested = state.test_count
    mode = state.test_count_mode
    difference = generated - requested
    screens = (_test_case_counts(state) or (0, 0))[1]
    with card("test-count"):
        st.markdown("#### Number of test cases")
        if screens:
            # All the tests of the Excel: the ones on the requirements plus the screen checks.
            requested_col, generated_col, difference_col, screens_col, total_col = st.columns(5)
        else:
            requested_col, generated_col, difference_col = st.columns(3)
        requested_col.metric(f"Requested ({'precise' if mode == 'preciso' else 'indicative'})", requested)
        generated_col.metric("Generated (requirements)" if screens else "Generated", generated)
        difference_col.metric("Difference", f"{difference:+d}")
        if screens:
            screens_col.metric("Screen checks", screens)
            total_col.metric("Total generated", generated + screens)
        if difference == 0:
            st.caption("The generated number matches the requested one.")
        elif mode == "preciso":
            direction = "more" if difference > 0 else "fewer"
            st.caption(
                f"Precise mode: {abs(difference)} {direction} test cases than requested were "
                "generated. The integrity of the Test List takes precedence over the number."
            )
        else:
            st.caption(
                "Indicative mode: the model decided how many test cases the requirements need; "
                "the requested number was only a reference."
            )
        if screens:
            st.caption(
                f"Total generated: {generated + screens} = {generated} from the requirements + "
                f"{screens} screen checks (Error Page, Thank You Page, screens). The screen checks "
                "are in addition to the requested number. All of them are in the Excel."
            )


def _render_retry(caption: str) -> None:
    st.caption(caption)
    st.button(
        "Retry",
        icon=":material/refresh:",
        key="btn_retry",
        type="primary",
        on_click=on_retry_clicked,
    )


def _render_completion(state: AppState) -> None:
    """Final result: success message and download of the generated Test List."""
    export_file = Path(state.export_file)
    if not export_file.is_file():
        st.error("The generated file was not found.", icon=":material/error:")
        return
    st.success("Your Test List is ready.", icon=":material/check_circle:")
    st.download_button(
        "Download Test List",
        data=export_file.read_bytes,  # read only when the user clicks
        file_name=export_file.name,
        mime=XLSM_MIME_TYPE,
        icon=":material/download:",
        key="btn_download",
        type="primary",
        on_click="ignore",
    )
