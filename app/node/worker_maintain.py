"""THE MAINTAINERS AND KEEPERS (scheduling.md §1): the index maintainer (the
vector index, the catalogue, the work kinds, the ask indexes, the validity
chain and the amendments), the claim-index keeper and the update keeper with
its child's memory record."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any
from app.engines import collections as collections_mod, parallel, sched
from app.store import catalog, collection_files, config, db, fetch_switches, node_state
from app.node import origin_missing
from app.node import worker_shared
from app.hold import update as update_mod


_vindex_last: dict[str, float] = {}     # lance dir -> last maintenance attempt
_vlight_last: dict[str, float] = {}     # lance dir -> last light-compaction check


def _maintain_vector_index(con, collection) -> bool:
    """The local vector index (pack-format.md §5): build once the table is
    big enough, fold new rows in when enough accumulated. Throttled per
    collection; runs on the INDEX MAINTAINER thread — never on the GPU loop,
    never on a pipeline thread: a refresh compacts the table, which took
    41 minutes on the 16.8M-row wikivec table (HDD) and idled that
    collection's rdf/fts/archive for the duration. NO manifest lock is
    held either (that blocked every event and commit of the collection);
    instead vector_index.maintenance() marks the collection busy and the
    worker's vector writers stand down for it — a deferral, never a
    conflict, never lost data. Returns True when it did work."""
    from app.store import vector_index
    key = str(collection.lance_dir)
    now = time.time()
    if now - _vindex_last.get(key, 0.0) < config.VECTOR_INDEX_REFRESH_S:
        return _light_compact(con, collection, now)
    if not _maintenance_allowed():
        return False        # not stamped: due again as soon as the pause lifts
    _vindex_last[key] = now
    _vlight_last[key] = now  # the pass runs the light compaction first
    try:
        out = vector_index.ensure(collection, con, may_continue=_maintenance_allowed)
    except Exception as e:   # noqa: BLE001 — an index is an optimisation, never a crash
        db.log_event(con, "warn", "index",
                     f"vector index maintenance deferred: {type(e).__name__}: {e}"[:300])
        return False
    return bool(out)


def _light_compact(con, collection, now: float) -> bool:
    """Between the index's passes, the light compaction on its own cadence
    (`vector_index.light`, every VECTOR_INDEX_LIGHT_CHECK_S): the small
    fragments come back at ~65 a minute on wikipedia and every read and
    write pays for each. True when it compacted."""
    from app.store import vector_index
    key = str(collection.lance_dir)
    if now - _vlight_last.get(key, 0.0) < config.VECTOR_INDEX_LIGHT_CHECK_S:
        return False
    if not _maintenance_allowed():
        return False
    _vlight_last[key] = now
    try:
        out = vector_index.light(collection, con)
    except Exception as e:   # noqa: BLE001 — an optimisation, never a crash
        db.log_event(con, "warn", "index",
                     f"light compaction deferred: {type(e).__name__}: {e}"[:300])
        return False
    return bool(out and out.get("compacted"))


def _maintain_catalog(con, collection) -> bool:
    """The catalog index's backfill (app/store/catalog.py): on the maintainer's
    turn and at its priority, one rowid window at a time for at most
    CATALOG_BACKFILL_BUDGET_S. Nothing to do once the collection's catalog
    is complete — the rdf stage keeps it current from then on. Returns True
    when it covered anything."""
    if not _maintenance_allowed():
        return False
    try:
        out = catalog.backfill(con, collection, may_continue=_maintenance_allowed)
    except Exception as e:   # noqa: BLE001 — an index is an optimisation, never a crash
        db.log_event(con, "warn", "index",
                     f"catalog index backfill deferred: {type(e).__name__}: {e}"[:300])
        return False
    if not out or not out["windows"]:
        return False
    if out["complete"]:
        db.log_event(con, "info", "index",
                     f"catalog index complete ({out['cursor']:,} rowids); "
                     f"catalog searches use it from now on")
    else:
        db.log_event(con, "info", "index",
                     f"catalog index: {out['written']:,} documents in {out['windows']} "
                     f"window(s) ({out['secs']}s), rowid {out['cursor']:,} of {out['top']:,}")
    return True


def _maintain_work_kind(con, collection) -> bool:
    """What each document's work IS, for the rows the rdf stage wrote before
    this rules version (app/ask/work_kind.py `maintain`): on the maintainer's
    turn and at its priority, rowid windows from a cursor per version, until
    its budget. Nothing to do once done for this version, or for a
    collection whose records carry no kind. Returns True when it covered any."""
    if not _maintenance_allowed():
        return False
    from app.ask import work_kind
    try:
        out = work_kind.maintain(con, collection, may_continue=_maintenance_allowed)
    except Exception as e:   # noqa: BLE001 — a derived column, never a crash
        db.log_event(con, "warn", "index", f"work kinds deferred: {type(e).__name__}: {e}"[:300])
        return False
    if not out or not out["windows"]:
        return False
    db.log_event(con, "info", "index",
                 (f"work kinds complete for rules v{work_kind.RULES_VERSION} ({out['top']:,} rowids)"
                  if out["complete"] else
                  f"work kinds: {out['written']:,} documents in {out['windows']} window(s) ({out['secs']}s), "
                  f"rowid {out['cursor']:,} of {out['top']:,}"))
    return True


INDEX_MAINTAINER_INTERVAL_S = 60.0

# The maintainer's CPU yields to the pipeline's, as the parse pool's does
# (nice 10). Measured 2026-09-18: a wikipedia index refresh ran on
# pylance's runtime threads at 12.2 of the node's 12 cores, at the SAME
# priority as the pipeline. The pipeline was not starved that time — its
# threads wanted about one core and got it, and pubmed's rate did not move
# once this was in — but a background job had been competing with it as an
# equal, and any stage that wanted more would have lost. Nice is per
# THREAD on Linux and inherited by the threads a thread spawns, so the
# maintainer lowers itself before its first Lance call and pylance's
# runtime, which that call creates, starts at the same level. lancedb's own runtime (the embed writes) is created
# at boot by refuse_boot on the main thread and stays at 0 — which is also
# why a first index BUILD, run there by lancedb, is not covered.
INDEX_MAINTAINER_NICE = 10


def _maintenance_allowed() -> bool:
    """Index maintenance is CPU work like any stage's, and a pause stops
    it — asked before EACH collection and between the steps of
    `vector_index.ensure`, not once per cycle. Live 2026-09-15: asked only
    at the top of the cycle, a node the operator had paused ran pubmed's
    optimize for 485 s and went straight on to the next collection's —
    twelve Lance threads, ~9 cores. A Lance call already running cannot be
    interrupted; it finishes, and nothing new starts after it."""
    # INDEX, by the one table of what a mode runs (app/store/node_state.py): it
    # stands down in "download/seeding only" too, which it did not before
    # 2026-09-19 — twelve Lance threads are not downloading or seeding
    return (not worker_shared._stop.is_set()
            and node_state.runs(node_state.worker_state(), node_state.INDEX))


#: how often the claim index keeper looks for a LARGE annotations snapshot
#: held with no claim index (one adopted from a peer meanwhile); poked at
#: once when the files change (`_poke_claim_index`)
CLAIM_INDEX_INTERVAL_S = 300.0
_claim_index_poke = threading.Event()
#: the collection files as last seen: (name, mtime_ns) of each
_claim_index_files: tuple | None = None


def _poke_claim_index() -> None:
    """Asked at the end of every `_sync_collections`: when the collection
    files changed — an annotations collection added, adopted, its file
    edited — the claim index keeper looks at once rather than at its next
    interval. A stat of each file, never a parse."""
    global _claim_index_files
    try:
        seen = tuple(sorted((p.name, p.stat().st_mtime_ns) for p in collections_mod.collections_dir().glob("*.toml")))
    except OSError:
        return
    if seen != _claim_index_files:
        _claim_index_files = seen
        _claim_index_poke.set()


def _claim_index_keeper() -> None:
    """THE DERIVED STATE OF THE ANNOTATIONS COLLECTIONS, kept by the worker
    (2026-11-10): first, every workspace a create or update left when it was
    stopped mid-pass is removed and said (`annotations_stream.sweep`; ~5 GB
    for wikipedia's); then, at boot and whenever the files change, every
    LARGE annotations snapshot held here with no claim index gets one
    (`claim_index.maintain`) — without it its claims group nothing at search.
    Before that, THE ANNOTATIONS CASCADE (`cascade_keeper.keep_round`,
    docs/notes/collection-updates.md §4): every annotations collection that
    declares a source which PUBLISHED a newer snapshot is woken and updated,
    in Kahn's order, transitively — and every one whose file records a METHOD
    is re-derived when it is due (2026-11-12, RULE 2: no file uploaded by
    hand; `annotation_methods.maintain` is the same round, methods only), in
    processes of their own; `state/woken.json` says where each stands.
    Its own thread, low priority, so a round never waits for it; idempotent
    (a built index is skipped) and bounded (a failed build is said once per
    snapshot); paused with the node's index work (`_maintenance_allowed`);
    out at the worker's stop within a second, or between two parts of a
    build. Then, the same way, the PLACE INDEX of a collection whose records
    say where they are (`place_index.maintain`, 2026-12-26;
    built only where platform.toml's `[node] build_place_index` says so)."""
    from app.hold import annotations_stream, cascade_keeper, claim_index, place_index
    from app.store import platform_config
    from app.share import seeder
    worker_shared._lower_own_priority(INDEX_MAINTAINER_NICE)

    def log(m: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} [node info:annotations] {m}", flush=True)
    root = collections_mod.louise_root() / "collections"
    try:
        annotations_stream.sweep(root, log)
    except Exception as e:   # noqa: BLE001 — a safeguard, never a boot blocker
        log(f"the workspaces of stopped creates were not cleared: {type(e).__name__}: {e}")
    failed: dict[str, str] = {}
    derived: dict[str, Any] = {}
    while not worker_shared._stop.is_set():
        _claim_index_poke.clear()
        if _maintenance_allowed():
            try:
                cascade_keeper.keep_round(root, stop=worker_shared._stop.is_set, log=log, failed=derived)
            except Exception as e:   # noqa: BLE001 — the thread outlives a bad pass
                log(f"the annotations cascade's round failed: {type(e).__name__}: {e}")
            try:
                claim_index.maintain(root, stop=worker_shared._stop.is_set, log=log, failed=failed, isolated=True)
            except Exception as e:   # noqa: BLE001 — the thread outlives a bad pass
                log(f"claim index pass failed: {type(e).__name__}: {e}")
            try:
                place_index.maintain(root, seeder.cached_snapshot, stop=worker_shared._stop.is_set, log=log,
                                     failed=failed, isolated=True, building=platform_config.seen().build_place_index)
            except Exception as e:   # noqa: BLE001 — the thread outlives a bad pass
                log(f"place index pass failed: {type(e).__name__}: {e}")
        deadline = time.monotonic() + CLAIM_INDEX_INTERVAL_S
        while not worker_shared._stop.is_set() and not _claim_index_poke.is_set() and time.monotonic() < deadline:
            worker_shared._stop.wait(1.0)


#: the pauses this worker's update keeper made, by name ("by" of the pause):
#: app/hold/update.py's, which the update's sisters read too (parse_share)
UPDATE_PAUSE_BY = update_mod.KEEPER_PAUSE_BY


def _update_keeper() -> None:
    """THE UPDATE BY CADENCE, run by the node (app/hold/update.py; operator,
    2026-11-17: "Monthly full dumps at night"). Every UPDATE_BEAT_S, while it
    is the node's night (`update.window_open`) and the node's mode and
    profile run what the next step does, each collection the pass updates
    is taken in turn — ONE AT A TIME — and its pass run in a process of its
    own (`update.run_child`: `louise hold collection update <name>`, the
    command deploy/supervise-pass.sh runs too), stopped at its unit when the
    night ends, the mode stops what it does, or the worker stops.

    The steps that write what the node writes (the scan of the new run, the
    records, the snapshot: `update.LOCKED`) need the collection's writers:
    the keeper PAUSES the collection first (RULE 1: a tool that needs the
    worker's writers asks for a stop) — `node_state.set_paused`, which the
    round loop answers by finishing the collection's unit and releasing its
    lock — and resumes it after, only a pause it made itself. A collection
    the operator paused is left alone. A pause outlives a crash (invariant
    10's exception), so a restarted worker finds the pass where it was and
    goes on; nothing waits for an agent.

    A pass that WAITS (the origin's run, the node's embedding, the gate) is
    asked again after UPDATE_RECHECK_S, never every beat; one that failed is
    tried again the next night, three times (the marker counts). Its own
    thread, niced like the index maintainer's."""
    worker_shared._lower_own_priority(INDEX_MAINTAINER_NICE)
    rechecked: dict[str, float] = {}
    while not worker_shared._stop.is_set():
        try:
            if config.UPDATE_KEEPER:
                _update_beat(rechecked)
        except Exception as e:   # noqa: BLE001 — the thread outlives a bad beat
            print(f"{time.strftime('%H:%M:%S')} [node warn:update] the update keeper's beat failed: "
                  f"{type(e).__name__}: {e}", flush=True)
        worker_shared._stop.wait(config.UPDATE_BEAT_S)


#: the frozen collections the keeper has said it leaves alone: the line is
#: said once a freeze, not once a beat
_update_frozen_said: set[str] = set()


def _update_frozen(name: str) -> bool:
    """`name` is frozen (07 §7.3: "only its updates stop"), by the node's
    store; one that cannot be read is answered by the set the round loop
    last published — a freeze is never lifted by a read that failed."""
    try:
        return name in node_state.frozen_collections()
    except Exception:   # noqa: BLE001 — the last set stands
        return worker_shared._is_frozen(name)


def _update_switched_off(name: str) -> str | None:
    """A SWITCH OF THE COLLECTION'S OWN THAT ENDS ITS UPDATE PASS IN FLIGHT,
    in words, or None (2026-12-18). The keeper read the freeze nowhere, and
    the operator's pause and the file's `acquire_enabled` only where a pass
    STARTS — the omission the corpus fetch had three times (`_acquire_worker`:
    seed-only's ten hours, the freeze, "do not fetch"), one fetcher further:
    a collection frozen was updated by cadence, and one paused or turned off
    while its pass ran was fetched and built to the pass's end. The keeper's
    OWN pause is how its locked steps run, and ends nothing. Asked at every
    poll of the child (1 s): two reads of the node's store, 0.33 ms together
    (measured), and an event."""
    if _update_frozen(name):
        return "frozen (07 §7.3: only its updates stop)"
    pause = node_state.pause_of(name)
    if pause is not None and UPDATE_PAUSE_BY not in str(pause.get("by") or ""):
        return f'paused by "{pause.get("by") or "unnamed"}" (it runs nothing for it)'
    if worker_shared._acquire_off_event(name).is_set():
        return "its file turned acquisition off (`acquire_enabled = false` takes effect at once)"
    return None


def _pause_is_ours(name: str) -> bool:
    """Collection `name` is paused, and its latest pause is the keeper's."""
    pause = node_state.pause_of(name)
    return pause is not None and UPDATE_PAUSE_BY in str(pause.get("by") or "")


def _give_back_day_pauses(root, log) -> list[str]:
    """OUTSIDE THE NIGHT, NO PAUSE OF THE KEEPER'S IS KEPT (operator,
    2026-12-07: "Check Wikipedia parsing, it looks stuck"). A pass stopped
    in a step that needs the writers — Wikipedia's records build, SIGKILLed
    at 03:36Z for a deploy — left its pause, and the keeper, which does
    nothing by day, gave it back only at the next night: the collection
    parsed nothing for a whole day. The step is resumable (its marker names
    it), and the next night's beat pauses the collection again for it; by
    day, a pause of the keeper's whose pass no longer runs (its update lock
    is free: the kernel drops a flock with its holder) is given back."""
    from app.hold import lock as lock_mod
    from app.hold import update as update_mod
    given: list[str] = []
    for name in sorted(node_state.paused_collections()):
        pause = node_state.pause_of(name)
        if pause is None or UPDATE_PAUSE_BY not in str(pause.get("by") or ""):
            continue                          # the operator's: left alone
        try:
            running = lock_mod.holder(lock_mod.state_dir(root, name), file=update_mod.UPDATE_LOCK) is not None
        except Exception:   # noqa: BLE001 — unread: kept, the next beat looks again
            continue
        if running:
            continue
        node_state.set_paused(name, False, by=UPDATE_PAUSE_BY)
        given.append(name)
        log(f"{name}: the update pass's pause given back for the day — the pass does not run (its step "
            f"resumes tonight, pausing it again)")
    return given


class _ChildMemory:
    """THE UPDATE CHILD MEASURED WHILE IT RUNS (D3, D4 of 2026-12-10's OOM:
    nineteen silent minutes, then a kill at 7.6 GB): at each poll its process
    tree's anon is counted into its reservation (`parallel.Tracked`), and
    its step read from its marker every CHILD_STEP_READ_S; each step's peak
    kept (`peaks`, written to the marker by `update.note_child`), and a line
    with its step and RSS said at least every CHILD_SAY_S."""

    def __init__(self, root, name: str, tracked, log) -> None:
        self.root, self.name, self.tracked, self.log = root, name, tracked, log
        self.peaks: dict[str, int] = {}
        self.step = "?"
        self._read_at = self._said_at = self._sampled_at = 0.0
        # THE CHILD'S MEMORY RECORD (architecture, D3 of 2026-12-10's OOM: what
        # supervise-pass.sh writes for an operator pass, 9d0e5be) — tonight's
        # child had none, its samples began at 03:58Z from the guard's hold
        self.mem_log = Path(root) / name / "state" / CHILD_MEM_LOG
        try:
            # one level, never the collection's folder: forgotten since the
            # beat read its list, its record is not written (2026-12-19)
            self.mem_log.parent.mkdir(exist_ok=True)
            if self.mem_log.is_file() and self.mem_log.stat().st_size > CHILD_MEM_LOG_MAX:
                os.replace(self.mem_log, self.mem_log.with_name(self.mem_log.name + ".1"))
            with open(self.mem_log, "a", encoding="utf-8") as f:
                f.write(f"== {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {name}'s update pass "
                        f"starts, {tracked.expected / 2 ** 30:.1f} GiB reserved for it\n")
        except OSError:
            pass

    def sample(self, procs: list) -> None:
        """One line of the record: the worker's cgroup against its cap, the
        child's tree and its largest processes, the step. Never raises."""
        from app.engines import oom_hold
        try:
            mem = oom_hold.memory_stat()
            g = lambda n: f"{n / 2 ** 30:.2f}G" if isinstance(n, int) else "?"   # noqa: E731
            top = ", ".join(f"{c} {p} {g(a)}" for p, c, a in procs[:4])
            line = (f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {g(mem.get('current'))} of "
                    f"{g(oom_hold.memory_max())} (peak {g(oom_hold.memory_peak())}) anon {g(mem.get('anon'))} "
                    f"dirty {g(mem.get('file_dirty'))} oom_kill {oom_hold.oom_kills()} | child "
                    f"{g(sum(a for _p, _c, a in procs))}: {top} | reserved {g(parallel.reserved())} | "
                    f"step: {self.step}")
            with open(self.mem_log, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:   # noqa: BLE001 — a record never fails the pass
            pass

    def last_samples(self, n: int = 12) -> list[str]:
        try:
            return self.mem_log.read_text(encoding="utf-8").splitlines()[-n:]
        except OSError:
            return []

    def poll(self, pid: int) -> None:
        from app.hold import update as update_mod
        procs = parallel.tree_procs(pid)
        anon = sum(a for _p, _c, a in procs)
        t = time.monotonic()
        if t - self._read_at >= CHILD_STEP_READ_S:
            self._read_at = t
            mk = update_mod.update_state.read(self.root, self.name) or {}
            self.step = str(mk.get("step") or self.step)
            stated = mk.get("stated_peak")
            if isinstance(stated, dict) and stated.get("step") == self.step:
                # the step says what it will reach (its slice's measure)
                self.tracked.expected = max(self.tracked.expected, int(stated.get("bytes") or 0))
        if t - self._sampled_at >= CHILD_SAMPLE_S:
            self._sampled_at = t
            self.sample(procs)
        self.tracked.update(anon)
        self.peaks[self.step] = max(self.peaks.get(self.step, 0), anon)
        if t - self._said_at >= CHILD_SAY_S:
            self._said_at = t
            self.log(f"{self.name}: update pass in step {self.step}: {anon / 2 ** 30:.2f} GiB anon "
                     f"(peak {self.peaks[self.step] / 2 ** 30:.2f}; "
                     f"{self.tracked.expected / 2 ** 30:.1f} GiB reserved for it)")

    def end(self) -> None:
        self.tracked()

    def said(self) -> str:
        return ", ".join(f"{s} {b / 2 ** 30:.2f} GiB" for s, b in self.peaks.items()) or "none measured"


#: how often the keeper reads the update child's step from its marker
CHILD_STEP_READ_S = 10.0
#: the update child's memory record, beside its marker: a sample every
#: CHILD_SAMPLE_S, moved to .1 past CHILD_MEM_LOG_MAX before a run starts
CHILD_MEM_LOG = "update.mem.log"
CHILD_SAMPLE_S = 5.0
CHILD_MEM_LOG_MAX = 32 * 2 ** 20
#: the longest the keeper goes without saying the update child's step and RSS
CHILD_SAY_S = 60.0


def _update_beat(rechecked: dict[str, float], *, run_child=None) -> list[dict]:
    """One beat of the keeper: what it ran, per collection."""
    from app.hold import lock as lock_mod
    from app.hold import update as update_mod

    def log(m: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} [node info:update] {m}", flush=True)
    run_child = run_child or update_mod.run_child
    ok, why = update_mod.window_open()
    root = collections_mod.louise_root() / "collections"
    if not ok:
        _give_back_day_pauses(root, log)
        return []
    done: list[dict] = []
    for c in collections_mod.load_all():
        if worker_shared._stop.is_set():
            break
        codex = getattr(c, "codex", None)
        if codex is None or getattr(c, "source", "origin") == "shard" or not c.acquire_enabled:
            continue
        key = str(Path(c.manifest_path))
        if time.monotonic() < rechecked.get(key, 0.0):
            continue
        try:
            nxt = update_mod.next_step(root, c.name, codex)
        except Exception as e:   # noqa: BLE001 — one collection's marker never stops the others
            log(f"{c.name}: the update cannot be planned: {type(e).__name__}: {e}")
            continue
        pause = node_state.pause_of(c.name)
        ours = pause is not None and UPDATE_PAUSE_BY in str(pause.get("by") or "")
        if pause is not None and not ours:
            continue                        # the operator's pause: left alone
        # FROZEN: NO UPDATE (operator, 2026-11-07: "no updated are fetched and
        # it stays as it is"; 07 §7.3). A deferral, said once a freeze; the
        # pass goes on where it stood when the collection is unfrozen
        frozen = nxt.step is not None and _update_frozen(c.name)
        if frozen and c.name not in _update_frozen_said:
            _update_frozen_said.add(c.name)
            log(f"{c.name}: frozen — its update ({nxt.why}) waits for `louise node unfreeze {c.name}`")
        elif not frozen:
            _update_frozen_said.discard(c.name)
        if nxt.step is None or frozen or not update_mod.step_allowed(nxt.step, node_state.worker_state()):
            if ours:                        # a pause a stopped worker left: given back
                node_state.set_paused(c.name, False, by=UPDATE_PAUSE_BY)
            continue
        paused_here = False
        if nxt.step in update_mod.LOCKED and not ours:
            node_state.set_paused(c.name, True, by=UPDATE_PAUSE_BY)
            paused_here = ours = True
            # the round loop finishes the collection's unit and releases its lock
            deadline = time.monotonic() + config.UPDATE_STOP_GRACE_S
            while lock_mod.holder(lock_mod.state_dir(root, c.name)) is not None \
                    and time.monotonic() < deadline and not worker_shared._stop.is_set():
                worker_shared._stop.wait(2.0)
        # THE CHILD IN THE WORKER'S BUDGET (D3 of 2026-12-10's OOM): admitted
        # at what it is expected to reach, then counted as it grows (held,
        # and what is still to come), for its whole life — the parse pool's
        # admission and its child gate see it, as they see a part
        expected = update_mod.child_expected(root, c.name)
        admitted = parallel.reserve(expected, wait_s=config.UPDATE_ROOM_WAIT_S,
                                    beside=f"{c.name}'s update pass")
        if admitted is None:
            log(f"{c.name}: update pass waits for room: {expected / 2 ** 30:.1f} GiB expected "
                f"({parallel.room_said(expected)})")
            if ours and _pause_is_ours(c.name):
                node_state.set_paused(c.name, False, by=UPDATE_PAUSE_BY)
            rechecked[key] = time.monotonic() + config.UPDATE_RECHECK_S
            done.append({"collection": c.name, "exit": update_mod.EXIT_WAITING,
                         "says": "waits for room", "paused": False})
            continue
        watch = _ChildMemory(root, c.name, parallel.Tracked(expected, f"{c.name}'s update pass"), log)
        admitted()
        log(f"{c.name}: update pass ({nxt.why}; {why}; {expected / 2 ** 30:.1f} GiB reserved for it)")

        switched: list[str] = []

        def stop(step: str = nxt.step, name: str = c.name) -> bool:
            if (worker_shared._stop.is_set() or not update_mod.window_open()[0]
                    or not update_mod.step_allowed(step, node_state.worker_state())):
                return True
            why_off = _update_switched_off(name)
            if why_off and not switched:
                switched.append(why_off)
                log(f"{name}: {why_off} while its update pass runs: the pass ends at its unit")
            return bool(why_off)
        from app.engines import oom_hold
        kills_before = oom_hold.oom_kills()
        try:
            code, out = run_child(c.name, stop=stop, grace_s=config.UPDATE_STOP_GRACE_S,
                                  on_poll=watch.poll)
        finally:
            watch.end()
            # given back whatever the pass did (the next beat pauses again) —
            # ONLY WHILE IT IS STILL OURS (München, 2026-12-08): the operator
            # paused wikipedia at 23:39:26Z while its pass ran, and the pass's
            # end at 23:44:28Z resumed it. A pause taken over meanwhile is left
            if ours and _pause_is_ours(c.name):
                node_state.set_paused(c.name, False, by=UPDATE_PAUSE_BY)
        said = (out or {}).get("says") or f"exit {code}"
        kills_after = oom_hold.oom_kills()
        noted = update_mod.note_child(
            root, c.name, code, watch.peaks,
            oom_kills=(kills_before, kills_after) if None not in (kills_before, kills_after) else None,
            samples=watch.last_samples(), keeper_killed=(out or {}).get("killed_by") == "keeper")
        if noted:
            said = noted
        log(f"{c.name}: update exit {code}: {said} (peak per step: {watch.said()})")
        reached = (update_mod.update_state.read(root, c.name) or {}).get("step")
        if code == update_mod.EXIT_WAITING and not (reached in update_mod.LOCKED and not paused_here):
            # waiting on the origin, the embedding or the gate: asked again
            # later; one that reached a step needing the writers unpaused is
            # run again at the next beat, paused
            rechecked[key] = time.monotonic() + config.UPDATE_RECHECK_S
        done.append({"collection": c.name, "exit": code, "says": said, "paused": paused_here})
        if code == update_mod.EXIT_STOPPED:
            break
    return done


_ask_indexed: dict[str, tuple] = {}


def _fill_content_hashes(con, collection, also: tuple[str, ...] = ()) -> int:
    """09 §9.5's `content_hash` onto the manifest's rows that have none,
    from the current snapshot's records — once per snapshot (the caller's).
    Only `hold records build` wrote the column, so a peer that FETCHED its
    SHARD never had it: NULL on all 79,659 of Perugia's gutenberg rows
    (2026-10-23), and the freshness check, verify-on-use and the embed
    stage's possession lookup each read it. Never overwrites a value: a
    records build writes the column as its shards close, ahead of the
    snapshot that will carry them. A part whose (uid, hash) list a sister
    (`also`) already read at the same root is taken from her
    (`possession.part_records`), never read again."""
    from app.share import possession
    root = collections_mod.louise_root() / "collections"
    # the rows first: a manifest with no row missing its hash reads nothing
    if con.execute("SELECT 1 FROM documents WHERE content_hash IS NULL LIMIT 1").fetchone() is None:
        return 0
    snap = possession.current_snapshot(root, collection.name)
    if snap is None:
        return 0
    # PART BY PART: one part's (uid, hash) list at a time, one transaction
    # each. The whole snapshot's hashes in one dict, with a list of every
    # NULL uid beside it, is 40 M entries on pubmed and 75.9 M on wikidata
    # (the same dict four embed threads built at once took the worker to
    # 46 GB and the OOM killer, 2026-10-30)
    filled = 0
    kw = {"also": tuple(also)} if also else {}
    for s_ in snap.shards:
        pairs = [(h, u) for u, h in possession.part_records(root, collection.name, snap, s_, **kw) if h]
        if not pairs:
            continue
        con.execute("BEGIN IMMEDIATE")
        try:
            before = con.total_changes
            con.executemany("UPDATE documents SET content_hash=? WHERE uid=? AND content_hash IS NULL", pairs)
            filled += con.total_changes - before
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    if not filled:
        return 0
    left = con.execute("SELECT COUNT(*) FROM documents WHERE content_hash IS NULL").fetchone()[0]
    db.log_event(con, "info", "ask", f"content_hash filled on {filled} document(s) from the "
                                     f"current snapshot's records ({left} not in it)")
    return filled


#: the part paths whose rows the current re-derivation has rewritten: a pass
#: stopped (or paused) between parts resumes after them (cleared when marked)
AMENDMENTS_PARTS_KEY = "validity_amendments_parts_done"


def _parts_amendments(collection, paths: list[str]):
    """`(path, ok, value)` for each part, in order, from
    validity.amendments_of_part: in the PARSE POOL's children where it runs
    (the JSON of each record's `extra` holds the GIL; app/engines/parallel.py), at
    most 2 parts a child in flight; here otherwise. BOUNDED: a part not
    answered within PARSE_TIMEOUT_S, or a broken pool, and it and the parts
    after it are computed in-process (the engineering rule: no unbounded
    wait on an optional subsystem)."""
    from app.engines import validity
    from concurrent.futures import TimeoutError as FutureTimeout
    from concurrent.futures.process import BrokenProcessPool
    ex = parallel.pool() if len(paths) > 1 else None
    if ex is None:
        for p in paths:
            yield (p, *validity.amendments_of_part(collection, p))
        return
    window = 2 * parallel.processes()
    futures: dict[int, object] = {}
    nxt = 0
    pool_ok = True
    try:
        for i, p in enumerate(paths):
            while pool_ok and nxt < len(paths) and nxt < i + window:
                try:
                    futures[nxt] = ex.submit(validity.amendments_of_part, collection, paths[nxt])
                except (RuntimeError, BrokenProcessPool):
                    pool_ok = False
                    break
                nxt += 1
            fut = futures.pop(i, None)
            got = None
            if fut is not None and pool_ok:
                try:
                    got = fut.result(timeout=config.PARSE_TIMEOUT_S)
                except (FutureTimeout, BrokenProcessPool, Exception):   # noqa: BLE001 — computed here instead
                    pool_ok = False
            if got is None:
                got = validity.amendments_of_part(collection, p)
            yield (p, *got)
    finally:
        # a stop or a pause closes the generator: the parts not taken are
        # never computed
        for fut in futures.values():
            fut.cancel()


def _rechain_validity(con, collection) -> bool:
    """ONCE per manifest below validity.CHAIN_VERSION (2026-11-21: a held
    amendment ends a Work's last version): every Work's chain recomputed
    from the tables held — nothing parsed — in windows, resumable, stopped
    by a stop, a pause of the node or of the collection; the versions whose
    ends move have their text and vector stages reset (`recompute`), which
    rewrite their index columns. After the amendments' own re-derivation,
    which it reads."""
    from app.engines import validity
    if validity.declared(collection) is None or validity.chain_current(con):
        return False
    if not validity.amendments_current(con) or not _maintenance_allowed():
        return False
    if collection.name in node_state.paused_collections():
        return False
    t0 = time.monotonic()
    works, moved, done = validity.rechain(
        con, day=validity.today(collection),
        ends_at_amendment_=validity.ends_at_amendment(collection.plugin_instance()),
        should_stop=lambda: (worker_shared._stop.is_set() or collection.name in node_state.paused_collections()
                             or not _maintenance_allowed() or time.monotonic() - t0 > 60.0))
    if works or done:
        db.log_event(con, "info", "validity",
                     f"rechain: {works} work(s) recomputed, {moved} version(s) moved"
                     f"{' — done' if done else ''} in {time.monotonic() - t0:.1f} s")
    return True


def _rederive_amendments(con, collection) -> bool:
    """ONCE per manifest whose `validity_amendments` predates
    validity.AMENDMENTS_VERSION (2026-11-12: `<annex>|<token>`). A plugin
    without the `amendments` hook (legi, neuris, eurlex: rows from edges,
    no annex) is marked current and nothing is read or copied. Otherwise
    every version's rows are rewritten from its record line in the current
    snapshot's parts — the hook on the line's `extra`, NO parse — one
    transaction a part, its path recorded in the same transaction, so a
    stop or a pause between parts resumes after the parts done. A part that
    cannot be read is logged once and its versions are left to the end: a
    version that still holds a row of the old labelled form
    (validity.STALE_LABELLED) and was not rewritten has its rdf stage reset
    (re-parsed from the origin), and no other. The version is marked last
    (invariant 2), so the pass runs once, an unreadable part included.
    ONCE PER PARSE GROUP (W4): where a sister's table is at this version
    already, her rows are copied for the same record version and no part is
    read (app/hold/maintain_share.py `copy_amendments`); a sister that copies
    her group's parse waits for her writer's re-derivation and copies it."""
    from app.engines import validity
    if validity.declared(collection) is None or validity.amendments_current(con):
        return False
    if not _maintenance_allowed():
        return False                        # the node's mode holds it (paused / acquire-only / seed-only)
    t0 = time.monotonic()
    plugin = collection.plugin_instance()
    if getattr(plugin, "amendments", None) is None:
        con.execute("BEGIN IMMEDIATE")
        try:
            validity.mark_amendments_current(con)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        return True
    # ONCE PER PARSE GROUP (02 §2.7; app/hold/maintain_share.py): a sister's
    # table at this version is copied, version by version, for the same
    # record; a sister that copies her group's parse never re-derives — her
    # writer does, and she copies it then
    from app.hold import maintain_share, parse_share
    src = maintain_share.amendments_source(collection)
    if src is not None:
        out = maintain_share.copy_amendments(
            con, collection, src,
            should_stop=lambda: (worker_shared._stop.is_set() or collection.name in node_state.paused_collections()
                                 or not _maintenance_allowed() or time.monotonic() - t0 > 60.0))
        if not (out["windows"] or out["done"]):
            return False                    # stopped before a window: nothing moved
        if out["copied"] or out["reset"] or out["done"]:
            db.log_event(con, "info", "validity",
                         f"amendments (version {validity.AMENDMENTS_VERSION}) copied from her sister "
                         f"{src.parent.parent.name}: {out['copied']} version(s), {out['reset']} still in the old "
                         f"labelled form reset to her parse copy{' — done' if out['done'] else ''} "
                         f"({time.monotonic() - t0:.1f}s), nothing parsed or read")
        return True
    if parse_share.copies(collection):
        return False                        # deferred: her writer re-derives first
    from app.hold import collection as col
    from app.share import seeder
    shard_tree = col.shard_dir_of(collections_mod.louise_root() / "collections", collection.name)
    snap = seeder.current_snapshot(shard_tree)
    try:
        before = set(json.loads(db.get_control(con, AMENDMENTS_PARTS_KEY, "[]") or "[]"))
    except (TypeError, ValueError):
        before = set()
    held = [str(shard_tree / s.path) for s in (snap.shards if snap is not None else [])
            if (shard_tree / s.path).is_file()]
    todo = [p for p in held if p not in before]
    versions = {r[0] for r in con.execute("SELECT uid FROM validity")}
    if validity.amendments_version(con) >= validity.AMENDMENTS_STALE_ONLY_FROM:
        # only the versions still in the old labelled form differ (RULE 1):
        # the parts are read, only theirs are rewritten
        versions &= validity.stale_versions(con)
        if not versions:
            todo = []
    done: set[str] = set()
    bad: list[str] = []
    from contextlib import closing as _closing
    with _closing(_parts_amendments(collection, todo)) as parts:
        for path, ok, value in parts:
            if (worker_shared._stop.is_set() or collection.name in node_state.paused_collections()
                    or not _maintenance_allowed()):
                return True                 # unmarked: the next turn resumes after the parts done
            if not ok:
                bad.append(path)
                db.log_event(con, "warn", "validity", f"amendments: part {Path(path).name} unreadable, its "
                                                      f"versions left to the end: {value}"[:400])
                continue
            pairs = [(u, rows) for u, rows in value if u in versions]
            con.execute("BEGIN IMMEDIATE")
            try:
                validity.write_amendments(con, pairs, day=validity.today(collection))
                before.add(path)
                db.set_control(con, AMENDMENTS_PARTS_KEY, json.dumps(sorted(before)))
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
            done.update(u for u, _ in pairs)
    con.execute("BEGIN IMMEDIATE")
    try:
        left = sorted(validity.stale_versions(con) - done)
        for i in range(0, len(left), 500):
            part = left[i:i + 500]
            con.execute(f"UPDATE documents SET rdf_done=0 WHERE uid IN ({','.join('?' for _ in part)})", part)
        validity.mark_amendments_current(con)
        con.execute("DELETE FROM control WHERE key=?", (AMENDMENTS_PARTS_KEY,))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    db.log_event(con, "info", "validity",
                 f"amendments re-derived (version {validity.AMENDMENTS_VERSION}, <annex>|<token>): {len(done)} "
                 f"version(s) from {len(todo) - len(bad)} held part(s), no parse; {len(bad)} part(s) unreadable; "
                 f"{len(left)} version(s) still in the old labelled form, their rdf stage reset "
                 f"({time.monotonic() - t0:.0f}s)")
    return True


def _maintain_ask_indexes(con, collection) -> bool:
    """05 §5.7's facet values and §5.5's edges, derived and local, rebuilt
    when the collection's current snapshot changes (app/ask/facets.py,
    app/ask/traverse.py). One pass per snapshot: the facets' pass over the
    manifest's columns and the edges' over the relation shards held."""
    codex = getattr(collection, "codex", None)
    if codex is None:
        return False
    from app.ask import facets as ask_facets, traverse as ask_traverse
    from app.hold import collection as col
    from app.share import seeder
    root = collections_mod.louise_root() / "collections"
    shard_tree = col.shard_dir_of(root, collection.name)
    snap = seeder.current_snapshot(shard_tree)
    if snap is None:
        return False
    key = (snap.snapshot_id, snap.hash)
    if _ask_indexed.get(collection.name) == key:
        return False
    index_dir = root / collection.name / "index"
    mark_facets = ask_facets.marker_facets(index_dir)
    if ask_facets.read_marker(index_dir) == key and mark_facets in (
            None, ask_facets.facets_digest(getattr(collection, "codex", None))):
        # indexed whole by an earlier process for this very snapshot: a
        # restart does not recount (the marker is written below only after a
        # pass that raised nothing)
        _ask_indexed[collection.name] = key
        return False
    t0 = time.monotonic()
    did = False
    failed = False
    # WHAT A SISTER ALREADY READ OUT OF THE SAME BYTES IS TAKEN FROM HER
    # (02 §2.7, W4): a relation shard, a part's facet values and its (uid,
    # hash) list by the part's pieces root. Counted here, hers: the
    # manifest's columns over her own rows in scope (her slices, her
    # progress) and her vector table's validity columns (her space)
    from app.hold import parse_share
    sisters = parse_share.sisters(collection)
    names = tuple(s.name for s in sisters)
    try:
        did = _fill_content_hashes(con, collection, also=names) or did
    except Exception as e:   # noqa: BLE001 — one fill, not the maintainer
        failed = True
        db.log_event(con, "warn", "ask", f"content hashes: {type(e).__name__}: {e}"[:300])
    try:
        got = ask_traverse.index_edges(con, shard_tree, snap,
                                       sisters=[Path(s.manifest_path) for s in sisters])
        did = did or bool(got["shards"])
    except Exception as e:   # noqa: BLE001 — one index, not the maintainer
        failed = True
        db.log_event(con, "warn", "ask", f"edges: {type(e).__name__}: {e}"[:300])
    try:
        # bounded whatever the collection's size (app/ask/facets.py): the
        # 2026-10-07 pass over pubmed reached 34 GB and the kernel killed the
        # worker; a field too wide to count says so, and stops with the node
        built = ask_facets.build(con, codex, index_dir, snapshot_id=snap.snapshot_id,
                                 stop=worker_shared._stop.is_set, shard_dir=shard_tree, snapshot=snap,
                                 log=lambda m: db.log_event(con, "warn", "ask", m[:400]),
                                 sisters=[collection_files.at(root / n, "index/") for n in names])
        did = did or bool(built)
        try:
            # app/engines/validity.py: the vector table's validity columns of rows the
            # embed stage did not rewrite (embed off, an import-only copy)
            from app.engines import validity
            synced = validity.sync_vectors(con, collection, lock_con=con)
            did = did or bool(synced)
        except Exception as e:   # noqa: BLE001 — one index, not the maintainer
            failed = True
            db.log_event(con, "warn", "ask", f"validity columns: {type(e).__name__}: {e}"[:300])
        if built:
            db.log_event(con, "info", "ask", f"facets counted for snapshot {snap.snapshot_id}: {', '.join(built)} "
                                             f"({time.monotonic() - t0:.0f}s)")
    except Exception as e:   # noqa: BLE001
        failed = True
        db.log_event(con, "warn", "ask", f"facets: {type(e).__name__}: {e}"[:300])
    _ask_indexed[collection.name] = key
    if not failed and not worker_shared._stop.is_set():
        try:
            ask_facets.write_marker(index_dir, snap.snapshot_id, snap.hash,
                                    facets=ask_facets.facets_digest(getattr(collection, "codex", None)))
        except OSError as e:
            db.log_event(con, "warn", "ask", f"snapshot marker not written: {e}"[:300])
    return did


def _refresh_anchor(con, collection) -> bool:
    """03 §3.7: a certified collection's anchor document fetched every 24
    hours with jitter (app/hold/anchor.py `due`), from the maintainer's
    turn, in a mode that fetches. Unreachable changes nothing but the
    note. Whether a fetch was made."""
    codex = getattr(collection, "codex", None)
    if codex is None or getattr(codex, "publication", "open") != "certified":
        return False
    if not fetch_switches.mode_fetches(node_state.worker_state()):
        return False
    from app.hold import anchor as anchor_mod, maintain_share
    root = collections_mod.louise_root() / "collections"
    now = time.time()
    try:
        if not anchor_mod.due(root, collection.name, codex, now=now):
            return False
        before = anchor_mod.status(root, collection.name, codex, now=now)["state"]
        # ONE FETCH A DAY PER URL (02 §2.7, W4): a sister of her parse group
        # that fetched the same anchor since her last is taken, at its time
        took = maintain_share.adopt_anchor(root, collection, now=now)
        if took is not None:
            st = anchor_mod.status(root, collection.name, codex, now=now)
            db.log_event(con, "info", "anchor", f"anchor taken from her sister {took} (the same URL, fetched "
                                                f"{int(now - (st.get('fetched_at') or now))} s ago)")
        else:
            st = anchor_mod.refresh(root, collection.name, codex, now=now, stop=worker_shared._stop,
                                    log=lambda m: db.log_event(con, "warn", "anchor", m[:300]))
    except Exception as e:   # noqa: BLE001 — one fetch, not the maintainer
        db.log_event(con, "warn", "anchor", f"{type(e).__name__}: {e}"[:300])
        return False
    if st["state"] != before:
        db.log_event(con, "error" if st["state"] == anchor_mod.MISMATCH else "info", "anchor",
                     f"anchor {st['state']}: {st['why']}")
    return True


T4_BATCH = 32          # cited chunks re-embedded per maintainer turn: a few seconds of encoder


def _verify_cited(con, collection) -> bool:
    """03 §3.5 T4, 05 §5.3: the imported chunks searches cited, re-embedded
    once with this peer's encoder and marked — one bounded pass per
    maintainer turn, asynchronous to every search. The encoder's work, so
    only in a mode that embeds (app/store/node_state.py). A reproduced miss is a
    proof of forgery: written, published, and the key burned
    (`_forgery_found`). Whether anything was checked."""
    if not node_state.runs(node_state.worker_state(), node_state.EMBED):
        return False
    from app.bundles import verify_on_use
    try:
        if not verify_on_use.queued(con, 1):
            return False
        out = verify_on_use.drain(con, collection, limit=T4_BATCH,
                                  on_forgery=lambda f: _forgery_found(con, collection, f))
    except Exception as e:   # noqa: BLE001 — one pass, not the maintainer
        db.log_event(con, "warn", "verify", f"T4: {type(e).__name__}: {e}"[:300])
        return False
    if out.get("unavailable"):
        return False                      # the encoder did not answer: deferral, not failure
    if out["checked"]:
        db.log_event(con, "info", "verify",
                     f"T4: {out['checked']} cited chunks re-embedded — {out['verified']} verified, "
                     f"{out['failed']} failed, {out.get('inconclusive', 0)} inconclusive; "
                     f"{out['queued']} still queued")
    return bool(out["checked"])


def _forgery_found(con, collection, f) -> None:
    """A T4 miss that reproduced (03 §3.5): the proof written at 09 §9.8's
    path and published when this peer can sign and knows its image, and
    the producer's key burned in the trust file either way."""
    from contextlib import closing
    from app.hold import collection as col, equivalence, forgery, trust_file
    from app.share import attest, seeder
    from app.bundles import verify_on_use
    root = collections_mod.louise_root()
    # the ledger keeps the bundle header's bare hex; the proof, the burn and
    # the trust level speak 09 §9.2's `ed25519:<hex>` — one form, or a burn
    # would never shut the key out of counting
    producer = verify_on_use.key_text(f.producer) or "unknown"
    aid = None
    why = ""
    codex = getattr(collection, "codex", None)
    if codex is None:
        why = "a collection without a Codex attests nothing"
    else:
        try:
            from app.store import identity
            from app.bundles import keys as node_keys
            snap = seeder.current_snapshot(col.shard_dir_of(root / "collections", collection.name))
            image = equivalence.running_image()
            key = node_keys.load_signing_key()
            own = identity.own()
            if snap is None:
                why = "no current snapshot"
            elif image is None:
                why = "this process does not know its image (LOUISE_PLATFORM_IMAGE)"
            else:
                row = con.execute("SELECT content_hash FROM documents WHERE uid=?", (f.uid,)).fetchone()
                now = time.time()
                aid, _ = forgery.prove(root / "collections", collection.name, codex, snap, key,
                                       platform_image=image, now=now, chunk_id=f.chunk_id,
                                       producer=producer, bundle=f.bundle_id, text=f.text,
                                       claimed=f.claimed, recomputed=f.recomputed,
                                       content_hash=row["content_hash"] if row else None)
                with closing(node_state.connect()) as node_con:
                    attest.publish(root / "collections", collection.name, codex, [aid], key=key,
                                   own_key=own, con=node_con, now=now)
        except Exception as e:   # noqa: BLE001 — the burn below stands whether or not the proof travels
            why = f"{type(e).__name__}: {e}"[:200]
    trust_file.burn(producer, aid, root=root)
    db.log_event(con, "error", "verify",
                 f"T4: chunk {f.chunk_id} re-embedded twice at cosine {f.cosine:.4f}: forgery by {producer}; "
                 f"key burned" + (f", proof {aid}" if aid else f", not attested ({why})"))


def _index_maintainer() -> None:
    """One low-priority thread for every collection's vector index. Its
    own connections (SQLite is thread-affine); stands down while the node
    is paused (`_maintenance_allowed`); one collection at a time, so two
    hour-long builds never run together. Low priority in fact, not only in
    name: see INDEX_MAINTAINER_NICE."""
    worker_shared._lower_own_priority(INDEX_MAINTAINER_NICE)
    from app.store import at_work
    #: manifest path -> (the holding it was opened in, the connection)
    cons: dict[str, tuple[int, object]] = {}
    while not worker_shared._stop.wait(INDEX_MAINTAINER_INTERVAL_S):
        try:
            # the packs built from the source downloads, kept only upon need
            # (operator 2026-11-14; app/store/derived.py `evict_idle`): an idle one
            # goes, at most once an hour, paused node or not
            from app.store import derived
            derived.evict_due(log=lambda m: print(f"{time.strftime('%H:%M:%S')} [node info:cache] {m}",
                                                  flush=True))
        except Exception as e:   # noqa: BLE001 — eviction must never kill the maintainer
            print(f"{time.strftime('%H:%M:%S')} [node warn:cache] eviction failed: {type(e).__name__}: {e}"[:300],
                  flush=True)
        try:
            # A PAUSED COLLECTION IS ONE THE NODE IS NOT RUNNING (07 §7.7):
            # its derived indexes wait with it. 2026-10-18: pubmed-v8, paused
            # for its carry, got facets written into its index/ and the carry
            # refused it as not empty
            paused = node_state.paused_collections()
            collections = [c for c in collections_mod.load_all() if c.name not in paused]
            if not collections:
                continue
            if not _maintenance_allowed():
                continue
            # Served by the SAME fair-share rotation as the encoder
            # (app/engines/sched.py), not in list order. One collection at a time is
            # deliberate — two hour-long builds must never run together —
            # which is exactly what makes the order matter: whoever is
            # served last waits for everyone ahead. DRR gives
            # longest-waiting-first and starvation-freedom without a second
            # ordering heuristic to get wrong, and a collection that is not
            # due drops out of the rotation instead of holding a place.
            s = sched.scheduler()
            by_name = {c.name: c for c in collections}
            s.sync(sched.RES_INDEX, by_name)
            for name in by_name:
                s.declare(sched.RES_INDEX, name)
            for _ in range(len(by_name)):
                if not _maintenance_allowed():
                    break                   # paused mid-cycle: nothing after this starts
                turn = s.acquire(sched.RES_INDEX)
                if turn is None:
                    break
                c = by_name.get(turn.collection)
                if c is None:
                    turn.release(idle=True)
                    continue
                key = str(c.manifest_path)
                # A UNIT INTO A COLLECTION THE NODE RUNS (app/store/at_work.py `unit`):
                # registered, THEN asked. The list above was read once for the
                # whole cycle and asked only "paused?": a pause thrown since was
                # not seen until the next cycle, a collection a `hold` command
                # holds was maintained under that command's lock, and the
                # retirement waited for nothing of this thread
                with at_work.unit(c.name, "its index maintenance") as mine:
                    kept = cons.get(key)
                    if not mine or (kept is not None and kept[0] != at_work.holding(c.name)):
                        # not run now, or held anew since this connection was
                        # opened — a command may have replaced the manifest
                        # meanwhile: the connection kept is to the file that left
                        if kept is not None:
                            cons.pop(key)[1].close()
                    if not mine:
                        turn.release(idle=True)
                        continue
                    if key not in cons:
                        cons[key] = (at_work.holding(c.name), db.connect(c))
                    t0 = time.monotonic()
                    did = _maintain_one(cons[key][1], c)
                    turn.spent(time.monotonic() - t0, units=1 if did else 0)
                    # not due, or nothing to fold in: give the slot back rather
                    # than sit on it, and rejoin at the tail when there is work
                    turn.release(idle=not did)
        except Exception:   # noqa: BLE001 — maintenance must never kill the worker
            pass
    for _holding, con in cons.values():
        con.close()


def _maintain_one(con, c) -> bool:
    """One collection's turn of the index maintainer: its vector index, its
    catalogue, what is derived from its records. True when anything was done."""
    did = _maintain_vector_index(con, c)
    did = _maintain_catalog(con, c) or did
    did = _maintain_work_kind(con, c) or did
    try:
        did = _rederive_amendments(con, c) or did
    except Exception as e:   # noqa: BLE001 — one re-derivation, not the maintainer
        db.log_event(con, "warn", "validity", f"amendments: {type(e).__name__}: {e}"[:300])
    try:
        did = _rechain_validity(con, c) or did
    except Exception as e:   # noqa: BLE001 — one re-chain, not the maintainer
        db.log_event(con, "warn", "validity", f"rechain: {type(e).__name__}: {e}"[:300])
    try:
        # `shown` to today, once a day (app/engines/validity.py `roll`)
        from app.engines import validity as _validity
        rolled = _validity.roll(con, c)
        if rolled:
            db.log_event(con, "info", "validity",
                         f"shown rolled to {_validity.get_rolled(con)}: {rolled} work(s) "
                         f"recomputed")
        did = bool(rolled) or did
    except Exception as e:   # noqa: BLE001 — one roll, not the maintainer
        db.log_event(con, "warn", "validity", f"roll: {type(e).__name__}: {e}"[:300])
    did = _maintain_ask_indexes(con, c) or did
    did = _verify_cited(con, c) or did
    did = _refresh_anchor(con, c) or did
    did = _heal_origin_missing(con, c) or did
    return did


def _heal_origin_missing(con, collection) -> bool:
    """The maintainer's turn: the errors of files that are back, cleared."""
    if not origin_missing.due(collection):
        return False
    try:
        healed = origin_missing.heal(con, collection)
    except Exception as e:   # noqa: BLE001 — a manifest busy: the next turn
        db.log_event(con, "warn", "worker", f"origin-missing heal deferred: {type(e).__name__}: {e}"[:300])
        return False
    for path, n in healed.items():
        db.log_event(con, "info", "worker", f"origin back: {path} — {n:,} document(s) cleared of its error")
    return bool(healed)
