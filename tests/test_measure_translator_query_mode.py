"""tools/measure/translator_query_mode.py: the operator's C (2026-12-08) — the
query translator in query mode, MADLAD against the 35B, through the product's
calls. The pure parts: the targets, the alternation, the resume, the stop."""
from __future__ import annotations

import json

from tools.measure import translator_query_mode as m


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_octobers_targets_never_the_querys_own_language():
    assert m.gutenberg_targets("it") == ["en", "fr", "fi", "de", "zh", "ja", "ko"]
    assert m.gutenberg_targets("fr") == ["en", "fi", "de", "zh", "ja", "ko"]


def test_the_sample_rows_are_skipped(tmp_path):
    q = tmp_path / "live.jsonl"
    q.write_text("\n".join(json.dumps(r) for r in (
        {"qid": "SAMPLE1", "query": "x", "lang": "en"},
        {"qid": "WQ1", "query": "romanzo", "lang": "it", "hits": []}, {"qid": "WQ2", "query": ""})) + "\n",
        encoding="utf-8")
    assert list(m.queries(q)) == [{"qid": "WQ1", "query": "romanzo", "lang": "it"}]


def test_each_query_through_both_in_alternating_order_into_both_sets_and_resumed(tmp_path):
    calls = []

    def a(query, targets):
        calls.append(("a", query, tuple(targets)))
        return {t: f"a:{t}" for t in targets}

    def b(query, targets):
        calls.append(("b", query, tuple(targets)))
        if query == "boom":
            raise RuntimeError("the model failed")
        return {t: f"b:{t}" for t in targets}
    ticks = iter(range(100))
    qs = [{"qid": "Q1", "query": "uno", "lang": "it"}, {"qid": "Q2", "query": "boom", "lang": "en"},
          {"qid": "Q3", "query": "tre", "lang": "it"}]
    asked = m.run(qs, tmp_path, {"madlad-now": a, "chat-35b": b}, ["de", "en", "it"], limit=2,
                  clock=lambda: float(next(ticks)))
    assert asked == 2
    assert [c[0] for c in calls] == ["a", "a", "b", "b", "b", "b", "a", "a"], "even: MADLAD first; odd: the chat model"
    g = _lines(tmp_path / "q_madlad-now.jsonl")
    assert [r["qid"] for r in g] == ["Q1", "Q2"] and g[0]["targets"] == ["en", "fr", "fi", "de", "zh", "ja", "ko"]
    assert g[0]["s"] == 1.0 and g[0]["translations"]["fr"] == "a:fr"
    node = _lines(tmp_path / "q_chat-35b-node.jsonl")
    assert node[0]["targets"] == ["de", "en"] and node[1]["targets"] == ["de", "it"], "never the query's own"
    assert node[1]["translations"] == {}, "a failed call is a row with no translations"
    calls.clear()
    assert m.run(qs, tmp_path, {"madlad-now": a, "chat-35b": b}, ["de"]) == 1, "resumed: Q3 alone"
    assert {c[1] for c in calls} == {"tre"}


def test_stop_ends_the_run_before_the_next_query(tmp_path):
    (tmp_path / "STOP").write_text("", encoding="utf-8")
    assert m.run([{"qid": "Q1", "query": "uno", "lang": "it"}], tmp_path,
                 {"madlad-now": lambda q, t: {}}, []) == 0


def test_the_node_targets_are_each_collections_main_languages_and_cjk_where_held(monkeypatch):
    from app.store import fts
    from app.ask import language_plan

    class C:
        def __init__(self, name):
            self.name = name
    mains = {"gutenberg": ("en", "fr"), "wikipedia": ("en", "de", "it"), "broken": None}
    groups = {"gutenberg": ["en", "fr", "cjk"], "wikipedia": ["en", "de", "it"], "broken": []}

    def main_languages(c):
        if mains[c.name] is None:
            raise OSError("no index")
        return mains[c.name]
    monkeypatch.setattr(language_plan, "main_languages", main_languages)
    monkeypatch.setattr(fts, "existing_groups", lambda c: groups[c.name])
    assert m.node_targets([C("gutenberg"), C("wikipedia"), C("broken")]) == \
        ["de", "en", "fr", "it", "ja", "ko", "zh"]
