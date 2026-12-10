from __future__ import annotations

import html
import json
from pathlib import Path

import streamlit as st

from frontend.components.boost_chart import build_boost_chart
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
from frontend.ui import card, step_title
from services.final_report import REPORT_FILE_NAME, REPORT_MIME_TYPE, build_final_report
from services.json_generation import TEST_CASES_JSON_FILE
from services.processing_report import CATEGORIES, NO_ISSUES_TEXT, group_by_category, report_rows
from services.test_list_export import XLSM_MIME_TYPE

# Seconds between two redraws of the live board while the pipeline runs.
POLL_SECONDS = 1.5
TEST_LIST_JSON_NAME = "test_list.json"

# status -> (label, glyph shown in the circle; None = stage number)
_STATUS_DISPLAY = {
    STAGE_PENDING: ("In attesa", None),
    STAGE_RUNNING: ("In corso", None),
    STAGE_DONE: ("Completata", "✓"),
    STAGE_ERROR: ("Errore", "!"),
    STAGE_CANCELLED: ("Interrotta", "■"),
}

# Stage key -> (expander title, state attribute holding the output, code language).
# Add an entry here when a new stage produces a result to inspect.
STAGE_OUTPUTS: dict[str, tuple[str, str, str | None]] = {
    "inputs": ("Input preparato (testo dei requisiti)", "requirements_text", None),
    "prompt1": ("Prompt 1 (prompt finale)", "requirements_prompt", None),
    "requirements": ("Requisiti (JSON)", "requirements_json", "json"),
    "ui": ("Specifica UI da Figma (JSON)", "ui_spec_json", "json"),
    "prompt2": ("Piano per User Story", "test_cases_prompt", None),
    "test_cases": ("Casi di test (JSON)", "test_cases_json", "json"),
    "boost": ("Report del Test Boost: soglie e step aggiunti (JSON)", "boost_report_json", "json"),
}


def _usage_text(usage: dict[str, int] | None) -> str:
    """«token: input 3.636 · output 1.157 · ragionamento 2.522 · 2 richieste» ("" senza richieste)."""
    if not usage or not usage.get("requests"):
        return ""
    requests = usage["requests"]
    return (
        f"token: input {usage['input']:,} · output {usage['output']:,} · "
        f"ragionamento {usage['reasoning']:,} · {requests} richiest{'a' if requests == 1 else 'e'}"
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
        f'<div class="tl-pipe" role="list" aria-label="Avanzamento della generazione">{"".join(items)}</div>'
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
            f"{done} di {len(stages)} fasi completate"
            + (f" · token totali: input {totals['input']:,} · output {totals['output']:,} "
               f"· ragionamento {totals['reasoning']:,}" if totals["requests"] else "")
        )
        st.space("stretch")
        if is_generating(state):
            stopping = state.runner.token.cancelled
            st.button(
                "Interruzione…" if stopping else "Interrompi la generazione",
                icon=":material/stop_circle:",
                key="btn_stop",
                disabled=stopping,
                on_click=on_stop_clicked,
                help="Ferma il flusso e chiude ogni richiesta a Gemini: non si generano altri costi.",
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
        "Generazione",
        ":material/rocket_launch:",
        "Segui l'avanzamento di ogni fase. Puoi interrompere la generazione in qualsiasi momento.",
    )
    start_generation(state)
    if state.runner is not None:
        state.runner.token.heartbeat()
    _render_live(state)
    if is_generating(state):
        return  # warnings, summaries and report appear when the run ends

    if state.warnings:
        count = len(state.warnings)
        st.warning(
            f"{count} avviso" if count == 1 else f"{count} avvisi",
            icon=":material/warning:",
        )
        with st.expander(f"Avvisi della generazione · {count}"):
            st.table([{"Avviso": w} for w in state.warnings], hide_index=True, alt="Avvisi della generazione")

    statuses = _active_statuses(state)
    if any(s == STAGE_ERROR for s in statuses):
        _render_retry(
            "Risolvi il problema indicato sopra e riprova: le fasi già completate vengono riutilizzate "
            "(Indietro permette di cambiare l'input)."
        )
    elif any(s == STAGE_CANCELLED for s in statuses):
        st.warning(
            "Generazione interrotta: non viene inviata nessun'altra richiesta e quella in corso è stata chiusa. "
            "Le richieste già completate vengono comunque fatturate.",
            icon=":material/stop_circle:",
        )
        _render_retry(
            "Riprova riparte da dove si è fermata e riutilizza le fasi già completate, "
            "oppure torna Indietro per cambiare l'input."
        )
    elif all(s == STAGE_DONE for s in statuses):
        _render_completion(state)
    _render_test_count_summary(state)
    _render_boost_summary(state)
    _render_report(state)


def _render_report(state: AppState) -> None:
    """Report: una tabella completa per ogni tipo di problematica, ognuna in un blocco espandibile."""
    finished = all(s == STAGE_DONE for s in _active_statuses(state))
    if not state.report_items and not finished:
        return
    with card("report"):
        st.markdown("#### Report")
        if not state.report_items:
            st.info(NO_ISSUES_TEXT, icon=":material/check_circle:")
            return
        grouped = group_by_category(state.report_items)
        st.caption(
            f"{len(state.report_items)} segnalazioni in {len(grouped)} categorie. "
            "Apri una categoria per vedere la tabella completa."
        )
        for key, items in grouped.items():
            title, description = CATEGORIES[key]
            with st.expander(f"{title} · {len(items)}"):
                st.caption(description)
                st.table(report_rows(key, items), hide_index=True, alt=f"{title}: tabella delle segnalazioni")


def _render_boost_summary(state: AppState) -> None:
    """Test Boost: riquadro compatto con soglie, grafico per caso e avvisi espandibili."""
    if not state.boost_report_json:
        return
    try:
        report = json.loads(state.boost_report_json)
    except ValueError:
        return
    buckets = report.get("buckets") or []
    warnings = report.get("avvisi") or []
    met = all(b["ottenuto"] >= b["obiettivo"] for b in buckets) and not warnings
    real, added = report.get("step_reali", 0), report.get("step_aggiunti", 0)
    with card("boost-summary"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown("#### Soglie di step (Test Boost)")
            st.space("stretch")
            st.badge(
                "Soglie rispettate" if met else "Soglie non rispettate",
                icon=":material/check_circle:" if met else ":material/warning:",
                color="green" if met else "orange",
            )
        st.caption(
            f"{real:,} step generati dal modello · {added:,} step aggiunti da "
            "parser/boost/boostSteps.json (elencati nel report del Boost)."
        )
        bands = report.get("fasce_esclusive")
        if bands:
            st.table(
                [
                    {"Step per caso": b["fascia"], "Casi": b["casi"], "Quota": f"{b['percentuale']:.1f}%"}
                    for b in bands
                ],
                hide_index=True,
                alt="Numero di casi per fascia di step, senza sovrapposizioni",
            )
            st.caption(
                "Soglie minime (un caso conta in tutte le soglie che raggiunge): "
                + " · ".join(f"{b['fascia']}: {b['ottenuto']} su {b['obiettivo']} richiesti" for b in buckets)
            )
        else:
            st.table(
                [
                    {
                        "Soglia": b["fascia"],
                        "Minimo richiesto": b["obiettivo"],
                        "Ottenuti": b["ottenuto"],
                        "Quota": f"{b['percentuale']:.1f}%",
                    }
                    for b in buckets
                ],
                hide_index=True,
                alt="Casi richiesti e ottenuti per ogni soglia di step",
            )
        option = build_boost_chart(report)
        if option is not None:
            st.echarts_chart(
                option,
                height=230,
                alt="Numero di step di ogni caso prima e dopo il Test Boost, con le soglie minime",
            )
        if warnings:
            st.caption(f"{len(warnings)} avvisi del Test Boost.")
            with st.expander(f"Avvisi del Test Boost · {len(warnings)}"):
                st.table([{"Avviso": w} for w in warnings], hide_index=True, alt="Avvisi del Test Boost")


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
    """Desired (when set) vs generated number of test cases."""
    generated = _generated_test_count(state)
    if generated is None:
        return
    enabled = state.test_count_enabled
    requested = state.test_count
    difference = generated - requested
    screens = (_test_case_counts(state) or (0, 0))[1]
    with card("test-count"):
        st.markdown("#### Numero di test")
        columns = (3 if enabled else 1) + (2 if screens else 0)
        cells = iter(st.columns(columns))
        if enabled:
            next(cells).metric("Desiderati", requested)
        next(cells).metric("Generati (requisiti)" if screens else "Generati", generated)
        if enabled:
            next(cells).metric("Differenza", f"{difference:+d}")
        if screens:
            next(cells).metric("Verifiche schermate", screens)
            next(cells).metric("Totale generati", generated + screens)
        if not enabled:
            st.caption("Nessun numero indicato: l'agente ha deciso quanti test servono per coprire i requisiti.")
        elif difference == 0:
            st.caption("Il numero generato coincide con quello desiderato.")
        else:
            direction = "più" if difference > 0 else "meno"
            st.caption(
                f"Generati {abs(difference)} test in {direction} rispetto al numero desiderato: "
                "la copertura di tutti i requisiti ha la precedenza sul numero."
            )
        if screens:
            st.caption(
                f"Totale generati: {generated + screens} = {generated} dai requisiti + "
                f"{screens} verifiche schermate (Error Page, Thank You Page, schermate). "
                "Le verifiche schermate si aggiungono al numero desiderato. Sono tutti nell'Excel."
            )


def _render_retry(caption: str) -> None:
    st.caption(caption)
    st.button(
        "Riprova",
        icon=":material/refresh:",
        key="btn_retry",
        type="primary",
        on_click=on_retry_clicked,
    )


def _final_test_list_text(state: AppState) -> str:
    """JSON finale della test list (completata dal Boost, se attivo): quello letto dall'export."""
    try:
        return TEST_CASES_JSON_FILE.read_text(encoding="utf-8")
    except OSError:
        return state.test_cases_json


def _final_report_text(state: AppState) -> str:
    return build_final_report(
        initiative=state.initiative,
        test_cases_json=_final_test_list_text(state),
        test_count_enabled=state.test_count_enabled,
        test_count=state.test_count,
        report_items=state.report_items,
        warnings=state.warnings,
        boost_report_json=state.boost_report_json,
    )


def _render_completion(state: AppState) -> None:
    """Risultato finale: un solo riquadro con il download principale, il JSON e il report."""
    export_file = Path(state.export_file)
    if not export_file.is_file():
        st.error("Il file generato non è stato trovato.", icon=":material/error:")
        return
    with card("download"):
        st.success("La Test List è pronta.", icon=":material/check_circle:")
        with st.container(horizontal=True, horizontal_alignment="center"):
            st.download_button(
                "Scarica la Test List (Excel)",
                data=export_file.read_bytes,  # letto solo al click
                file_name=export_file.name,
                mime=XLSM_MIME_TYPE,
                icon=":material/download:",
                key="btn_download",
                type="primary",
                on_click="ignore",
            )
        st.caption(
            "🧩 OneApp - Poste Italiane: l'Excel (.xlsm) è il formato del template cliente.",
            text_alignment="center",
        )
        with st.container(horizontal=True, horizontal_alignment="center"):
            st.download_button(
                "Test List (.json)",
                data=lambda: _final_test_list_text(state),
                file_name=TEST_LIST_JSON_NAME,
                mime="application/json",
                icon=":material/data_object:",
                key="btn_download_json",
                on_click="ignore",
            )
            st.download_button(
                "Report finale (.md)",
                data=lambda: _final_report_text(state),
                file_name=REPORT_FILE_NAME,
                mime=REPORT_MIME_TYPE,
                icon=":material/description:",
                key="btn_download_report",
                on_click="ignore",
            )
