"""Origine dei documenti: ``source``, ID Jira/Confluence dal nome file, avvisi."""

from __future__ import annotations

import pytest

from services.source_origin import (
    SourceOrigin,
    apply_origins,
    missing_id_warning,
    parse_origin,
    story_id_from_filename,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ONP-35194- CAMBIO PIANO.md", "ONP-35194"),
        ("ONP- 41080- Drawer conferma.md", "ONP-41080"),
        ("onp-12_storia.md", "ONP-12"),
        ("requisiti generali.pdf", None),
        ("v2-2024.md", None),
    ],
)
def test_story_id_from_filename(name, expected):
    assert story_id_from_filename(name) == expected


def test_parse_origin_defaults_to_general():
    assert parse_origin(None) is SourceOrigin.GENERALE
    assert parse_origin("jira") is SourceOrigin.JIRA
    assert parse_origin("sconosciuto") is SourceOrigin.GENERALE


def _req(source_id, **extra):
    return {"source": "X", "source_id": source_id, "jira_id": None, "confluence_id": None, **extra}


def test_apply_origins_sets_source_and_ids():
    reqs = [_req("ONP-1 a.md"), _req("ONP-2 b.md"), _req("generale.xlsx")]
    origins = {"ONP-1 a.md": "jira", "ONP-2 b.md": "confluence", "generale.xlsx": "generale"}
    assert apply_origins(reqs, origins) == []
    assert (reqs[0]["source"], reqs[0]["jira_id"], reqs[0]["confluence_id"]) == ("JIRA", "ONP-1", None)
    assert (reqs[1]["source"], reqs[1]["confluence_id"], reqs[1]["jira_id"]) == ("CONFLUENCE", "ONP-2", None)
    assert (reqs[2]["source"], reqs[2]["jira_id"], reqs[2]["confluence_id"]) == ("GENERALE", None, None)


def test_apply_origins_reports_missing_id_once_per_document():
    reqs = [_req("storia.md"), _req("storia.md")]
    assert apply_origins(reqs, {"storia.md": "jira"}) == [("storia.md", SourceOrigin.JIRA)]
    assert reqs[0]["jira_id"] is None


def test_model_id_is_kept_when_filename_has_none():
    reqs = [_req("storia.md", confluence_id="PAGE-9")]
    assert apply_origins(reqs, {"storia.md": "confluence"}) == []
    assert reqs[0]["confluence_id"] == "PAGE-9"


def test_missing_id_warning_only_for_stories_without_id():
    assert missing_id_warning("ONP-1.md", SourceOrigin.JIRA) is None
    assert missing_id_warning("storia.md", SourceOrigin.GENERALE) is None
    assert "Jira" in missing_id_warning("storia.md", SourceOrigin.JIRA)
