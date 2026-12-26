"""Ingestion worker — a round-robin loop over ALL configured collections, one
document-stage-step per collection per round.

Stage order per document: rdf -> fts -> embed (embed only when embed_mode says
so). Every round re-reads the control table, so pause/resume/scope changes
from the web UI take effect within one document. SIGTERM between documents
loses nothing; SIGTERM mid-document loses at most that document's partial
work, which re-runs cleanly because every write is delete-then-insert keyed
on uid.

Single-threaded, not concurrent: a full round visits every collection once,
each getting at most one document's worth of work, so a busy collection
can't starve an idle one and vice versa. worker_state (pause/resume) stays a
single GLOBAL toggle read from the first collection's manifest — today's
dashboard only ever drives that one control, and introducing genuine
per-collection pause/resume is separate, not-yet-built API surface, not a
P0.5 deliverable. This still fixes the real bug P0.5 needed fixed: before
this, only collections[0] was ever discovered/ingested at all — a second
configured collection was silently, permanently never touched.
"""
import errno
import re
import json
import os
import signal
import sqlite3
# run_forever's boot-refusal branch prints to sys.stderr, and this module
# never imported it: a collection refused at boot (invariant 1: refuse THAT
# collection, not the node) raised NameError and crash-looped the worker.
import sys
import threading
from collections import Counter
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Any, Callable

import httpx

from ..engines import (
    backend, collections as collections_mod, discovery, embed_select, parallel, embeddings, encoder_timeouts,
    entities, memory_yield, model_load, model_pins, resident, plugin_io, sched, slice_scope, spaces)
from ..store import catalog, config, cpu_limit, db, fetch_switches, fts, issues as issues_mod, node_state, stats
from ..format import chunking, layers as layers_mod
from . import lookahead, origin_missing, sizing, stage_progress
from .. import refs
from ..hold import text_index
from ..rage import card_record, dispatch
from ..rage import keep as rage_keep
from ..rage.dispatch import Level
from ..acquire import engine as acquire_engine
from ..acquire import claim as acquire_claim
from ..acquire import backoff as acquire_backoff
from ..acquire import cutoff_hold as acquire_cutoff_hold
from ..acquire.spec import DiskPreflightError, LicenseAckRequiredError
from ..acquire.spec import TransportError as AcquireTransportError
from ..acquire.specs import ACQUIRE_REGISTRY
from ..bundles import genesis as bundle_genesis
from ..bundles import genesis_fetch as bundle_genesis_fetch
from ..bundles import importer as bundle_importer
from ..bundles import ledger as bundle_ledger
from ..plugins import base as plugin_base
from ..verify import backend_gate
from ..transfer.manager import get_manager
from app.node import worker_shared
from app.node import worker_deferrals


# a vector write waiting out a compaction or an index build gives up its wait
# at a stop (app/store/vector_index.py `set_stop`): never a stop held by a rewrite
from ..store import vector_index as _vector_index_stop  # noqa: E402
from app.node import worker_rdf
from app.node import worker_fts
from app.node import worker_embed
from app.node import worker_models
from app.node import worker_figures
from app.node import worker_acquire
from app.node import worker_scan
from app.node import worker_maintain
from app.node import worker_publish
_vector_index_stop.set_stop(lambda: worker_shared._stop.is_set())

#: THE STOP HAS A DEADLINE, counted from the first signal (invariant 2: a
#: unit "bounded in time"). Docker gives the worker's container 120 s
#: (`stop_grace_period`, deploy/truenas-app.yaml, deploy/docker/compose.yaml)
#: before its SIGKILL, while the shutdown's own joins add up to 280 s and the
#: exit's (app/format/process_exit.py) to 300 more: a thread that did not hear the
#: stop was killed with no word of which (München, 2026-12-12: two stops, both
#: exit 137, one 30 s after its own "worker stopped (signal)"; three scans
#: walking on). STOP_BUDGET_S after the signal the deadline's thread names
#: what still runs, dumps every stack (app/format/stack_dump.py) and leaves with the
#: worker's own code (`exit_code`): what the SIGKILL did 20 s later, the reason
#: said. Armed only by `python -m app.worker` (`arm_stop_deadline`), so a test
#: that calls `main()` or `_handle_sigterm` is never left by os._exit.
#: THE STANDARD, named: the container's grace (Docker's, systemd's
#: TimeoutStopSec) is the outside bound and stays the last word; this is the
#: inside one, faulthandler's `dump_traceback_later(exit=True)` but for its
#: exit code 1 (app/format/deadman.py) and its unnamed threads (app/format/stack_dump.py).
STOP_BUDGET_S = 100.0
#: the monotonic instant of the first stop (`_handle_sigterm`): a list, set
#: once from a signal handler without a lock
_stop_at: list[float] = []


def _handle_sigterm(signum, frame):
    if not _stop_at:
        _stop_at.append(time.monotonic())
    worker_shared._stop.set()
    # Wake anything parked in a token-bucket wait. Without this the stop check
    # in the wait predicate is inert and waiters sleep out their timeout; it is
    # reentrant-safe because Condition uses an RLock, and the bucket's own wait
    # cap bounds shutdown latency even if this call is skipped.
    try:
        get_manager().wake_all()
    except Exception:
        pass
    # ...and anything waiting at an encoder's gate: a request not yet
    # admitted is not a unit in flight, so it defers instead of waiting out
    # its timeout (the gates' Conditions are RLock-based, as the bucket's)
    try:
        dispatch.stop_all()
    except Exception:
        pass

def _leave_at_stop_deadline(budget_s: float = STOP_BUDGET_S,
                            leave: Callable[[int], object] = os._exit) -> None:
    """The deadline's thread (`STOP_BUDGET_S`): waits for the stop, then out
    the budget from the first signal. Still here, the process outlived it: it
    says which threads still run, dumps every stack, and leaves."""
    worker_shared._stop.wait()
    since = _stop_at[0] if _stop_at else time.monotonic()
    time.sleep(max(0.0, budget_s - (time.monotonic() - since)))
    code = exit_code()
    me = threading.current_thread()
    alive = Counter(t.name for t in threading.enumerate() if t is not me and t.is_alive())
    names = ", ".join(f"{n} x{k}" if k > 1 else n for n, k in sorted(alive.items()))
    print(f"[warn:worker] stop: {budget_s:.0f} s after the signal, still running: "
          f"{names or '(none)'}; leaving with {code}", file=sys.stderr, flush=True)
    try:
        from ..format import stack_dump
        stack_dump.dump(sys.stderr)
    except Exception:  # noqa: BLE001, S110 — the stacks are a help, never a condition of leaving
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001, S110 — a closed pipe has nothing left to say
            pass
    leave(code)


def arm_stop_deadline() -> threading.Thread:
    """`python -m app.worker` only (`STOP_BUDGET_S`): the deadline's thread,
    a daemon, which outlives `main` into the exit's joins."""
    t = threading.Thread(target=_leave_at_stop_deadline, name="stop-deadline", daemon=True)
    t.start()
    return t


#: `louise node stop` (07 §7.3) reaches the worker through node_state; a
#: stop asked for is exit 0, a signal 130 (§7.7). Polled by its own thread,
#: never by a stage: a round does not grow a read of the node's state.
_stop_requested = threading.Event()
STOP_POLL_S = 2.0


def _watch_stop_request(poll_s: float = STOP_POLL_S, end: threading.Event | None = None) -> None:
    from ..store import node_state
    while not worker_shared._stop.wait(poll_s):
        if end is not None and end.is_set():
            return
        if node_state.take_stop_request():
            _stop_requested.set()
            _handle_sigterm(None, None)
            return


#: the running watch and its own end: `run_forever` ends it on the way out
#: (`_ends_stop_watch`, an exception included), so a
#: watch never outlives its run (2026-10-27: one left polling by a test whose
#: `_stop` was cleared before it woke read the default node store for the
#: rest of the suite)
_stop_watch: tuple[threading.Thread, threading.Event] | None = None


def _start_stop_watch() -> threading.Thread:
    """A request left from before this start is not this run's: cleared
    first, so `node stop` on a stopped node does not stop the next start."""
    global _stop_watch
    from ..store import node_state
    node_state.take_stop_request()
    end = threading.Event()
    t = threading.Thread(target=_watch_stop_request, kwargs={"end": end}, name="stop-watch", daemon=True)
    t.start()
    _stop_watch = (t, end)
    return t


def _end_stop_watch() -> None:
    global _stop_watch
    if _stop_watch is None:
        return
    t, end = _stop_watch
    _stop_watch = None
    end.set()
    t.join(timeout=2 * STOP_POLL_S)


def _ends_stop_watch(fn):
    """The run's watch ends however the run does — a return or an exception."""
    import functools

    @functools.wraps(fn)
    def run(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        finally:
            _end_stop_watch()
    return run


def _waiting_because_off(con, collection) -> str:
    """"4,577,101 documents waiting: embed is off", or "" when the
    pipeline really has finished.

    A DISABLED STAGE AND A FINISHED ONE LOOK IDENTICAL from the selection
    query — both return no row — and the difference is the whole
    question an operator is asking when they look at the log. One is
    "done", the other is "will never start". Cheap: one indexed count,
    and only on the five-minute idle line.
    """
    try:
        if str(db.get_scope(con).get("embed_mode") or "").lower() != "off":
            return ""
        waiting = con.execute(
            "SELECT COUNT(*) FROM documents WHERE in_scope=1 AND fts_done=1 "
            "AND embed_done=0 AND error IS NULL").fetchone()[0]
    except Exception:      # noqa: BLE001 — the idle line must never raise
        return ""
    if not waiting:
        return ""
    return (f"{waiting:,} document(s) indexed and waiting to be embedded; "
            f"embed is OFF for this collection — nothing will start until "
            f"it is set in config/collections/{collection.name}.toml")


#: whether this thread's last step was deferred for MEMORY (`_execute_step`):
#: its pipeline thread waits WORKER_IDLE_SLEEP before it selects again, where
#: a row the pool cannot take now would otherwise be asked for in a loop
_deferral = threading.local()
#: the last memory deferral said, per stage and manifest (its path): (uid,
#: when). A row the pool deferred before is asked again each round WITHOUT a
#: wait (app/engines/parallel.py `deferred_before`, defect 3 of the EUR-Lex5 review):
#: alone in its batch, every WORKER_IDLE_SLEEP. The same row's deferral is
#: said again only after LARGE_WAIT_S, the cadence the wait gave it
_deferral_said: dict[str, tuple[str, float]] = {}


def _deferral_news(collection, stage: str, uid: str) -> bool:
    """Whether this row's memory deferral is to be said now (`_deferral_said`)."""
    key = f"{stage}:{getattr(collection, 'manifest_path', None) or getattr(collection, 'name', '')}"
    now = time.monotonic()
    last = _deferral_said.get(key)
    if last is not None and last[0] == uid and now - last[1] < parallel.LARGE_WAIT_S:
        return False
    _deferral_said[key] = (uid, now)
    return True


def _parse_stop():
    """What stops a stage's parse in the pool at its next part boundary
    (`parallel.controlled`; P7 of the 2026-11-21 review): the worker's stop,
    and its mode holding parsing — what stops for SIGTERM stops for the mode
    (scheduling.md pitfall 16). Read at call time: a test's or a reload's
    events are the ones in force."""
    return worker_shared._AnyStop(worker_shared._stop, worker_shared._parse_held)


#: how long one copy round walks on through windows that copy nothing
#: (`_fts_copy_round`): a window is one rowid-range read, milliseconds
COPY_WALK_BUDGET_S = 1.0


def _fts_copy_round(con, collection) -> bool:
    """A reader's index stage: the writer's marks and tags copied onto this
    collection's documents where the writer holds the same record indexed
    (text_index.copy_marks), in one short `BEGIN IMMEDIATE`; the genesis
    demand as the index stage's own. True when something was copied — a
    round that copied nothing is not progress, and the thread goes on to
    rdf and embed in the same round."""
    role = text_index.role(collection)
    if not role.reader or role.withheld:
        return False                # withheld: her placement no longer holds (the boot said why)
    # A WALK GOES ON PAST WHAT IT CANNOT COPY, within COPY_WALK_BUDGET_S
    # (München, 2026-12-23: wikipedia-nemo 5,504,173 documents unmarked, a
    # contiguous tail at rowids 97M-103M, 176 of 177 sampled copyable): each
    # window that copied nothing ended the round, and the thread slept
    # WORKER_IDLE_SLEEP before the next one, so a walk of ~2,000 windows to
    # the tail took hours and a restart began it again
    t0 = time.monotonic()
    end = t0 + COPY_WALK_BUDGET_S
    while True:
        rows, walked = text_index.pending_rows(con, collection, fts_version=config.FTS_VERSION,
                                               entity_version=config.ENTITY_VERSION)
        if rows:
            break
        if not walked or time.monotonic() >= end:
            return False

    def _after(copied):
        bundle_genesis.announce(collection, [r["uid"] for r in copied])
        reopened = bundle_genesis.reopen_finals_for_range(
            con, collection, (r["native_id"] for r in copied))
        if reopened:
            db.log_event(con, "info", "genesis",
                         f"fts crossed the range of final shard(s) {', '.join(reopened)}: "
                         f"reopened for one more pass")
    while True:
        copied = text_index.copy_marks(con, collection, role, rows, after=_after)
        if copied or not walked or time.monotonic() >= end:
            break
        rows, walked = text_index.pending_rows(con, collection, fts_version=config.FTS_VERSION,
                                               entity_version=config.ENTITY_VERSION)
        if not rows and not walked:
            break
    if not copied:
        return False
    took = time.monotonic() - t0
    worker_shared._batch_log(con, "fts", collection,
               f"copied {len(copied)} documents' index marks from {role.writer}, whose text index "
               f"this collection reads ({took:.2f}s{', walking' if walked else ''})",
               docs=len(copied), secs=took, emit=True)
    sched.scheduler().demand(embed_resource(collection), collection.name)
    return True


_FTS_REINDEX = (
    "SELECT * FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done=1 "
    "AND error IS NULL AND retries<? AND (fts_version<? OR entity_version<?) "
    "LIMIT 1")


#: kept for the plan checks and the report: the unwindowed version selection,
#: which nothing runs any more (`_REEMBED_WINDOWED` is what runs)
_REEMBED_SQL = (
    "SELECT rowid AS rid, * FROM documents WHERE in_scope=1 AND rdf_done=1 "
    "AND fts_done=1 AND embed_done=1 AND embed_version<? AND error IS NULL "
    "AND retries<? AND rowid>? ORDER BY rowid LIMIT ?")


STAGES = {"rdf": worker_rdf.stage_rdf, "fts": worker_fts.stage_fts, "embed": worker_embed.stage_embed}

#: Stages `_execute_step` must NOT open the manifest's write transaction
#: for. Each one's long part is not SQLite — the parse pool, the tantivy
#: commit, the encoder call — and CLAUDE.md is explicit that long non-DB
#: work stays outside the transaction: the RESERVED lock blocks every other
#: writer of that manifest, including the discovery scan and the event log.
#: rdf and fts take `BEGIN IMMEDIATE` themselves, late, once only SQLite
#: writes remain; embed takes none at all and lets `upsert_book` lock the
#: vector store for the Lance write alone. A stage NOT listed here is one
#: whose whole duration is SQLite, and holding the lock for it is right.
_NO_OUTER_TRANSACTION = ("embed", "fts", "rdf")


def _intake_stop(name: str) -> "worker_shared._AnyStop":
    """THE STOP `name`'s INTAKE FROM PEERS ENDS AT (app/share/transport.py
    `stop_of`): the process's, the collection's own pause, its retirement,
    the node's mode fetching nothing and its freeze — the row of the
    worker's own fetch without `acquire_enabled`, which is of the ORIGIN
    alone (07 §7.8). Its `leaves` (`_fetch_stop`) is what tells a frozen
    collection, which still applies its producers' withdrawals, from one
    being paused or forgotten, which begins nothing
    (app/share/transport.py `left`)."""
    return worker_acquire._fetch_stop(fetch_switches.INTAKE, name)


def _history_stop(name: str) -> "worker_shared._AnyStop":
    """THE STOP A READER'S HISTORY FETCH FOR `name` ENDS AT, between its
    units (app/ask/history.py `fetch`): its row's — the process's, the
    collection's own pause, its retirement and the node's mode fetching
    nothing. Until 2026-12-18 it read the process's stop alone: a
    collection paused, or forgotten, while a question's fetch ran had its
    versions landed all the same — into a folder the forget had removed,
    which the landing made again. NOT its freeze nor `acquire_enabled`:
    whether a reader's question may fetch under either is a rule nobody
    wrote (the row's `open` cells, asked of the operator)."""
    return worker_acquire._fetch_stop(fetch_switches.HISTORY, name)


def _remote_archive(collection) -> bool:
    archive = bundle_genesis.ARCHIVES.get(collection.genesis_archive or "")
    return archive is not None and not archive.local


#: last "collection is not served" reason per collection, so a broken TOML
#: is reported once and not every five seconds — see _sync_collections
_bad_toml_nagged: dict[str, str] = {}


def _embedding_allowed(con, collection) -> bool:
    """THE GATE FIRST, QUARANTINE SECOND. The gate is one of the tests that
    clear a quarantine (03 §3.6, condition 3), so it must run for a copy
    that is in one; asking in the other order would leave an untested run
    untested for ever."""
    if _integrity_halts(con, collection):
        return worker_shared._idle("an integrity check halts it")
    if worker_deferrals._endpoint_pause_holds(con, collection):
        # a wrong endpoint (404, 401, …): asked again on a bound
        return worker_shared._idle("its endpoint answered wrongly (404, 401, …): asked again on a bound")
    if worker_publish._endpoint_busy_holds(collection):
        # it timed out answering nobody: asked again on a bound
        return worker_shared._idle("its endpoint timed out: asked again on a bound")
    if worker_publish._preload_holds(con, collection):
        # the keeper is still loading after a start: bounded, and said
        return worker_shared._idle("the keeper is still loading after a start")
    if not backend_gate.embed_allowed(con, collection, stop=worker_shared._stop.is_set):
        from ..engines import run_check
        return worker_shared._idle(run_check.why_not() or "its encoder's gate holds it (the gate's own lines say why)")
    return (worker_acquire._quarantine_allows(con, collection, "embedding")
            or worker_shared._idle("its quarantine holds embedding"))


#: collection path -> the violations last said, so the halt is logged on change
_integrity_said: dict[str, tuple] = {}


def _integrity_halts(con, collection) -> bool:
    """03 §3.8: a certified manifest-only copy holding a shard no signed
    snapshot lists stops embedding for the whole collection — vectors for
    chunks outside the snapshot would poison everyone's coverage map — until
    the shard is gone or replaced (app/hold/integrity.py)."""
    from ..hold import integrity
    codex = getattr(collection, "codex", None)
    if not integrity.applies(codex):
        return False
    shard_tree = Path(collection.corpus_dir) if getattr(collection, "source", "origin") == "shard" else \
        collections_mod.louise_root() / "collections" / collection.name / "shard"
    found = integrity.violations(shard_tree.parent.parent, shard_tree.parent.name, codex)
    key = str(collection.manifest_path)
    if _integrity_said.get(key, ()) != found:          # first sight of a clean copy: nothing to say
        _integrity_said[key] = found
        if found:
            db.log_event(con, "error", "integrity",
                         f"INTEGRITY VIOLATED: {len(found)} record shard(s) no certifier-signed snapshot "
                         f"lists ({found[0]}…): embedding stops, no bundle is published, search goes on "
                         f"over the certified rest (03 §3.8); `share fetch` replaces them"[:500])
        else:
            db.log_event(con, "info", "integrity", "integrity restored: every record shard is signed")
    return bool(found)


def _history_server() -> None:
    """THE FETCHES A QUESTION ASKS FOR (app/ask/history.py; operator,
    2026-11-16: "Option B but fetch triggered by a query has higher prio over
    the regular worker's fetching"): the requests the answering process posts,
    taken within POLL_S and served at most CONCURRENT at once, each on its own
    thread so a question never waits behind a round. One `scandir` a poll
    when nothing waits; stale files swept once a minute. A request taken when
    the worker stops is answered "the worker is stopping" at its next step."""
    from app.ask import history as history_mod
    active: list[threading.Thread] = []
    swept = 0.0
    while not worker_shared._stop.wait(history_mod.POLL_S):
        try:
            active = [t for t in active if t.is_alive()]
            for rid, request in history_mod.take(n=history_mod.CONCURRENT - len(active)):
                t = threading.Thread(target=history_mod.serve_one, args=(rid, request),
                                     kwargs={"halt": worker_shared._stop, "stop_for": _history_stop},
                                     name=f"history-{rid}", daemon=True)
                t.start()
                active.append(t)
            if time.monotonic() - swept > 60:
                history_mod.sweep()
                swept = time.monotonic()
        except Exception as e:   # noqa: BLE001 — the server must never die
            print(f"{time.strftime('%H:%M:%S')} [node warn:history] {type(e).__name__}: {e}"[:300], flush=True)


def _execute_step(con, collection, stage, row) -> bool:
    """`_run_step`, NOTED: when the step started, on which document, and
    whether it ended with something committed — what `app/node/stage_progress.py`
    reads to say, by itself, that a stage has made no progress (the lessons
    of EUR-Lex5.next, G3). Two dictionary writes a step; nothing of what
    runs when changes."""
    with stage_progress.step(getattr(collection, "name", str(collection)), stage, row["uid"]) as noted:
        noted.did = _run_step(con, collection, stage, row)
        return noted.did


def _blame(con, uid: str, error: str) -> None:
    """The error is the document's own: written on it, one more retry."""
    con.execute("UPDATE documents SET retries=retries+1, error=?, updated_at=? WHERE uid=?",
                (error[:500], int(time.time()), uid))


def _lone_step(collection, stage, row):
    """A document a backend died under is embedded ALONE (app/engines/encoder_gate.py, R5)."""
    import contextlib
    if stage == "embed" and encoder_timeouts.lone_needed(str(collection.manifest_path), row["uid"]):
        from ..engines import encoder_gate
        return encoder_gate.alone()
    return contextlib.nullcontext()


def _run_step(con, collection, stage, row) -> bool:
    """One document's stage, transactional, errors recorded on the row —
    shared verbatim by the main loop and the per-collection pipeline
    threads (each caller passes a con its own thread owns).

    Returns False when the step was DEFERRED rather than attempted: the
    document is left completely untouched, and the caller stops working this
    collection for the round instead of marching through every remaining
    document against an endpoint that is not answering.

    TRANSACTIONS. rdf and fts run under `BEGIN IMMEDIATE`: they read, then
    write, and a deferred `BEGIN` that reads first can fail its upgrade to
    write INSTANTLY (WAL snapshot conflict — the busy handler never runs)
    whenever another connection committed in between. That was invisible
    while every writer of a manifest sat on one thread; with the discovery
    scan on its own thread (committing a batch every second or so) fts was
    deferred six times for every success. The RESERVED lock is held for the
    SQLite writes only — seconds for a batch — and contenders wait
    busy_timeout instead of failing. Both stages open it THEMSELVES, late:
    their long part is not SQLite (the parse pool, the tantivy commit) and
    holding the manifest's write lock across it blocks every other writer,
    which wedged genome-hg38 for 68 minutes through fts and cost rdf 51.7 s
    a batch on wikipedia. `_NO_OUTER_TRANSACTION` is what keeps this step
    from opening one on their behalf. The embed step opens NO outer
    transaction at all: its long part is the
    encoder call, and holding the manifest's write lock across minutes of
    network I/O would stall the web process and every other writer; instead
    `upsert_book` embeds outside any lock and takes `vector_write_lock`
    (`BEGIN IMMEDIATE`) for the Lance delete+add alone — which it silently
    did NOT do before, because the outer deferred transaction made
    `vector_write_lock` yield without taking a lock at all. The SQL writes
    that follow autocommit; a crash between them re-embeds the document
    (delete-then-insert, invariant 2).
    """
    t0 = time.time()
    worker_shared._committed.rdf = worker_shared._committed.fts = ()
    _deferral.memory = False
    worker_shared._lead.uid = None
    if stage not in _NO_OUTER_TRANSACTION:
        con.execute("BEGIN IMMEDIATE")
    try:
        # THE WORKER'S ROUNDS STOP WITH THE WORKER (P7 of the 2026-11-21
        # review): the parse pool's work for rdf and fts honours the worker's
        # stop and its mode at the next part boundary (`parallel.controlled`);
        # a direct caller of a stage (a deposit indexing its document) is not
        # one of the rounds, and its parse runs to its end as before
        with parallel.controlled(stop=_parse_stop() if stage in ("rdf", "fts") else None), \
                _lone_step(collection, stage, row):
            STAGES[stage](con, row, collection)
        if stage == "embed":
            con.execute("DELETE FROM embed_queue WHERE uid=?", (row["uid"],))
        if con.in_transaction:
            con.execute("COMMIT")
    except Exception as e:
        try:
            if con.in_transaction:
                con.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass        # nothing to roll back, or still contended: not fatal
        if isinstance(e, embeddings.EmbedInterrupted):
            # shutdown between slices of a long document: the vectors already
            # written are durable and the document itself is untouched, so
            # this is a deferral like any other — never an error on the row
            db.log_event(con, "info", stage,
                         f"{stage} interrupted — the node is stopping, or its mode "
                         f"no longer runs this ({e})")
            return False
        if isinstance(e, parallel.Stopped):
            # its batch stopped at a part boundary in the parse pool (P7 of
            # the 2026-11-21 review): nothing of the document was written
            db.log_event(con, "info", stage,
                         f"{stage} interrupted — the node is stopping, or its mode no longer "
                         f"parses; the document is untouched ({e})"[:500])
            return False
        if isinstance(e, parallel.MemoryWait):
            # A DEFERRAL, NEVER AN ERROR (P1 of the 2026-11-21 review): the
            # large lane or the pool's memory could not take the selected row
            # now, and `error=…, retries=1` took the large acts out of every
            # selection. The row stays pending, untouched. A memory KILL is a
            # MemoryWait too (MemoryKilled): the worker's hold is already
            # written and its stop begun (app/engines/oom_hold.py, `_on_oom_kill`);
            # nothing of it is written on the document either. The same row
            # deferred again is said once a LARGE_WAIT_S (`_deferral_news`); a
            # kill always
            _deferral.memory = True
            if isinstance(e, parallel.MemoryKilled):
                # WHAT THIS ROW WAS TO THE KILL, first (the lessons of
                # EUR-Lex5, row A5): the same words on every row in flight
                # made bystanders of 256 MiB read as the cause
                db.log_event(con, "warn", stage,
                             f"{stage} deferred — {e.role_of(row['uid'])}; {e}; the document is "
                             f"untouched and will be retried"[:900], row["uid"])
            elif _deferral_news(collection, stage, row["uid"]):
                db.log_event(con, "warn", stage,
                             f"{stage} deferred — {e}; the document is untouched and will be "
                             f"retried"[:500], row["uid"])
            return False
        if worker_deferrals.manifest_contended(e):
            # Another writer had the manifest. Nothing is wrong with this
            # document, so nothing is written to it — and in particular we do
            # NOT try to record an error, which is itself a write and would
            # be just as likely to lose the lock.
            db.log_event(con, "warn", stage,
                         f"{stage} deferred — manifest busy ({e}); "
                         f"the document is untouched and will be retried")
            return False
        if isinstance(e, catalog.CatalogUnavailable):
            # the catalog index could not take the batch's entries: the
            # marks rolled back with them, nothing is wrong with the documents
            db.log_event(con, "warn", stage,
                         f"{stage} deferred — {e}; the documents are untouched "
                         f"and will be retried")
            return False
        if worker_deferrals.resources_exhausted(e):
            # the process out of open files, or the disk out of space: the
            # node's state, never the document's (2026-11-11)
            worker_deferrals.say_exhausted(con, stage, e)
            return False
        if worker_deferrals.vector_store_contended(e):
            # the vector store's optimistic concurrency: another writer or
            # the index maintainer committed first. Same rule as above —
            # a deferral, never an error on the document.
            db.log_event(con, "warn", stage,
                         f"{stage} deferred — vector store busy ({e}); "
                         f"the document is untouched and will be retried")
            return False
        if worker_deferrals.run_not_validated(e):
            # 03 §3.3: the answer named a run this peer has not validated,
            # or none. Nothing was written and nothing is wrong with the
            # document; the next `embed_allowed` gates the run or pauses the
            # collection's embedding with the reason.
            db.log_event(con, "warn", stage,
                         f"{stage} deferred — {e}; the document is untouched "
                         f"and will be retried")
            return False
        dead = worker_deferrals.endpoint_died(e) if stage == "embed" else None
        if dead is not None:
            # the backend died under its request (R5): marked, asked alone
            # next (`_lone_step`), blamed only for deaths of its own
            endpoint = encoder_timeouts.endpoint_of(worker_shared._recipe_or_none(collection))
            place = str(collection.manifest_path)
            # its mark was there before this attempt: it was sent alone (`_lone_step`)
            alone = encoder_timeouts.lone_needed(place, row["uid"])
            n = encoder_timeouts.died(endpoint, place, row["uid"], alone=alone)
            if n < encoder_timeouts.KILLS_TO_BLAME:
                worker_deferrals._endpoint_silent(con, collection, endpoint, dead)
                db.log_event(con, "warn", stage,
                             f"{stage} deferred — {dead}; asked alone next "
                             f"({n} of {encoder_timeouts.KILLS_TO_BLAME} lone deaths)", row["uid"])
                return False
            blame = worker_deferrals._died_blame(dead, n)
            _blame(con, row["uid"], f"{stage}: {blame}")
            db.log_event(con, "error", stage, blame, row["uid"])
            return True
        timeout = worker_deferrals.endpoint_timed_out(e) if stage == "embed" else None
        if timeout is not None:
            # The encoder did not answer in time: the endpoint's, by default
            # (2026-10-09: a hung LocalAI backend errored three gutenberg
            # documents). Deferred and held as busy — unless THIS document
            # keeps timing out while the endpoint answers others.
            endpoint = encoder_timeouts.endpoint_of(worker_shared._recipe_or_none(collection))
            n = encoder_timeouts.timed_out(endpoint, str(collection.manifest_path),
                                           row["uid"])
            if n < encoder_timeouts.BLAME_AFTER:
                worker_deferrals._hold_busy(con, collection, endpoint, timeout)
                worker_deferrals._endpoint_silent(con, collection, endpoint, timeout)
                db.log_event(con, "warn", stage,
                             f"{stage} deferred — {timeout}", row["uid"])
                return False
            blame = worker_deferrals._timeout_blame(timeout, n)
            _blame(con, row["uid"], f"{stage}: {blame}")
            db.log_event(con, "error", stage, blame, row["uid"])
            return True
        if worker_deferrals.endpoint_misconfigured(e):
            # The endpoint is the wrong one or refuses us (404, 401, …): the
            # same deferral, and the collection's embedding pauses with the
            # reason until its [encoder] changes or the endpoint answers
            # (2026-10-09: 4,295 gutenberg documents errored for a doubled
            # `/v1/embeddings` in the url).
            worker_deferrals._pause_embedding(con, collection, e)
            return False
        if worker_deferrals.endpoint_unavailable(e):
            # Nothing is wrong with this document, so nothing is written to
            # it: no error, no retry increment. The backend gate owns the
            # endpoint's health; this stage simply yields the round.
            # ...and where it STOOD ASIDE for a person's question, said as that
            # wait, at info: the encoder is not away (the node, 2026-12-11)
            from ..engines import run_check
            person = run_check.for_a_person(e)
            why = "waits for a person's question" if person else "encoder unreachable"
            if stage == "embed":
                worker_deferrals._endpoint_silent(
                    con, collection, encoder_timeouts.endpoint_of(worker_shared._recipe_or_none(collection)), e)
            db.log_event(con, "info" if person else "warn", stage,
                         f"{stage} deferred — {why} ({e}); "
                         f"the document is untouched and will be retried")
            return False
        if worker_deferrals.platform_missing(e):
            # a file or package the PLATFORM must carry is missing (a
            # tokenizer the image was to fetch): the same for every
            # document, the fault of none — deferred, said once a while
            worker_deferrals._say_platform_missing(con, collection, stage, e)
            return False
        if worker_deferrals.transient_failure(e):
            # ONE RULE FOR BOTH EMBED PATHS, ASKED LAST (2026-12-18). What the
            # stream defers (`_embed_parallel`, by `transient_failure`), this
            # step defers: the branches above add their own words and holds,
            # and a kind that rule learns and this ladder does not name is no
            # longer written as an ERROR on the document. One was: the vector
            # table without its validity columns (`ValidityColumnsMissing`, a
            # deferral in the stream since 2026-10-13), on the path taken with
            # WORKER_EMBED_PRODUCERS=0 — every document of the collection out
            # of every selection, one a round. The same row is said once a
            # while (tests/test_deferral_matrix.py)
            if _deferral_news(collection, stage, row["uid"]):
                db.log_event(con, "warn", stage,
                             f"{stage} deferred — {e}; the document is untouched and will be "
                             f"retried"[:500], row["uid"])
            return False
        # what is written from here is written on the row that FAILED: the
        # selected row, or the peer that led its batch in its place, the
        # selected row deferred (`_lead`) — never the deferred row, which
        # stays pending and untouched (defect 2 of the EUR-Lex5 review)
        failed = getattr(worker_shared._lead, "uid", None) or row["uid"]
        if isinstance(e, plugin_base.UnindexableDocument):
            # a CORPUS fact surfaced mid-stage (the mirror ships no text for
            # this entry): recorded UNPREFIXED, like discovery writes it, so
            # it lands in the Library's 'not indexable' bucket — not as a
            # stage-prefixed error that reads as a blocked pipeline and that
            # "clear errors & retry" would bounce forever. A document indexed
            # before the origin said so leaves every index FIRST (pg673,
            # 2026-10-22: the error alone left its markup in the lexical leg)
            from ..engines import unindexable
            try:
                unindexable.withdraw(con, collection, failed)
            except Exception as w:  # noqa: BLE001 — an index busy: deferred, nothing recorded
                db.log_event(con, "warn", stage,
                             f"{stage} deferred — not indexable, but its index entries could "
                             f"not be withdrawn yet ({type(w).__name__}: {w})", failed)
                return False
            # its vectors went with the withdraw, and with them what the
            # manifest said of them: not embedded, no earlier version held, a
            # declined document (-1) kept as it was — written by the one door
            # (app/engines/vector_removal.py), not here. The error keeps it out of
            # every selection; readmission resets the marks anyway
            con.execute("UPDATE documents SET error=?, updated_at=? WHERE uid=?",
                        (str(e)[:500], int(time.time()), failed))
            db.log_event(con, "info", stage,
                         f"not indexable: {e}", failed)
            return True
        missing = origin_missing.path_of(e)
        _blame(con, failed, f"{stage}: {origin_missing.message(missing) if missing else e}")
        if missing:
            worker_deferrals._say_origin_missing(con, collection, stage, missing)
        db.log_event(con, "error", stage, f"{type(e).__name__}: {e}", failed)
        return True
    if stage == "embed":
        worker_deferrals._endpoint_answered(con, collection)
        if encoder_timeouts.watching():         # evidence matters only beside a timeout
            encoder_timeouts.answered(
                encoder_timeouts.endpoint_of(worker_shared._recipe_or_none(collection)),
                str(collection.manifest_path), row["uid"])
    if stage == "rdf":
        # committed: its rows are text-index candidates, parsed from now on
        # while this thread goes on (the look-ahead's chain, stage_fts)
        worker_fts._fts_after_rdf(con, collection)
    # committed: the sisters sharing this text index learn of it
    # (app/hold/text_index.py) — a reader its own new rows, every reader of a
    # writer the documents it just indexed
    try:
        if stage == "rdf" and worker_shared._committed.rdf:
            text_index.parsed(collection, worker_shared._committed.rdf)
            # a writer's parse: each sister reading her index copies it
            # (text_index.copies_parse, worker_rdf.copy_round)
            text_index.parsed_by_writer(collection, worker_shared._committed.rdf)
        elif stage == "fts" and worker_shared._committed.fts:
            text_index.indexed(collection, worker_shared._committed.fts)
    except Exception:   # noqa: BLE001 — a push lost is a walk at the next start, never a failure
        pass
    dt = round(time.time() - t0, 2)
    if stage not in ("rdf", "fts") or int(row["native_id"]) % 500 == 0:
        db.log_event(con, "info", stage, f"done in {dt}s", row["uid"])
    return True


def _run_one_step(con, collection, last_idle_log: dict,
                  pipeline_active: bool = False) -> bool:
    """Runs at most one document's worth of work for this collection.
    Returns True if work was done (so the caller can skip the idle sleep).

    pipeline_active=True means this collection's rdf/fts stages belong to a
    dedicated pipeline thread — the main loop then only selects embed work
    (plus bundles/genesis, which write embed_done and are kept here so the
    GPU-serial-across-collections doctrine has a single owner)."""
    worker_publish._settle_the_run(con, collection)     # an untested run is gated at once (03 §3.3)
    # Imported vectors are cheaper than computed ones, so drain the inbox
    # before looking for local work: a bundle may satisfy the very document
    # the embed stage was about to pick up.
    if worker_acquire._drain_bundle_inbox(con, collection):
        return True
    # Same economics, declarative source: a collection with a genesis
    # archive declared (genesis_archive in its TOML) reuses published
    # vectors before any GPU-hour is spent. One shard per round; failures
    # are ledgered and backed off inside drain_next_shard, never fatal.
    #
    # Genesis comes BEFORE the selection below because imported vectors
    # beat computed ones — but it must never come before rdf/fts for long:
    # observed live, a local archive on a pipeline thread that owns its
    # whole pipeline claimed every round re-reading shards, and the
    # collection advanced one fts batch per full sweep (200 documents per
    # 3.2 hours on 959 shards). drain_next_shard now reads only shards its
    # candidates name; `eager` tells it whether rdf/fts are waiting on this
    # thread, so a read is amortised over a batch rather than paid per
    # fts commit (config.GENESIS_MIN_CANDIDATES / GENESIS_MAX_WAIT_SEC).
    # A REMOTE archive whose collection has a pipeline thread is drained
    # on THAT thread (_drain_remote_archive in the pipeline loop), never
    # here on the GPU-serial main loop; a local archive, or any archive of
    # a collection that runs its whole pipeline here, is drained here.
    # the node profile pauses the parse-pool work (an archive pass, rdf, fts)
    # at this unit boundary; embedding goes on (app/store/cpu_limit.py)
    cpu_paused = _cpu_paused(con, collection)
    if collection.genesis_archive and not cpu_paused \
            and not (pipeline_active and _remote_archive(collection)):
        # same phase rule as the pipeline thread (_archive_yields): a pass
        # that would starve the encoder waits for one fts batch first
        if not worker_embed._archive_yields(con, collection) and \
                worker_acquire._drain_remote_archive(con, collection, worker_shared._stop):
            return True
    scope = db.get_scope(con)
    if pipeline_active or cpu_paused:
        stage, row = worker_embed._next_embed(con, scope, collection)
        if stage == "embed" and not _embedding_allowed(con, collection):
            return False        # rdf/fts continue on the pipeline thread, or the profile's pause ends
    else:
        if worker_rdf.copy_round(con, collection):
            return True             # a reader's rdf stage: her writer's parse, copied
        if _fts_copy_round(con, collection):
            return True             # a reader's index stage (app/hold/text_index.py)
        stage, row = worker_embed._next_book(con, scope, collection=collection)
        if stage == "embed" and not _embedding_allowed(con, collection):
            # The endpoint failed its behavioral baseline (or is down).
            # Embedding pauses — the document is untouched, never errored —
            # while rdf/fts work continues. embed_allowed() logged the
            # transition and caches the verdict, so this costs nothing per
            # round until the TTL expires.
            stage, row = worker_embed._next_book(con, scope, embed_allowed=False, collection=collection)
    if stage == "embed" and row is not None and encoder_timeouts.passed_over(
            str(collection.manifest_path), row["uid"]):
        # it timed out and the endpoint has answered nobody since: another
        # document is asked first (app/engines/encoder_timeouts.py), or none
        rows = worker_embed._embed_candidates(con, scope, 1, collection)
        if rows:
            row = rows[0]
        elif pipeline_active or cpu_paused:
            return False
        else:
            stage, row = worker_embed._next_book(con, scope, embed_allowed=False, collection=collection)
    if stage == "embed" and not worker_acquire._vector_writes_allowed(collection, con):
        return False            # index rewrite in progress, or the disk short: deferred, not an error
    if stage == "embed":
        recipe = collections_mod.recipe_for(collection)
        if recipe.concurrency > 1:
            return worker_embed._execute_stream(con, collection, recipe)
    if row is None:
        now = time.time()
        if not pipeline_active and not cpu_paused and \
                now - last_idle_log.get(collection.name, 0.0) > 300:
            # "CAUGHT UP" IS A CLAIM, AND IT WAS FALSE. A stage that is
            # switched OFF selects no row, exactly like a stage with
            # nothing left to do — so the worker announced a finished
            # pipeline every five minutes while 4,577,101 pubmed
            # documents sat unembedded and the node ran at 0.16 load.
            # The operator read the machine as stuck, which it was; the
            # log said the opposite (2026-09-12).
            waiting = _waiting_because_off(con, collection)
            db.log_event(con, "info", "worker",
                         f"idle — {waiting}" if waiting
                         else "idle — pipeline is caught up")
            last_idle_log[collection.name] = now
        return False
    # an ATTEMPTED (even failed) step counts as work this round; a DEFERRED
    # one does not, so a dead encoder makes the loop move on instead of
    # walking the whole collection document by document
    return _execute_step(con, collection, stage, row)

# Per-collection pipeline threads (rdf/fts). ONE thread per collection —
# never two writers on one tantivy index, and every plugin cache that spans
# collections (pubmed's container cache, embedded's shard cache) is already
# lock-guarded for the parallel embed stage. Each thread owns its OWN
# manifest connection (SQLite connections are thread-affine; WAL +
# busy_timeout arbitrate against the main loop's embed/discovery writes on
# the same manifest). The main loop keeps embed: GPU-serial ACROSS
# collections is doctrine, and one owner enforces it.
_pipeline_threads: dict[str, tuple[threading.Thread, threading.Event]] = {}
# what each per-collection thread was started for (`_identity`), by thread
# name: a name that now holds another collection gets a new thread
_thread_identity: dict[str, str] = {}


def _looks_held() -> bool:
    """The node is PAUSED (`node pause`, or seed-only: nothing fetched,
    parsed or embedded): no run check's look starts, and one running stops at
    its gate's next slice as a paused collection's does (app/engines/run_check.py
    `hold_looks_while`). NOT download only: that is QUERY MODE's run mode
    (app/store/node_mode.py `QUERY_RUN`), where a run a question hears must still be
    gated, or the collection's search refuses its answers until embed mode."""
    return worker_shared._paused.is_set()


def _hold_looks_to_the_mode() -> None:
    from ..engines import run_check
    run_check.hold_looks_while(_looks_held)


_hold_looks_to_the_mode()


#: THE NODE PROFILE'S CORES (app/store/cpu_limit.py; operator, 2026-10-27): one
#: watch per collection, keyed on its manifest's path, so each collection's
#: log says each change of the profile once ("profile quiet: paused until
#: 08:00", "profile day: 8 cores")
_cpu_watches: dict[str, cpu_limit.Watch] = {}


def _cpu_paused(con, collection) -> bool:
    """Whether the node's profile pauses this collection's parse-pool work
    now (cpu_cores = 0): rdf, fts and the archive pass. Asked at the unit
    boundary — the unit already running finishes and commits — and cheap
    (a cached read, app/store/cpu_limit.py). Cores never pause embedding, bundles
    or scans; the profile's `mode` does, through `node_state.runs` like the
    node's own mode (decision 6, docs/notes/node-profiles-design.md: the quiet
    windows suspend processing). The N-core limit itself is applied by the
    pool (`parallel.compute`)."""
    watch = _cpu_watches.setdefault(str(collection.manifest_path), cpu_limit.Watch())
    lim, line = watch.see()
    if line is not None:
        db.log_event(con, "warn" if lim.error else "info", "worker", line)
    return lim.cores == 0


# idle-log throttle for collections whose pipeline thread owns everything
_pipeline_idle_log: dict[str, float] = {}


def owns_own_embed(collection) -> bool:
    """Does this collection embed on its OWN pipeline thread?

    The "GPU-serial across collections" doctrine exists because one GPU
    cannot serve two collections at once. It says nothing about CPU
    encoders, which are separate containers on separate cores and do not
    contend with the GPU at all — the Library card has always said so
    ("runs alongside the GPU without competing").

    Making the main loop the single embed owner for EVERYONE turned that
    doctrine inside out. Observed live: _embed_parallel took a batch of four
    yeast chromosomes and blocked the loop for a quarter of an hour, and
    because collections are visited in sort order, `genome-sacCer3` sits
    ahead of `gutenberg` — so the GPU sat at 0% CPU waiting for a CPU
    encoder to finish. The scarce resource was starved by the abundant one.

    So: a CPU collection owns its whole pipeline on its own thread, and the
    main loop keeps exactly what the doctrine is about — the GPU.
    """
    return collections_mod.recipe_for(collection).spends == "cpu"


def servable_collections(all_collections, pipeline: bool) -> list:
    """Who the encoder rotation may serve.

    A collection that owns its own embed is excluded and the exclusion
    happens HERE, before any work is selected: serving it on this loop
    would put two embed writers on one collection, and would let a CPU
    encoder hold the GPU's turn for the length of a batch — the starvation
    that the per-collection thread split exists to fix.
    """
    return [c for c in all_collections
            if not (pipeline and owns_own_embed(c))]


def embed_resource(collection) -> str:
    """The scheduler's name for what this collection's embedding contends
    for. Per ENDPOINT, not per collection: two collections pointed at one
    GPU contend and must share it; two pointed at different containers do
    not, and the name is the only thing that tells them apart."""
    return sched.encoder(collections_mod.recipe_for(collection).url)


def query_waiting(con) -> bool:
    """Is a person waiting on a model right now (A5)? The node's
    interactive claim (app/rage/dispatch.py), memoised there. The rollback
    rotation (`_serve_turn`) reads it between documents; the producers do
    not need to, because their requests stand aside at the gate, per
    chunk. `con` is kept for the rollback's call shape."""
    return dispatch.interactive_active()


def reset_query_priority_memo() -> None:
    dispatch._claim_seen.clear()


def _serve_turn(con, collection, turn, last_idle_log, pipeline) -> bool:
    """One collection's slot on the encoder: work until the slot is spent,
    or until the collection has nothing left to do — whichever is first.

    A step that returns False is a DEFERRAL or an empty queue, and either
    way this collection cannot use the resource now. It releases at once
    (`idle=True`) instead of sitting on a slot it cannot spend, and rejoins
    the rotation at the tail when its work reappears — the operator's "a
    plugin can release a resource without waiting for the end of its time
    slot", and the reason releasing honestly is safe: re-entry is at the
    tail, so an early release can never be used to cut back in.
    """
    worked = False
    try:
        while not worker_shared._stop.is_set():
            t0 = time.monotonic()
            did = _run_one_step(con, collection, last_idle_log,
                                pipeline_active=pipeline)
            dt = time.monotonic() - t0
            if not did:
                # charged for the time it took to find out, but not as a
                # unit: nothing was processed, so it must not pollute the
                # measured cost of this collection's units
                turn.spent(dt, units=0)
                turn.release(idle=True)
                return worked
            worked = True
            turn.spent(dt)
            if query_waiting(con):
                # A5: a human is on the encoder. Yield BETWEEN documents —
                # never mid-call, which would waste the work already done —
                # and keep our place in the rotation (idle=False), because
                # standing aside for a query is not the same as having
                # nothing to do.
                turn.release(idle=False)
                return worked
            if not turn.may_continue():
                break
    finally:
        turn.release(idle=False)        # a no-op if already released above
    return worked


def _serve_rotation(cons, servable, last_idle_log, pipeline) -> bool:
    """The encoder rotation across collections, as deficit round-robin
    (app/engines/sched.py, docs/notes/scheduling.md §10).

    What this replaces: a fixed budget per collection, spent in list order,
    on every collection whether or not it had work. That gave a collection
    with nothing to do the same place in the queue as one with millions of
    documents pending, and it made the worst-case wait for a collection
    that just became ready the sum of everyone else's FULL budgets.

    One pass hands each flow at most one turn and returns. The bound
    matters: the caller owns telemetry, the control state (pause, SIGTERM)
    and discovery, and a rotation that never came back up here would
    make all three wait for it.
    """
    s = sched.scheduler()
    by_resource: dict[str, dict] = {}
    for c in servable:
        by_resource.setdefault(embed_resource(c), {})[c.name] = c
    worked = False
    for resource, members in by_resource.items():
        s.sync(resource, members)
        for name in members:
            # no floor: a flow's minimum efficient unit is MEASURED from what
            # its units actually cost (sched.Scheduler._learn), never set
            # here — and passing one every pass would overwrite the
            # measurement before it could ever take effect
            s.declare(resource, name)
        for _ in range(len(members)):
            if worker_shared._stop.is_set():
                break
            turn = s.acquire(resource)
            if turn is None:
                break
            collection = members.get(turn.collection)
            if collection is None:
                turn.release(idle=True)
                continue
            if _serve_turn(cons[collection.name], collection, turn,
                           last_idle_log, pipeline):
                worked = True
    return worked


def _serve_in_order(cons, servable, last_idle_log, pipeline) -> bool:
    """The pre-scheduler behaviour, kept behind SCHED_FAIR_SHARE=0 as an
    escape hatch: a fixed time budget per collection, in list order."""
    worked = False
    for collection in servable:
        if worker_shared._stop.is_set():
            break
        con = cons[collection.name]
        round_deadline = time.time() + config.WORKER_ROUND_BUDGET_S
        while not worker_shared._stop.is_set():
            if not _run_one_step(con, collection, last_idle_log,
                                 pipeline_active=pipeline):
                break
            worked = True
            if time.time() >= round_deadline:
                break
    return worked


def _pipeline_worker(collection, gone: threading.Event) -> None:
    producers = worker_acquire.producers_enabled(True)
    # indexing and parsing yield the CPU to the threads feeding the encoders
    # (operator, 2026-09-19; docs/notes/scheduling.md §12) — only with
    # producers: in the rollback this thread may embed
    worker_acquire._background_priority()
    # this thread comes back for its text-index look-ahead (stage_fts)
    worker_fts._ahead_here.on = True
    con = db.connect(collection)
    db.log_event(con, "info", "worker",
                 f"pipeline thread started for {collection.name!r}")
    # a reader of a shared text index walks its pending rows once: the
    # pushes of its writer's commits are in memory, and a stop loses them
    text_index.walk_again(collection)
    text_index.walk_parse_again(collection)
    last_idle = 0.0
    try:
        while not worker_shared._stop.is_set() and not gone.is_set():
            if worker_shared._paused.is_set():
                time.sleep(2)
                continue
            # THE COLLECTION YIELDS TO THE WORKER'S MEMORY (app/engines/memory_yield.py;
            # the rule an operator's monitor held until 2026-11-25): nothing
            # new of it starts while the worker is over its line — its parts
            # in flight finish — and its own log says why, with the numbers
            yielding = memory_yield.said(collection.name)
            if yielding is not None:
                worker_acquire._say_once(con, collection.name, "memory-yield", yielding, every_s=worker_scan.WAIT_SAID_EVERY_S)
                time.sleep(config.WORKER_IDLE_SLEEP)
                continue
            # Tier-2 is DESIRED STATE (invariant 10) and this thread outlives
            # every edit to it, so the object is re-read each round rather
            # than held from thread start — see `_live_collection`.
            collection = worker_shared._live_collection(collection)
            try:
                # this collection's scans are REQUESTED here (acquisition
                # kickoff, startup scan, interval rescans, post-fetch
                # rescans all arrive from the main loop) and run on their
                # own thread beside this one — see _start_scan. One at a
                # time: while a scan runs the request stays queued, and the
                # pipeline below keeps working. Discovery runs in EVERY
                # non-paused mode: it is what starts fetches and picks up
                # what they land.
                if not worker_scan.scan_running(collection.name):
                    request = worker_acquire._take_discovery_request(collection.name)
                    if request:
                        reason, acquire = request
                        worker_scan._start_scan(collection, reason, acquire, gone)
                if worker_shared._acquire_only.is_set():
                    time.sleep(config.WORKER_IDLE_SLEEP)
                    continue
                if not slice_scope.ready(con, collection):
                    # the slices held are not applied to in_scope yet (the
                    # scan thread does it): nothing outside them is processed
                    worker_scan._wait_for_slice_scope(con, collection)
                    time.sleep(config.WORKER_IDLE_SLEEP)
                    continue
                if not embed_select.ready(con, collection):
                    # the embed selection is not applied yet (the scan thread
                    # does it): nothing is embedded that it would decline
                    worker_acquire._say_once(con, collection.name, "embed-select",
                              f"waiting for the embed selection ({embed_select.policy(collection)}): "
                              f"it is computed after the next scan (app/engines/embed_select.py)")
                    if not worker_scan.scan_running(collection.name):
                        worker_acquire._request_discovery(collection.name, "embed selection", acquire=False)
                    time.sleep(config.WORKER_IDLE_SLEEP)
                    continue
                if not producers and owns_own_embed(collection):
                    # The full pipeline, embed and genesis included: this
                    # collection's encoder is its own container, so nothing
                    # here competes with the GPU or with another collection.
                    if not _run_one_step(con, collection, _pipeline_idle_log,
                                          pipeline_active=False):
                        time.sleep(config.WORKER_IDLE_SLEEP)
                    continue
                # With producers, imported vectors arrive HERE: a bundle
                # import is CPU/IO work (reads, T3's sixteen, Lance writes),
                # and on the thread that feeds an encoder it would idle it.
                if producers and worker_acquire._drain_bundle_inbox(con, collection):
                    continue
                # THE NODE PROFILE (app/store/cpu_limit.py): cpu_cores = 0 pauses
                # the parse-pool work below at this unit boundary — the last
                # unit committed, nothing begun — in a bounded sleep that
                # re-checks the stop. Bundles above go on under cores = 0;
                # a profile's mode stops them with everything else (decision 6)
                if _cpu_paused(con, collection):
                    time.sleep(config.WORKER_IDLE_SLEEP)
                    continue
                # A REMOTE archive (amendment 38) is applied HERE, on the
                # collection's own thread, never on the GPU-serial main
                # loop: a pass is CPU/IO work (a million row lookups, text
                # loads, Lance writes — the encoder is touched only for
                # the 16-sample proof), and on the main loop it blocked
                # every other collection's embedding for its whole budget
                # (observed live: gutenberg's embeds "done in 478 s"). Its
                # budget/yield alternation is with THIS thread's rdf/fts.
                # the phase controller: an archive pass can hold this thread
                # for 300 s, and while it does nothing new becomes
                # embeddable. If the encoder is running dry and fts has
                # work, fts goes first (_archive_yields).
                if not worker_embed._archive_yields(con, collection) and \
                        worker_acquire._drain_remote_archive(con, collection, gone):
                    continue
                # a sister reading a shared text index: its writer's marks
                # copied, as its index stage (app/hold/text_index.py)
                if worker_rdf.copy_round(con, collection):
                    continue
                if _fts_copy_round(con, collection):
                    continue
                scope = db.get_scope(con)
                stage, row = worker_embed._next_book(con, scope, embed_allowed=False, collection=collection)
                if row is None:
                    if time.time() - last_idle > 300:
                        db.log_event(con, "info", "worker",
                                     "rdf/fts caught up — pipeline thread idle")
                        last_idle = time.time()
                    time.sleep(config.WORKER_IDLE_SLEEP)
                    continue
                did = _execute_step(con, collection, stage, row)
                if did and stage == "fts":
                    # A document just became embeddable. ANNOUNCE it (§10,
                    # B2) instead of leaving the encoder rotation to find
                    # out on its next sweep: a collection that becomes
                    # runnable just after being skipped would otherwise wait
                    # a whole rotation to say so.
                    sched.scheduler().demand(embed_resource(collection),
                                             collection.name)
                elif not did and getattr(_deferral, "memory", False):
                    # the selected row deferred for memory with nothing else
                    # written (P1): the same row is the next selection, so the
                    # pool is given an idle beat to free room, never a loop
                    time.sleep(config.WORKER_IDLE_SLEEP)
            except Exception as e:   # noqa: BLE001 — a pipeline thread must outlive any step
                if worker_deferrals.manifest_contended(e):
                    # a writer outside _execute_step's own handling (queue
                    # cleanup in _next_book, a control write) lost the lock
                    # to a long holder — a deferral, not an error: nothing
                    # is wrong, the round retries
                    db.log_event(con, "warn", "worker",
                                 f"round deferred — manifest busy ({e})")
                    time.sleep(2)
                    continue
                try:
                    db.log_event(con, "error", "worker",
                                 f"pipeline thread error:\n"
                                 f"{traceback.format_exc()[:1200]}")
                except Exception:
                    print(traceback.format_exc()[:1200], flush=True)
                time.sleep(5)
        db.log_event(con, "info", "worker",
                     f"pipeline thread stopped for {collection.name!r}")
    finally:
        # a batch parsed ahead and not written: nothing of it was, so it is
        # only let go of (its parse finishes or is stopped with the pool)
        worker_fts.drop_fts_ahead(collection)
        con.close()


def _sync_pipeline_threads(all_collections) -> None:
    """Reconcile pipeline threads with the live collection set: start one
    per new collection, signal the thread of a removed collection to stop
    (it finishes its current document first — invariant 2)."""
    if not config.WORKER_PIPELINE_THREADS:
        return
    live = {c.name: c for c in all_collections}
    for name in list(_pipeline_threads):
        thread, gone = _pipeline_threads[name]
        if name not in live or _thread_identity.get(thread.name) != worker_shared._identity(live[name]):
            gone.set()                      # removed, or the name holds another collection
            del _pipeline_threads[name]
        elif not thread.is_alive():
            del _pipeline_threads[name]     # crashed/finished: restart below
    for name, collection in live.items():
        if name not in _pipeline_threads:
            gone = threading.Event()
            thread = threading.Thread(target=_pipeline_worker,
                                       args=(collection, gone),
                                       name=f"pipeline-{name}", daemon=True)
            _pipeline_threads[name] = (thread, gone)
            _thread_identity[thread.name] = worker_shared._identity(collection)
            thread.start()


# ---- embed producers (docs/notes/scheduling.md §12) ------------------------
# One thread per collection feeds that collection's encoder gate, replacing
# the main loop's encoder rotation. Measured before (2026-09-19): the loop
# served the endpoints serially, so pubmed's fruitless turns (250 s in ten
# minutes, 0 documents) left gutenberg's GPU idle in 233 of 300 seconds with
# 78,178 documents waiting. A producer only feeds: selection, chunks, the
# held-rows read, the commit. Bundles and archives run on the pipeline
# thread. It stays at nice 0 while indexing and parsing sit below it.
_embed_producers: dict[str, tuple[threading.Thread, threading.Event]] = {}
#: the figures keeper's thread, started with the worker (`run_forever`)
_figures_keeper_thread: threading.Thread | None = None


#: the node's mode as an embed stream last read it: (monotonic when, stands down)
_stands_down_read: tuple[float, bool] | None = None
_stands_down_lock = threading.Lock()


def _embedding_stands_down(now: float | None = None) -> bool:
    """THE NODE'S MODE, READ BY THE PRODUCER ITSELF (München, 2026-12-02:
    the node paused, wikidata's producer selected 130 documents and deferred
    65 every 6 s, 73+ times, "0 texts in 0 request(s)"). `_paused` and
    `_acquire_only` are set by the main loop's round, which a long round
    holds back; the producer asks the one table every gate asks
    (node_state.runs: the run mode, the network choice, the profile).
    Unreadable: it stands down, as everywhere."""
    global _stands_down_read
    if worker_shared._paused.is_set() or worker_shared._acquire_only.is_set():
        return True
    # read at most every STANDS_DOWN_READ_S, by every stream of the process
    # (a TTL cache): the stream asks before each document it submits
    now = time.monotonic() if now is None else now
    got = _stands_down_read
    if got is not None and 0 <= now - got[0] < config.STANDS_DOWN_READ_S:
        return got[1]
    with _stands_down_lock:
        got = _stands_down_read
        if got is not None and 0 <= now - got[0] < config.STANDS_DOWN_READ_S:
            return got[1]
        try:
            down = not node_state.runs(node_state.worker_state(), node_state.EMBED)
        except Exception:   # noqa: BLE001 — an unreadable state runs nothing
            down = True
        _stands_down_read = (now, down)
        return down


def _producer_step(con, collection) -> bool:
    """One stream of this collection's embedding, or False when it has
    none to do now — switched off, unlicensed, its encoder failing its
    baseline, or its vector table under maintenance: each a deferral."""
    scope = db.get_scope(con)
    if scope["embed_mode"] not in collections_mod.EMBEDDING_MODES:
        return worker_shared._idle(f"embedding is off for it (embed_mode {scope['embed_mode']!r})", repeat=False)
    # THE GROW PROFILE'S TEXT BOX (07 §7.8 `embed_text`; operator, 2026-12-24:
    # "Embedding of text and images must be different check boxes"): unchecked,
    # no document is offered to the encoder and none is marked
    text_on, text_why = collections_mod.text_embed_of(worker_shared._live_collection(collection),
                                                      text_mode=scope["embed_mode"])
    if not text_on:
        return worker_shared._idle(text_why, repeat=False)
    if not worker_shared._license_allows(con, collection, "embedding"):
        return worker_shared._idle("its licence terms are not acknowledged")
    if not worker_acquire._vector_writes_allowed(collection, con):
        from ..store import vector_index
        return worker_shared._idle("its vector table is being rewritten (a compaction, or its first index "
                     "build): writers stand down until it ends" if vector_index.rewriting(collection)
                     else "its vector store is below the disk floor (said where it was measured)")
    if not _embedding_allowed(con, collection):
        return False                    # `_embedding_allowed` named why
    from ..engines import run_check
    recipe = collections_mod.recipe_for(collection)
    slots = max(config.EMBED_PLUGIN_SLOTS, recipe.concurrency)
    with dispatch.working_as(Level.CORPUS, collection.name):
        # ...and another collection's gate starting on this model ends the
        # stream at its next refill: what is in flight finishes and is
        # committed, and the next `_embedding_allowed` stands aside until the
        # gate ends (app/engines/run_check.py `gating_elsewhere`; München, 2026-11-11)
        return worker_embed._execute_stream(
            con, collection, recipe, slots=slots,
            keep_going=lambda: not _embedding_stands_down()
            and run_check.gating_elsewhere(collection) is None,
            may_go_on=lambda: _stream_may_go_on(con, collection, recipe))


def _stream_may_go_on(con, collection, recipe) -> bool:
    """At a stream's rollover (`_embed_parallel`): the checks `_producer_step`
    makes before a stream, made again — embedding still on, licensed, its
    vector writes allowed, its gate's verdict standing, the same recipe — so
    a stream that goes on across its deadline goes on only where a new one
    would start. Unreadable: it ends, and the next step decides as before."""
    try:
        live = worker_shared._live_collection(collection)
        mode = db.get_scope(con)["embed_mode"]
        return (mode in collections_mod.EMBEDDING_MODES
                and collections_mod.text_embed_of(live, text_mode=mode)[0]
                and worker_shared._license_allows(con, live, "embedding")
                and worker_acquire._vector_writes_allowed(live, con)
                and _embedding_allowed(con, live)
                and collections_mod.recipe_for(live) == recipe)
    except Exception:   # noqa: BLE001 — a check that cannot be made ends the stream
        return False


def _embed_producer(collection, gone: threading.Event) -> None:
    con = db.connect(collection)
    db.log_event(con, "info", "worker",
                 f"embed producer started for {collection.name!r}")
    try:
        while not worker_shared._stop.is_set() and not gone.is_set():
            if _embedding_stands_down():
                stats.recorder().set_backlog(collection.name, False)
                time.sleep(2)
                continue
            collection = worker_shared._live_collection(collection)
            try:
                worker_shared._idle_local.why = None
                if not _producer_step(con, collection):
                    stats.recorder().set_backlog(collection.name, False)
                    worker_embed._say_idle(con, collection)
                    time.sleep(config.WORKER_IDLE_SLEEP)
                else:
                    worker_embed._idle_said.pop(collection.name, None)   # the next idle is said afresh
            except Exception as e:   # noqa: BLE001 — a producer must outlive any stream
                stats.recorder().set_backlog(collection.name, False)
                if worker_deferrals.manifest_contended(e):
                    db.log_event(con, "warn", "embed",
                                 f"stream deferred — manifest busy ({e})")
                    time.sleep(2)
                    continue
                try:
                    db.log_event(con, "error", "embed",
                                 f"embed producer error:\n{traceback.format_exc()[:1200]}")
                except Exception:
                    print(traceback.format_exc()[:1200], flush=True)
                time.sleep(5)
        db.log_event(con, "info", "worker",
                     f"embed producer stopped for {collection.name!r}")
    finally:
        con.close()


def _sync_embed_producers(collections) -> None:
    """Reconcile producers with the collections that may embed: start one
    per new collection, stop the producer of a removed one (it finishes
    what it has in flight and commits it — invariant 2)."""
    live = {c.name: c for c in collections}
    for name in list(_embed_producers):
        thread, gone = _embed_producers[name]
        if name not in live or _thread_identity.get(thread.name) != worker_shared._identity(live[name]):
            gone.set()                      # removed, or the name holds another collection
            del _embed_producers[name]
        elif not thread.is_alive():
            del _embed_producers[name]      # crashed: restarted below
    for name, collection in live.items():
        if name not in _embed_producers:
            gone = threading.Event()
            thread = threading.Thread(target=_embed_producer, args=(collection, gone),
                                      name=f"embed-{name}", daemon=True)
            _embed_producers[name] = (thread, gone)
            _thread_identity[thread.name] = worker_shared._identity(collection)
            thread.start()


# --------------------------------------------------------------------------
# THE MODEL PASS: a step-sister's figures read between questions
# (docs/notes/step-read-stage.md; app/hold/model_pass.py, app/hold/read_stage.py)


def _join_pipeline_threads(timeout: float = 90.0) -> None:
    """Shutdown: each thread finishes its current document and exits (the
    stop event is checked between documents). The deadline is shared, and
    stragglers are daemon threads — a hung step cannot block SIGTERM's
    exit-0 contract past the container's grace period. ONE JOIN THAT RAISES
    NEVER SKIPS THE OTHERS (`_joined`): what it skipped would be abandoned
    mid-unit."""
    deadline = time.time() + timeout

    def left() -> float:
        return max(0.0, deadline - time.time())
    for thread, _ in list(_pipeline_threads.values()):
        _joined(thread.join, left)
    # the embed producers: what is in flight finishes (a long document stops
    # at its next slice) and is committed before the process exits
    for thread, _ in list(_embed_producers.values()):
        _joined(thread.join, left)
    # the model pass: a figure in flight finishes and is committed (its rename
    # is its mark), or, past the deadline, is abandoned unwritten and read again
    if worker_models._model_pass_thread is not None:
        _joined(worker_models._model_pass_thread.join, left)
    # the figures keeper: its child ends its request in flight on the stop
    # (exit 130), what was answered written
    if _figures_keeper_thread is not None:
        _joined(_figures_keeper_thread.join, left)
    # a run check's look runs on a thread of its own (app/engines/run_check.py `_Look`):
    # its gate asks the stop between slices and ends at the next one, keeping
    # nothing, its twin let go and its claim released
    from ..engines import run_check
    _joined(run_check.join_gates, left)
    # scans stop at their next ref and commit the batch so far; give them
    # the same deadline so that commit lands before the process exits
    with worker_scan._scan_lock:
        scans = list(worker_scan._scan_threads.values())
    for thread in scans:
        _joined(thread.join, left)
    # Corpus and archive fetches too. They were never joined: a SIGTERM
    # abandoned them as daemon threads mid-pass — a listing unstoppable
    # anyway, a claim row left behind for the next boot to wait out. Their
    # stops include `_stop` and every phase of a pass now honours it, the
    # listing included, so each ends at its unit (a truthful `.part`, the
    # claim released) inside this same deadline.
    with worker_acquire._acquire_lock:
        fetches = list(worker_acquire._acquire_threads.values())
    fetches += list(worker_acquire._archive_threads.values())
    for thread in fetches:
        _joined(thread.join, left)


#: a join of the shutdown that waits this long says so, naming its thread
#: (`_joined`): the stop that ran out its grace on 2026-12-12 said nothing of
#: the three scans it was waiting for
JOIN_SAID_S = 1.0


def _joined(join, left) -> None:
    """One join of the shutdown, within what is left of its deadline; what it
    raises is said, and the shutdown goes on to the next. A join that waited
    JOIN_SAID_S or more says for which thread, and whether it is still running."""
    began = time.monotonic()
    try:
        join(left())
    except Exception as e:   # noqa: BLE001 — the next join still runs
        print(f"[warn:worker] a join at shutdown raised {type(e).__name__}: {e}", flush=True)
    took = time.monotonic() - began
    if took >= JOIN_SAID_S:
        owner = getattr(join, "__self__", None)
        name = getattr(owner, "name", None) or getattr(join, "__qualname__", repr(join))
        alive = getattr(owner, "is_alive", None)
        still = "; still running, left to the exit" if callable(alive) and alive() else ""
        print(f"[info:worker] stop: waited {took:.1f} s for {name}{still}", flush=True)


def _apply_tier2_embed_mode(con, collection, reason: str, *, mode: str | None = None) -> None:
    """On restart, on add, and on a TOML edit the file wins (invariant 10):
    the Library's runtime override is replaced by the TOML's `embed_mode`
    (or the default when the TOML is silent), and the event log says so —
    an operator who flipped a mode from the UI sees why it changed back and
    where to make it permanent. The files are two: where EMBED MODE'S
    EMBEDDING CHOICE is in force for this collection (platform.toml's
    `[modes] embed_embedding`, `collections.desired_embed_mode`) the line
    says that instead. `mode` is the node's mode of use where the caller has
    just read it (`_apply_embedding_choice`)."""
    desired, choice = collections_mod.desired_embed_mode(collection, mode=mode)
    replaced = db.apply_desired_embed_mode(con, collection, desired)
    if replaced is not None:
        own = collection.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE
        if desired != own:
            db.log_event(con, "info", "control",
                         f"embed mode {replaced!r} -> {desired!r} on {reason}: {choice}")
            return
        source = (f"collections/{collection.name}.toml" if collection.embed_mode_default
                  else "the default — the TOML sets none")
        db.log_event(con, "info", "control",
                     f"embed mode {replaced!r} -> {desired!r} on {reason}: the "
                     f"file wins ({source}); the Library's override lasts until "
                     f"the next restart or TOML edit")


#: embed mode's embedding choice as the worker last applied it to the
#: collections ("local", "p2p", or None: each collection's own — any other
#: mode, or no choice made); `_UNREAD` before the first round
_UNREAD = object()
_embedding_choice_seen: list = [_UNREAD]


def _apply_embedding_choice(mode: str, collections, cons) -> list[str]:
    """EMBED MODE'S EMBEDDING CHOICE (operator, 2026-11-25: "In embed mode you
    can also choose local/p2p embedding"), acted on once a round beside the
    mode: where the choice IN FORCE changed — a switch into or out of embed
    mode, or `[modes] embed_embedding` edited (the page's edit needs no
    restart) — every collection that embeds a backlog has its desired embed
    mode applied again, and one line says who follows. The first read of a
    process writes nothing: the start has just applied every collection
    (`_apply_tier2_embed_mode`, "restart"), through the same resolution.
    Costs one comparison a round. Returns the collections it applied."""
    from ..store import platform_config
    try:
        choice = platform_config.seen().modes.embedding(mode)
    except Exception:   # noqa: BLE001 — a file that does not load: each collection's own
        choice = None
    if choice not in ("local", "p2p"):
        choice = None
    before = _embedding_choice_seen[0]
    if before == choice:
        return []
    _embedding_choice_seen[0] = choice
    if before is _UNREAD:
        return []
    said = dict(platform_config.EMBEDDING_LABELS).get(choice or "collection")
    reason = (f"embed mode's embedding choice ({said})" if choice
              else "embed mode's embedding choice no longer in force")
    applied = []
    for c in collections:
        own = c.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE
        if own not in collections_mod.BACKFILL_MODES or c.name not in cons:
            continue
        _apply_tier2_embed_mode(cons[c.name], c, reason, mode=mode)
        applied.append(c.name)
    worker_shared._node_line("control")(
        f"{reason}: {len(applied)} collection(s) that embed a backlog "
        f"{'follow it' if choice else 'are back at their own file'}"
        f"{': ' + ', '.join(applied) if applied else ''} "
        f"(off and on-demand collections keep their own word; p2p needs the collection shared)")
    return applied


def _sync_collections(all_collections, cons, last_discover, pipeline: bool = False):
    """Hot-reload collections each round: a collections/*.toml added or
    removed while the worker runs takes effect within one round — no restart.

    A new collection is boot-validated in isolation; failing validation
    skips it (logged, retried next round once the TOML is fixed) instead of
    crashing the worker. Removal closes the connection and stops ingestion;
    data on disk is untouched, matching the admin UI's removal semantics.
    Existing collections are refreshed by name (profile/acquire toggles
    apply immediately); renaming a collection's data PATHS mid-run is the
    one thing that still needs a restart.
    """
    # A MALFORMED FILE REFUSES ITS OWN COLLECTION, NEVER THE NODE. This is
    # invariant 1's rule ("the node keeps running its others") applied to
    # the other way a collection can be unrunnable. `load_all` RAISES on a
    # malformed file on purpose — a typo must not silently become the
    # default — and it is right to raise; what was wrong was this loop
    # letting the raise reach the round, where one collection's bad TOML
    # stopped every collection, pubmed's archive import included.
    #
    # Observed live 2026-09-12, while re-minting gutenberg: its file named
    # a Codex whose SHARD had been moved aside for the re-mint, and the
    # round loop logged a traceback every five seconds and served nothing.
    try:
        current = collections_mod.load_all()
    except Exception as e:                              # noqa: BLE001
        current, bad = collections_mod.load_all(skip_unreadable=True)
        for name, reason in bad:
            if _bad_toml_nagged.get(name) != reason:
                _bad_toml_nagged[name] = reason
                con = cons.get(name) or (next(iter(cons.values())) if cons else None)
                if con is not None:
                    db.log_event(con, "error", "worker",
                                 f"collection {name!r} is not served: {reason}"[:500])
        if not current and not bad:
            raise e
    else:
        _bad_toml_nagged.clear()
    known = {c.name for c in all_collections}
    now_names = {c.name for c in current}
    previous_by_name = {c.name: c for c in all_collections}
    # A NAME THAT NOW HOLDS ANOTHER COLLECTION leaves and joins again, its
    # handles closed first. 2026-10-27: `forget wikidata` then `rename
    # wikidata-p2 wikidata` between two rounds; the name never went missing,
    # so the worker kept seven connections and the lock of the deleted
    # manifest, wrote the old rows into the new collection's catalog index
    # and never discovered the new one (caches key on identity, not a name).
    current_by_name = {c.name: c for c in current}
    replaced = {n for n in known & now_names
                if worker_shared._identity(previous_by_name[n]) != worker_shared._identity(current_by_name[n])}
    # ...AND A NAME WHOSE MANIFEST FILE IS ANOTHER THAN THE ONE THIS LOOP
    # OPENED (2026-12-19): the same collection by its id, its manifest
    # replaced or made again since — a carry, a swap, a remake run on it
    # while it was paused. The loop kept its connection by name for the life
    # of the process: it read the file that left, logged into it, and at the
    # resume handed the stages a collection whose text-index, catalog and
    # vector handles were the old one's. It leaves and joins again the same
    # way, its handles closed first (`db.stale`: one stat per collection)
    refiled = {n for n in (known & now_names) - replaced
               if n in cons and db.stale(cons[n], current_by_name[n])}
    replaced |= refiled
    # BEFORE the change detection below, so the discovery it requests is
    # run by the pipeline thread against the NEW object and not the one
    # that thread was started with.
    worker_shared._publish_collections(current)

    # A config change that alters what the worker should DO with a
    # collection (license acknowledged, acquisition toggled, profile grown)
    # triggers an immediate discover+acquire pass — otherwise an ack
    # recorded via the UI would sit inert until the next interval scan.
    for kept in current:
        prev = previous_by_name.get(kept.name)
        if prev is None or kept.name not in cons or kept.name in replaced:
            continue
        # ...or its `share` turned, where that changes what embed mode's
        # embedding choice makes of it (p2p needs the collection shared:
        # `collections.desired_embed_mode`) — asked only when `share` moved
        shared_moved = getattr(prev, "share", False) != getattr(kept, "share", False)
        if prev.embed_mode_default != kept.embed_mode_default or (
                shared_moved and collections_mod.desired_embed_mode(prev)[0]
                != collections_mod.desired_embed_mode(kept)[0]):
            _apply_tier2_embed_mode(cons[kept.name], kept, "TOML edit")
            # switched to off: its encoders leave the preload set, still
            # loaded (nothing is unloaded for being idle, 2026-11-08)
            worker_publish._release_embedder(kept, cons[kept.name], "the switch")
        if prev.acquire_enabled != kept.acquire_enabled:
            worker_acquire._apply_acquire_switch(cons[kept.name], prev, kept)     # a fetch in flight ends at its unit
        if getattr(prev, "fetch", None) != getattr(kept, "fetch", None):
            worker_acquire._apply_fetch_change(cons[kept.name], prev, kept)       # ...and starts again under the new values
        if prev != kept:
            _recheck_shares(prev, kept, current)
        if (prev.acquire_enabled, prev.license_ack, prev.profile,
                prev.extras, prev.peer_source, prev.snapshot) != \
                (kept.acquire_enabled, kept.license_ack, kept.profile,
                 kept.extras, kept.peer_source, kept.snapshot):
            # `snapshot`: the run of a dated-dump origin it holds moved (an
            # update by cadence, app/hold/update.py; 02 §2.7 amended
            # 2026-11-17) — its files are scanned now, not at the interval
            db.log_event(cons[kept.name], "info", "worker",
                         f"collection {kept.name!r} config changed "
                         f"(acquire/license/profile/extras/peer"
                         + (f"; run {prev.snapshot} -> {kept.snapshot}" if prev.snapshot != kept.snapshot
                            else "") + ") — re-discovering")
            if pipeline:
                worker_acquire._request_discovery(kept.name, "config-changed")
            else:
                worker_acquire._discover(cons[kept.name], kept, "config-changed")
            last_discover[kept.name] = time.time()
        if (prev.embed_slices, prev.embed_select) != (kept.embed_slices, kept.embed_select):
            # WHAT THE ENCODER SPENDS ON changed (07 §7.8 `embed_slices`,
            # `embed_select`: the Library's grow dialog, `hold config apply`).
            # Their passes run after a scan (_scan_only) and the pipeline
            # waits for them meanwhile (`slice_scope.ready`), so the scan is
            # asked for NOW: left to the interval (DISCOVER_INTERVAL_MIN,
            # 360 min by default) the collection would stand still for hours.
            # A plain scan, no fetch; one per edit, never per round
            db.log_event(cons[kept.name], "info", "worker",
                         f"collection {kept.name!r}: what is embedded changed — "
                         f"scanning to apply it")
            if pipeline:
                worker_acquire._request_discovery(kept.name, "embed choice changed", acquire=False)
            else:
                worker_acquire._scan_only(cons[kept.name], kept, "embed choice changed")
                last_discover[kept.name] = time.time()

    for name in sorted(replaced):
        if name in worker_shared._locks:
            # run by this node now: its threads end their unit and its lock is
            # given back BEFORE its handles close (`_hold_locks` does the same
            # for one that left), and taken again on what is there now. Kept,
            # the lock was the old folder's and the new one ran under none; and
            # the add below read this node's own holding as another writer's
            retire_collection(name)
        _leave(name, cons, current, previous_by_name, last_discover,
               "re-opened: its manifest file is not the one that was open (replaced or made again)"
               if name in refiled else "replaced by another collection")
    known -= replaced

    joining = [c for c in current if c.name not in known]
    # read AFTER the files: her pause is written before her file appears
    unborn = _unborn_paused(joining, node_state.peek(node_state.paused_collections, set(), error=None)
                            if joining else set())
    for added in joining:
        # A re-added collection must not inherit a set stop event, or its
        # acquire/archive threads return "stopped" instantly and silently
        # forever — `_archive_worker` logs nothing on an empty fetch, so it
        # would fail invisibly.
        worker_acquire._gone.pop(added.name, None)
        # ANOTHER WRITER HOLDS IT: not opened, not even its manifest, until it
        # lets go (07 §7.7). 2026-10-13: `dev carry` held normattiva-1861 and
        # had removed its empty manifest to put the carried one in place; this
        # loop opened the collection two seconds later, `db.connect` created a
        # fresh empty manifest, the carry took it for its own earlier copy,
        # and 318,349 documents' parse, index and embed marks were lost. Not
        # added this round; the next round asks again.
        from app.hold import lock as lock_mod
        held_by = lock_mod.holder(Path(added.manifest_path).parent)
        if held_by is not None:
            if _lock_nagged.get(added.name) != str(held_by) and cons:
                _lock_nagged[added.name] = str(held_by)
                db.log_event(next(iter(cons.values())), "info", "worker",
                             f"new collection {added.name!r} not opened this round: "
                             f"{held_by.get('what') or 'another writer'} holds it")
            continue
        if added.name in unborn:
            if _lock_nagged.get(added.name) != "unborn" and cons:
                _lock_nagged[added.name] = "unborn"
                db.log_event(next(iter(cons.values())), "info", "worker",
                             f"new collection {added.name!r} not opened: paused, and no manifest "
                             f"yet (opened once it is resumed)")
            continue
        try:
            spaces.validate_boot([added])
        except (spaces.BootValidationError, collections_mod.NoEncoder) as e:
            if cons:
                db.log_event(next(iter(cons.values())), "error", "worker",
                             f"new collection {added.name!r} failed boot "
                             f"validation — skipped until fixed: {e}"[:500])
            continue
        try:
            cons[added.name] = db.connect(added)
        except db.NoManifest as e:
            # its folder went between the list and here (a connection makes
            # none): not opened this round, the next reads the list again
            if _lock_nagged.get(added.name) != "no folder" and cons:
                _lock_nagged[added.name] = "no folder"
                db.log_event(next(iter(cons.values())), "info", "worker",
                             f"new collection {added.name!r} not opened: {e}"[:500])
            continue
        db.ensure_browse_index(cons[added.name])
        db.ensure_live_index(cons[added.name])
        db.drop_catalog_fts(cons[added.name])
        _apply_tier2_embed_mode(cons[added.name], added, "add")
        db.log_event(cons[added.name], "info", "worker",
                     f"collection {added.name!r} added — discovering")
        stale = bundle_ledger.sweep_stale(cons[added.name])
        if stale:
            db.log_event(cons[added.name], "warn", "bundle",
                         f"{len(stale)} stale bundle import(s) swept")
        if pipeline:
            worker_acquire._request_discovery(added.name, "added")
        else:
            worker_acquire._discover(cons[added.name], added, "added")
        last_discover[added.name] = time.time()

    for gone in sorted(known - now_names):
        _leave(gone, cons, current, previous_by_name, last_discover,
               "removed — ingestion stopped, data kept")

    # the files applied: an annotations collection added or adopted is
    # looked at by the claim index keeper now, not at its next interval
    worker_maintain._poke_claim_index()
    return [c for c in current if c.name in cons]


def _unborn_paused(collections, paused: set[str] | None) -> set[str]:
    """The collections NOT OPENED: paused, with no manifest yet (München,
    2026-12-04, case J's neuris-nemo-1024). `db.connect` CREATES a manifest,
    and a paused collection is one the node is not running (07 §7.7): a
    sister's `new` pauses her before her file appears and carries her
    sister's manifest in while she is paused. The worker opened her anyway,
    made an empty manifest and kept it open; the carry replaced that stray
    under the open connection, and its copy read 0 documents through the
    stray's -wal and -shm (sqlite.org/howtocorrupt.html §2.4: a database
    file unlinked while in use). Opened once she is resumed, as one another
    writer holds is once it lets go. `paused` None (the node's store did not
    read): every collection with no manifest waits a round."""
    return {c.name for c in collections
            if (paused is None or c.name in paused) and not Path(c.manifest_path).exists()}


def _leave(gone: str, cons, current, previous_by_name, last_discover, why: str) -> None:
    """A collection the worker stops holding: its threads signalled, its
    handles (manifest, text index, catalog, vectors) closed and forgotten."""
    db.log_event(cons[gone], "info", "worker", f"collection {gone!r} {why}")
    # its embedders leave the card when no held collection names them
    worker_publish._sweep_unheld_embedders(current, cons[gone])
    # Signal the byte-moving threads HERE, not at _sync_pipeline_threads:
    # that runs later in the round and not at all in non-pipeline mode or
    # while the node is paused. Waking the transfer manager is required
    # too — a thread parked in the token bucket or on an endpoint slot
    # checks the predicate only after its wait returns, so setting the
    # event without the wake is inert for the whole wait cap.
    worker_acquire._gone_event(gone).set()
    try:
        get_manager().wake_all()
    except Exception:   # noqa: BLE001 — never let telemetry stop a removal
        pass
    for table in (worker_acquire._acquire_threads, worker_acquire._acquire_done, worker_acquire._archive_threads,
                  worker_acquire._archive_log_state, worker_acquire._archive_last_kick, worker_shared._sizing_names,
                  worker_shared._license_nagged, worker_acquire._profile_nagged, _pipeline_idle_log):
        table.pop(gone, None)
    # ...and what waited to fetch it again: a collection made again under this
    # name owes none of it (`_gone.pop` at re-add, the same lesson)
    with worker_acquire._acquire_lock:
        for table in (worker_acquire._claim_retries, worker_acquire._rearm_reason, worker_acquire._retry_reason, worker_acquire._episodes):
            table.pop(gone, None)
        worker_acquire._paused_waiting.discard(gone)
        worker_acquire._paused_aborts.discard(gone)
    worker_acquire._own_pauses.pop(gone, None)
    # its index and vector handles, keyed on paths a re-created collection
    # of the same name reuses (normattiva, 2026-10-13: 244 fts errors)
    left = previous_by_name.get(gone)
    if left is not None:
        from ..store import catalog as catalog_mod, fts as fts_mod
        from ..engines import embeddings as embeddings_mod
        fts_mod.forget(left.fts_dir)
        # a shared text index that went with its last member (app/hold/text_index.py)
        fts_mod.forget_missing()
        catalog_mod.forget(left)
        embeddings_mod.forget(left)
    cons[gone].close()
    del cons[gone]
    last_discover.pop(gone, None)
    worker_acquire._take_discovery_request(gone)   # never scan a removed collection


#: the mode the main loop last acted on, for `_say_mode`
_mode_seen: list[str | None] = [None]


def _say_mode(state: str) -> None:
    """ONE LINE when the mode the worker acts on changes, and at its first
    read (2026-10-23: the node set seed-only at 12:25 and the worker's log
    had no line saying whether the worker ever read it — the question an
    operator who needs the GPU asks first)."""
    if _mode_seen[0] == state:
        return
    before, _mode_seen[0] = _mode_seen[0], state
    runs = sorted(node_state.MODE_RUNS.get(state, frozenset()))
    said = "read" if before is None else f"{before} -> {state}"
    worker_shared._node_line("control")(f"node mode {said}: runs {', '.join(runs) if runs else 'nothing'} "
                          f"(read from {node_state.path()})")


_profile_watch: list = []


def _say_profile() -> None:
    """ONE LINE when the node profile in force changes — above all when its
    mode suspends processing and when it lets it run again (operator,
    2026-11-02: "suspend processing during the quiet time frames"): "profile
    quiet: processing suspended until 08:00 (downloads, seeding and searches
    go on)". The gates themselves read it through `node_state.runs`."""
    from ..store import cpu_limit
    if not _profile_watch:
        _profile_watch.append(cpu_limit.Watch(worker_shared._node_line("control")))
    try:
        _profile_watch[0].limit()
    except Exception:   # noqa: BLE001 — a log line never stops the round
        pass


#: how long the exit waits for the shelf mover's copy to stop at its block
SHELF_STOP_WAIT_S = 30.0


#: how long a stopping worker waits for the resident keeper to give its pins
#: back (each unpin is bounded by model_pins.CALL_TIMEOUT_S); one it did not
#: finish is restored by the next boot's reconcile
RESIDENT_STOP_WAIT_S = 30.0


def _move_node_control(node_con, loaded) -> None:
    """Boot: carry the node's control state out of the collection manifests
    into state/node.sqlite (app/store/node_state.py). A no-op once moved.

    The manifests are offered in the order the WEB wrote to — `loaded`
    unfiltered, boot refusals included, because the web never knew about
    them — so what moves is the operator's last click. With no collection
    at all the web wrote to the fallback manifest, offered alone. Each is
    opened on its own, and one that cannot be opened is never the boot's
    end — but it is KEPT in the order as a gap (`None`), because its place
    is what tells `adopt_legacy` that a later sibling's copy must not win
    (fail closed)."""
    legacy: list = []
    for c in (loaded or [None]):
        try:
            legacy.append(db.connect(c))
        except Exception as e:   # noqa: BLE001 — see the docstring
            print(f"node control: cannot open {getattr(c, 'name', 'the default manifest')} "
                  f"to move from ({type(e).__name__}: {e})", flush=True)
            legacy.append(None)
    try:
        move = node_state.adopt_legacy(node_con, legacy)

        def _say(level: str, message: str) -> None:
            try:                                   # the node's own log (state/node.sqlite)
                from contextlib import closing as _closing
                with _closing(db.control()) as log:
                    db.log_event(log, level, "worker", message)
            except Exception:   # noqa: BLE001 — said on stdout at least
                print(f"[{level}:worker] {message}", flush=True)

        if move.adopted:
            _say("info", "node control moved to state/node.sqlite (07 §7.8): "
                 + ", ".join(f"{k}={v!r}" if k == db.WORKER_STATE_KEY else k
                             for k, v in sorted(move.adopted.items())))
        if move.blocked:
            _say("warn", f"node control NOT moved for {', '.join(move.blocked)}: a "
                 f"manifest ahead of every copy could not be read, and it may hold "
                 f"the operator's last setting. Nothing was deleted; the next boot "
                 f"tries again, and a click in the Library settles it now")
        # A node that has never recorded a state defaults to 'paused'
        # (db.worker_state), which stops every collection. The default is
        # right; being SILENT about it is not — it has twice read as "the
        # node is broken, nothing logs".
        # THE QUERY LOG TOO, once (operator, 2026-11-28, choice A): out of
        # every manifest it followed the first collection into
        moved = node_state.adopt_query_log(node_con, legacy)
        if moved is not None:
            _say("info", f"query log moved to state/node.sqlite: {moved} question(s) "
                         f"from the manifests (their copies stay, unread)")
        elif db.get_control(node_con, node_state.QUERY_LOG_MOVED_KEY) is None:
            _say("warn", "query log NOT moved to state/node.sqlite: a manifest could not be "
                         "read; nothing was copied, and the next boot tries again")
        if db.get_control(node_con, db.WORKER_STATE_KEY) is None:
            _say("warn", f"the node has no {db.WORKER_STATE_KEY} in "
                 f"state/node.sqlite, so it is PAUSED by default and will "
                 f"process nothing until one is set (the Library's mode buttons)")
    finally:
        for con in legacy:
            if con is not None:     # a gap: never opened
                con.close()


#: how often the job runner looks for a queued job while idle
JOB_POLL_S = 2.0
#: how long a stopping worker waits for the job in hand: a create's encoder
#: call cannot be cut, and one not done by then is queued again at the next
#: start (app/node/jobs.py) — the pipeline joins keep the rest of the grace period
JOB_STOP_WAIT_S = 20.0
#: api_commands.KILL_AFTER_S and a margin: the command thread requeues its
#: job after the child has gone, which this waits for.
COMMAND_STOP_WAIT_S = 75.0
#: scheduled_checks.STOP_GRACE_S (the check's own SIGTERM grace) and its 1 s poll
CHECK_STOP_WAIT_S = 35.0
#: how often finished jobs are swept
JOB_SWEEP_S = 600.0


def _job_runner() -> None:
    """The work the web process queues because it holds no private key
    (app/node/jobs.py; operator, 2026-09-29): creating a collection and
    exporting a bundle. Its own thread, not the round loop: a create embeds
    the calibration set, which takes minutes. Deferral is not failure — a
    busy store is waited out; only the job's own refusal fails it."""
    from . import jobs
    con = jobs.connect()
    swept = 0.0
    try:
        while not worker_shared._stop.is_set():
            try:
                if time.time() - swept > JOB_SWEEP_S:
                    jobs.sweep(con)
                    swept = time.time()
                done = jobs.run_next(con, node_state.worker_state(con),
                                     log=lambda m: print(m, flush=True))
            except sqlite3.Error:
                worker_shared._stop.wait(JOB_POLL_S)
                continue
            except Exception:                           # noqa: BLE001
                # the thread must outlive what it runs, or no job runs again
                print("[error:jobs] node: " + traceback.format_exc()[:1500], flush=True)
                worker_shared._stop.wait(JOB_POLL_S)
                continue
            if done is None or done.state == jobs.QUEUED:
                worker_shared._stop.wait(JOB_POLL_S)
    finally:
        con.close()


def _register_stack_dump() -> bool:
    """SIGUSR1 prints every thread's stack to stderr and the worker goes on
    — the same instrument `louise` (the CLI) carries: a worker at 98 % CPU
    with the GPU idle could not say where it was, and a SIGUSR1 would have
    KILLED it (Perugia, 2026-10-20; no py-spy in the image). `chain=False`:
    chained, the default action ran after the dump and terminated the
    process (exit 138; Perugia, 2026-10-19). Never a reason not to start."""
    # ...and SIGUSR2 prints EVERY thread by name, no cap (app/format/stack_dump.py:
    # faulthandler prints 100, and the worker ran 408 threads, 2026-12-04)
    from ..format import stack_dump
    stack_dump.register()
    if not hasattr(signal, "SIGUSR1"):
        return False
    try:
        import faulthandler
        faulthandler.register(signal.SIGUSR1, all_threads=True, chain=False)
        return True
    except (ValueError, OSError, AttributeError, RuntimeError):
        return False


@_ends_stop_watch
def run_forever():
    # open files: the soft limit raised to the hard one (app/format/fdlimit.py;
    # 2026-11-11, the worker met 1024 of its 524288)
    from ..format import fdlimit
    fdlimit.raise_soft()
    # the worker's role for the vector store: one bounded Lance Session for
    # every table it opens (app/engines/embeddings.py `use_worker_caches`)
    embeddings.use_worker_caches()
    signal.signal(signal.SIGTERM, _handle_sigterm)
    signal.signal(signal.SIGINT, _handle_sigterm)
    # a hangup too: rsync leads its own session (transport_rsync), so a
    # worker run from a terminal that goes away would otherwise die by the
    # default SIGHUP and leave rsync writing with nobody to stop it
    signal.signal(signal.SIGHUP, _handle_sigterm)
    _register_stack_dump()
    # A PROCESS ONE THREAD HOLDS LEAVES BY ITSELF (app/format/deadman.py; the node,
    # 2026-11-24: 21 minutes in one regex call, restarted by hand), and what
    # it was parsing in its own process is known to its successor
    # (app/engines/parse_journal.py), which then parses that document elsewhere
    from ..format import deadman
    from ..engines import parse_journal
    deadman.arm(who="the worker")
    parse_journal.start(config.louise_root() / "state")
    # ...and its OWN MEMORY, every second, where its guard reads it when the
    # kernel has killed it (app/format/memory_trace.py; the fourth hold, 13:48:21Z)
    from ..format import memory_trace
    threading.Thread(target=memory_trace.watch, args=(worker_shared._stop, config.louise_root() / "state"),
                     name="memory-trace", daemon=True).start()
    _start_stop_watch()
    _start_oom_watch()
    from . import jobs
    from ..engines import run_check
    all_collections = collections_mod.load_all()
    # the record of which kept statements THIS start has re-checked, which
    # the web process reads before it relies on one (run_check); emptied
    # now, before any stage runs — and after the first read of the node's
    # files, so a start that fails there writes nothing
    run_check.publish_rechecks()
    # Before anything reads it: the node state leaves the manifests for
    # state/node.sqlite, from the UNFILTERED list the web wrote to.
    node_con = node_state.connect()
    # a paused collection with no manifest yet is not opened (`_unborn_paused`)
    unborn = _unborn_paused(all_collections, node_state.paused_collections(node_con))
    for name in sorted(unborn):
        print(f"[info:worker] {name}: paused, and no manifest yet: not opened until it is resumed",
              flush=True)
    all_collections = [c for c in all_collections if c.name not in unborn]
    # ...nor one ANOTHER WRITER HOLDS that has no manifest (2026-12-19): the
    # add path asks who holds a collection before it opens it (2026-10-13:
    # `dev carry` had removed the manifest to put the carried one in place,
    # the worker made an empty one and 318,349 documents' marks were lost);
    # the start did not, and a restart in that window made the same stray.
    # Left out here, it joins by `_sync_collections` once the writer lets go
    from app.hold import lock as _lock_mod
    being_made = {c.name for c in all_collections
                  if not Path(c.manifest_path).exists()
                  and _lock_mod.holder(Path(c.manifest_path).parent) is not None}
    for name in sorted(being_made):
        print(f"[info:worker] {name}: another writer holds it and it has no manifest yet: "
              f"not opened until that writer lets go", flush=True)
    all_collections = [c for c in all_collections if c.name not in being_made]
    _move_node_control(node_con, all_collections)
    # no encoder check runs before this worker does: one a killed worker
    # left published is not shown as running (app/engines/run_check.py `_announce`)
    try:
        node_state.clear_all_gates()
    except Exception as e:   # noqa: BLE001 — the cards may show a stale check; nothing else depends on it
        print(f"[warn:gate] the running checks could not be cleared: {e}", flush=True)
    # Invariant 1: a space mismatch refuses THAT collection, not the node.
    refused = spaces.refuse_boot(all_collections)
    if refused:
        names = {c.name for c, _ in refused}
        for c, reason in refused:
            print(f"NOT SERVED: {c.name}: {reason}", file=sys.stderr)
        all_collections = [c for c in all_collections if c.name not in names]

    # A SISTER READING HER SISTER'S TEXT INDEX (app/hold/text_index.py, the static
    # share): each placement CHECKED here, before any stage — nothing moved,
    # copied or reset; one that no longer holds is withheld, said
    try:
        text_index.settle(collections_mod.louise_root() / "collections", all_collections,
                          log=lambda m: print(f"[info:text-index] {m}", flush=True))
    except Exception as e:   # noqa: BLE001 — every collection keeps the index it had
        print(f"[warn:text-index] not settled ({type(e).__name__}: {e}); every collection "
              f"keeps the index it had", flush=True)

    # ONE COLLECTION WHOSE FOLDER IS NOT THERE NEVER STOPS THE START
    # (2026-12-19): forgotten between the list above and here — a connection
    # makes no folder (`db.FolderGone`) — it is not opened, said; the others
    # start, and it joins by `_sync_collections` if it is there again
    cons = {}
    for c in list(all_collections):
        try:
            cons[c.name] = db.connect(c)
        except db.NoManifest as e:
            print(f"[info:worker] {c.name}: not opened at the start: {e}", flush=True)
            all_collections = [x for x in all_collections if x.name != c.name]
    worker_shared._publish_collections(all_collections)

    for c in all_collections:
        db.log_event(cons[c.name], "info", "worker", "worker started")
        db.ensure_browse_index(cons[c.name])
        # before any thread of the collection starts: the one-time build holds
        # the manifest's write lock for its minutes, which no writer then waits on
        db.ensure_live_index(cons[c.name])
        db.drop_catalog_fts(cons[c.name])
        _apply_tier2_embed_mode(cons[c.name], c, "restart")
        if c.embed is None:
            db.log_event(cons[c.name], "info", "worker",
                         f"no [encoder] in collections/{c.name}.toml — name "
                         f"one there; `louise hold config show {c.name}` prints "
                         f"what the node resolves")
        # An import interrupted by a previous kill left a row mid-flight. It
        # needs no compensation — the importer clears embed_done before
        # touching Lance, so _next_book re-queues the document — but the row
        # must not stay 'applying' forever.
        stale = bundle_ledger.sweep_stale(cons[c.name])
        if stale:
            db.log_event(cons[c.name], "warn", "bundle",
                         f"{len(stale)} bundle import(s) interrupted by a previous "
                         f"shutdown; affected documents will be re-embedded")
    sched.scheduler().configure(
        base_quantum_s=config.SCHED_QUANTUM_S,
        floor_cap_s=config.SCHED_FLOOR_CAP_S,
        # the minimum efficient unit is a measurement, not a setting
        learn_floor=True)
    # This process's model requests are background work unless they say
    # otherwise: a sample proof or a check stands aside for a person too
    # (docs/notes/scheduling.md §12).
    dispatch.set_default_level(Level.CORPUS)
    threading.Thread(target=worker_publish._stats_publisher, name="stats-publisher",
                     daemon=True).start()
    # the card's record, second by second (app/rage/card_record.py): its busy
    # time from the GPU probe, the gates' served time, the gaps. Telemetry
    # on its own thread; nothing to record without a probe
    if config.GPU_PROBE_URL:
        card = card_record.CardRecorder(config.GPU_PROBE_URL, card_record.directory())
        threading.Thread(target=card.run, args=(worker_shared._stop,), name="card-record",
                         daemon=True).start()
    # the vector index maintainer: its own thread, so an hour-long build or
    # a compaction never idles a pipeline thread or the GPU loop
    threading.Thread(target=worker_maintain._index_maintainer, name="index-maintainer",
                     daemon=True).start()
    # the fetches a question asks for (app/ask/history.py): first in line
    threading.Thread(target=_history_server, name="history-requests", daemon=True).start()
    # the annotations collections' derived state: the workspaces a stopped
    # create left, and a large snapshot's claim index (`_claim_index_keeper`)
    threading.Thread(target=worker_maintain._claim_index_keeper, name="claim-index", daemon=True).start()
    # the update by cadence, at night, one collection at a time (`_update_keeper`)
    threading.Thread(target=worker_maintain._update_keeper, name="update-keeper", daemon=True).start()
    # the figures keeper: each collection's images embedded as its text is,
    # one collection at a time (app/node/worker_figures.py; operator, 2026-12-24)
    global _figures_keeper_thread
    _figures_keeper_thread = threading.Thread(target=worker_figures._figures_keeper, name="figures-keeper",
                                              daemon=True)
    _figures_keeper_thread.start()
    # the work the web queues because it holds no private key (app/node/jobs.py);
    # what a stopped worker left running is queued again first
    requeued = jobs.requeue_running(node_con)
    if requeued:
        print(f"[info:jobs] node: job(s) {requeued} interrupted by the last stop "
              f"are queued again", flush=True)
    # deposit writes queued by the LocalAGI routes (app/node/jobs.py DEPOSIT): their
    # own thread, so an agent's memory never waits behind a create
    from . import jobs as jobs_mod
    threading.Thread(target=jobs_mod.serve_deposits, args=(worker_shared._stop,),
                     kwargs={"log": lambda m: print(m, flush=True)},
                     name="deposits", daemon=True).start()
    # any command POSTed to its route (07 §7.4, app/surfaces/api_commands.py): one at
    # a time, on a thread of its own — a records build must not hold a create
    command_thread = threading.Thread(target=jobs_mod.serve_commands, args=(worker_shared._stop,),
                                      kwargs={"log": lambda m: print(m, flush=True)},
                                      name="commands", daemon=True)
    command_thread.start()
    # a deposit collection's URL sources (06 §6.7): their own thread, since a
    # sitemap is many pages and a clone takes minutes
    from ..hold import sources as sources_mod
    threading.Thread(target=sources_mod.serve, args=(worker_shared._stop,),
                     kwargs={"log": lambda m: print(m, flush=True)},
                     name="sources", daemon=True).start()
    # the members a collection's file asks for and the SHARD lacks, by
    # torrent from the peers that serve them (04 §4.3; app/share/transport.py):
    # its own thread, since a metadata wait is bounded by minutes
    # the pins a killed worker left are restored before anything embeds, and
    # what was found is said (app/engines/model_pins.py; bounded by its timeouts)
    model_pins.set_worker()
    # a person's question: the corpus pins go and the corpus encoders are
    # unloaded while it holds the card (operator, 2026-11-09:
    # docs/notes/ask-card-workflow.md; app/ask/question_card.py) — at the first
    # corpus request that stands aside, and from the watcher whether or not
    # one runs (an idle preloaded encoder holds the card as much as a busy one)
    from app.rage import dispatch as _dispatch
    from app.ask import question_card
    question_card.set_log(model_pins.node_event)
    _dispatch.on_stand_aside(question_card.on_question)
    # ... and when the question is over, in embed mode, the card goes back to the embedders before the
    # work resumes (operator, 2026-12-17: "In embed mode the embedders have the priority")
    _dispatch.on_stand_aside_end(question_card.after_question)
    threading.Thread(target=question_card.watch, args=(worker_shared._stop.is_set,), name="question-watch",
                     daemon=True).start()
    # MADLAD's slots, the platform file's `[translate] slots` (app/engines/translate_slots.py)
    from app.engines import translate_slots
    threading.Thread(target=translate_slots.reconcile, args=(worker_shared._stop.is_set,),
                     kwargs={"log": model_pins.node_event, "sleep": worker_shared._stop.wait},
                     name="translate-slots", daemon=True).start()
    try:
        model_pins.reconcile(boot=True)
    except Exception:   # noqa: BLE001 — a safeguard, never a boot blocker
        pass
    # ONE CHAT MODEL ON THE CARD AT A TIME (operator, 2026-12-14): the served
    # file of each chat model platform.toml names, a line for any outside the
    # group (app/engines/chat_group.py); off the boot's thread, an HTTP read each
    from app.engines import chat_group
    threading.Thread(target=chat_group.say_outside, args=(worker_shared._node_line("models"),),
                     name="chat-group", daemon=True).start()
    # the runs of collections that hold vectors and do not embed here,
    # settled for search (03 §3.3; `_settle_runs_for_search`)
    threading.Thread(target=worker_publish._settle_runs_for_search, name="settle-runs", daemon=True).start()
    # every model Ask uses, preloaded and not pinned (app/engines/resident.py; a
    # trial, operator 2026-11-08)
    resident_thread = None
    if os.getenv("LOUISE_RESIDENT", "1") != "0":
        resident_thread = threading.Thread(target=worker_publish._resident_keeper, name="resident", daemon=True)
        resident_thread.start()
    # 07 §7.8 "all p2p", the publishing half: the open parts whose vectors
    # this node holds, bundled and announced as the embed stage finishes
    # them (`_publisher`); its own thread, a pass is minutes of IO and hashing
    threading.Thread(target=worker_publish._publisher, name="publisher", daemon=True).start()
    # 07 §7.8 `state`, the bytes (operator, 2026-12-07, "C"): an offline
    # collection's folder to the archive root and back, a box's indexes
    # pruned, in the background (app/hold/shelf_mover.py); its own thread, a move
    # is minutes to hours of copying, one collection at a time
    from ..hold import shelf_mover
    shelf_thread = threading.Thread(target=shelf_mover.loop, args=(worker_shared._stop, worker_shared._node_line("shelf")),
                                    name="shelf-mover", daemon=True)
    shelf_thread.start()
    # 03 §3.2: the plan, once per cadence per collection, in a child process,
    # one at a time (app/node/scheduled_checks.py)
    from . import scheduled_checks
    check_thread = threading.Thread(target=scheduled_checks.loop, args=(worker_shared._stop, worker_shared._node_line("check")),
                                    name="scheduled-checks", daemon=True)
    check_thread.start()
    from ..share import transport as share_transport
    threading.Thread(target=share_transport.loop, args=(worker_shared._stop,),
                     kwargs={"log": lambda m: print(f"{time.strftime('%H:%M:%S')} [node info:share] {m}", flush=True),
                             # record shards promoted: a plain scan, at once (9f)
                             "on_promoted": lambda name: worker_acquire._request_discovery(name, "members promoted",
                                                                            acquire=False),
                             # a pause, a freeze or the mode thrown WHILE a beat runs ends
                             # that collection's intake at its unit (2026-12-18)
                             "stop_for": _intake_stop},
                     name="share-fetch", daemon=True).start()
    job_thread = threading.Thread(target=_job_runner, name="jobs", daemon=True)
    job_thread.start()
    pipeline = bool(config.WORKER_PIPELINE_THREADS)
    # the frozen set before the first discovery: a frozen collection's
    # startup discovery fetches and scans nothing (07 §7.3 `node freeze`)
    worker_shared._sync_frozen(node_con)
    with worker_shared._frozen_lock:
        worker_shared._catch_up_owed.clear()              # a boot is no unfreeze: the startup discovery runs anyway
    # restart = new documents are considered. With pipeline threads this is
    # QUEUED rather than run here: scanning five collections serially before
    # the loop starts meant nothing processed at all until the slowest scan
    # finished (minutes, at 19M-document collections).
    # ...and, since 2026-12-22, the corpus is WALKED only where its walk is
    # due (`worker_acquire.walk_due`: its cycle, or what a fetch landed), and
    # a made collection's source is not asked between two cycles: a restart
    # fetches only what is still being made — the deploy's bunch of seven
    # walks at once (19:12-19:46Z, one of 933,268 units in 827 s) is not paid
    # at every deploy
    for c in all_collections:
        why = worker_acquire.discovery_reason(cons[c.name], c, "startup")
        if why is None:
            continue                # made, and its cycle not due: nothing asked
        if pipeline:
            worker_acquire._request_discovery(c.name, why)
        else:
            worker_acquire._discover(cons[c.name], c, why)

    last_discover = worker_scan._last_discover
    last_discover.update({c.name: time.time() for c in all_collections})
    last_idle_log: dict[str, float] = {}
    # THE NODE'S OWN LOG AND TELEMETRY: state/node.sqlite (`db.control`;
    # operator, 2026-11-28, choice A) — never the first collection's
    # manifest, which a damaged header (EUR-Lex5.next's) took down with it
    control_con = db.control()
    worker_shared._main_loop_live.set()

    while not worker_shared._stop.is_set():
        try:
            all_collections = _sync_collections(all_collections, cons, last_discover,
                                                 pipeline=pipeline)
            # 07 §7.7: the lock of every collection the node runs; one the operator
            # paused or another writer holds is not run this round
            active = _hold_locks(all_collections,
                                 node_state.paused_collections(node_con), cons)
            # the step-sisters' read stage (the model pass), in every run mode:
            # the pass stands aside by its own rules (`_reader_stands_down`)
            try:
                worker_models._sync_model_pass(active)
            except Exception as e:   # noqa: BLE001 — never the round's end
                print(f"[warn:read] the model pass was not synced: {type(e).__name__}: {e}", flush=True)
            # the figures keeper: images embedded by the worker as text is
            # (app/node/worker_figures.py; operator, 2026-12-24)
            try:
                worker_figures._sync_figures_keeper(active)
            except Exception as e:   # noqa: BLE001 — never the round's end
                print(f"[warn:figures] the figures keeper was not synced: {type(e).__name__}: {e}", flush=True)
            # the frozen set, once a round, as the pause is (07 §7.3 `node freeze`)
            worker_shared._sync_frozen(node_con)
            worker_acquire._finish_completed_acquires(cons, all_collections, last_discover,
                                        pipeline=pipeline)
            if not all_collections:
                time.sleep(config.WORKER_IDLE_SLEEP)
                continue
            # Tier-3 "boost bandwidth tonight" reaches the byte-moving process
            # here: the web process writes it to state/node.sqlite, the worker
            # applies it. Re-read each round so it takes effect within one
            # document and expires on its own.
            get_manager().set_override(node_state.bandwidth_override(node_con))
            # ...and the budget of the node's mode of use (embed or chat),
            # with its models at a switch (app/store/node_mode.py)
            _apply_embedding_choice(worker_models._apply_node_mode(node_con), all_collections, cons)
            # ...and the same channel carries the measurement back the other
            # way: acquisition and seeding move their bytes HERE, so without
            # this the Network page's graph is a flat zero beside a saturated
            # link. Published every round, including while paused (a paused
            # node moving no bytes is a true and useful reading).
            db.publish_worker_rates(control_con, get_manager().rates())
            # Per-collection fetch/embed throughput for the Stats page. The
            # recorder lives in this process because this is where the work
            # happens; publishing is how the web process sees it.
            db.publish_worker_stats(control_con, stats.recorder().snapshot())
            state = node_state.worker_state(node_con)
            _say_mode(state)
            _say_profile()
            # WHAT A MODE RUNS is one table (app/store/node_state.py: MODE_RUNS;
            # operator, 2026-09-19), read here and by every other gate.
            if not fetch_switches.mode_fetches(state):
                # paused, seed-only: nothing is fetched, parsed or indexed.
                # What seed-only keeps alive — the seeder, on the stats
                # beat — does not live in this loop, so the gating here is
                # the same for both.
                worker_shared._paused.set()       # pipeline threads idle at the same gate
                time.sleep(2)
                continue
            worker_shared._paused.clear()
            # Re-arm the fetches a pause stopped, BEFORE the interval check
            # below — without pipeline threads, that check is what runs them.
            worker_acquire._rearm_paused_aborts(active, last_discover, pipeline, cons=cons, known=all_collections)
            # and catch up what a freeze held back, once it is lifted
            worker_acquire._catch_up_unfrozen(active, last_discover, pipeline, cons=cons)
            # and ask the origin again what it held back, where one asked
            worker_acquire._ask_again(active, node_con)
            # download/seeding only: fetching continues — the pipeline
            # threads still drain discovery requests, which is what starts a
            # fetch — and NOTHING reads what lands: the scan is owed
            # (`_scan_only`), rdf/fts stand down on their threads, and this
            # loop skips embed/genesis/bundles below
            if node_state.runs(state, node_state.PARSE):
                worker_shared._acquire_only.clear()
                worker_scan._owe_read_scans()
                # what landed, or was cut short, while nothing was parsed —
                # or while the collection itself was paused
                worker_scan._request_owed_scans(active, {c.name for c in all_collections}, pipeline,
                                    cons, last_discover)
            else:
                worker_shared._acquire_only.set()
            if pipeline:
                # after the pause gate: a paused worker starts no threads,
                # and running ones idle on _paused
                _sync_pipeline_threads(active)
            any_work = False
            for collection in active:
                if worker_shared._stop.is_set():
                    break
                con = cons[collection.name]
                if (config.DISCOVER_INTERVAL_MIN > 0 and
                        time.time() - last_discover.get(collection.name, 0.0)
                        > config.DISCOVER_INTERVAL_MIN * 60):
                    # its cycle where due (the fetch and the whole walk, at
                    # night: `[fetch] refresh`, weekly for legal, monthly for
                    # the rest; operator, 2026-12-22), the fetch alone while
                    # it is still being made, nothing otherwise
                    why = worker_acquire.discovery_reason(con, collection, "interval")
                    if why is None:
                        # made, and its cycle not due: the origin is not
                        # contacted. Asked again in CYCLE_RECHECK_S, not in
                        # six hours, so a cycle falling due is met inside the
                        # night's window: three control reads, no walk
                        last_discover[collection.name] = (
                            time.time() - config.DISCOVER_INTERVAL_MIN * 60
                            + worker_acquire.CYCLE_RECHECK_S)
                    elif pipeline:
                        worker_acquire._request_discovery(collection.name, why)
                        # stamped at REQUEST time so a long scan cannot
                        # queue a second request behind itself
                        last_discover[collection.name] = time.time()
                    else:
                        worker_acquire._discover(con, collection, why)
                        last_discover[collection.name] = time.time()
            # The heavy work, after the discovery housekeeping above (which
            # runs for every collection in every mode). acquire-only stands
            # the CPU/GPU stages down and keeps the bytes moving.
            #
            # With pipeline threads on, this is the EMBED loop: rdf/fts run
            # on per-collection threads, and what is scheduled here is embed
            # work plus bundles/genesis. A collection that owns its own
            # embed is excluded — touching it here would put two embed
            # writers on one collection AND let a CPU encoder block the
            # GPU's turn, which is the bug that split exists to fix.
            if worker_acquire.producers_enabled(pipeline):
                # every collection's encoder is fed by its own producer
                # (docs/notes/scheduling.md §12); this loop only keeps them
                # matched to the collection set. They stand down on their
                # own in acquire-only and while paused.
                _sync_embed_producers(active)
                time.sleep(config.WORKER_IDLE_SLEEP)
                continue
            if node_state.runs(state, node_state.INDEX):
                servable = servable_collections(active, pipeline)
                serve = (_serve_rotation if config.SCHED_FAIR_SHARE
                         else _serve_in_order)
                any_work = serve(cons, servable, last_idle_log, pipeline)
            if not any_work:
                time.sleep(config.WORKER_IDLE_SLEEP)
        except Exception as e:
            if worker_deferrals.manifest_contended(e):
                # a control-plane write (telemetry publish, worker_state
                # read/write) lost the lock to a long holder on the control
                # collection's manifest — stale telemetry for one round, not
                # an error
                try:
                    db.log_event(control_con, "warn", "worker",
                                 f"round deferred — control manifest busy ({e})")
                except Exception:   # noqa: BLE001 — the logger writes too
                    pass
                time.sleep(2)
                continue
            try:
                db.log_event(control_con, "error", "worker", traceback.format_exc()[:1500])
            except Exception:
                # the loop must survive even when its logger is gone
                print(traceback.format_exc()[:1500], flush=True)
            time.sleep(5)
    worker_shared._main_loop_live.clear()         # the beat stands down with the loop
    job_thread.join(timeout=JOB_STOP_WAIT_S)
    if job_thread.is_alive():
        print("[info:jobs] node: the job in hand did not finish before the stop; "
              "it is queued again at the next start", flush=True)
    # a command in hand was sent SIGTERM by its thread; it finishes its unit
    # or is killed (api_commands.KILL_AFTER_S), and is queued again either way
    command_thread.join(timeout=COMMAND_STOP_WAIT_S)
    _join_pipeline_threads()
    # the scheduled check ends its child (terminate, then kill) and removes
    # its started marker: waited for, so the next start never takes this stop
    # for a run the worker died under (app/node/scheduled_checks.py)
    check_thread.join(timeout=CHECK_STOP_WAIT_S)
    # a folder's copy ends within a block (vector_place._copy_one), its
    # journal kept: the next start resumes it
    shelf_thread.join(timeout=SHELF_STOP_WAIT_S)
    _release_locks()                     # the node holds a lock only while it runs
    # the resident keeper's last load ends (app/engines/resident.py)
    if resident_thread is not None:
        resident_thread.join(timeout=RESIDENT_STOP_WAIT_S)
    parallel.shutdown()             # the parse pool's children go with the worker
    for c in all_collections:
        db.log_event(cons[c.name], "info", "worker", "worker stopped (signal)")
    node_con.close()


def _warn_if_pid1() -> None:
    """PID 1 must reap orphans, and Python does not. rsync forks a
    receiver; when rsync exits first (a SIGKILL, some error exits) the
    receiver is re-parented to PID 1 and stays a zombie — observed live
    2026-09-13, 25 in three hours, all under this process. Reaping them
    here would race subprocess for its own children's exit status, and a
    stolen status reads as exit 0: a failed rsync's staging file moved into
    place as complete. So: say it, and let the container's init reap."""
    if os.getpid() == 1:
        print("WARNING: the worker is PID 1 with no init — rsync's orphaned "
              "children will never be reaped. Set `init: true` on the service "
              "(deploy/truenas-app.yaml).", file=sys.stderr, flush=True)


#: THE GIL'S SWITCH INTERVAL IN THE WORKER (docs/notes/scheduling.md pitfall
#: 29, 2026-12-09). A thread that releases the GIL for a system call — a stat,
#: a read, an SQLite step, an HTTP wait — gets it back only when the thread
#: holding it is told to drop it, after the switch interval: CPython's default
#: 5 ms. Beside CPU-bound threads every call then costs up to 5 ms: the
#: "convoy effect" (CPython issue 7946; Beazley, "Understanding the Python
#: GIL", 2010). gutenberg-nemo's scan took 862 s for 79k books with nothing
#: changed, 10.9 ms a book on the node. The same sweep (a book's directory and
#: two members stat-ed) measured 10 µs a book alone and 10,872 µs beside two
#: busy threads at 5 ms, but 1,036 µs at 0.5 ms; two CPU-bound threads ran no
#: slower at 0.5 ms (1.06–1.25 s against 1.13–1.23 s). CPython's own call,
#: `sys.setswitchinterval`, set once for the process; wikipedia_titles sets a
#: shorter one for its own pass and restores this one after it.
#: THE STANDARD ALTERNATIVE, written down: a sweep of many small calls run in
#: a CHILD process, whose GIL is its own (545 µs a book beside the same two
#: threads, ~20x; RAGE's scan, docs/notes/rage-scan.md B). It costs a process
#: boundary in every discover, and would pay where a scan stays costly after
#: this.
GIL_SWITCH_S = 5e-4


def main() -> int:
    """`python -m app.worker`. docs/07 §7.7: the node "stops every
    collection at its unit and exits 130 on a signal" — invariant 2 says
    the same — and it exited 0. `_stop` is set by the signal handler, and
    by `node stop`'s request, which exits 0 (`_stop_requested`)."""
    # the GIL handed back within 0.5 ms, not 5 (`GIL_SWITCH_S`): before any
    # thread starts
    sys.setswitchinterval(GIL_SWITCH_S)
    # every line of the worker's log written whole, whichever thread prints
    # it and however (app/format/log_lines.py: two events on one line, 2026-11-25)
    from ..format import log_lines
    log_lines.install()
    # and the app's `logging` lines at INFO, which Python's default dropped
    # (the text load's switch, 2026-12-26; app/format/log_lines.py `app_lines`)
    log_lines.app_lines()
    _warn_if_pid1()
    # THE NODE-WIDE LOCK, before any writer starts and for the worker's life
    # (app/hold/lock.py `WORKER_LOCK`): an offline pass holding it (`hold
    # collection refit`) keeps the worker down until it is done — the restart
    # policy brings it back, and it starts once the lock is free
    from ..store import config
    from ..hold import lock as lock_mod
    try:
        node_lock = lock_mod.take_worker(config.louise_root() / "collections", lock_mod.WORKER)
    except lock_mod.Held as e:
        print(f"REFUSED TO START (deferred): {e}", file=sys.stderr, flush=True)
        return 3
    try:
        return _main_locked()
    finally:
        node_lock.release()


def _main_locked() -> int:
    # the public key the web process recognises must be this key's half
    # (app/store/identity.py): a node whose two processes disagree about who it is
    # refuses to start, with the reason
    from ..store import identity
    try:
        identity.check_at_start()
    except identity.IdentityError as e:
        print(f"REFUSED TO START: {e}", file=sys.stderr, flush=True)
        return 2
    run_forever()
    return exit_code()


def exit_code() -> int:
    """0 for `node stop` or a run that ended by itself, 130 for a signal (07 §7.7),
    EXIT_HELD after a memory kill in its cgroup (app/engines/oom_hold.py): its guard
    keeps it down."""
    from ..engines import oom_hold
    if _oom_held.is_set():
        return oom_hold.EXIT_HELD
    if _stop_requested.is_set():
        return 0
    return 130 if worker_shared._stop.is_set() else 0


#: set when the kernel killed a process of this worker's cgroup for memory
#: (`_on_oom_kill`): the worker stops its units and exits EXIT_HELD
_oom_held = threading.Event()


def _on_oom_kill(before: int, after: int) -> None:
    """THE FIRST MEMORY KILL IN THE CGROUP (operator, 2026-11-19, "A"): the
    hold written with what the parse pool had in flight — the parts, their
    collections, uids and sizes — and the cgroup's peak, then the worker
    stops at its units like a SIGTERM and its guard keeps it down."""
    from ..format import memory_trace
    from ..engines import oom_hold, parallel
    rec = oom_hold.hold("cgroup", {"oom_kill": [before, after], "memory_peak": oom_hold.memory_peak(),
                                   # what the main process's memory did, and on what (app/format/memory_trace.py)
                                   "main_trace": memory_trace.snapshot(),
                                   # WHICH process, and what it held (the lessons' A5):
                                   # read by `oom_hold.killed` before this handler ran
                                   "killed": oom_hold.victim_seen(),
                                   "in_flight": parallel.in_flight(), "reserved": parallel.reserved(),
                                   "processes_before": oom_hold.last_sample(),
                                   "processes_now": oom_hold.processes(),
                                   # the cgroup's last minutes, sample by sample (2026-12-09)
                                   "cgroup_series": oom_hold.series_now()})
    print(f"[oom] {oom_hold.describe(rec)}", file=sys.stderr, flush=True)
    _oom_held.set()
    _handle_sigterm(signal.SIGTERM, None)


def _start_oom_watch() -> None:
    from ..engines import oom_hold
    oom_hold.on_kill(_on_oom_kill)          # a pool that sees a child die asks at once
    threading.Thread(target=oom_hold.watch, args=(worker_shared._stop, _on_oom_kill), name="oom-watch", daemon=True).start()
    # ...and the watcher that makes a collection yield BEFORE the kernel acts
    threading.Thread(target=memory_yield.watch, args=(worker_shared._stop, worker_shared._node_line("memory")),
                     name="memory-yield", daemon=True).start()
    # A BATCH IN FLIGHT SAYS ON WHAT (app/engines/pool_progress.py): which unit a stage
    # has been waiting on, how big, how long — once a minute, from here
    from ..engines import pool_progress
    threading.Thread(target=pool_progress.watch, args=(worker_shared._stop, worker_shared._node_line("pool")),
                     name="pool-progress", daemon=True).start()
    # ...AND A STAGE THAT MAKES NO PROGRESS SAYS SO (app/node/stage_progress.py): one
    # step that has not ended, or steps tried and none committing, for 30 min
    threading.Thread(target=stage_progress.watch, args=(worker_shared._stop, worker_shared._node_line("progress")),
                     name="stage-progress", daemon=True).start()


# ---- forget (07 §7.3) -----------------------------------------------------
def _recheck_shares(prev, kept, current) -> None:
    """A live edit (profile, slices, run) that changes a collection's INDEX
    IDENTITY re-checks every placement at once (`text_index.settle`, which
    moves nothing): a sister who no longer matches has her text leg withheld
    now, said, not at the next boot (the read of eef52262, 2)."""
    try:
        if text_index.identity(prev) == text_index.identity(kept):
            return
        text_index.settle(text_index._root_of(kept) or collections_mod.louise_root() / "collections",
                          current, log=lambda m: print(f"[info:text-index] {m}", flush=True))
    except Exception as e:   # noqa: BLE001 — said; the next round or boot checks again
        print(f"[warn:text-index] {kept.name}: placements not re-checked ({type(e).__name__}: {e})",
              flush=True)


def retire_collection(name: str, timeout: float = 60.0, *, keep: bool = False) -> None:
    """`hold collection forget`, run by this worker's job thread (app/node/jobs.py,
    the DEPOSIT kind's op "forget"): the collection's threads told to stop
    and waited for, bounded — a pipeline thread finishes its document first
    (invariant 2) — so nothing of this process writes under a directory
    about to go. The held file is already gone, so no round starts them
    again. Nothing to do for a collection this worker never ran.

    Its write lock goes at the end — or, with `keep`, stays this process's
    until `let_go(name)`: a forget run here removes the folder AFTER this
    returns, and the lock went at the next round's `_hold_locks`, whenever
    that came — in the middle of the removal, where a maker of a collection
    under the same name could take it (`lock.take` makes `state/` again)."""
    deadline = time.time() + timeout
    # NO UNIT INTO IT BEGINS FROM NOW ON (app/store/at_work.py `unit`, `writing`):
    # the maintainers, the publisher, the settling of runs and the jobs ask
    # whether the node runs the collection AFTER they register, and the wait
    # below is for the ones already in
    from ..store import at_work
    lock = worker_shared._locks.pop(name, None)       # the node holds it only while it runs it; let go at the end
    threads: list[threading.Thread] = []
    pipe = _pipeline_threads.pop(name, None)
    if pipe is not None:
        pipe[1].set()
        threads.append(pipe[0])
    producer = _embed_producers.pop(name, None)
    if producer is not None:
        producer[1].set()
        threads.append(producer[0])
    worker_acquire._gone_event(name).set()             # scans and fetches stop at their next unit
    with worker_scan._scan_lock:
        scan = worker_scan._scan_threads.get(name)
    with worker_acquire._acquire_lock:
        fetch = worker_acquire._acquire_threads.get(name)
        # its archive fetch too (2026-12-19): told by the same event, and
        # never waited for — a shard still landing when the lock went
        archive = worker_acquire._archive_threads.get(name)
    threads += [t for t in (scan, fetch, archive) if t is not None]
    # ITS RUN CHECK'S LOOK TOO (app/engines/run_check.py `retire`): its stop was the
    # worker's alone, so a pause left its gate measuring for up to the rest of
    # the pass — the twin held, every other gate on it deferred — and its own
    # connection made a forgotten collection's directory again. Retired, its
    # gate stops at its next slice, keeps nothing and writes nothing; waited
    # for here, beside the others, before the lock goes
    from ..engines import run_check
    bound = max(0.0, deadline - time.time())
    try:
        if not run_check.retire(name, bound):
            # in a slice longer than the bound: it stops at the slice's end,
            # its next request held to what is left of the bound, and keeps,
            # writes and leaves nothing (app/engines/run_check.py `retire`)
            print(f"[warn:worker] {name}: its run check's look (thread run-check-{name}) still runs "
                  f"after the retirement's bound of {bound:.1f} s; it stops at its gate's next slice "
                  f"and keeps nothing", flush=True)
    except Exception as e:   # noqa: BLE001 — the retirement goes on
        print(f"[warn:worker] {name}: its run check's look could not be retired: "
              f"{type(e).__name__}: {e}", flush=True)
    for thread in threads:
        if thread is not threading.current_thread():
            thread.join(timeout=max(0.0, deadline - time.time()))
    # WHAT WRITES INTO IT FROM A THREAD THAT IS NOT ITS OWN (2026-12-18): the
    # intake from peers, a reader's history fetch, its sources' refresh —
    # one thread for every collection, so there is nothing of this
    # collection's to join. Their stop is the events set above
    # (`_intake_stop`, `_history_stop`) or the switch they ask before each
    # unit, and the unit each is in is waited for here, before the lock goes
    # (app/store/at_work.py: they register, THEN ask)
    try:
        bound = max(0.0, deadline - time.time())
        if not at_work.wait_out(name, bound):
            print(f"[warn:worker] {name}: {', '.join(at_work.at(name)) or 'a unit'} is still in a unit after "
                  f"the retirement's bound of {bound:.1f} s; it ends at that unit and takes no other",
                  flush=True)
    except Exception as e:   # noqa: BLE001 — the retirement goes on
        print(f"[warn:worker] {name}: what is at work for it could not be waited for: "
              f"{type(e).__name__}: {e}", flush=True)
    # WHAT A UNIT STARTED WHILE IT WAS WAITED FOR: a fetch asked again starts
    # the collection's fetch from inside its unit (`_acquire_retried`), after
    # the threads above were read. It was started with the event set above,
    # so it stops at its first ask: waited for too, within the same bound
    with worker_scan._scan_lock:
        late = [worker_scan._scan_threads.get(name)]
    with worker_acquire._acquire_lock:
        late += [worker_acquire._acquire_threads.get(name), worker_acquire._archive_threads.get(name)]
    for thread in late:
        if thread is not None and thread not in threads and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, deadline - time.time()))
    # its catalog writer too, held by path: the directory goes, and a
    # collection made again under this name would inherit a writer on
    # deleted files (`catalog.release_under`). Its text index's writers too,
    # where a sister reads that index (`text_index.readers`): a forget then
    # renames the folder to her, and a routed forget runs in a child process,
    # so only THIS process can let go of the writer (and its tantivy lock)
    # it holds there — only there: elsewhere a pause waits on no merge
    try:
        from ..store import catalog
        from ..hold import text_index
        held_at = collections_mod.louise_root() / "collections"
        # any placement naming this index, held or not (a few dozen folders):
        # letting go of a writer no one then needs costs nothing
        rel = f"{name}/index"
        if any((text_index.placement(held_at, d.name) or {}).get("dir") == rel
               for d in (held_at.iterdir() if held_at.is_dir() else ())
               if d.is_dir() and not d.name.startswith(".")):
            fts.release_under(held_at / name / "index")
        catalog.release_under(held_at / name)
    except Exception:   # noqa: BLE001 — the forget goes on; the next start holds nothing
        pass
    worker_acquire._gone.pop(name, None)
    if lock is not None:
        if keep:
            _leaving[name] = lock
        else:
            lock.release()


def let_go(name: str) -> None:
    """The lock a retirement kept (`retire_collection(keep=True)`): released,
    the removal it covered being over. Nothing to do where none was kept."""
    lock = _leaving.pop(name, None)
    if lock is not None:
        try:
            lock.release()
        except Exception:   # noqa: BLE001 — its file went with the folder
            pass


#: the lock of one the node runs no more and whose folder a job of this
#: process is removing (`retire_collection(keep=True)`, `let_go`): no unit
#: starts into it (it is out of `_locks`) and no other process takes it
_leaving: dict[str, object] = {}
_lock_nagged: dict[str, str] = {}


def _node_holds(name: str) -> bool:
    return name in worker_shared._locks


# how a unit of a thread that serves every collection asks whether the node
# runs a collection now (app/store/at_work.py `unit`, `writing`): this table, read
# when asked — a test that replaces the table is asked through the new one
from ..store import at_work as _at_work  # noqa: E402
_at_work.held_by(_node_holds)


def _hold_locks(collections, paused: set[str], cons=None) -> list:
    """Each round: the lock of every collection the node runs, taken once
    and held for as long as it runs it (07 §7.7); released — after the
    collection's threads have finished their unit — for one the operator
    paused (`node pause <collection>`) or one no longer held. A collection
    another writer holds (a `hold` command) is left to it: not run this
    round, said once. Returns the collections this round runs."""
    from app.hold import lock as lock_mod
    live = {c.name: c for c in collections}
    for name in list(worker_shared._locks):
        if name not in live or name in paused:
            if name in live:
                worker_acquire._own_pause_event(name).set()   # told before the retirement: a fetch re-armed by the resume
            retire_collection(name)          # the end of its current unit first
            lock = worker_shared._locks.pop(name, None)
            if lock is not None:
                lock.release()
    for name, c in live.items():
        if name in paused or name in worker_shared._locks or name in _leaving:
            continue
        # A COLLECTION FORGOTTEN SINCE THIS ROUND'S LIST WAS READ: its folder is
        # gone, and taking its lock would make it again (`lock.take` creates the
        # state folder) — a stray <root>/<name>/state/ after `forget`, which
        # ends the pause LAST, so a round that read the list before the forget
        # and the pauses after it took the lock (staging of 3217a3cb, 2026-11-29)
        if not Path(c.manifest_path).parent.parent.is_dir():
            continue
        try:
            worker_shared._locks[name] = lock_mod.take(Path(c.manifest_path).parent, name,
                                         "the node (worker)")
            from ..store import at_work
            at_work.took(name)          # a new holding: what was kept open for the last one is stale
            # the collection runs again: its run check's looks may start
            # (app/engines/run_check.py `retire`'s tombstone)
            from ..engines import run_check
            run_check.unretire(name)
            # a fresh event for what starts now; one still unwinding keeps its own,
            # set — cleared, a resume before its next poll read the retirement the
            # pause caused instead, and no re-arm (D7 again: the sixth read, run).
            # Only a SET one is dropped: an unset one is a fetch's that runs now —
            # one the startup discovery began before the first take — and a pause
            # must still reach it (the seventh read, run)
            ev = worker_acquire._own_pauses.get(name)
            if ev is not None and ev.is_set():
                worker_acquire._own_pauses.pop(name, None)
            worker_acquire._runs_again(name)
            _lock_nagged.pop(name, None)
        except lock_mod.Held as e:
            if _lock_nagged.get(name) != str(e) and cons and name in cons:
                _lock_nagged[name] = str(e)
                db.log_event(cons[name], "info", "worker",
                             f"collection {name!r} not run this round: {e}"[:500])
    return [c for c in collections if c.name in worker_shared._locks]


def _release_locks() -> None:
    for name in list(worker_shared._locks):
        worker_shared._locks.pop(name).release()
    for name in list(_leaving):
        let_go(name)

if __name__ == "__main__":
    from ..store import log_file
    from ..format import process_exit
    # its log file (O1, 2026-11-21): written by its guard when it has one,
    # which reads its every line; by itself otherwise
    if not os.environ.get(log_file.WRITTEN_BY):
        log_file.tee_std("worker")
    arm_stop_deadline()          # the stop's deadline, this process only (`STOP_BUDGET_S`)
    process_exit.run(main)
