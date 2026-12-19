"""A batch WAITING for room is not using the pool (2026-12-03, 12:15Z, after
the deploy of #1178).

The worker at 21,929 MiB anonymous with nothing in flight: eleven idle parse
children held 11.9 GiB, and four collections' batches (legi_F, met, pubmed,
wikidata) waited in the admission for the room those very children held.
Both give-backs — `release_unused` at the memory's line, `recycle_for_room`
at a batch's deferral — refused while another batch was "inside", and a
waiting batch counted as inside. Nobody gave the keep back; the operator's
agent paused the node before a fourth kill.

Now only a slot held or a part in flight in the pool keeps it, and a batch
whose pool was stopped while it waited submits to the one that replaces it
(`_submit_live`), never failing for it."""
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from app.store import config
from app.engines import memory_yield, parallel
from app.node import scheduled_checks

GB = 2 ** 30
FOUR = ("legi_F", "met", "pubmed", "wikidata")


class _Idle:
    """The pool's stand-in: eleven idle children, stopped by `discard`."""

    def __init__(self, name: str = "the pool"):
        self.name = name
        self.sent: list[tuple] = []
        self.shut = False

    def submit(self, fn, *args):
        if self.shut:
            raise RuntimeError("cannot schedule new futures after shutdown")
        self.sent.append(args)
        f: Future = Future()
        f.set_result(fn(*args))
        return f


@pytest.fixture
def idle_pool(monkeypatch):
    stopped: list = []

    def discard(ex, *a, **k):
        stopped.append(ex)
        ex.shut = True
        parallel._discarded.add(ex)
    monkeypatch.setattr(parallel, "discard", discard)
    pool = _Idle()
    monkeypatch.setattr(parallel, "_pool", pool)
    monkeypatch.setattr(parallel, "_pool_size", 11)
    monkeypatch.setattr(parallel, "_wanting", {name: 1 for name in FOUR})
    monkeypatch.setattr(parallel, "_held", {})
    monkeypatch.setattr(parallel, "_last_part", 0.0)
    assert parallel.in_flight() == [], "a test starts with nothing in flight"
    yield SimpleNamespace(pool=pool, stopped=stopped)
    assert parallel.in_flight() == []


def test_four_batches_waiting_for_room_do_not_keep_the_idle_childrens_keep_at_the_line(idle_pool):
    n, _kept, why = parallel.release_unused()
    assert (n, why) == (11, "") and idle_pool.stopped == [idle_pool.pool] and parallel._pool is None


def test_nor_at_a_batchs_deferral_for_room(idle_pool):
    assert parallel.recycle_for_room("met") == 11 and idle_pool.stopped == [idle_pool.pool]


def test_the_memory_line_gives_the_keep_back_with_four_batches_waiting(idle_pool, monkeypatch):
    """The look of 12:15:51Z, again: over the line, nothing in flight, four
    batches waiting — the children are stopped, and the line says so."""
    memory_yield.reset()
    said: list[str] = []
    got = memory_yield.look(memory=lambda: (21_929 << 20, 24 * GB), say=said.append,
                            processes=list)
    memory_yield.reset()
    assert got["released"] == 11 and idle_pool.stopped == [idle_pool.pool], said
    assert "its 11 idle children are stopped" in said[-1]


def test_a_part_in_flight_keeps_the_pool_a_large_parts_own_process_does_not(idle_pool):
    coll = SimpleNamespace(name="pubmed")
    parallel._enter(1, "prepare", coll, [{"uid": "p:1", "size": 1}], peak=parallel.UNDECLARED_PART_PEAK_BYTES)
    try:
        assert parallel.release_unused() == (0, 0, "a part is in the pool (pubmed)")
        assert parallel.recycle_for_room("met") == 0 and idle_pool.stopped == [], \
            "a preparation runs on the pool's children: kept"
    finally:
        parallel._leave(1)
    parallel._enter(2, "fts", SimpleNamespace(name="eurlex"), [{"uid": "e:1", "size": 1}], large=True)
    try:
        assert parallel.recycle_for_room("met") == 11, "a large part runs in a process of its own"
    finally:
        parallel._leave(2)


def test_a_slot_held_keeps_the_pool(idle_pool, monkeypatch):
    monkeypatch.setattr(parallel, "_held", {"wikidata": 2})
    assert parallel.release_unused() == (0, 0, "a part is in the pool (wikidata)")
    assert parallel.recycle_for_room("met") == 0 and idle_pool.stopped == []


# -- the batch that waited submits to the pool that replaced the one stopped ----------------------

def test_a_submission_to_a_pool_stopped_for_room_goes_to_its_replacement(monkeypatch):
    old, fresh = _Idle("old"), _Idle("fresh")
    old.shut = True
    parallel._discarded.add(old)
    monkeypatch.setattr(parallel, "pool", lambda: fresh)
    f, used = parallel._submit_live(old, lambda *a: "answered", "fts", "met")
    assert used is fresh and f.result() == "answered" and fresh.sent == [("fts", "met")]


def test_a_pool_that_failed_on_its_own_is_not_replaced_here(monkeypatch):
    broken = _Idle("broken")
    broken.shut = True                               # not stopped by a give-back: its own failure
    monkeypatch.setattr(parallel, "pool", lambda: pytest.fail("not asked"))
    with pytest.raises(RuntimeError):
        parallel._submit_live(broken, lambda *a: None)


def test_compute_whose_pool_was_stopped_while_it_waited_parses_in_the_new_one(monkeypatch):
    """compute took the pool when it entered; the pool was stopped for room
    before its part was submitted. The part goes to the fresh pool: no
    failure noted, nothing computed in the worker's own process."""
    old, fresh = _Idle("old"), _Idle("fresh")
    old.shut = True
    parallel._discarded.add(old)
    taken: list = []

    def pool():
        taken.append(1)
        return old if len(taken) == 1 else fresh
    monkeypatch.setattr(parallel, "pool", pool)
    monkeypatch.setattr(config, "PARSE_PROCESSES", 4)
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    monkeypatch.setattr(scheduled_checks, "cgroup_memory", lambda cgroup=None: (24 * GB, 2 * GB))
    monkeypatch.setattr(parallel, "_compute", lambda kind, c, part: [(True, r["uid"]) for r in part])
    monkeypatch.setattr(parallel, "_partition", lambda c, rows, want: [rows])
    failures: list = []
    monkeypatch.setattr(parallel, "_note_failure", lambda *a, **k: failures.append(a))
    here: list = []
    monkeypatch.setattr(parallel, "_here", lambda *a, **k: here.append(a) or [])
    parallel.forget_users()
    met = SimpleNamespace(name="met", plugin_instance=lambda: object())
    rows = [{"uid": "m:1", "size": 10}, {"uid": "m:2", "size": 10}]
    assert parallel.compute("fts", met, rows) == [(True, "m:1"), (True, "m:2")]
    assert old.sent == [] and len(fresh.sent) == 1 and failures == [] and here == []
    assert parallel.reserved() == 0 and parallel.in_flight() == []
