"""In query mode only the selected collections' models are preloaded
(operator, 2026-12-23: "in query mode only the embedders belonging to the
selected collections are supposed to be loaded before the query"). The Ask
page says its selection (`POST /ask/scope`); the keeper reads the union."""
from __future__ import annotations

from app.engines import resident
from app.store import node_mode, node_state
from tests.test_resident import _collection, _mode, _models, _with, node  # noqa: F401 — `node` is a fixture


def _three(tmp_path):
    return [_with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy", reranker="rerank-bge"),
            _with(_collection(tmp_path, "pubmed"), "vega-medcpt-article", "p2p",
                  query_model="vega-medcpt-query", reranker="rerank-medcpt"),
            _with(_collection(tmp_path, "wikipedia"), "vega-bge-m3", "off")]


def test_only_the_selected_collections_query_side_is_in_the_set(tmp_path, node):
    served = _three(tmp_path)
    got = _models(resident.wanted(served, embed_mode=_mode, embeds=False, searched={"gutenberg"}))
    assert "vega-4b" in got and "rerank-bge" in got
    assert not {"vega-medcpt-query", "rerank-medcpt", "vega-bge-m3"} & set(got)
    assert "louise-chat" in got and "louise-translate" in got, "the question's path stays in the set"


def test_with_no_page_heard_no_collection_s_models_are_preloaded(tmp_path, node):
    got = _models(resident.wanted(_three(tmp_path), embed_mode=_mode, embeds=False, searched=set()))
    assert not {"vega-4b", "vega-medcpt-query", "vega-bge-m3", "rerank-bge", "rerank-medcpt"} & set(got)


def test_the_selection_is_read_in_query_mode_only(tmp_path, node):
    node_state.set_ask_scope("reader-a", ["pubmed"])
    node_mode.switch("embed", by="test")
    assert resident.selected() is None
    node_mode.switch("query", by="test")
    assert resident.selected() == {"pubmed"}


def test_the_readers_selections_are_a_union_and_expire(node):
    node_state.set_ask_scope("a", ["gutenberg"], now=1000.0)
    node_state.set_ask_scope("b", ["pubmed", "gutenberg"], now=2000.0)
    assert node_state.ask_scope(now=2001.0) == {"gutenberg", "pubmed"}
    assert node_state.ask_scope(now=1000.0 + node_state.ASK_SCOPE_TTL_S + 1) == {"gutenberg", "pubmed"}
    assert node_state.ask_scope(now=2000.0 + node_state.ASK_SCOPE_TTL_S + 1) == set()
    node_state.set_ask_scope("a", [], now=3000.0)
    assert node_state.ask_scope(now=3001.0) == {"gutenberg", "pubmed"}, "b's still stands"


def test_the_ask_page_tells_its_selection_when_it_opens_and_at_every_change():
    from pathlib import Path
    page = (Path(__file__).resolve().parents[1] / "app" / "templates" / "ask.html").read_text()
    assert "fetch('/ask/scope'" in page
    body = page[page.index("function rememberScope(){"):]
    assert "tellScope();" in body[:body.index("\n}\n")]
    assert "})();\ntellScope();" in page, "said at the page's opening, whatever it remembered"
