"""tools/measure/leg_contribution.py: each leg's share of the final top k, and
the quality of each mode on a judged set, from the product's search."""
from __future__ import annotations

import json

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
