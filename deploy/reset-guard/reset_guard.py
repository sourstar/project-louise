#!/usr/bin/env python3
"""The node's measures after an UNGRACEFUL RESET (docs/notes/ungraceful-reset.md).

Operator, 2026-12-25: "upon start after an ungraceful reset of the node, take
some customizable safety measures ... no backup is deleted after an ungraceful
reset before the scrub and the possible restore are completed."

The host's half, like deploy/watchdog: a container cannot hold a snapshot,
start a scrub or see the boot before. Detection is systemd's own pattern, a
clean-stop marker written by `ExecStop` only while the system is stopping;
holds are ZFS's own `zfs hold`, which a retention run cannot get past.

    reset_guard.py boot       ExecStart: an ungraceful boot holds every backup snapshot
    reset_guard.py stop       ExecStop: the clean-stop marker, at shutdown only
    reset_guard.py measures   scrub, list, candidates, restores, release (resumable)
    reset_guard.py status
    reset_guard.py resolve FILE restore|leave
    reset_guard.py release --force --reason TEXT

Python 3.11 (TrueNAS SCALE's), the standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Callable

DEFAULT_CONFIG = Path(os.environ.get("RESET_GUARD_CONFIG", "/root/reset-guard/reset-guard.toml"))
MARKER = "clean-stop"
RESTORES = ("unchanged", "ask", "off")
CHUNK = 8 << 20

Runner = Callable[[list[str]], "tuple[int, str]"]


def _run(cmd: list[str]) -> tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Guard:
    def __init__(self, config: dict, *, run: Runner = _run, clock: Callable[[], str] = _now) -> None:
        self.cfg = config
        self.run = run
        self.clock = clock
        self.state_path = Path(config.get("state", "/root/reset-guard/state.json"))
        self.log_path = Path(config.get("log", "/root/measure/reset-guard.log"))
        self.marker = self.state_path.parent / MARKER
        self.pools: list[dict] = list(config.get("pool", []))
        for p in self.pools:
            if p.get("restore", "ask") not in RESTORES:
                raise ValueError(f"pool {p.get('name')}: restore is one of {RESTORES}, got {p.get('restore')!r}")
            if not p.get("name"):
                raise ValueError("every [[pool]] names its pool")

    # ---- state and words -------------------------------------------------
    def load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"boots": {}}

    def save(self, st: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def log(self, line: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(f"{self.clock()} {line}\n")
        print(line, flush=True)

    def notify(self, summary: str) -> None:
        for cmd in self.cfg.get("notify", []):
            rc, out = self.run([*cmd.split(), summary] if isinstance(cmd, str) else [*cmd, summary])
            if rc != 0:
                self.log(f"notify {cmd!r} failed ({rc}): {out.strip()[:200]}")

    # ---- detection -------------------------------------------------------
    def stop(self) -> int:
        """ExecStop: the marker only while the system is stopping, so a unit
        stopped by hand does not make the next crash read as a clean stop."""
        rc, out = self.run(["systemctl", "is-system-running"])
        if out.strip() != "stopping":
            self.log(f"stop: the system is {out.strip() or '?'}, not stopping: no clean-stop marker")
            return 0
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        self.marker.write_text(self.clock() + "\n", encoding="utf-8")
        return 0

    def install_marker(self) -> None:
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        self.marker.write_text(self.clock() + " install\n", encoding="utf-8")

    def evidence(self) -> dict:
        ev = {}
        rc, out = self.run(["journalctl", "-k", "-b", "0", "--no-pager", "-g", "reset reason"])
        ev["reset_reason"] = out.strip().splitlines()[-1] if rc == 0 and out.strip() else None
        rc, out = self.run(["journalctl", "-b", "-1", "-n", "1", "--no-pager", "-o", "short-iso"])
        ev["last_line_before"] = out.strip() if rc == 0 else None
        return ev

    def boot(self) -> int:
        st = self.load()
        if self.marker.exists():
            self.marker.unlink()
            self.log("boot: the last stop was clean")
            graceful = True
        else:
            graceful = False
            rc, out = self.run(["cat", "/proc/sys/kernel/random/boot_id"])
            boot_id = (out.strip() if rc == 0 and out.strip() else self.clock())[:8]
            tag = f"louise-reset-{boot_id}"
            b = st["boots"].setdefault(boot_id, {"at": self.clock(), "tag": tag, "holds": [],
                                                 "open": True, "failed": []})
            b["evidence"] = self.evidence()
            self.log(f"boot: UNGRACEFUL (no clean-stop marker); reason: {b['evidence'].get('reset_reason')}")
            self.hold(b)
            self.save(st)
            self.notify(f"Louise node: ungraceful reset; {len(b['holds'])} backup snapshot(s) held "
                        f"({tag}); scrub and checks follow")
        if any(b.get("open") for b in st["boots"].values()):
            self.run(["systemctl", "start", "--no-block", "louise-reset-guard-measures.service"])
            if graceful:
                self.log("boot: measures of an earlier reset are still open: resumed")
        return 0

    # ---- 1. holds --------------------------------------------------------
    def hold(self, b: dict) -> None:
        for p in self.pools:
            root = p.get("backup")
            if not root:
                continue
            rc, out = self.run(["zfs", "list", "-H", "-t", "snapshot", "-o", "name", "-r", root])
            if rc != 0:
                b["failed"].append(f"hold: cannot list {root}: {out.strip()[:200]}")
                self.log(b["failed"][-1])
                continue
            for snap in out.split():
                rc, msg = self.run(["zfs", "hold", b["tag"], snap])
                if rc == 0 or "tag already exists" in msg:
                    if snap not in b["holds"]:
                        b["holds"].append(snap)
                else:
                    b["failed"].append(f"hold {snap}: {msg.strip()[:200]}")
                    self.log(b["failed"][-1])
        self.log(f"hold: {len(b['holds'])} snapshot(s) held as {b['tag']}")

    def release(self, st: dict, *, why: str) -> None:
        for bid, b in st["boots"].items():
            if not b.get("open"):
                continue
            kept = []
            for snap in b["holds"]:
                rc, msg = self.run(["zfs", "release", b["tag"], snap])
                if rc != 0 and "no such tag" not in msg and "does not exist" not in msg:
                    kept.append(snap)
                    self.log(f"release {snap}: {msg.strip()[:200]}")
            b["holds"] = kept
            if not kept:
                b["open"] = False
                b["closed"] = self.clock()
                b["closed_why"] = why
        self.save(st)
        self.log(f"release: {why}")

    # ---- 2–5. the measures -----------------------------------------------
    def measures(self) -> int:
        st = self.load()
        opened = [b for b in st["boots"].values() if b.get("open")]
        if not opened:
            self.log("measures: nothing open")
            return 0
        for o in opened:                              # held again: a pool imported late, a hold that failed
            o["failed"] = [x for x in o.get("failed", []) if not x.startswith("hold")]
            self.hold(o)
        self.save(st)
        b = max(opened, key=lambda x: x["at"])        # the newest reset's checks cover the older ones
        pools = b.setdefault("pools", {})
        files = b.setdefault("files", {})
        for p in self.pools:
            name = p["name"]
            rec = pools.setdefault(name, {"scrub": "pending" if p.get("scrub") else "skipped"})
            if rec["scrub"] == "pending":
                self.save(st)
                rec["scrub"] = self.scrub(name, p)
                self.log(f"scrub {name}: {rec['scrub']}")
                if rec["scrub"] != "done":
                    b["failed"].append(f"scrub {name}: {rec['scrub']}")
                    continue
            if rec.get("listed") or rec["scrub"] not in ("done", "skipped"):
                continue
            # a pool not scrubbed still says what its reads already found damaged
            for path in self.permanent_errors(name):
                files.setdefault(path, {"pool": name, "status": "found"})
            rec["listed"] = True
            self.save(st)
        for path, f in files.items():
            if f["status"] != "found":
                continue
            p = next(x for x in self.pools if x["name"] == f["pool"])
            f["candidate"] = self.candidate(path, p)
            if f["candidate"] is None:
                f["status"] = "no candidate"
                self.log(f"{path}: damaged, no clean copy in {p.get('backup')}")
            else:
                f["status"] = self.decide(path, f, p)
            self.save(st)
        self.close_if_done(st, b)
        return 0

    def _freeing(self, pool: str) -> int | None:
        rc, out = self.run(["zpool", "get", "-Hp", "-o", "value", "freeing", pool])
        try:
            return int(out.strip()) if rc == 0 else None
        except ValueError:
            return None

    def _commands(self, pool: str, which: str, cmds: list) -> None:
        for cmd in cmds:
            argv = cmd.split() if isinstance(cmd, str) else list(cmd)
            rc, out = self.run(argv)
            self.log(f"scrub {pool}: {which} {' '.join(argv)!r} → {rc}" + (f": {out.strip()[:200]}" if rc else ""))

    def scrub(self, pool: str, p: dict | None = None) -> str:
        """THE FREES FIRST (München, 2026-12-25: ssd3's scrub stalled ~1.5 h at
        14.1 GB issued while the async frees of a 255 GB deletion took every
        txg, 70–80 s each under the Met's writes; once `freeing` was 0 and the
        writes stopped it moved 20 GB/min). ZFS's own `zpool wait -t free`
        waits for them; `before_scrub` / `after_scrub` (the pool's TOML)
        quiet the node's writers while it runs, as the operator sets them."""
        p = p or {}
        freeing = self._freeing(pool)
        if freeing:
            self.log(f"scrub {pool}: {freeing / 2 ** 30:.1f} GiB still being freed: the scrub waits for it")
            rc, out = self.run(["zpool", "wait", "-t", "free", pool])
            if rc != 0:
                self.log(f"scrub {pool}: the wait for frees failed ({out.strip()[:200]}): scrubbing anyway")
        self._commands(pool, "before", p.get("before_scrub", []))
        t0 = time.monotonic()
        try:
            rc, out = self.run(["zpool", "scrub", pool])
            if rc != 0 and "currently scrubbing" not in out:
                return f"failed to start: {out.strip()[:200]}"
            rc, out = self.run(["zpool", "wait", "-t", "scrub", pool])
            if rc != 0:
                return f"wait failed: {out.strip()[:200]}"
        finally:
            self._commands(pool, "after", p.get("after_scrub", []))
        rc, out = self.run(["zpool", "status", pool])
        if "scrub canceled" in out:
            return "canceled"
        if not re.search(r"scrub repaired .* with \d+ errors", out):
            return "unknown end"
        rc, alloc = self.run(["zpool", "get", "-Hp", "-o", "value", "allocated", pool])
        secs = max(time.monotonic() - t0, 1e-9)
        try:
            self.log(f"scrub {pool}: {int(alloc.strip()) / 1e9:.0f} GB in {secs / 60:.1f} min, "
                     f"{int(alloc.strip()) / 1e9 / (secs / 60):.1f} GB/min")
        except ValueError:
            pass
        return "done"

    def permanent_errors(self, pool: str) -> list[str]:
        rc, out = self.run(["zpool", "status", "-v", pool])
        lines = out.splitlines()
        try:
            i = next(n for n, ln in enumerate(lines) if "Permanent errors have been detected" in ln)
        except StopIteration:
            return []
        found = []
        for ln in lines[i + 1:]:
            s = ln.strip()
            if not s:
                continue
            if s.startswith("/"):
                found.append(s)
            else:
                self.log(f"scrub {pool}: an error not in a file path ({s}): reported, not restorable")
        return found

    def _datasets(self, pool_or_root: str) -> list[tuple[str, str]]:
        rc, out = self.run(["zfs", "list", "-H", "-o", "name,mountpoint", "-r", pool_or_root])
        return [tuple(ln.split("\t")[:2]) for ln in out.splitlines() if "\t" in ln] if rc == 0 else []

    def candidate(self, path: str, p: dict) -> dict | None:
        root = p.get("backup")
        if not root:
            return None
        ds = [(n, m) for n, m in self._datasets(p["name"]) if m.startswith("/")
              and (path == m or path.startswith(m.rstrip("/") + "/"))]
        if not ds:
            return None
        name, mount = max(ds, key=lambda x: len(x[1]))
        rel = os.path.relpath(path, mount)
        backup_ds = root + name[len(p["name"]):]
        mounts = dict(self._datasets(backup_ds))
        bmount = mounts.get(backup_ds)
        if not bmount or not bmount.startswith("/"):
            return None
        rc, out = self.run(["zfs", "list", "-H", "-p", "-t", "snapshot", "-o", "name,creation",
                            "-s", "creation", "-d", "1", backup_ds])
        snaps = [ln.split("\t") for ln in out.splitlines() if "\t" in ln] if rc == 0 else []
        for snap, created in reversed(snaps):
            copy = Path(bmount) / ".zfs" / "snapshot" / snap.split("@", 1)[1] / rel
            try:
                digest, size = self.read_whole(copy)
            except OSError as e:
                self.log(f"{path}: {snap} does not read clean ({e.__class__.__name__}: {e}): older one tried")
                continue
            return {"snapshot": snap, "copy": str(copy), "sha256": digest, "size": size,
                    "created": int(created)}
        return None

    def read_whole(self, path: Path) -> tuple[str, int]:
        h, n = hashlib.sha256(), 0
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                h.update(chunk)
                n += len(chunk)
        return h.hexdigest(), n

    def in_use(self, path: str) -> bool:
        rc, _ = self.run(["fuser", "-s", path])
        return rc == 0

    def decide(self, path: str, f: dict, p: dict) -> str:
        mode = p.get("restore", "ask")
        c = f["candidate"]
        if mode == "off":
            self.log(f"{path}: candidate {c['snapshot']} (restore off): waits for `resolve`")
            return "asked"
        if mode == "unchanged":
            try:
                mtime = os.stat(path).st_mtime
            except OSError:
                mtime = None
            if mtime is not None and mtime < c["created"] and not self.in_use(path):
                return self.restore(path, f)
            why = ("written since the snapshot" if mtime is not None and mtime >= c["created"]
                   else "open by a process" if mtime is not None else "unreadable metadata")
            self.log(f"{path}: candidate {c['snapshot']}, not restored automatically ({why}): waits for `resolve`")
            self.notify(f"Louise node: {path} damaged; restore from {c['snapshot']} waits for your yes ({why})")
            return "asked"
        self.log(f"{path}: candidate {c['snapshot']}: waits for `resolve`")
        self.notify(f"Louise node: {path} damaged; restore from {c['snapshot']} waits for your yes")
        return "asked"

    def restore(self, path: str, f: dict) -> str:
        c = f["candidate"]
        dst = Path(path)
        tmp = dst.with_name(f".{dst.name}.reset-guard.part")
        h = hashlib.sha256()
        with open(c["copy"], "rb") as src, open(tmp, "wb") as out:
            while chunk := src.read(CHUNK):
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != c["sha256"]:
            tmp.unlink()
            self.log(f"{path}: the copy from {c['snapshot']} read differently the second time: not restored")
            return "asked"
        shutil.copystat(c["copy"], tmp)
        try:
            st = os.stat(dst)
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
        aside = dst.with_name(f"{dst.name}.damaged-{self.clock()[:10]}")
        os.replace(dst, aside)                     # never deleted: that is the operator's, with its size
        os.replace(tmp, dst)
        f["aside"] = str(aside)
        self.log(f"{path}: restored from {c['snapshot']} (sha256 {c['sha256'][:12]}…); the damaged copy "
                 f"is {aside}, kept until the operator deletes it")
        return "restored"

    def close_if_done(self, st: dict, b: dict) -> None:
        pools = b.get("pools", {})
        files = b.get("files", {})
        waiting = [p for p, f in files.items() if f["status"] in ("found", "asked")]
        unscrubbed = [n for n, r in pools.items() if r["scrub"] == "pending"]
        if b.get("failed") or waiting or unscrubbed:
            self.save(st)
            self.log(f"measures: holds kept — failed {len(b.get('failed', []))}, waiting on the operator "
                     f"{len(waiting)}, scrubs pending {len(unscrubbed)}")
            return
        self.release(st, why=f"scrubs done, {len(files)} damaged file(s) restored or decided")
        self.notify(f"Louise node: checks after the reset done; {len(files)} damaged file(s); holds released")

    # ---- the operator's -------------------------------------------------
    def resolve(self, path: str, how: str) -> int:
        st = self.load()
        for b in st["boots"].values():
            f = b.get("files", {}).get(path)
            if b.get("open") and f and f["status"] in ("asked", "found"):
                if how == "restore":
                    if not f.get("candidate"):
                        print(f"{path}: no candidate to restore from", file=sys.stderr)
                        return 2
                    f["status"] = self.restore(path, f)
                else:
                    f["status"] = "left"
                    self.log(f"{path}: left as it is, by the operator")
                self.close_if_done(st, b)
                return 0
        print(f"{path}: nothing waits on a decision for it", file=sys.stderr)
        return 2

    def force_release(self, reason: str) -> int:
        st = self.load()
        self.release(st, why=f"FORCED by the operator: {reason}")
        return 0

    def status(self) -> str:
        st = self.load()
        lines = [f"clean-stop marker: {'present' if self.marker.exists() else 'absent'}"]
        for bid, b in sorted(st["boots"].items(), key=lambda x: x[1]["at"]):
            lines.append(f"reset {bid} at {b['at']}: {'OPEN' if b.get('open') else 'closed ' + b.get('closed', '')}"
                         f", {len(b['holds'])} hold(s) {b['tag']}")
            for n, r in b.get("pools", {}).items():
                lines.append(f"  scrub {n}: {r['scrub']}")
            for p, f in b.get("files", {}).items():
                c = f.get("candidate")
                lines.append(f"  {p}: {f['status']}" + (f" (from {c['snapshot']})" if c else ""))
            for x in b.get("failed", []):
                lines.append(f"  failed: {x}")
        return "\n".join(lines)


def load_config(path: Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="reset_guard.py")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("boot", "stop", "measures", "status", "install-marker"):
        sub.add_parser(c)
    r = sub.add_parser("resolve")
    r.add_argument("file")
    r.add_argument("how", choices=("restore", "leave"))
    rel = sub.add_parser("release")
    rel.add_argument("--force", action="store_true", required=True)
    rel.add_argument("--reason", required=True)
    a = ap.parse_args(argv)
    g = Guard(load_config(a.config))
    if a.cmd == "boot":
        return g.boot()
    if a.cmd == "stop":
        return g.stop()
    if a.cmd == "measures":
        return g.measures()
    if a.cmd == "install-marker":
        g.install_marker()
        return 0
    if a.cmd == "resolve":
        return g.resolve(a.file, a.how)
    if a.cmd == "release":
        return g.force_release(a.reason)
    print(g.status())
    return 0


if __name__ == "__main__":
    sys.exit(main())
