"""A collection's own [fetch] (app/acquire/fetch_settings.py; the operator,
2026-11-30: "Add fetching parameters per source (collection) like num
parallel connections, retry delay, max requests per day")."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.store import db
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
    from app.engines import collections as collections_mod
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


# ---- the rate, the connections and the TRIAL (operator, 2026-12-04: the Met at
# "45 requests per second (30 connections?)"; "After the first refusal report
# and revert to the working logic") ----

def test_the_rate_and_the_trial_are_parsed_and_refused_when_wrong():
    got = fs.parse({"connections": 30, "requests_per_second": 12.5, "trial": True}, "x.toml")
    assert got == fs.FetchSettings(connections=30, requests_per_second=12.5, trial=True)
    assert got.tried() == {"connections": 30, "requests_per_second": 12.5}
    assert fs.FetchSettings(connections=30).tried() == {}, "no trial: nothing tried"
    import tomllib

    from app.engines import collection_file
    written = "\n".join(collection_file._fetch_lines(got))
    assert fs.parse(tomllib.loads(written)["fetch"], "x.toml") == got, "carried through a rewrite"
    for bad, why in [({"requests_per_second": 0}, "above 0"), ({"requests_per_second": "9"}, "above 0"),
                     ({"trial": "yes"}, "true or false"), ({"trial": True, "retry_delay_s": 5}, "states neither")]:
        with pytest.raises(ValueError, match=why):
            fs.parse(bad, "x.toml")


def test_the_rate_pins_the_aimd_under_the_origins_own_and_connections_stand_for_per_endpoint():
    working = RateLimit(max_conns=80, origin_max_rps=80.0, aimd_start_rps=0.5, aimd_max_rps=0.5)
    spec = replace(_spec(FakeInventory([])), etiquette=working)
    eff = fs.effective_spec(spec, fs.FetchSettings(connections=30, requests_per_second=12.5, trial=True))
    assert (eff.etiquette.aimd_start_rps, eff.etiquette.aimd_max_rps) == (12.5, 12.5)
    assert eff.etiquette.connections == 30 and eff.etiquette.before_trial == working
    assert fs.effective_spec(spec, fs.FetchSettings(requests_per_second=500)).etiquette.aimd_max_rps == 80.0, \
        "never above the origin's own stated rate"
    assert fs.effective_spec(spec, fs.FetchSettings(requests_per_second=2)).etiquette.before_trial is None
    manager = _manager(per_endpoint=4)
    assert manager.endpoint_slots(None, spec) == 4, "without the file's: the node's per_endpoint"
    assert manager.endpoint_slots(None, eff) == 30, "the file's in its place"
    capped = replace(eff, etiquette=replace(eff.etiquette, max_conns=8))
    assert manager.endpoint_slots(None, capped) == 8, "never above the origin's"


def test_the_met_stays_at_its_working_logic_without_a_file_that_says_otherwise():
    from app.acquire.specs import MET_SPEC
    manager = _manager(per_endpoint=4)
    assert manager.endpoint_slots(MET_SPEC.endpoints[0], MET_SPEC) == 4
    assert MET_SPEC.etiquette.origin_max_rps == 80.0


class _Landing(FakeUnits):
    pass


def test_a_trial_runs_at_its_pin_whatever_rate_the_node_kept_under_another(tmp_path):
    from app.acquire import aimd
    key = "https://origin.invalid"
    working = RateLimit(max_conns=80, refusal_statuses=(403,), aimd_start_rps=0.5, aimd_max_rps=0.5,
                        aimd_min_rps=0.5)
    spec = replace(_spec(FakeInventory(_files(2)), _Landing()), etiquette=working)
    manager = _manager(workers=1)
    aimd.save(key, aimd.Aimd(start=0.5, maximum=0.5, minimum=0.5))
    assert aimd.load(key, 0.5) == 0.5 and aimd.load(key, 12.5) is None, "kept under 0.5: not 12.5's"
    collection = replace(_collection(tmp_path, plugin="fake"),
                         fetch=fs.FetchSettings(connections=3, requests_per_second=12.5, trial=True))
    con = db.connect(collection)
    engine.run_acquisition(con, collection, spec, "demo")
    assert manager.rate_of(key).current() == 12.5
    assert fs.trial_state(collection)["tried"] == {"connections": 3, "requests_per_second": 12.5}
    assert not fs.trial_state(collection).get("ended")


def test_the_first_refusal_ends_the_trial_reverts_at_once_and_says_so(tmp_path, capsys):
    from tests.acquire.test_refusal import RefusingUnits
    key = "https://origin.invalid"
    working = RateLimit(max_conns=80, refusal_statuses=(403,), refusal_cool_s=1800.0,
                        aimd_start_rps=0.5, aimd_max_rps=0.5, aimd_min_rps=0.5)
    spec = replace(_spec(FakeInventory(_files(3)), RefusingUnits()), etiquette=working)
    manager = _manager(workers=1)
    collection = replace(_collection(tmp_path, plugin="fake"),
                         fetch=fs.FetchSettings(connections=3, requests_per_second=12.5, trial=True))
    con = db.connect(collection)
    engine.run_acquisition(con, collection, spec, "demo")
    assert manager.rate_of(key).current() == 0.5, "the endpoint back on the working rate at once"
    state = fs.trial_state(collection)
    assert state["ended"] and state["status"] == 403 and state["endpoint"] == key and state["reported"]
    err = capsys.readouterr().err
    assert err.count("FETCH TRIAL ENDED") == 1 and "reverted to the working logic" in err
    after = fs.applied(collection)
    assert after.connections is None and after.requests_per_second is None and not after.trial
    eff = fs.effective_spec(spec, after)
    assert eff.etiquette.before_trial is None and eff.etiquette.aimd_max_rps == 0.5
    assert _manager(per_endpoint=4).endpoint_slots(None, eff) == 4, "the node's connections again"
    rows = con.execute("SELECT COUNT(*) FROM fetch_files WHERE error IS NOT NULL").fetchone()[0]
    assert rows == 0, "deferred, never an error"
    from app.hold import effective_config
    shown = effective_config._fetch(collection)
    assert shown["value"] == {} and shown["stated"]["requests_per_second"] == 12.5
    assert "trial ended: refused (403)" in shown["note"], "hold config show says it"
    other = replace(collection, fetch=fs.FetchSettings(connections=3, requests_per_second=8, trial=True))
    assert fs.applied(other).requests_per_second == 8, "other values: another trial"


class _FirstRefused(FakeUnits):
    """The first unit asked is refused (403); every other lands."""

    def __init__(self):
        super().__init__()
        self.asked = 0

    def fetch(self, endpoint, remote, dest):
        from app.acquire.spec import TransportError
        self.asked += 1
        if self.asked == 1:
            raise TransportError("https://origin.invalid/x: HTTPStatusError: Client error "
                                 "'403 Forbidden' for url 'https://origin.invalid/x'")
        return super().fetch(endpoint, remote, dest)


def test_a_trials_first_refusal_ends_its_pass_at_the_unit_and_asks_another(tmp_path, capsys):
    """The rate alone came back at a trial's end, the pass keeping its
    connections and workers for the rest of it (the Met's: 458k units). The
    pass ends at its unit; the next applies the working logic whole."""
    working = RateLimit(max_conns=80, refusal_statuses=(403,), refusal_cool_s=0.0, aimd_start_rps=20.0,
                        aimd_max_rps=20.0, aimd_min_rps=20.0)   # no cool-down: only the trial stops it
    _manager(workers=1)
    plain = replace(_collection(tmp_path, plugin="fake"), fetch=fs.FetchSettings(requests_per_second=12.5))
    units = _FirstRefused()
    out = engine.run_acquisition(db.connect(plain), plain, replace(_spec(FakeInventory(_files(4)), units),
                                                                   etiquette=working), "demo")
    assert len(units.fetched) == 3 and "restart" not in out, "no trial: the pass goes on after a refusal"

    tried = replace(_collection(tmp_path / "t", plugin="fake"),
                    fetch=fs.FetchSettings(connections=3, requests_per_second=12.5, trial=True))
    units = _FirstRefused()
    spec = replace(_spec(FakeInventory(_files(4)), units), etiquette=working)
    out = engine.run_acquisition(db.connect(tried), tried, spec, "demo")
    assert units.asked == 1 and units.fetched == [], "the pass ended at its unit"
    assert out["restart"] == engine.TRIAL_ENDED_RESTART and engine._trial_passes == {}
    assert "this pass ends at its unit, the next one on the node's connections" in capsys.readouterr().err
    units2 = _FirstRefused()
    units2.asked = 1                                            # the origin answers again
    again = engine.run_acquisition(db.connect(tried), tried, replace(spec, unit_fetcher=units2), "demo")
    assert "restart" not in again and len(units2.fetched) == 4, "the next pass: no trial, no restart"
