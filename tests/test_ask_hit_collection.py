"""An Ask hit names the collection SEARCHED, not the first of its plugin
(operator, 2026-12-10: a Gutenberg Qwen3 search labelled its hits
"Project Gutenberg · Nemotron" — both collections say "gutenberg:")."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.surfaces import web


@pytest.fixture
def two_gutenbergs(monkeypatch):
    held = [SimpleNamespace(name="gutenberg-nemo", plugin="gutenberg"),
            SimpleNamespace(name="gutenberg-qwen3", plugin="gutenberg")]
    monkeypatch.setattr(web.collections_mod, "load_public", lambda: held)
    monkeypatch.setattr(web.query_service, "run_search",
                        lambda *a, **k: {"hits": [{"chunk_id": "gutenberg:6570:42:1", "book_id": 6570}]})
    for stub in ("_attach_annotations", "_attach_figures", "_attach_plates", "_attach_history"):
        monkeypatch.setattr(web, stub, lambda *a, **k: None)
    from app.ask import pictures
    monkeypatch.setattr(pictures, "attach", lambda r: None)
    monkeypatch.setattr(web.db, "control", lambda: None)
    monkeypatch.setattr(web.db, "log_query", lambda *a, **k: None)


@pytest.mark.parametrize("searched", ["gutenberg-qwen3", "gutenberg-nemo"])
def test_a_hit_names_the_collection_searched(two_gutenbergs, searched):
    out = web._ask_searched(web.AskQueryBody(query="x", collections=[searched]))
    assert out["hits"][0]["source_collection"] == searched


def test_a_hit_from_a_search_of_every_collection_still_names_one(two_gutenbergs):
    out = web._ask_searched(web.AskQueryBody(query="x"))
    assert out["hits"][0]["source_collection"] == "gutenberg-nemo"
