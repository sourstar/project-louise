"""A unit's deadline on records-vs-origin's re-fetch (architecture,
2026-12-17): every retry and every body loop under it stops at it, and the
unit reads unreachable with its reason. Acquisition binds none."""
from __future__ import annotations

import pytest

from app.acquire import backoff, cellar
from app.acquire.spec import TransportError


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_retries_stop_at_the_deadline_and_a_wait_never_passes_it(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(backoff.time, "monotonic", clock)
    slept = []

    def sleep(s):
        slept.append(s)
        clock.t += s
    tries = 0
    with backoff.deadline(30, "the re-fetch of u"):
        r = backoff.Retry("the tree of u", backoff.Policy(attempts=10), sleep=sleep, inline_wait_s=10_000,
                          clock=clock)
        with pytest.raises(backoff.DeadlinePassed, match="its bound of 30 s passed"):
            for _ in r:
                tries += 1
                clock.t += 8                # each try runs to its own bound
                r.episode("ReadTimeout")
    assert tries < 10 and clock.t <= 30 + 8, (tries, clock.t)
    assert all(s <= 30 for s in slept)


def test_no_deadline_bound_changes_nothing():
    assert backoff.deadline_left() is None
    backoff.check_deadline()                # acquisition binds none: never raises


def test_a_trickling_body_stops_at_the_deadline(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(backoff.time, "monotonic", clock)

    class Resp:
        status_code = 200
        headers = {}
        request = None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self, n):
            while True:
                clock.t += 4                # a byte every 4 s: never trips httpx's 5 s per read
                yield b"x"

    class Client:
        def stream(self, *a, **k):
            return Resp()
    with backoff.deadline(120, "the re-fetch of u"):
        with pytest.raises(TransportError, match="its bound of 120 s passed"):
            cellar._get(Client(), "https://cellar.test/u", {}, "the tree of u", charge=lambda n: None)
    assert clock.t <= 124


def test_the_unit_origin_reads_a_passed_deadline_as_unreachable(monkeypatch):
    from app.acquire import unit_origin
    from app.hold.check import OriginAway

    class Fetcher:
        def refetch(self, spec, rel, base, parser=None):
            raise backoff.DeadlinePassed("connection timed out: the re-fetch of u: its bound of 120 s passed")
    spec = type("S", (), {"unit_fetcher": Fetcher(), "source_id": "eurlex"})()
    uo = unit_origin.UnitOrigin(spec, 6)
    with pytest.raises(OriginAway, match="bound of 120 s"):
        uo.materialise("lang=it/2004/32004R0001/tree.json")
    assert uo.weigh("lang=it/2004/32004R0001/tree.json") is None
    assert uo.unreachable and "bound of 120 s" in uo.unreachable[0]
    uo.close()


def test_cellar_s_own_refetch_keeps_the_deadline_and_its_reason(monkeypatch):
    """Review of be1d2cad, B1: refetch read every TransportError as "this
    endpoint did not serve it" and went on to the next, so a passed deadline
    came out as FileNotFoundError("no endpoint served it"), its reason lost."""
    from app.acquire import unit_origin
    from app.acquire.specs import ACQUIRE_REGISTRY
    from app.hold.check import OriginAway
    asked = []

    def fetch(url, celex, lang, out, **kw):
        asked.append(url)
        backoff.check_deadline()
        raise AssertionError("the deadline had passed")
    monkeypatch.setattr(cellar, "fetch_unit_from_tree", fetch)
    monkeypatch.setattr(unit_origin, "UNIT_DEADLINE_S", 0.0)
    spec = next(s for s in ACQUIRE_REGISTRY.values() if s.unit_fetcher is not None
                and isinstance(s.unit_fetcher, cellar.CellarUnits))
    uo = unit_origin.UnitOrigin(spec, 6)
    try:
        with pytest.raises(OriginAway, match="its bound of 0 s passed"):
            uo.materialise("lang=it/2004/32004R0001")
        assert len(asked) == 1, "a passed deadline is not handed to the next endpoint"
        assert uo.weigh("lang=it/2004/32004R0001") is None
        assert uo.unreachable and "bound of 0 s" in uo.unreachable[0]
    finally:
        uo.close()


def test_each_retry_prints_one_line_with_the_time_left(monkeypatch, capsys):
    """Review of be1d2cad, B2: nothing configures `logging`, so an INFO
    record went nowhere; the line is printed, as every line of the app is."""
    clock = Clock()
    monkeypatch.setattr(backoff.time, "monotonic", clock)
    with backoff.deadline(120, "the re-fetch of lang=it/2004/32004R0001"):
        r = backoff.Retry("the tree of 32004R0001 (it)", backoff.Policy(attempts=2),
                          sleep=lambda s: None, clock=clock, draw=lambda a, b: 5.0)
        for _ in r:
            clock.t += 10
            r.episode("ReadTimeout: timed out")
    lines = [l for l in capsys.readouterr().out.splitlines() if "[backoff" in l]
    assert len(lines) == 2, lines
    assert "retry 1/2 of the tree of 32004R0001 (it)" in lines[0]
    assert "s left of the re-fetch of lang=it/2004/32004R0001" in lines[0]
    assert lines[0].endswith(": ReadTimeout: timed out")


def test_a_read_without_its_own_bound_is_capped_by_the_deadline(monkeypatch):
    """Review of be1d2cad, N2: a read the client bounds at TIMEOUT_S (120 s)
    takes the time left instead."""
    clock = Clock()
    monkeypatch.setattr(backoff.time, "monotonic", clock)
    seen = []

    class Resp:
        status_code = 200
        headers = {}
        request = None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self, n):
            yield b"ok"

    class Client:
        def stream(self, *a, **k):
            seen.append(k.get("timeout"))
            return Resp()
    with backoff.deadline(30, "the re-fetch of u"):
        clock.t += 20
        cellar._get(Client(), "https://cellar.test/u", {}, "an item of u", charge=lambda n: None)
        cellar._get(Client(), "https://cellar.test/u", {}, "an item of u", charge=lambda n: None, bound_s=5.0)
    cellar._get(Client(), "https://cellar.test/u", {}, "an item of u", charge=lambda n: None)
    assert seen[0].read == pytest.approx(10.0)
    assert seen[1].read == pytest.approx(5.0)
    assert seen[2] is None, "no deadline bound: the client's own timeout, unchanged"
