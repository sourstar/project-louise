"""The worker's stop has a deadline under the container's grace.

München, 2026-12-12: two stops, both exit 137 at the 120 s grace, one 30 s
after the worker's own "worker stopped (signal)" (the exit's join is bounded
at 300 s). A thread that did not hear the stop was SIGKILLed with no word of
which. STOP_BUDGET_S after the first signal the worker names what still runs,
dumps every stack and leaves with its own code; every shutdown join that
waits says for which thread.
"""
from __future__ import annotations

import inspect
import re
import threading
import time
from pathlib import Path

import pytest
import yaml

from app.node import worker
from app.node import worker_shared

ROOT = Path(__file__).resolve().parents[1]
#: what is left between the deadline and Docker's SIGKILL: the stack dump,
#: the flush, the guard's own exit
MARGIN_S = 10.0


def _seconds(v: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m)?", str(v).strip())
    assert m, v
    n, unit = float(m[1]), m[2] or "s"
    return n / 1000 if unit == "ms" else n * 60 if unit == "m" else n


@pytest.mark.parametrize("path", ["deploy/truenas-app.yaml", "deploy/docker/compose.yaml"])
def test_the_deadline_lands_inside_every_workers_grace(path):
    services = yaml.safe_load((ROOT / path).read_text())["services"]
    workers = {n: s for n, s in services.items()
               if "-m app.worker_guard" in " ".join(map(str, s.get("command") or []))}
    assert workers, f"no worker service in {path}"
    for name, svc in workers.items():
        grace = _seconds(svc.get("stop_grace_period", "10s"))
        assert worker.STOP_BUDGET_S + MARGIN_S <= grace, (path, name, grace)


def test_the_deadline_leaves_with_the_workers_code_and_says_what_runs(monkeypatch, capsys):
    stop, left = threading.Event(), []
    monkeypatch.setattr(worker_shared, "_stop", stop)
    monkeypatch.setattr(worker, "_stop_at", [])
    monkeypatch.setattr(worker, "_stop_requested", threading.Event())
    monkeypatch.setattr(worker, "_oom_held", threading.Event())
    straggler_done = threading.Event()
    straggler = threading.Thread(target=straggler_done.wait, args=(5,), name="scan-straggler", daemon=True)
    straggler.start()
    t = threading.Thread(target=worker._leave_at_stop_deadline, kwargs={"budget_s": 0.2, "leave": left.append},
                         daemon=True)
    t.start()
    time.sleep(0.3)
    assert left == [], "no stop, no deadline"
    worker._handle_sigterm(None, None)
    began = time.monotonic()
    t.join(5)
    straggler_done.set()
    assert not t.is_alive()
    assert left == [130], "a signal's stop leaves with 130 (07 §7.7)"
    assert time.monotonic() - began < 1.0, "counted from the signal, not from the thread's start"
    err = capsys.readouterr().err
    assert "still running" in err and "scan-straggler" in err
    assert "=== stack dump" in err


def test_a_stop_asked_by_node_stop_leaves_with_0(monkeypatch):
    stop, left = threading.Event(), []
    requested = threading.Event()
    requested.set()
    monkeypatch.setattr(worker_shared, "_stop", stop)
    monkeypatch.setattr(worker, "_stop_at", [])
    monkeypatch.setattr(worker, "_stop_requested", requested)
    monkeypatch.setattr(worker, "_oom_held", threading.Event())
    worker._handle_sigterm(None, None)
    worker._leave_at_stop_deadline(budget_s=0.0, leave=left.append)
    assert left == [0]


def test_the_first_signal_dates_the_stop(monkeypatch):
    monkeypatch.setattr(worker_shared, "_stop", threading.Event())
    at: list[float] = []
    monkeypatch.setattr(worker, "_stop_at", at)
    worker._handle_sigterm(None, None)
    first = list(at)
    time.sleep(0.01)
    worker._handle_sigterm(None, None)
    assert at == first and len(at) == 1


def test_only_the_worker_process_arms_the_deadline():
    """A test calling `main()` or `_handle_sigterm` must never be left by
    os._exit: only `python -m app.worker` arms it."""
    src = inspect.getsource(worker)
    main_block = src[src.index('if __name__ == "__main__":'):]
    assert "arm_stop_deadline()" in main_block
    calls = [m.start() for m in re.finditer(r"arm_stop_deadline\(\)", src)]
    assert len(calls) == 1 + src.count("def arm_stop_deadline()"), "armed anywhere but __main__"
    for fn in (worker.main, worker._main_locked, worker.run_forever, worker._handle_sigterm):
        assert "arm_stop_deadline" not in inspect.getsource(fn)
    worker_names = {t.name for t in threading.enumerate()}
    assert "stop-deadline" not in worker_names


def test_a_long_join_says_for_which_thread(monkeypatch, capsys):
    monkeypatch.setattr(worker, "JOIN_SAID_S", 0.0)
    done = threading.Event()
    quick = threading.Thread(target=time.sleep, args=(0.05,), name="scan-gutenberg", daemon=True)
    quick.start()
    worker._joined(quick.join, lambda: 2.0)
    stuck = threading.Thread(target=done.wait, args=(5,), name="scan-eurlex", daemon=True)
    stuck.start()
    worker._joined(stuck.join, lambda: 0.05)
    done.set()
    out = capsys.readouterr().out
    assert re.search(r"stop: waited [\d.]+ s for scan-gutenberg\n", out), out
    assert re.search(r"stop: waited [\d.]+ s for scan-eurlex; still running", out), out


def test_a_short_join_says_nothing(capsys):
    t = threading.Thread(target=lambda: None, name="quick")
    t.start()
    t.join()
    worker._joined(t.join, lambda: 1.0)
    assert "stop:" not in capsys.readouterr().out
