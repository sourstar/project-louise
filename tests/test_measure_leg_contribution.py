"""tools/measure/leg_contribution.py: each leg's share of the final top k, and
the quality of each mode on a judged set, from the product's search."""
from __future__ import annotations

import json

import pytest

from tools.measure import leg_contribution as lc


def test_it_scores_each_mode_and_attributes_each_hit_to_its_legs(tmp_path):
    q = tmp_path / "q.tsv"
    q.write_text("WQ1#T\ten\tMoby Dick Melville\nWQ2\tit\tla balena bianca\n", encoding="utf-8")
    w = tmp_path / "w.json"
    w.write_text(json.dumps([{"work": "WQ1", "books": ["gutenberg:15"]},
                             {"work": "WQ2", "books": ["gutenberg:2701"]}]), encoding="utf-8")

    def search(collections, text, k, mode, translate, kind="all"):
        hits = {"hybrid": [{"uid": "gutenberg:15", "leg_ranks": {"text": 1, "vector": 3}},
                           {"uid": "gutenberg:2701", "leg_ranks": {"vector": 1}},
                           {"uid": "gutenberg:9", "leg_ranks": {"catalog": 1}}],
                "fts": [{"uid": "gutenberg:15"}],
                "dense": [{"uid": "gutenberg:9"}, {"uid": "gutenberg:2701"}],
                "catalog": []}[mode]
        return {"hits": hits}
    out = tmp_path / "out.jsonl"
    lc.run(lc.load_queries(q), lc.load_works(w), out, collections=["gutenberg"], k=10,
           modes=lc.MODES, search=search)
    rep = lc.report([json.loads(x) for x in out.read_text().splitlines()])
    assert rep["quality"]["hybrid"] == {"n": 2, "mrr": 0.75, "r1": 0.5, "r5": 1.0, "r10": 1.0}
    assert rep["quality"]["fts"]["r10"] == 0.5 and rep["quality"]["catalog"]["r10"] == 0.0
    assert rep["quality"]["dense"]["mrr"] == 0.25
    assert rep["attribution"]["all_hits"]["text+vector"] == round(2 / 6, 3)
    assert rep["attribution"]["found_by_leg"]["vector"] == round(4 / 6, 3)
    assert rep["judged_found_by_one_leg_alone"]["vector"] == 0.5, "WQ2's book, the vector's alone"
    assert rep["n_judged_hits"] == 2 and rep["errors"] == 0


def _files(tmp_path):
    q = tmp_path / "q.tsv"
    q.write_text("WQ1\ten\tMoby Dick\n", encoding="utf-8")
    w = tmp_path / "w.json"
    w.write_text(json.dumps([{"work": "WQ1", "books": ["gutenberg:15"]}]), encoding="utf-8")
    return lc.load_queries(q), lc.load_works(w)


def test_the_catalogue_alone_is_scored_on_its_own_list(tmp_path):
    """2026-11-30: catalog scored 0.0 on 100 queries — its mode answers in
    `catalog`, never in `hits`."""
    qs, ws = _files(tmp_path)
    out = tmp_path / "out.jsonl"
    lc.run(qs, ws, out, collections=["gutenberg"], k=10, modes=("catalog",),
           search=lambda *a, **kw: {"hits": [], "catalog": [{"book_id": 9}, {"book_id": 15}]})
    assert json.loads(out.read_text())["rank"] == 2


def test_a_leg_that_did_not_answer_stops_the_run_saying_why(tmp_path):
    """2026-11-30: dense 0.0 on 100 queries was a query encoder refused
    (no_room_on_device), never a measurement."""
    qs, ws = _files(tmp_path)
    out = tmp_path / "out.jsonl"
    with pytest.raises(lc.LegWithheld, match="vector"):
        lc.run(qs, ws, out, collections=["gutenberg"], k=10, modes=("dense",),
               search=lambda *a, **kw: {"hits": []})
    with pytest.raises(lc.LegWithheld, match="catalog: index"):
        lc.run(qs, ws, out, collections=["gutenberg"], k=10, modes=("hybrid",),
               search=lambda *a, **kw: {"hits": [{"uid": "gutenberg:15", "leg_ranks": {"text": 1}}],
                                        "legs_withheld": [{"leg": "catalog", "reason": "index"}]})
    # asked to go on, it records and counts them
    lc.run(qs, ws, out, collections=["gutenberg"], k=10, modes=("dense",),
           search=lambda *a, **kw: {"hits": []}, strict=False)
    rep = lc.report([json.loads(x) for x in out.read_text().splitlines()])
    assert sum(rep["withheld"].values()) == 3
