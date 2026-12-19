"""tests/test_worker_guard_signals.py — EVERY SIGNAL THE WORKER ANSWERS
REACHES IT THROUGH ITS GUARD (München, 2026-12-05 09:58Z: `docker kill -s
USR2` on the worker's container ended it with exit 140 — tini passed the
signal to app/node/worker_guard.py, which handled only TERM and INT and died by
USR2's default action; the worker was down 11 minutes).

A dump signal (USR1, USR2) is passed on and the guard goes on; a stop
(TERM, INT, HUP) is passed on and the guard ends with the worker."""
from __future__ import annotations

import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from app.engines import oom_hold
from app.node import worker_guard

#: a worker that answers as app/node/worker.py does: a dump signal is written down
#: and it goes on; a stop ends it with 130 (07 §7.7)
FAKE_WORKER = r'''
import signal, sys, time
from pathlib import Path
seen = Path(sys.argv[1])
def dump(signum, _f):
    with seen.open("a") as fh:
        fh.write(f"dump {signum}\n")
def stop(signum, _f):
    with seen.open("a") as fh:
        fh.write(f"stop {signum}\n")
    sys.exit(130)
for s in (signal.SIGUSR1, signal.SIGUSR2):
    signal.signal(s, dump)
for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(s, stop)
with seen.open("a") as fh:
    fh.write("ready\n")
while True:
    time.sleep(0.05)
'''


def _wait_for(path: Path, line: str, timeout: float = 20.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.is_file() and line in path.read_text().splitlines():
            return
        time.sleep(0.01)
    raise AssertionError(f"{line!r} never written; seen: {path.read_text() if path.is_file() else ''!r}")


def _cgroup(tmp_path: Path) -> Path:
    cg = tmp_path / "cgroup"
    cg.mkdir()
    (cg / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n")
    return cg


@pytest.mark.skipif(not hasattr(signal, "SIGUSR2"), reason="POSIX signals")
@pytest.mark.parametrize("stop", ["SIGTERM", "SIGHUP"])
def test_a_dump_signal_reaches_the_worker_and_both_go_on_a_stop_ends_both(tmp_path, monkeypatch, stop):
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(_cgroup(tmp_path)))
    seen = tmp_path / "seen"
    me = os.getpid()
    errors: list[BaseException] = []

    def drive() -> None:
        try:
            _wait_for(seen, "ready")
            # what `docker kill -s USR2` does: init passes it to the guard (this process)
            os.kill(me, signal.SIGUSR2)
            _wait_for(seen, f"dump {int(signal.SIGUSR2)}")
            os.kill(me, signal.SIGUSR1)
            _wait_for(seen, f"dump {int(signal.SIGUSR1)}")
            time.sleep(0.2)
            assert seen.read_text().splitlines()[0] == "ready", "the worker was not started again"
            os.kill(me, getattr(signal, stop))
        except BaseException as e:  # noqa: BLE001 — reported by the test below
            errors.append(e)
            os.kill(me, signal.SIGTERM)

    t = threading.Thread(target=drive, daemon=True)
    t.start()
    rc = worker_guard.run(command=[sys.executable, "-c", FAKE_WORKER, str(seen)], poll_s=0.02, say_s=0.05)
    t.join(timeout=10)
    assert not errors, errors
    assert rc == 130, "the worker's own end, once: the guard outlived both dumps"
    assert seen.read_text().splitlines() == [
        "ready", f"dump {int(signal.SIGUSR2)}", f"dump {int(signal.SIGUSR1)}",
        f"stop {int(getattr(signal, stop))}"]


@pytest.mark.skipif(not hasattr(signal, "SIGUSR2"), reason="POSIX signals")
def test_the_guard_answers_every_signal_the_worker_does():
    """The worker's own handlers (app/node/worker.py `run_forever`): a stop on
    TERM, INT and HUP; its stacks on USR1 and USR2. The guard passes each."""
    assert set(worker_guard.STOPS) == {signal.SIGTERM, signal.SIGINT, signal.SIGHUP}
    assert set(worker_guard.DUMPS) == {signal.SIGUSR1, signal.SIGUSR2}
    src = Path(worker_guard.__file__).with_name("worker.py").read_text()
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        assert f"signal.signal(signal.{name}, _handle_sigterm)" in src
    assert "faulthandler.register(signal.SIGUSR1" in src and "stack_dump.register()" in src
