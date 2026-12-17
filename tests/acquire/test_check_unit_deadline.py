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
