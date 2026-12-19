"""app/engines/parallel.py `reserve` and the prefetch's admission (2026-12-03, the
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

from app.engines import parallel
from app.node import scheduled_checks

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
    assert [r["who"] for r in parallel.reservations()] == ["a preparation of pubmed"] * 2, \
        "its reservation says whose it is"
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


# -- beside the pool: its idle children's keep (2026-12-07, the pack at 19 M) --------------------

class _Child:
    def __init__(self, pid: int):
        self.pid = pid


class _KeepingPool:
    """The shared pool's stand-in: fifteen children, each keeping 0.85 GiB."""

    def __init__(self, n: int = 15):
        self._processes = {i: _Child(10_000 + i) for i in range(n)}


def _node(monkeypatch, *, main: float = 7.2, each: float = 0.85, n: int = 15) -> dict:
    """München's 10:23Z reading, rounded: the working set is the main
    process (6.31 GiB, and what else ran beside it) plus what the pool's
    children keep, until the pool is stopped."""
    state = {"pool": _KeepingPool(n), "stopped": []}
    monkeypatch.setattr(parallel, "_pool", state["pool"])
    monkeypatch.setattr(parallel, "_pool_size", n)
    monkeypatch.setattr(parallel, "_anon_of", lambda pid: int(each * GB))
    monkeypatch.setattr(parallel, "discard", lambda ex, *a, **k: state["stopped"].append(ex))
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    monkeypatch.setattr(scheduled_checks, "cgroup_memory", lambda cgroup=None: (
        24 * GB, int(main * GB) + (0 if state["stopped"] else n * int(each * GB))))
    parallel.forget_users()
    return state


def test_a_pass_beside_the_pool_has_its_idle_childrens_keep_given_back(monkeypatch, capsys):
    # München's reading: 6.31 GiB main + 15 children at 0.85 + 0.8 reserved
    # + the child's 1.1 is past 24 x 0.85 = 20.4: no room, lap after lap
    state = _node(monkeypatch, main=6.31)
    other = parallel.reserve(int(0.8 * GB))
    assert other is not None
    try:
        child = int(1.1 * GB)
        assert parallel.room_short(child) > 0
        kept = 15 * int(0.85 * GB) / GB
        assert f"the parse pool's 15 children keep {kept:.1f} GiB" in parallel.room_said(child)
        give = parallel.reserve(child, wait_s=0.2, beside="the wikidata pack's child (latest-all.json.bz2)")
        assert give is not None and state["stopped"] == [state["pool"]] and parallel._pool is None
        give()
        line = capsys.readouterr().err
        assert "its 15 children stopped: what they kept held the room the wikidata pack's child " \
               "(latest-all.json.bz2) (1.1 GiB;" in line and f"{kept:.1f} GiB kept by 15 children)" in line, line
    finally:
        other()


@pytest.mark.parametrize("used", [6, 18.6])
def test_an_ask_beside_the_pool_granted_at_once_reserves_its_need_once(monkeypatch, used):
    # 2026-12-08, München 05:27Z: 11.0 GiB reserved and 0.0 held, no child
    # alive. The first, no-wait try beside the pool took the room when it was
    # free and the ask took it again, with one release: 1.1 GiB per child for
    # ever. 18.6 GiB used leaves room for ONE child under 20.4 — the live case:
    # the second take was refused, the ask returned None, and the first stayed
    _cgroup(monkeypatch, used=int(used * GB))
    child = int(1.1 * GB)
    give = parallel.reserve(child, wait_s=0.2, beside="the wikidata pack's child (d)")
    assert give is not None, "the room for one child is granted"
    assert parallel.reserved() == child, "reserved once"
    give()
    assert parallel.reserved() == 0, "and given back whole"


def test_the_keep_is_not_given_back_under_a_part_in_the_pool(monkeypatch):
    state = _node(monkeypatch)
    parallel._occupy("pubmed", 1)
    try:
        assert "a part in it (pubmed)" in parallel.room_said(int(1.1 * GB))
        assert parallel.reserve(int(1.1 * GB), wait_s=0.2, beside="the wikidata pack's child (d)") is None
        assert state["stopped"] == [], "a part is in the pool: kept, and the pass waits as before"
    finally:
        parallel._occupy("pubmed", -1)


def test_only_a_wait_beside_the_pool_stops_it(monkeypatch):
    state = _node(monkeypatch)
    assert parallel.reserve(int(1.1 * GB), wait_s=0.2) is None, "a prefetch runs IN the pool: never"
    assert parallel.reserve(int(1.1 * GB), beside="the wikidata pack's child (d)") is None, \
        "an ask that does not wait (a child of the pass computing gives room back): never"
    assert state["stopped"] == []


def test_a_keep_smaller_than_the_shortfall_is_not_stopped_for_nothing(monkeypatch):
    # 19.5 GiB beside the pool: its children's 0.3 cannot make the 0.5 short
    state = _node(monkeypatch, main=19.5, each=0.02, n=15)
    assert parallel.reserve(int(1.1 * GB), wait_s=0.2, beside="the wikidata pack's child (d)") is None
    assert state["stopped"] == []


# -- what `hold` counts is resident: never twice against the measured room ----------------------

def test_a_pass_s_own_held_slices_do_not_refuse_its_next_child(monkeypatch):
    # München, 11:29:38Z: working set 18.4 GiB, 4.6 GiB of it the pack's
    # answered slices (held, resident); its next child 1.1 GiB. Counted twice
    # (18.4 + 4.6 + 1.1 > 20.4) the pass refused itself for 600 s.
    _cgroup(monkeypatch, used=int(18.4 * GB))
    slices = parallel.hold(int(4.6 * GB))
    try:
        assert parallel.resident() == int(4.6 * GB) and parallel.reserved() == int(4.6 * GB)
        assert parallel.room_short(int(1.1 * GB)) == 0
        child = parallel.reserve(int(1.1 * GB))
        assert child is not None, "18.4 (the slices in it) + 1.1 fits 20.4"
        assert parallel.reserve(int(1.1 * GB)) is None, "18.4 + 1.1 reserved + 1.1 does not"
        assert "(4.6 of it held, resident)" in parallel.room_said(int(1.1 * GB))
        child()
    finally:
        slices()
    assert parallel.resident() == 0


def test_what_is_held_still_counts_against_the_budget(monkeypatch):
    _cgroup(monkeypatch, used=2 * GB)
    monkeypatch.setattr(parallel, "pool_memory", lambda: 5 * GB)
    slices = parallel.hold(int(4.6 * GB))
    try:
        assert parallel.reserve(int(1.1 * GB)) is None, "4.6 held + 1.1 is past a 5 GiB budget"
    finally:
        slices()
    give = parallel.reserve(int(1.1 * GB))
    assert give is not None
    give()


def test_a_hold_given_back_twice_gives_back_once(monkeypatch):
    _cgroup(monkeypatch, used=2 * GB)
    give = parallel.hold(GB)
    give()
    give()
    assert parallel.resident() == 0 and parallel.reserved() == 0


def test_give_back_heap_trims_this_process_and_reads_its_anon_memory():
    """`give_back_heap`: Arrow's pool and glibc's heap, here, in one call:
    (anon before, after, ms) where glibc and /proc are (this Linux)."""
    junk = [bytes(20_000) for _ in range(5_000)]           # ~100 MB of the heap, then freed
    del junk
    got = parallel.give_back_heap()
    assert got is not None
    before, after, ms = got
    assert before > 0 and after > 0 and ms >= 0
    assert after <= before + 8 * 2 ** 20, "a trim never grows the heap"


# A RESERVATION IS A HANDLE (2026-12-08; München, 05:27Z: 11.0 GiB reserved,
# 0.0 held, no parse child alive, seven pipeline threads waiting for room).
# Every grant is a `Reservation` made inside `_reserve` or `hold`; one dropped
# without being given back is given back at the next admission and said, with
# who took it. Age alone gives nothing back.

def test_the_leak_of_2026_12_08_is_given_back_and_names_who_took_it(monkeypatch, capsys):
    # the shape that leaked before 67a302f5: a grant tested and dropped, then a
    # second grant kept — one release for two reservations
    _cgroup(monkeypatch, used=6 * GB)
    need = int(1.1 * GB)
    if not parallel._reserve(need, wait=False, until=0, who="the wikidata pack's child (chunk 7)"):
        pytest.fail("the room is free: granted")
    give = parallel._reserve(need, wait=False, until=0, who="the wikidata pack's child (chunk 7)")
    give()
    assert parallel.reserved() == 0, "the dropped grant gave itself back"
    err = capsys.readouterr().err
    assert "1.10 GiB for the wikidata pack's child (chunk 7)" in err
    assert "dropped without being given back" in err


def test_a_dropped_hold_gives_back_its_resident_bytes_too(monkeypatch, capsys):
    _cgroup(monkeypatch, used=6 * GB)
    parallel.hold(2 * GB, "the test's slice")              # dropped at once
    assert (parallel.reserved(), parallel.resident()) == (0, 0)
    assert "the test's slice" in capsys.readouterr().err


def test_a_handle_given_back_then_dropped_gives_nothing_twice_and_says_nothing(monkeypatch, capsys):
    _cgroup(monkeypatch, used=6 * GB)
    other = parallel.reserve(GB, who="another part")
    give = parallel.reserve(2 * GB, who="this part")
    give()
    del give
    import gc
    gc.collect()
    assert parallel.reserved() == GB, "the other part's bytes are untouched"
    assert "dropped" not in capsys.readouterr().err
    other()


def test_a_handle_called_by_many_threads_at_once_gives_back_once(monkeypatch):
    _cgroup(monkeypatch, used=6 * GB)
    other = parallel.reserve(GB, who="another part")
    give = parallel.reserve(2 * GB, who="this part")
    start = threading.Barrier(8)

    def call() -> None:
        start.wait()
        give()
    threads = [threading.Thread(target=call) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert parallel.reserved() == GB
    other()


def test_age_alone_gives_nothing_back_an_old_reservation_is_said_once_and_kept(monkeypatch, capsys):
    # a legitimate holder may be older than any bound: a 2.8 GB large part's
    # own bound passes an hour, a prefetch across a pause has none
    _cgroup(monkeypatch, used=6 * GB)
    monkeypatch.setattr(parallel, "_ages_read_at", 0.0)
    give = parallel.reserve(2 * GB, who="a 3 GB large part")
    later = time.monotonic() + parallel.RESERVATION_SAY_S + 1
    parallel._settle(now=later)
    parallel._settle(now=later + parallel.RESERVATION_AGES_EVERY_S)
    assert parallel.reserved() == 2 * GB, "kept"
    err = capsys.readouterr().err
    assert err.count("a 3 GB large part") == 1 and "kept (age alone gives nothing back)" in err
    give()


def test_the_room_said_names_who_holds_the_reservations(monkeypatch):
    _cgroup(monkeypatch, used=6 * GB)
    first = parallel.reserve(GB, who="a fts part of normattiva (3 rows)")
    time.sleep(0.01)
    slices = parallel.hold(GB, "the pack's answered slice")
    child = parallel.reserve(2 * GB, beside="the wikidata pack's child (chunk 3)")
    got = parallel.reservations()
    assert [(r["who"], r["bytes"], r["resident"]) for r in got] == [
        ("a fts part of normattiva (3 rows)", GB, False),
        ("the pack's answered slice", GB, True),
        ("the wikidata pack's child (chunk 3)", 2 * GB, False)], "oldest first, `beside` names it"
    said = parallel.room_said(GB)
    assert "a fts part of normattiva (3 rows) (1.0 GiB" in said and "the wikidata pack's child (chunk 3)" in said
    assert "the pack's answered slice" not in said, "what is held is counted, not named as ahead"
    for give in (first, slices, child):
        give()


def test_no_lock_is_taken_where_a_handle_is_dropped(monkeypatch):
    # the finalizer runs in whatever thread drops the handle or triggers a
    # collection: it only records, so a thread holding stderr's lock while
    # another holds the reservations' cannot deadlock on it
    _cgroup(monkeypatch, used=6 * GB)
    got = parallel._reserve(GB, wait=False, until=0, who="a part")
    holder = threading.Thread(target=lambda: (parallel._reserved_cv.acquire(), time.sleep(0.5),
                                               parallel._reserved_cv.release()))
    holder.start()
    time.sleep(0.05)
    t0 = time.monotonic()
    del got                                             # dropped while another thread holds the lock
    assert time.monotonic() - t0 < 0.1, "the drop did not wait for the lock"
    holder.join()
    assert parallel.reserved() == 0
