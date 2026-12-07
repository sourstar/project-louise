"""deploy/engine-swap/undo.sh — A STOP IS A ROLLBACK (München, 2026-12-05: the
qwen4 swap pass stopped by `systemctl stop` left the new engine live, a
collection paused and the web down). Every way a pass can end puts back what
it changed: a failure, TERM to the pass alone (KillMode=mixed) or to its whole
group (control-group), INT, a second stop during the rollback, and a SIGKILL
(systemd's stop timeout), after which `--replay` (ExecStopPost=) finishes it."""
from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

UNDO = Path(__file__).resolve().parents[1] / "deploy" / "engine-swap" / "undo.sh"


def _pass(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "pass.sh"
    script.write_text(f"""#!/bin/bash
set -euo pipefail
source {UNDO}
undo_init {tmp_path}/state
undo_push "echo 1 >> {tmp_path}/undone"
undo_push "echo 2 >> {tmp_path}/undone"
undo_push "echo 3 >> {tmp_path}/undone"
echo $$ > {tmp_path}/started
{body}
""", encoding="utf-8")
    script.chmod(0o755)
    return script


def _start(script: Path) -> subprocess.Popen:
    p = subprocess.Popen([str(script)], start_new_session=True, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 10
    while not (script.parent / "started").exists():
        assert time.monotonic() < deadline, "the pass did not start"
        time.sleep(0.05)
    time.sleep(0.2)
    return p


def _undone(tmp_path: Path) -> list[str]:
    f = tmp_path / "undone"
    return f.read_text().split() if f.exists() else []


def _log(tmp_path: Path) -> Path:
    return tmp_path / "state" / "undo.log"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


CHILD = 'undo_run bash -c "echo \\$\\$ > {t}/child; exec sleep 60"'


@pytest.mark.parametrize("to", ["the pass alone (KillMode=mixed)", "its whole group (control-group)"])
def test_term_rolls_back_at_once_and_ends_the_running_child(tmp_path, to):
    p = _start(_pass(tmp_path, CHILD.format(t=tmp_path)))
    t0 = time.monotonic()
    if to.startswith("the pass"):
        os.kill(p.pid, signal.SIGTERM)
    else:
        os.killpg(p.pid, signal.SIGTERM)
    assert p.wait(20) == 143
    assert time.monotonic() - t0 < 10, "not after the child's own end: at once"
    assert _undone(tmp_path) == ["3", "2", "1"] and not _log(tmp_path).exists()
    assert not _alive(int((tmp_path / "child").read_text())), "the running child got the stop too"


def test_int_rolls_back(tmp_path):
    p = _start(_pass(tmp_path, CHILD.format(t=tmp_path)))
    os.kill(p.pid, signal.SIGINT)
    assert p.wait(20) == 130 and _undone(tmp_path) == ["3", "2", "1"]


def test_a_second_stop_does_not_cut_the_rollback(tmp_path):
    script = _pass(tmp_path, f'undo_push "sleep 1.5; echo 4 >> {tmp_path}/undone"\n' + CHILD.format(t=tmp_path))
    p = _start(script)
    os.killpg(p.pid, signal.SIGTERM)
    time.sleep(0.5)
    os.killpg(p.pid, signal.SIGTERM)
    assert p.wait(20) == 143 and _undone(tmp_path) == ["4", "3", "2", "1"]


def test_a_failure_under_set_e_rolls_back_and_keeps_its_code(tmp_path):
    p = _start(_pass(tmp_path, "sleep 0.3\nfalse\necho never > /dev/null"))
    assert p.wait(20) == 1 and _undone(tmp_path) == ["3", "2", "1"]
    other = tmp_path / "other"
    other.mkdir()
    p = _start(_pass(other, "exit 7"))
    assert p.wait(20) == 7 and _undone(other) == ["3", "2", "1"]


def test_a_kept_swap_undoes_nothing(tmp_path):
    p = _start(_pass(tmp_path, "undo_commit"))
    assert p.wait(20) == 0 and _undone(tmp_path) == [] and not _log(tmp_path).exists()


def test_a_sigkill_leaves_the_journal_and_the_replay_after_it_finishes_the_rollback(tmp_path):
    p = _start(_pass(tmp_path, CHILD.format(t=tmp_path)))
    os.killpg(p.pid, signal.SIGKILL)
    p.wait(20)
    assert _undone(tmp_path) == [] and _log(tmp_path).exists()
    # a new pass on the same state refuses until the old swap is undone
    refused = subprocess.run(["bash", "-c", f"source {UNDO}; undo_init {tmp_path}/state; echo began"],
                             capture_output=True, text=True, check=False)
    assert refused.returncode == 2 and "began" not in refused.stdout and "--replay" in refused.stderr
    done = subprocess.run([str(UNDO), "--replay", str(tmp_path / "state")], capture_output=True, text=True, check=False)
    assert done.returncode == 0 and _undone(tmp_path) == ["3", "2", "1"] and not _log(tmp_path).exists()
    twice = subprocess.run([str(UNDO), "--replay", str(tmp_path / "state")], capture_output=True, text=True, check=False)
    assert twice.returncode == 0 and "nothing to undo" in twice.stdout


def test_a_failed_step_stays_for_the_next_replay_and_the_others_still_run(tmp_path):
    flag = tmp_path / "fixed"
    script = _pass(tmp_path, f'undo_push "test -e {flag} && echo 4 >> {tmp_path}/undone"\nsleep 0.2')
    p = _start(script)
    assert p.wait(20) == 1, "a rollback that did not finish is said"
    assert _undone(tmp_path) == ["3", "2", "1"]
    assert _log(tmp_path).read_text().count("\n") == 1, "only the failed step is left"
    assert subprocess.run([str(UNDO), "--replay", str(tmp_path / "state")], check=False).returncode == 1
    flag.touch()
    assert subprocess.run([str(UNDO), "--replay", str(tmp_path / "state")], check=False).returncode == 0
    assert _undone(tmp_path) == ["3", "2", "1", "4"] and not _log(tmp_path).exists()


def test_the_replay_alone_needs_a_directory():
    assert subprocess.run([str(UNDO)], capture_output=True, check=False).returncode == 2
