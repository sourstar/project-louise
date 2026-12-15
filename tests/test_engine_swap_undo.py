"""deploy/engine-swap/undo.sh — A STOP IS A ROLLBACK (München, 2026-12-05: the
qwen4 swap pass stopped by `systemctl stop` left the new engine live, a
collection paused and the web down). Every way a pass can end puts back what
it changed: a failure, TERM to the pass alone (KillMode=mixed) or to its whole
group (control-group), INT, a second stop during the rollback, and a SIGKILL
(systemd's stop timeout), after which `--replay` (ExecStopPost=) finishes it."""
from __future__ import annotations

import os
import shlex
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


# ---- a package is put back IN PLACE (München, 2026-12-15) --------------------
# The header's old line `rm -rf PKG && cp -a BAK PKG` replaced the package
# directory: louise-vega's bind mount of run/ stayed on the deleted inode and
# every receipt failed (HTTP 500, 11:55–12:07Z and ~12:44Z).

def _package(root: Path) -> Path:
    import socket
    pkg = root / "vega pkg's"                    # a path a shell must quote
    (pkg / "run").mkdir(parents=True)
    (pkg / "neo-cache").mkdir()
    (pkg / "neo-cache" / "kernel.bin").write_text("compiled")
    (pkg / "file-digests.json").write_text('{"old": 1}')
    (pkg / "run.sh").write_text("old run.sh")
    (pkg / "app" / "vega").mkdir(parents=True)
    (pkg / "app" / "vega" / "tag.py").write_text("old tag")
    (pkg / "gone-later").write_text("kept by the old package")
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(pkg / "run" / "r.sock"))           # the receipts socket, live
    s.close()
    return pkg


def _swap(tmp_path: Path, pkg: Path, tail: str) -> subprocess.CompletedProcess:
    script = tmp_path / "swap.sh"
    script.write_text(f"""#!/bin/bash
set -euo pipefail
source {UNDO}
undo_init {tmp_path}/state
PKG={shlex.quote(str(pkg))}
undo_save_package "$PKG" {tmp_path}/bak
printf 'new run.sh' > "$PKG/run.sh"
printf 'new tag' > "$PKG/app/vega/tag.py"
rm "$PKG/gone-later"
printf 'new' > "$PKG/added-by-the-swap"
printf '{{"new": 2}}' > "$PKG/file-digests.json"
{tail}
""", encoding="utf-8")
    script.chmod(0o755)
    return subprocess.run([str(script)], capture_output=True, text=True, timeout=60)


def test_a_failed_swap_puts_the_package_back_in_its_own_directory(tmp_path):
    pkg = _package(tmp_path)
    before = (os.stat(pkg).st_ino, os.stat(pkg / "run").st_ino,
              os.stat(pkg / "run" / "r.sock").st_ino)
    r = _swap(tmp_path, pkg, "false")
    assert r.returncode == 1 and "rolled back" in r.stderr, r.stderr
    assert (os.stat(pkg).st_ino, os.stat(pkg / "run").st_ino,
            os.stat(pkg / "run" / "r.sock").st_ino) == before, \
        "the package, its run/ and the live socket are the same inodes"
    assert (pkg / "run.sh").read_text() == "old run.sh"
    assert (pkg / "app" / "vega" / "tag.py").read_text() == "old tag"
    assert (pkg / "gone-later").read_text() == "kept by the old package"
    assert not (pkg / "added-by-the-swap").exists()
    assert (pkg / "file-digests.json").read_text() == '{"new": 2}', \
        "the wrapper's digest cache is kept, as a rebuild keeps it"
    assert (pkg / "neo-cache" / "kernel.bin").read_text() == "compiled"
    assert not (tmp_path / "bak" / "run").exists(), "a socket is never copied"
    assert not _log(tmp_path).exists()


def test_a_kept_swap_leaves_the_new_package(tmp_path):
    pkg = _package(tmp_path)
    r = _swap(tmp_path, pkg, "undo_commit")
    assert r.returncode == 0, r.stderr
    assert (pkg / "run.sh").read_text() == "new run.sh"
    assert (pkg / "added-by-the-swap").exists()


def test_a_restore_without_its_backup_empties_nothing_and_stays_journalled(tmp_path):
    pkg = _package(tmp_path)
    r = _swap(tmp_path, pkg, f"rm -rf {tmp_path}/bak\nfalse")
    assert r.returncode == 1 and "ROLLBACK INCOMPLETE" in r.stderr, r.stderr
    assert (pkg / "run.sh").read_text() == "new run.sh", "nothing removed with no backup"
    assert (pkg / "run" / "r.sock").exists()
    assert "test -d" in _log(tmp_path).read_text(), "kept for the next replay"
