"""app/parallel.py `reserve` and the prefetch's admission (2026-12-03, the
third worker hold, 10:41Z): at the resume the admission granted eleven parse
parts at ~6 GiB held — right by its rule — then the wikidata pack pass's
eleven children (4.04 GiB) and the preparations the prefetch sent, which no
admission saw and no hold listed, took the rest of the 24 GiB cap.

What runs beside `compute`'s parts now asks the same budget (`reserve`), and
a preparation is admitted, listed in flight and given back like a part."""
import threading
import time
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from app import parallel, scheduled_checks

GB = 2 ** 30
UNDECLARED = parallel.UNDECLARED_PART_PEAK_BYTES


def _cgroup(monkeypatch, used: int, limit: int = 24 * GB) -> None:
    """The worker's cgroup as the admission reads it: `used` of `limit`."""
    monkeypatch.setattr(scheduled_checks, "cgroup_memory", lambda cgroup=None: (limit, used))
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)


@pytest.fixture(autouse=True)
def nothing_reserved():
    assert parallel.reserved() == 0, "a test starts with nothing reserved"
    parallel.forget_prefetched()
    yield
    parallel.forget_prefetched()
    assert parallel.reserved() == 0, "every reservation is given back"
    assert parallel.in_flight() == [], "every part entered has left"


def test_a_reservation_within_the_room_is_granted_and_given_back_once(monkeypatch):
    _cgroup(monkeypatch, used=6 * GB)
    give = parallel.reserve(4 * GB)
    assert give is not None and parallel.reserved() == 4 * GB
    give()
    give()                                                # one-shot: a second call gives nothing
    assert parallel.reserved() == 0


def test_a_reservation_past_the_measured_room_is_refused_at_once(monkeypatch):
    # 24 GiB x 0.85 = 20.4: 6 held + 12.1 reserved (eleven parts at 1.1)
    # leaves 2.3, and the pack's 4 GiB of children do not fit beside them
    _cgroup(monkeypatch, used=6 * GB)
    parts = parallel.reserve(int(12.1 * GB))
    assert parts is not None
    t0 = time.monotonic()
    assert parallel.reserve(4 * GB) is None
    assert time.monotonic() - t0 < 1.0, "no wait asked: none taken"
    assert parallel.reserved() == int(12.1 * GB), "a refusal reserves nothing"
    parts()


def test_a_reservation_that_waits_is_granted_when_room_is_given_back(monkeypatch):
    _cgroup(monkeypatch, used=10 * GB)
    first = parallel.reserve(8 * GB)
    assert first is not None
    got: list = []
    t = threading.Thread(target=lambda: got.append(parallel.reserve(4 * GB, wait_s=10.0)))
    t.start()
    time.sleep(0.1)
    assert not got, "10 + 8 + 4 is past 20.4: it waits"
    first()
    t.join(10)
    assert got and got[0] is not None and parallel.reserved() == 4 * GB
    got[0]()


def test_a_wait_for_room_is_bounded(monkeypatch):
    _cgroup(monkeypatch, used=20 * GB)
    t0 = time.monotonic()
    assert parallel.reserve(1 * GB, wait_s=0.2) is None
    assert 0.15 <= time.monotonic() - t0 < 5.0


def test_nothing_asked_reserves_nothing(monkeypatch):
    _cgroup(monkeypatch, used=24 * GB)
    give = parallel.reserve(0)
    assert give is not None and parallel.reserved() == 0
    give()


def test_with_no_limit_to_read_a_reservation_is_granted(monkeypatch):
    monkeypatch.setattr(scheduled_checks, "cgroup_memory", lambda cgroup=None: None)
    give = parallel.reserve(30 * GB)
    assert give is not None
    give()


# -- the prefetch -------------------------------------------------------------------------------

class _Pool:
    """The parse pool's stand-in: what was submitted, never run — the test
    answers each future itself."""

    def __init__(self, fail: bool = False):
        self.sent: list[tuple] = []
        self.futures: list[Future] = []
        self.fail = fail

    def submit(self, fn, *args):
        if self.fail:
            raise RuntimeError("the pool is broken")
        f: Future = Future()
        self.sent.append((fn, *args))
        self.futures.append(f)
        return f


class _Plugin:
    def prepare(self, row):                     # pragma: no cover — never run here
        raise AssertionError

    def prepare_key(self, row):
        return row["path"]


def _pubmed(monkeypatch, pool: _Pool):
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "prefetch_allowed", lambda: True)
    plugin = _Plugin()
    return SimpleNamespace(name="pubmed", plugin_instance=lambda: plugin)


ROWS = [{"uid": "p:1", "path": "/c/a.xml.gz", "size": 35_000_000},
        {"uid": "p:2", "path": "/c/a.xml.gz", "size": 35_000_000},
        {"uid": "p:3", "path": "/c/b.xml.gz", "size": 35_000_000}]


def test_a_preparation_is_reserved_listed_in_flight_and_given_back(monkeypatch):
    pool = _Pool()
    c = _pubmed(monkeypatch, pool)
    _cgroup(monkeypatch, used=6 * GB)
    assert parallel.prefetch(c, ROWS) == ["/c/a.xml.gz", "/c/b.xml.gz"], "once per container"
    assert [s[:2] for s in pool.sent] == [(parallel._compute_heavy, "prepare")] * 2, \
        "a preparation gives back its heap, as every part"
    assert parallel.reserved() == 2 * UNDECLARED
    flying = parallel.in_flight()
    assert [(p["collection"], p["kind"], p["estimated_peak"]) for p in flying] == \
        [("pubmed", "prepare", UNDECLARED)] * 2, "the hold of a kill names it"
    pool.futures[0].set_result([(True, None)])
    assert parallel.reserved() == UNDECLARED and len(parallel.in_flight()) == 1
    pool.futures[1].set_exception(RuntimeError("a failed preparation"))
    assert parallel.reserved() == 0 and parallel.in_flight() == []


def test_a_preparation_with_no_room_is_not_sent_and_is_asked_again_later(monkeypatch):
    pool = _Pool()
    c = _pubmed(monkeypatch, pool)
    _cgroup(monkeypatch, used=20 * GB)                   # 20 + 1.1 is past 20.4
    t0 = time.monotonic()
    assert parallel.prefetch(c, ROWS) == []
    assert time.monotonic() - t0 < 1.0, "a prefetch never waits"
    assert pool.sent == [] and parallel.reserved() == 0 and parallel.in_flight() == []
    _cgroup(monkeypatch, used=6 * GB)
    assert parallel.prefetch(c, ROWS) == ["/c/a.xml.gz", "/c/b.xml.gz"], "not remembered as sent"
    for f in pool.futures:
        f.set_result([])


def test_a_preparation_the_pool_refuses_gives_its_reservation_back(monkeypatch):
    pool = _Pool(fail=True)
    c = _pubmed(monkeypatch, pool)
    _cgroup(monkeypatch, used=6 * GB)
    assert parallel.prefetch(c, ROWS) == []
    assert parallel.reserved() == 0 and parallel.in_flight() == []
    pool.fail = False
    assert len(parallel.prefetch(c, ROWS)) == 2, "not remembered as sent"
    for f in pool.futures:
        f.set_result([])
