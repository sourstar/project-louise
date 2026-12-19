"""`louise node show` (07 §7.3): the node at a glance — its mode and every
runtime override in force, each collection's state and what it is doing
now, the last round's cost as the worker logged it, and the verbs running
under the node (07 §7.4: "a verb that outlives the request … `node show`
lists it"). Migration step 14 — `louise node health` carried the state until
2026-10-07.

READ-ONLY, and it creates nothing: the node's store is peeked
(`node_state.peek`), never opened for writing, so a show on a node that
has not booted reports "paused" as the worker would read it.

A collection's `state` is one of `in-use` · `quarantine` (07 §7.8,
`copy_state.of`) · `refused` (the boot check, or a file that does not
load), and beside it `paused` (`node pause <collection>`) and
`integrity_violated` (03 §3.8) — the same functions the worker asks, so
the show cannot disagree with what runs.
"""
from __future__ import annotations

import json
import time
from contextlib import closing
from typing import Any

#: how far back from the newest `sched` line a line still belongs to the
#: same round's report (the worker writes them together)
ROUND_WINDOW_S = 120


def _paused(c) -> list[str]:
    from app.store import db
    from app.store.node_state import PAUSED_KEY
    try:
        names = json.loads(db.get_control(c, PAUSED_KEY, "[]"))
    except (TypeError, ValueError):
        return []
    return sorted(n for n in names if isinstance(n, str)) if isinstance(names, list) else []


def _jobs(c) -> list[dict[str, Any]]:
    from app.node import jobs as jobs_mod
    rows = c.execute("SELECT * FROM jobs WHERE state IN ('queued', 'running') ORDER BY id").fetchall()
    return [jobs_mod.view(jobs_mod._job(r)) for r in rows]


def overrides() -> dict[str, Any]:
    """Tier 3 in force (07 §7.8): the mode, the collections paused, a
    bandwidth override and when it expires."""
    from app.store import db, node_mode, node_state
    mode = node_state.peek_worker_state()
    bw = node_state.peek(db.get_bandwidth_override, None)
    # SHELVED IS SHELVED, PAUSED IS PAUSED (operator, 2026-12-07): an OFFLINE
    # collection (07 §7.8 `state` shelved or boxed) is reported as such, never
    # as paused, whatever pause entry it still carries (Normattiva-DAR, boxed
    # on 11-29 with `node pause` as one of its steps)
    offline = _offline()
    return {"mode": mode,
            # embed or chat (app/store/node_mode.py): which chat model answers, and
            # what `resume` goes back to; `mode` above is the RUN mode
            "mode_of_use": node_mode.current(),
            "paused_collections": [n for n in node_state.peek(_paused, []) if n not in offline],
            "offline_collections": offline,
            "bandwidth_bps": bw,
            # the last mode writes and who made them (node_state.set_worker_state)
            "mode_writes": node_state.peek(_mode_writes, []),
            # who paused each collection paused now, and when (node_state.set_paused)
            "paused_by": {n: v for n, v in node_state.peek(_paused_by, {}).items() if n not in offline}}


def _offline() -> dict[str, str]:
    """{name: state} of the collections held here OFFLINE (shelved, boxed)."""
    from app.engines import collections as collections_mod
    try:
        return {c.name: c.state for c in collections_mod.load_offline()}
    except Exception:   # noqa: BLE001 — the files unread: none said offline
        return {}


def _paused_by(con) -> dict[str, Any]:
    from app.store import db, node_state
    try:
        hist = json.loads(db.get_control(con, node_state.PAUSED_HISTORY_KEY) or "[]")
    except ValueError:
        return {}
    now = set(_paused(con))
    out: dict[str, Any] = {}
    for h in hist:
        if isinstance(h, dict) and h.get("collection") in now and h.get("paused"):
            out[h["collection"]] = {"at": h.get("at"), "by": h.get("by")}
    return out


def _mode_writes(con) -> list[dict[str, Any]]:
    import json
    from app.store import db, node_state
    raw = db.get_control(con, node_state.MODE_HISTORY_KEY)
    try:
        return json.loads(raw)[-10:] if raw else []
    except ValueError:
        return []


def last_round(collections=None, *, limit: int = 40) -> list[dict[str, Any]]:
    """The newest round's `sched` lines, read from the node's own log
    (`db.node_lines`), where the worker writes them (state/node.sqlite,
    operator 2026-11-28, choice A).

    Until 2026-12-18 they were read from the FIRST collection's manifest —
    "the node having no event log of its own" — which no round has been
    written to since 2026-11-28: `node show` gave the last round of that
    day, or none. `collections` is no longer read."""
    from app.store import db
    try:
        rows = db.node_lines("sched", limit=limit)
    except Exception:   # noqa: BLE001 — a log that cannot be read has no round to report
        return []
    if not rows:
        return []
    newest = rows[0][0]
    lines = [{"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)), "line": message}
             for ts, _level, message in rows if ts >= newest - ROUND_WINDOW_S]
    return lines[::-1]


def _row(collection, report, refusal: str | None, paused: set[str]) -> dict[str, Any]:
    from app.hold import copy_state
    from app.store import db
    from app.hold import integrity
    codex = getattr(collection, "codex", None)
    if refusal:
        state = {"state": "refused", "reasons": [refusal]}
    else:
        try:
            state = copy_state.of(collection).to_json()
        except Exception as e:   # noqa: BLE001 — a state that cannot be derived is said, not guessed
            state = {"state": "unknown", "reasons": [f"{type(e).__name__}: {e}"]}
    embed = None
    try:
        with closing(db.connect(collection)) as con:
            embed = db.get_scope(con).get("embed_mode")
    except Exception:   # noqa: BLE001
        pass
    violated: list[str] = []
    if codex is not None and integrity.applies(codex):
        from pathlib import Path
        shard_tree = Path(collection.corpus_dir)
        violated = list(integrity.violations(shard_tree.parent.parent, shard_tree.parent.name, codex))
    # the numbers and the reasons are app/hold/status.py's, through health (one
    # status, 2026-11-07); `superseded` and `reembed` where they were counted
    stages = [{"stage": s.name, "state": s.state, "waiting": s.waiting, "reason": s.reason,
               **({"over": True} if s.over else {}),
               **({"counted_at": int(s.counted_at)} if getattr(s, "counted_at", None) else {}),
               **({"errored": s.errored} if s.errored else {}),
               **({"superseded": s.superseded} if getattr(s, "superseded", None) is not None else {}),
               **({"reembed": s.reembed} if getattr(s, "reembed", None) else {})}
              for s in (report.stages if report else [])
              if s.state != "idle" or s.waiting or s.errored or getattr(s, "superseded", None)]
    doing = next((s["stage"] for s in stages if s["state"] == "running"), None)
    return {"name": collection.name,
            "collection_id": codex.collection_id if codex is not None else None,
            **state, "paused": collection.name in paused, "embed": embed,
            "integrity_violated": violated, "doing": doing, "stages": stages}


def _publish(c) -> dict[str, Any]:
    """The publisher's last pass per collection (app/node/worker.py `_publisher`),
    the `publish:<name>` control rows."""
    import json
    out: dict[str, Any] = {}
    for r in c.execute("SELECT key, value FROM control WHERE key LIKE 'publish:%'"):
        try:
            out[str(r["key"])[len("publish:"):]] = json.loads(r["value"])
        except (TypeError, ValueError):
            continue
    return out


def _reading_status(loaded) -> str | None:
    from app.ask import reading
    return reading.status([getattr(c, "plugin", None) for c in loaded])


def show() -> dict[str, Any]:
    from app.engines import collections as collections_mod
    from app.node import health
    from app.store import node_state
    got = collections_mod.load_all(skip_unreadable=True)
    loaded, unreadable = got if isinstance(got, tuple) else (got, [])
    ov = overrides()
    refused = health._boot_refusals(loaded)
    reports, _ = health.check([c for c in loaded if c.name not in refused], mode=ov["mode"])
    by_name = {r.collection: r for r in reports}
    rows = [_row(c, by_name.get(c.name), refused.get(c.name), set(ov["paused_collections"]))
            for c in sorted(loaded, key=lambda c: c.name)]
    for bad in unreadable:
        name, why = (bad if isinstance(bad, tuple) else (str(bad), "does not load"))[:2]
        rows.append({"name": name, "collection_id": None, "state": "refused", "reasons": [str(why)],
                     "paused": False, "embed": None, "integrity_violated": [], "doing": None, "stages": []})
    # LOCKED (07 §7.8 `locked`) or OFFLINE (`state`): held and kept as it is —
    # listed, never silent (RULE 2)
    for c in collections_mod.load_locked():
        kept_as = ("locked" if getattr(c, "locked", False) or not collections_mod.is_offline_collection(c)
                   else f"offline ({c.state})")
        try:
            from app.store import config as _config
            from app.hold import shelf
            kept_where = shelf.where(_config.louise_root() / "collections", c.name)
        except Exception:   # noqa: BLE001 — a placement not read is not shown
            kept_where = None
        rows.append({"name": c.name,
                     "collection_id": getattr(getattr(c, "codex", None), "collection_id", None),
                     "state": kept_as, "reasons": [collections_mod.locked_says(c.name)],
                     **({"where": kept_where} if kept_where else {}),
                     "paused": False, "embed": None, "integrity_violated": [], "doing": None, "stages": []})
    from app.store import disk_guard
    from app.store import node_profile
    try:
        prof = node_profile.active()
        profile = prof.to_dict() if prof is not None else None
    except node_profile.ProfileError as e:
        profile = {"error": str(e)}
    if profile is not None:
        # what the GPU governor has APPLIED (app/engines/gpu_level.py), beside what
        # the profile asks: a power limit or a clock ceiling, the fan, or why
        # not; None when the governor is not running
        from app.engines import gpu
        profile["gpu_applied"] = gpu.governor().get("level")
    from app.engines import oom_hold
    held = oom_hold.held()
    return {"mode": ov["mode"], "overrides": ov,
            # a memory kill holds the worker down until released (app/engines/oom_hold.py;
            # operator, 2026-11-19): said first, in plain words, with its record
            **({"oom_hold": {"says": oom_hold.describe(held), "record": held}} if held else {}),
            # the quiet / day / night profile in force (platform.toml [schedule]):
            # what background CPU work and the card may use now, and until when
            "profile": profile,
            # every filesystem under a collection's vectors: below its floor,
            # nothing writes vectors there (app/store/disk_guard.py)
            "disk": disk_guard.status(loaded),
            "collections": rows,
            "jobs": node_state.peek(_jobs, [], table="jobs"),
            # the publisher's last pass per shared collection (07 §7.8 "all p2p")
            "publish": node_state.peek(_publish, {}, table="control"),
            # the annotations cascade, in plain words (app/hold/cascade.py):
            # "woke 2 annotations (snapshot 2026-11)", "woken by wikipedia
            # 2026-11 — done 03:41"
            "cascade": _cascade(),
            # the historical reader's tables, or that none is synced (RULE 2;
            # app/ask/reading.py `status`)
            "historical_reading": _reading_status(loaded),
            # the web gives back its freed memory after this many seconds
            # without a question (platform.toml [web] idle_trim_s; 0 never):
            # the value its timer reads, from its one resolution
            "web": {"idle_trim_s": _idle_trim_s()},
            "last_round": last_round(loaded)}


def _idle_trim_s() -> float:
    from app.engines import idle_trim
    return idle_trim.timeout_s()


def _cascade() -> list[dict[str, Any]]:
    from app.engines import collections as collections_mod
    from app.hold import cascade
    return cascade.shown_all(collections_mod.louise_root() / "collections")
