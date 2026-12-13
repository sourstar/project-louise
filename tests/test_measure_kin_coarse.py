"""tools/measure/kin_coarse.py: kin collections scored as one entity — the
entity mapping, the entity RRF, the coarse graph leg and the summary."""
from __future__ import annotations

import json

from tools.measure import kin_coarse as kc


def test_each_record_maps_to_its_entity():
    assert kc.entity_of("step", "step:9", {"source_uid": "met:436535"}) == "met:436535"
    assert kc.entity_of("step", "step:9", {}) == "step:9"          # no source: itself
    assert kc.entity_of("wikipedia", "wikipedia:77", {"qid": "Q42"}) == "Q42"
    assert kc.entity_of("wikipedia", "wikipedia:78", None) == "wikipedia:78"
    assert kc.entity_of("wikidata", "wikidata:42", None) == "Q42"
    assert kc.entity_of("wikidata", "wikidata:1000000031", None) == "P31"
    assert kc.entity_of("record", "met:436535", None) == "met:436535"


def test_rrf_is_deterministic_drops_nothing_and_counts_an_entity_once_per_list():
    a = ["x", "y", "x", "z"]            # x twice: one rank, the first
    b = ["y", "w"]
    got = kc.rrf([a, b])
    assert got == kc.rrf([a, b])
    assert set(got) == {"x", "y", "z", "w"}
    assert got[0] == "y"                 # 1/62 + 1/61 beats x's 1/61
    # equal scores order by entity bytes
    assert kc.rrf([["b"], ["a"]]) == ["a", "b"]


def test_a_list_splits_back_into_its_legs_by_leg_rank():
    hits = [{"entity": "e1", "leg_ranks": {"text": 2, "vector": 1}},
            {"entity": "e2", "leg_ranks": {"text": 1}},
            {"entity": "e3", "leg_ranks": {"catalog": 1}}]
    assert kc.leg_lists(hits) == [["e2", "e1"], ["e1"], ["e3"]]


def test_the_graph_leg_counts_seeds_in_either_direction_and_leaves_seeds_out():
    links = {"Q1": ["Q10"],               # seed Q1 → Q10
             "Q2": [],
             "Q11": ["Q1", "Q2"],         # Q11 → both seeds
             "Q12": ["Q2"]}
    got = kc.graph_list(["Q1", "Q2"], {"Q11", "Q12", "Q13"}, links, order_hint=["Q12", "Q11"])
    assert got[0] == "Q11"                # two seeds
    assert set(got) == {"Q11", "Q10", "Q12"}
    assert got.index("Q12") < got.index("Q10")   # tie at one seed: the hint's order
    assert "Q13" not in got and "Q1" not in got


def _row(pair, target, kind, final, lists, links=None):
    return {"pair": pair, "target": target, "kind": kind, "query": "q", "final": final,
            "lists": lists, **({"links": links} if links is not None else {})}


def test_arms_and_summary_on_a_tiny_capture(tmp_path):
    met = _row("met", "met:1", "content",
               final=[{"entity": "met:2"}, {"entity": "met:3"}, {"entity": "met:1"}],
               lists={"met": {"role": "record", "hits": [
                          {"entity": "met:2", "leg_ranks": {"text": 1}},
                          {"entity": "met:1", "leg_ranks": {"text": 2, "vector": 1}}]},
                      "met-described": {"role": "step", "hits": [
                          {"entity": "met:3", "leg_ranks": {"vector": 1}},
                          {"entity": "met:1", "leg_ranks": {"vector": 2, "text": 1}}]}})
    arms = kc.arms(met)
    assert arms["A"].index("met:1") == 2
    assert arms["B"][0] == "met:1"        # found by both: four votes
    assert arms["R"][0] == "met:1"
    assert "C" not in arms
    wiki = _row("wiki", "Q5", "relational",
                final=[{"entity": "Q9"}],
                lists={"wikipedia": {"role": "wikipedia", "hits": [{"entity": "Q9", "leg_ranks": {}},
                                                                    {"entity": "Q5", "leg_ranks": {}}]},
                       "wikidata": {"role": "wikidata", "hits": [{"entity": "Q7", "leg_ranks": {}}]}},
                links={"Q5": ["Q7"]})
    assert "C" in kc.arms(wiki)
    p = tmp_path / "cap.jsonl"
    for r in (met, wiki):
        kc.append_jsonl(p, r)
    lines = kc.summarise(kc.read_jsonl(p))
    a = next(x for x in lines if (x["pair"], x["kind"], x["arm"]) == ("met", "content", "A"))
    b = next(x for x in lines if (x["pair"], x["kind"], x["arm"]) == ("met", "content", "B"))
    assert a["R@1"] == 0 and a["MRR@10"] == 1 / 3
    assert b["R@1"] == 1 and b["wlt"] == (1, 0, 0)
    assert "| met | content | B |" in kc.table(lines)


def test_queries_read_from_the_tsv(tmp_path):
    q = tmp_path / "q.tsv"
    q.write_text("# pair\ttarget\tkind\ttext\nmet\tmet:1\tcontent\ta dog asleep by a fire\n",
                 encoding="utf-8")
    assert kc.read_queries(q) == [{"pair": "met", "target": "met:1", "kind": "content",
                                   "query": "a dog asleep by a fire"}]


def test_a_search_that_withheld_a_leg_is_refused(monkeypatch):
    from app import collections as collections_mod

    class C:
        name = "met"
    monkeypatch.setattr(collections_mod, "reranker_for", lambda c: object())
    assert kc.withheld({"legs_withheld": [{"collection": "met"}]}, [C()])
    assert kc.withheld({"rerank_withheld": [{"collection": "met", "reason": "timeout"}]}, [C()])
    assert kc.withheld({}, [C()]) is None
    json.dumps(kc.DEFAULT_COLLECTIONS)
