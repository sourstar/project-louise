"""THE RATE FOUND (app/acquire/aimd.py; Architecture, 2026-11-30): start at
4 a second, +1 every 10 minutes without a refusal, never above the origin's
80, halved on a refusal, kept per endpoint across passes."""
from __future__ import annotations

from dataclasses import replace

from app.store import db
from app.acquire import aimd, engine
from app.acquire.spec import RateLimit, RemoteFile
from app.transfer import pool
from tests.acquire.test_common_engine import FakeInventory, _spec
from tests.acquire.test_engine_transfer import _collection, _manager
from tests.acquire.test_refusal import RefusingUnits, _files


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_additive_increase_multiplicative_decrease_within_the_bounds():
    c = Clock()
    a = aimd.Aimd(start=4.0, maximum=80.0, step=1.0, every_s=600.0, clock=c)
    assert a.current() == 4.0 and a.interval_s() == 0.25
    c.t = 599
    assert a.current() == 4.0
    c.t = 600 * 3
    assert a.current() == 7.0, "one step every 10 minutes without a refusal"
    assert a.refused() == 3.5 and a.refusals == 1
    c.t += 599
    assert a.current() == 3.5, "the increase restarts from the refusal"
    c.t += 1
    c.t += 600 * 1000
    assert a.current() == 80.0, "never above the origin's own limit"
    for _ in range(20):
        a.refused()
    assert a.current() == 0.25, "never below the floor"


def test_the_spec_declares_it_and_the_pool_paces_by_the_found_rate():
    spec = replace(_spec(FakeInventory([])), etiquette=RateLimit(aimd_start_rps=4.0, aimd_max_rps=80.0))
    manager = _manager(workers=1)
    assert pool._min_interval(spec, manager, "https://origin.invalid") == 0.25
    manager.rate_of("https://origin.invalid").refused()
    assert pool._min_interval(spec, manager, "https://origin.invalid") == 0.5
    plain = replace(spec, etiquette=RateLimit(min_interval_s=0.1))
    assert pool._min_interval(plain, manager, "https://other.invalid") == 0.1, "no AIMD: the fixed interval"


def test_a_refusal_halves_the_rate_and_the_node_keeps_it_for_the_next_process(tmp_path):
    units = RefusingUnits()
    spec = replace(_spec(FakeInventory(_files(3)), units),
                   etiquette=RateLimit(max_conns=1, refusal_statuses=(403,), aimd_start_rps=4.0,
                                       aimd_max_rps=80.0))
    _manager(workers=1)
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    engine.run_acquisition(con, collection, spec, "demo")
    assert aimd.load("https://origin.invalid") == 2.0, "halved, and kept by the NODE"
    assert db.get_control(con, "endpoint_rate:https://origin.invalid") is None, "never in a manifest"
    manager = _manager(workers=1)                     # a new process
    assert manager.rate_of("https://origin.invalid", spec).current() == 2.0


def test_two_collections_on_one_endpoint_share_one_rate(tmp_path):
    """The WAF limits the node, one client IP: a refusal the first collection
    meets halves the rate the second starts at (Architecture, #1086)."""
    units = RefusingUnits()
    spec = replace(_spec(FakeInventory(_files(3)), units),
                   etiquette=RateLimit(max_conns=1, refusal_statuses=(403,), aimd_start_rps=8.0,
                                       aimd_max_rps=80.0))
    _manager(workers=1)
    first = _collection(tmp_path / "one", plugin="fake")
    engine.run_acquisition(db.connect(first), first, spec, "demo")
    manager = _manager(workers=1)
    second = _collection(tmp_path / "two", plugin="fake")
    con2 = db.connect(second)
    assert manager.rate_of("https://origin.invalid", spec).current() == 4.0, \
        "the second collection starts at the rate the first was halved to"
    engine.run_acquisition(con2, second, spec, "demo")
    assert aimd.load("https://origin.invalid") == 2.0



def test_no_gain_during_a_cool_down_and_none_over_idle_time():
    """RFC 7661: an idle sender's window does not grow (Architecture, #1086)."""
    c = Clock()
    a = aimd.Aimd(start=4.0, maximum=80.0, step=1.0, every_s=600.0, clock=c)
    a.refused(hold_s=1800)                    # 4 -> 2, cooling 30 minutes
    c.t = 1800
    assert a.current() == 2.0, "nothing earned while nothing was sent"
    c.t = 1800 + 600
    assert a.current() == 3.0, "the increase counts from the cool-down's end"
    c.t += 3600                               # an idle hour between passes, one process
    a.restart()
    assert a.current() == 3.0, "a pass starts where the last one left the rate"


def test_one_episode_halves_the_rate_once(tmp_path):
    """NewReno (RFC 6582): eight requests refused in one episode, one halving."""
    from types import SimpleNamespace
    from app.acquire.spec import TransportError
    spec = replace(_spec(FakeInventory([])),
                   etiquette=RateLimit(refusal_statuses=(403,), aimd_start_rps=4.0, aimd_max_rps=80.0))
    manager = _manager(workers=1)
    key = "https://origin.invalid"
    for i in range(8):
        engine._refused(SimpleNamespace(url=key), RemoteFile(rel_path=f"a/{i}", remote=f"unit:{i}"),
                        spec, manager, key, 403, TransportError("403"))
    ctl = manager.rate_of(key)
    assert ctl.current() == 2.0 and ctl.refusals == 1


def test_met_rate_is_the_measured_one():
    """The Met's API behind Imperva: 0.5 a second ran 2,400 GETs unrefused
    (2026-12-01); 4 a second met a 403 every 600-900 objects."""
    from app.acquire.specs import MET_SPEC
    ctl = aimd.of_spec(MET_SPEC)
    assert ctl is not None and ctl.current() == 0.5 and ctl.interval_s() == 2.0
    ctl.seed(4.0)
    assert ctl.current() == 0.5, "a kept faster rate never exceeds the measured ceiling"
