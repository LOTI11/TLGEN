"""UI regression tests for the Streamlit frontend (no LLM calls, no pipeline run).

They protect the widget keys, the session state and the 4-step flow while the
look of the app evolves.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from frontend.config import PIPELINE_STAGES, STEPS  # noqa: E402
from frontend.state import STAGE_DONE, STAGE_ERROR  # noqa: E402

APP = str(ROOT / "app.py")
STATE_KEY = "tlgen"
INITIATIVE_KEYS = ("init_name", "init_id", "init_epic", "init_requirement_id")


@pytest.fixture
def docs_dir(tmp_path):
    """A temporary directory for the tests that write files (documents are uploaded, not read from folders)."""
    return tmp_path


def _app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    return at


def _click(at: AppTest, label: str) -> AppTest:
    button = next(b for b in at.button if b.label == label)
    return button.click().run()


def _state(at: AppTest):
    return at.session_state[STATE_KEY]


def _upload(at: AppTest, name: str, group: str = "stories") -> AppTest:
    """Put a file in the uploaded documents (the file uploader widget cannot be driven by AppTest)."""
    state = _state(at)
    target = state.uploaded_documents if group == "stories" else state.uploaded_ui
    target[name] = b"# content"
    return at.run()


def _go_to_initiative(at: AppTest) -> AppTest:
    at = _upload(at, "a.md")
    return _click(at, "Continua")


def _want_tests(at: AppTest, count: int) -> AppTest:
    """Turn the "Numero di test desiderati" toggle on and set the number."""
    at.toggle(key="test_count_enabled_input").set_value(True).run()
    at.number_input(key="test_count_input").set_value(count).run()
    return at


def _fill_initiative(at: AppTest) -> AppTest:
    """Fill the initiative fields (same screen as the test data); stays on the screen."""
    for key in INITIATIVE_KEYS:
        at.text_input(key=key).input(f"value of {key}")
    return at.run()


def _badges(at: AppTest) -> list[str]:
    return [m.value for m in at.markdown if ":blue-badge[" in m.value or ":violet-badge[" in m.value]


def test_documents_step_has_no_folder_listing(docs_dir):
    at = _app()
    assert _state(at).step == 0
    assert len(at.checkbox) == 0  # no "select all" and no folder documents
    assert not any("folder" in c.value.lower() for c in at.caption)


def test_continue_requires_a_document(docs_dir):
    at = _click(_app(), "Continua")
    assert _state(at).step == 0
    assert at.error


def test_uploaded_documents_are_listed_with_their_colored_label(docs_dir):
    at = _app()
    at = _upload(at, "login.md")
    at = _upload(at, "specs.docx")
    at = _upload(at, "home.png", group="ui")
    badges = _badges(at)
    # one badge in each upload box, one per listed file and the two counters
    assert sum(":blue-badge[" in b and "PDF, Word, Excel" in b or "Word" in b for b in badges) >= 3
    assert sum(":violet-badge[" in b and "UI" in b for b in badges) >= 2
    assert {"login.md", "specs.docx", "home.png"} <= {
        w.value.split(" ", 1)[1] for w in at.markdown if "login.md" in w.value or "specs.docx" in w.value or "home.png" in w.value
    }


def test_remove_drops_an_uploaded_document(docs_dir):
    at = _app()
    at = _upload(at, "new.md")
    at = at.button(key="general_rm_upload_new.md").click().run()
    assert not at.exception
    assert _state(at).uploaded_documents == {}


def test_remove_drops_an_uploaded_ui_design(docs_dir):
    at = _app()
    at = _upload(at, "a.md")
    at = _upload(at, "home.png", group="ui")
    at = at.button(key="ui_rm_upload_home.png").click().run()
    assert _state(at).uploaded_ui == {}
    assert list(_state(at).uploaded_documents) == ["a.md"]


def test_ui_designs_alone_are_not_enough(docs_dir):
    at = _app()
    at = _upload(at, "home.png", group="ui")
    at = _click(at, "Continua")
    assert _state(at).step == 0
    assert at.error


def test_uploads_survive_going_to_the_next_step_and_back(docs_dir):
    at = _app()
    at = _upload(at, "home.png", group="ui")
    at = _go_to_initiative(at)
    at = _click(at, "Indietro")
    assert list(_state(at).uploaded_documents) == ["a.md"]
    assert list(_state(at).uploaded_ui) == ["home.png"]


def test_review_lists_requirements_and_ui_designs(docs_dir):
    at = _app()
    at = _upload(at, "flow.pdf", group="ui")
    at = _fill_initiative(_go_to_initiative(at))
    _want_tests(at, 3)
    at = _click(at, "Continua")
    headings = [m.value for m in at.markdown]
    assert "#### Requisiti · 1" in headings
    assert "#### Design UI · 1" in headings


def test_initiative_requires_all_fields(docs_dir):
    at = _go_to_initiative(_app())
    assert _state(at).step == 1
    at.text_input(key="init_name").input("only name").run()
    at = _click(at, "Continua")
    assert _state(at).step == 1
    assert len(at.error) >= 1


def test_test_count_is_required_only_when_the_toggle_is_on(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    assert _state(at).step == 1
    at.toggle(key="test_count_enabled_input").set_value(True).run()
    at = _click(at, "Continua")  # toggle on, number 0
    assert _state(at).step == 1
    assert at.error
    _want_tests(at, 2)
    at = _click(at, "Continua")
    assert _state(at).step == STEPS.index("Revisione")


def test_without_the_toggle_no_number_is_needed(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    assert _state(at).test_count_enabled is False
    assert at.number_input(key="test_count_input").disabled
    at = _click(at, "Continua")
    assert _state(at).step == STEPS.index("Revisione")
    assert any("Deciso dall'agente" in m.value for m in at.markdown)


def test_full_flow_reaches_review_and_keeps_values(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    _want_tests(at, 3)
    at = _click(at, "Continua")
    state = _state(at)
    assert state.step == STEPS.index("Revisione")
    assert state.test_count == 3
    assert state.initiative["name"] == "value of init_name"
    assert any(b.label == "Genera la Test List" for b in at.button)

    # Going back keeps what the user typed.
    at = _click(at, "Indietro")
    assert at.text_input(key="init_name").value == "value of init_name"
    assert at.number_input(key="test_count_input").value == 3


def test_generation_screen_without_run_does_not_call_the_pipeline(docs_dir):
    at = _app()
    state = _state(at)
    state.step = len(STEPS) - 1
    at.run()
    assert not at.exception
    assert not any(b.label == "Download Test List" for b in at.get("download_button"))


def test_generation_screen_completed_offers_download(docs_dir, tmp_path):
    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _state(at)
    state.step = len(STEPS) - 1
    state.stage_status = {key: STAGE_DONE for key, _, _ in PIPELINE_STAGES}
    state.export_file = str(export)
    at.run()
    assert not at.exception
    assert [b.key for b in at.get("download_button")] == [
        "btn_download",
        "btn_download_json",
        "btn_download_report",
    ]
    assert at.success


def test_progress_board_is_redrawn_from_the_state_without_duplicates():
    """The live board is redrawn from the state on every tick (as while a run is going)."""
    script = """
from frontend.components.progress_step import _render_board
from frontend.state import STAGE_DONE, STAGE_RUNNING, get_state, set_stage_status

state = get_state()
set_stage_status("inputs", STAGE_RUNNING, "Reading 1/2")
state.requirements_text = "some text"
set_stage_status("inputs", STAGE_DONE, "2 documents read")
_render_board(state)
"""
    sys.path.insert(0, str(ROOT))
    at = AppTest.from_string(script, default_timeout=30).run()
    assert not at.exception
    assert len(at.expander) == 1
    assert at.expander[0].label == "Input preparato (testo dei requisiti)"


def test_back_is_disabled_when_navigation_is_locked():
    script = """
from frontend.components.navigation import render_navigation
from frontend.state import get_state

state = get_state()
state.step = 4
render_navigation(state, locked=True)
"""
    at = AppTest.from_string(script, default_timeout=30).run()
    assert not at.exception
    assert at.button(key="btn_back_locked").disabled


def test_back_is_enabled_again_once_generation_finishes(docs_dir, monkeypatch):
    """Pending run -> Back locked while it runs, redrawn enabled afterwards (no Gemini)."""
    import frontend.components.progress_step as progress_step
    monkeypatch.setattr(progress_step, "start_generation", lambda state: None)  # no real run
    at = _app()
    state = _state(at)
    state.step = len(STEPS) - 1
    state.generation_pending = True
    at.run()
    assert not at.exception
    assert not at.button(key="btn_back").disabled
    assert not any(b.key == "btn_back_locked" for b in at.button)


def _generation_state_with_test_cases(at: AppTest, requested: int, generated: int):
    import json

    state = _state(at)
    state.step = len(STEPS) - 1
    state.test_count = requested
    state.test_count_enabled = True
    state.stage_status = {key: STAGE_DONE for key, _, _ in PIPELINE_STAGES}
    state.test_cases_json = json.dumps({"test_cases": [{} for _ in range(generated)]})
    return state


@pytest.mark.parametrize(
    ("requested", "generated", "difference"), [(2, 5, "+3"), (8, 5, "-3"), (4, 4, "+0")]
)
def test_generation_screen_compares_requested_and_generated_test_cases(
    docs_dir, tmp_path, requested, generated, difference
):
    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    _generation_state_with_test_cases(at, requested, generated).export_file = str(export)
    at.run()
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics == {
        "Desiderati": str(requested),
        "Generati": str(generated),
        "Differenza": difference,
    }


def test_generation_card_says_coverage_wins_over_the_desired_number(docs_dir, tmp_path):
    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _generation_state_with_test_cases(at, 6, 4)
    state.export_file = str(export)
    at.run()
    assert not at.exception
    assert any("la copertura di tutti i requisiti ha la precedenza" in c.value for c in at.caption)


def test_generation_card_without_a_desired_number_shows_only_the_generated_ones(docs_dir, tmp_path):
    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _generation_state_with_test_cases(at, 0, 4)
    state.test_count_enabled = False
    state.export_file = str(export)
    at.run()
    assert not at.exception
    assert {m.label: m.value for m in at.metric} == {"Generati": "4"}
    assert any("Nessun numero indicato" in c.value for c in at.caption)


def test_test_count_toggle_is_off_by_default_and_is_remembered(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    assert _state(at).step == 1
    assert at.toggle(key="test_count_enabled_input").value is False
    assert _state(at).test_count_enabled is False

    _want_tests(at, 5)
    assert _state(at).test_count_enabled is True
    at = _click(at, "Continua")  # review
    assert _state(at).step == STEPS.index("Revisione")
    at = _click(at, "Indietro")
    assert at.toggle(key="test_count_enabled_input").value is True
    assert at.number_input(key="test_count_input").value == 5


def test_generation_screen_has_no_comparison_before_test_cases_exist(docs_dir):
    at = _app()
    _state(at).step = len(STEPS) - 1
    at.run()
    assert not at.exception
    assert len(at.metric) == 0


def test_generation_screen_error_has_no_download(docs_dir):
    at = _app()
    state = _state(at)
    state.step = len(STEPS) - 1
    state.stage_status[PIPELINE_STAGES[0][0]] = STAGE_ERROR
    state.stage_detail[PIPELINE_STAGES[0][0]] = "boom"
    at.run()
    assert not at.exception
    assert len(at.get("download_button")) == 0


# ------------------------------------------------------------------ Test Boost


def test_test_boost_is_off_by_default_and_is_remembered(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    assert at.toggle(key="test_boost_input").value is False
    assert _state(at).test_boost is False

    at.toggle(key="test_boost_input").set_value(True).run()
    assert _state(at).test_boost is True
    _want_tests(at, 5)
    at = _click(at, "Continua")  # review
    assert not at.exception
    assert any("Attivo" in m.value for m in at.markdown)
    at = _click(at, "Indietro")
    assert at.toggle(key="test_boost_input").value is True


def test_generation_screen_shows_the_step_distribution(docs_dir, tmp_path):
    import json

    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _generation_state_with_test_cases(at, 4, 4)
    state.export_file = str(export)
    state.boost_report_json = json.dumps(
        {
            "buckets": [
                {"fascia": "Oltre 25", "obiettivo": 1, "ottenuto": 1, "percentuale": 25.0},
                {"fascia": "21-25", "obiettivo": 2, "ottenuto": 1, "percentuale": 25.0},
            ],
            "step_reali": 30,
            "step_aggiunti": 40,
            "avvisi": [],
        }
    )
    at.run()
    assert not at.exception
    assert len(at.table) == 1
    assert any("Soglie non rispettate" in m.value for m in at.markdown)  # st.badge is rendered as markdown
    assert any("40 step aggiunti" in c.value for c in at.caption)


def test_boost_stage_is_skipped_when_off():
    from frontend.actions import _work_boost
    from frontend.state import AppState

    state = AppState()
    state.test_cases_json = '{"test_cases": []}'
    assert _work_boost(state, lambda _: None) == "Disattivo · saltata"
    assert state.boost_report_json == ""


def test_boost_stage_completes_the_cases_when_on(tmp_path, monkeypatch):
    import json

    import frontend.actions as actions
    from frontend.state import AppState
    from services import test_boost
    from test_test_boost import UI_SPEC, _case

    def run_boost_tmp(data, ui_spec):
        return test_boost.run_boost(
            data,
            ui_spec,
            json_file=tmp_path / "test_cases.json",
            pre_boost_file=tmp_path / "pre.json",
            report_file=tmp_path / "report.json",
        )

    monkeypatch.setattr(actions, "run_boost", run_boost_tmp)
    state = AppState()
    state.test_boost = True
    state.test_cases_json = json.dumps({"test_cases": [_case(f"Caso {i}", 1) for i in range(20)]})
    state.ui_spec_json = json.dumps(UI_SPEC)
    detail = actions._work_boost(state, lambda _: None)
    assert "soglie rispettate" in detail
    assert state.warnings == []
    boosted = json.loads((tmp_path / "test_cases.json").read_text(encoding="utf-8"))
    assert sum(len(c["steps"]) for c in boosted["test_cases"]) > sum(
        len(c["steps"]) for c in json.loads(state.test_cases_json)["test_cases"]
    )
    assert (tmp_path / "pre.json").is_file() and (tmp_path / "report.json").is_file()
    assert json.loads(state.boost_report_json)["buckets"][0]["obiettivo"] == 3


def test_generation_screen_shows_report_grouped_by_category(docs_dir, tmp_path):
    from services.processing_report import make_item, read_error_item

    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _state(at)
    state.step = len(STEPS) - 1
    state.stage_status = {key: STAGE_DONE for key, _, _ in PIPELINE_STAGES}
    state.export_file = str(export)
    state.report_items = [
        make_item(
            "conflitto_fonti",
            requirement="Gestione OTP",
            requirement_source="Login.md",
            sources=["Login.md", "Specifiche.pdf"],
            primary_value="3 tentativi",
            other_value="5 tentativi",
            decision="Mantenuto il valore del .md",
            reason="Il .md è prioritario",
        ),
        read_error_item("rotto.pdf", "nessun testo estratto"),
    ]
    at.run()
    assert not at.exception
    titles = [e.label for e in at.expander]
    assert "Conflitti risolti per priorità · 1" in titles
    assert "Errori di elaborazione documenti · 1" in titles
    assert not any("Nessuna problematica" in i.value for i in at.info)


def test_generation_screen_reports_no_issues_when_done(docs_dir, tmp_path):
    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _state(at)
    state.step = len(STEPS) - 1
    state.stage_status = {key: STAGE_DONE for key, _, _ in PIPELINE_STAGES}
    state.export_file = str(export)
    at.run()
    assert not at.exception
    assert any(i.value == "Nessuna problematica rilevata durante l'elaborazione." for i in at.info)


# -------------------------------------------- Initiative & Tests screen, instructions


def test_initiative_and_test_data_are_one_screen_with_the_instructions_box(docs_dir):
    assert STEPS == ("Inserimento Documenti", "Iniziativa e test", "Revisione", "Generazione")
    at = _go_to_initiative(_app())
    assert at.text_input(key="init_name")
    assert at.number_input(key="test_count_input")
    assert at.toggle(key="test_boost_input")
    assert at.text_area(key="test_instructions_input").value == ""


def test_instructions_are_optional_remembered_and_shown_in_review(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    _want_tests(at, 3)
    at = _click(at, "Continua")  # no instructions: still allowed
    assert _state(at).step == STEPS.index("Revisione")
    assert "#### Istruzioni per la generazione delle casistiche di test" not in [m.value for m in at.markdown]

    at = _click(at, "Indietro")
    at.text_area(key="test_instructions_input").input("Dai priorità ai casi negativi").run()
    assert _state(at).test_instructions == "Dai priorità ai casi negativi"
    at = _click(at, "Continua")
    assert "#### Istruzioni per la generazione delle casistiche di test" in [m.value for m in at.markdown]
    at = _click(at, "Indietro")
    assert at.text_area(key="test_instructions_input").value == "Dai priorità ai casi negativi"


def test_generation_start_draws_the_board_in_a_fresh_slot(docs_dir, monkeypatch):
    """While the pipeline runs the body is drawn in an empty slot (no stale Review cards)."""
    monkeypatch.setattr("frontend.components.progress_step.start_generation", lambda state: None)
    at = _app()
    state = _state(at)
    state.step = len(STEPS) - 1
    state.generation_pending = True
    at.run()
    assert not at.exception
    assert "#### Initiative" not in [m.value for m in at.markdown]
    assert any(m.value == "### Generazione" or "Generazione" in m.value for m in at.subheader)


def test_story_boxes_set_the_origin_and_warn_without_id(docs_dir):
    from frontend.components.documents_step import _store_uploads  # noqa: F401  (callback exists)
    from frontend.documents import CONFLUENCE_STORIES, JIRA_STORIES, selected_documents

    at = _app()
    state = _state(at)
    state.uploaded_documents.update({"ONP-1 a.md": b"x", "storia.md": b"x"})
    state.document_origins.update({"ONP-1 a.md": "jira", "storia.md": "confluence"})
    at = at.run()
    state = _state(at)
    assert [d.name for d in selected_documents(state, group=JIRA_STORIES)] == ["ONP-1 a.md"]
    assert [d.name for d in selected_documents(state, group=CONFLUENCE_STORIES)] == ["storia.md"]
    assert any("senza ID Confluence" in str(e.value) for e in at.get("html"))


# ------------------------------------------------ 🧩 OneApp - Poste Italiane section


def test_only_initiative_name_and_id_are_required(docs_dir):
    at = _go_to_initiative(_app())
    at.text_input(key="init_name").input("Iniziativa").run()
    at = _click(at, "Continua")
    assert _state(at).step == 1 and any("ID iniziativa" in e.value for e in at.error)

    at.text_input(key="init_id").input("INI-1").run()
    at = _click(at, "Continua")  # Application Module, ID requisito utente and EPICA stay empty
    assert _state(at).step == STEPS.index("Revisione")
    assert _state(at).initiative["application_module"] == ""


def test_initiative_fields_are_labeled_and_required_ones_are_marked(docs_dir):
    at = _go_to_initiative(_app())
    labels = {key: at.text_input(key=key).label for key in (
        "init_name", "init_id", "init_application_module", "init_requirement_id", "init_epic")}
    assert labels == {
        "init_name": "Nome iniziativa *",
        "init_id": "ID iniziativa *",
        "init_application_module": "Application Module",
        "init_requirement_id": "ID Requisito Utente",
        "init_epic": "Nome EPICA",
    }


def test_client_features_are_grouped_in_the_plugin_section_below_the_core_ones(docs_dir):
    at = _go_to_initiative(_app())
    headings = [m.value for m in at.markdown if m.value.startswith("#")]
    core = [headings.index(h) for h in (
        "#### Numero di test desiderati", "#### Test Data",
        "#### Istruzioni per la generazione delle casistiche di test")]
    plugin = headings.index("### 🧩 OneApp - Poste Italiane")
    assert max(core) < plugin < headings.index("#### Dati iniziativa") < headings.index("#### Test Boost")


def test_test_boost_toggle_is_disabled_with_titles_only(docs_dir):
    at = _go_to_initiative(_app())
    assert not at.toggle(key="test_boost_input").disabled
    at.toggle(key="titles_only_input").set_value(True).run()
    assert at.toggle(key="test_boost_input").disabled


def test_generation_screen_draws_the_boost_chart_and_the_report_tables(docs_dir, tmp_path):
    import json

    from services.processing_report import make_item

    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _generation_state_with_test_cases(at, 4, 4)
    state.export_file = str(export)
    state.boost_report_json = json.dumps(
        {
            "buckets": [{"fascia": "Oltre 25", "obiettivo": 1, "ottenuto": 1, "percentuale": 25.0}],
            "step_reali": 30,
            "step_aggiunti": 40,
            "avvisi": ["'Caso 2': 20 step, sotto la soglia di 26"],
            "distribuzione": [{"caso": f"Caso {i}", "prima": 8 + i, "dopo": 26} for i in range(4)],
        }
    )
    state.warnings = ["a", "b"]
    state.report_items = [
        make_item("requisito_non_coperto", requirement="Req 1", reason="poco chiaro", suggestion="Chiarire"),
        make_item("istruzione_utente", requirement="Solo 3 test", status="parziale", reason="ne ho fatti 4"),
    ]
    at.run()
    assert not at.exception
    labels = [e.label for e in at.expander]
    assert "Avvisi della generazione · 2" in labels
    assert "Avvisi del Test Boost · 1" in labels
    assert "Requisiti non coperti · 1" in labels
    assert any("Parzialmente rispettata" in str(t.value) for t in at.table)


def test_missing_document_notices_appear_only_after_pressing_continue(docs_dir):
    at = _app()
    assert not any("Nessun documento di requisiti" in str(e.value) for e in at.get("html"))
    assert not any("Nessun design UI" in str(e.value) for e in at.get("html"))
    at = _click(at, "Continua")
    assert any("Nessun documento di requisiti" in str(e.value) for e in at.get("html"))
    assert at.error


def test_boost_box_lists_the_cases_per_exclusive_band(docs_dir, tmp_path):
    import json

    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _generation_state_with_test_cases(at, 4, 4)
    state.export_file = str(export)
    state.boost_report_json = json.dumps(
        {
            "buckets": [{"fascia": "Oltre 25", "obiettivo": 1, "ottenuto": 1, "percentuale": 25.0}],
            "fasce_esclusive": [
                {"fascia": "Oltre 25", "casi": 1, "percentuale": 25.0},
                {"fascia": "21-25", "casi": 3, "percentuale": 75.0},
            ],
            "step_reali": 10,
            "step_aggiunti": 5,
            "avvisi": [],
        }
    )
    at.run()
    assert not at.exception
    assert any("21-25" in str(t.value) for t in at.table)
    assert any("Oltre 25: 1 su 1 richiesti" in c.value for c in at.caption)
