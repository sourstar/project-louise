"""The Library card's aggregates (genesis_imports' SUMs, the issue counts)
are served from the web's cache and refreshed behind (app/web.py `_aggregate`;
München's py-spy, 2026-11-29: warm /admin/library views of 3-12 s among 0.3 s
ones, the genesis aggregate and issues.counts run per collection on every view)."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app import web


@pytest.fixture(autouse=True)
def _empty(monkeypatch):
    monkeypatch.setattr(web, "_agg_cache", {})
    monkeypatch.setattr(web, "_agg_took", {})
    monkeypatch.setattr(web, "_agg_refreshing", {})
    monkeypatch.setattr(web, "_agg_epoch", 0)


def _coll(name="c"):
    return SimpleNamespace(manifest_path=f"/data/collections/{name}/state/manifest.sqlite")


def _settle():
    for _ in range(200):
        if not web._agg_refreshing:
            return
        time.sleep(0.01)
    raise AssertionError("a refresh never ended")


def test_a_second_view_within_the_interval_asks_nothing(monkeypatch):
    calls = []
    q = lambda con: calls.append(con) or {"n": len(calls)}  # noqa: E731
    c = _coll()
    assert web._aggregate(c, "issues", q, "request-con") == {"n": 1}
    assert web._aggregate(c, "issues", q, "request-con") == {"n": 1}
    assert calls == ["request-con"], "counted once, on the first view only"


def test_a_stale_value_is_served_and_refreshed_behind_on_its_own_connection(monkeypatch):
    calls, closed = [], []
    own = SimpleNamespace(close=lambda: closed.append(1))
    monkeypatch.setattr(web.db, "connect", lambda collection: own)
    q = lambda con: calls.append(con) or {"n": len(calls)}  # noqa: E731
    c = _coll()
    web._aggregate(c, "genesis:x", q, "request-con")
    key = f"{c.manifest_path}|genesis:x"
    web._agg_cache[key] = (time.time() - 3600, web._agg_cache[key][1])     # an hour old
    assert web._aggregate(c, "genesis:x", q, "request-con") == {"n": 1}, "the stale value, at once"
    _settle()
    assert calls == ["request-con", own] and closed == [1], "refreshed on a connection of its own"
    assert web._aggregate(c, "genesis:x", q, "request-con") == {"n": 2}


def test_an_action_counts_again_at_the_next_view(monkeypatch):
    calls = []
    q = lambda con: calls.append(con) or {"n": len(calls)}  # noqa: E731
    c = _coll()
    web._aggregate(c, "issues", q, "con")
    web.invalidate_counts(c)
    assert web._aggregate(c, "issues", q, "con") == {"n": 2}
    other = _coll("other")
    web._aggregate(other, "issues", q, "con")
    web.invalidate_counts(c)
    assert f"{other.manifest_path}|issues" in web._agg_cache, "another collection's stays"


def test_the_interval_follows_its_own_time_at_a_tenth(monkeypatch):
    c = _coll()
    key = f"{c.manifest_path}|issues"
    web._agg_cache[key] = (time.time() - 200, {"n": 0})
    web._agg_took[key] = 30.0                                  # 30 s to count: every 300 s at most
    asked = []
    assert web._aggregate(c, "issues", lambda con: asked.append(1) or {"n": 9}, "con") == {"n": 0}
    assert asked == [] and not web._agg_refreshing, "200 s old is fresh for a 30 s count"


def test_the_issue_counts_of_a_card_go_through_the_cache(monkeypatch):
    from app import issues
    calls = []
    monkeypatch.setattr(issues, "counts", lambda con: calls.append(1) or {"x": 1})
    c = _coll()
    assert web._issue_counts("con", c) == {"x": 1} and web._issue_counts("con", c) == {"x": 1}
    assert calls == [1]
    assert web._issue_counts("con") == {"x": 1} and calls == [1, 1], "without its collection: asked as before"
