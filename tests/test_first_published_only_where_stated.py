"""A search's hits are given a first-publication year only from a collection
whose records can state one (app/ask/works.py STATES_FIRST_PUBLICATION):
wikidata's searches read record parts for a year no wikidata record states,
on one thread (München, 2026-12-01). And RAGE's candidate search is the
vector leg alone (retrieval.vector_candidates)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import retrieval
from app.ask import works


@pytest.mark.parametrize("plugin, read", [("wikidata", False), ("wikipedia", False), ("met", False),
                                          ("gutenberg", True), ("pubmed", True), ("normattiva", True)])
def test_the_facts_are_read_only_where_a_year_can_be_stated(monkeypatch, plugin, read):
    calls = []
    monkeypatch.setattr(works, "facts_for", lambda c, want, root=None: calls.append(want) or {})
    hits = [{"chunk_id": f"{plugin}:1:0:1", "book_id": 1}]
    works.attach_first_published(SimpleNamespace(codex=object(), plugin=plugin, name=plugin), hits)
    assert bool(calls) is read
    assert "first_published" not in hits[0]


def test_the_candidate_search_is_the_vector_leg_alone(monkeypatch):
    seen = {}

    def leg(con, collection, query, k, mode, translate, entity_ids, *a, **kw):
        seen.update(mode=mode, translate=translate, k=k)
        return {"merged": [{"uid": f"wikidata:Q{i}"} for i in range(1, 9)]}
    monkeypatch.setattr(retrieval, "_search_one_collection", leg)
    got = retrieval.vector_candidates(object(), object(), "Lincoln", 3)
    assert seen == {"mode": "dense", "translate": False, "k": 3}
    assert [h["uid"] for h in got] == ["wikidata:Q1", "wikidata:Q2", "wikidata:Q3"]
