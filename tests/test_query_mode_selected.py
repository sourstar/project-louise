"""In query mode only the selected collections' models are preloaded
(operator, 2026-12-23: "in query mode only the embedders belonging to the
selected collections are supposed to be loaded before the query"; the same
day, "B": the selection is the LAST question's, until the next one;
docs/notes/room-order.md §4.5). The question path records the collections it
searches (`node_state.last_question_scope`); the keeper reads them."""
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


def test_before_the_first_question_no_collection_s_models_are_preloaded(tmp_path, node):
    got = _models(resident.wanted(_three(tmp_path), embed_mode=_mode, embeds=False, searched=set()))
    assert not {"vega-4b", "vega-medcpt-query", "vega-bge-m3", "rerank-bge", "rerank-medcpt"} & set(got)
    node_mode.switch("query", by="test")
    assert node_state.last_question_scope() is None and resident.selected() == set()


def test_the_selection_is_read_in_query_mode_only(tmp_path, node):
    node_state.set_last_question_scope(["pubmed"])
    node_mode.switch("embed", by="test")
    assert resident.selected() is None
    node_mode.switch("query", by="test")
    assert resident.selected() == {"pubmed"}


def test_the_selection_is_the_last_question_s_until_the_next(node):
    node_state.set_last_question_scope(["gutenberg", "pubmed"])
    node_state.set_last_question_scope(["wikipedia"])
    assert node_state.last_question_scope() == {"wikipedia"}, "the last question's, not a union"


def test_a_question_s_search_records_its_collections_when_it_starts(monkeypatch, node):
    """Recorded BEFORE the search, so the keeper's next beat preloads them
    while the question is still on the card (app/surfaces/web.py)."""
    from types import SimpleNamespace
    from app.surfaces import web
    order: list[str] = []
    monkeypatch.setattr(web, "_question_collections", lambda names: [SimpleNamespace(name=n) for n in names])
    from app.ask import question_card
    monkeypatch.setattr(question_card, "chain_search", lambda *a, **k: order.append("chain"))
    monkeypatch.setattr(question_card, "before_search", lambda *a, **k: order.append("before"))

    class Stop(Exception):
        pass

    def ahead(*a, **k):
        order.append(("ahead", node_state.last_question_scope()))
        raise Stop
    monkeypatch.setattr(question_card, "load_ahead", ahead)
    body = SimpleNamespace(collections=["pubmed", "gutenberg"], speed=False)
    try:
        web._relay_search_traced(SimpleNamespace(owner="reader"), body, None)
    except Stop:
        pass
    assert order == ["chain", "before", ("ahead", {"pubmed", "gutenberg"})]


def test_the_page_sends_nothing_and_the_node_has_no_scope_endpoint():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    assert "/ask/scope" not in (root / "app" / "templates" / "ask.html").read_text()
    assert "/ask/scope" not in (root / "app" / "surfaces" / "web.py").read_text()
