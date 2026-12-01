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
    return _click(at, "Continue")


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
    at = _click(_app(), "Continue")
    assert _state(at).step == 0
    assert at.error


def test_uploaded_documents_are_listed_with_their_colored_label(docs_dir):
    at = _app()
    at = _upload(at, "login.md")
    at = _upload(at, "specs.docx")
    at = _upload(at, "home.png", group="ui")
    badges = _badges(at)
    # one badge in each upload box, one per listed file and the two counters
    assert sum(":blue-badge[" in b and "Requirements" in b for b in badges) >= 3
    assert sum(":violet-badge[" in b and "UI" in b for b in badges) >= 2
    assert {"login.md", "specs.docx", "home.png"} <= {
        w.value.split(" ", 1)[1] for w in at.markdown if "login.md" in w.value or "specs.docx" in w.value or "home.png" in w.value
    }


def test_remove_drops_an_uploaded_document(docs_dir):
    at = _app()
    at = _upload(at, "new.md")
    at = at.button(key="rm_upload_new.md").click().run()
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
    at = _click(at, "Continue")
    assert _state(at).step == 0
    assert at.error


def test_uploads_survive_going_to_the_next_step_and_back(docs_dir):
    at = _app()
    at = _upload(at, "home.png", group="ui")
    at = _go_to_initiative(at)
    at = _click(at, "Back")
    assert list(_state(at).uploaded_documents) == ["a.md"]
    assert list(_state(at).uploaded_ui) == ["home.png"]


def test_review_lists_requirements_and_ui_designs(docs_dir):
    at = _app()
    at = _upload(at, "flow.pdf", group="ui")
    at = _fill_initiative(_go_to_initiative(at))
    at.number_input(key="test_count_input").set_value(3).run()
    at = _click(at, "Continue")
    headings = [m.value for m in at.markdown]
    assert "#### Requirements · 1" in headings
    assert "#### UI designs · 1" in headings


def test_initiative_requires_all_fields(docs_dir):
    at = _go_to_initiative(_app())
    assert _state(at).step == 1
    at.text_input(key="init_name").input("only name").run()
    at = _click(at, "Continue")
    assert _state(at).step == 1
    assert len(at.error) >= 1


def test_test_count_must_be_at_least_one(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    assert _state(at).step == 1
    at = _click(at, "Continue")
    assert _state(at).step == 1
    assert at.error


def test_full_flow_reaches_review_and_keeps_values(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    at.number_input(key="test_count_input").set_value(3).run()
    at = _click(at, "Continue")
    state = _state(at)
    assert state.step == STEPS.index("Review")
    assert state.test_count == 3
    assert state.initiative["name"] == "value of init_name"
    assert any(b.label == "Generate Test List" for b in at.button)

    # Going back keeps what the user typed.
    at = _click(at, "Back")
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
    assert len(at.get("download_button")) == 1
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
    assert at.expander[0].label == "Prepared input (requirements text)"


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
        "Requested (indicative)": str(requested),
        "Generated": str(generated),
        "Difference": difference,
    }


def test_generation_card_names_the_precise_mode(docs_dir, tmp_path):
    export = tmp_path / "Export.xlsm"
    export.write_bytes(b"xlsm")
    at = _app()
    state = _generation_state_with_test_cases(at, 6, 4)
    state.export_file = str(export)
    state.test_count_mode = "preciso"
    at.run()
    assert not at.exception
    assert {m.label for m in at.metric} == {"Requested (precise)", "Generated", "Difference"}
    assert any("Precise mode" in c.value for c in at.caption)


def test_test_count_mode_defaults_to_indicative_and_is_remembered(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    assert _state(at).step == 1
    assert at.segmented_control(key="test_count_mode_input").value == "Indicativo"
    assert _state(at).test_count_mode == "indicativo"

    at.segmented_control(key="test_count_mode_input").set_value("Preciso").run()
    assert _state(at).test_count_mode == "preciso"

    at.number_input(key="test_count_input").set_value(5).run()
    at = _click(at, "Continue")  # review
    assert _state(at).step == STEPS.index("Review")
    at = _click(at, "Back")
    assert at.segmented_control(key="test_count_mode_input").value == "Preciso"
    assert _state(at).test_count_mode == "preciso"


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
    at.number_input(key="test_count_input").set_value(5).run()
    at = _click(at, "Continue")  # review
    assert not at.exception
    assert any("Attivo" in m.value for m in at.markdown)
    at = _click(at, "Back")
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
    assert any("Not met" in m.value for m in at.markdown)  # st.badge is rendered as markdown
    assert any("40 steps added" in c.value for c in at.caption)


def test_boost_stage_is_skipped_when_off():
    from frontend.actions import _work_boost
    from frontend.state import AppState

    state = AppState()
    state.test_cases_json = '{"test_cases": []}'
    assert _work_boost(state, lambda _: None) == "Off · skipped"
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
    assert "distribution met" in detail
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
    assert "Conflitti tra fonti · 1" in titles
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
    assert STEPS == ("Documents", "Initiative & Tests", "Review", "Generation")
    at = _go_to_initiative(_app())
    assert at.text_input(key="init_name")
    assert at.number_input(key="test_count_input")
    assert at.toggle(key="test_boost_input")
    assert at.text_area(key="test_instructions_input").value == ""


def test_instructions_are_optional_remembered_and_shown_in_review(docs_dir):
    at = _fill_initiative(_go_to_initiative(_app()))
    at.number_input(key="test_count_input").set_value(3).run()
    at = _click(at, "Continue")  # no instructions: still allowed
    assert _state(at).step == STEPS.index("Review")
    assert "#### Istruzioni per i test" not in [m.value for m in at.markdown]

    at = _click(at, "Back")
    at.text_area(key="test_instructions_input").input("Dai priorità ai casi negativi").run()
    assert _state(at).test_instructions == "Dai priorità ai casi negativi"
    at = _click(at, "Continue")
    assert "#### Istruzioni per i test" in [m.value for m in at.markdown]
    at = _click(at, "Back")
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
    assert any(m.value == "### Generation" or "Generation" in m.value for m in at.subheader)
