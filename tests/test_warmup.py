"""The question path's models, warmed in the background at the web's start
and when a model server comes back (app/ask/warmup.py; operator, 2026-10-27:
option A, after a first question that waited ~65 s for cold loads)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.engines import collections as collections_mod, llm, model_load, translate
from app.store import config
from app.ask import retrieval, warmup


@pytest.fixture
def path(monkeypatch):
    monkeypatch.setattr(config, "TRANSLATE_URL", "http://ai:8080")
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "louise-translate-madlad")
    monkeypatch.setattr(config, "CHAT_URL", "http://ai:8080/v1")
    monkeypatch.setattr(config, "CHAT_API", "openai")
    monkeypatch.setattr(config, "CHAT_MODEL", "louise-chat-qwen3-8b")
    bge = collections_mod.RerankRecipe(url="http://ai:8080/v1/rerank", api="jina", model="louise-rerank-bge")
    medcpt = collections_mod.RerankRecipe(url="http://ai:8080/v1/rerank", api="jina", model="louise-rerank-medcpt")
    held = [SimpleNamespace(name="g", reranker=bge), SimpleNamespace(name="w", reranker=bge),
            SimpleNamespace(name="p", reranker=medcpt), SimpleNamespace(name="n", reranker=None)]
    monkeypatch.setattr(collections_mod, "load_all", lambda *a, **k: held)
    monkeypatch.setattr(config, "RERANK_URL", "")
    done: list[str] = []
    from app.store import node_state
    monkeypatch.setattr(node_state, "peek_worker_state", lambda: "running")     # a node that runs: it warms
    monkeypatch.setattr(translate, "warm", lambda: done.append("translate"))
    monkeypatch.setattr(llm, "warm", lambda: done.append("chat"))
    monkeypatch.setattr(retrieval, "_warm_reranker", lambda r: done.append(r.model))
    return done


def test_the_chat_model_first_then_the_translator_and_each_distinct_reranker(path):
    """Operator, 2026-11-28, option B: the first question after a deploy
    waited on the 35B's cold load, warmed last."""
    warmup.warm_all("test")
    assert path == ["chat", "translate", "louise-rerank-bge", "louise-rerank-medcpt"]


def test_a_paused_node_warms_nothing_and_says_why(path, monkeypatch, capsys):
    """The node's mode decides, as for the keeper (München, 2026-11-25: on a
    PAUSED node, after the model server's restart, the web loaded MADLAD, a
    reranker and the chat model by itself onto a card a pass had emptied)."""
    from app.store import node_state
    from app.engines import resident
    monkeypatch.setattr(node_state, "peek_worker_state", lambda: "paused")
    warmup.warm_all("model server back: http://ai:8080")
    assert path == [], "nothing loaded: the GPU is the operator's"
    said = capsys.readouterr().out
    assert said.count("[web info:warmup]") == 1 and "nothing warmed (model server back: http://ai:8080)" in said
    assert "the node is paused" in said and "a question loads what it needs" in said
    monkeypatch.setattr(node_state, "peek_worker_state", lambda: "running")
    warmup.warm_all("test")
    assert path == ["chat", "translate", "louise-rerank-bge", "louise-rerank-medcpt"]
    path.clear()
    monkeypatch.setattr(resident, "preloads", lambda state=None: (_ for _ in ()).throw(RuntimeError("unread")))
    warmup.warm_all("test")
    assert len(path) == 4, "a resolution that itself fails holds nothing back: the warm is what it was"
    path.clear()
    monkeypatch.setattr(resident, "preloads", lambda state=None: (False, f"the node is {state}: the GPU is the operator's"))
    monkeypatch.setattr(node_state, "peek_worker_state", lambda: "unknown")
    warmup.warm_all("test")
    assert path == [], "a state that cannot be read warms nothing, as the keeper preloads nothing"


def test_a_failed_warm_is_said_and_the_next_one_still_goes(path, monkeypatch, capsys):
    def boom():
        raise model_load.LoadTimeout("model loading took longer than 60 s", model="m", bound_s=60)
    monkeypatch.setattr(translate, "warm", boom)
    warmup.warm_all("test")
    assert path == ["chat", "louise-rerank-bge", "louise-rerank-medcpt"]
    assert "not warmed (test): LoadTimeout" in capsys.readouterr().out


def test_only_the_server_that_came_back_is_warmed(path, monkeypatch):
    monkeypatch.setattr(config, "CHAT_URL", "http://other:9000/v1")
    warmup.warm_all("back", only={"http://other:9000"})
    assert path == ["chat"]


def test_switched_off_in_tests_and_started_once(monkeypatch):
    assert warmup.start() is False, "LOUISE_WARMUP=0 (tests/conftest.py)"
    monkeypatch.setenv("LOUISE_WARMUP", "1")
    monkeypatch.setattr(warmup, "_started", True)
    assert warmup.start() is False, "once per process"


def test_a_server_that_comes_back_is_seen_once(path, monkeypatch):
    answers = iter([frozenset({"x"}), None, frozenset(), frozenset({"y"})])
    monkeypatch.setattr(model_load, "loaded_models", lambda s, age=None: next(answers))
    up: dict[str, bool] = {}
    assert warmup._back(up) == set(), "up at the first look: the start's warm covers it"
    assert warmup._back(up) == set(), "gone"
    assert warmup._back(up) == {"http://ai:8080"}, "back, nothing loaded: a restart"
    assert warmup._back(up) == set(), "still up: not again"


def test_in_embed_mode_nothing_is_warmed_at_start_nor_when_a_server_comes_back(path, monkeypatch, capsys):
    """The operator, 2026-12-17 (verbatim): "In embed mode chat related
    models shall not even be preloaded" — München: nor the web's "model
    server back" re-warm. One line each time, nothing loaded."""
    from app.engines import model_evict
    monkeypatch.setattr(model_evict, "embed_mode", lambda: True)
    warmup.warm_all("web start")
    warmup.warm_all("model server back: http://ai:8080", only={"http://ai:8080"})
    assert path == [], "nothing loaded: the card is the embedders'"
    said = capsys.readouterr().out
    assert said.count("[web info:warmup]") == 2
    assert "nothing warmed (web start): the node is in embed mode" in said
    assert "nothing warmed (model server back: http://ai:8080): the node is in embed mode" in said
    assert "operator, 2026-12-17" in said
    monkeypatch.setattr(model_evict, "embed_mode", lambda: False)
    warmup.warm_all("test")
    assert path == ["chat", "translate", "louise-rerank-bge", "louise-rerank-medcpt"], "query/custom: as before"
