"""Ask on hold (app/ask/ask_hold.py; operator, 2026-12-06: "B it is better for any
user trying to connect"): while a gate measures an engine, questions are
answered 503 with the reason and a Retry-After; every page stays up; the
hold lifts by itself at its end."""
from __future__ import annotations

import time

from fastapi.testclient import TestClient

from app.ask import ask_hold
from app.store import config
from app.surfaces.api import app


def test_a_question_waits_a_page_stays_up_and_the_hold_lifts(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    monkeypatch.setattr(ask_hold, "CACHE_S", 0.0)
    ask_hold.set_hold(30, "the node is measuring an engine", by="test")
    with TestClient(app) as c:
        r = c.post("/api/search", json={"query": "whales"})
        assert r.status_code == 503 and r.json()["error"]["type"] == "ask_on_hold"
        assert r.json()["error"]["message"].startswith("Ask is on hold: the node is measuring an engine; back in about 30 min")
        assert 1700 <= int(r.headers["retry-after"]) <= 1800
        assert c.post("/v1/chat/completions", json={}).status_code == 503
        assert c.post("/ask/query", json={}).status_code == 503
        assert c.get("/ask").status_code == 200, "the page stays up"
        assert c.get("/admin/library", headers={"X-Admin-Token": "sekrit"}).status_code == 200
        ask_hold.clear()
        assert c.post("/api/search", json={"query": "whales"}).status_code != 503 or \
            c.post("/api/search", json={"query": "whales"}).json().get("error", {}).get("type") != "ask_on_hold"


def test_a_hold_past_its_end_is_none():
    hold = {"why": "x", "until": time.time() - 1}
    assert ask_hold.held_request("POST", "/api/search") and not ask_hold.held_request("GET", "/ask")
    assert ask_hold.held_request("POST", "/ask/voice/heard")
    assert not ask_hold.held_request("POST", "/admin/library/x/share")
    monkey = ask_hold._cache
    try:
        ask_hold._cache = (time.monotonic(), hold)
        assert ask_hold.current() is None, "lifted by itself at its end"
    finally:
        ask_hold._cache = monkey


def test_the_cli_sets_and_lifts_it(isolated_config, monkeypatch, capsys):
    from app.surfaces import louise
    monkeypatch.setattr(ask_hold, "CACHE_S", 0.0)
    assert louise.main(["node", "ask-hold", "--minutes", "5", "--why", "gate"]) == 0
    assert ask_hold.current()["why"] == "gate"
    assert louise.main(["node", "ask-hold", "--off"]) == 0
    assert ask_hold.current() is None
    assert louise.main(["node", "ask-hold"]) == 2


def test_a_lift_from_another_process_applies_to_the_next_question(isolated_config, monkeypatch):
    """München, 2026-12-06: the first request after `--off` still got 503 —
    the web's cache held the hold for 2 s. Only "no hold" is cached now."""
    monkeypatch.setattr(ask_hold, "CACHE_S", 3600.0)
    ask_hold._forget()
    ask_hold.set_hold(5, "gate", by="test")
    assert ask_hold.current() is not None
    from contextlib import closing
    from app.store import db, node_state
    with closing(node_state.connect()) as c:          # the CLI's --off, in another process: no _forget here
        db.set_control(c, ask_hold.KEY, "")
    assert ask_hold.current() is None, "the very next question"
