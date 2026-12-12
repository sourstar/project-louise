"""THE FETCH HOLD AT A PERIOD'S CUTOFF (app/acquire/cutoff_hold.py; operator,
2026-12-12, "B"). The Met and the Louvre replace a record in place, so from
a period's cutoff until that period's snapshot is held their fetch is held:
not started, a running pass ended at its unit, asked again later. This is a
deferral, never a failure, and bounded."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import tomllib

from app import worker
from app.acquire import cutoff_hold, engine
from app.hold import template as tpl
from tests.hold.conftest import PLATFORM, pubmed
from tests.hold.test_backend_engine import _backend_recipe

NY = ZoneInfo("America/New_York")
RECIPE = Path(__file__).resolve().parents[2] / "docs" / "notes" / "met-recipe.toml"


def _met_codex():
    r = tomllib.loads(RECIPE.read_text(encoding="utf-8"))
    r["space"]["encoder"]["engine"] = _backend_recipe()["space"]["encoder"]["engine"]
    r["space"]["tolerance"] = "0.999995"
    return tpl.from_recipe("met", r, platform_image=PLATFORM,
                           calibration=("sha256:" + "1" * 64, "sha256:" + "2" * 64, None))


MET = _met_codex()


def _shard(tmp_path: Path, *ids: str) -> Path:
    d = tmp_path / "shard" / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    for i in ids:
        (d / f"{i}.json").write_text("{}")
    return tmp_path / "shard"


def test_the_met_is_a_subject_and_a_collection_cut_by_update_files_is_not():
    assert MET.origin.cutoff_rule == "record-date" and MET.update.cadence == "monthly"
    assert cutoff_hold.subject(MET)
    assert not cutoff_hold.subject(pubmed()) and not cutoff_hold.subject(None)


def test_within_a_period_whose_snapshot_is_held_the_fetch_runs_until_the_next_cutoff(tmp_path):
    h = cutoff_hold.hold_of(_shard(tmp_path, "2026-11"), MET, now=datetime(2026, 12, 15, 12, tzinfo=NY))
    assert not h.held
    assert h.ends == datetime(2027, 1, 1, tzinfo=NY) - timedelta(seconds=cutoff_hold.MARGIN_S)


def test_at_the_cutoff_the_fetch_is_held_until_the_periods_snapshot_is_made(tmp_path):
    shard = _shard(tmp_path, "2026-11", "2026-11.03")
    at = datetime(2027, 1, 1, 0, 0, 30, tzinfo=NY)
    h = cutoff_hold.hold_of(shard, MET, now=at)
    assert h.held and h.period == "2026-12" and h.cutoff == datetime(2027, 1, 1, tzinfo=NY)
    assert h.ends == h.cutoff + timedelta(seconds=cutoff_hold.HOLD_MAX_S)
    assert "snapshot 2026-12" in h.words("met")
    (shard / "snapshots" / "2026-12.json").write_text("{}")
    assert not cutoff_hold.hold_of(shard, MET, now=at).held, "made: the fetch goes on"


def test_the_hold_begins_its_margin_before_the_cutoff_by_our_clock(tmp_path):
    shard = _shard(tmp_path, "2026-11")
    before = datetime(2027, 1, 1, tzinfo=NY) - timedelta(seconds=cutoff_hold.MARGIN_S + 1)
    assert not cutoff_hold.hold_of(shard, MET, now=before).held
    assert cutoff_hold.hold_of(shard, MET, now=before + timedelta(seconds=2)).held


def test_the_hold_is_bounded_and_a_collection_with_no_snapshot_is_not_held(tmp_path):
    cut = datetime(2027, 1, 1, tzinfo=NY)
    shard = _shard(tmp_path, "2026-11")
    assert cutoff_hold.hold_of(shard, MET, now=cut + timedelta(seconds=cutoff_hold.HOLD_MAX_S - 1)).held
    late = cutoff_hold.hold_of(shard, MET, now=cut + timedelta(seconds=cutoff_hold.HOLD_MAX_S + 1))
    assert not late.held, "a snapshot nothing will make holds nothing"
    assert cutoff_hold.hold_of(_shard(tmp_path / "empty"), MET, now=cut) is None


def test_the_closed_period_follows_the_update_day():
    """`snapshot_id_for` reads the calendar alone; a cadence on day 15 closes
    November's period on 15 December."""
    from dataclasses import replace
    c15 = replace(MET, update=replace(MET.update, day=15))
    assert cutoff_hold.closed_period(c15, datetime(2027, 1, 10, tzinfo=NY)) == "2026-11"
    assert cutoff_hold.closed_period(c15, datetime(2027, 1, 15, tzinfo=NY)) == "2026-12"
    assert cutoff_hold.closed_period(MET, datetime(2027, 1, 1, tzinfo=NY)) == "2026-12"


def test_a_held_fetch_is_a_deferral_to_the_engine_the_cli_and_supervise_pass(monkeypatch):
    held = cutoff_hold.Hold("2026-12", datetime(2027, 1, 1, tzinfo=NY), datetime(2027, 1, 3, tzinfo=NY))
    monkeypatch.setattr(cutoff_hold, "hold", lambda collection, now=None: held)
    ran = []
    monkeypatch.setattr(engine, "_run_applied", lambda *a, **k: ran.append(1))
    monkeypatch.setattr(engine, "_require_license_ack", lambda *a: None)
    with pytest.raises(cutoff_hold.CutoffHold) as e:
        engine.run_acquisition(None, SimpleNamespace(name="met", plugin="met"), None, "full",
                               stop=threading.Event())
    assert ran == [], "nothing listed, nothing asked of the origin"
    assert e.value.period == "2026-12" and e.value.retry_in == cutoff_hold.RETRY_S
    assert isinstance(e.value, engine.ListingDeferred)
    from app.louise import _is_deferral
    assert _is_deferral(e.value), "exit 3: supervise-pass waits, never a defect"


def test_a_pass_running_at_the_cutoff_ends_at_its_unit_and_asks_to_be_started_again(monkeypatch):
    now = time.time()
    ends = datetime.fromtimestamp(now + 0.2, tz=NY)
    monkeypatch.setattr(cutoff_hold, "hold", lambda collection, now=None: cutoff_hold.Hold(None, None, ends))
    seen = []

    def a_pass(con, collection, spec, profile, stop, priority, until):
        seen.append(stop.is_set())
        while not stop.is_set():
            time.sleep(0.01)
        return {**engine._no_counts(), "aborted": 1}
    monkeypatch.setattr(engine, "_run_applied", a_pass)
    monkeypatch.setattr(engine, "_require_license_ack", lambda *a: None)
    caller = threading.Event()
    r = engine.run_acquisition(None, SimpleNamespace(name="met", plugin="met"), None, "full", stop=caller)
    assert seen == [False] and r["restart"] == cutoff_hold.CUTOFF_RESTART

    # a pass the caller stopped is the caller's: no restart asked
    def stopped(con, collection, spec, profile, stop, priority, until):
        caller.set()
        return engine._no_counts()
    monkeypatch.setattr(cutoff_hold, "hold", lambda collection, now=None: cutoff_hold.Hold(
        None, None, datetime.fromtimestamp(time.time() - 1, tz=NY)))
    monkeypatch.setattr(engine, "_run_applied", stopped)
    assert "restart" not in engine.run_acquisition(None, SimpleNamespace(name="met"), None, "full", stop=caller)


def test_stop_at_reads_the_callers_stop_and_the_instant():
    caller = threading.Event()
    s = cutoff_hold.StopAt(caller, time.time() + 60)
    assert not s.is_set() and not s.passed
    caller.set()
    assert s.is_set() and not s.passed
    assert cutoff_hold.StopAt(None, time.time() - 1).is_set()


def test_the_worker_asks_a_held_fetch_again_and_says_why_without_an_error(tmp_path, monkeypatch):
    from tests.acquire.test_worker_wiring import _SPEC, _forget_more, _wired

    def held(*a, **k):
        raise cutoff_hold.CutoffHold("met: the fetch waits for snapshot 2026-12", cutoff_hold.RETRY_S, "2026-12")
    collection, con = _wired(tmp_path, monkeypatch, held)
    try:
        before = time.time()
        worker._acquire_worker(collection, _SPEC, "demo", "startup")
        rows = con.execute("SELECT level, message FROM events WHERE stage = 'acquire' ORDER BY id").fetchall()
        assert rows[-1][0] == "info" and "held — met: the fetch waits for snapshot 2026-12" in rows[-1][1]
        assert not [r for r in rows if r[0] in ("error", "warn")], "a hold is neither a failure nor a refusal"
        assert worker._claim_retries[collection.name] >= before + cutoff_hold.RETRY_S - 1
        assert worker._retry_reason[collection.name] == "snapshot 2026-12"
    finally:
        _forget_more(collection.name)
        worker._retry_reason.pop(collection.name, None)
        con.close()


def test_a_real_collections_hold_reads_its_shard_under_the_root(tmp_path, monkeypatch):
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path))
    from app.hold import collection as col
    shard = col.shard_dir_of(tmp_path / "collections", "met")
    (shard / "snapshots").mkdir(parents=True)
    (shard / "snapshots" / "2026-11.json").write_text("{}")
    c = SimpleNamespace(name="met", codex=MET)
    with pytest.raises(cutoff_hold.CutoffHold):
        cutoff_hold.check(c, now=datetime(2027, 1, 1, 1, tzinfo=NY))
    assert not cutoff_hold.check(c, now=datetime(2026, 12, 20, tzinfo=NY)).held
    assert cutoff_hold.check(SimpleNamespace(name="g", codex=None)) is None
