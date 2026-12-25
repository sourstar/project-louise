"""Text, images or both: what a search looks in, the reader's choice
(operator, 2026-12-25; docs/notes/text-image-search.md).

Pinned here: Text is today's search (the figure leg never asked); Images runs
the figure leg alone — no text, catalogue or vector search, the query
embedded once; Both fuses the four; a collection that holds no text vectors
still answers its images; a collection with no figures side says so under
Images and not under Both; a withheld vector is said and never embedded
around; every door carries `search_in` and refuses another value; the page
offers the switch only where a collection can answer it."""
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.ask import query_service, retrieval
from app.engines import embeddings
from app.hold import copy_state
from app.store import catalog, figure_vectors as fv, fts
from tests.test_entity_boost import _Plan, _manifest

VEC = [0.5, 0.5, 0.5, 0.5]
PIC = {"hash": "sha256:" + "ab" * 32, "seq": 1}


def h(uid: str, seq: int, source: str, **kw) -> dict:
    return {"chunk_id": f"{uid}:{seq}:1", "book_id": int(uid.split(":")[1]), "source": source,
            "text": f"{uid} chunk {seq}", **kw}


@pytest.fixture
def legs(isolated_config, monkeypatch, tmp_path):
    """A manifest whose every leg is scripted and counted."""
    c, con = _manifest(tmp_path)
    calls = {"text": 0, "catalog": 0, "dense": 0, "embedded": 0, "figure": []}

    def text(*a, **kw):
        calls["text"] += 1
        return [h("gutenberg:1", 0, "fts:en")]

    def dense(query, depth, collection=None, kept=None, **kw):
        calls["dense"] += 1
        if kept is not None:
            kept["vector"] = VEC
        return [h("gutenberg:2", 0, "dense")]

    def embed(collection, query):
        calls["embedded"] += 1
        return VEC

    def figure(con_, collection, vector, limit, restrict, langs):
        calls["figure"].append(vector)
        return [h("gutenberg:5", 3, "figure", figure=PIC)]

    def cat(*a, **kw):
        calls["catalog"] += 1
        return [], None
    monkeypatch.setattr(fts, "search_records", text)
    monkeypatch.setattr(fts, "existing_groups", lambda collection: ["en"])
    monkeypatch.setattr(fts, "group_languages", lambda group, collection: ["en"])
    monkeypatch.setattr(fts, "names_capable", lambda collection: False)
    monkeypatch.setattr(retrieval, "catalog_leg", cat)
    monkeypatch.setattr(embeddings, "search_records", dense)
    monkeypatch.setattr(embeddings, "query_vector", embed)
    monkeypatch.setattr(retrieval, "_figure_leg", figure)
    monkeypatch.setattr(fv, "count", lambda collection: 3)
    monkeypatch.setattr(copy_state, "vector_leg_withheld", lambda coll: None)
    monkeypatch.setattr(retrieval.collections_mod, "reranker_for", lambda coll: None)
    from app.hold import text_index
    monkeypatch.setattr(text_index, "unread", lambda collection: None)
    return SimpleNamespace(c=c, con=con, calls=calls, monkeypatch=monkeypatch)


def _records(partial) -> list[str]:
    return [retrieval.record_of(m) for m in partial["merged"]]


def test_the_choices_and_the_default():
    assert retrieval.SEARCH_IN == ("text", "images", "both")
    assert retrieval.FIGURE_LEG is False, "Text stays today's search until the figure leg is measured"
    with pytest.raises(ValueError, match="text, images or both"):
        retrieval.check_search_in("video")


def test_text_is_today_s_search_and_never_asks_the_figure_leg(legs):
    got = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan())
    assert legs.calls["figure"] == [] and legs.calls["embedded"] == 0
    assert legs.calls["text"] == 1 and legs.calls["dense"] == 1
    assert set(_records(got)) == {"gutenberg:1", "gutenberg:2"}
    assert got["figure_leg"] is None and "figure" not in got["timings"]


def test_images_runs_the_figure_leg_alone_and_embeds_the_query_once(legs):
    got = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan(),
                                           search_in="images")
    assert (legs.calls["text"], legs.calls["catalog"], legs.calls["dense"]) == (0, 0, 0), \
        "no text, catalogue or vector search runs under Images"
    assert legs.calls["embedded"] == 1 and legs.calls["figure"] == [VEC]
    assert _records(got) == ["gutenberg:5"]
    assert got["merged"][0]["matched_figure"] == PIC
    assert got["figure_leg"] is None


def test_both_fuses_the_four_and_reuses_the_vector_leg_s_vector(legs):
    got = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan(),
                                           search_in="both")
    assert legs.calls["text"] == 1 and legs.calls["dense"] == 1
    assert legs.calls["embedded"] == 0, "the vector leg's own vector: never a second embedding"
    assert legs.calls["figure"] == [VEC]
    assert set(_records(got)) == {"gutenberg:1", "gutenberg:2", "gutenberg:5"}


def test_a_collection_holding_no_text_vectors_still_answers_its_images(legs):
    """The Met set to images only: the vector leg finds no text table and
    keeps no vector; the figure leg embeds the query itself."""
    def no_table(query, depth, collection=None, kept=None, **kw):
        legs.calls["dense"] += 1
        return []
    legs.monkeypatch.setattr(embeddings, "search_records", no_table)
    got = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan(),
                                           search_in="both")
    assert legs.calls["embedded"] == 1 and legs.calls["figure"] == [VEC]
    assert "gutenberg:5" in _records(got)


def test_a_collection_with_no_figures_side_says_so_under_images_and_not_under_both(legs):
    import dataclasses
    legs.c = dataclasses.replace(legs.c, codex=SimpleNamespace(space=SimpleNamespace(figures=None),
                                                               collection_id="cid"))
    images = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan(),
                                              search_in="images")
    assert images["merged"] == [] and images["figure_leg"] == retrieval.NO_FIGURES
    assert legs.calls["embedded"] == 0 and legs.calls["figure"] == [], "nothing to ask: nothing embedded"
    assert {"leg": "figure", "reason": retrieval.NO_FIGURES}.items() <= \
        retrieval._legs_withheld(legs.c, images)[0].items()
    both = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan(),
                                            search_in="both")
    assert both["figure_leg"] is None, "its text answered: no line of noise"
    assert set(_records(both)) == {"gutenberg:1", "gutenberg:2"}


def test_an_empty_figures_table_is_said_without_an_encoder_call(legs):
    legs.monkeypatch.setattr(fv, "count", lambda collection: 0)
    got = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan(),
                                           search_in="images")
    assert got["figure_leg"] == retrieval.NO_FIGURES and legs.calls["embedded"] == 0


def test_a_withheld_vector_is_said_and_never_embedded_around(legs):
    legs.monkeypatch.setattr(copy_state, "vector_leg_withheld", lambda coll: "its run failed the gate")
    got = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan(),
                                           search_in="images")
    assert got["merged"] == [] and legs.calls["embedded"] == 0 and legs.calls["figure"] == []
    assert got["figure_leg"] == "the query's vector is withheld: its run failed the gate"


def test_an_untested_run_answers_no_image_search(legs):
    from app.hold import runs as hold_runs

    def untested(collection, query):
        raise hold_runs.RunUnvalidated("run sha256:x has not been tested", "sha256:x")
    legs.monkeypatch.setattr(embeddings, "query_vector", untested)
    got = retrieval._search_one_collection(legs.con, legs.c, "whale", 5, "hybrid", False, [], _Plan(),
                                           search_in="images")
    assert got["merged"] == [] and "has not been tested" in got["figure_leg"]


def test_the_query_vector_is_what_the_vector_search_embeds(monkeypatch):
    seen = []
    monkeypatch.setattr(embeddings.collections_mod, "recipe_for", lambda c: "recipe")
    monkeypatch.setattr(embeddings, "_by_run", lambda c: False)
    monkeypatch.setattr(embeddings, "embed_query", lambda c, q, recipe=None, **kw: seen.append((q, recipe)) or VEC)
    assert embeddings.query_vector(SimpleNamespace(name="t"), "whale") == VEC
    assert seen == [("whale", "recipe")]


def test_a_run_checked_query_vector_is_checked_before_it_is_used(monkeypatch):
    from app.engines import run_check
    order = []
    monkeypatch.setattr(embeddings.collections_mod, "recipe_for", lambda c: "recipe")
    monkeypatch.setattr(embeddings, "_by_run", lambda c: True)
    monkeypatch.setattr(embeddings, "embed_query",
                        lambda c, q, recipe=None, runs=None: (order.append("embed"), runs.add("r"))[0] or VEC)
    monkeypatch.setattr(run_check, "check_query", lambda c, recipe, seen: order.append(("check", set(seen))))
    assert embeddings.query_vector(SimpleNamespace(name="t"), "whale") == VEC
    assert order == ["embed", ("check", {"r"})]


# ---- the doors ------------------------------------------------------------------------

def test_run_search_carries_the_choice_and_refuses_another(isolated_config, monkeypatch):
    got = {}

    def one(con, query, **kw):
        got.update(kw)
        return {"hits": [], "timings": {"total": 0}}
    c = SimpleNamespace(name="t")
    monkeypatch.setattr(query_service, "resolve_collections", lambda names, private=False: [c])
    monkeypatch.setattr(query_service, "withheld_from", lambda names, private=False: [])
    monkeypatch.setattr(query_service.db, "connect", lambda coll: None)
    monkeypatch.setattr(query_service.cancel, "watch", lambda con: con)
    monkeypatch.setattr(retrieval, "search", one)
    query_service.run_search(["t"], "whale", 5, "hybrid", False, search_in="images")
    assert got["search_in"] == "images"
    got.clear()
    query_service.run_search(["t"], "whale", 5, "hybrid", False)
    assert "search_in" not in got, "Text calls the search exactly as before"
    with pytest.raises(ValueError, match="text, images or both"):
        query_service.run_search(["t"], "whale", 5, "hybrid", False, search_in="video")


@pytest.mark.parametrize("body", ["web.AskQueryBody", "api.SearchBody", "api.ChatBody", "ask_api.SearchBody"])
def test_every_request_body_takes_the_choice_and_refuses_another(body):
    from app.surfaces import web, api
    from app.ask import api as ask_api
    mod, name = body.split(".")
    cls = getattr({"web": web, "api": api, "ask_api": ask_api}[mod], name)
    base = {"messages": [{"role": "user", "content": "x"}]} if name == "ChatBody" else {"query": "x"}
    assert cls(**base).search_in == "text"
    assert cls(**base, search_in="images").search_in == "images"
    with pytest.raises(ValidationError):
        cls(**base, search_in="video")


def test_the_page_s_search_hands_the_choice_to_the_search(isolated_config, monkeypatch):
    from app.surfaces import web
    got = {}

    def search(names, query, *a, **kw):
        got.update(kw)
        return {"hits": [], "catalog": [], "timings": {"total": 0}}
    monkeypatch.setattr(query_service, "run_search", search)
    web._ask_result(web.AskQueryBody(query="whale", search_in="both"))
    assert got["search_in"] == "both"
    got.clear()
    web._ask_result(web.AskQueryBody(query="whale"))
    assert "search_in" not in got


# ---- the page -------------------------------------------------------------------------

def _c(figures):
    return SimpleNamespace(codex=SimpleNamespace(space=SimpleNamespace(figures=figures)))


def test_the_switch_is_offered_only_where_a_collection_has_a_figures_side():
    from app.surfaces import web
    assert web._image_search_offered([_c(None), _c({"model": "m"})]) is True
    assert web._image_search_offered([_c(None), SimpleNamespace(codex=None)]) is False
    assert web._image_search_offered([]) is False


def test_the_page_draws_the_switch_above_quality_or_speed_only_where_offered(isolated_config, monkeypatch):
    from fastapi.testclient import TestClient
    from app.surfaces import web
    from app.surfaces.api import app
    for offered in (False, True):
        monkeypatch.setattr(web, "_image_search_offered", lambda public, _o=offered: _o)
        with TestClient(app) as client:
            page = client.get("/ask").text
        assert ('<input type="radio" name="search_in"' in page) is offered
        if offered:
            stack = page.index('class="seg-stack"')
            assert stack < page.index('value="images"') < page.index('name="speed"'), \
                "Text / Images / Both above Quality / Speed, in one column"
            for v in ("text", "images", "both"):
                assert f'name="search_in" value="{v}"' in page
    assert "search_in:searchIn()" in page and "louise-search-in" in page


def test_louise_search_carries_the_choice_and_says_it(isolated_config, monkeypatch):
    from app.ask import results
    got = {}

    def run(names, query, *a, **kw):
        got.update(kw)
        return {"hits": [], "timings": {"total": 0}, "search_in": kw.get("search_in", "text")}
    out = results.search("whale", run=run, search_in="images")
    assert got["search_in"] == "images" and out["search_in"] == "images"
    with pytest.raises(results.AskError, match="text, images or both"):
        results.search("whale", run=run, search_in="video")


def test_the_mcp_tool_offers_the_choice_and_hands_it_on(monkeypatch):
    from app.ask import mcp, results
    tool = next(t for t in mcp.TOOLS if t["name"] == "louise_search")
    assert tool["inputSchema"]["properties"]["search_in"]["enum"] == ["text", "images", "both"]
    got = {}
    monkeypatch.setattr(results, "search", lambda q, **kw: got.update(kw) or {})
    mcp._call_tool("louise_search", {"query": "whale", "search_in": "both"})
    assert got["search_in"] == "both"
