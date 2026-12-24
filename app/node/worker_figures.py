"""THE FIGURES KEEPER: the worker embeds a collection's images as it embeds its
text (operator, 2026-12-24: "also make the image embedding checkable in the
grow profile and embedded via a worker as the text"; docs/notes/figures-embed-
stage.md). Until then images were embedded only by `hold figures embed` by
hand, and nothing started it again: on 12-18 the passes stood down for embed
off and the Louvre stayed at 27,635 of 36,635, the Met at 20,490 of 186,775.

WHAT RUNS is the operator's command, unchanged — `louise hold figures embed
<name>` in a process of its own (`update.run_child`, the update keeper's child
and what deploy/supervise-pass.sh runs): its gate per answer, its faults, its
moves, its commit every 256, its lease (FIGURES_LOCK, so a pass by hand and the
keeper's exclude each other). The keeper decides only WHEN (wrap, do not
rewrite; CLAUDE.md).

ONE COLLECTION AT A TIME: the figure load answers one image a request
(`parallel: 1`, figure-embeddings.md D8), so two passes would only queue on it.

WHEN (the cost rule: a per-round cost scales with the work available). A pass
walks every part of the latest snapshot; it runs only where the latest snapshot
is not the one its last whole pass embedded (`figure_embed.due`). A collection
whose images are embedded costs a directory listing and one small file a beat
(FIGURES_BEAT_S). A pass deferred (the encoder busy or unreachable: exit 3) is
asked again after FIGURES_DEFER_S, one a rule refused (exit 2: a run not
validated, the licence) after FIGURES_RULE_RECHECK_S.

WHAT STOPS IT, asked before a pass and at every poll of the child (1 s): the
worker's stop; the node's run mode, network and profile (`node_state.runs`,
EMBED: query mode stands down, as text does); the collection paused; the embed
mode and the grow profile's Images box (`figure_embed.figures_work_off`: the
mode rules every kind of embedding, the box decides images); the collection no
longer offered (retired, locked, its file gone). The child then finishes the
request in flight, writes what was answered and exits 130 (invariant 2).

MEMORY: the child is admitted in the worker's budget at what it is expected to
reach (its largest measured, else FIGURES_CHILD_GUESS_BYTES) and counted as it
grows (`parallel.Tracked`), as the update keeper's is. A MEMORY KILL holds the
collection's figures passes until `deploy/release-oom.sh <name>` releases them
(CLAUDE.md, "An OOM kill is not relaunched until its cause is known";
`figure_embed.hold_for_memory`).

Standardised alternative, not taken: a job queue (systemd timers, Celery beat)
would schedule the pass; the worker already has one keeper of this shape
(`worker_maintain._update_keeper`) and the same child runner, so a second one
of the same shape costs less than a new system — revisit if a third keeper of
this shape is added."""
from __future__ import annotations

import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.engines import collections as collections_mod, parallel
from app.store import config, node_state
from app.node import worker_shared

#: the collections the round last offered, by name (`_sync_figures_keeper`)
_offered: dict[str, Any] = {}
_offered_lock = threading.Lock()
#: when each collection may be asked again (monotonic), after a deferral or a refusal
_retry_at: dict[str, float] = {}
#: what each collection last said (said once per change)
_said: dict[str, str | None] = {}


def _log(m: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} [node info:figures] {m}", flush=True)


def _say(name: str, why: str | None) -> None:
    if _said.get(name) == why:
        return
    was = _said.get(name)
    _said[name] = why
    if why is not None:
        _log(f"{name}: its images wait: {why}")
    elif was is not None:
        _log(f"{name}: its images may be embedded again")


def _has_figures(c) -> bool:
    space = getattr(getattr(c, "codex", None), "space", None)
    return getattr(space, "figures", None) is not None


def _sync_figures_keeper(collections) -> None:
    """Offer the keeper the collections the node runs now that have a figures
    side (a paused, locked or retired one is not in `collections`, so it
    leaves). No I/O here; the keeper's thread is the worker's (`worker.run_forever`)."""
    live = {c.name: c for c in collections if _has_figures(c)}
    with _offered_lock:
        _offered.clear()
        _offered.update(live)


def offered() -> dict[str, Any]:
    with _offered_lock:
        return dict(_offered)


def _stands_down(c) -> str | None:
    """Why the keeper starts no pass for `c` now, or stops the one it runs, in
    words; None: it may run."""
    from app.engines import licensing
    from app.hold import figure_embed as fe
    if c.name not in offered():
        return "it is no longer run here (paused, locked, retired, or its file changed)"
    try:
        state = node_state.worker_state()
        if not node_state.runs(state, node_state.EMBED):
            return f"the node does not embed now (its run mode is {state}, or its profile or network holds it)"
    except Exception as e:   # noqa: BLE001 — an unreadable state runs nothing
        return f"the node's run mode could not be read ({type(e).__name__})"
    try:
        if node_state.pause_of(c.name) is not None:
            return "it is paused"
    except Exception:   # noqa: BLE001
        return "its pause could not be read"
    try:
        if licensing.state_for(c) == licensing.MISSING:
            return "its licence terms are not acknowledged (invariant 9)"
    except Exception as e:   # noqa: BLE001 — fail closed
        return f"its licence state cannot be judged ({type(e).__name__})"
    return fe.figures_work_off(c)


def _figures_keeper() -> None:
    """The keeper's thread: a beat every FIGURES_BEAT_S, niced as the index
    maintainer is; FIGURES_KEEPER=0 keeps it idle (an operator's own passes)."""
    worker_shared._lower_own_priority(10)
    while not worker_shared._stop.is_set():
        try:
            if config.FIGURES_KEEPER:
                _figures_beat()
        except Exception as e:   # noqa: BLE001 — the thread outlives a bad beat
            _log(f"the figures keeper's beat failed: {type(e).__name__}: {e}")
        worker_shared._stop.wait(config.FIGURES_BEAT_S)


def latest_snapshot_id(root: Path, name: str) -> str | None:
    """The latest snapshot this peer holds of `name`, by its id alone — ids
    sort chronologically by construction (09 §9.4) — without opening it: the
    keeper asks it every beat. None: no snapshot."""
    from app.hold import collection as col
    d = col.shard_dir_of(Path(root), name) / "snapshots"
    try:
        ids = sorted(p.stem for p in d.glob("*.json") if not p.name.endswith(".sig.json"))
    except OSError:
        return None
    return ids[-1] if ids else None


def _command(name: str) -> list[str]:
    return [sys.executable, "-m", "app.louise", "hold", "figures", "embed", name]


def _figures_beat(*, run_child: Callable[..., tuple[int, dict | None]] | None = None,
                  root: Path | None = None) -> list[dict]:
    """One beat: each offered collection with work, one pass each, in turn.
    Returns what it ran: `{"collection", "exit", "says"}`."""
    from app.hold import figure_embed as fe
    from app.hold import update as update_mod
    run_child = run_child or update_mod.run_child
    root = root or collections_mod.louise_root() / "collections"
    done: list[dict] = []
    for name, c in sorted(offered().items()):
        if worker_shared._stop.is_set():
            break
        if time.monotonic() < _retry_at.get(name, 0.0):
            continue
        held = fe.memory_hold(root, name)
        if held is not None:
            _say(name, held.get("says") or "held for memory")
            continue
        why = _stands_down(c)
        if why:
            _say(name, why)
            continue
        work = fe.due(root, name, latest_snapshot_id(root, name))
        if work is None:
            _say(name, None)
            continue
        _say(name, None)
        expected = fe.child_expected(root, name, config.FIGURES_CHILD_GUESS_BYTES)
        admitted = parallel.reserve(expected, wait_s=config.FIGURES_ROOM_WAIT_S,
                                    beside=f"{name}'s figures pass")
        if admitted is None:
            _log(f"{name}: its figures pass waits for room: {expected / 2 ** 30:.1f} GiB expected "
                 f"({parallel.room_said(expected)})")
            _retry_at[name] = time.monotonic() + config.FIGURES_DEFER_S
            done.append({"collection": name, "exit": None, "says": "waits for room"})
            continue
        tracked = parallel.Tracked(expected, f"{name}'s figures pass")
        admitted()
        _log(f"{name}: figures pass ({work}; {expected / 2 ** 30:.1f} GiB reserved for it)")
        stopped: list[str] = []

        def stop(c=c, name=name) -> bool:
            if worker_shared._stop.is_set():
                return True
            why_now = _stands_down(c)
            if why_now and not stopped:
                stopped.append(why_now)
                _log(f"{name}: {why_now}: its figures pass ends after the request in flight")
            return bool(why_now)

        def poll(pid: int) -> None:
            tracked.update(sum(a for _p, _c, a in parallel.tree_procs(pid)))

        from app.engines import oom_hold
        kills_before = oom_hold.oom_kills()
        t0 = time.monotonic()
        try:
            code, out = run_child(name, stop=stop, grace_s=config.FIGURES_STOP_GRACE_S, on_poll=poll,
                                   cmd=_command(name), what=f"{name}'s figures pass")
        finally:
            tracked()
        fe.note_peak(root, name, tracked.peak)
        kills_after = oom_hold.oom_kills()
        rose = None not in (kills_before, kills_after) and kills_after > kills_before
        said = _outcome(root, name, code, tracked.peak, rose=bool(rose),
                        keeper_killed=(out or {}).get("killed_by") == "keeper")
        _log(f"{name}: figures pass exit {code} after {time.monotonic() - t0:.0f} s: {said} "
             f"(peak {tracked.peak / 2 ** 30:.2f} GiB)")
        done.append({"collection": name, "exit": code, "says": said})
    return done


def _outcome(root: Path, name: str, code: int, peak: int, *, rose: bool = False,
             keeper_killed: bool = False) -> str:
    """What a pass's exit means for the next, in words. A MEMORY KILL — a
    SIGKILL the keeper did not send after a stop's grace, or the cgroup's
    `oom_kill` risen while a pass that failed ran — is held (as
    `update.note_child` holds an update pass)."""
    from app.hold import figure_embed as fe
    if (code == -signal.SIGKILL and not keeper_killed) or (code != 0 and rose):
        how = ("the cgroup's oom_kill rose while it ran" if rose
               else "SIGKILL, a memory kill until shown otherwise")
        return fe.hold_for_memory(root, name, code=code, peak=peak, how=how,
                                  at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if code == 0:
        _retry_at.pop(name, None)
        return "done"
    if code == 130:
        return "stopped at its request; the next pass goes on where it stood"
    if code == 3:
        _retry_at[name] = time.monotonic() + config.FIGURES_DEFER_S
        return f"deferred (its encoder busy or unreachable); asked again in {config.FIGURES_DEFER_S:.0f} s"
    if code == 2:
        _retry_at[name] = time.monotonic() + config.FIGURES_RULE_RECHECK_S
        return f"a rule stood in the way (its log says which); asked again in {config.FIGURES_RULE_RECHECK_S:.0f} s"
    _retry_at[name] = time.monotonic() + config.FIGURES_RULE_RECHECK_S
    return f"ended with exit {code}; asked again in {config.FIGURES_RULE_RECHECK_S:.0f} s"
