"""A collection's own [fetch] (app/acquire/fetch_settings.py; the operator,
2026-11-30: "Add fetching parameters per source (collection) like num
parallel connections, retry delay, max requests per day")."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app import db
from app.acquire import engine, fetch_settings as fs
from app.acquire.spec import RateLimit, RemoteFile
from tests.acquire.test_common_engine import FakeInventory, FakeUnits, _spec
from tests.acquire.test_engine_transfer import _collection, _manager


def test_the_table_is_parsed_and_refused_when_wrong():
    got = fs.parse({"connections": 2, "retry_delay_s": 60, "max_requests_per_day": 1000}, "x.toml")
    assert got == fs.FetchSettings(2, 60.0, 1000)
    assert fs.parse(None, "x.toml") is None
    for bad, why in [({"conections": 2}, "has no conections"), ({"connections": 0}, "at least 1"),
                     ({"connections": True}, "at least 1"), ({"retry_delay_s": -1}, "above 0"),
                     ({"max_requests_per_day": 2.5}, "whole number"), ("x", "is a table")]:
        with pytest.raises(ValueError, match=why):
            fs.parse(bad, "x.toml")


def test_the_retry_delay_is_the_backoff_base_and_the_origins_limits_stay_the_origins():
    spec = replace(_spec(FakeInventory([])), etiquette=RateLimit(max_conns=4))
    eff = fs.effective_spec(spec, fs.FetchSettings(connections=2, retry_delay_s=90))
    assert eff.etiquette.backoff_base_s == 90.0
    assert eff.etiquette.max_conns == 4 and eff.endpoints == spec.endpoints, \
        "the endpoint's semaphore stays the origin's; the collection's is its own"
    assert fs.effective_spec(spec, None) is spec


class _Peak:
    def __init__(self):
        import threading
        self.now = self.peak = 0
        self.lock = threading.Lock()

    def __enter__(self):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)

    def __exit__(self, *a):
        with self.lock:
            self.now -= 1


def test_two_collections_on_one_endpoint_each_keep_their_bound_and_together_the_origins(tmp_path):
    """Architecture, reviewing #1087: collections at 2 and 4 on one endpoint
    whose own limit is 4 — the first never more than 2, together never 4+."""
    import threading
    import time as _t
    from app.acquire import engine as eng
    manager = _manager(workers=8)
    ranked = [("https://origin.invalid", None)]
    origin = manager.endpoint_semaphore("https://origin.invalid", 4)
    a = replace(_collection(tmp_path / "a", plugin="fake"), fetch=fs.FetchSettings(connections=2))
    b = replace(_collection(tmp_path / "b", plugin="fake"), fetch=fs.FetchSettings(connections=4))
    peak_a, peak_all = _Peak(), _Peak()

    def one(c, peak):
        own = eng._own_connections(c, ranked, None)
        origin.acquire()
        try:
            with peak_all, (peak if peak is not None else _Peak()):
                _t.sleep(0.02)
        finally:
            origin.release()
            own.release()
    threads = [threading.Thread(target=one, args=(a, peak_a)) for _ in range(10)] + \
              [threading.Thread(target=one, args=(b, None)) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak_a.peak <= 2 and peak_all.peak <= 4


def _files(n):
    return [RemoteFile(rel_path=f"a/{i}/mark.xml", remote=f"unit:{i}", mtime=1) for i in range(n)]


def test_the_daily_cap_takes_whats_left_and_the_rest_waits_for_tomorrow(tmp_path):
    units = FakeUnits()
    spec = _spec(FakeInventory(_files(5)), units)
    _manager(workers=1)
    collection = replace(_collection(tmp_path, plugin="fake"), fetch=fs.FetchSettings(max_requests_per_day=3))
    con = db.connect(collection)
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert out["fetched"] == 3 and len(units.fetched) == 3
    assert fs.used_today(con) == 3
    logged = [r["message"] for r in con.execute("SELECT message FROM events")]
    assert any("wait for tomorrow" in m for m in logged)
    again = engine.run_acquisition(con, collection, spec, "demo")
    assert again["fetched"] == 0 and len(units.fetched) == 3, "today's requests are spent"
    rows = con.execute("SELECT COUNT(*) FROM fetch_files WHERE error IS NOT NULL").fetchone()[0]
    assert rows == 0, "nothing written as an error: they wait"


def test_the_count_is_per_utc_day(tmp_path):
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    day1 = 1_764_460_800.0                       # 2025-11-30T00:00:00Z
    fs.add_today(con, 7, now=day1)
    assert fs.used_today(con, now=day1 + 3600) == 7
    assert fs.used_today(con, now=day1 + 86_400) == 0, "a new day starts at zero"


def test_the_collection_file_carries_its_fetch_table():
    from app import collections as collections_mod
    assert "fetch" in {f.name for f in __import__("dataclasses").fields(collections_mod.Collection)}
    assert collections_mod._fetch_settings({"connections": 1}, "c.toml") == fs.FetchSettings(connections=1)


def test_a_pass_cut_after_k_files_has_reserved_its_plan_and_the_next_plan_sees_it(tmp_path):
    """Architecture, reviewing #1087: the cap is reserved BEFORE the pass, so a
    pass cut by SIGTERM, an OOM or an exception never under-counts."""
    class CutAfter(FakeUnits):
        def fetch(self, endpoint, remote, dest):
            if len(self.fetched) == 2:
                raise KeyboardInterrupt("the pass is cut")
            return super().fetch(endpoint, remote, dest)
    units = CutAfter()
    spec = _spec(FakeInventory(_files(5)), units)
    _manager(workers=1)
    collection = replace(_collection(tmp_path, plugin="fake"), fetch=fs.FetchSettings(max_requests_per_day=4))
    con = db.connect(collection)
    with pytest.raises(BaseException):
        engine.run_acquisition(con, collection, spec, "demo")
    assert len(units.fetched) == 2
    assert fs.used_today(con) == 4, "the plan was reserved before the pass: the cut pass over-counts, safely"


def test_what_a_whole_pass_did_not_start_is_given_back(tmp_path):
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    kept, spent = fs.reserve(con, [1, 2, 3, 4], lambda it: 1, cap=3)
    assert kept == [1, 2, 3] and spent == 3 and fs.used_today(con) == 3
    assert fs.give_back(con, 2) == 1 and fs.give_back(con, 9) == 0, "never below zero"
