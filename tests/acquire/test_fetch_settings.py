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


def test_connections_only_tighten_the_origins_terms_and_the_retry_delay_is_the_backoff_base():
    spec = replace(_spec(FakeInventory([])), etiquette=RateLimit(max_conns=4))
    spec = replace(spec, endpoints=tuple(replace(e, max_conns=4) for e in spec.endpoints))
    tight = fs.effective_spec(spec, fs.FetchSettings(connections=2, retry_delay_s=90))
    assert tight.etiquette.max_conns == 2 and all(e.max_conns == 2 for e in tight.endpoints)
    assert tight.etiquette.backoff_base_s == 90.0
    loose = fs.effective_spec(spec, fs.FetchSettings(connections=16))
    assert loose.etiquette.max_conns == 4 and all(e.max_conns == 4 for e in loose.endpoints), \
        "never above the origin's own"
    assert fs.effective_spec(spec, None) is spec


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
