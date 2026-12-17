"""records-vs-origin weighs its origin's units AHEAD, in threads (2026-12-17:
the live-Cellar check of eurlex5-nemo-1024 weighed 1,820 units one by one,
6.7 s each, 3 h 22 min). The units' answers come in any order; every
decision of the bound is still taken in the seeded order, so the units
taken and the bound's record are the ones a one-by-one weighing gives."""
from __future__ import annotations

import contextvars
import random
import threading
import time
from types import SimpleNamespace

from app.hold import check as chk

SEED = b"\x05" * 32


class Origin:
    """An origin whose units answer after a delay of their own: `sizes` is
    unit -> bytes, None for a unit the origin does not list, "away" for one
    whose re-fetch ran out its bound."""

    def __init__(self, sizes: dict, threads: int, delay=lambda u: 0.0):
        self.sizes, self.weigh_threads, self.delay = sizes, threads, delay
        self.unreachable: list[str] = []
        self.away_of: dict[str, str] = {}
        self.asked: list[str] = []
        self.in_flight = self.most = 0
        self._lock = threading.Lock()

    def weigh(self, u):
        with self._lock:
            self.asked.append(u)
            self.in_flight += 1
            self.most = max(self.most, self.in_flight)
        try:
            time.sleep(self.delay(u))
            got = self.sizes[u]
            if got == "away":
                with self._lock:
                    self.unreachable.append(f"the re-fetch of {u}: its bound of 120 s passed")
                    self.away_of[u] = self.unreachable[-1]
                return None
            return got
        finally:
            with self._lock:
                self.in_flight -= 1


def _taken(origin, bound=256 << 20, shared_of=None):
    ctx = SimpleNamespace(origin_unit=lambda loc: (loc, None), origin_bytes=bound,
                          seed=SEED, weigh_unit=origin.weigh)
    passed: set = set()
    keep, record = chk._origin_units_taken(ctx, dict.fromkeys(origin.sizes), shared_of, passed)
    return keep, record, passed


def test_weighing_ahead_takes_the_units_and_says_the_record_one_by_one_gives():
    rng = random.Random(7)
    for trial in range(6):
        sizes = {f"u{i}": rng.choice([None, "away", *([rng.randrange(1, 60 << 20)] * 6)])
                 for i in range(120)}
        shared = {u: [(f"p{rng.randrange(4)}", 10 << 20)] for u in sizes if rng.random() < 0.3}
        delays = {u: rng.random() * 0.004 for u in sizes}
        one = _taken(Origin(sizes, 1), shared_of=shared)
        ahead = _taken(Origin(sizes, 4, delays.get), shared_of=shared)
        assert ahead == one, trial


def test_units_are_weighed_at_once_up_to_the_origin_s_threads():
    sizes = {f"u{i}": 1 << 20 for i in range(40)}
    one, ahead = Origin(sizes, 1, lambda u: 0.02), Origin(sizes, 4, lambda u: 0.02)
    t0 = time.monotonic()
    _taken(one)
    t_one = time.monotonic() - t0
    t0 = time.monotonic()
    keep, _, _ = _taken(ahead)
    t_ahead = time.monotonic() - t0
    assert len(keep) == 40
    assert one.most == 1 and ahead.most == 4
    assert t_ahead < t_one / 2, (t_ahead, t_one)


def test_a_unit_unlisted_is_not_counted_away_when_another_unit_s_away_lands_first():
    """Counting by the list's length read a unit away when ANY unit had gone
    away since: weighed at once, the fast away units land before the slow
    unlisted one is decided. `away_of` says it per unit."""
    order = list(chk.cx.sample(SEED, 20, iter(sorted(f"u{i:02}" for i in range(20)))))
    sizes = {u: 1 << 20 for u in order}
    sizes[order[0]] = None                 # unlisted, slow
    sizes[order[1]] = "away"               # away, fast
    sizes[order[2]] = "away"
    origin = Origin(sizes, 4, lambda u: 0.05 if u == order[0] else 0.0)
    keep, record, _ = _taken(origin)
    assert record["origin_units_unlisted"] == 1
    assert record["origin_units_unreachable"] == 2
    assert keep == set(order[3:])


def test_away_stop_ends_the_take_and_no_unit_past_it_is_decided():
    sizes = {f"u{i}": "away" for i in range(50)}
    origin = Origin(sizes, 4)
    keep, record, _ = _taken(origin)
    assert keep == set() and record["origin_units_unreachable"] == chk.AWAY_STOP
    # those weighed ahead of the stop are fetched (at most the threads and
    # the one queued), never counted
    assert chk.AWAY_STOP <= len(origin.asked) <= chk.AWAY_STOP + 4 + 1


def test_the_bound_stops_the_weighing_within_the_threads_ahead():
    sizes = {f"u{i}": 100 << 20 for i in range(50)}
    origin = Origin(sizes, 4, lambda u: 0.005)
    keep, record, _ = _taken(origin)
    assert len(keep) == 2 and record["origin_bytes"] == 200 << 20
    assert 3 <= len(origin.asked) <= 3 + 4 + 1, origin.asked


def test_the_weighing_threads_carry_the_caller_s_context():
    """The transfer handle and the budget are bound in the caller's context;
    a weigh in a thread charges the same budget (contextvars.copy_context)."""
    var: contextvars.ContextVar[str] = contextvars.ContextVar("handle", default="none")
    seen = []

    class Carrying(Origin):
        def weigh(self, u):
            seen.append(var.get())
            return super().weigh(u)
    token = var.set("the check's")
    try:
        _taken(Carrying({f"u{i}": 1 for i in range(12)}, 4))
    finally:
        var.reset(token)
    assert seen and set(seen) == {"the check's"}


def test_an_origin_with_no_away_of_is_weighed_one_by_one():
    """Without `away_of` an away unit is attributed by the list's length,
    which only holds one by one: such an origin is never weighed ahead."""

    class Old(Origin):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            del self.away_of

        def weigh(self, u):
            with self._lock:
                self.asked.append(u)
                self.in_flight += 1
                self.most = max(self.most, self.in_flight)
            time.sleep(0.002)
            with self._lock:
                self.in_flight -= 1
            return 1
    old = Old({f"u{i}": 1 for i in range(10)}, 4)
    _taken(old)
    assert old.most == 1
