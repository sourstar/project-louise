"""Each collection's list is reranked as soon as ITS search ends (operator,
2026-11-29: "rerank each collection's list as soon as that collection's legs
are done"), not after the slowest collection's. The list it is given is the
same, its reranker's scores are the same, and the merge still waits for every
list, sorted by name: the results are the same bytes, only sooner."""
import dataclasses
import json
import threading
import time
from types import SimpleNamespace

from app.engines import collections as collections_mod
from app.ask import retrieval
from tests.test_rerank_per_collection import JINA, _col, _hits, _server, _stub_pipeline


def _slow_search(monkeypatch, lists, slow: str, until: threading.Event, seen: dict):
    """`slow`'s search ends only once `until` is set (or 5 s have gone)."""
    def search(con, c, q, k, mode, tr, tagged, plan=None, depth=0):
        if c.name == slow:
            seen["set_before_it_ended"] = until.wait(5)
        return {"catalog": [], "merged": lists[c.name], "translations": {},
                "timings": {"catalog": 0.0}, "scope": {}}
    monkeypatch.setattr(retrieval, "_search_one_collection", search)


def test_a_fast_collections_list_is_reranked_while_the_slowest_still_searches(
        isolated_config, monkeypatch, tmp_path):
    shared = dataclasses.replace(JINA, url="http://bge/v1/rerank")
    cols = [_col(tmp_path, n, shared) for n in ("a", "b", "c")]
    lists = {n: _hits(n, 6) for n in ("a", "b", "c")}
    _stub_pipeline(monkeypatch, lists)
    calls = _server(monkeypatch)
    expected = retrieval.federated_search(cols, "q", k=8)

    # c's search ends only after the reranker has been asked about a's list
    lists = {n: _hits(n, 6) for n in ("a", "b", "c")}
    asked_about_a, seen = threading.Event(), {}
    post = retrieval.httpc.post

    def watching(url, json=None, timeout=None, headers=None):
        if json and str(json.get("documents", [""])[0]).startswith("a "):
            asked_about_a.set()
        return post(url, json=json, timeout=timeout, headers=headers)
    monkeypatch.setattr(retrieval.httpc, "post", watching)
    _slow_search(monkeypatch, lists, "c", asked_about_a, seen)
    calls.clear()
    out = retrieval.federated_search(cols, "q", k=8)

    assert seen["set_before_it_ended"], "a's list met its reranker before c's search ended"
    assert json.dumps(out["hits"], sort_keys=True) == json.dumps(expected["hits"], sort_keys=True), \
        "the same results, byte for byte"
    assert out["reranked"] == expected["reranked"] == {"a": True, "b": True, "c": True}
    judged = [c["json"]["documents"][0][0] for c in calls]
    assert judged.index("a") < judged.index("c"), "a's list judged before c's"
    assert out["timings"]["rerank_beside_search"] > 0, "the time reranking ran beside the searches"


def test_the_results_do_not_depend_on_the_order_the_searches_end(isolated_config, monkeypatch,
                                                                tmp_path):
    a = _col(tmp_path, "a", dataclasses.replace(JINA, url="http://a/v1/rerank"))
    b = _col(tmp_path, "b", dataclasses.replace(JINA, url="http://b/v1/rerank"))
    c = _col(tmp_path, "c", dataclasses.replace(JINA, url="http://a/v1/rerank"))
    _server(monkeypatch)
    _stub_pipeline(monkeypatch, {})
    got = []
    for slow in ("a", "b", "c"):
        lists = {n: _hits(n, 5) for n in ("a", "b", "c")}

        def search(con, col, q, k, mode, tr, tagged, plan=None, depth=0, _slow=slow, _lists=lists):
            if col.name == _slow:
                time.sleep(0.2)
            return {"catalog": [], "merged": _lists[col.name], "translations": {},
                    "timings": {"catalog": 0.0}, "scope": {}}
        monkeypatch.setattr(retrieval, "_search_one_collection", search)
        out = retrieval.federated_search([c, b, a], "q", k=9)
        got.append(json.dumps({k: out[k] for k in ("hits", "reranked", "merged_by")}, sort_keys=True))
    assert got[0] == got[1] == got[2]


def test_of_the_lists_waiting_for_a_reranker_the_longest_after_work_goes_first(monkeypatch):
    bge = collections_mod.RerankRecipe(url="http://ai/v1/rerank", api="jina", model="bge")
    monkeypatch.setattr(collections_mod, "reranker_for", lambda c: bge)
    monkeypatch.setattr(retrieval, "_AFTER_MS", {"wikipedia": 4300.0})
    busy, order = threading.Event(), []

    def rerank_one(item):
        order.append(item[0].name)
        if item[0].name == "first":
            busy.wait(5)               # the slot is taken while the other two arrive
        return list(item[1]), True, None
    qs = retrieval._RerankQueues(rerank_one, 3)
    try:
        qs.submit("first", (SimpleNamespace(name="first"), [1]))
        while not order:
            time.sleep(0.005)
        qs.submit("gutenberg", (SimpleNamespace(name="gutenberg"), [2]))
        qs.submit("wikipedia", (SimpleNamespace(name="wikipedia"), [3]))
        busy.set()
        assert [qs.result(n)[0] for n in ("first", "gutenberg", "wikipedia")] == [[1], [2], [3]]
    finally:
        qs.close()
    assert order == ["first", "wikipedia", "gutenberg"], "wikipedia's works are the longest"


def test_a_cancelled_search_ends_its_waiting_reranks_and_says_so(monkeypatch):
    import pytest

    from app.ask import cancel
    bge = collections_mod.RerankRecipe(url="http://ai/v1/rerank", api="jina", model="bge")
    monkeypatch.setattr(collections_mod, "reranker_for", lambda c: bge)
    token, called = cancel.Token(), []

    def rerank_one(item):
        called.append(item[0].name)
        token.cancel()
        return list(item[1]), True, None

    def run():
        qs = retrieval._RerankQueues(rerank_one, 2)
        try:
            for n in ("a", "b"):
                qs.submit(n, (SimpleNamespace(name=n), [n]))
            return [qs.result(n) for n in ("a", "b")]
        finally:
            qs.close()
    with pytest.raises(cancel.Cancelled):
        cancel.run(token, run)
    assert called == ["a"], "the second list's call is never made, and nothing waits for ever"
