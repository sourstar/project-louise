"""deploy/reset-guard/reset_guard.py — after an ungraceful reset no backup is
deleted until the node has checked itself (operator, 2026-12-25; docs/notes/
ungraceful-reset.md). Run against a fake host: zfs, zpool, fuser, systemctl."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "reset_guard", Path(__file__).resolve().parent.parent / "deploy" / "reset-guard" / "reset_guard.py")
rg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rg)

CLEAN = b"the VM disk as it was on 12-22"
SNAP_22 = 1_766_361_600          # 2025-12-22T00:00Z, as `zfs list -p` gives it
SNAP_23 = SNAP_22 + 86_400


class Host:
    """The commands the guard runs, answered from this object's state."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.calls: list[list[str]] = []
        self.snaps = ["tank/backup/ssd3@auto-22", "tank/backup/ssd3/winvm@auto-22",
                      "tank/backup/ssd3@auto-23", "tank/backup/ssd3/winvm@auto-23"]
        self.held: set[tuple[str, str]] = set()
        self.system = "running"
        self.scrub_end = "scrub repaired 0B in 01:02:03 with 1 errors on Thu Dec 25 12:00:00 2026"
        self.errors = [str(tmp / "ssd3" / "winvm" / "storage" / "data.img")]
        self.open_files: set[str] = set()
        self.boot_id = "abcd1234-0000"
        self.freeing = 0

    def __call__(self, cmd: list[str]) -> tuple[int, str]:
        self.calls.append(cmd)
        c = cmd[:2]
        if cmd[:2] == ["systemctl", "is-system-running"]:
            return 0, self.system
        if cmd[0] == "systemctl" or cmd[0] == "journalctl" or cmd[0] == "notify":
            return 0, ""
        if cmd[0] == "cat":
            return 0, self.boot_id
        if c == ["zfs", "hold"]:
            if (cmd[2], cmd[3]) in self.held:
                return 1, f"cannot hold snapshot '{cmd[3]}': tag already exists on this dataset"
            self.held.add((cmd[2], cmd[3]))
            return 0, ""
        if c == ["zfs", "release"]:
            self.held.discard((cmd[2], cmd[3]))
            return 0, ""
        if c == ["zfs", "list"] and "snapshot" in cmd and "name,creation" in cmd:
            ds = cmd[-1]
            return 0, "".join(f"{s}\t{SNAP_22 if s.endswith('22') else SNAP_23}\n"
                              for s in self.snaps if s.split("@")[0] == ds)
        if c == ["zfs", "list"] and "snapshot" in cmd:
            root = cmd[-1]
            return 0, "\n".join(s for s in self.snaps if s.split("@")[0].startswith(root))
        if c == ["zfs", "list"]:
            root = cmd[-1]
            table = {"ssd3": str(self.tmp / "ssd3"), "ssd3/winvm": str(self.tmp / "ssd3" / "winvm"),
                     "tank/backup/ssd3": str(self.tmp / "backup"),
                     "tank/backup/ssd3/winvm": str(self.tmp / "backup" / "winvm")}
            return 0, "".join(f"{n}\t{m}\n" for n, m in table.items() if n == root or n.startswith(root + "/"))
        if c == ["zpool", "get"]:
            return 0, str(self.freeing if cmd[-2] == "freeing" else 2_000_000_000_000)
        if c == ["zpool", "wait"] and cmd[3] == "free":
            self.freeing = 0
            return 0, ""
        if c == ["zpool", "scrub"] or c == ["zpool", "wait"]:
            return 0, ""
        if cmd[0] in ("quiet", "resume"):
            return 0, ""
        if c == ["zpool", "status"]:
            out = f"  pool: {cmd[-1]}\n  scan: {self.scrub_end}\n"
            if "-v" in cmd and self.errors:
                out += "errors: Permanent errors have been detected in the following files:\n\n"
                out += "".join(f"        {e}\n" for e in self.errors)
            return 0, out
        if cmd[0] == "fuser":
            return (0 if cmd[-1] in self.open_files else 1), ""
        raise AssertionError(f"unexpected command {cmd}")


@pytest.fixture
def node(tmp_path):
    host = Host(tmp_path)
    damaged = tmp_path / "ssd3" / "winvm" / "storage" / "data.img"
    damaged.parent.mkdir(parents=True)
    damaged.write_bytes(b"\x00garbled\x00")
    os.utime(damaged, (SNAP_22 - 86_400, SNAP_22 - 86_400))        # written 12-21, never again
    for snap in ("auto-22", "auto-23"):
        copy = tmp_path / "backup" / "winvm" / ".zfs" / "snapshot" / snap / "storage" / "data.img"
        copy.parent.mkdir(parents=True)
        copy.write_bytes(CLEAN)
    cfg = {"log": str(tmp_path / "guard.log"), "state": str(tmp_path / "guard" / "state.json"),
           "notify": [["notify"]],
           "pool": [{"name": "ssd3", "scrub": True, "backup": "tank/backup/ssd3", "restore": "unchanged"}]}

    class Unreadable(rg.Guard):
        """auto-23's copy is damaged too: its read fails with EIO."""
        def read_whole(self, path):
            if "auto-23" in str(path):
                raise OSError(5, "Input/output error")
            return super().read_whole(path)
    guard = Unreadable(cfg, run=host, clock=lambda: "2026-12-25T12:00:00Z")
    return host, guard, damaged


def test_a_clean_stop_leaves_its_marker_and_the_next_boot_does_nothing(node):
    host, g, _ = node
    host.system = "stopping"
    g.stop()
    assert g.marker.exists()
    g.boot()
    assert not g.marker.exists() and not host.held
    assert not any(c[:2] == ["zpool", "scrub"] for c in host.calls)


def test_a_unit_stopped_by_hand_writes_no_marker(node):
    host, g, _ = node
    host.system = "running"
    g.stop()
    assert not g.marker.exists(), "else the next crash would read as a clean stop"


def test_an_ungraceful_boot_holds_every_backup_snapshot_before_anything_else(node):
    host, g, _ = node
    g.boot()
    assert {s for _t, s in host.held} == set(host.snaps)
    assert not any(c[0] == "zpool" for c in host.calls), "the holds come first; scrubs are the measures'"
    assert ["systemctl", "start", "--no-block", "louise-reset-guard-measures.service"] in host.calls
    assert g.load()["boots"]["abcd1234"]["open"] is True


def test_the_measures_scrub_restore_from_the_newest_clean_copy_and_release(node):
    host, g, damaged = node
    g.boot()
    g.measures()
    assert damaged.read_bytes() == CLEAN, "restored from auto-22: auto-23's copy did not read"
    aside = damaged.with_name("data.img.damaged-2026-12-25")
    assert aside.read_bytes() == b"\x00garbled\x00", "the damaged copy is kept, never deleted"
    f = g.load()["boots"]["abcd1234"]["files"][str(damaged)]
    assert f["status"] == "restored" and f["candidate"]["snapshot"] == "tank/backup/ssd3/winvm@auto-22"
    assert not host.held and g.load()["boots"]["abcd1234"]["open"] is False
    scrub = next(i for i, c in enumerate(host.calls) if c[:2] == ["zpool", "scrub"])
    holds = [i for i, c in enumerate(host.calls) if c[:2] == ["zfs", "hold"]]
    assert max(holds) < scrub


def test_a_file_written_since_the_snapshot_waits_for_the_operator(node):
    host, g, damaged = node
    os.utime(damaged, (SNAP_23 + 3600, SNAP_23 + 3600))
    g.boot()
    g.measures()
    assert damaged.read_bytes() == b"\x00garbled\x00", "nothing written since the snapshot may be lost unasked"
    assert host.held, "the holds stay while a decision is open"
    assert g.resolve(str(damaged), "restore") == 0
    assert damaged.read_bytes() == CLEAN and not host.held


def test_a_file_a_process_has_open_waits_and_can_be_left(node):
    host, g, damaged = node
    host.open_files.add(str(damaged))
    g.boot()
    g.measures()
    assert damaged.read_bytes() != CLEAN and host.held
    assert g.resolve(str(damaged), "leave") == 0
    assert damaged.read_bytes() != CLEAN and not host.held


def test_a_failed_scrub_keeps_the_holds(node):
    host, g, _ = node
    host.scrub_end = "scrub canceled on Thu Dec 25 12:00:00 2026"
    g.boot()
    g.measures()
    assert host.held and g.load()["boots"]["abcd1234"]["open"] is True
    assert "keep" in g.status() or "OPEN" in g.status()


def test_a_second_reset_during_the_measures_keeps_the_first_holds_and_both_end_together(node):
    host, g, damaged = node
    g.boot()
    host.boot_id = "ffff0000-1111"
    g.boot()                                         # reset again before any measure ran
    tags = {t for t, _s in host.held}
    assert tags == {"louise-reset-abcd1234", "louise-reset-ffff0000"}
    g.measures()
    assert not host.held
    assert all(not b["open"] for b in g.load()["boots"].values())


def test_no_damage_releases_after_the_scrub(node):
    host, g, _ = node
    host.errors = []
    g.boot()
    g.measures()
    assert not host.held


def test_a_forced_release_says_why(node):
    host, g, _ = node
    host.scrub_end = "scrub canceled"
    g.boot()
    g.measures()
    g.force_release("the operator restored by hand")
    assert not host.held
    assert "FORCED by the operator: the operator restored by hand" in Path(g.log_path).read_text()


def test_a_restore_mode_outside_the_three_is_refused():
    with pytest.raises(ValueError, match="restore is one of"):
        rg.Guard({"pool": [{"name": "ssd3", "restore": "yes"}]})


def test_the_shipped_file_parses_and_scrubs_ssd3_and_holds_every_replica():
    cfg = rg.load_config(Path(spec.origin).parent / "reset-guard.toml")
    g = rg.Guard(cfg)
    by = {p["name"]: p for p in g.pools}
    assert by["ssd3"]["scrub"] is True and by["ssd3"]["restore"] == "unchanged"
    assert all(p.get("backup") for p in g.pools), "every replica is held, scrubbed or not"


def test_the_scrub_waits_for_the_pools_frees_and_quiets_what_the_file_names(node):
    """München, 2026-12-25: a scrub beside 255 GB of async frees and the Met's
    writes issued ~1 % of the time. The frees first (`zpool wait -t free`),
    then the pool's `before_scrub`, the scrub, its `after_scrub` — even when
    the scrub fails to finish."""
    host, g, _ = node
    host.freeing = 255 * 2 ** 30
    g.pools[0]["before_scrub"] = [["quiet", "acquire-only"]]
    g.pools[0]["after_scrub"] = [["resume"]]
    g.boot()
    g.measures()
    order = [c[:4] for c in host.calls if c[0] in ("quiet", "resume") or c[:2] == ["zpool", "scrub"]
             or c[:4] == ["zpool", "wait", "-t", "free"]]
    assert order == [["zpool", "wait", "-t", "free"], ["quiet", "acquire-only"], ["zpool", "scrub", "ssd3"],
                     ["resume"]]
    log = Path(g.log_path).read_text()
    assert "255.0 GiB still being freed" in log and "GB/min" in log
