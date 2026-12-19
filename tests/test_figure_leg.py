"""The figure leg (docs/notes/figure-embeddings.md D6; 05 §5.1 amended
2026-12-13): the query's vector against the collection's `figures` table,
each figure hit read as the chunk of its record that places it, fused by RRF
as a leg of its own — off until measured on the judged sets.

What is pinned here: the leg is OFF by default; with no figure list the
fusion is exactly what it was (the leg order only appended); a figure hit is
the placing chunk with the stored fields, the record its unit; the record
keeps the best chunk of another leg on a tie and says which picture found it;
the restriction is a prefilter on this leg as on every other; and a result
says the leg's rank only where it ran."""
from types import SimpleNamespace

import pytest

from app.engines import embeddings
from app.store import figure_vectors as fv, fts
from app.ask import retrieval

DIM = 4


def h(uid: str, seq: int, source: str, **kw) -> dict:
    return {"chunk_id": f"{uid}:{seq}:1", "book_id": int(uid.split(":")[1]), "source": source,
            "text": f"{uid} chunk {seq}", **kw}


def test_the_leg_is_off_until_measured_and_approved():
    assert retrieval.FIGURE_LEG is False
    assert retrieval._LEGS[:3] == ("text", "vector", "catalog"), \
        "the figure leg is appended: every tie the other legs had is broken as before"


def test_without_a_figure_list_the_fusion_is_what_it_was():
    text = [h("g:7", 3, "fts:en"), h("g:8", 0, "fts:en")]
    dense = [h("g:8", 4, "dense"), h("g:7", 9, "dense")]
    merged = retrieval._merge_rrf([text, dense])
    assert all("figure" not in m["leg_ranks"] and "matched_figure" not in m for m in merged)
    assert [m["leg_ranks"] for m in merged] == [{"text": 1, "vector": 2}, {"text": 2, "vector": 1}]


def test_a_figure_list_is_a_leg_of_its_own_and_the_record_says_which_picture_found_it():
    text = [h("g:7", 3, "fts:en"), h("g:8", 0, "fts:en")]
    dense = [h("g:8", 4, "dense")]
    pic = {"hash": "sha256:" + "ab" * 32, "seq": 2}
    figs = [h("g:9", 5, "figure", figure=pic), h("g:7", 1, "figure", figure={"hash": "sha256:" + "cd" * 32,
                                                                              "seq": 0})]
    merged = {retrieval.record_of(m): m for m in retrieval._merge_rrf([text, dense, figs])}
    assert merged["g:9"]["leg_ranks"] == {"figure": 1}
    assert merged["g:9"]["chunk_id"] == "g:9:5:1", "found by its picture alone: the chunk that places it"
    assert merged["g:9"]["matched_figure"] == pic
    assert merged["g:9"]["rrf"] == pytest.approx(1 / 61)
    seven = merged["g:7"]
    assert seven["leg_ranks"] == {"text": 1, "figure": 2}
    assert seven["chunk_id"] == "g:7:3:1", "the text leg ranked it higher: its chunk is carried"
    assert seven["matched_figure"]["seq"] == 0, "and the picture that found it is said all the same"
    assert seven["rrf"] == pytest.approx(1 / 61 + 1 / 62)
    assert "matched_figure" not in merged["g:8"]


def test_on_a_tie_the_record_carries_the_other_leg_s_chunk():
    figs = [h("g:1", 7, "figure", figure={"hash": "sha256:" + "ab" * 32, "seq": 0})]
    dense = [h("g:1", 2, "dense")]
    (one,) = retrieval._merge_rrf([dense, figs])
    assert one["leg_ranks"] == {"vector": 1, "figure": 1} and one["chunk_id"] == "g:1:2:1"


# ---- the leg itself ----------------------------------------------------------------

def _row(uid: str, seq: int, v: list[float], chunk_seq: int) -> dict:
    return {"id": fv.figure_id(uid, seq), "book_id": int(uid.split(":")[1]), "seq": seq,
            "figure": f"{seq:02x}" * 32, "chunk": f"{uid}:{chunk_seq}:1", "vector": v,
            embeddings.SOURCE_COLUMN: None}


@pytest.fixture
def held(tmp_path, monkeypatch):
    c = SimpleNamespace(name="t", lance_dir=tmp_path / "lance")
    fv.write(c, [_row("g:1", 0, [1.0, 0.0, 0.0, 0.0], 4), _row("g:1", 1, [0.9, 0.1, 0.0, 0.0], 9),
                 _row("g:2", 0, [0.8, 0.2, 0.0, 0.0], 0), _row("g:3", 0, [0.0, 1.0, 0.0, 0.0], 1)],
             dim=DIM, dtype="f32")
    stored = {"g:1:4:1": {"book_id": 1, "chapter": "I", "lang": "en", "text": "[Illustration: a whale]"},
              "g:1:9:1": {"book_id": 1, "chapter": "II", "lang": "en", "text": "later"},
              "g:2:0:1": {"book_id": 2, "chapter": "", "lang": "fr", "text": "une baleine"}}
    asked: list[list[str]] = []

    def rows(collection, ids):
        asked.append(list(ids))
        return {i: stored[i] for i in ids if i in stored}
    monkeypatch.setattr(fts, "chunk_rows_by_id", rows)
    return SimpleNamespace(c=c, asked=asked)


def test_a_figure_hit_is_its_placing_chunk_read_in_one_lookup(held):
    hits = retrieval._figure_leg(None, held.c, [1.0, 0.0, 0.0, 0.0], 5, {}, ())
    assert [x["chunk_id"] for x in hits] == ["g:1:4:1", "g:1:9:1", "g:2:0:1"], \
        "g:3's chunk is not in the text index: left out, never a hit without text"
    first = hits[0]
    assert first["source"] == retrieval.FIGURE_SOURCE and first["text"] == "[Illustration: a whale]"
    assert first["figure"] == {"hash": "sha256:" + "00" * 32, "seq": 0}
    assert first["lang"] == "en" and first["chapter"] == "I" and first["score"] == pytest.approx(1.0)
    assert len(held.asked) == 1, "one lookup for the list"


def test_the_restriction_is_a_prefilter_on_this_leg_too(held, monkeypatch):
    v = [1.0, 0.0, 0.0, 0.0]
    assert {x["book_id"] for x in retrieval._figure_leg(None, held.c, v, 5, {"book_ids": [2]}, ())} == {2}
    assert {x["book_id"] for x in retrieval._figure_leg(None, held.c, v, 5, {}, ("fr",))} == {2}
    from app.engines import validity as validity_mod
    monkeypatch.setattr(validity_mod, "admit", lambda con, window, ids: {1})
    got = retrieval._figure_leg(None, held.c, v, 5, {"validity": {"as_of": 1}}, ())
    assert {x["book_id"] for x in got} == {1}


def test_a_collection_without_figure_vectors_has_no_figure_leg(tmp_path):
    c = SimpleNamespace(name="t", lance_dir=tmp_path / "lance")
    assert retrieval._figure_leg(None, c, [1.0, 0.0, 0.0, 0.0], 5, {}, ()) == []


# ---- the result (05 §5.3) ----------------------------------------------------------

def _result(hit, red=False):
    from app.ask import results
    ctx = {"collection_id": "c", "lineage_id": "l", "snapshot_id": "s", "trust_level": "local",
           "certification": None, "figures": [], "red": red}
    return results.result_of(SimpleNamespace(plugin="gutenberg", name="gutenberg"), ctx, hit, 1,
                             own_key=None, reranked=False)


def test_a_result_says_the_figure_leg_only_where_it_ran():
    plain = _result({"book_id": 7, "chunk_id": "gutenberg:7:3:1", "leg_ranks": {"text": 1}})
    assert plain["legs"] == {"text": 1, "vector": None, "catalog": None} and "matched_figure" not in plain
    pic = {"hash": "sha256:" + "ab" * 32, "seq": 2}
    found = _result({"book_id": 7, "chunk_id": "gutenberg:7:3:1", "leg_ranks": {"text": 1, "figure": 3},
                     "matched_figure": pic})
    assert found["legs"]["figure"] == 3
    assert found["matched_figure"]["hash"] == pic["hash"] and found["matched_figure"]["seq"] == 2
    assert found["matched_figure"]["url"].startswith("/api/ask/figure?collection=gutenberg&uid=gutenberg%3A7")
    red = _result({"book_id": 7, "chunk_id": "gutenberg:7:3:1", "leg_ranks": {"figure": 1},
                   "matched_figure": pic}, red=True)
    assert "matched_figure" not in red, "a red collection's figures are never served"


# ---- in the search ------------------------------------------------------------------

def test_on_the_search_takes_the_vector_leg_s_own_vector_and_fuses_the_figure_list(
        isolated_config, monkeypatch, tmp_path):
    """FIGURE_LEG on (a measurement's process): the vector leg keeps its query
    vector, the figure leg is asked with it — never a second embedding — and
    its list is fused after the vector leg's. Off, it is never asked."""
    from app.hold import copy_state
    from tests.test_entity_boost import _Plan, _manifest
    c, con = _manifest(tmp_path)
    vec = [0.5, 0.5, 0.5, 0.5]
    embedded: list[str] = []

    def dense(query, depth, collection=None, kept=None, **kw):
        embedded.append(query)
        if kept is not None:
            kept["vector"] = vec
        return [h("gutenberg:2", 0, "dense")]
    asked: list = []

    def leg(con_, collection, vector, limit, restrict, langs):
        asked.append(vector)
        return [h("gutenberg:5", 3, "figure", figure={"hash": "sha256:" + "ab" * 32, "seq": 1})]
    monkeypatch.setattr(retrieval.embeddings, "search_records", dense)
    monkeypatch.setattr(retrieval, "_figure_leg", leg)
    monkeypatch.setattr(copy_state, "vector_leg_withheld", lambda coll: None)
    monkeypatch.setattr(retrieval.collections_mod, "reranker_for", lambda coll: None)

    off = retrieval._search_one_collection(con, c, "whale", 5, "dense", False, [], _Plan())
    assert asked == [] and [retrieval.record_of(m) for m in off["merged"]] == ["gutenberg:2"]

    monkeypatch.setattr(retrieval, "FIGURE_LEG", True)
    on = retrieval._search_one_collection(con, c, "whale", 5, "dense", False, [], _Plan())
    assert asked == [vec] and len(embedded) == 2, "one embedding a search: the leg reuses its vector"
    merged = {retrieval.record_of(m): m for m in on["merged"]}
    assert merged["gutenberg:5"]["leg_ranks"] == {"figure": 1}
    assert merged["gutenberg:5"]["matched_figure"]["seq"] == 1
    assert "figure" in on["timings"]
