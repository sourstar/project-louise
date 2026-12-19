"""THE GIL'S SWITCH INTERVAL IN THE WORKER (app/node/worker.py `GIL_SWITCH_S`;
docs/notes/scheduling.md pitfall 29): a scan's every stat waited for the
GIL's switch interval beside the worker's busy threads — gutenberg-nemo's
862 s for 79k unchanged books. The worker sets it before any thread starts,
and the convoy it ends is measured here as a cost: the same sweep beside a
busy thread, at the worker's interval and at CPython's 5 ms."""
from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from app.node import worker


@pytest.fixture
def interval():
    before = sys.getswitchinterval()
    yield
    sys.setswitchinterval(before)


def test_the_worker_sets_its_interval_before_anything_starts(interval, monkeypatch):
    from app.format import log_lines
    from app.hold import lock as lock_mod
    seen = []
    monkeypatch.setattr(log_lines, "install", lambda: seen.append(sys.getswitchinterval()))
    monkeypatch.setattr(worker, "_warn_if_pid1", lambda: None)

    def held(*a, **k):
        raise lock_mod.Held("worker", {"pid": 1})
    monkeypatch.setattr(lock_mod, "take_worker", held)
    sys.setswitchinterval(0.005)
    assert worker.main() == 3                       # refused: the lock is held
    assert seen == [worker.GIL_SWITCH_S], "set before the first thing the worker does"
    assert sys.getswitchinterval() == pytest.approx(worker.GIL_SWITCH_S)
    assert worker.GIL_SWITCH_S <= 0.0005


def _sweep_beside_a_busy_thread(root, names, switch_s: float) -> float:
    """A scan's shape (gutenberg's: a directory and two members stat-ed a
    book) while one thread runs pure Python, at `switch_s`."""
    sys.setswitchinterval(switch_s)
    stop = threading.Event()

    def spin():
        x = 0
        while not stop.is_set():
            for i in range(1000):
                x += i * i
    t = threading.Thread(target=spin, daemon=True)
    t.start()
    try:
        t0 = time.perf_counter()
        for name in names:
            d = os.path.join(root, name)
            os.stat(d)
            os.stat(os.path.join(d, "pg.rdf"))
            os.stat(os.path.join(d, "pg.txt"))
        return time.perf_counter() - t0
    finally:
        stop.set()
        t.join()


def test_a_scan_beside_a_busy_thread_costs_a_fraction_at_the_workers_interval(interval, tmp_path):
    """The cost, not the behaviour (scheduling.md §6, 7): measured 10.5x on a
    4-core box (3,120 → 309 µs a book); asserted 3x, a margin for a loaded
    runner. Each side takes its fastest run, the two sides interleaved,
    over up to seven rounds, ending as soon as the claim holds: at two runs
    a side the sweep lasted milliseconds on a fast node and one scheduler
    tick decided it (München, 656832a staging: 2.8x). Where the convoy is
    as measured (here 22x) the first round settles it."""
    names = [str(i) for i in range(150)]
    for name in names:
        d = tmp_path / name
        d.mkdir()
        (d / "pg.rdf").write_bytes(b"r")
        (d / "pg.txt").write_bytes(b"t")
    default = ours = float("inf")
    for _ in range(7):
        default = min(default, _sweep_beside_a_busy_thread(tmp_path, names, 0.005))
        ours = min(ours, _sweep_beside_a_busy_thread(tmp_path, names, worker.GIL_SWITCH_S))
        if ours * 3 < default:
            break
    assert ours * 3 < default, f"{ours:.3f} s at {worker.GIL_SWITCH_S * 1000} ms against {default:.3f} s at 5 ms"
