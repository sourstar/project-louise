"""A LOAD MADE AHEAD OF ITS STAGE IS THE QUESTION'S (architecture, 2026-12-10,
reviewing the evidence record): the threads that load before a stage asks
— question_card's loads ahead (`question-ahead`, `question-ahead-<model>`), the
answer's models after the search (`question-after-search`), model_load's load
behind its caller (`model-load-<model>`) — are plain threads, which inherit no
ContextVar. Their asks went unnoted, and the stage's own ask then met the model
resident: the paged-against-parked comparison biased toward resident. Each now
runs working for the question it loads for (`query_trace.ahead`): the model's
state is taken at that first ask, its time is `ahead_ms`, the stage's own ask
`asked_ms` beside it (app/ask/query_trace.py)."""
from __future__ import annotations

import time

from app.engines import model_load, resident
from app.ask import query_trace, question_card
from tests.test_query_trace_models import (
    _line,
    _use,
    traced,  # noqa: F401 — the fixture
)
from tests.test_question_card import Card, S, _ahead_setup, _answer_setup


def _loaded_from(card: Card, monkeypatch) -> None:
    """model_load's cache says what the card holds NOW: a model loaded ahead
    is resident by the time its stage asks."""
    monkeypatch.setattr(model_load, "cached_models", lambda server: (frozenset(card.loaded), 0.5))


def _asks_then_loads(card: Card, model: str):
    """the stub of a warm: the ask ensure_loaded makes first, then the load"""
    def warm(*_a, **_k):
        query_trace.asking(S, model)
        card.loaded.add(model)
    return warm


def test_the_loads_ahead_of_the_stages_are_the_question_s_and_say_so(traced, monkeypatch, isolated_config):  # noqa: F811
    from app.engines import translate
    card = Card(loaded={"chat", "omnivoice"}).install(monkeypatch)
    _ahead_setup(monkeypatch, card, free_mib=20_000)
    _loaded_from(card, monkeypatch)
    monkeypatch.setattr(translate, "warm", _asks_then_loads(card, "madlad"))
    monkeypatch.setattr(question_card, "_warm_query_encoder",
                        lambda key, cols: _asks_then_loads(card, key[1])())
    t = query_trace.start("answer", "ja", "admin:augusto", "q")
    with query_trace.current(t):
        ahead = question_card.load_ahead(["gutenberg"])          # its own thread, which starts one per model
        ahead.join(5)
        assert not ahead.thread.is_alive()
        time.sleep(0.01)
        query_trace.asking(S, "madlad")                            # the translation stage's own ask
        query_trace.answered(S, "madlad")
    t.end()
    line = _line(traced, t)
    for model in ("madlad", "vega-4b", "bge-m3", "gate-q"):
        u = _use(line, model)
        assert u["ahead_ms"] is not None and u["state"] == "cold", (model, u)
    u = _use(line, "madlad")
    assert u["asked_ms"] > u["ahead_ms"], "the stage's own ask is kept beside the load's"
    assert u["first_output_ms"] == round(u["answered_ms"] - u["asked_ms"], 1)
    assert _use(line, "vega-4b")["asked_ms"] is None, "loaded ahead, never asked by a stage"


def test_the_answer_s_models_loaded_after_the_search_are_the_question_s(traced, monkeypatch, isolated_config):  # noqa: F811
    from app.engines import llm, translate
    card = Card(loaded={"vega-4b", "bge-m3", "gate-q", "omnivoice", "rerank"}, pinned={"gate-q"}).install(monkeypatch)
    _answer_setup(monkeypatch, card)
    _loaded_from(card, monkeypatch)
    monkeypatch.setattr(resident, "_card", lambda: (32_656 * 2**20, 21_000 * 2**20))
    monkeypatch.setattr(llm, "warm", _asks_then_loads(card, "chat"))
    monkeypatch.setattr(translate, "warm", _asks_then_loads(card, "madlad"))
    t = query_trace.start("answer", "jb", "admin:augusto", "q")
    with query_trace.current(t):
        thread = question_card.after_search(["gutenberg"])      # its own thread
        thread.join(5)
        query_trace.asking(S, "chat")                             # the answer's own ask
    t.end()
    line = _line(traced, t)
    chat, madlad = _use(line, "chat"), _use(line, "madlad")
    assert chat["state"] == madlad["state"] == "cold", "met cold by the load, not resident by the stage"
    assert chat["ahead_ms"] is not None and chat["asked_ms"] >= chat["ahead_ms"]
    assert madlad["ahead_ms"] is not None and madlad["asked_ms"] is None


def test_a_load_behind_its_caller_is_the_question_s_with_its_room(traced, monkeypatch):  # noqa: F811
    from app.engines import model_evict
    loaded: set[str] = set()
    monkeypatch.setattr(model_load, "_fetch_system", lambda server: frozenset(loaded))
    monkeypatch.setattr(model_load, "cached_models", lambda server: (frozenset(loaded), 0.5))
    monkeypatch.setattr(model_evict, "before_load",
                        lambda server, model: model_evict.Outcome(True, need=1 << 30, free=8 << 30, why="fits"))
    t = query_trace.start("search", "jc", "admin:augusto", "q")
    with query_trace.current(t):
        assert model_load.warm_behind(S, "m", lambda bound_s: loaded.add("m"), caller="the stage") is False
        deadline = time.monotonic() + 5
        while "m" not in loaded and time.monotonic() < deadline:
            time.sleep(0.01)
        assert model_load.warm_behind(S, "m", lambda bound_s: None, caller="the stage") is True
    t.end()
    line = _line(traced, t)
    u = _use(line, "m")
    assert u["ahead_ms"] is not None and u["asked_ms"] is None and u["state"] == "cold"
    assert u["ahead_ready_ms"] >= u["ahead_ms"], "the load's own time, hidden from the stage"
    rooms = [r for r in line["room_decisions"] if r["model"] == "m"]
    assert rooms and all(r["ahead"] for r in rooms) and rooms[0]["outcome"]["why"] == "fits"


def test_nothing_is_carried_without_a_question_and_a_stage_s_ask_is_not_ahead(traced):  # noqa: F811
    fn = lambda: query_trace.now()
    assert query_trace.ahead(fn) is fn, "no question traced: the thread's own callable, unwrapped"
    t = query_trace.start("search", "jd", "admin:augusto", "q")
    with query_trace.current(t):
        query_trace.asking(S, "bge")
        carried = query_trace.ahead(lambda: query_trace.asking(S, "bge"))
    carried()                                                    # ahead AFTER the stage asked: not ahead
    t.end()
    u = _use(_line(traced, t), "bge")
    assert u["asked_ms"] is not None and u["ahead_ms"] is None


def test_a_load_ahead_that_failed_has_no_ready_time_and_a_stage_s_load_none(traced, monkeypatch):  # noqa: F811
    loaded: set[str] = set()
    monkeypatch.setattr(model_load, "_ensure_loaded", lambda url, model, warm, **k: loaded.add(model) or 1.5)
    t = query_trace.start("search", "je", "admin:augusto", "q")
    with query_trace.current(t):
        query_trace.ahead(lambda: model_load.ensure_loaded(S, "good", None, caller="ahead"))()

        def failing(url, model, warm, **k):
            raise model_load.LoadTimeout("model loading took longer than 1 s (bad)", model=model, bound_s=1.0)
        monkeypatch.setattr(model_load, "_ensure_loaded", failing)
        try:
            query_trace.ahead(lambda: model_load.ensure_loaded(S, "bad", None, caller="ahead"))()
        except model_load.LoadTimeout:
            pass
        monkeypatch.setattr(model_load, "_ensure_loaded", lambda url, model, warm, **k: None)
        assert model_load.ensure_loaded(S, "stage", None, caller="the stage") is None
    t.end()
    line = _line(traced, t)
    assert _use(line, "good")["ahead_ready_ms"] >= _use(line, "good")["ahead_ms"]
    assert _use(line, "bad")["ahead_ms"] is not None and _use(line, "bad")["ahead_ready_ms"] is None
    assert _use(line, "stage")["ahead_ready_ms"] is None and _use(line, "stage")["asked_ms"] is not None
