"""AN OOM KILL IS NOT RELAUNCHED UNTIL ITS CAUSE IS KNOWN (operator,
2026-11-19, verbatim: "the very first time a worker is killed because of
OOM, it is not relauched until the cause has been determined or diagnostics
has been added"; CLAUDE.md, after 43 OOM kills of the worker in one day,
each restart meeting the same 180 MB EUR-Lex acts). The operator chose "A":
the worker stays down.

THE HOLD is `<LOUISE_ROOT>/state/oom-hold.json`, written the first time the
kernel kills for memory in the worker's cgroup:
  - the worker's main process: by its guard (app/node/worker_guard.py), the
    container's command, which runs the worker as its child and sees it end
    by SIGKILL while the cgroup's `memory.events` `oom_kill` rose — a
    process killed by SIGKILL writes nothing of its own;
  - one of its pool children, or any other process in its cgroup: by the
    worker's watcher (`watch`), which reads the same counter, writes the
    hold with what the parse pool had in flight, and stops the worker with
    EXIT_HELD.
While it is present the guard starts no worker and says why. It is lifted
by `louise node release-oom --cause TEXT` (the cause determined: what it was
processing, the measured peak) or `--diagnostic TEXT` (what was added that
will name it the next time); the hold and its release are kept, one line
each, in `state/oom-holds.jsonl`. The operator passes have their own,
beside their supervisor's hold file (deploy/supervise-pass.sh).

Standardised alternative, not taken: Kubernetes' CrashLoopBackOff restarts
a container it killed for memory with a growing delay, which is the
behaviour the operator ruled out — the restart met the same document each
time; systemd's `OOMPolicy=stop` stops a unit the kernel killed for memory
and leaves it down, which is this, for a unit rather than a container.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

HOLD_FILE = "oom-hold.json"
LOG_FILE = "oom-holds.jsonl"
#: the worker's exit when it stopped itself because of a memory kill in its
#: cgroup (EX_TEMPFAIL): its guard keeps it down
EXIT_HELD = 75
CGROUP_DIR = "/sys/fs/cgroup"


def _state_dir() -> Path:
    from ..store import config
    return config.louise_root() / "state"


def state_dir() -> Path:
    """Where the hold and the worker's own traces are kept (`<root>/state`)."""
    return _state_dir()


def path() -> Path:
    return _state_dir() / HOLD_FILE


def _event(name: str, cgroup: str | None = None) -> int | None:
    try:
        for line in Path(cgroup or CGROUP_DIR, "memory.events").read_text(encoding="ascii").splitlines():
            key, _, value = line.partition(" ")
            if key == name:
                return int(value)
    except (OSError, ValueError):
        return None
    return None


def oom_kills(cgroup: str | None = None) -> int | None:
    """The cgroup's `memory.events` `oom_kill`: how many processes the kernel
    killed in it for memory; None where it does not read (no cgroup v2)."""
    return _event("oom_kill", cgroup)


def memory_peak(cgroup: str | None = None) -> int | None:
    try:
        return int(Path(cgroup or CGROUP_DIR, "memory.peak").read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def held() -> dict[str, Any] | None:
    """The hold in force, or None."""
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def hold(kind: str, details: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    """Record the hold — the FIRST kill's: a hold already in force is kept,
    since the first is the one whose cause is owed. Atomic."""
    have = held()
    if have is not None:
        return have
    rec = {"kind": kind, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now)),
           **details}
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rec, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    _log({"held": rec})
    return rec


def release(*, cause: str | None = None, diagnostic: str | None = None,
            now: float | None = None) -> dict[str, Any]:
    """Lift the hold, naming which: the cause determined, or the diagnostic
    added. Exactly one of them, in words."""
    if bool(cause) == bool(diagnostic):
        raise ValueError("a release names the cause determined (--cause) or the diagnostic added "
                         "(--diagnostic), one of them, in words")
    rec = held()
    if rec is None:
        raise ValueError("no OOM hold is in force on this node")
    entry = {"released": rec, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now)),
             **({"cause": cause} if cause else {"diagnostic": diagnostic})}
    _log(entry)
    path().unlink(missing_ok=True)
    return entry


def _log(entry: dict[str, Any]) -> None:
    p = _state_dir() / LOG_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")


def describe(rec: dict[str, Any]) -> str:
    """The hold in plain words, for the guard's line and `node show`."""
    what = {"worker": "the worker's main process", "cgroup": "a process in the worker's memory cgroup "
            "(a parse-pool child, a check, a derivation)"}.get(rec.get("kind"), str(rec.get("kind")))
    peak = rec.get("memory_peak")
    who = said(rec.get("killed"))
    from ..format import memory_trace
    trace = memory_trace.said(rec.get("main_trace"))
    climb = series_said(rec.get("cgroup_series"))
    return (f"HELD since {rec.get('at')}: the kernel killed {what} for memory"
            + (f" (the cgroup's peak {peak / 2 ** 30:.1f} GB)" if isinstance(peak, int) else "")
            + (f" — {who}" if who else "")
            + (f". Its memory: {trace}" if trace else "")
            + (f". {climb[0].upper()}{climb[1:]}" if climb else "")
            + "; not relaunched until the cause is known (operator, 2026-11-19). Release with "
              "`louise node release-oom --cause \"…\"` or `--diagnostic \"…\"`; what it was doing is in "
            + str(path()))


# WHICH PROCESS, AND WHAT IT HELD (the lessons of EUR-Lex5.next, row A5): a
# kill's words — "not computed again until the cause is known" — fell on
# EVERY row of the batch in flight, and the two units that carried them were
# bystanders of 256 MiB each (measured). The hold already records the parts
# in flight and two samples of the cgroup's processes; `victim` reads the
# killed one off them, and `said` puts it in words for the hold, the guard's
# line and each row's deferral.

#: a process the kernel killed ends by SIGKILL
SIGKILLED = -9


def victim(details: dict[str, Any]) -> dict[str, Any] | None:
    """The process the kernel killed and the part it held, from what a hold
    records (`in_flight`, `processes_before`, `processes_now`); None where
    nothing says. In order of certainty:

      1. CERTAIN — a part in flight whose OWN process ended by SIGKILL: a
         large part has a process of its own, and `parallel.in_flight` reads
         its exit code. Every other part in flight is then a bystander.
      2. LIKELY — the process of the watcher's last sample that is gone now,
         the largest of them: the kernel kills the process with the highest
         badness, which among the pool's children is the one holding the most
         memory. With its part where that pid is a large part's; a child of
         the shared pool otherwise, whose part is one of those in flight and
         is not known (a broken pool ends its other children too, so "gone"
         alone names nobody)."""
    parts = [p for p in details.get("in_flight") or [] if isinstance(p, dict)]
    own = sorted((p for p in parts if p.get("exitcode") == SIGKILLED), key=lambda p: -(p.get("bytes") or 0))
    if own:
        part = own[0]
        return {"certain": True, "pid": part.get("pid"), "part": _part_of(part), "others_killed": len(own) - 1}
    before = details.get("processes_before") or {}
    now = {p.get("pid") for p in details.get("processes_now") or [] if isinstance(p, dict)}
    me = os.getpid()
    gone = sorted((p for p in before.get("processes") or []
                   if isinstance(p, dict) and p.get("pid") not in now and p.get("pid") != me),
                  key=lambda p: -(p.get("rss_anon") or 0))
    if not gone:
        return None
    dead = gone[0]
    part = next((p for p in parts if p.get("pid") is not None and p.get("pid") == dead.get("pid")), None)
    return {"certain": False, "pid": dead.get("pid"), "rss_anon": dead.get("rss_anon"),
            "sampled_at": before.get("at"), "part": _part_of(part) if part else None,
            "in_flight": len(parts), "pool": dead.get("pool"),
            # its session and parent, for a kill an owner holds itself (`owner_of`)
            **{k: dead[k] for k in ("sid", "ppid", "oom_score_adj") if dead.get(k) is not None}}


def _part_of(part: dict[str, Any]) -> dict[str, Any]:
    return {k: part.get(k) for k in ("collection", "kind", "rows", "bytes", "estimated_peak", "uids", "large")}


def _mib(n: Any) -> str:
    return f"{n / 2 ** 20:,.0f} MiB" if isinstance(n, int) else "size not read"


def said(v: dict[str, Any] | None) -> str:
    """`victim`'s answer in words; "" for None."""
    if not v:
        return ""
    part = v.get("part")
    held = ""
    if part:
        uids = [u[0] for u in part.get("uids") or [] if u and u[0]]
        held = (f"{part.get('kind') or 'a part'} of {part.get('collection')}: "
                f"{', '.join(map(str, uids[:3])) or 'its rows'}"
                f"{' and others' if (part.get('rows') or 0) > 3 else ''}, {_mib(part.get('bytes'))} of text, "
                f"estimated peak {_mib(part.get('estimated_peak'))}")
    if v.get("certain"):
        more = v.get("others_killed") or 0
        return (f"the process killed is pid {v.get('pid')}, the large part's own ({held}); every other "
                f"part in flight is a bystander" + (f" ({more} more large part(s) were killed too)" if more else ""))
    was = f"pid {v.get('pid')}, {_mib(v.get('rss_anon'))} anonymous at the last sample ({v.get('sampled_at')})"
    if part:
        return f"the process killed is most likely {was}, the large part's own ({held})"
    pool = v.get("pool")
    if pool and pool != "the parse pool":
        # named by its pool (or by none): not assumed to be the shared pool's
        return f"the process killed is most likely {was}, {pool}"
    return (f"the process killed is most likely {was}, a child of the shared pool: which of the "
            f"{v.get('in_flight')} part(s) in flight it held is not known")


#: the victim as read at the first kill this process saw (`killed`)
_victim: dict[str, Any] | None = None


def victim_seen() -> dict[str, Any] | None:
    """The killed process as this process read it when it first saw the
    kill, while the parts were still in flight; None before, or unread."""
    return _victim


def _read_victim(cgroup: str | None = None) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """`victim` as read now, and every process of the last sample gone since."""
    try:
        from . import parallel
        before, now = last_sample(), processes(cgroup)
        v = victim({"in_flight": parallel.in_flight(), "processes_before": before, "processes_now": now})
        alive = {p.get("pid") for p in now}
        gone = [p for p in before.get("processes") or []
                if isinstance(p, dict) and p.get("pid") not in alive and p.get("pid") != os.getpid()]
        return v, gone
    except Exception:   # noqa: BLE001 — the hold and the stop never wait on this reading
        return None, []


# A KILL ITS OWNER HOLDS ITSELF (2026-12-18, wikipedia-nemo's scheduled check:
# the kernel killed it at 18.8 GiB at 03:15:34Z, and the worker's watcher,
# reading the cgroup's counter, stopped EVERY stage of the node for 14 min —
# the check's kill held as the worker's). A process the worker runs as a
# child of its own and holds itself on a memory kill — the scheduled check
# (app/node/scheduled_checks.py, a session of its own), an update pass (app/hold/
# update.py `run_child`) — is registered here while it lives (`own`). A kill
# whose victim is that process, a process of its session or a child of it is
# THAT OWNER'S to hold: it is not run again until released, by its own
# record, as the rule asks (CLAUDE.md, "AN OOM KILL IS NOT RELAUNCHED UNTIL
# ITS CAUSE IS KNOWN"). The worker writes no hold, says it in one line, kept
# in the hold log, and goes on; its baseline moves past that kill, so the
# next one is read again. Where the reading is not sure — a part of the
# worker's own ended by SIGKILL, the owner's own process ended another way,
# or several kills at once and one of the processes gone is not the owner's
# — the worker holds, as before.
# THE STANDARD: systemd's per-unit OOMPolicy= — a unit's own OOM kill stops
# that unit, never the manager. Its exact form here, a cgroup of each child's
# own, needs the container's cgroup delegated (app/engines/parallel.py).
#: how long an owner's entry outlives its process: the watcher reads every 5 s
OWNED_GRACE_S = 60.0
_owned: dict[int, dict[str, Any]] = {}


def own(pid: int, what: str, *, exit_of: Callable[[], int | None] | None = None) -> None:
    """`pid` — with its session and its children — is `what`'s, which holds
    its own memory kill; `exit_of` reads its exit code where it can."""
    with _lock:
        _owned[int(pid)] = {"what": what, "exit_of": exit_of, "ended": None}


def disown(pid: int, *, now: float | None = None) -> None:
    """`pid` ended: its entry stays OWNED_GRACE_S for a watcher that reads
    the kill after the owner saw it."""
    t = time.monotonic() if now is None else now
    with _lock:
        if int(pid) in _owned:
            _owned[int(pid)]["ended"] = t
        for k in [k for k, e in _owned.items() if e["ended"] is not None and t - e["ended"] > OWNED_GRACE_S]:
            del _owned[k]


def _owner_entry(p: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    for key in (p.get("pid"), p.get("sid"), p.get("ppid")):
        if isinstance(key, int) and key in _owned:
            return key, _owned[key]
    return None


def owner_of(v: dict[str, Any] | None, gone: list[dict[str, Any]], kills: int) -> str | None:
    """Whose kill this is, where an owner holds it itself (`own`): its words;
    None where it is the worker's to hold."""
    if not v or v.get("certain"):
        return None
    with _lock:
        hit = _owner_entry(v)
        if hit is None:
            return None
        key, entry = hit
        if kills > 1 and any(_owner_entry(p) is None for p in gone):
            return None                 # several kills, and one of the gone is not an owner's
    if key == v.get("pid") and entry.get("exit_of") is not None:
        try:
            code = entry["exit_of"]()
        except Exception:   # noqa: BLE001 — unread is not a no
            code = None
        if code is not None and code != SIGKILLED:
            return None                 # the owner's process ended another way
    return entry["what"]


#: the kills owners held themselves, as this process read them
_owned_kills: list[dict[str, Any]] = []


def owned_kills() -> list[dict[str, Any]]:
    return list(_owned_kills)


# THE PROCESS'S BASELINE: the counter as this process first read it — at its
# first pool, or at the worker's watcher — and the handler the worker set.
# A pool that sees a child die (BrokenProcessPool) asks `killed()` at once:
# the kill is then known before anything is computed again, not 5 s later.
_lock = threading.Lock()
#: one thread reads a kill and decides whose it is (`killed`)
_decide = threading.Lock()
_base: dict[str, int | None] = {}
_handler: Callable[[int, int], None] | None = None
_fired: tuple[int, int] | None = None


def baseline(cgroup: str | None = None) -> int | None:
    """The cgroup's `oom_kill` as this process first read it."""
    key = cgroup or CGROUP_DIR
    with _lock:
        if key not in _base:
            _base[key] = oom_kills(key)
        return _base[key]


def on_kill(handler: Callable[[int, int], None] | None) -> None:
    """What the first kill does in this process (the worker: hold and stop);
    with none, `killed()` only answers, and the pass's exit says it."""
    global _handler
    _handler = handler


def killed(cgroup: str | None = None) -> tuple[int, int] | None:
    """(before, after) once the cgroup's `oom_kill` has risen past this
    process's baseline, else None. The first time it has, the handler runs —
    once, whichever thread asked."""
    global _fired, _victim
    base = baseline(cgroup)
    if base is None:
        return None
    if _fired is not None:
        return _fired
    now = oom_kills(cgroup)
    if now is None or now <= base:
        return None
    with _decide:               # one reading of each kill, whichever thread asked
        if _fired is not None:
            return _fired
        base, now = baseline(cgroup), oom_kills(cgroup)
        if base is None or now is None or now <= base:
            return None         # an owner's kill, read meanwhile by another thread
        v, gone = _read_victim(cgroup)     # FIRST, while its parts are still in flight
        whose = owner_of(v, gone, now - base)
        if whose is not None:
            with _lock:
                _base[cgroup or CGROUP_DIR] = now
            seen = {"oom_kill": [base, now], "owner": whose, "killed": v,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "memory_peak": memory_peak(cgroup)}
            _owned_kills.append(seen)
            try:
                _log({"owned_kill": seen})
            except OSError:
                pass
            print(f"[oom] the kernel killed {whose} for memory (oom_kill {base} -> {now}; {said(v)}): "
                  f"its owner holds it, not run again until released; the worker goes on",
                  file=sys.stderr, flush=True)
            return None
        _victim = v
        with _lock:
            _fired = (base, now)
            handler = _handler
    if handler is not None:
        handler(base, now)
    return _fired


def _reset() -> None:
    """Tests: forget the baseline, the handler, the kill seen and the samples."""
    global _handler, _fired, _victim
    with _lock:
        _base.clear()
        _handler = None
        _fired = None
        _victim = None
        _sample.clear()
        _series.clear()
        _owned.clear()
        _owned_kills.clear()


#: the processes sampled last, for a hold: which one held what (2026-11-20:
#: nine kills, and which were the main process and which its children was
#: read off the kernel's log by hand)
_sample: dict[str, Any] = {}


def processes(cgroup: str | None = None, *, proc: str = "/proc") -> list[dict[str, Any]]:
    """Every process of the cgroup (`cgroup.procs`) with its anonymous memory
    (RssAnon), its `oom_score_adj` and its command line's first words,
    largest first; [] where the cgroup does not list them."""
    try:
        pids = [int(x) for x in Path(cgroup or CGROUP_DIR, "cgroup.procs").read_text(encoding="ascii").split()]
    except (OSError, ValueError):
        return []
    out = []
    for pid in pids:
        try:
            status = Path(proc, str(pid), "status").read_text(encoding="ascii", errors="replace")
            anon = next((int(line.split()[1]) * 1024 for line in status.splitlines()
                         if line.startswith("RssAnon:")), None)
            adj = int(Path(proc, str(pid), "oom_score_adj").read_text(encoding="ascii").strip())
            cmd = Path(proc, str(pid), "cmdline").read_bytes().split(b"\0")
        except (OSError, ValueError):
            continue                        # gone meanwhile
        try:
            comm = Path(proc, str(pid), "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            comm = ""
        ppid = sid = None
        try:                            # after the command's ")": state, ppid, pgrp, session
            stat = Path(proc, str(pid), "stat").read_bytes()
            fields = stat[stat.rindex(b")") + 2:].split()
            ppid, sid = int(fields[1]), int(fields[3])
        except (OSError, ValueError, IndexError):
            pass
        out.append({"pid": pid, "rss_anon": anon, "oom_score_adj": adj,
                    "cmd": " ".join(c.decode("utf-8", "replace") for c in cmd[:4] if c)[:120],
                    "comm": comm, "pool": pool_of(pid, comm), "ppid": ppid, "sid": sid})
    return sorted(out, key=lambda p: -(p["rss_anon"] or 0))


#: WHICH POOL A PROCESS IS, by the name its pool gave it (`parallel.name_process`;
#: 2026-12-03: at the 05:31Z kill ten children at 0.44-0.58 GB could not be
#: placed). The kernel's own OOM table prints the same name for every task.
POOL_OF_COMM = {
    "louise-parse": "the parse pool",
    "louise-lane": "a large part's own process",
    "louise-pass": "a pass's pool",
    "louise-lance": "a Lance child",
    "louise-write": "a records build's part writers",
    "louise-wd-pack": "a wikidata pack pass",
    "louise-index": "a reading's year index",
    "louise-count": "Wikisource readings' counts",
    "louise-relocate": "a relocation's pool",
    "louise-claims": "a claim index's child",
    "louise-places": "a place index's child",
    "louise-method": "an annotation method's child",
    "louise-preview": "a figure preview's child",
    "louise-child": "a child no pool named (it watches its parent)",
}


def pool_of(pid: int, comm: str) -> str:
    """The pool a process of the cgroup is: by its name; "the main process"
    for this one; "not named by a pool (<comm>)" otherwise."""
    if pid == os.getpid():
        return "the main process"
    return POOL_OF_COMM.get(comm) or f"not named by a pool ({comm or 'name not read'})"


#: the memory.stat lines a sample keeps (cgroup v2, kernel docs
#: cgroup-v2.rst "memory.stat"): what the kernel counts against the limit
#: beside the processes' anonymous memory
STAT_KEYS = ("anon", "file", "file_dirty", "file_writeback", "active_file", "inactive_file", "kernel",
             "kernel_stack", "pagetables", "sock", "shmem")


def memory_stat(cgroup: str | None = None) -> dict[str, int]:
    """The cgroup's `memory.current` and the `memory.stat` lines of
    STAT_KEYS, in bytes; {} where they do not read.

    WHY (2026-12-03, the third worker hold): the memory watcher yields and
    releases on `anon` over 21.0 of 24 GiB, and said nothing in the 15
    minutes before the kill — whether anon never crossed its line or memory
    the kernel counts beside it (dirty pages of the pack pass's writes, the
    kernel's own) filled the cap could not be told. Each sample now says."""
    base = Path(cgroup or CGROUP_DIR)
    out: dict[str, int] = {}
    try:
        out["current"] = int((base / "memory.current").read_text(encoding="ascii").strip())
        for line in (base / "memory.stat").read_text(encoding="ascii").splitlines():
            key, _, value = line.partition(" ")
            if key in STAT_KEYS:
                out[key] = int(value)
    except (OSError, ValueError):
        return out
    return out


def _pool_now() -> dict[str, Any]:
    """What the parse pool held at a sample: its reservations, and the parts
    in flight by collection and kind (a preparation included)."""
    try:
        from . import parallel
        parts = parallel.in_flight()
        by: dict[str, int] = {}
        for part in parts:
            k = f"{part.get('collection')}:{part.get('kind')}"
            by[k] = by.get(k, 0) + 1
        # who holds the reservations, oldest first (2026-12-08: 11.0 GiB
        # reserved, 0.0 held, and nothing said whose)
        return {"reserved": parallel.reserved(), "in_flight": len(parts), "in_flight_by": by,
                "reservations": parallel.reservations()[:12]}
    except Exception:   # noqa: BLE001 — a sample never fails the watcher
        return {}


def last_sample() -> dict[str, Any]:
    """The watcher's last sample: when, and `processes()` then."""
    return dict(_sample)


# THE CGROUP'S CLIMB, WRITTEN DOWN AS IT GOES (operator, 2026-12-09: "Make it
# part of RAGE", of the watcher München had put by hand beside the wikidata
# retry). The watcher's sample lived in this process alone: a kill of the
# MAIN process took it, and the guard's hold then had the main process's own
# trace (app/format/memory_trace.py) but not what the cgroup and the pool's
# children did. Each sample now also goes, compact, into a ring of the last
# SERIES_KEPT written to `state/memory-cgroup.json` (a temporary file and a
# rename), which every hold carries as `cgroup_series` and `describe` reads
# for the highest. The operator passes keep theirs in their supervisor's
# <name>.mem.log (deploy/supervise-pass.sh).
SERIES_FILE = "memory-cgroup.json"
#: ten minutes at the watcher's 5 s
SERIES_KEPT = 120
_series: deque = deque(maxlen=SERIES_KEPT)


def memory_max(cgroup: str | None = None) -> int | None:
    """The cgroup's `memory.max` in bytes; None for "max" or where it does not read."""
    try:
        got = Path(cgroup or CGROUP_DIR, "memory.max").read_text(encoding="ascii").strip()
    except OSError:
        return None
    return int(got) if got.isdigit() else None


def compact(sample: dict[str, Any], cap: int | None) -> dict[str, Any]:
    """A watcher's sample as the series keeps it: the cgroup's memory against
    its cap, the largest four processes by pool, and what the pool held."""
    mem = sample.get("memory") or {}
    pool = sample.get("pool") or {}
    return {"at": sample.get("at"), "current": mem.get("current"), "max": cap,
            **{k: mem.get(k) for k in ("anon", "file", "file_dirty", "kernel")},
            "top": [[p.get("comm"), p.get("pid"), p.get("rss_anon")] for p in (sample.get("processes") or [])[:4]],
            "in_flight_by": pool.get("in_flight_by"), "reserved": pool.get("reserved")}


def series_now() -> list[dict[str, Any]]:
    """The series as this process holds it (a hold the worker writes itself)."""
    with _lock:
        return list(_series)


def series_read(state: Path | None = None) -> list[dict[str, Any]]:
    """The series as the watcher last wrote it (a hold its guard writes); []
    where nothing was written."""
    try:
        got = json.loads(((state or _state_dir()) / SERIES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return got.get("samples") or [] if isinstance(got, dict) else []


def _series_add(sample: dict[str, Any], cap: int | None) -> None:
    with _lock:
        _series.append(compact(sample, cap))
        samples = list(_series)
    try:
        p = _state_dir() / SERIES_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "samples": samples}, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                        # a full disk never stops the watcher


def _gib(n: Any) -> str:
    return f"{n / 2 ** 30:.2f} GiB" if isinstance(n, int) else "?"


def series_said(samples: list[dict[str, Any]] | None) -> str:
    """The series in words, for a hold: its highest sample against the cap,
    what held it, and where the last one stood. "" where there is none."""
    rows = [s for s in samples or [] if isinstance(s, dict) and isinstance(s.get("current"), int)]
    if not rows:
        return ""
    top, end = max(rows, key=lambda s: s["current"]), rows[-1]

    def one(s: dict[str, Any]) -> str:
        who = ", ".join(f"{c} {pid} {_gib(anon)}" for c, pid, anon in (s.get("top") or [])[:2])
        held = ", ".join(f"{k} {v}" for k, v in (s.get("in_flight_by") or {}).items())
        return (f"{_gib(s['current'])} of {_gib(s.get('max'))} at {s.get('at')} (anon {_gib(s.get('anon'))}, "
                f"dirty {_gib(s.get('file_dirty'))}" + (f"; largest {who}" if who else "")
                + (f"; in flight {held}" if held else "") + ")")
    return (f"the cgroup's highest sample {one(top)}"
            + ("" if top is end else f", its last {one(end)}")
            + f" — {len(rows)} sample(s) since {rows[0].get('at')}")


def watch(stop, handler: Callable[[int, int], None], *, every_s: float = 5.0,
          cgroup: str | None = None) -> None:
    """The worker's watcher thread: `handler(before, after)` the first time
    the cgroup's `oom_kill` rises past this process's baseline (`killed`,
    which a pool asks too, at a child's death); returns then, or at `stop`.
    Every `every_s` it samples the cgroup's processes (`processes`), so the
    hold says which held what just before the kill. Where the counter does
    not read, it watches nothing."""
    on_kill(handler)
    if baseline(cgroup) is None:
        return
    cap = memory_max(cgroup)
    while not stop.wait(every_s):
        if killed(cgroup) is not None:
            return
        _sample.update({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "processes": processes(cgroup), "memory": memory_stat(cgroup), "pool": _pool_now()})
        _series_add(_sample, cap)
