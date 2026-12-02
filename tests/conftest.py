"""Shared test setup."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_document_cache(tmp_path, monkeypatch):
    """The tests never read or write the real cache of Gemini results (data/input/cache)."""
    import services.doc_cache as doc_cache

    monkeypatch.setattr(doc_cache, "CACHE_DIR", tmp_path / "doc-cache")
