"""hold.seed — a SHARD's parts copied several at a time (München, 2026-12-17:
gutenberg-nemo's re-create seeded 104 GB one part at a time, ~33 MB/s with
tank's HDDs ~55 % busy). `_copy_parts` runs `SEED_COPIES` copies at once,
bounded by the node profile; a stop or a refusal cancels the copies not
started and lets those in flight finish whole (invariant 2)."""
from __future__ import annotations

import os
import signal
import threading
import time

import pytest

from app.surfaces import louise
from app.engines import parallel
from app.hold import seed, snapshot as sn
from app.hold.codex import CodexError
from tests.hold.test_carry import pair  # noqa: F401  (the fixture)

quiet = lambda *_a, **_k: None                       # noqa: E731


@pytest.fixture
def eight(monkeypatch):
    monkeypatch.setattr(parallel, "processes", lambda: 8)


def _jobs(n, *, hold=None, first=None):
    """`n` jobs recording when each starts and ends; each waits on `hold`
    when given; the first does `first()` instead when given."""
    started, ended = set(), set()
    lock = threading.Lock()
    live = [0, 0]                                    # running now, most at once

    def job(i):
        def run():
            with lock:
                started.add(i)
                live[0] += 1
                live[1] = max(live[1], live[0])
            try:
                if i == 0 and first is not None:
                    return first()
                if hold is not None:
                    assert hold.wait(10)
                else:
                    time.sleep(0.05)
                return "copied"
            finally:
                with lock:
                    live[0] -= 1
                    ended.add(i)
        return run
    return [job(i) for i in range(n)], started, ended, live


def _refuse_once_job_1_runs(hold, box):
    """Job 0's refusal, raised once job 1 is in flight (bounded), so the
    test does not hang on which copy thread starts first."""
    def refuse():
        deadline = time.monotonic() + 5
        while 1 not in box["started"] and time.monotonic() < deadline:
            time.sleep(0.005)
        threading.Timer(0.3, hold.set).start()
        raise CodexError("its pieces root is not the snapshot's")
    return refuse


def test_parts_are_copied_several_at_a_time_and_counted(eight):
    jobs, started, ended, live = _jobs(12)
    counts = {"copied": 0, "present": 0}
    seed._copy_parts(jobs, counts)
    assert counts == {"copied": 12, "present": 0}
    assert started == ended == set(range(12))
    assert live[1] == seed.SEED_COPIES > 1


def test_the_node_profile_bounds_the_copies(monkeypatch):
    """The suite's PARSE_PROCESSES=1 keeps every caller serial."""
    monkeypatch.setattr(parallel, "processes", lambda: 1)
    jobs, _s, _e, live = _jobs(6)
    counts = {"copied": 0, "present": 0}
    seed._copy_parts(jobs, counts)
    assert counts["copied"] == 6 and live[1] == 1


def test_a_refusal_cancels_the_copies_not_started_and_lets_those_running_finish(eight):
    hold, box = threading.Event(), {}
    jobs, started, ended, _live = _jobs(20, hold=hold, first=_refuse_once_job_1_runs(hold, box))
    box["started"] = started
    counts = {"copied": 0, "present": 0}
    with pytest.raises(CodexError, match="pieces root"):
        seed._copy_parts(jobs, counts, copies=2)
    assert hold.is_set()                              # it waited for those in flight
    assert started == ended                          # …and every one it started finished
    assert 0 in started and len(started) <= 3        # job 0, job 1 and the one job 0's thread took next
    assert not started & set(range(3, 20))


def test_a_refusal_starts_nothing_more_while_the_main_thread_is_late(eight, monkeypatch):
    """The suite of 2026-12-26: all 20 copies started behind a refusal, the
    main thread descheduled past the 0.3 s before the copies in flight ended,
    so `cancel_futures` came too late. Here the main thread is held 0.6 s
    on every result: the refusing copy's own thread stops the rest."""
    import concurrent.futures as cf
    real = cf.Future.result

    def late(self, timeout=None):
        time.sleep(0.6)
        return real(self, timeout)
    monkeypatch.setattr(cf.Future, "result", late)
    hold, box = threading.Event(), {}
    jobs, started, ended, _live = _jobs(20, hold=hold, first=_refuse_once_job_1_runs(hold, box))
    box["started"] = started
    counts = {"copied": 0, "present": 0}
    with pytest.raises(CodexError, match="pieces root"):
        seed._copy_parts(jobs, counts, copies=2)
    assert hold.is_set()                              # it waited for job 1, in flight
    assert started == ended == {0, 1}                # job 0 refused; nothing else started


def test_a_stop_cancels_the_copies_not_started_and_lets_those_running_finish(eight):
    """SIGTERM raises `louise.Stopped` in the main thread (`_stopped`) while
    it waits on the copies: the unit in flight finishes, nothing new starts."""
    hold = threading.Event()
    jobs, started, ended, _live = _jobs(20, hold=hold)
    counts = {"copied": 0, "present": 0}
    before = signal.signal(signal.SIGUSR1, louise._stopped)
    try:
        threading.Timer(0.2, lambda: os.kill(os.getpid(), signal.SIGUSR1)).start()
        threading.Timer(0.5, hold.set).start()
        with pytest.raises(louise.Stopped):
            seed._copy_parts(jobs, counts)
    finally:
        signal.signal(signal.SIGUSR1, before)
    assert hold.is_set()
    assert started == ended == set(range(seed.SEED_COPIES))
    assert counts["copied"] == 0                     # the stop came before any was counted


def test_seed_shards_copies_in_threads_and_a_rerun_finds_every_part_present(pair, eight, monkeypatch):  # noqa: F811
    root, _old, _new = pair
    names = []
    real = seed._copy

    def spy(src, dst, root_, **kw):
        names.append(threading.current_thread().name)
        return real(src, dst, root_, **kw)
    monkeypatch.setattr(seed, "_copy", spy)
    src = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    assert len(src.shards) > 1
    out = seed.seed_shards(root, "new", "old", log=quiet)
    assert out["parts"] == {"copied": len(src.shards), "present": 0}
    assert names and all(n.startswith("seed-copy") for n in names)
    for s in src.shards:
        assert (root / "old" / "shard" / s.path).read_bytes() == (root / "new" / "shard" / s.path).read_bytes()
    again = seed.seed_shards(root, "new", "old", log=quiet)
    assert again["parts"] == {"copied": 0, "present": len(src.shards)}
