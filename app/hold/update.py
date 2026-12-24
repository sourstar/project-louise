"""THE UPDATE BY CADENCE — `louise hold collection update <name> [--dry-run]`
(docs/notes/collection-updates.md §1–§3; operator, 2026-11-17: "Monthly
full dumps at night", plug and play from the Codex's `update` block).

A collection keeps its identity as its origin moves (02 §2.7, amended
2026-11-17, B): its next snapshot follows the origin's next run under the
same `collection_id`, and names that run (09 §9.4 `origin_run`). The pass is
GENERIC — every step belongs to the platform; a plugin declares only how its
origin says a run is complete (`update_completion`; wikipedia's is
Wikimedia's dumpstatus.json, app/plugins/wikipedia/completion.py). A plugin
that declares none is not updated by this pass, and the pass says so.

THE STEPS, each committed and only then recorded in the marker
(`state/update.json`, app/hold/update_state.py — invariant 2):

  due       the period after the newest snapshot's has closed (09 §9.4), and
            the origin says the CURRENT run is complete for every slice
            held: the last run before 00:00 on `update.day` in
            `origin.clock` (02 §2.2) that carries the collection's files and
            is newer than the run it reads — waited for while incomplete,
            never an older one, a newer one complete first taking its place
            (`complete_run`; operator, 2026-11-17)
  fetch     every held slice's files of that run, through the acquisition
            engine: the one budget (invariant 5), the origin's etiquette, a
            free-space check first, resumable at the byte; then each held to
            the origin's own md5 and MENDED where it differs, never fetched
            again whole where its parts can be told apart
            (app/acquire/repair.py)
  run       the collection reads the new run (`moved`, the current run of
            app/hold/origin_run.py), and its scan re-points what is the same,
            re-opens what changed and withdraws what the run no longer holds
  records   `records build` carrying every line whose origin bytes are
            unchanged (`--records-from` itself; a line whose locator alone
            moved is taken with its new `origin`, app/pack/build.py). A
            SISTER's records of the same run are taken instead, parsed by
            none (`_records_from`; W6 of
            docs/notes/sisters-share-the-work.md): the writer of the update's
            group builds, the others wait for hers, bounded (SISTER_WAIT)
  snapshot  `snapshot create`: the delta of the previous one, only the parts
            that changed re-issued, `origin_run` the new run; signed where
            this node has a key
  embed     what changed, by the node's own embed stage (vectors carried by
            content and source hash, #371); waited for, never done here
  old-run   the previous run's files deleted from the corpus once the new
            snapshot is published and the annotations cascade it triggers has
            started (app/hold/cascade.py) — never before (06 §6.2)

THE LIVE CHAIN (operator, 2026-12-12: "B, build the fixes and the weekly
snapshots"). An origin that replaces a record in place and dates it by its
last change (the Met, the Louvre: app/acquire/cutoff_hold.py `subject`) has
no run to fetch: the acquisition engine keeps its corpus current. Its pass
only FREEZES it, in three steps (LIVE_STEPS):

  due       the snapshot to make (`live_target`): the period that closed,
            once its cutoff passed (its fetch is held meanwhile,
            cutoff_hold.py); or, the period held, a snapshot within the next
            one (`2026-11.01`, 09 §9.4) every WITHIN_EVERY — or within a
            night (UPDATE_FOLLOW_EVERY_S) while the corpus holds documents
            its newest snapshot was not built beside (`behind`;
            docs/notes/images-follow-text.md F1: an image is embedded only
            from a snapshot, so it never trails its text by a week)
  records   `records build --snapshot <id>` carrying every unchanged line,
            cut at the period's cutoff — a record past it refuses the build
            (`PastCutoff`), and the period is recorded MISSED, never retried
  snapshot  `snapshot create`; a snapshot within the period whose parts are
            exactly the newest snapshot's is not made ("nothing changed")

The worker's update keeper runs it as it runs the dated chain: at night,
one collection at a time, its writers paused for the records and the
snapshot. What changed is embedded by the node's own embed stage.

A crash resumes at the step the marker names; under deploy/supervise-pass.sh
or the worker's update keeper (app/node/worker.py) the pass is simply run again.
A stop finishes the current unit and exits 130. A step that FAILS is said in
plain words (`hold collection show`), retried at the next night, at most
MAX_TRIES times, and then waits for a human (`--retry`). WAITING — for the
origin, for the node's scan or embedding, for the gate — is not failing:
exit 3, nothing counted (07 §7.7; CLAUDE.md "Deferral is not failure").

The exits, as deploy/supervise-pass.sh reads them: 0 done or nothing due;
1 a step failed (counted); 2 refused (no completion check, waits for a
human, the licence); 3 waiting; 130 stopped.

Standardised alternative, not taken: a workflow engine's resumable DAG
(Airflow's tasks with retries, Dagster's runs) is this marker and its
steps; adopting one means a service beside the worker for one linear chain
per collection, and it would pay once several collections' updates chain
into each other — which is the annotations cascade's graph (§4), not this.
"""
from __future__ import annotations

import dataclasses
import json
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import origin_run, update_state

STEPS = ("due", "fetch", "run", "records", "snapshot", "embed", "old-run")
#: the live chain's steps (the module's docstring): the marker says
#: `"chain": "live"`
LIVE_STEPS = ("due", "records", "snapshot")
LIVE = "live"
#: how often a snapshot within the period is made, when records changed
#: (operator, 2026-12-12, B: "the weekly snapshots")
WITHIN_EVERY = timedelta(days=7)
#: the steps that write what the node's worker writes (the manifest's index
#: marks, the text index, the SHARD): they take the collection's write lock
#: (07 §7.7), which the node holds while it runs the collection
LOCKED = ("run", "records", "snapshot")
#: what each step does, as app/store/node_state.py's table of what a mode runs
#: names it; None: a look, nothing run
ACTIVITY = {"due": "fetch", "fetch": "fetch", "run": "parse", "records": "parse",
            "snapshot": "parse", "embed": None, "old-run": "fetch"}
MAX_TRIES = 3
EXIT_DONE, EXIT_FAILED, EXIT_REFUSED, EXIT_WAITING, EXIT_STOPPED = 0, 1, 2, 3, 130
#: the embed step's bounded count of what is left (status.py's WAITING_CAP)
EMBED_COUNT_CAP = 1_000_000
UPDATE_LOCK = "update.lock"
#: the pauses the worker's update keeper makes, by name ("by" of the pause:
#: app/node/worker_maintain.py): how its locked steps run, never a stop
KEEPER_PAUSE_BY = "the update pass (worker)"
#: how long a sister's records step waits for the writer of her update's group
#: to build the records of the same run, before it builds its own (W6): a
#: deferral, bounded — never a hang, and never a night lost to a sister whose
#: pass stopped for good
SISTER_WAIT = timedelta(hours=36)


class _Waiting(Exception):
    """Not now, and nothing wrong: exit 3."""


class _Refused(Exception):
    """A rule stands in the way: exit 2."""


class _Failed(Exception):
    """The step failed: said, counted, retried at the next night."""


class _Stopped(Exception):
    """A stop, honoured at the unit: exit 130."""


@dataclass
class Outcome:
    state: str                       # done | not-due | waiting | stopped | failed | refused | dry-run | updated
    says: str
    exit: int
    period: str | None = None
    run: str | None = None
    step: str | None = None
    plan: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in dataclasses.asdict(self).items() if v is not None}


# --------------------------------------------------------------------------
# what a collection's update is, read off its Codex and the node

def hook_of(codex):
    """The plugin's completion check (`update_completion`) at the Codex's
    parser, or None."""
    return getattr(_plugin_at_codex(codex), "update_completion", None)


def not_updated(codex) -> str | None:
    """Why this pass does not update a collection, in plain words; None
    when it does."""
    from .codex import is_annotations
    if is_annotations(codex):
        return "an annotations collection is updated by its method or its claims, not by its origin"
    if getattr(codex, "update", None) is None:
        return "its Codex declares no `update`"
    if live(codex):
        return None
    if not origin_run.is_dated(codex):
        return (f"its origin ({codex.plugin}) is not an origin of dated dumps; the update by "
                f"cadence follows dated runs (09 §9.17 `delta`)")
    if hook_of(codex) is None:
        return (f"the {codex.plugin} plugin declares no completion check (`update_completion`), "
                f"so this pass cannot tell when the origin's run is complete")
    return None


def live(codex) -> bool:
    """A collection of the LIVE chain (the module's docstring)."""
    from app.acquire import cutoff_hold
    return getattr(codex, "update", None) is not None and cutoff_hold.subject(codex)


def corpus_docs(root, name: str, codex) -> int | None:
    """The documents in scope the manifest's stored full count holds (one
    indexed row, `status.read_stored`, never a scan), or None where none is
    stored. It decides only WHEN to look again (docs/notes/images-follow-text.md
    F1): the records build judges each line by content."""
    try:
        from app.store import db

        from . import records as rec, status as status_mod
        con = db.read_only_connect(rec._local_collection(root, name, codex))
        if con is None:
            return None
        try:
            got = status_mod.read_stored(con)
        finally:
            con.close()
    except Exception:   # noqa: BLE001 — no count: the 7-day rule alone, as before
        return None
    if not got:
        return None
    v = (got[0] or {}).get("in_scope")
    return int(v) if v is not None else None


def _records_of(shard: Path, sid: str) -> int | None:
    try:
        return int(json.loads((shard / "snapshots" / f"{sid}.json").read_text(encoding="utf-8"))["records"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def behind(root, name: str, codex, mk: dict | None, *, corpus: int | None = None) -> str | None:
    """THE CORPUS AHEAD OF ITS NEWEST SNAPSHOT (docs/notes/images-follow-text.md
    F1; operator, 2026-12-24: "I want that a scanning finds all the images left
    behind"): why, or None. The count of documents in scope against the one
    the newest snapshot's build recorded (`corpus_docs` in the finished
    update's `last`), else against the snapshot's own records — a count
    that never matches the records makes one build, which records it."""
    from . import snapshot as sn
    shard = Path(root) / name / "shard"
    held = sn.held_ids(shard)
    if not held:
        return None
    docs = corpus_docs(root, name, codex) if corpus is None else corpus
    if docs is None:
        return None
    last = _last_of(mk) or {}
    seen = (last.get("counts") or {}).get("corpus_docs")
    if seen is None:
        seen = _records_of(shard, held[-1])
        if seen is None:
            return None
        if docs > seen:
            return f"the corpus holds {docs:,} documents, snapshot {held[-1]} {seen:,}"
        return None
    if int(seen) != docs:
        return (f"the corpus holds {docs:,} documents, {int(seen):,} when snapshot "
                f"{held[-1]} was built")
    return None


def live_target(root, name: str, codex, *, now: datetime | None = None,
                mk: dict | None = None, corpus: int | None = None) -> tuple[str | None, str]:
    """(the snapshot the live chain makes now, why) — (None, why) where none
    is due. Local reads only: the held ids, the clock, the marker.

    The period that closed (`cutoff_hold.closed_period`) first: its
    snapshot is what the held fetch waits for. One recorded MISSED is not
    asked again: the next period's follows. With the closed period held,
    one within the next period (`sn.next_within_id`) once WITHIN_EVERY has
    passed since the newest snapshot was made or the last pass found
    nothing changed."""
    from zoneinfo import ZoneInfo

    from app.acquire import cutoff_hold

    from . import snapshot as sn
    from .codex import CodexError
    now = now or datetime.now(timezone.utc)
    clock = ZoneInfo(codex.origin.clock)
    shard = Path(root) / name / "shard"
    held = sn.held_ids(shard)
    if not held:
        return None, "holds no snapshot yet: its first is made when the collection is created"
    closed = cutoff_hold.closed_period(codex, now)
    last = held[-1]
    if sn.period_of(last) < closed:
        missed = (mk or {}).get("missed") or {}
        if missed.get("period") == closed:
            nxt = sn.next_snapshot_id(closed)
            return None, (f"{closed} was missed ({missed.get('says')}); the next snapshot is {nxt}, made "
                          f"after {cutoff_hold._cutoff(codex, nxt):%Y-%m-%d %H:%M} {codex.origin.clock}")
        return closed, (f"{closed} closed at {cutoff_hold._cutoff(codex, closed):%Y-%m-%d %H:%M} "
                        f"{codex.origin.clock}")
    if sn.period_of(last) > closed:
        return None, f"{last} is held, after {closed}, the period the clock says closed last"
    made = _made_at(shard, last, mk)
    due = made + WITHIN_EVERY
    why = f"{WITHIN_EVERY.days} days since {last}"
    if now < due:
        # THE CORPUS AHEAD (images-follow-text.md F1): within a night, not a week
        ahead = behind(root, name, codex, mk, corpus=corpus)
        follow = made + timedelta(seconds=_follow_every_s())
        if ahead is None or now < follow:
            later = due if ahead is None else follow
            return None, (f"the next snapshot within {sn.next_snapshot_id(closed)} after "
                          f"{later.astimezone(clock):%Y-%m-%d %H:%M} {codex.origin.clock}"
                          + (f" ({ahead})" if ahead else ""))
        why = ahead
    try:
        sid = sn.next_within_id(last)
    except CodexError as e:
        return None, str(e)
    return sid, why


def _follow_every_s() -> float:
    from app.store import config
    return float(config.UPDATE_FOLLOW_EVERY_S)


def _made_at(shard: Path, last: str, mk: dict | None) -> datetime:
    """When the newest snapshot was made — its file's time, which decides
    only WHEN to look again — or when the live chain last found nothing
    changed, whichever is later."""
    at = datetime.fromtimestamp((shard / "snapshots" / f"{last}.json").stat().st_mtime, timezone.utc)
    if mk and mk.get("chain") == LIVE and mk.get("step") == "done" and mk.get("finished"):
        try:
            at = max(at, datetime.strptime(mk["finished"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
        except ValueError:
            pass
    return at


def _plugin_at_codex(codex):
    """The plugin parsing at the Codex's parser (`collections.plugin_at`):
    what the collection's records were written by and are read with."""
    from app.engines import collections as collections_mod
    plugin = collections_mod.PLUGIN_REGISTRY.get(getattr(codex, "plugin", None))
    version = getattr(getattr(codex, "parser", None), "version", None)
    if plugin is None or version is None:
        return plugin
    return collections_mod.plugin_at(plugin, int(version)) or plugin


def origin_names_run(codex) -> bool:
    """The plugin, AT THE CODEX'S PARSER, declares that each record's
    `origin` names the dated file and byte range of its run
    (`origin_names_run`): a new run would re-issue every part. Wikipedia's
    parser 5 does; its parser 6 names the page, resolved in the snapshot's
    run through the origin's own index (operator, 2026-11-17, "Choice B";
    collection-updates.md §6). The pass plans such a collection
    (`--dry-run`) and never runs it: it is re-created at the parser that
    names the page first."""
    return bool(getattr(_plugin_at_codex(codex), "origin_names_run", False))


def current_parser(codex) -> int | None:
    """The plugin's own parser version, which a refused collection is
    re-created at."""
    from app.engines import collections as collections_mod
    plugin = collections_mod.PLUGIN_REGISTRY.get(getattr(codex, "plugin", None))
    return int(plugin.PARSER_VERSION) if plugin is not None and hasattr(plugin, "PARSER_VERSION") else None


def origin_form_wait(root, name: str, codex) -> str:
    """The refusal of a collection whose origin names the run, in plain
    words, with what a run would re-issue: the newest snapshot's parts and
    their bytes (its header, kept once per file, app/share/seeder.py)."""
    from app.share import seeder
    try:
        snap = seeder.current_snapshot(Path(root) / name / "shard")
    except Exception:   # noqa: BLE001 — the refusal is said whatever the snapshot reads
        snap = None
    size = (f" ({name}: {len(snap.shards):,} parts, {sum(int(s.bytes) for s in snap.shards) / 2**30:.1f} GiB "
            f"to every peer)" if snap is not None else "")
    now = current_parser(codex)
    at = getattr(getattr(codex, "parser", None), "version", "?")
    return (f"not updated by this pass: every part would be re-issued{size} because each record's origin "
            f"names the dated file and byte range (parser {at}); re-create at parser {now} first, whose "
            f"origin names the page (collection-updates.md §6)")


def held_slices(collection, spec) -> list[str]:
    """The slices the node holds and the origin delivers whole."""
    from app.acquire import spec as acquire_spec
    slices = getattr(collection, "slices", None)
    if slices in (None, ()):
        slices = acquire_spec.slices_for_profile(spec, getattr(collection, "profile", None))
    if slices == "all":
        return sorted(spec.slice_profiles)
    out = []
    for s in slices or ():
        key = acquire_spec.delivered_slice(spec, s)
        if key is not None and key not in out:
            out.append(key)
    return sorted(out)


def next_period(root, name: str, codex) -> tuple[str, str, datetime] | None:
    """(the newest snapshot's id, the next one's, its cutoff) — None when
    the collection holds no snapshot yet (its first is built by hand)."""
    from . import snapshot as sn
    newest = origin_run.newest_snapshot(Path(root) / name / "shard")
    if newest is None:
        return None
    sid = newest.name[:-5]
    nxt = sn.next_snapshot_id(sid)
    cutoff = sn.cutoff_instant(nxt, cadence=codex.update.cadence, day=codex.update.day,
                               clock=codex.origin.clock)
    return sid, nxt, cutoff


#: runs asked, newest first, before the pass waits: the current run (past the
#: runs that never carry the collection's files, a hook's `skips`: wikidata's
#: lexemes-only runs) and the newer ones that may supersede it
RUNS_ASKED = 8
#: when a run still being written is asked again (the keeper's beat, at night)
ASKED_AGAIN = "asked again tonight"


def runs_before(runs, cutoff: datetime) -> list[str]:
    """Every run before the cutoff instant, newest first (`run_before`'s rule)."""
    day = cutoff.strftime("%Y%m%d")
    return sorted((str(r) for r in runs if origin_run.RUN_RE.match(str(r)) and str(r) < day), reverse=True)


def complete_run(ctx: _Ctx, runs, cutoff: datetime, slices, *, held: str | None = None) -> tuple[str, list]:
    """The run the update takes and its completion records, or `_Waiting`
    (operator, 2026-11-17, verbatim: "if the current dump fails, don't use an
    old dump (that should have already been integrated thus it's pointless);
    retry gently to fetch it with the already agreed policy").

    THE CURRENT RUN is the newest run begun before the cutoff (02 §2.2) that
    carries, or is writing, the collection's files, and is newer than
    `held`, the run the collection reads: a run not newer is already
    integrated, and a run the hook says will never carry the files
    (`skips`: wikidata's lexemes-only runs) is not a candidate. Complete, it
    is taken. Incomplete, it is WAITED for and asked again at the keeper's
    next beat of the night (the policy in place: the budget, the origin's
    User-Agent, one request at a time) — never passed over, never for an
    older run. A NEWER run (begun on the cutoff's day or after) that is
    complete first supersedes it, since newer is never pointless (09 §9.4
    `origin_run`, amended 2026-11-17). At most RUNS_ASKED runs are asked."""
    day = cutoff.strftime("%Y%m%d")
    ordered = sorted({str(r) for r in runs if origin_run.RUN_RE.match(str(r))}, reverse=True)
    fresh = [r for r in ordered if held is None or r > str(held)]
    before, after = [r for r in fresh if r < day], [r for r in fresh if r >= day]
    skips = getattr(ctx.hook, "skips", None)
    noun = getattr(ctx.hook, "noun", "run")
    skipped: list[str] = []
    asked = 0

    def ask(run_: str):
        recs = ctx.hook.records(run_, slices)
        bodies = ctx.fetch_records(ctx.spec, recs)
        if callable(skips):
            why = [w for w in (skips(r, bodies.get(r.rel_path), now=ctx.now) for r in recs) if w]
            if recs and len(why) == len(recs):
                return recs, None, why[0]
        return recs, [v for v in (ctx.hook.verdict(r, bodies.get(r.rel_path)) for r in recs) if v], None

    current: tuple[str, list[str]] | None = None
    for run_ in before:
        if asked >= RUNS_ASKED:
            break
        asked += 1
        recs, pending, skip = ask(run_)
        if skip:
            skipped.append(skip)
            continue
        if not pending:
            if skipped:
                ctx.log(f"passed over, never carrying the collection's files: {'; '.join(skipped)}")
            return run_, recs
        current = (run_, pending)
        break
    for run_ in after:
        if asked >= RUNS_ASKED:
            break
        asked += 1
        recs, pending, skip = ask(run_)
        if skip or pending:
            continue
        ctx.log(f"{ctx.hook.origin}'s {run_} {noun} is complete first"
                + (f" and supersedes {current[0]}, still not complete" if current else "")
                + ": newer is never pointless")
        return run_, recs
    if current is not None:
        run_, pending = current
        raise _Waiting(f"waiting for {ctx.hook.origin}'s {run_} {noun}: " + "; ".join(pending[:4])
                       + (f"; and {len(pending) - 4} more" if len(pending) > 4 else "") + f"; {ASKED_AGAIN}")
    newer = f"newer than {held}, which the collection reads, " if held else ""
    if skipped:
        raise _Waiting(f"waiting for {ctx.hook.origin}'s next {noun}: no run {newer}before {cutoff:%Y-%m-%d} "
                       f"carries the collection's files yet ({'; '.join(skipped[:3])}); {ASKED_AGAIN}")
    raise _Waiting(f"waiting for {ctx.hook.origin}'s next {noun}: it offers no run {newer}before "
                   f"{cutoff:%Y-%m-%d} yet (of {len(ordered)} listed); {ASKED_AGAIN}")


def run_before(runs, cutoff: datetime) -> str | None:
    """02 §2.2's cutoff rule for dated dumps: the last run before the
    instant. A run is dated by the day it began, so a run of the cutoff's
    own day is after it."""
    day = cutoff.strftime("%Y%m%d")
    held = [r for r in runs if origin_run.RUN_RE.match(str(r)) and str(r) < day]
    return max(held) if held else None


def night_of(now: datetime) -> str:
    """The night a moment belongs to: the evening's date (a night spans
    midnight)."""
    return (now.astimezone() - timedelta(hours=12)).date().isoformat()


def _iso(t: datetime | None = None) -> str:
    return (t or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _day(run: str) -> str:
    return f"{run[:4]}-{run[4:6]}-{run[6:8]}" if origin_run.RUN_RE.match(run or "") else str(run)


def _count(n: int) -> str:
    n = int(n)
    if n < 10_000:
        return f"{n:,}"
    if n < 10_000_000:
        return f"{n / 1000:.0f} k"
    return f"{n / 1e6:.1f} M"


def _gb(n: int | None) -> str:
    return "?" if n is None else f"{n / 1e9:.0f}" if n >= 10e9 else f"{n / 1e9:.1f}"


# --------------------------------------------------------------------------
# the pass

@dataclass
class _Ctx:
    root: Path
    name: str
    codex: Any
    spec: Any
    hook: Any
    collection: Any
    now: datetime
    stop: threading.Event
    log: Callable[[str], None]
    fetch_records: Callable
    fetch_runs: Callable
    locks: list = field(default_factory=list)

    def take_lock(self, what: str):
        """The collection's write lock (07 §7.7), held to the end of the pass."""
        from . import lock as lock_mod
        if self.locks:
            return self.locks[0]
        lk = lock_mod.take(lock_mod.state_dir(self.root, self.name), self.name, what)
        self.locks.append(lk)
        return lk

    def release_lock(self) -> None:
        while self.locks:
            self.locks.pop().release()


def run(root, name: str, *, now: datetime | None = None, stop: threading.Event | None = None,
        log: Callable[[str], None] | None = None, dry_run: bool = False, retry: bool = False,
        fetch_records: Callable | None = None, fetch_runs: Callable | None = None) -> Outcome:
    """The pass, from the step the marker names to as far as it can go now."""
    from app.engines import collections as collections_mod
    from app.acquire import completion

    from . import collection as col
    from . import lock as lock_mod
    root = Path(root)
    name, codex = col.resolve(root, name)
    say = log or (lambda m: print(f"[update] {name}: {m}", file=sys.stderr, flush=True))
    why = not_updated(codex)
    if why is not None:
        return Outcome("refused", f"not updated by this pass: {why}", EXIT_REFUSED)
    collection = collections_mod.by_name(name)
    if collection is None or Path(collection.manifest_path).resolve() != \
            (root / name / "state" / "manifest.sqlite").resolve():
        return Outcome("refused", f"{name} is not a collection this node runs from {root} (its file "
                                  f"under collections/ names it); the update fetches into its corpus",
                       EXIT_REFUSED)
    if getattr(collection, "source", "origin") == "shard":
        return Outcome("refused", "a copy held from peers is updated by `share fetch`, not from the origin",
                       EXIT_REFUSED)
    ctx = _Ctx(root=root, name=name, codex=codex, spec=origin_run.spec_of(codex), hook=hook_of(codex),
               collection=collection, now=now or datetime.now(timezone.utc),
               stop=stop or threading.Event(), log=say,
               fetch_records=fetch_records or completion.records, fetch_runs=fetch_runs or completion.runs)
    if dry_run:
        # it still PLANS a collection whose origin names the run: what a run
        # would fetch is what the operator's decision is sized by
        return _dry_run(ctx)
    if origin_names_run(codex):
        return Outcome("refused", origin_form_wait(root, name, codex), EXIT_REFUSED)
    # ONE PASS AT A TIME per collection: the worker's keeper and an
    # operator's run never interleave their steps
    try:
        guard = lock_mod.take(lock_mod.state_dir(root, name), name, "hold collection update",
                              file=UPDATE_LOCK)
    except lock_mod.Held as e:
        return Outcome("waiting", f"another update pass of {name} runs: {e}", EXIT_WAITING)
    try:
        return _run(ctx, retry=retry)
    finally:
        ctx.release_lock()
        guard.release()


def _run(ctx: _Ctx, *, retry: bool) -> Outcome:
    mk = update_state.read(ctx.root, ctx.name)
    held = (mk or {}).get(MEMORY_HOLD)
    if held:
        # HELD FOR MEMORY (`note_child`): not by --retry either — only its
        # release, which says the cause or the diagnostic added
        return Outcome("refused", str(held.get("says") or "held for memory"), EXIT_REFUSED,
                       period=mk.get("period"), run=mk.get("run"), step=mk.get("step"))
    failure = (mk or {}).get("failure")
    if failure and not retry:
        tries = int(failure.get("tries") or 0)
        if tries >= MAX_TRIES:
            return Outcome("refused", f"waits for a human: step {failure.get('step')} failed {tries} times, "
                                      f"last: {failure.get('error')} — `louise hold collection update "
                                      f"{ctx.name} --retry` once it is fixed", EXIT_REFUSED,
                           period=mk.get("period"), run=mk.get("run"), step=mk.get("step"))
        if failure.get("night") == night_of(ctx.now):
            return Outcome("waiting", f"step {failure.get('step')} failed tonight ({failure.get('error')}); "
                                      f"tried again next night ({tries} of {MAX_TRIES})", EXIT_WAITING,
                           period=mk.get("period"), run=mk.get("run"), step=mk.get("step"))
    if failure and retry and mk is not None:
        mk = {**mk, "failure": None}
        update_state.write(ctx.root, ctx.name, mk)
    in_progress = mk is not None and mk.get("step") not in (None, "due", "done")
    if not in_progress:
        try:
            out = _live_due(ctx, mk) if live(ctx.codex) else _due(ctx, mk)
        except Exception as e:   # noqa: BLE001 — said and counted like any step's failure
            tries = _note_failure(ctx, "due", f"{type(e).__name__}: {e}")
            return Outcome("failed", f"step due failed ({tries} of {MAX_TRIES}): {type(e).__name__}: {e}",
                           EXIT_FAILED, step="due")
        if out is not None:
            return out
        mk = update_state.read(ctx.root, ctx.name)
    while mk.get("step") not in (None, "done"):
        step = mk["step"]
        if ctx.stop.is_set():
            return Outcome("stopped", f"stopped before step {step}; resumes there", EXIT_STOPPED,
                           period=mk.get("period"), run=mk.get("run"), step=step)
        started = _iso()
        try:
            mk = _STEPS[step](ctx, mk, started)
        except _Stopped as e:
            return Outcome("stopped", f"stopped in step {step} ({e}); resumes there", EXIT_STOPPED,
                           period=mk.get("period"), run=mk.get("run"), step=step)
        except _Waiting as e:
            _note_waiting(ctx, step, str(e))
            return Outcome("waiting", str(e), EXIT_WAITING, period=mk.get("period"), run=mk.get("run"),
                           step=step)
        except _Refused as e:
            return Outcome("refused", str(e), EXIT_REFUSED, period=mk.get("period"), run=mk.get("run"),
                           step=step)
        except Exception as e:   # noqa: BLE001 — every failure of a step is said, counted, retried
            said = f"{type(e).__name__}: {e}" if not isinstance(e, _Failed) else str(e)
            tries = _note_failure(ctx, step, said)
            ctx.log(f"step {step} failed ({tries} of {MAX_TRIES}): {said}")
            return Outcome("failed", f"step {step} failed ({tries} of {MAX_TRIES}): {said}", EXIT_FAILED,
                           period=mk.get("period"), run=mk.get("run"), step=step)
    return Outcome("done", describe(ctx.root, ctx.name, ctx.codex)["says"], EXIT_DONE,
                   period=mk.get("period"), run=mk.get("run"), step="done")


def _note_waiting(ctx: _Ctx, step: str, says: str) -> None:
    """What the pass waits for, beside the step (not a step's commit)."""
    mk = update_state.read(ctx.root, ctx.name) or {}
    mk["waiting"] = {"step": step, "says": says, "at": _iso()}
    update_state.write(ctx.root, ctx.name, mk)


def _note_failure(ctx: _Ctx, step: str, error: str) -> int:
    mk = update_state.read(ctx.root, ctx.name) or {}
    prev = mk.get("failure") or {}
    tries = int(prev.get("tries") or 0) + 1 if prev.get("step") == step else 1
    mk["failure"] = {"step": step, "error": error[:1000], "tries": tries, "at": _iso(),
                     "night": night_of(ctx.now)}
    mk.pop("waiting", None)
    update_state.write(ctx.root, ctx.name, mk)
    return tries


def _done(ctx: _Ctx, mk: dict, step: str, started: str, counts: dict, **fields) -> dict:
    """The step's record, written AFTER its durable commit; the next step."""
    chain = LIVE_STEPS if mk.get("chain") == LIVE else STEPS
    nxt = chain[chain.index(step) + 1] if step != chain[-1] else "done"
    steps = dict(mk.get("steps") or {})
    steps[step] = {"start": (steps.get(step) or {}).get("start", started), "end": _iso(), "counts": counts}
    mk = {**mk, **fields, "steps": steps, "step": nxt, "failure": None}
    mk.pop("waiting", None)
    if nxt == "done":
        mk["finished"] = _iso()
    update_state.write(ctx.root, ctx.name, mk)
    ctx.log(f"step {step} done: {counts}")
    return mk


# ---- due --------------------------------------------------------------------

def _due(ctx: _Ctx, mk: dict | None, *, write: bool = True) -> Outcome | None:
    """None when an update is due (the marker then names step `fetch`);
    else what the pass says instead."""
    period = next_period(ctx.root, ctx.name, ctx.codex)
    if period is None:
        return Outcome("not-due", "holds no snapshot yet: its first is built by `hold records build` "
                                  "and `hold snapshot create`, then the update follows", EXIT_DONE)
    newest, nxt, cutoff = period
    if ctx.now < cutoff:
        return Outcome("not-due", f"up to date ({newest}); the next update, {nxt}, after "
                                  f"{cutoff:%Y-%m-%d %H:%M} {ctx.codex.origin.clock}", EXIT_DONE, period=nxt)
    started = _iso()
    # the run the collection reads: a run not newer is already integrated
    current = origin_run.current_run(ctx.root, ctx.name, ctx.codex, spec=ctx.spec)
    try:
        runs = ctx.fetch_runs(ctx.spec)
        slices = held_slices(ctx.collection, ctx.spec)
        if not slices:
            return Outcome("refused", "holds no slice its origin delivers whole, so there is nothing to "
                                      "fetch", EXIT_REFUSED, period=nxt)
        run_, recs = complete_run(ctx, runs, cutoff, slices, held=current)
    except _Waiting as e:
        if write:
            _write_due_waiting(ctx, mk, nxt, str(e))
        return Outcome("waiting", str(e), EXIT_WAITING, period=nxt)
    except Exception as e:
        from app.acquire.completion import OriginAway
        if not isinstance(e, OriginAway):
            raise
        if write:
            _write_due_waiting(ctx, mk, nxt, f"the origin did not answer: {e}")
        return Outcome("waiting", f"the origin did not answer: {e}", EXIT_WAITING, period=nxt)
    if not write:
        return Outcome("due", f"due: {nxt} from {ctx.hook.origin}'s {_day(run_)} run", EXIT_DONE,
                       period=nxt, run=run_)
    doc = {"collection_id": ctx.codex.collection_id, "period": nxt, "run": run_,
           "from": {"snapshot": newest, "run": current}, "step": "due", "moved": False, "scan": None,
           "steps": {}, "failure": None, "last": _last_of(mk)}
    _done(ctx, doc, "due", started, {"slices": len(slices), "runs_offered": len(runs),
                                     "complete": len(recs)})
    return None


def _write_due_waiting(ctx: _Ctx, mk: dict | None, period: str, says: str) -> None:
    update_state.write(ctx.root, ctx.name, {
        "collection_id": ctx.codex.collection_id, "period": period, "step": "due",
        "moved": False, "waiting": {"step": "due", "says": says, "at": _iso()},
        "last": _last_of(mk)})


def _live_due(ctx: _Ctx, mk: dict | None, *, write: bool = True) -> Outcome | None:
    """The live chain's due: None when a snapshot is to be made (the marker
    then names step `records`); else what the pass says instead."""
    from . import snapshot as sn
    sid, why = live_target(ctx.root, ctx.name, ctx.codex, now=ctx.now, mk=mk)
    if sid is None:
        return Outcome("not-due", f"up to date: {why}", EXIT_DONE)
    if not write:
        return Outcome("due", f"due: snapshot {sid} ({why})", EXIT_DONE, period=sid)
    doc = {"collection_id": ctx.codex.collection_id, "chain": LIVE, "period": sid, "run": None,
           "snapshot_kind": "within" if sn.is_within(sid) else "period", "step": "due", "moved": False,
           "steps": {}, "failure": None, "last": _last_of(mk), "missed": (mk or {}).get("missed")}
    _done(ctx, doc, "due", _iso(), {"snapshot": sid, "why": why})
    return None


def _live_missed(ctx: _Ctx, mk: dict, started: str, error: Exception) -> dict:
    """A period the live chain cannot make (`PastCutoff`): recorded MISSED,
    its staged build cleared, the chain done — never retried, the next
    period's snapshot follows (cutoff_hold.py, BOUNDED)."""
    from app.pack import build as pack_build

    from . import records as rec
    pack_build.clean_build_state(ctx.root / ctx.name / rec.STATE / rec.BUILD)
    steps = dict(mk.get("steps") or {})
    steps["records"] = {"start": started, "end": _iso(), "counts": {"missed": True}}
    mk = {**mk, "steps": steps, "step": "done", "finished": _iso(), "failure": None,
          "missed": {"period": mk["period"], "says": str(error)[:500], "at": _iso()}}
    mk.pop("waiting", None)
    update_state.write(ctx.root, ctx.name, mk)
    ctx.log(f"snapshot {mk['period']} MISSED — {error}")
    return mk


def _live_unchanged(ctx: _Ctx) -> str | None:
    """The newest snapshot's id when the staged build's parts are exactly
    its parts (slice, number, root): a snapshot within the period would
    freeze nothing new. None otherwise."""
    import sqlite3

    from . import records as rec
    from . import snapshot as sn
    base = ctx.root / ctx.name
    held = sn.held_ids(base / "shard")
    if not held:
        return None
    prev = sn.load(base / "shard" / "snapshots" / f"{held[-1]}.json")
    db_path = base / rec.STATE / rec.BUILD / ".build" / "build.db"
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        built = {(r[0], int(r[1]), r[2]) for r in con.execute("SELECT slice, n, root FROM shards")}
    finally:
        con.close()
    return held[-1] if built == {(x.slice, x.n, x.root) for x in prev.shards} else None


def _last_of(mk: dict | None) -> dict | None:
    """The finished update a new period's marker keeps a line of."""
    if mk is None:
        return None
    if mk.get("step") == "done":
        return {"period": mk.get("period"), "run": mk.get("run"), "finished": mk.get("finished"),
                "counts": ((mk.get("steps") or {}).get("snapshot") or {}).get("counts")}
    return mk.get("last")


# ---- fetch ------------------------------------------------------------------

def _at_run(ctx: _Ctx, run_: str):
    return dataclasses.replace(ctx.collection, snapshot=run_)


def _fetch(ctx: _Ctx, mk: dict, started: str) -> dict:
    from app.store import db
    from app.acquire import engine
    from app.acquire.claim import AcquisitionBusy
    from app.acquire.spec import DiskPreflightError, LicenseAckRequiredError
    c = _at_run(ctx, mk["run"])
    profile = c.profile
    if not profile:
        raise _Refused(f"{ctx.name}: no profile resolves its slices, so nothing can be fetched")
    try:
        # invariant 9 before the first byte, the mend's Range requests too
        engine._require_license_ack(ctx.spec, c)
    except LicenseAckRequiredError as e:
        raise _Refused(str(e)) from None
    got: dict = {}
    con = db.connect(c)
    try:
        plan = engine.plan_acquisition(con, c, ctx.spec, profile)
        # nothing left to fetch (a pass that stopped in the mend, or failed
        # its check): straight to the check, never a disk preflight sized
        # for the whole run
        if plan.files_pending:
            try:
                got = engine.run_acquisition(con, c, ctx.spec, profile, stop=ctx.stop)
            except LicenseAckRequiredError as e:
                raise _Refused(str(e)) from None
            except AcquisitionBusy as e:
                # the worker fetches this collection now: waiting, never a try
                # counted toward MAX_TRIES (the seventh read: three nights beside
                # a long worker fetch and the update waited for a human)
                raise _Waiting(f"another process is fetching {ctx.name} now ({e.holder}); "
                               f"asked again next time") from None
            except DiskPreflightError as e:
                raise _Failed(f"not enough free space for run {mk['run']}: {e}") from None
            if ctx.stop.is_set() or got.get("stopped") or got.get("aborted"):
                raise _Stopped(str(got.get("stopped") or "the fetch was interrupted, partial files kept"))
            if got.get("failed"):
                raise _Failed(f"{got['failed']} of {got['total']} file(s) of run {mk['run']} failed to fetch; "
                              f"each is tried again after its backoff")
            plan = engine.plan_acquisition(con, c, ctx.spec, profile)
    finally:
        con.close()
    if plan.files_pending:
        raise _Waiting(f"{plan.files_pending} file(s) of run {mk['run']} still to fetch "
                       f"({got.get('waiting', 0)} waiting out a backoff)")
    checked = _held_to_origin(ctx, c, mk)
    return _done(ctx, mk, "fetch", started, {
        "files": plan.files_total, "fetched": got.get("fetched", 0), "adopted": got.get("adopted", 0),
        "bytes": plan.bytes_total, "verified": len(checked),
        "mended": [m.to_dict() for m in checked if m.state != "ok"]})


def _held_to_origin(ctx: _Ctx, c, mk: dict) -> list:
    """THE ORIGIN'S OWN CHECKSUM, where the hook names it (`expected`:
    wikidata's md5sums line, wikipedia's dumpstatus.json): each fetched file
    held to it, and MENDED where it differs (app/acquire/repair.py: resumed
    from its length, or its bad bzip2 units fetched again by Range — never a
    dumb full re-download where they can be told apart). A mismatch is the
    FETCH failing, never the run. A file that must go again in full has its
    row reset, so the next fetch takes it whole after its backoff (the
    engine's RETRY_BACKOFF_S), and the step fails, said and counted."""
    from app.acquire import completion, repair, transport_https, zipdelta
    from app.acquire.spec import TransportError
    from app.transfer.bucket import Priority
    from app.transfer.manager import Direction, get_manager
    expected = getattr(ctx.hook, "expected", None)
    if not callable(expected):
        return []
    try:
        wants = expected(mk["run"], held_slices(ctx.collection, ctx.spec), c.corpus_dir,
                         fetch=lambda recs: ctx.fetch_records(ctx.spec, recs))
    except ValueError as e:
        raise _Failed(str(e)) from None
    except completion.OriginAway as e:
        raise _Waiting(f"the origin did not answer for its checksums: {e}") from None
    endpoint = ctx.spec.endpoints[0]
    base = endpoint.url.rstrip("/")
    headers = transport_https.headers_for(endpoint)
    out: list = []
    again: list = []
    for want in wants:
        path = Path(c.corpus_dir) / want.rel_path
        if not path.is_file():
            again.append(repair.Mended(want.rel_path, "again", f"{path.name} is not on disk: fetched again in full"))
            continue
        # the budget's bucket at the update's class, no stop bound: a stop
        # ends the mend at its range or region (invariant 2), recorded
        with get_manager().bind(Priority.BACKFILL, Direction.DOWN, endpoint_key=base):
            try:
                m = repair.ensure(path, want, url=f"{base}/{want.rel_path}", headers=headers, stop=ctx.stop,
                                  log=ctx.log)
            except repair.Stopped as e:
                raise _Stopped(str(e)) from None
            except (transport_https.RangeUnsupported, zipdelta.RangeUnsupported) as e:
                m = repair._again(path, want, f"the origin does not serve Range ({e}), so it cannot be "
                                              f"resumed or mended", 0, time.monotonic())
            except TransportError as e:
                raise _Waiting(f"the origin did not answer the mend of {path.name} (resumed next time from "
                               f"where it stopped): {e}") from None
        out.append(m)
        if m.state == "again":
            again.append(m)
        elif m.state != "ok":
            ctx.log(m.says)
    _note_rows(ctx, c, out, again)
    if again:
        raise _Failed("; ".join(m.says for m in again[:3]))
    return out


def _note_rows(ctx: _Ctx, c, checked: list, again: list) -> None:
    """The engine's rows: a mended file's digest is its new bytes'; a file
    to go again is pending, after its backoff."""
    from app.store import db
    mended = [m for m in checked if m.state in ("cut", "resumed", "mended") and m.blake2]
    if not (mended or again):
        return
    con = db.connect(c)
    try:
        con.execute("BEGIN IMMEDIATE")
        for m in mended:
            con.execute("UPDATE fetch_files SET blake2=?, bytes_fetched=?, updated_at=? "
                        "WHERE source_id=? AND rel_path=?",
                        (m.blake2, m.size, int(time.time()), ctx.spec.source_id, m.rel_path))
        for m in again:
            con.execute("UPDATE fetch_files SET fetch_done=0, bytes_fetched=0, error=?, retries=retries+1, "
                        "updated_at=? WHERE source_id=? AND rel_path=?",
                        (m.says[:500], int(time.time()), ctx.spec.source_id, m.rel_path))
        con.execute("COMMIT")
    finally:
        con.close()


# ---- run --------------------------------------------------------------------

def _run_moves(ctx: _Ctx, mk: dict, started: str) -> dict:
    from app.engines import collections as collections_mod
    from app.store import db
    from app.engines import discovery

    from . import lock as lock_mod
    run_ = mk["run"]
    if not mk.get("moved"):
        # THE CURRENT RUN MOVES (origin_run.current_run): written first, a
        # commit of its own — from here discovery, acquisition and the next
        # snapshot read the new run, and a crash resumes with it moved
        mk = {**mk, "moved": True,
              "steps": {**(mk.get("steps") or {}), "run": {"start": started}}}
        update_state.write(ctx.root, ctx.name, mk)
        ctx.log(f"the collection reads run {run_} now")
    if not _scanned(mk, run_):
        try:
            ctx.take_lock("hold collection update (the scan of the new run)")
        except lock_mod.Held as e:
            raise _Waiting(f"the node scans run {run_} itself (it holds {ctx.name}: {e})") from None
        c = collections_mod.by_name(ctx.name)
        if c is None or c.snapshot != run_:
            raise _Failed(f"the collection does not read run {run_} after the move "
                          f"(it reads {getattr(c, 'snapshot', None)})")
        con = db.connect(c)
        try:
            # an operator pass waits for a sister's scan of the folder (W1)
            stats = discovery.sync_collection(con, c, stop=ctx.stop, wait_turn=True)
        finally:
            con.close()
        if stats.get("interrupted"):
            raise _Stopped("the scan of the new run, committed batch by batch")
        if stats.get("error"):
            raise _Failed(f"the scan of run {run_}: {stats['error']}")
        mk = update_state.read(ctx.root, ctx.name) or mk
    if not _scanned(mk, run_):
        scan = mk.get("scan") or {}
        waits_on = scan.get("again") or scan.get("busy")
        if waits_on and scan.get("run") == run_:
            # a container the scan is still building (wikidata's bounded,
            # resuming pack build: its scan says "again") is not one it
            # could not read — a deferral, spending no try; the strikes of
            # 2026-12-03..05 were this; nor is one another process is
            # writing (its `busy`: deferral is not failure)
            raise _Waiting(f"the scan of run {run_} resumes a container still being built "
                           f"({waits_on})")
        raise _Failed(read_in_part(run_, scan))
    return _done(ctx, mk, "run", started, dict((mk.get("scan") or {}).get("counts") or {}))


def read_in_part(run_: str, scan: dict) -> str:
    """Why a run read in part is refused, naming the files the scan could not
    enumerate (`note_scan` keeps them): the log that also names them
    rotates, and wikidata's failure of 2026-12-05 outlived it."""
    named = scan.get("unenumerable") or []
    where = "; ".join(named) if named else "the collection's log names them"
    count = (scan.get("counts") or {}).get("container_errors") or "?"
    return (f"the scan of run {run_} met {count} file(s) it could not enumerate "
            f"({where}); nothing is built from a run read in part")


def _scanned(mk: dict, run_: str) -> bool:
    scan = mk.get("scan") or {}
    return scan.get("run") == run_ and bool(scan.get("complete"))


def note_scan(collection, stats: dict) -> None:
    """Discovery's last word on a scan (app/engines/discovery.py `sync_collection`,
    after its last commit): when the collection is in an update whose run
    has moved and this scan read that run whole, the marker says so — by
    whichever process ran it, this pass or the node's worker. One stat of
    the marker for every other scan."""
    run_ = getattr(collection, "snapshot", None)
    if not run_ or stats.get("interrupted") or stats.get("error"):
        return
    p = Path(collection.manifest_path).parent / update_state.FILE
    if not p.exists():
        return
    mk = update_state.read_at(p)
    if mk is None or mk.get("step") != "run" or not mk.get("moved") or mk.get("run") != run_:
        return
    errors = int(stats.get("container_errors") or 0)
    update_state.write_at(p, {**mk, "scan": {
        "run": run_, "complete": errors == 0, "at": _iso(),
        "counts": {k: stats.get(k, 0) for k in ("seen", "added", "changed", "missing_txt", "relocated",
                                                 "withdrawn", "container_errors")},
        # which files, so the failure names them after the log rotated away
        "unenumerable": list(stats.get("unenumerable") or []),
        # the scan resumes a container next round (a pack still building):
        # the run step defers instead of counting a failure
        "again": stats.get("again"),
        # another process writes a container (a pack under derived.Busy):
        # the run step waits on it as on `again`
        "busy": stats.get("busy")}})


# ---- records, snapshot --------------------------------------------------------

def _locked(ctx: _Ctx, what: str) -> None:
    from . import lock as lock_mod
    try:
        ctx.take_lock(f"hold collection update ({what})")
    except lock_mod.Held as e:
        raise _Waiting(f"{what} needs the collection's writers, and {e}; the worker's update keeper "
                       f"pauses it itself, by hand `louise node pause {ctx.name}`") from None


def _sister_not_taken(ctx: _Ctx, name: str, run_: str) -> str | None:
    """Why sister `name`'s records are not this update's records of run
    `run_`, in words, or None where they are: her newest snapshot was read in
    that very run (`origin_run.run_of`), she holds every slice this
    collection holds, and the two differ in nothing that decides a record
    byte but what `records build --records-from` admits (the slicing places a
    line, the layers cut its chunks: `seed.record_differences`). The build
    checks the same again (`records.build`), so a sister that passes here and
    not there FAILS the step, never builds something else."""
    from app.engines import collections as collections_mod
    from . import seed
    from app.store import collection_files
    her = collections_mod.by_name(name)
    if her is None or getattr(her, "codex", None) is None:
        return "not held here"
    if Path(her.manifest_path).resolve() != (collection_files.at(ctx.root / name, "state/manifest.sqlite")).resolve():
        return f"not under {ctx.root}"
    try:
        snap = seed.latest_snapshot(ctx.root, name)
    except Exception:   # noqa: BLE001 — none, or unreadable: nothing to take
        return "holds no snapshot"
    had = origin_run.run_of(her.codex, snap)
    if had != run_:
        return f"her newest snapshot was read in run {had}"
    other = [d for d in seed.record_differences(her.codex, ctx.codex) if d not in ("slicing", "layers")]
    if other:
        return f"her records differ in {', '.join(other)}"
    mine, hers = getattr(ctx.collection, "slices", "all"), getattr(her, "slices", "all")
    if hers != "all" and (mine == "all" or not set(mine or ()) <= set(hers or ())):
        return "she does not hold every slice this collection holds"
    return None


def _writer_away(ctx: _Ctx, writer: str, run_: str) -> str | None:
    """Why the writer of the update's group will not build the records of
    run `run_`, in words, or None while she may: her update held for memory,
    waiting for a human, or reading a newer run."""
    wmk = update_state.read(ctx.root, writer) or {}
    if wmk.get(MEMORY_HOLD):
        return f"{writer}'s update is held for memory"
    if int((wmk.get("failure") or {}).get("tries") or 0) >= MAX_TRIES:
        return f"{writer}'s update waits for a human"
    if wmk.get("run") and str(wmk["run"]) > str(run_):
        return f"{writer}'s update reads a newer run, {wmk['run']}"
    return None


def _records_from(ctx: _Ctx, mk: dict) -> str:
    """WHOSE RECORDS THE RECORDS STEP TAKES (W6; operator, 2026-12-20: "se ci
    sono lavori in corso da fare, questo viene fatto una sola volta"): a
    sister's (app/hold/parse_share.py `update_group`) that holds this run's
    records already (`_sister_not_taken`), parsed by none here; else this
    collection's own previous snapshot's, the changed units parsed — where
    she is the group's writer, alone, or the writer will not build them
    (`_writer_away`), or has not within SISTER_WAIT. Otherwise `_Waiting`:
    the writer builds first and this step takes hers after (deferral, not
    failure: nothing counted). The live chain has no run: its own."""
    from . import parse_share
    run_ = mk.get("run")
    if mk.get("chain") == LIVE or not run_:
        return ctx.name
    g = parse_share.update_group(ctx.collection)
    if g.alone:
        return ctx.name
    for name in g.names:
        if _sister_not_taken(ctx, name, run_) is None:
            ctx.log(f"the records of run {run_} are {name}'s, who built them: taken, none parsed "
                    f"(sisters parse once, 02 §2.7)")
            return name
    if g.writer in (None, ctx.name):
        return ctx.name
    away = _writer_away(ctx, g.writer, run_)
    if away:
        ctx.log(f"builds its own records of run {run_}: {away}")
        return ctx.name
    wait = mk.get("sister_wait") or {}
    if wait.get("writer") != g.writer or wait.get("run") != run_:
        wait = {"writer": g.writer, "run": run_, "since": _iso(ctx.now)}
        update_state.write(ctx.root, ctx.name, {**mk, "sister_wait": wait})
    until = datetime.strptime(wait["since"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) + SISTER_WAIT
    if ctx.now >= until:
        ctx.log(f"builds its own records of run {run_}: {g.writer}'s were not built within "
                f"{SISTER_WAIT.total_seconds() / 3600:g} h")
        return ctx.name
    raise _Waiting(f"waits for {g.writer}'s records of run {run_} (sisters parse once, 02 §2.7); "
                   f"builds its own after {until:%Y-%m-%d %H:%M} UTC if hers are not there")


def _records(ctx: _Ctx, mk: dict, started: str) -> dict:
    from . import equivalence
    from . import records as rec
    records_from = _records_from(ctx, mk)
    _locked(ctx, "the records build")
    try:
        equivalence.require_reference(ctx.root, ctx.name, ctx.codex, use="build its records")
    except equivalence.NotEquivalent as e:
        raise _Refused(str(e)) from None
    from app.pack import build as pack_build
    # the count the build is made beside (images-follow-text.md F2), read before it
    seen_docs = corpus_docs(ctx.root, ctx.name, ctx.codex) if mk.get("chain") == LIVE else None
    try:
        got = rec.build(ctx.root, ctx.name, corpus_dir=ctx.collection.corpus_dir, snapshot_id=mk["period"],
                        records_from=records_from, stop=ctx.stop, log=ctx.log)
    except pack_build.PastCutoff as e:
        if mk.get("chain") != LIVE:
            raise
        return _live_missed(ctx, mk, started, e)
    if got.interrupted:
        raise _Stopped("the records build, staged and resumable")
    counts = {"records": got.records, "parts": got.shards, "skipped": got.skipped}
    if seen_docs is not None:
        counts["corpus_docs"] = seen_docs
    if records_from != ctx.name:
        counts["taken_from"] = records_from
    mk = {k: v for k, v in mk.items() if k != "sister_wait"}
    return _done(ctx, mk, "records", started, counts)


def _seen_docs(mk: dict) -> dict:
    """The records step's `corpus_docs`, carried to the snapshot's counts,
    which the finished update's `last` keeps (`_last_of`)."""
    n = (((mk.get("steps") or {}).get("records") or {}).get("counts") or {}).get("corpus_docs")
    return {} if n is None else {"corpus_docs": n}


def _snapshot(ctx: _Ctx, mk: dict, started: str) -> dict:
    from . import snapshot as sn
    _locked(ctx, "the snapshot")
    if mk.get("chain") == LIVE and sn.is_within(mk["period"]):
        same = _live_unchanged(ctx)
        if same is not None:
            # NOTHING CHANGED since the newest snapshot: none is made, the
            # staged build is cleared (a later build plans afresh), and the
            # chain looks again in WITHIN_EVERY
            from app.pack import build as pack_build

            from . import records as rec
            pack_build.clean_build_state(ctx.root / ctx.name / rec.STATE / rec.BUILD)
            ctx.release_lock()
            ctx.log(f"snapshot {mk['period']} not made: every part is {same}'s, nothing changed")
            return _done(ctx, mk, "snapshot", started, {"unchanged": same, **_seen_docs(mk)})
    try:
        snap = sn.create(ctx.root, ctx.name, snapshot_id=mk["period"], log=ctx.log,
                         stated=lambda b: state_peak(ctx.root, ctx.name, "snapshot", b),
                         stop=ctx.stop.is_set)
    except sn.Stopped as e:
        raise _Stopped(str(e)) from None
    if snap.origin_run != mk["run"]:
        raise _Failed(f"snapshot {snap.snapshot_id} names run {snap.origin_run}, the update {mk['run']}")
    prev = sn._previous(ctx.root / ctx.name / "shard", snap.snapshot_id)
    signed = 0
    try:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    except Exception as e:   # noqa: BLE001 — no key: held unsigned (09 §9.4), and never published
        ctx.log(f"snapshot {snap.snapshot_id} unsigned: {e}")
    else:
        signed = len(sn.sign_snapshot(ctx.root, ctx.name, snap, key, now=_iso())["signatures"])
    d = snap.delta
    out = _done(ctx, mk, "snapshot", started, {
        "records": snap.records, "added": len(d.added), "changed": len(d.changed),
        "tombstoned": len(d.tombstoned), "parts": len(snap.shards),
        "reissued": len(sn.reissued(prev, snap)), "signed": signed, "hash": snap.hash, **_seen_docs(mk)})
    ctx.release_lock()                    # the embedding is the node's, which needs it back
    return out


# ---- embed ------------------------------------------------------------------

#: the four (rdf_done, fts_done) a document waiting for its vectors can be at
_WAITING_AT = ((0, 0), (0, 1), (1, 0), (1, 1))
#: the first document still waiting for its vectors from a rowid on: each
#: probe a full equality prefix of idx_documents_scope with its rowid tail,
#: so the walk starts AT the cursor and stops at the first that is not
#: errored (scheduling.md §5 pitfall 2: the rowid bound is a range only when
#: every column before it is constrained by equality)
EMBED_FIRST_SQL = ("SELECT rowid FROM documents INDEXED BY idx_documents_scope "
                   "WHERE in_scope=1 AND rdf_done=? AND fts_done=? AND embed_done=0 AND rowid>=? "
                   "AND error IS NULL ORDER BY rowid LIMIT 1")
EMBED_LEFT_SQL = ("SELECT COUNT(*) FROM (SELECT 1 FROM documents INDEXED BY idx_documents_scope "
                  "WHERE in_scope=1 AND rdf_done=? AND fts_done=? AND embed_done=0 AND rowid>=? "
                  "AND error IS NULL LIMIT ?)")


def embed_waiting(con, cursor: int = 0) -> int | None:
    """The rowid of the first document from `cursor` on still waiting for
    its vectors, or None."""
    found = [r[0] for r in (con.execute(EMBED_FIRST_SQL, (rdf, fts, cursor)).fetchone()
                            for rdf, fts in _WAITING_AT) if r is not None]
    return min(found) if found else None


def embed_left(con, cursor: int = 0, cap: int = EMBED_COUNT_CAP) -> int:
    return sum(con.execute(EMBED_LEFT_SQL, (rdf, fts, cursor, cap)).fetchone()[0]
               for rdf, fts in _WAITING_AT)


def _embed(ctx: _Ctx, mk: dict, started: str) -> dict:
    from app.engines import collections as collections_mod
    from app.store import db
    c = collections_mod.by_name(ctx.name) or ctx.collection
    con = db.connect(c)
    try:
        mode = str(db.get_scope(con).get("embed_mode") or c.embed_mode_default or "").lower()
        if mode != "all":
            return _done(ctx, mk, "embed", started, {"embedded_here": False, "mode": mode or "unset"})
        cursor = int(mk.get("embed_cursor") or 0)
        first = embed_waiting(con, cursor)
        if first is not None:
            left = embed_left(con, first)
            if first != cursor:
                mk = {**mk, "embed_cursor": first}
                update_state.write(ctx.root, ctx.name, mk)
            raise _Waiting(f"embedding what changed: {_count(left)}{'+' if left >= EMBED_COUNT_CAP else ''} "
                           f"document(s) to go on the node's encoder")
    finally:
        con.close()
    scan = (mk.get("scan") or {}).get("counts") or {}
    return _done(ctx, mk, "embed", started, {"embedded_here": True,
                                             "reopened": int(scan.get("changed", 0)) + int(scan.get("added", 0))})


# ---- old run ------------------------------------------------------------------

def old_run_files(ctx: _Ctx, prev: str) -> list[str]:
    """The previous run's files the collection held: the spec's files of
    that run, under the collection's profile (no listing asked of the
    origin: a dated run names its files)."""
    from app.acquire import engine
    files = engine._list_and_filter(ctx.spec, ctx.collection.profile, prev)
    return [f.rel_path for f in files if f"/{prev}/" in f"/{f.rel_path}"]


def rows_naming_run(collection, run: str) -> tuple[int, str] | None:
    """(how many, one path) of the live documents whose locator names run
    `run`'s directory (`/<run>/`, as `old_run_files` names its files), or
    None. A tombstone keeps the last unit's locator by design (02 §2.2): only
    rows without an error count. One pass over the manifest, once a run."""
    from app.store import db
    con = db.read_only_connect(collection)
    if con is None:
        return None
    try:
        n, example = con.execute(
            "SELECT COUNT(*), MIN(path) FROM documents WHERE error IS NULL AND instr(path, ?) > 0",
            (f"/{run}/",)).fetchone()
    finally:
        con.close()
    return (int(n), str(example)) if n else None


def _old_run(ctx: _Ctx, mk: dict, started: str) -> dict:
    from app.store import db

    from . import cascade
    prev, run_ = (mk.get("from") or {}).get("run"), mk["run"]
    if not prev or prev >= run_:
        return _done(ctx, mk, "old-run", started, {"files": 0, "bytes": 0, "run": prev})
    gate = cascade.old_run_gate(ctx.root, ctx.name, ctx.codex, mk["period"])
    if not gate.open:
        raise _Waiting(gate.says)
    corpus = Path(ctx.collection.corpus_dir)
    rels = old_run_files(ctx, prev)
    named = rows_naming_run(ctx.collection, prev)
    if named:
        # NOTHING A LIVE ROW STILL READS GOES (2026-12-18): wikidata's scan of
        # 12-10 left every entity's row on the 20261012 lines (relocated
        # unhashed, app/engines/discovery.py before 91b8479d); this step unlinked the
        # dump and then tried the 99 GB pack those rows' records were taken
        # from — saved only by an IsADirectoryError. A row whose path names
        # the old run means the scan of the new one is not whole: waited for
        raise _Waiting(f"{named[0]:,} live document(s) still read run {prev} (e.g. {named[1]}): its "
                       f"files stay until the scan of run {run_} has moved them")
    deleted, freed = 0, 0
    import shutil
    from app.store import derived
    for rel in rels:
        if ctx.stop.is_set():
            raise _Stopped(f"deleting run {prev}, {deleted} of {len(rels)} file(s) gone")
        f = corpus / rel
        # the file, a partial fetch of it, and what was DERIVED from it
        # beside it (a pack under `.pack/`, re-creatable, invariant 6); a
        # derived copy on the fast drive is the cache's to age out
        beside = sorted((f.parent / derived.BESIDE).glob(f.name + "*")) \
            if (f.parent / derived.BESIDE).is_dir() else []
        for p in (f, f.with_name(f.name + ".part"), *beside):
            if p.is_dir() and not p.is_symlink():
                # a pack is a DIRECTORY named after its dump: removed whole,
                # and only here, after `rows_naming_run` found no reader
                size = sum(q.stat().st_size for q in p.rglob("*") if q.is_file() and not q.is_symlink())
                shutil.rmtree(p)
                freed += size
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            p.unlink()
            if p.parent == f.parent:
                deleted += 1
            freed += size
    for d in sorted({(corpus / rel).parent for rel in rels}, reverse=True):
        for empty in (d / derived.BESIDE, d):
            try:
                empty.rmdir()
            except OSError:
                pass
    con = db.connect(ctx.collection)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.executemany("DELETE FROM fetch_files WHERE source_id=? AND rel_path=?",
                        [(ctx.spec.source_id, r) for r in rels])
        con.execute("COMMIT")
    finally:
        con.close()
    ctx.log(f"run {prev} left the corpus: {deleted} file(s), {_gb(freed)} GB ({gate.says})")
    return _done(ctx, mk, "old-run", started, {"files": deleted, "bytes": freed, "run": prev})


_STEPS: dict[str, Callable] = {"fetch": _fetch, "run": _run_moves, "records": _records,
                               "snapshot": _snapshot, "embed": _embed, "old-run": _old_run}


# --------------------------------------------------------------------------
# the dry run

def _dry_run(ctx: _Ctx) -> Outcome:
    """What the pass would do now, and what it would fetch: no byte moved,
    nothing written (the origin is asked whether its run is complete)."""
    import shutil

    from app.store import db
    from app.acquire import engine
    from app.acquire import spec as acquire_spec
    mk = update_state.read(ctx.root, ctx.name)
    in_progress = mk is not None and mk.get("step") not in (None, "due", "done")
    if live(ctx.codex):
        if in_progress:
            return Outcome("dry-run", f"snapshot {mk['period']}, resuming at step {mk['step']}", EXIT_DONE,
                           period=mk["period"], step=mk["step"])
        out = _live_due(ctx, mk, write=False)
        return dataclasses.replace(out, state="dry-run")
    if in_progress:
        period, run_, step = mk["period"], mk["run"], mk["step"]
    else:
        out = _due(ctx, mk, write=False)
        if out.state != "due":
            return dataclasses.replace(out, state="dry-run" if out.exit == EXIT_DONE else out.state)
        period, run_, step = out.period, out.run, "fetch"
    c = _at_run(ctx, run_)
    con = db.connect(c)
    try:
        plan = engine.plan_acquisition(con, c, ctx.spec, c.profile)
    finally:
        con.close()
    declared = acquire_spec.estimated_bytes_for(ctx.spec, c.profile)
    need = int((declared if declared is not None else plan.bytes_pending) * engine._DISK_HEADROOM)
    try:
        free = shutil.disk_usage(c.corpus_dir).free
    except OSError:
        free = None
    slices = held_slices(ctx.collection, ctx.spec)
    fetch = {"files": plan.files_total, "files_pending": plan.files_pending,
             "bytes_total": plan.bytes_total, "bytes_pending": plan.bytes_pending,
             "bytes_estimated": declared, "free": free, "need": need,
             "slices": slices, "profile": c.profile}
    size = plan.bytes_pending or declared
    room = "" if free is None else (f"; {_gb(free)} GB free at {c.corpus_dir}"
                                    + ("" if free >= need else f" — NOT ENOUGH, the fetch needs {_gb(need)} GB"))
    says = (f"update {period} from {ctx.hook.origin}'s {_day(run_)} run"
            + (f", resuming at step {step}" if in_progress else "")
            + f": fetch {plan.files_pending} of {plan.files_total} file(s) of {len(slices)} slice(s), "
              f"{_gb(size)} GB{room}")
    return Outcome("dry-run", says, EXIT_DONE, period=period, run=run_, step=step,
                   plan={"fetch": fetch})


# --------------------------------------------------------------------------
# shown: `hold collection show`, the Library card

def describe(root, name: str, codex=None) -> dict[str, Any]:
    """The update's state in plain words, from the marker and what is on
    disk — never the origin, never a long query."""
    from . import collection as col
    root = Path(root)
    if codex is None:
        name, codex = col.resolve(root, name)
    why = not_updated(codex)
    if why is not None:
        return {"state": "not-updated", "says": f"not updated by cadence: {why}"}
    if origin_names_run(codex):
        return {"state": "waits-recreation", "says": origin_form_wait(root, name, codex)}
    mk = update_state.read(root, name)
    if live(codex):
        return _describe_live(root, name, codex, mk)
    period = next_period(root, name, codex)
    if mk is None:
        if period is None:
            return {"state": "no-snapshot", "says": "no update yet: the first snapshot is built by hand"}
        return {"state": "idle", "says": f"next update {period[1]} after "
                                         f"{period[2]:%Y-%m-%d %H:%M} {codex.origin.clock}"}
    step = mk.get("step")
    out = {"state": step, "period": mk.get("period"), "run": mk.get("run"), "step": step,
           "failure": mk.get("failure"), "waiting": (mk.get("waiting") or {}).get("says")}
    head = f"update {mk.get('period')}"
    failure = mk.get("failure")
    if failure:
        tries = int(failure.get("tries") or 0)
        tail = ("waits for a human (`hold collection update --retry`)" if tries >= MAX_TRIES
                else f"tried again next night ({tries} of {MAX_TRIES})")
        out["says"] = f"{head}: step {failure.get('step')} failed — {failure.get('error')}; {tail}"
        return out
    if step == "done":
        counts = ((mk.get("steps") or {}).get("snapshot") or {}).get("counts") or {}
        changed = sum(int(counts.get(k) or 0) for k in ("added", "changed", "tombstoned"))
        fin = _local_hhmm(mk.get("finished"))
        from . import snapshot as sn
        nxt = (f"; next update {period[1]} after {period[2]:%Y-%m-%d}" if period is not None
               and sn.period_of(period[0]) == mk.get("period") else "")   # a snapshot within it too
        out["says"] = f"{head}: done {fin}, {_count(changed)} records changed{nxt}"
        return out
    if step == "due":
        out["says"] = f"{head}: {(mk.get('waiting') or {}).get('says') or 'due: asking the origin'}"
        return out
    if mk.get("waiting"):
        out["says"] = f"{head}: {mk['waiting']['says']}"
        if step == "fetch":
            out["says"] += "; " + _fetch_progress(root, name, codex, mk)
        return out
    words = {"fetch": lambda: f"fetching {_fetch_progress(root, name, codex, mk)}",
             "run": lambda: f"reading run {mk.get('run')} (what changed is re-opened, what it no longer "
                            f"holds withdrawn)",
             "records": lambda: f"building the records of {mk.get('period')} from run {mk.get('run')}",
             "snapshot": lambda: f"freezing snapshot {mk.get('period')}",
             "embed": lambda: "embedding what changed",
             "old-run": lambda: f"deleting run {(mk.get('from') or {}).get('run')} from the corpus"}
    out["says"] = f"{head}: " + words.get(step, lambda: str(step))()
    return out


def _describe_live(root: Path, name: str, codex, mk: dict | None) -> dict[str, Any]:
    """The live chain's state in plain words (`describe`)."""
    sid, why = live_target(root, name, codex, mk=mk)
    nxt = f"snapshot {sid} is due ({why})" if sid is not None else why
    if mk is None or mk.get("chain") != LIVE:
        return {"state": "idle", "says": nxt}
    step = mk.get("step")
    out = {"state": step, "period": mk.get("period"), "step": step, "failure": mk.get("failure"),
           "waiting": (mk.get("waiting") or {}).get("says"), "missed": mk.get("missed")}
    head = f"snapshot {mk.get('period')}"
    failure = mk.get("failure")
    if failure:
        tries = int(failure.get("tries") or 0)
        tail = ("waits for a human (`hold collection update --retry`)" if tries >= MAX_TRIES
                else f"tried again next night ({tries} of {MAX_TRIES})")
        out["says"] = f"{head}: step {failure.get('step')} failed — {failure.get('error')}; {tail}"
    elif step == "done":
        counts = ((mk.get("steps") or {}).get("snapshot") or {}).get("counts") or {}
        fin = _local_hhmm(mk.get("finished"))
        did = ("MISSED: a record changed after its cutoff" if (mk.get("missed") or {}).get("period")
               == mk.get("period") else
               f"not made, nothing changed since {counts['unchanged']}" if counts.get("unchanged") else
               f"made, {_count(sum(int(counts.get(k) or 0) for k in ('added', 'changed', 'tombstoned')))} "
               f"records changed")
        out["says"] = f"{head}: {did} ({fin}); {nxt}"
    elif mk.get("waiting"):
        out["says"] = f"{head}: {mk['waiting']['says']}"
    else:
        out["says"] = f"{head}: " + {"records": "building its records",
                                     "snapshot": "freezing it"}.get(step, str(step))
    return out


def _local_hhmm(iso: str | None) -> str:
    if not iso:
        return "?"
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone() \
            .strftime("%H:%M")
    except ValueError:
        return iso


def _fetch_progress(root: Path, name: str, codex, mk: dict) -> str:
    """"7 of 11 languages, 41 of 62 GB": the held slices whose every file
    of the run is on disk whole, and the bytes on disk (a `.part` counted
    as far as it has come) of what the profile is estimated at."""
    from app.engines import collections as collections_mod
    from app.acquire import engine
    from app.acquire import spec as acquire_spec
    try:
        c = collections_mod.by_name(name)
        spec = origin_run.spec_of(codex)
        run_ = mk.get("run")
        slices = held_slices(c, spec)
        corpus = Path(c.corpus_dir)
        done_slices, have = 0, 0
        mending: list[str] = []
        for s in slices:
            prof = spec.slice_profiles.get(s)
            files = engine._list_and_filter(spec, prof, run_) if prof else []
            whole = bool(files)
            for f in files:
                p = corpus / f.rel_path
                part = p.with_name(p.name + ".part")
                if p.is_file():
                    have += p.stat().st_size
                    said = _mending(p)
                    if said:
                        mending.append(said)
                else:
                    whole = False
                    if part.is_file():
                        have += part.stat().st_size
            done_slices += whole
        total = acquire_spec.estimated_bytes_for(spec, c.profile)
        word = "languages" if all(s.startswith("lang=") for s in slices) else "slices"
        return f"{done_slices} of {len(slices)} {word}, {_gb(have)} of {_gb(total)} GB" + \
            "".join(f"; {m}" for m in mending[:3])
    except Exception as e:   # noqa: BLE001 — a show never fails on progress
        return f"progress unknown ({type(e).__name__})"


def _mending(p: Path) -> str | None:
    """A mend under way, from its sidecar (app/acquire/repair.py), in words."""
    import json

    from app.acquire import repair
    try:
        st = json.loads(repair.sidecar_of(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    total = int(st.get("size") or 0)
    if st.get("phase") == "fetch":
        return (f"mending {p.name}: {int(st.get('done') or 0)} of {len(st.get('bad') or [])} bad range(s) "
                f"fetched again")
    if st.get("phase") == "check":
        seen = min(total, int(st.get("regions") or 0) * int(st.get("region") or 0))
        return f"mending {p.name}: its blocks checked, {_gb(seen)} of {_gb(total)} GB"
    return f"mending {p.name}: resuming it from its length"


# --------------------------------------------------------------------------
# the worker's keeper: what to run next for a collection, and the child

def window_open(now: datetime | None = None) -> tuple[bool, str]:
    """Is it the node's night (config.UPDATE_PROFILES / UPDATE_HOURS)? And
    why, in words. The node's profile in force when it declares one
    (app/store/cpu_limit.py's cached reading, the same every gate reads); its
    hours otherwise, in `[bandwidth] schedule`'s grammar."""
    from app.store import config, cpu_limit
    from app.transfer import schedule as schedule_mod
    lim = cpu_limit.current()
    if lim.profile is not None:
        ok = lim.profile in config.UPDATE_PROFILES
        return ok, (f"profile {lim.profile}" + ("" if ok else
                    f": updates run in profile {', '.join(config.UPDATE_PROFILES)} only"))
    local = (now or datetime.now(timezone.utc)).astimezone()
    sched = schedule_mod.parse_schedule(f"{config.UPDATE_HOURS} full; else off")
    ok = sched.factor_at(local.hour * 60 + local.minute) > 0
    return ok, f"{'inside' if ok else 'outside'} the update hours {config.UPDATE_HOURS}"


def step_allowed(step: str | None, state: str) -> bool:
    """The node's mode and profile run what `step` does
    (`node_state.runs`, the one table every gate asks)."""
    from app.store import node_state
    activity = ACTIVITY.get(step or "")
    return activity is None or node_state.runs(state, activity)


@dataclass(frozen=True)
class Next:
    step: str | None                 # None: nothing to run now
    why: str
    asks_origin: bool = False


def next_step(root, name: str, codex, *, now: datetime | None = None) -> Next:
    """What the keeper would run for this collection now — local reads
    only (the marker, the newest snapshot's id, the clock)."""
    now = now or datetime.now(timezone.utc)
    why = not_updated(codex)
    if why is not None:
        return Next(None, why)
    if origin_names_run(codex):
        return Next(None, f"re-create at parser {current_parser(codex)} first (each record's origin names "
                          f"the run)")
    mk = update_state.read(root, name)
    if (mk or {}).get(MEMORY_HOLD):
        return Next(None, "held for memory until deploy/release-oom.sh releases it")
    failure = (mk or {}).get("failure")
    if failure:
        if int(failure.get("tries") or 0) >= MAX_TRIES:
            return Next(None, "waits for a human")
        if failure.get("night") == night_of(now):
            return Next(None, "failed tonight; tried again next night")
    if mk is not None and mk.get("step") not in (None, "due", "done"):
        return Next(mk["step"], f"resumes {mk['period']} at {mk['step']}")
    if live(codex):
        sid, why = live_target(root, name, codex, now=now, mk=mk)
        # straight to the records: the keeper pauses the collection for them
        return Next(None, why) if sid is None else Next("records", f"snapshot {sid}: {why}")
    period = next_period(root, name, codex)
    if period is None:
        return Next(None, "no snapshot yet")
    if now < period[2]:
        return Next(None, f"next after {period[2]:%Y-%m-%d}")
    return Next("due", f"{period[1]} may be due", asks_origin=True)


def run_child(name: str, *, stop: Callable[[], bool], grace_s: float = 300.0, poll_s: float = 1.0,
              argv_extra: tuple[str, ...] = (),
              on_poll: Callable[[int], None] | None = None,
              cmd: list[str] | None = None, what: str | None = None) -> tuple[int, dict | None]:
    """`louise hold collection update <name> --json` in a process of its
    own (what deploy/supervise-pass.sh runs too): its stderr is the
    worker's log, its last stdout line the outcome. `stop()` true: SIGTERM —
    it ends its unit and exits 130 — then SIGKILL after `grace_s`. The child
    goes first in line for the kernel's OOM killer (`oom_score_adj`), so an
    out-of-memory takes the pass and never the worker. `on_poll(pid)` is
    called at each poll (the keeper measures the child there); never let
    raise. `cmd` and `what` run another pass the same way (the figures
    keeper's `hold figures embed`, app/node/worker_figures.py)."""
    import subprocess
    env = {**os.environ, "LOUISE_OOM_SCORE_ADJ": os.environ.get("LOUISE_OOM_SCORE_ADJ", "500")}
    proc = subprocess.Popen(cmd or [sys.executable, "-m", "app.louise", "hold", "collection", "update", name,
                                    "--json", *argv_extra], cwd=str(Path(__file__).resolve().parents[2]),
                            stdout=subprocess.PIPE, stderr=None, text=True, env=env)
    # ITS MEMORY KILL IS ITS OWN (app/engines/oom_hold.py `own`, 2026-12-18): held
    # by `note_child`, and the worker's watcher goes on
    from app.engines import oom_hold
    oom_hold.own(proc.pid, what or f"{name}'s update pass", exit_of=proc.poll)
    try:
        return _run_child_wait(proc, stop=stop, grace_s=grace_s, poll_s=poll_s, on_poll=on_poll)
    finally:
        if proc.returncode is not None and proc.returncode != 0:
            oom_hold.killed()           # read now, while the pass is still its owner's
        oom_hold.disown(proc.pid)


def _run_child_wait(proc, *, stop: Callable[[], bool], grace_s: float, poll_s: float,
                    on_poll: Callable[[int], None] | None) -> tuple[int, dict | None]:
    import json
    import subprocess
    signalled_at = None
    killed = False
    while True:
        try:
            out, _ = proc.communicate(timeout=poll_s)
            break
        except subprocess.TimeoutExpired:
            if on_poll is not None:
                try:
                    on_poll(proc.pid)
                except Exception:   # noqa: BLE001 — a measurement never ends the pass
                    pass
            if signalled_at is None and stop():
                proc.terminate()
                signalled_at = time.monotonic()
            elif signalled_at is not None and time.monotonic() - signalled_at > grace_s and not killed:
                proc.kill()
                killed = True
    last = [ln for ln in (out or "").splitlines() if ln.strip()]
    try:
        doc = json.loads(last[-1]) if last else None
    except ValueError:
        doc = None
    doc = doc if isinstance(doc, dict) else None
    if killed:
        # ITS OWN KILL, SAID (architecture, B1): a SIGKILL the keeper sent
        # after the grace is a stop, not a memory kill (`note_child`)
        doc = {**(doc or {}), "killed_by": "keeper"}
    return proc.returncode, doc


#: what an update child is expected to reach before one of the collection's
#: was measured (`child_expected`): the largest a step of wikidata's reached
#: in the worker's cgroup before its kill, 7.6 GB (2026-12-10 04:08Z), rounded up
UPDATE_CHILD_GUESS_BYTES = 8 * 2 ** 30


def state_peak(root: Path, name: str, step: str, n: int) -> None:
    """A step says what it will reach, before it starts (D3): the keeper
    reads it at its next poll and reserves it for the child (worker
    `_ChildMemory`)."""
    mk = update_state.read(root, name)
    if mk is None:
        return
    mk["stated_peak"] = {"step": step, "bytes": int(n), "at": _iso()}
    update_state.write(root, name, mk)


def child_expected(root: Path, name: str) -> int:
    """What `name`'s update child is expected to reach: the largest peak a
    step of it was measured at (`note_child`), else UPDATE_CHILD_GUESS_BYTES."""
    peaks = (update_state.read(root, name) or {}).get("child_peaks") or {}
    measured = [int(v) for v in peaks.values() if isinstance(v, (int, float))]
    return max(measured) if measured else UPDATE_CHILD_GUESS_BYTES


#: the marker's MEMORY HOLD (architecture, D1 of 2026-12-10's OOM): a pass
#: whose child a memory kill ended is not run again, by the keeper or by
#: `--retry`, until `deploy/release-oom.sh <name>` releases it
#: (`release_memory_hold`) — not one of MAX_TRIES ordinary tries
MEMORY_HOLD = "held_for_memory"


def note_child(root: Path, name: str, code: int, peaks: dict[str, int], *,
               oom_kills: tuple[int, int] | None = None, samples: list[str] | None = None,
               keeper_killed: bool = False) -> str | None:
    """The keeper's word on a child that ended: each step's measured peak
    (the largest of every run, for `child_expected`); and a child a MEMORY
    KILL ended — SIGKILL, or the cgroup's `oom_kill` rose while it ran
    (`oom_kills`, before and after) — HELD FOR MEMORY (MEMORY_HOLD): it
    never wrote its own end, and the next beat would run the step again into
    the same peak (2026-12-10 04:08Z: "update exit -9", nothing recorded).
    Another signal — the keeper's own SIGKILL after a stop's grace
    (`keeper_killed`) included — counts one ordinary try. Returns what it
    noted."""
    mk = update_state.read(root, name)
    if mk is None:
        return None
    kept = dict(mk.get("child_peaks") or {})
    for step, b in peaks.items():
        kept[step] = max(int(kept.get(step) or 0), int(b))
    mk["child_peaks"] = kept
    said = None
    step = mk.get("step") or "?"
    peak = peaks.get(step)
    at = f", its process tree at {peak / 2 ** 30:.2f} GiB anon at most" if peak else ""
    rose = oom_kills is not None and oom_kills[1] > oom_kills[0]
    # a SIGKILL is a memory kill unless the keeper sent it itself after the
    # stop's grace (`run_child`'s "killed_by"); a rise of oom_kill holds,
    # whoever sent the signal
    if (code == -signal.SIGKILL and not keeper_killed) or (code != 0 and rose):
        how = (f"the cgroup's oom_kill rose {oom_kills[0]} -> {oom_kills[1]}" if rose
               else "SIGKILL, a memory kill until shown otherwise")
        said = (f"held for memory: the pass's child ended in step {step} ({how}){at}; not run again "
                f"until `deploy/release-oom.sh {name} --cause TEXT | --diagnostic TEXT`")
        mk[MEMORY_HOLD] = {"step": step, "code": code, "at": _iso(), "peak": peak,
                           "oom_kill": list(oom_kills) if oom_kills else None, "says": said,
                           # the last of the keeper's samples (state/update.mem.log)
                           "samples": list(samples or [])}
        mk.pop("waiting", None)
    elif code < 0:
        prev = mk.get("failure") or {}
        tries = int(prev.get("tries") or 0) + 1 if prev.get("step") == step else 1
        said = f"the pass was killed by signal {-code} in step {step}{at}"
        mk["failure"] = {"step": step, "error": said[:1000], "tries": tries, "at": _iso(),
                         "night": night_of(datetime.now(timezone.utc))}
        mk.pop("waiting", None)
    update_state.write(root, name, mk)
    return said


def release_memory_hold(root: Path, name: str, *, cause: str | None = None,
                        diagnostic: str | None = None) -> dict | None:
    """The memory hold lifted, in words (`deploy/release-oom.sh`): kept with
    its release in the collection's `state/oom-holds.log`. None: none held."""
    if not (cause or diagnostic):
        raise ValueError("a release says its cause or the diagnostic added")
    mk = update_state.read(root, name)
    held = (mk or {}).get(MEMORY_HOLD)
    if not held:
        return None
    entry = {**held, "released": _iso(), **({"cause": cause} if cause else {}),
             **({"diagnostic": diagnostic} if diagnostic else {})}
    log = Path(root) / name / "state" / "oom-holds.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")
    mk.pop(MEMORY_HOLD, None)
    update_state.write(root, name, mk)
    return entry


def raise_oom_score() -> None:
    """The pass first in line for the OOM killer when the keeper asked for
    it (`run_child`): raising one's own score needs no privilege."""
    adj = os.environ.get("LOUISE_OOM_SCORE_ADJ")
    if not adj:
        return
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write(str(int(adj)))
    except (OSError, ValueError):
        pass
