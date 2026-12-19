"""A search's hits are given a first-publication year only from a collection
whose records can state one (app/ask/works.py STATES_FIRST_PUBLICATION):
wikidata's searches read record parts for a year no wikidata record states,
on one thread (München, 2026-12-01). And RAGE's candidate search is the
vector leg alone (retrieval.vector_candidates)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.ask import retrieval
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


def test_the_candidate_search_is_the_vector_leg_alone(tmp_path, monkeypatch):
    """The leg's own calls, under the query claim; one record per item, in
    the leg's order (the record's best chunk, `_merge_rrf` of the one list)."""
    from app.hold import copy_state
    from app.engines import embeddings, validity
    from app.store import vector_parts
    from app.rage import dispatch
    seen = {}
    monkeypatch.setattr(vector_parts, "layout", lambda c: None)
    monkeypatch.setattr(copy_state, "vector_leg_withheld", lambda c: None)
    monkeypatch.setattr(validity, "window", lambda c, as_of: None)
    claims = []
    real = dispatch.interactive

    def claim(level):
        claims.append(level)
        return real(level)
    monkeypatch.setattr(dispatch, "interactive", claim)

    def leg(query, depth, **kw):
        seen.update(query=query, depth=depth, **kw)
        return [{"chunk_id": f"wikidata:{i}:0:1", "book_id": i, "score": 1.0 - i / 100, "source": "dense",
                 "text": f"item {i}", "lang": "en", "chapter": ""} for i in (5, 5, 2, 9, 1)]
    monkeypatch.setattr(embeddings, "search_records", leg)
    got = retrieval.vector_candidates(object(), _coll(tmp_path), "Lincoln", 3)
    assert seen["query"] == "Lincoln" and seen["depth"] == 3 and "langs" not in seen
    assert claims == [dispatch.Level.QUERY]
    assert [retrieval.record_of(h) for h in got] == ["wikidata:5", "wikidata:2", "wikidata:9"]

def _coll(tmp_path, *, table: bool = True):
    if table:
        (tmp_path / "chunks.lance").mkdir()
    return SimpleNamespace(name="wikidata", lance_dir=tmp_path, vector_part=None)


def test_a_collection_with_no_table_here_raises_never_answers_nothing(tmp_path, monkeypatch):
    """München, 2026-12-01 10:00Z: 0 hits for every item of the c20b run, at
    once, and every book linked nothing."""
    from app.store import vector_parts
    monkeypatch.setattr(vector_parts, "layout", lambda c: None)
    with pytest.raises(retrieval.CandidatesUnavailable, match="no vector table"):
        retrieval.vector_candidates(object(), _coll(tmp_path, table=False), "Darwin", 3)


def test_a_withheld_leg_raises_with_its_reason(tmp_path, monkeypatch):
    from app.hold import copy_state
    from app.store import vector_parts
    monkeypatch.setattr(vector_parts, "layout", lambda c: None)
    monkeypatch.setattr(copy_state, "vector_leg_withheld", lambda c: "its run failed the gate")
    with pytest.raises(retrieval.CandidatesUnavailable, match="failed the gate"):
        retrieval.vector_candidates(object(), _coll(tmp_path), "Darwin", 3)


def test_a_failing_leg_raises_its_own_error(tmp_path, monkeypatch):
    from app.hold import copy_state
    from app.engines import embeddings, validity
    from app.store import vector_parts
    monkeypatch.setattr(vector_parts, "layout", lambda c: None)
    monkeypatch.setattr(copy_state, "vector_leg_withheld", lambda c: None)
    monkeypatch.setattr(validity, "window", lambda c, as_of: None)

    def boom(*a, **kw):
        raise embeddings.EndpointTimedOut("the query encoder")
    monkeypatch.setattr(embeddings, "search_records", boom)
    with pytest.raises(embeddings.EndpointTimedOut):
        retrieval.vector_candidates(object(), _coll(tmp_path), "Darwin", 3)
