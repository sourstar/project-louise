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


def test_weighted_rrf_scales_a_lists_votes_and_drops_nothing():
    # a's rank 1 at weight 0.5 (0.5/61) loses to b's rank 1 at weight 1 (1/61)
    assert kc.rrf([["a"], ["b"]], weights=[0.5, 1.0]) == ["b", "a"]
    assert kc.rrf([["a"], ["b"]], weights=[0.0, 1.0]) == ["b", "a"]   # weight 0 still lists it


def test_the_accuracy_arms_appear_only_where_an_accuracy_is_known_and_below_one():
    lists = {"met": {"role": "record", "accuracy": 1.0,
                     "hits": [{"entity": "met:2", "leg_ranks": {"text": 1}},
                              {"entity": "met:1", "leg_ranks": {"text": 2}}]},
             "met-described": {"role": "step", "accuracy": 0.5,
                               "hits": [{"entity": "met:1", "leg_ranks": {"text": 1}},
                                        {"entity": "met:3", "leg_ranks": {"text": 2}}]}}
    row = _row("met", "met:1", "content", final=[{"entity": "met:2"}], lists=lists)
    got = kc.arms(row)
    assert got["R"][0] == "met:1"         # two votes beat one
    assert got["Ra"][0] == "met:1"        # 1/62 + 0.5/61 still beats 1/61
    assert set(got["Ra"]) == set(got["R"])
    # not measured: no accuracy arm, never a borrowed number
    lists["met-described"]["accuracy"] = None
    assert "Ra" not in kc.arms(row)
    # an older capture without the field takes it from --accuracy
    del lists["met-described"]["accuracy"], lists["met"]["accuracy"]
    assert "Ra" not in kc.arms(row)
    assert "Ra" in kc.arms(row, {"met": 1.0, "met-described": 0.8})
    # wiki: what the source states is 1.0, so no accuracy arm
    lists2 = {"wikipedia": {"role": "wikipedia", "accuracy": 1.0, "hits": []},
              "wikidata": {"role": "wikidata", "accuracy": 1.0, "hits": []}}
    assert "Ra" not in kc.arms(_row("wiki", "Q1", "relational", final=[], lists=lists2, links={}))


def test_the_comparison_puts_each_arm_at_1_0_beside_its_actual_accuracy():
    # the target met:1 is first in the description's list only; at 1.0 its two
    # votes win, at accuracy 0.01 The Met's own first record wins
    lists = {"met": {"role": "record", "accuracy": 1.0,
                     "hits": [{"entity": "met:2", "leg_ranks": {"text": 1}},
                              {"entity": "met:1", "leg_ranks": {"text": 3}}]},
             "met-described": {"role": "step", "accuracy": 0.01,
                               "hits": [{"entity": "met:1", "leg_ranks": {"text": 1}}]}}
    rows = [_row("met", "met:1", "content", final=[{"entity": "met:2"}], lists=lists)]
    lines = kc.compare_accuracy(rows)
    r = next(x for x in lines if x["kind"] == "content" and x["arm"] == "R → Ra")
    assert r["MRR@10 1.0"] == 1.0 and r["MRR@10 actual"] == 0.5
    assert r["wlt"] == (0, 1, 0) and r["changed"] == 1
    assert r["down"] == (1, -1.0) and r["up"] == (0, 0.0)
    assert r["accuracy"] == {"met": 1.0, "met-described": 0.01}
    assert "| met | content | R → Ra |" in kc.compare_table(lines)
    # a pair all at 1.0 (wiki) has nothing to compare, and says why
    assert kc.compare_accuracy([]) == [] and "No accuracy comparison" in kc.compare_table([])


def test_a_collection_the_source_states_is_accurate_by_rule_and_a_step_sister_reads_her_entry():
    import types

    from app.hold import reliability
    assert kc.accuracy_of(types.SimpleNamespace(codex=types.SimpleNamespace(step_of=None))) == 1.0
    method = {"model": {"label": "m", "weights": "sha256:" + "0" * 64}, "prompt": {"sha256": "1" * 64}}
    key = reliability.keys_of(method)[0]
    her = types.SimpleNamespace(codex=types.SimpleNamespace(
        step_of={"method": method},
        reliability=({"method": key, "stratum": {}, "units": [[3, 1, 0], [1, 0, 0]]},)))
    assert kc.accuracy_of(her) == 0.8
    her.codex.reliability = ()
    assert kc.accuracy_of(her) is None


def test_queries_read_from_the_tsv(tmp_path):
    q = tmp_path / "q.tsv"
    q.write_text("# pair\ttarget\tkind\ttext\nmet\tmet:1\tcontent\ta dog asleep by a fire\n",
                 encoding="utf-8")
    assert kc.read_queries(q) == [{"pair": "met", "target": "met:1", "kind": "content",
                                   "query": "a dog asleep by a fire"}]


def test_a_search_that_withheld_a_leg_is_refused(monkeypatch):
    from app.engines import collections as collections_mod

    class C:
        name = "met"
    monkeypatch.setattr(collections_mod, "reranker_for", lambda c: object())
    ok = {"lists": {"met": {}}}
    assert kc.withheld({**ok, "legs_withheld": [{"collection": "met"}]}, [C()])
    assert kc.withheld({**ok, "rerank_withheld": [{"collection": "met", "reason": "timeout"}]}, [C()])
    assert kc.withheld(ok, [C()]) is None
    # a collection of the pair not searched at all (quarantined: not even resolved) is refused
    assert "met-described" in kc.withheld(ok, [C()], ["met", "met-described"])
    assert "met" in kc.withheld({"lists": {}}, [C()])
    json.dumps(kc.DEFAULT_COLLECTIONS)


def test_the_louvre_pair_is_scored_as_a_source_and_her_step_sister():
    assert kc.DEFAULT_COLLECTIONS["louvre"] == ("louvre", "louvre-described")
    lists = {"louvre": {"role": "record", "accuracy": 1.0,
                        "hits": [{"entity": "louvre:2", "leg_ranks": {"text": 1}}]},
             "louvre-described": {"role": "step", "accuracy": 0.8,
                                  "hits": [{"entity": "louvre:1", "leg_ranks": {"vector": 1}}]}}
    got = kc.arms(_row("louvre", "louvre:1", "content", final=[{"entity": "louvre:2"}], lists=lists))
    assert {"A", "B", "R", "Ba", "Ra"} <= set(got) and "C" not in got
