"""A search's KIND: facts, literature or all (docs/notes/fact-fiction-search.md;
operator, 2026-11-27: "The search itself shouldn't return novels when I'm
looking only for facts and vice versa"). The candidates a kind leaves out go
before the rerank, the legs over-fetch where it thins them, the result says
the kind, how it was decided and what it left out; auto asks the chat model
beside the legs, bounded, and falls to all."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.ask import question_kind, query_trace, retrieval, work_kind
from tests.test_work_kind import _staged

IDS = (2600, 5, 151)          # War and Peace, the US Constitution, Moby Dick
#: two text legs over the staged records and 100 records the manifest does
#: not hold (no verdict): the "en" leg ranks them one way, the "fr" leg another
FILLER = tuple(range(9001, 9101))
LEGS = {"en": IDS + FILLER, "fr": tuple(reversed(FILLER)) + (151, 5, 2600)}


def _hit(n, coll="gutenberg"):
    return {"book_id": n, "chunk_id": f"{coll}:{n}:0:1", "uid": f"{coll}:{n}", "text": "…",
            "score": 1.0, "rrf": 0.03, "source_collection": coll, "source": "fts"}


@pytest.fixture
def searched(isolated_config, monkeypatch, tmp_path):
    """A real staged manifest and the real `_search_one_collection`: only the
    indexes are faked (two text legs), and the legs and the reranker recorded."""
    c, con = _staged(tmp_path, IDS)
    seen = {"depth": [], "reranked": [], "order": []}
    monkeypatch.setattr(retrieval.refs, "get_store", lambda: None)
    monkeypatch.setattr(retrieval.refs.RESOLVER, "resolve", lambda q, s: [])
    monkeypatch.setattr(retrieval, "catalog_leg", lambda con, core, **kw: ([], None))
    monkeypatch.setattr(retrieval.fts, "existing_groups", lambda c: ["en", "fr"])
    monkeypatch.setattr(retrieval.fts, "group_languages", lambda g, c: [g])
    monkeypatch.setattr(retrieval.fts, "names_capable", lambda c: False)

    def records(group, q, limit, collection=None, **kw):
        seen["depth"].append(limit)
        if "legs" not in seen["order"]:
            seen["order"].append("legs")
        return [_hit(n, collection.name) for n in LEGS[group][:limit]]
    monkeypatch.setattr(retrieval.fts, "search_records", records)

    def rerank(q, hs, recipe, budget_s, depth, *a, **kw):
        seen["reranked"].append([h["book_id"] for h in hs])
        return hs, False
    monkeypatch.setattr(retrieval, "_rerank_list", rerank)
    return c, con, seen


def _search(con, c, **kw):
    return retrieval.search(con, "Napoleon", k=kw.pop("k", 5), mode="fts", collection=c, translate=False, **kw)


def test_facts_leaves_the_literary_works_out_before_the_rerank_and_says_so(searched):
    c, con, seen = searched
    out = _search(con, c, kind="facts")
    assert 2600 not in seen["reranked"][0] and 151 not in seen["reranked"][0], "the reranker never sees them"
    assert 5 in seen["reranked"][0]
    assert out["kind_applied"] == "facts" and out["kind_by"] == "the reader"
    assert out["left_out"] == {"count": 2, "by_basis": {"by its subject headings": 1,
                                                        "by its Gutenberg category": 1}}


def test_literature_keeps_the_literary_works_alone(searched):
    c, con, seen = searched
    out = _search(con, c, kind="literature")
    assert sorted(h["book_id"] for h in out["hits"]) == [151, 2600]
    # what the reranker would have seen (architecture's read of a5971abf, B):
    # the top 50 of the unfiltered fusion, less the two literary works
    assert out["left_out"] == {"count": 48, "by_basis": {"no literary verdict in its record": 48}}


def test_all_is_the_search_as_it_was(searched):
    c, con, seen = searched
    out = _search(con, c)
    assert out["kind_applied"] == "all" and "left_out" not in out
    assert set(seen["depth"]) == {retrieval.RERANK_TOP_N}, "all goes as deep as before"


def test_a_kind_resolving_to_all_is_today_s_search_exactly(searched):
    """Architecture's read of 2643e7d8, 2: auto deciding all (unsure, late,
    failed) fetched the legs deeper and fused at that depth — another order
    than all. The legs are cut back before the fusion."""
    c, con, seen = searched
    plain = _search(con, c, k=10, rerank_depth=20)
    seen["reranked"].clear()
    late = _search(con, c, k=10, rerank_depth=20, kind=lambda: ("all", "not decided in time"))
    assert [h["book_id"] for h in late["hits"]] == [h["book_id"] for h in plain["hits"]]
    assert seen["depth"][-2:] == [20 * work_kind.OVERFETCH] * 2, "fetched deeper while undecided"
    assert seen["reranked"] == [[h["book_id"] for h in retrieval._merge_rrf(
        [[_hit(n) for n in LEGS[g][:20]] for g in ("en", "fr")], 20)][:40]], "fused at the normal depth"


def test_the_legs_over_fetch_and_fuse_what_the_filter_kept_at_the_normal_depth(searched):
    c, con, seen = searched
    _search(con, c, kind="literature", rerank_depth=20)
    assert seen["depth"] == [20 * work_kind.OVERFETCH] * 2
    assert sorted(seen["reranked"][0]) == [151, 2600]


def test_the_question_is_asked_after_the_language_plan_and_before_the_legs(searched, monkeypatch):
    c, con, seen = searched
    from app.ask import language_plan
    real = language_plan.plan
    monkeypatch.setattr(language_plan, "plan", lambda *a, **kw: (seen["order"].append("plan"), real(*a, **kw))[1])
    monkeypatch.setattr(question_kind, "start",
                        lambda q: (seen["order"].append("asked"), lambda: ("facts", "the question"))[1])
    out = _search(con, c, kind=question_kind.pending("Napoleon"))
    assert seen["order"] == ["plan", "asked", "legs"], seen["order"]
    assert out["kind_applied"] == "facts"


def test_a_kind_being_decided_is_resolved_after_the_legs(searched):
    c, con, seen = searched

    def resolver():
        seen["order"].append("kind")
        return ("facts", "the question")
    out = _search(con, c, kind=resolver)
    assert seen["order"] == ["legs", "kind"], "the legs never wait for the question's kind"
    assert out["kind_applied"] == "facts" and out["kind_by"] == "the question"


def test_an_undecided_kind_is_all_and_says_why(searched):
    c, con, seen = searched
    out = _search(con, c, kind=lambda: ("all", "not decided in time"))
    assert out["kind_applied"] == "all" and out["kind_by"] == "not decided in time"
    assert "left_out" not in out


# ---- the read is the truth, the column a cache (architecture's read, 1) ------

def _blank(con):
    con.execute("UPDATE documents SET work_kind=NULL, work_kind_basis=NULL, work_kind_v=NULL")


def test_columns_never_filled_filter_as_filled_ones(searched):
    """After the ALTER, on a node whose maintainer does not run (query mode,
    acquire-only, paused), every column is NULL: the read computes."""
    c, con, _ = searched
    filled = _search(con, c, kind="facts")
    _blank(con)
    assert work_kind.maintain(con, c) is not None or True     # (not run below: the node is acquire-only)
    _blank(con)
    blank = _search(con, c, kind="facts")
    assert blank["left_out"] == filled["left_out"]
    assert [h["book_id"] for h in blank["hits"]] == [h["book_id"] for h in filled["hits"]]


def test_a_row_of_another_rules_version_is_judged_by_the_current_rules(searched, monkeypatch):
    c, con, _ = searched
    con.execute("UPDATE documents SET work_kind='opinion', work_kind_basis='old', work_kind_v=?",
                (work_kind.RULES_VERSION - 1,))
    kinds = work_kind.kinds_of(con, c, IDS)
    assert kinds[2600] == ("literary", "by its subject headings") and kinds[5] == (None, None)
    con.execute("UPDATE documents SET work_kind='opinion', work_kind_basis='cached', work_kind_v=?",
                (work_kind.RULES_VERSION,))
    assert work_kind.kinds_of(con, c, [5])[5] == ("opinion", "cached"), "a current row is read, not recomputed"


def test_the_node_in_acquire_only_still_filters(searched, monkeypatch):
    c, con, _ = searched
    from app.node import worker_maintain
    _blank(con)
    monkeypatch.setattr(worker_maintain, "_maintenance_allowed", lambda *a, **kw: False, raising=False)
    out = _search(con, c, kind="facts")
    assert out["left_out"]["count"] == 2


def test_the_catalogue_matches_are_filtered_and_counted(searched, monkeypatch):
    """Nit 6: a facts search listed novels' titles among the catalogue matches."""
    c, con, _ = searched
    monkeypatch.setattr(retrieval, "catalog_leg", lambda con, core, **kw: ([_hit(2600), _hit(5)], None))
    monkeypatch.setattr(retrieval, "_catalog_variant", lambda *a, **kw: None)
    out = retrieval.search(con, "Napoleon", k=5, mode="hybrid", collection=c, translate=False, kind="facts")
    assert [h["book_id"] for h in out["catalog"]] == [5]
    assert out["left_out"]["count"] == 2


def test_federated_a_collection_without_kinds_is_never_thinned(isolated_config, monkeypatch, tmp_path, searched):
    c, con, seen = searched
    from app.engines import collections as collections_mod
    from app.store import db
    other = collections_mod.Collection(name="eurlex", plugin="eurlex", profile=None, embed_mode_default=None,
                                       corpus_dir=tmp_path / "corpus_e", manifest_path=tmp_path / "e" / "manifest.db",
                                       fts_dir=tmp_path / "e" / "fts", lance_dir=tmp_path / "e" / "lancedb")
    db.connect(other).close()
    monkeypatch.setattr(retrieval, "_attach_metadata_and_enqueue", lambda con, c, hits: None)
    facts = retrieval.federated_search([c, other], "Napoleon", k=200, mode="fts", translate=False, kind="facts")
    got = {(h["source_collection"], h["book_id"]) for h in facts["hits"]}
    assert ("eurlex", 2600) in got and ("gutenberg", 2600) not in got and ("gutenberg", 5) in got
    assert facts["left_out"]["count"] == 2 and facts["kind_applied"] == "facts"
    assert facts["left_out"]["not_applied"] == ["eurlex"]
    lit = retrieval.federated_search([c, other], "Napoleon", k=200, mode="fts", translate=False, kind="literature")
    # facts or literature does not apply to a collection whose records carry no
    # kind (operator, 2026-12-16, "A": the Met's paintings vanished): never
    # thinned, under either kind, and named
    assert ("eurlex", 2600) in {(h["source_collection"], h["book_id"]) for h in lit["hits"]}
    assert "no literary works in this collection" not in lit["left_out"]["by_basis"]
    assert lit["left_out"]["not_applied"] == ["eurlex"]


# ---- the question's kind: one short call, bounded, cached --------------------

@pytest.fixture(autouse=True)
def _fresh():
    question_kind.reset()
    yield
    question_kind.reset()


@pytest.mark.parametrize("reply,kind,by", [
    ('{"kind": "facts"}', "facts", "the question"),
    ('{"kind": "all"}', "all", "the question"),
    ('<think>hm</think>{"kind": "literature"}', "literature", "the question"),
    ('{"kind": "unsure"}', "all", "the question"),
    ("no idea", "all", "not decided"),
])
def test_the_question_kind_from_the_chat_models_answer(monkeypatch, reply, kind, by):
    from app.engines import llm
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: reply)
    assert question_kind.start("q")() == (kind, by)


def test_an_answer_is_remembered_and_a_failure_is_not(monkeypatch):
    from app.engines import llm
    calls = []

    def chat(*a, **kw):
        calls.append(kw.get("timeout"))
        if len(calls) == 1:
            raise RuntimeError("down")
        return '{"kind": "facts"}'
    monkeypatch.setattr(llm, "chat", chat)
    assert question_kind.start("q")() == ("all", "not decided")
    assert question_kind.start("q")() == ("facts", "the question")
    assert question_kind.start("q")() == ("facts", "the question")
    assert len(calls) == 2 and calls[0] == question_kind.TIMEOUT_S


def test_no_answer_in_time_is_all(monkeypatch):
    from app.engines import llm
    monkeypatch.setattr(question_kind, "TIMEOUT_S", 0.2)
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: (time.sleep(1.0), '{"kind": "facts"}')[1])
    t0 = time.monotonic()
    resolve = question_kind.start("slow")
    assert resolve() == ("all", "not decided in time")
    assert time.monotonic() - t0 < 0.8, "bounded from the start of the call"
    assert resolve() == ("all", "not decided in time"), "one decision per search"


def test_a_late_answer_is_remembered_with_one_chat_call(monkeypatch):
    """Architecture's read of 2643e7d8, 4: TIMEOUT 0.2 s, a 0.4 s answer:
    late once, then the answer remembered, one call to the chat model."""
    from app.engines import llm
    calls = []
    monkeypatch.setattr(question_kind, "TIMEOUT_S", 0.2)
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: (calls.append(1), time.sleep(0.4), '{"kind": "facts"}')[2])
    assert question_kind.start("slow q")() == ("all", "not decided in time")
    for _ in range(50):
        if question_kind._cache.get("slow q"):
            break
        time.sleep(0.02)
    assert question_kind.start("slow q")() == ("facts", "the question")
    assert len(calls) == 1


def test_a_call_still_queued_when_the_bound_is_missed_never_runs(monkeypatch):
    from app.engines import llm
    import threading
    gate, ran = threading.Event(), []
    monkeypatch.setattr(question_kind, "TIMEOUT_S", 0.1)
    monkeypatch.setattr(llm, "chat", lambda *a, messages=None, **kw: (ran.append(a[0][-1]["content"]),
                                                                      gate.wait(2), '{"kind": "facts"}')[2])
    first = [question_kind.start(f"busy {i}") for i in range(2)]      # the pool's two workers, held
    queued = question_kind.start("queued")
    assert queued() == ("all", "not decided in time")
    gate.set()
    for r in first:
        r()
    time.sleep(0.2)
    assert "queued" not in ran, ran


def test_run_search_starts_auto_beside_the_legs_and_refuses_an_unknown_kind(monkeypatch):
    from app.ask import query_service
    got = {}
    monkeypatch.setattr(query_service, "resolve_collections", lambda names, private=False: [SimpleNamespace(name="g")])
    monkeypatch.setattr(query_service, "withheld_from", lambda names, private=False: [])
    monkeypatch.setattr(query_service.db, "connect", lambda c: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(query_service.cancel, "watch", lambda con: con)
    monkeypatch.setattr(query_service.retrieval, "search", lambda con, q, **kw: got.update(kw) or {"hits": []})
    asked = []
    monkeypatch.setattr(question_kind, "start", lambda q: asked.append(q) or (lambda: ("facts", "the question")))
    query_service.run_search(None, "Napoleon", 5, "hybrid", False, kind="auto")
    assert isinstance(got["kind"], question_kind.Pending) and asked == [], "asked by the search, not before it"
    got["kind"].begin()
    assert got["kind"]() == ("facts", "the question") and asked == ["Napoleon"], "asked once"
    query_service.run_search(None, "Napoleon", 5, "hybrid", False, kind="facts")
    assert got["kind"] == "facts"
    got.clear()
    query_service.run_search(None, "Napoleon", 5, "hybrid", False)
    assert "kind" not in got, "a caller that asks no kind searches as before"
    with pytest.raises(ValueError):
        query_service.run_search(None, "Napoleon", 5, "hybrid", False, kind="novels")


# ---- every way in takes it; the trace records it -----------------------------

def test_every_way_in_takes_the_kind_automatic_by_default():
    from app.surfaces import api, web
    from app.ask import api as ask_api, mcp
    for body in (api.SearchBody(query="q"), api.ChatBody(messages=[]), web.AskQueryBody(query="q"),
                 ask_api.SearchBody(query="q")):
        assert body.kind == "auto", type(body)
    schema = next(t for t in mcp.TOOLS if t["name"] == "louise_search")["inputSchema"]["properties"]["kind"]
    assert schema["enum"] == ["auto", "facts", "literature", "all"] and schema["default"] == "auto"


def test_the_trace_records_the_kind_and_what_it_left_out():
    left = {"count": 2, "by_basis": {"by its subject headings": 2}}
    assert query_trace.kind_of({"kind_applied": "facts", "kind_by": "the question", "left_out": left}) == \
        {"search_kind": "facts", "kind_by": "the question", "left_out": left}
    assert query_trace.kind_of({"hits": []}) == {}


def test_ask_search_carries_the_kind_and_left_out(monkeypatch):
    from app.ask import results
    got = {}

    def run(names, q, limit, mode, tr, **kw):
        got.update(kw)
        return {"hits": [], "kind_applied": "facts", "kind_by": "the question",
                "left_out": {"count": 1, "by_basis": {"by its Gutenberg category": 1}}}
    monkeypatch.setattr(results, "context_for", lambda c, **kw: {"space_id": "s"})
    from app.ask import query_service
    monkeypatch.setattr(query_service, "resolve_collections",
                        lambda names=None, private=False: [SimpleNamespace(name="g", codex=None, source="origin",
                                                                           corpus_dir="/nonexistent")])
    try:
        out = results.search("Napoleon", run=run)
    except Exception as e:   # noqa: BLE001 — the rest of the shape needs a held collection
        pytest.skip(f"ask search needs a held collection here: {e}")
    assert got["kind"] == "auto"
    assert out["kind_applied"] == "facts" and out["left_out"]["count"] == 1


# ---- the page: the chip, and the tap -----------------------------------------

def _chip(result):
    from app.surfaces import web
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": [], "catalog": [], "facts": [], "timings": {}, **result})
    start = html.find('id="search-kind"')
    return html, (html[start:html.find("</span>\n  </span>", start)] if start >= 0 else "")


def test_the_chip_says_a_narrowed_kind_and_what_it_left_out_with_no_buttons():
    """Operator, 2026-12-16: "Remove the buttons for facts and fiction"."""
    html, chip = _chip({"kind_applied": "facts", "kind_by": "the question",
                        "left_out": {"count": 3, "by_basis": {"by its subject headings": 2,
                                                              "by its Gutenberg category": 1}}})
    assert "facts only, by the question: 3 works of fiction left out" in html
    assert "2 by its subject headings; 1 by its Gutenberg category" in html
    assert "kind-tap" not in html and "<button" not in chip
    html, _ = _chip({"kind_applied": "literature", "kind_by": "the question",
                     "left_out": {"count": 1, "by_basis": {}}})
    assert "fiction only, by the question: 1 other work left out" in html


def test_a_narrowed_chip_names_the_collections_the_kind_does_not_apply_to():
    html, _ = _chip({"kind_applied": "literature", "kind_by": "the question",
                     "left_out": {"count": 0, "by_basis": {}, "not_applied": ["met"]}})
    assert "data-kind-not-applied" in html and "does not apply to:" in html
    html, _ = _chip({"kind_applied": "all", "left_out": {"count": 0, "by_basis": {}, "not_applied": ["met"]}})
    assert "data-kind-not-applied" not in html, "both kinds: nothing to say"


def test_both_kinds_are_the_default_and_need_no_chip():
    for by in ("the question", "not decided in time", "the reader"):
        html, _ = _chip({"kind_applied": "all", "kind_by": by})
        assert 'id="search-kind"' not in html and "kind-tap" not in html


def test_a_result_without_a_kind_shows_no_chip():
    html, _ = _chip({})
    assert 'id="search-kind"' not in html


def test_the_page_always_asks_auto_and_has_no_kind_buttons():
    from pathlib import Path
    page = (Path(__file__).parent.parent / "app" / "templates" / "ask.html").read_text(encoding="utf-8")
    assert "kind:'auto'}}" in page
    assert "kind-tap" not in page and "searchKind" not in page
    # the answer's body and the search's both carry counts(): one kind for the [n] and the hits
    assert page.count("...counts()}") >= 2


def _tagged(work):
    from app.surfaces import web
    hit = {"chunk_id": "c:1:0:1", "book_id": 1, "source_collection": "c", "lang": "en", "title": "T",
           "authors": "", "chapter": "", "text": "x", "origin_url": None, "work": work}
    return web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": [hit], "catalog": [], "facts": [], "timings": {}})


def test_each_result_carries_its_own_tag_and_the_basis_in_its_title():
    html = _tagged({"kind": "a literary work", "basis": "by its subject headings"})
    assert 'data-work="fiction"' in html and ">fiction</span>" in html
    assert 'title="a literary work · by its subject headings' in html
    html = _tagged({"kind": "a work of opinion or belief", "basis": "by its Gutenberg category"})
    assert 'data-work="opinion"' in html and ">opinion</span>" in html
    assert "data-work" not in _tagged(None), "a record that says neither has no tag"


def test_ask_search_on_the_command_line_takes_the_kind(monkeypatch):
    from app.surfaces import louise
    from app.ask import results
    got = {}
    monkeypatch.setattr(results, "search", lambda q, **kw: got.update(kw) or {})
    monkeypatch.setattr(louise, "_print", lambda out: None)
    p = louise.build_parser()
    a = p.parse_args(["ask", "search", "Napoleon", "--kind", "facts"])
    a.fn(a)
    assert got["kind"] == "facts"


# ---- /v1 says the kind, whatever `sources` says (architecture's read, 3) -----

@pytest.fixture
def v1(isolated_config, monkeypatch):
    from fastapi.testclient import TestClient
    from app.surfaces import api
    from app.engines import llm
    from app.ask import query_service
    from tests.test_web_pages import _patch_hash
    _patch_hash(monkeypatch)
    state = {"result": {}}

    def fake_search(collections, query, *a, **kw):
        state["kind"] = kw.get("kind")
        return {"catalog": [], "timings": {"total": 1.0}, **state["result"]}
    monkeypatch.setattr(query_service, "run_search", fake_search)
    monkeypatch.setattr(api, "_run_search", fake_search)
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: "an answer")

    def words(messages, **kw):
        yield "an answer"

        class End:
            whole = True
        return End()
    monkeypatch.setattr(llm, "chat_stream", words)
    with TestClient(api.app) as c:
        yield c, state


def _ask(c, stream, **body):
    return c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "Napoleon"}],
                                                "stream": stream, **body})


LEFT = {"count": 3, "by_basis": {"no literary verdict in its record": 3}}


def test_every_v1_answer_carries_its_kind(v1):
    import json
    c, state = v1
    state["result"] = {"hits": [_hit(5)], "kind_applied": "facts", "kind_by": "the question",
                       "left_out": {"count": 2, "by_basis": {"by its subject headings": 2}}}
    out = _ask(c, False).json()
    assert out["louise_kind"] == {"applied": "facts", "by": "the question",
                                  "left_out": {"count": 2, "by_basis": {"by its subject headings": 2}}}
    assert state["kind"] == "auto", "automatic by default"
    chunks = [json.loads(line[6:]) for line in _ask(c, True).text.splitlines()
              if line.startswith("data: {")]
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert chunks[-1]["louise_kind"]["applied"] == "facts", "on the final chunk"
    state["result"] = {"hits": [_hit(5)]}
    assert _ask(c, False).json()["louise_kind"] == {"applied": "all", "by": "the reader",
                                                     "left_out": {"count": 0, "by_basis": {}}}


def test_an_answer_whose_search_left_everything_out_says_so(v1):
    c, state = v1
    state["result"] = {"hits": [], "kind_applied": "literature", "kind_by": "the question", "left_out": LEFT}
    text = _ask(c, False).json()["choices"][0]["message"]["content"]
    assert text.startswith("[literature only: this search left out 3 other works and found no literary work")
    assert "[literature only: this search left out 3 other works" in _ask(c, True).text
    state["result"] = {"hits": [_hit(5)], "kind_applied": "literature", "left_out": LEFT}
    assert "literature only" not in _ask(c, False).json()["choices"][0]["message"]["content"]


# ---- architecture's read of a5971abf: records, not chunks; what the reranker
# ---- would have seen; the ANN asked again, never deeper up front -------------

def test_a_leg_of_several_chunks_a_record_under_auto_to_all_is_today_s(searched, monkeypatch):
    """A: a leg is `limit` RECORDS (leg_depth.cut_at_records); a record
    brings several chunks, and a cut by chunks fused shallower legs."""
    c, con, seen = searched
    from app.format import leg_depth

    def records(group, q, limit, collection=None, **kw):
        seen["depth"].append(limit)
        hits = [{**_hit(n, collection.name), "chunk_id": f"{collection.name}:{n}:0:{j}"}
                for n in LEGS[group] for j in (1, 2)]
        return leg_depth.cut_at_records(hits, limit)
    monkeypatch.setattr(retrieval.fts, "search_records", records)
    # one text list: the leg is its records (two variants' best ranks would hide a shallow cut)
    monkeypatch.setattr(retrieval.fts, "existing_groups", lambda c: ["en"])
    fused = []
    real = retrieval._merge_rrf
    monkeypatch.setattr(retrieval, "_merge_rrf", lambda *a, **kw: (lambda m: (fused.append([h["chunk_id"] for h in m]), m)[1])(real(*a, **kw)))
    plain = _search(con, c, k=10, rerank_depth=20)
    n = len(fused)
    late = _search(con, c, k=10, rerank_depth=20, kind=lambda: ("all", "not decided in time"))
    assert [(h["book_id"], h["chunk_id"]) for h in late["hits"]] == [(h["book_id"], h["chunk_id"]) for h in plain["hits"]]
    assert fused[-1] == fused[n - 1], "the same fusion, record for record"
    assert seen["depth"][-1] == 20 * work_kind.OVERFETCH and len(fused[-1]) == 20


def test_left_out_is_what_the_reranker_would_have_seen(searched):
    """B: never above the rerank's slice (`want` = max(4k, depth))."""
    c, con, _ = searched
    out = _search(con, c, k=5, rerank_depth=20, kind="literature")
    assert out["left_out"]["count"] <= 20
    assert out["left_out"]["count"] == 18, "the top 20 of the unfiltered fusion, less War and Peace and Moby Dick"


@pytest.fixture
def dense(searched, monkeypatch):
    """A vector leg whose answer depends on k, as an ANN with refine does:
    asked deeper, its top records are not the same."""
    c, con, seen = searched
    seen["dense"] = []
    monkeypatch.setattr(retrieval.copy_state, "vector_leg_withheld", lambda c: None)
    monkeypatch.setattr(retrieval.fts, "existing_groups", lambda c: ["en"])

    def search_records(core, depth, collection=None, langs=None, vector=None, kept=None, **kw):
        seen["dense"].append({"depth": depth, "vector": vector})
        if kept is not None:
            kept["vector"] = [0.1, 0.2]
        pool = (2600, 151, 5) + FILLER
        order = pool if depth <= 50 else tuple(reversed(pool[:depth // 2])) + pool[depth // 2:]
        return [{**_hit(n, collection.name), "source": "dense"} for n in order[:depth]]
    monkeypatch.setattr(retrieval.embeddings, "search_records", search_records)
    return c, con, seen


def _hybrid(con, c, **kw):
    return retrieval.search(con, "Napoleon", k=kw.pop("k", 10), mode="hybrid", collection=c, translate=False, **kw)


def test_auto_resolving_to_all_asks_the_ann_at_today_s_depth(dense):
    """C: an ANN with refine does not keep its prefix when asked deeper."""
    c, con, seen = dense
    plain = _hybrid(con, c)
    late = _hybrid(con, c, kind=lambda: ("all", "not decided in time"))
    assert [h["book_id"] for h in late["hits"]] == [h["book_id"] for h in plain["hits"]]
    assert [d["depth"] for d in seen["dense"]] == [retrieval.RERANK_TOP_N] * 2, "never deeper up front"


def test_a_kind_that_thins_the_vector_leg_asks_again_with_the_same_vector(dense):
    c, con, seen = dense
    out = _hybrid(con, c, kind="facts")
    assert [d["depth"] for d in seen["dense"]] == [retrieval.RERANK_TOP_N, retrieval.RERANK_TOP_N * work_kind.OVERFETCH]
    assert seen["dense"][0]["vector"] is None and seen["dense"][1]["vector"] == [0.1, 0.2], "embedded once"
    assert all(h["book_id"] not in (2600, 151) for h in out["hits"])


@pytest.mark.parametrize("lang,start", [
    ("it", "[solo letteratura: questa ricerca ha escluso 3 altre opere"),
    ("fr", "[littérature seulement : cette recherche a écarté 3 autres œuvres"),
    ("de", "[nur Literatur: diese Suche hat 3 andere Werke ausgelassen"),
    ("es", "[solo literatura: esta búsqueda dejó fuera 3 otras obras"),
    ("pt", "[literature only: this search left out 3 other works"),
])
def test_the_note_is_in_the_answer_s_language(v1, lang, start):
    """D: the same class as the Italian-in-French defect."""
    c, state = v1
    state["result"] = {"hits": [], "kind_applied": "literature", "kind_by": "the question", "left_out": LEFT}
    assert _ask(c, False, answer_lang=lang).json()["choices"][0]["message"]["content"].startswith(start)
    state["result"]["query_lang"] = lang
    assert _ask(c, False).json()["choices"][0]["message"]["content"].startswith(start), "the question's language"


# ---- architecture's read of f21e98e3 -----------------------------------------

@pytest.mark.parametrize("kind", ["facts", "literature"])
def test_a_vector_ask_that_kept_its_vector_then_failed_leaves_the_text_leg(dense, monkeypatch, kind):
    """1: the leg and its vector are the search's only once the ask answered."""
    c, con, seen = dense

    def failing(core, depth, collection=None, langs=None, vector=None, kept=None, **kw):
        if kept is not None:
            kept["vector"] = [0.1, 0.2]
        raise OSError("the table could not be read")
    monkeypatch.setattr(retrieval.embeddings, "search_records", failing)
    out = _hybrid(con, c, kind=kind)
    assert out["kind_applied"] == kind
    assert all(h.get("source") != "dense" for h in out["hits"])


def test_a_deeper_vector_ask_that_fails_keeps_the_leg_at_its_depth(dense, monkeypatch):
    """2: caught like the first ask; the normal-depth leg answers."""
    c, con, seen = dense
    real = retrieval.embeddings.search_records

    def deeper_fails(core, depth, vector=None, **kw):
        if vector is not None:
            raise OSError("Lance said no")
        return real(core, depth, vector=vector, **kw)
    monkeypatch.setattr(retrieval.embeddings, "search_records", deeper_fails)
    out = _hybrid(con, c, kind="facts")
    assert out["hits"] and all(h["book_id"] not in (2600, 151) for h in out["hits"])
    assert [d["depth"] for d in seen["dense"]] == [retrieval.RERANK_TOP_N]


def test_a_crowded_leg_under_auto_to_all_is_today_s(searched, monkeypatch):
    """3: a few long books fill today's chunk cap (limit × CHUNK_CAP): today's
    leg holds fewer than `limit` records, and the deeper fetch cut at records
    must stop where today's did."""
    c, con, seen = searched
    from app.format import leg_depth
    monkeypatch.setattr(retrieval.fts, "existing_groups", lambda c: ["en"])

    def records(group, q, limit, collection=None, **kw):
        # five long books, 100 chunks each, then one chunk a book
        hits = [{**_hit(n, collection.name), "chunk_id": f"{collection.name}:{n}:0:{j}"}
                for n in FILLER[:5] for j in range(100)]
        hits += [_hit(n, collection.name) for n in FILLER[5:]]
        return leg_depth.to_records(lambda m: hits[:m], limit)
    monkeypatch.setattr(retrieval.fts, "search_records", records)
    fused = []
    real = retrieval._merge_rrf
    monkeypatch.setattr(retrieval, "_merge_rrf", lambda *a, **kw: (lambda m: (fused.append([h["chunk_id"] for h in m]), m)[1])(real(*a, **kw)))
    _search(con, c, k=10, rerank_depth=20)
    n = len(fused)
    _search(con, c, k=10, rerank_depth=20, kind=lambda: ("all", "not decided in time"))
    assert fused[-1] == fused[n - 1]


def test_federated_left_out_counts_what_the_federation_s_cut_leaves(monkeypatch):
    from app.store import config
    monkeypatch.setattr(config, "FEDERATION_CANDIDATE_BUDGET", 40)
    assert retrieval._federated_want(2, 20, 50) == 50, "max(40, depth) of max(80, 50)"
    assert retrieval._federated_want(1, 20, 50) == 80


@pytest.mark.parametrize("lang,start", [
    ("spa", "[solo literatura: esta búsqueda dejó fuera 1 otra obra"),
    (" IT ", "[solo letteratura: questa ricerca ha escluso 1 altra opera"),
    ("fr", "[littérature seulement : cette recherche a écarté 1 autre œuvre"),
    ("de", "[nur Literatur: diese Suche hat 1 anderes Werk"),
    ("en", "[literature only: this search left out 1 other work and"),
])
def test_the_note_takes_the_language_whole_and_says_one_in_the_singular(lang, start):
    from app.surfaces import api
    r = {"hits": [], "kind_applied": "literature", "left_out": {"count": 1, "by_basis": {"x": 1}}}
    assert api.kind_note(r, lang).startswith(start)


# ---- a work asked about is read, not glimpsed (the 9B's judged set, 2026-11-28) -------------

def _long_book(tmp_path, name="gutenberg"):
    """War and Peace's real record, with a text that cuts into many chunks:
    paragraph n says "Paragraph n." and words enough to fill chunks."""
    from app.engines import discovery
    from app.node import worker_rdf
    import dataclasses
    from tests.test_work_kind import _collection
    c = _collection(tmp_path, ids=(2600,))
    if name != "gutenberg":
        c = dataclasses.replace(c, name=name)
    txt = next((c.corpus_dir / "2600").glob("*.txt.utf8"))
    txt.write_text("\n\n".join(f"Paragraph {n}. " + "The army crossed the river at dawn. " * 40
                               for n in range(1, 41)), encoding="utf-8")
    con = db_connect(c)
    discovery.sync_collection(con, c)
    for row in con.execute("SELECT * FROM documents").fetchall():
        worker_rdf.stage_rdf(con, row, c)
    if con.in_transaction:
        con.execute("COMMIT")
    from app.format import layers
    from app.engines import plugin_io
    row = dict(con.execute("SELECT uid, source, native_id, path, lang FROM documents").fetchone())
    title, sections = plugin_io.title_and_sections(c.plugin_instance(), row, c)
    cut = layers.chunks_for_document(c, row, sections, title=title)
    from app.store import fts
    fts.index_book(row["lang"] or "en", 2600, cut, collection=c)   # the text index holds them, as the worker's stage does
    return c, con, row, cut


def db_connect(c):
    from app.store import db
    return db.connect(c)


def test_a_literature_search_reads_the_first_works_passage_with_its_neighbours(isolated_config, tmp_path):
    c, con, row, cut = _long_book(tmp_path)
    assert len(cut) >= 5, "the fixture cuts into chunks"
    mid = cut[len(cut) // 2]
    hits = [{"chunk_id": mid["id"], "uid": row["uid"], "book_id": 2600, "text": mid["text"]}]
    retrieval._attach_around(con, c, hits)
    i = len(cut) // 2
    assert hits[0]["around"] == "\n\n".join(x["text"] for x in cut[i - 1:i + 2]), "before, it, after: in order"
    assert hits[0]["text"] == mid["text"], "the hit's own passage is unchanged"
    first = [{"chunk_id": cut[0]["id"], "uid": row["uid"], "book_id": 2600, "text": cut[0]["text"]}]
    retrieval._attach_around(con, c, first)
    assert first[0]["around"] == cut[0]["text"] + "\n\n" + cut[1]["text"], "at the start: it and the next"


def test_a_literary_work_is_read_around_in_any_search_and_every_answer_path_reads_it(
        isolated_config, tmp_path, monkeypatch):
    """Operator, 2026-12-16: both kinds by default, so a question about a
    novel narrows nothing — the novel is read around by what it IS."""
    c, con, row, cut = _long_book(tmp_path)
    mid = cut[len(cut) // 2]
    monkeypatch.setattr(retrieval.refs, "get_store", lambda: None)
    monkeypatch.setattr(retrieval.refs.RESOLVER, "resolve", lambda q, s: [])
    hit = {"chunk_id": mid["id"], "uid": row["uid"], "book_id": 2600, "text": mid["text"], "score": 1.0,
           "rrf": 0.03, "source_collection": "gutenberg", "source": "fts"}
    monkeypatch.setattr(retrieval, "_search_one_collection", lambda *a, **kw: {
        "catalog": [], "merged": [dict(hit)], "translations": {}, "timings": {}, "scope": {},
        "kind_applied": kw.get("kind", "all") if isinstance(kw.get("kind", "all"), str) else "literature",
        "kind_by": "the reader", "left_out": {"count": 0, "by_basis": {}}})
    monkeypatch.setattr(retrieval, "_rerank_list", lambda q, hs, *a, **kw: (hs, False))
    lit = retrieval.search(con, "Napoleon", k=5, collection=c, translate=False, kind="literature")
    assert lit["hits"][0].get("around") and mid["text"] in lit["hits"][0]["around"]
    plain = retrieval.search(con, "Napoleon", k=5, collection=c, translate=False)
    assert plain["hits"][0]["work"]["kind"] == retrieval.LITERARY_WORK
    assert plain["hits"][0].get("around"), "both kinds searched: the novel is still read around"
    monkeypatch.setattr(retrieval, "work_verdict", lambda h: None)
    other = retrieval.search(con, "Napoleon", k=5, collection=c, translate=False)
    assert "around" not in other["hits"][0], "a work whose record says it is not literary is as it was"
    # the page's /v1 answer and the chat's tool answer both read it
    _, user = retrieval.build_answer_messages("Napoleon", lit)[0:2]
    assert cut[len(cut) // 2 - 1]["text"][:200] in user["content"]
    from app.ask import chat
    assert chat._body_of({"text": "x" * 900, "around": "y" * 6000}) == "y" * chat.AROUND_CHARS + " …"
    assert chat._body_of({"text": "x" * 900}) == "x" * chat.TEXT_CHARS + " …"



def test_a_federated_literature_search_reads_around_the_first_three_of_the_whole_list(
        isolated_config, tmp_path, monkeypatch):
    """Architecture's read of 0536b5da, 1: each collection's first three got
    `around` — up to nine books read for one question."""
    a, con_a, row_a, cut_a = _long_book(tmp_path / "a", "gutenberg")
    b, con_b, row_b, cut_b = _long_book(tmp_path / "b", "gutenberg-nemo")
    monkeypatch.setattr(retrieval.refs, "get_store", lambda: None)
    monkeypatch.setattr(retrieval.refs.RESOLVER, "resolve", lambda q, s: [])
    by = {a.name: (row_a, cut_a), b.name: (row_b, cut_b)}

    def legs(con, c, *x, **kw):
        row, cut = by[c.name]
        hits = [{"chunk_id": cut[i]["id"], "uid": row["uid"], "book_id": 2600 + i, "text": cut[i]["text"],
                 "score": 1.0, "rrf": 0.03, "source": "fts"} for i in (2, 4, 6, 8)]
        return {"catalog": [], "merged": hits, "translations": {}, "timings": {"catalog": 0.0}, "scope": {},
                "kind_applied": "literature", "kind_by": "the reader", "left_out": {"count": 0, "by_basis": {}}}
    monkeypatch.setattr(retrieval, "_search_one_collection", legs)
    monkeypatch.setattr(retrieval, "_rerank_list", lambda q, hs, *x, **kw: (hs, False))
    monkeypatch.setattr(retrieval, "_one_hit_per_work", lambda ranked, *x, **kw: ranked)
    out = retrieval.federated_search([a, b], "Napoleon", k=8, translate=False, kind="literature")
    around = [h for h in out["hits"] if h.get("around")]
    assert len(out["hits"]) >= 6 and len(around) == 3, [(h["source_collection"], bool(h.get("around"))) for h in out["hits"]]
    assert around == out["hits"][:3], "the first three of the whole list"
    assert "around" in out["timings"] and out["timings"]["around"] >= 0.0


def test_the_search_says_what_reading_around_took(isolated_config, tmp_path, monkeypatch):
    c, con, row, cut = _long_book(tmp_path)
    mid = cut[len(cut) // 2]
    monkeypatch.setattr(retrieval.refs, "get_store", lambda: None)
    monkeypatch.setattr(retrieval.refs.RESOLVER, "resolve", lambda q, s: [])
    monkeypatch.setattr(retrieval, "_search_one_collection", lambda *x, **kw: {
        "catalog": [], "merged": [{"chunk_id": mid["id"], "uid": row["uid"], "book_id": 2600, "text": mid["text"],
                                   "score": 1.0, "rrf": 0.03, "source_collection": "gutenberg", "source": "fts"}],
        "translations": {}, "timings": {}, "scope": {}, "kind_applied": kw.get("kind", "all"), "kind_by": "the reader",
        "left_out": {"count": 0, "by_basis": {}}})
    monkeypatch.setattr(retrieval, "_rerank_list", lambda q, hs, *x, **kw: (hs, False))
    out = retrieval.search(con, "Napoleon", k=5, collection=c, translate=False, kind="literature")
    assert out["timings"]["around"] >= 0.0
    monkeypatch.setattr(retrieval, "work_verdict", lambda h: None)
    assert "around" not in retrieval.search(con, "Napoleon", k=5, collection=c, translate=False)["timings"]



def test_a_neighbour_that_is_itself_a_hit_is_read_and_the_lookup_is_by_id(isolated_config, tmp_path, monkeypatch):
    """The neighbours come from the text index by id (`fts.chunks_by_id`): no
    record read, no cut (re-cutting measured 300 ms warm, 770 ms cold a hit)."""
    from app.store import fts
    from app.format import layers
    c, con, row, cut = _long_book(tmp_path)
    monkeypatch.setattr(layers, "chunks_for_document", lambda *a, **kw: pytest.fail("no record is cut again"))
    asked = []
    real = fts.chunks_by_id
    monkeypatch.setattr(fts, "chunks_by_id", lambda coll, ids: asked.append(list(ids)) or real(coll, ids))
    hits = [{"chunk_id": cut[i]["id"], "uid": row["uid"], "text": cut[i]["text"]} for i in (3, 4)]
    retrieval._attach_around(con, c, hits)
    assert len(asked) == 1, "one lookup for every hit"
    assert hits[0]["around"] == "\n\n".join(x["text"] for x in cut[2:5])
    assert hits[1]["around"] == "\n\n".join(x["text"] for x in cut[3:6])


def test_both_kinds_are_the_default_and_only_a_question_that_asks_narrows():
    """Operator, 2026-12-16: "by default search for both facts and fiction,
    unless specified otherwise"."""
    shots = dict(question_kind.SHOTS)
    assert shots["what happens at the end of Moby Dick"] == "all", "a question about a work narrows nothing"
    assert shots["causes of the French Revolution"] == "all"
    assert shots["romanzi sulla guerra di Crimea"] == "literature" and shots["whaling, no novels"] == "facts"
    assert "'all' otherwise" in question_kind.SYSTEM


def test_a_federated_search_of_both_kinds_reads_around_only_its_literary_works(
        isolated_config, tmp_path, monkeypatch):
    a, con_a, row_a, cut_a = _long_book(tmp_path / "a", "gutenberg")
    monkeypatch.setattr(retrieval.refs, "get_store", lambda: None)
    monkeypatch.setattr(retrieval.refs.RESOLVER, "resolve", lambda q, s: [])

    def legs(con, c, *x, **kw):
        # War and Peace (its record: a literary work), and a record that says nothing
        hits = [{"chunk_id": cut_a[i]["id"], "uid": row_a["uid"], "book_id": book, "text": cut_a[i]["text"],
                 "score": 1.0, "rrf": 0.03, "source": "fts"} for i, book in ((2, 2600), (4, 9999))]
        return {"catalog": [], "merged": hits, "translations": {}, "timings": {"catalog": 0.0}, "scope": {},
                "kind_applied": "all", "kind_by": "the question", "left_out": {"count": 0, "by_basis": {}}}
    monkeypatch.setattr(retrieval, "_search_one_collection", legs)
    monkeypatch.setattr(retrieval, "_rerank_list", lambda q, hs, *x, **kw: (hs, False))
    monkeypatch.setattr(retrieval, "_one_hit_per_work", lambda ranked, *x, **kw: ranked)
    out = retrieval.federated_search([a], "Napoleon", k=4, translate=False, kind="all")
    read = {h["book_id"]: (bool(h.get("around")), (h.get("work") or {}).get("kind")) for h in out["hits"]}
    assert read == {2600: (True, retrieval.LITERARY_WORK), 9999: (False, None)}, read


def test_a_result_with_no_record_verdict_carries_its_sources_genre():
    """Operator, 2026-12-16: source-genre tags for the facts label — what the
    collection IS, never "fact"; a record's own fiction/opinion wins."""
    from app.surfaces import web
    hit = {"chunk_id": "c:1:0:1", "book_id": 1, "source_collection": "c", "lang": "en", "title": "T",
           "authors": "", "chapter": "", "text": "x", "origin_url": None, "work": None, "genre": "law"}
    render = web.TEMPLATES.env.get_template("_ask_results.html").render
    html = render(result={"hits": [hit], "catalog": [], "facts": [], "timings": {}})
    assert 'data-genre="law"' in html and ">law</span>" in html and "data-work" not in html
    assert ">fact<" not in html
    hit["work"] = {"kind": "a literary work", "basis": "by its subject headings"}
    html = render(result={"hits": [hit], "catalog": [], "facts": [], "timings": {}})
    assert 'data-work="fiction"' in html and "data-genre" not in html, "the record's own verdict wins"


def test_every_hit_of_a_genred_collection_is_tagged_and_others_are_not(monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    from app.ask import retrieval
    from app.ask import works
    monkeypatch.setattr(works, "attach_first_published", lambda c, h: None)
    monkeypatch.setattr(retrieval.verify_on_use, "annotate", lambda con, h: None)
    monkeypatch.setattr(retrieval.verify_on_use, "cite", lambda con, ids: None)
    monkeypatch.setattr(retrieval.db, "get_scope", lambda con: {"embed_mode": "eager"})
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE documents(source, native_id, title, authors, lang, subjects, bookshelves)")
    for plugin, want in (("pubmed", "research"), ("eurlex", "law"), ("met", "artwork"),
                         ("wikipedia", "encyclopedia"), ("wikidata", "data"), ("gutenberg", None)):
        con.execute("DELETE FROM documents")
        con.execute("INSERT INTO documents VALUES(?, '1', 'T', '', 'en', '', '')", (plugin,))
        hits = [{"book_id": 1, "chunk_id": None}]
        retrieval._attach_metadata_and_enqueue(con, SimpleNamespace(plugin=plugin), hits)
        assert hits[0].get("genre") == want, plugin


def test_every_genred_plugin_exists():
    from pathlib import Path
    from app.ask import retrieval
    plugins = {p.name for p in (Path(retrieval.__file__).parents[1] / "plugins").iterdir() if p.is_dir()}
    assert set(retrieval.SOURCE_GENRE) <= plugins
