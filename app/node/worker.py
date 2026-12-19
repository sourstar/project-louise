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

# A threading.Event rather than a bool, because it now has to be *observed* by
# acquisition worker threads parked inside the bandwidth bucket. Before P0.7
# a SIGTERM during a fetch was noticed only after the whole acquisition
# returned, which on a large corpus could be many minutes.
DEFERRED = "__deferred__"   # a work() result that must not be recorded
#: a work() result: the document waits for a file the platform must carry
#: (`PlatformMissing`); not recorded either, and not the encoder's state
WAITS_PLATFORM = "__waits_platform__"

_stop = threading.Event()
# a vector write waiting out a compaction or an index build gives up its wait
# at a stop (app/store/vector_index.py `set_stop`): never a stop held by a rewrite
from ..store import vector_index as _vector_index_stop  # noqa: E402
_vector_index_stop.set_stop(lambda: _stop.is_set())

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
    _stop.set()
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
    _stop.wait()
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
    while not _stop.wait(poll_s):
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


def _load_chunks(row, collection):
    plugin = collection.plugin_instance()
    # ONE PARSE (docs/notes/one-parse.md): the fresh record where there is one
    from ..engines import parse_journal
    from ..hold import record_source
    pair = layers_mod.has_pair_layer(collection)
    # in the worker's own process, on its caller's thread: written down while
    # it runs (app/engines/parse_journal.py), and refused (ParseHeld, this document's
    # error) once it was in progress at two ends of the process
    with parse_journal.parsing(parse_journal.where_of(collection), row["uid"], "embed-chunks"):
        title, chapters, source = record_source.title_sections_and_source(collection, row, plugin, pair=pair)
        # the document's LAYER decides the chunker (amendment 41); one layer =
        # the plugin's chunker, exactly as before. Each chunk carries the record's
        # `content_hash`, written beside its vector (embeddings.SOURCE_COLUMN)
        return layers_mod.with_source(layers_mod.chunks_for_document(collection, row, chapters, title=title),
                                      source)

_RDF_BATCH_PEERS = (
    "SELECT * FROM documents WHERE in_scope=1 AND rdf_done=0 AND error IS NULL "
    "AND retries<? AND uid<>? LIMIT ?")

# One event line per batch would be ~86k rows/day at full speed — log spam
# that buries real events. At most one line per collection+stage per 30s;
# the counters on the Library/Stats pages are the real progress signal.
# The line carries the batches it stood for: without that, the log read as a
# time series (CLAUDE.md: the first benchmark) dropped most batches — on
# 2026-10-30 its lines summed to 604 of the 2,000 books a measured fts run
# indexed, and read as a 30 s pacing that was only the log's.
_batch_log_ts: dict[tuple[str, str], float] = {}
#: per collection+stage, since its last line: [batches, documents, chunks, stage seconds]
_batch_since: dict[tuple[str, str], list] = {}


def _batch_log(con, stage: str, collection, msg: str, *, docs: int = 0, chunks: int = 0,
               secs: float = 0.0, emit: bool = True, waited: float = 0.0) -> None:
    """`emit=False`: counted into the next line, never a line of its own — a
    one-document batch, which wrote nothing before the counts were carried
    (and a line it wrote went to the stdout of a command whose answer is JSON:
    `hold source list --json` after an in-process round, 2026-10-30)."""
    key = (collection.name, stage)
    now = time.time()
    if docs:
        acc = _batch_since.setdefault(key, [0, 0, 0, 0.0, 0.0])
        acc[0] += 1
        acc[1] += docs
        acc[2] += chunks
        acc[3] += secs
        acc[4] += waited
    if emit and now - _batch_log_ts.get(key, 0.0) >= 30:
        _batch_log_ts[key] = now
        acc = _batch_since.pop(key, None)
        if acc is not None and acc[0] > 1:
            msg += (f"; since the last line: {acc[0]} batches, {acc[1]} documents"
                    + (f", {acc[2]} chunks" if acc[2] else "") + f" in {acc[3]:.1f}s of stage time"
                    + (f", {acc[4]:.1f}s of it parsing (waited for or done here)" if acc[4] else ""))
        db.log_event(con, "info", stage, msg)


def _rdf_one(con, row, collection, plugin, now: int, meta: dict | None = None,
             left: dict[str, list[int]] | None = None, targets: set[str] | None = None) -> tuple:
    if meta is None:
        meta = plugin_io.metadata(plugin, row)
    # A LANGUAGE THAT LEAVES ITS TEXT-INDEX GROUP (architecture's review of
    # #776; München, pubmed 2026-11-19: ~297k documents held in "en" and in
    # their own group). A document the text index has written whose new
    # language's groups leave one of its old language's: its rows there are
    # deleted by the caller, that writer committed BEFORE this batch's SQLite
    # commit (`left`), and its fts is done again in this same UPDATE — its
    # re-index writes the new group alone, which deletes and inserts there
    moved = False
    if left is not None and (row["fts_done"] or (row["fts_version"] or 0) > 0):
        gone = set(fts.groups_for_lang(collection, row["lang"])) - set(fts.groups_for_lang(collection, meta["lang"]))
        for g in gone:
            left.setdefault(g, []).append(int(row["native_id"]))
        moved = bool(gone)
    from app.ask import work_kind
    con.execute(
        "UPDATE documents SET title=?,authors=?,lang=?,subjects=?,bookshelves=?,"
        "work=?,work_kind=?,work_kind_basis=?,work_kind_v=?,rdf_done=1,updated_at=?"
        + (",fts_done=0" if moved else "") + " WHERE uid=?",
        (meta["title"], meta["authors"], meta["lang"], meta["subjects"],
         meta["bookshelves"], plugin_io.work_identity(meta),
         *work_kind.row_values(collection, meta["subjects"], meta["bookshelves"]), now, row["uid"]))
    if meta.get("validity"):
        # one record per Expression (app/engines/validity.py): this version joins its
        # Work's chain; a neighbour whose end or `shown` moved has its stage
        # marks reset here, in this transaction, so its index rows follow
        from app.engines import validity
        # the other Works its statements touch wait for the batch's end, each
        # recomputed once (`targets`; validity.recompute_many)
        validity.record(con, row["uid"], int(row["native_id"]), meta["validity"],
                        day=validity.today(collection), targets=targets)
    else:
        # a re-parse that states no start any more leaves the chain (one
        # primary-key read when it held none; app/engines/validity.py `forget`)
        from app.engines import validity
        if validity.declared(collection) is not None:
            validity.forget(con, row["uid"], day=validity.today(collection))
    # The catalog index's row (app/store/catalog.py), keyed on the document's
    # rowid and written by the caller before the marks commit. (The SQLite
    # FTS5 catalog it replaced was written here until 2026-09-19.)
    rowid = con.execute("SELECT rowid FROM documents WHERE uid=?", (row["uid"],)).fetchone()[0]
    return (rowid, meta["title"], meta["authors"], meta["subjects"], meta["lang"])


def _batch_key(collection, stage: str) -> str:
    """Sizing is per collection AND per stage, keyed on the manifest PATH:
    two collections can share a name and point at different corpora, and a
    document costs what its own corpus makes it cost."""
    key = f"{stage}:{collection.manifest_path}"
    _remember_label(key, f"{stage} {collection.name}")
    return key


def batch_docs(collection, stage: str, default: int) -> int:
    """How many documents this stage should take, from what they have
    actually cost here (app/node/sizing.py). The configured count is the STARTING
    point — not the floor: a collection whose documents cost 14-37 s each
    (gutenberg) must be able to take one at a time, which is why `lo` is 1.
    What stops a batch collapsing to the floor is the sizer modelling the
    FIXED cost of a batch instead of charging it to the documents."""
    return sizing.sizer().size(
        _batch_key(collection, stage), target_s=config.BATCH_TARGET_S,
        default=default, lo=1, hi=max(default, 1) * 20,
        ceiling_s=config.BATCH_CEILING_S)


#: the text index's recent documents' chunk counts, by batch key: the
#: median the batch's document count is derived from (`fts_sizes`)
_fts_doc_chunks: dict[str, "deque[int]"] = {}
_fts_cpd_lock = threading.Lock()
#: how many recent documents the median is taken over
FTS_MEDIAN_DOCS = 256


def fts_sizes(collection) -> tuple[int, int]:
    """(documents, chunks) the text-index stage takes in one commit, sized in
    CHUNKS (München, 2026-11-12: normattiva-nemo's index pass, 4,306 batches
    in 13,325 s). A commit costs about 2 s whatever it holds, plus ~4 ms a
    chunk. Sized by document, a few very long documents made the
    per-document rate huge and the batch fell to 1-5 documents: 1,193
    batches, 24 % of the stage, for 4.4 % of the chunks, at 48-187 chunks/s
    against ~1,050 in full batches. The cost is the chunks', so the affine
    fit (app/node/sizing.py) is over chunks, and the batch is cut at the chunk
    budget (`stage_fts`, the look-ahead's take).

    The document count bounds what the look-ahead parses ahead (its memory)
    and the batch: the budget over the MEDIAN chunks per document of the
    recent ones. A mean would be the few very long documents' and would cut
    the batch again. A document longer than the budget is a batch of its own,
    and a run of short ones stops at the document count, never above
    FTS_BATCH_DOCS x 20. Before any batch is measured: FTS_BATCH_DOCS
    documents, as before."""
    key = _batch_key(collection, "fts")
    chunks = sizing.sizer().size(
        key, target_s=config.BATCH_TARGET_S, default=config.FTS_BATCH_CHUNKS, lo=1,
        hi=config.FTS_BATCH_CHUNKS, ceiling_s=config.BATCH_CEILING_S)
    with _fts_cpd_lock:
        seen = sorted(_fts_doc_chunks.get(key, ()))
    if not seen or not sizing.sizer().measured(key):
        return config.FTS_BATCH_DOCS, chunks
    median = max(1.0, float(seen[len(seen) // 2]))
    docs = int(-(-chunks // median))
    return max(1, min(config.FTS_BATCH_DOCS * 20, docs)), chunks


def _fts_measured(collection, doc_chunks: list[int], seconds: float) -> None:
    """What a text-index batch cost: its chunks to the sizer, each
    document's chunk count to the median `fts_sizes` divides by."""
    key = _batch_key(collection, "fts")
    sizing.sizer().record(key, sum(doc_chunks), seconds)
    if doc_chunks:
        with _fts_cpd_lock:
            _fts_doc_chunks.setdefault(key, deque(maxlen=FTS_MEDIAN_DOCS)).extend(
                int(n) for n in doc_chunks)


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


def stage_rdf(con, row, collection) -> None:
    """Extract metadata for `row`, and for as many other rdf-pending
    documents as RDF_BATCH_DOCS allows, through ONE transaction — opened
    HERE, after the parse, and committed by the caller (_execute_step).

    Profiled live on pubmed: 95% of a warm rdf step was SQLite, not parsing
    (0.8 ms) — the UPDATE against a 33M-row table plus the catalog_fts FTS5
    delete/insert, committed per document. Batching commits each dirty page
    once per batch and lets FTS5 buffer, the same economics as stage_fts.

    Invariant 2 holds because the enclosing transaction is all-or-nothing:
    a crash mid-batch marks nothing, and a re-run repeats delete-then-insert
    keyed on uid. Only `row` may fail the round — or, `row` deferred, the
    peer that leads in its place (`_lead`) — a peer that cannot be
    parsed is skipped, keeps its pending state, and records its own error
    when its own turn comes. Peers arrive in insertion order (no ORDER BY),
    which is discovery order, which is container order — so the container
    cache stays hot across the batch.
    """
    plugin = collection.plugin_instance()
    now = int(time.time())
    t0 = time.monotonic()
    peers = []
    want = batch_docs(collection, "rdf", config.RDF_BATCH_DOCS)
    if want > 1:
        peers = con.execute(
            _RDF_BATCH_PEERS,
            (config.MAX_RETRIES, row["uid"], want - 1)).fetchall()
    _prefetch_ahead(con, collection, "rdf", row)
    # the batch's parse goes to the PARSE POOL (amendment 47); the writes
    # stay here, inside the caller's transaction. In the worker's rounds it
    # stops at a part boundary with the worker or its mode (P7, `_execute_step`)
    metas = parallel.metadata_for_rows(collection, [row, *peers])
    ok, first = metas[0]
    lead = row
    if not ok:
        if not _deferred_row(first) or not any(o for o, _m in metas[1:]):
            parallel.raise_for(first)        # unguarded: its failure IS the round's
        # THE SELECTED ROW DEFERRED (P1 of the 2026-11-21 review): it stays
        # pending, untouched, and costs itself — never its batch, which a
        # large act deferred round after round would otherwise hold back for
        # as long as the lane is busy. The first peer that answered leads, and
        # answers for the batch's failure in its place (`_lead`)
        i = next(i for i, (o, _m) in enumerate(metas) if o)
        lead, first = peers[i - 1], metas[i][1]
        _lead.uid = lead["uid"]
    # THE WRITE LOCK BEGINS HERE, not before the parse (CLAUDE.md: long
    # non-DB work stays outside the transaction). The pool round trip above
    # is the batch's long part — 51.7 s for 2,000 documents, measured on the
    # node 2026-09-23 — and it used to run inside `BEGIN IMMEDIATE`, so
    # every other writer of this manifest (the discovery scan, the event
    # log, an acquire) queued behind a parse. stage_fts has opened its lock
    # late since the genome collection wedged its manifest for 68 minutes
    # the same way; this is that fix on the other stage. Only the writes
    # below need the lock, and they are seconds for a batch.
    if not con.in_transaction:               # direct callers wrap the stage
        con.execute("BEGIN IMMEDIATE")
    left: dict[str, list[int]] = {}       # group -> the documents whose language left it
    # the Works the batch's statements and closures touch, recomputed ONCE each
    # after the batch (architecture's review of #799, 2026-11-23: recomputed
    # per recorded version, each re-reading every statement on the target,
    # 40 amending acts in 24 languages took 27 s inside this transaction)
    targets: set[str] = set()
    entries = [_rdf_one(con, lead, collection, plugin, now, meta=first, left=left, targets=targets)]
    # the origin's inconsistencies each read met (06 §6.1, amended
    # 2026-10-25), recorded in this same transaction for the codes the read
    # checks — `None` when a plugin's lazy read says nothing about them
    found = [(lead["uid"], first["issues"])] if first.get("issues") is not None else []
    n = 1
    for peer, (ok, meta) in zip(peers, metas[1:]):
        if not ok or peer is lead:
            continue                        # a peer never fails the round
        try:
            entries.append(_rdf_one(con, peer, collection, plugin, now, meta=meta, left=left, targets=targets))
            n += 1
        except Exception:   # noqa: BLE001
            continue
        if meta.get("issues") is not None:
            found.append((peer["uid"], meta["issues"]))
    if targets:
        from app.engines import validity
        validity.recompute_many(con, targets, day=validity.today(collection))
    if found:
        issues_mod.record_many(con, found, codes=issues_mod.declared(plugin),
                               checked=plugin_io.metadata_checks(plugin), now=now)
    # a sister reading a shared text index copies these documents' marks once
    # this commits (`_execute_step`, text_index.parsed)
    _committed.rdf = [*([row["uid"]] if lead is row else []), *(p["uid"] for p in peers)]
    # the rows of a language's old group go, that writer committed before the
    # marks (as the catalog below): a rollback leaves rdf pending, and the
    # next pass finds the same old language and deletes again (a no-op)
    for g, ids in sorted(left.items()):
        fts.delete_books(g, ids, collection)
    # The catalog index is committed HERE, before the caller commits the
    # marks (invariant 2). A failure is CatalogUnavailable: the transaction
    # rolls back and the batch is deferred, never recorded as an error.
    catalog.write(collection, entries)
    took = time.monotonic() - t0
    sizing.sizer().record(_batch_key(collection, "rdf"), n, took)
    _batch_log(con, "rdf", collection,
               f"extracted {n} documents in one transaction ({took:.1f}s)"
               + ("" if lead is row else f"; {row['uid']} deferred, left pending "
                                         f"({str(metas[0][1].get('msg', ''))[:200]})"),
               docs=n, secs=took, emit=n > 1 or lead is not row)

# Every peer query carries the row's ROWID (`rid`): the marks find each row
# by it (`_MARK_INDEXED`), never by a descent of the uid index.
_FTS_BATCH_PEERS = (
    "SELECT rowid AS rid, * FROM documents WHERE in_scope=1 AND rdf_done=1 AND error IS NULL "
    "AND retries<? AND (fts_done=0 OR fts_version<? OR entity_version<?) "
    "AND uid<>? LIMIT ?")

# The batch's peers, split for the same reason the SELECTION is split: the
# `OR` above cannot use fts_done, so on a collection whose fresh work has
# just run out it walked the whole (in_scope, rdf_done) range to fill a
# batch — 19.3 s on wikivec, 15.9 s on wikipedia, measured. Fresh peers are
# an index prefix (0.4 ms); re-index peers stay inside the window the
# selection is walking (_next_reindex).
_FTS_FRESH_PEERS = (
    "SELECT rowid AS rid, * FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done=0 "
    "AND error IS NULL AND retries<? AND uid<>? LIMIT ?")
_FTS_REINDEX_PEERS = (
    "SELECT rowid AS rid, * FROM documents WHERE rowid>? AND rowid<=? "
    "AND +in_scope=1 AND +rdf_done=1 AND +fts_done=1 "
    "AND error IS NULL AND retries<? AND (fts_version<? OR entity_version<?) "
    "AND uid<>? LIMIT ?")


def _fts_peers(con, collection, row, limit: int):
    """Batch peers for the selected fts document — fresh or re-index."""
    if limit <= 0:
        return []
    keys = row.keys() if hasattr(row, "keys") else row
    if not ("fts_done" in keys and row["fts_done"]):
        return con.execute(_FTS_FRESH_PEERS,
                           (config.MAX_RETRIES, row["uid"], limit)).fetchall()
    state = _reindex_cursor.get(str(collection.manifest_path) if collection is not None else "")
    if state is None:
        # a direct caller (tests, tools) that did not come through the
        # windowed selection: the unwindowed query is correct, just slower
        return con.execute(_FTS_BATCH_PEERS,
                           (config.MAX_RETRIES, config.FTS_VERSION, config.ENTITY_VERSION,
                            row["uid"], limit)).fetchall()
    start = state[2]
    # THE WIDTH THE SELECTION WALKS, never the static default: the sizer
    # narrows the selection's window to REINDEX_PROBE_TARGET_S, and peers
    # read at the default 200k paid what the sizer had just stopped paying
    # whenever the window's matches were too few to fill the limit —
    # schedule-report on the live node, 2026-12-11: 102–584 ms a batch at
    # 200k (legi_f 584.1 ms), against the selection's 0.1 s target
    width = sizing.sizer().window(_reindex_key(con, collection), default=_REINDEX_WINDOW,
                                  lo=_REINDEX_WINDOW_MIN, hi=_REINDEX_WINDOW_MAX)
    end = min(start + width, state[3])
    return con.execute(_FTS_REINDEX_PEERS,
                       (start, end, config.MAX_RETRIES, config.FTS_VERSION,
                        config.ENTITY_VERSION, row["uid"], limit)).fetchall()

# PREFETCH (amendment 48): what the stage will need in a few thousand
# documents' time — for a container-based plugin, the next container's
# derived pack. The probe is ANCHORED on the current document's rowid and
# walks FORWARD from it: `OFFSET k` alone made SQLite start at rowid 1 and
# re-filter the 28.6M documents already done to find the frontier — three
# full scans per call, measured live as 10.5 s rdf batches (the engineering
# rule this breaks is the first one: a per-round cost that scales with the
# corpus). With `rowid > ?` it is k index steps from where the stage is.
_PREFETCH_OFFSETS = (5_000, 20_000, 40_000)
_PREFETCH_INTERVAL_S = 10.0
_prefetch_last: dict[tuple[str, str], float] = {}
# Both probes constrain the WHOLE `idx_documents_scope` prefix
# (in_scope, rdf_done, fts_done, embed_done) by equality, so the index's
# implicit rowid tail already gives `ORDER BY rowid` — the same trick the
# candidate walk uses. Constraining only part of it made SQLite sort the
# whole pending set in a TEMP B-TREE instead (caught by the plan check in
# tests/test_worker_selection_cost.py, which is why that check exists).
_RDF_AHEAD = (
    "SELECT uid, native_id, path, lang FROM documents "
    "WHERE in_scope=1 AND rdf_done=0 AND fts_done=0 AND embed_done=0 AND rowid>? "
    "AND error IS NULL AND retries<? ORDER BY rowid LIMIT 1 OFFSET ?")
_FTS_AHEAD = (
    "SELECT uid, native_id, path, lang FROM documents "
    "WHERE in_scope=1 AND rdf_done=1 AND fts_done=0 AND embed_done=0 AND rowid>? "
    "AND error IS NULL AND retries<? ORDER BY rowid LIMIT 1 OFFSET ?")


def _prefetch_ahead(con, collection, stage: str, row) -> None:
    """Submit the preparation of what this stage will read next, to the
    parse pool. Anchored on `row` (the document the stage is on), throttled
    per (collection, stage), and never fatal: a prefetch that does not
    happen costs exactly what it cost before."""
    key = (collection.name, stage)
    now = time.monotonic()
    if now - _prefetch_last.get(key, 0.0) < _PREFETCH_INTERVAL_S:
        return
    _prefetch_last[key] = now
    # Nothing to prepare, or nowhere to prepare it: do not pay for the
    # probes at all. Four of five plugins have no derived cache, and a
    # serial node has no background — running the lookahead for them would
    # be pure cost on the hot path.
    if not parallel.prefetch_allowed():          # serial, or under a profile's limit
        return
    try:
        if not hasattr(collection.plugin_instance(), "prepare"):
            return
    except Exception:   # noqa: BLE001
        return
    sql = _RDF_AHEAD if stage == "rdf" else _FTS_AHEAD
    try:
        anchor = con.execute("SELECT rowid FROM documents WHERE uid=?",
                             (row["uid"],)).fetchone()
        if anchor is None:
            return
        rows = []
        for offset in _PREFETCH_OFFSETS:
            r = con.execute(sql, (anchor[0], config.MAX_RETRIES, offset)).fetchone()
            if r is not None:
                rows.append(dict(r))
        if rows:
            parallel.prefetch(collection, rows)
    except Exception:   # noqa: BLE001 — an optimisation, never a round's problem
        pass


#: THE MARK, by the row's integer key. Its columns and values are what the
#: stage always wrote; what changed (2026-11-07) is how the row is found. By
#: `uid=?` every mark first descended the uid index
#: (sqlite_autoindex_documents_1) to learn the rowid the selection had
#: already read: 21.4 page fetches a mark against 17.5 by rowid, measured on
#: a 4 M-row synthetic manifest (scheduling-log.md, 2026-11-07). `+uid=?` is
#: checked on the row the rowid found — the unary plus keeps the uid index out
#: of the plan (scheduling.md §5, 20) — so a rowid that no longer holds that
#: document marks nothing, and the document is indexed again (invariant 2).
#: Rowids are stable (nothing VACUUMs a manifest, invariant 6); a deleted
#: row's id can still be reused, which is what the uid check is for.
_MARK_INDEXED = (
    "UPDATE documents SET fts_done=1,fts_version=?,entity_version=?,chunks=?,tokens=?,"
    "updated_at=? WHERE rowid=? AND +uid=?")


def _mark_indexed_many(con, marks, now: int) -> None:
    """The batch's marks in ONE statement, in rowid order. `marks`: one
    (rid, uid, chunks, tokens) per document, every one of them already
    committed to the text index (invariant 2: index, commit, THEN mark).

    executemany, not a loop of executes: one statement prepared once and
    stepped per row (pysqlite's own batching), and the B-tree walked forward
    — the table, and idx_documents_scope, whose entry moves with fts_done.
    The SELECTIONS already return their rows in rowid order (the scope
    index's tail); the sort makes it a property instead of a coincidence."""
    con.executemany(_MARK_INDEXED, sorted(
        ((config.FTS_VERSION, config.ENTITY_VERSION, n_chunks, n_tokens, now, int(rid), uid)
         for rid, uid, n_chunks, n_tokens in marks),
        key=lambda m: m[-2]))


def _with_rid(con, row) -> dict:
    """`row` as a dict carrying its rowid (`rid`): the peer queries select it;
    the round's own row (`_FTS_FRESH`, `_next_reindex`) is looked up once. A
    row gone meanwhile has None, and is then not marked (it is not there)."""
    out = dict(row)
    if out.get("rid") is None:
        got = con.execute("SELECT rowid FROM documents WHERE uid=?", (out["uid"],)).fetchone()
        out["rid"] = int(got[0]) if got is not None else None
    return out


# ---- the text-index stage's LOOK-AHEAD (app/node/lookahead.py) ------------------
#
# MEASURED FIRST (München, 2026-11-07, wikipedia fts at ~503 documents a
# second): the pipeline thread spent 52.4 % of its time waiting on the parse
# pool and 44.6 % writing the batch's marks and tags, one after the other, so
# the children idled while it wrote. The next batch is now handed to the pool
# BEFORE this batch's index commit and marks, and taken on the next round.
#
# WHICH ROWS. The next batch is what the next round's selection would take,
# so it starts at the lowest pending row — the row `_FTS_FRESH` returns:
#   1. what THIS batch's selection leaves unwritten: the peers past the chunk
#      cap, their parse CARRIED (it used to be thrown away and done again —
#      wikipedia's batches stop at the cap, a median 20,002 chunks), and the
#      peers that failed, parsed again (as their own turn always did);
#   2. then the pending rows after the selection's last rowid, walked by the
#      scope index from that rowid (`_FTS_NEXT`): the rows of this batch,
#      still unmarked, are behind the cursor, so nothing is taken twice.
# Fresh batches only (never a re-index), of ONE CLASS: the scope index orders
# the pending rows by `embed_done` and then by rowid, so the rows not yet
# embedded come first and the embedded ones after them, each class in rowid
# order. A chain walks the class of the batch that started it (`Chain.kind`).
#
# THE EMBEDDED CLASS WAS LEFT OUT UNTIL 2026-11-24, and that was a whole
# collection's text index: a CARRIED collection's rows (a re-creation, a
# rechunk — M1's four legal collections) are embedded before their text is
# indexed, so no batch of theirs was ever parsed ahead. München, EUR-Lex5.next,
# 21:55–22:09Z: 0 of 21 batch lines "parsed ahead", no fts-ahead thread, the
# pipeline thread in `parallel.compute` in 8 dumps of 10, the pool's children
# idle 88 % of their time; 374 s of the stage's 613 s (841 s of wall) were the
# thread waiting for its own batch's parse, beside 252 s of rdf it could have
# hidden them behind (docs/notes/scheduling.md §5, pitfall 22).
#
# TAKEN ONLY WHEN IT IS STILL TRUE. The next round takes it only if its own
# selected row is the one the look-ahead starts at; and every row is read
# again by rowid before it is written (`_FTS_RECHECK`): a row that changed
# meanwhile (a rescan, an imported bundle) is not written from the old parse —
# it is parsed again in the batch after, from its new state, or left alone
# when it is no longer pending. Anything else abandons the look-ahead and the
# stage selects and parses as it always did.
#
# A CHAIN, NOT ONE BATCH (2026-11-07, after the AFTER of #346: 512 / 482
# docs/s against ~503, the pool 5.8-6.5 of 11 slots in flight). The look-ahead
# is a `lookahead.Chain` of links, each an `Ahead` computing the moment it is
# added, held up to `_FTS_AHEAD_BATCHES` batches of rows:
#   - after a batch: its carry at the head, then the rows after the cursor;
#   - after an rdf COMMIT (`_fts_after_rdf`): the rows it just made pending.
# The second is the one the node needed. With rdf still extracting (wikipedia:
# 11 M documents), a batch ends with nothing pending past it; the rows the
# next one needs appear one rdf batch at a time, and were parsed only when fts
# came round again, while the pipeline thread waited. The synthetic run of
# scheduling-log.md (2026-11-07) shows it: 10 of 20 fts batches were the carry
# alone, written as a batch of its own.
_FTS_NEXT = (
    "SELECT rowid AS rid, * FROM documents "
    "WHERE in_scope=1 AND rdf_done=1 AND fts_done=0 AND embed_done=? AND rowid>? "
    "AND error IS NULL AND retries<? ORDER BY rowid LIMIT ?")
#: a look-ahead's rows read again, by rowid, in parts of this many (the `IN`
#: size `_RESIDUAL_SQL` sends too; plan-checked at it)
_FTS_RECHECK = "SELECT rowid AS rid, * FROM documents WHERE rowid IN ({marks})"
_FTS_RECHECK_PART = 500
#: the look-ahead of each manifest, keyed on its path (pitfall 12)
_fts_ahead = lookahead.Held()
#: set on a PIPELINE thread: the one thread that comes back for a look-ahead.
#: Elsewhere (a deposit's stage call, a tool, the main loop's rollback) the
#: stage parses and writes one batch at a time, as before.
_ahead_here = threading.local()
#: the result a row gets in a look-ahead whose row changed after its parse:
#: skipped like a failed peer, and parsed again from its new state
_CHANGED = (False, {"type": "Changed", "msg": "the row changed after its parse"})


def _fts_overlap() -> bool:
    """Whether this stage call leaves the next batch parsing behind it: on a
    pipeline thread, with a parse pool and no node-profile limit below it
    (`parallel.prefetch_allowed`: a second batch in flight beside the one
    being cut would hold twice the profile's parts), and only while the node
    runs parsing — never after a stop, and never under a mode that holds
    parsing (pitfall 16: what stops for SIGTERM stops for the mode)."""
    return (bool(config.FTS_OVERLAP) and getattr(_ahead_here, "on", False)
            and not _stop.is_set() and not _parse_held.is_set()
            and parallel.prefetch_allowed())


def _fts_class(r) -> int:
    """The class of a pending row in the scope index's order: 0 not yet
    embedded, 1 embedded already (a carried collection's rows)."""
    return 1 if r["embed_done"] else 0


def _fts_pending(r, kind: int = 0) -> bool:
    """Still a fresh text-index candidate of the look-ahead's class `kind`,
    in its order."""
    return (r["in_scope"] == 1 and r["rdf_done"] == 1 and r["fts_done"] == 0
            and _fts_class(r) == kind and r["error"] is None
            and int(r["retries"] or 0) < config.MAX_RETRIES)


def _fts_recheck(con, rids: list[int]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for start in range(0, len(rids), _FTS_RECHECK_PART):
        part = rids[start:start + _FTS_RECHECK_PART]
        for r in con.execute(_FTS_RECHECK.format(marks=",".join("?" * len(part))), part):
            out[int(r["rid"])] = dict(r)
    return out


#: how many batches of rows the look-ahead holds at most (computed or
#: computing, not yet taken): the batch the next round takes, and one behind
#: it whose parts fill its tail. While a batch is written the chain is
#: extended behind it, so the parent holds up to THREE batches' rows and
#: results at once (one written, two held), against #346's two: a batch is
#: tens of MB of chunk text, small beside the worker's cap, and München's
#: AFTER reads the parent's anon memory with the docs/s
_FTS_AHEAD_BATCHES = 2


def _fts_ahead_rows(want: int) -> int:
    """THE ROWS THE LOOK-AHEAD HOLDS: two batches', and never fewer than the
    pool parses at once — its children, each with a task queued behind it
    (`parallel.IN_FLIGHT_PER_CHILD`). München, 2026-11-09, normattiva-nemo's
    text index: long documents (138–185 chunks each) made the sizer take 1–2
    documents a batch (it sizes by document, and a long one costs seconds),
    so two batches ahead were 2–4 documents and ~2 of the pool's 11 children
    parsed them; the wait for those parses counted in the batch's time, which
    made the next batch as small: 1.6–2.8 docs/s, 220–390 chunks/s, against
    ~1,070 chunks/s on its short documents. With the pool's window held, the
    long documents parse side by side, the wait goes, and the sizer's batch
    grows back by itself. A collection whose batch is already the larger
    (wikipedia: hundreds of documents) is unchanged."""
    return max(_FTS_AHEAD_BATCHES * want, parallel.processes() * parallel.IN_FLIGHT_PER_CHILD)


def _fts_link(collection, rows: list, known: list, names: bool) -> lookahead.Ahead:
    """One link of the look-ahead: `rows`' parse, the ones not `known`
    computed by `parallel.fts_for_rows` on a daemon thread from now on.

    CONTROLLED (P4 of the 2026-11-21 review: an abandoned take only cancelled
    the Future, the compute went on holding the large lane, and the stage
    parsed the same rows again): the parse stops at its next part boundary
    when the link is let go of, the worker stops or its mode holds parsing
    (`parallel.controlled`, a large part's own process terminated), and it
    beats while it works within its bound, so the take waits for a large
    act's parse instead of parsing it a second time (`lookahead.Chain.take`)."""
    def parse(todo, control):
        with parallel.controlled(stop=_AnyStop(control, _stop, _parse_held), beat=control.beat):
            return parallel.fts_for_rows(collection, todo, names=names)
    return lookahead.Ahead(rows, known, parse, name=f"fts-ahead-{collection.name}", controlled=True)


def _fts_enough(pairs: list, budget: int | None = None) -> bool:
    """A batch's chunk budget (`fts_sizes`; FTS_BATCH_CHUNKS without one)
    reached by what is in hand (stage_fts cuts there)."""
    cap = config.FTS_BATCH_CHUNKS if budget is None else budget
    return sum(len(v["chunks"]) for _r, (ok, v) in pairs if ok) >= cap


def _fts_extend(con, collection, chain: lookahead.Chain, want: int, names: bool) -> int:
    """The pending rows after the chain's cursor, up to its bound, added as
    links of at most `want` rows — a batch's own size, so a link is cut into
    the parts a batch always was (parallel.PARTS_PER_CHILD). A SQLite read
    on the pipeline thread, outside any transaction (`_FTS_NEXT`, the scope
    index from a rowid). Returns the rows added."""
    room = _fts_ahead_rows(want) - chain.held()
    added = 0
    while room > 0:
        n = min(room, want)
        rows = [dict(r) for r in con.execute(_FTS_NEXT, (chain.kind, chain.cursor, config.MAX_RETRIES, n))]
        if not rows:
            break
        chain.add(_fts_link(collection, rows, [None] * len(rows), names),
                  max(int(r["rid"]) for r in rows))
        added += len(rows)
        room -= len(rows)
        if len(rows) < n:
            break                           # the pending set ends here, for now
    return added


def _fts_take_ahead(con, row, collection) -> list | None:
    """The look-ahead's rows with their results, `row` first, as many links
    as a batch takes — when this round's selected row is the one it starts
    at and is unchanged; None otherwise (the look-ahead is then let go of),
    and the stage selects and parses as it always did."""
    key = str(collection.manifest_path)
    chain = _fts_ahead.get(key)
    if chain is None:
        return None
    head = chain.head()
    if row["fts_done"] or head is None or head["uid"] != row["uid"]:
        _fts_ahead.drop(key)
        return None
    # BOUNDED (§3 rule 2): ONE bound for every link the batch waits for; the
    # parse is `parallel.compute`, whose own watchdog and in-process fall-back
    # run inside it. The first link is waited for while its parse beats —
    # alive within compute's own bound (P4) — and one quiet for the bound is
    # abandoned (its parse told to stop) and parsed here, as a batch always was
    want, budget = fts_sizes(collection)
    taken = chain.take(want, lambda pairs: _fts_enough(pairs, budget),
                       timeout=config.PARSE_TIMEOUT_S)
    if taken is None:
        _fts_ahead.drop(key)
        return None
    current = _fts_recheck(con, [int(r["rid"]) for r, _ in taken])
    out = []
    for r, res in taken:
        now = current.get(int(r["rid"]))
        if now == r:
            out.append((r, res))
        elif now is not None and now["uid"] == r["uid"] and _fts_pending(now, chain.kind):
            out.append((now, _CHANGED))
    if not out or out[0][0]["uid"] != row["uid"] or out[0][1] is _CHANGED:
        _fts_ahead.drop(key)                # the selected row itself changed: parse it now
        return None
    ok, value = out[0][1]
    if not ok and isinstance(value, dict) and value.get("type") == "Stopped":
        # its parse was stopped (a stop or a mode since lifted): parsed now,
        # under this stage's own stop
        _fts_ahead.drop(key)
        return None
    return out


def _fts_start_ahead(con, collection, computed: list, written: set, want: int,
                     names: bool) -> None:
    """Leave the next batches parsing (see above). `computed`: this batch's
    rows with their results, in order; `written`: the uids it writes. What it
    does not write goes back to the head of the chain, its parse carried (a
    failed peer or a changed row parsed again); then the chain is extended."""
    key = str(collection.manifest_path)
    if not _fts_overlap():
        _fts_ahead.drop(key)
        return
    kinds = {_fts_class(r) for r, _ in computed}
    if any(r["rid"] is None for r, _ in computed) or len(kinds) != 1:
        # a batch across the two classes (the last rows not yet embedded and
        # the first embedded ones): the next one is selected afresh, once
        _fts_ahead.drop(key)
        return
    kind = kinds.pop()
    anchor = max(int(r["rid"]) for r, _ in computed)
    chain = _fts_ahead.get(key)
    if chain is None or chain.broken or chain.kind != kind:
        chain = lookahead.Chain(anchor, kind=kind)
        _fts_ahead.put(key, chain)
    else:
        chain.cursor = max(chain.cursor, anchor)
    left = [(r, res) for r, res in computed if r["uid"] not in written]
    if left:
        chain.prepend(_fts_link(collection, [r for r, _ in left],
                                [res if res[0] else None for _, res in left], names))
    _fts_extend(con, collection, chain, want, names)


def _fts_after_rdf(con, collection) -> None:
    """An rdf commit's rows are text-index candidates now: to the look-ahead
    at once, while the thread goes on (see above). Only where a look-ahead is
    held — after this collection's first fts batch on its pipeline thread —
    and never a round's problem: an optimisation that fails is let go of."""
    key = str(collection.manifest_path)
    chain = _fts_ahead.get(key)
    if chain is None or chain.broken:
        return
    if not _fts_overlap():
        _fts_ahead.drop(key)
        return
    try:
        _fts_extend(con, collection, chain, fts_sizes(collection)[0],
                    fts.names_capable(collection))
    except Exception:   # noqa: BLE001 — the next fts round selects and parses afresh
        _fts_ahead.drop(key)


def drop_fts_ahead(collection=None) -> None:
    """The look-ahead let go of: a pipeline thread's exit, and tests."""
    if collection is None:
        _fts_ahead.reset()
    else:
        _fts_ahead.drop(str(collection.manifest_path))


#: the uids a stage's batch wrote, for what runs after its commit
#: (`_execute_step`): the shared text index's pushes (app/hold/text_index.py)
_committed = threading.local()
#: whether this thread's last step was deferred for MEMORY (`_execute_step`):
#: its pipeline thread waits WORKER_IDLE_SLEEP before it selects again, where
#: a row the pool cannot take now would otherwise be asked for in a loop
_deferral = threading.local()
#: THE ROW A BATCH'S FAILURE IS RECORDED ON, when it is not the selected row
#: (`uid`; defect 2 of the EUR-Lex5 review, 2026-11-23): the selected row
#: deferred, the peer that leads in its place (P1). Its failure — its own, or
#: the batch's (an index commit, the marks), which the lead always answered
#: for — was written by `_execute_step` onto the SELECTED row's uid: the
#: deferred row errored out of every selection, the failing lead untouched.
#: Set by `stage_rdf` / `stage_fts`, reset and read by `_execute_step`
_lead = threading.local()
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
    return _AnyStop(_stop, _parse_held)


def _deferred_row(err) -> bool:
    """A per-row result the pool deferred — the large lane or the pool's
    memory (MemoryWait), or its batch stopped (Stopped): the row is left
    pending, untouched, and the batch's other rows are written."""
    return isinstance(err, dict) and err.get("type") in ("MemoryWait", "Stopped")


def _reads_shared(collection) -> bool:
    """A sister that READS a shared text index (app/hold/text_index.py): its index
    stage copies its writer's marks instead of indexing; never selected for
    fts here, so a document its writer has not reached costs it nothing."""
    if collection is None:
        return False
    try:
        return text_index.role(collection).reader
    except Exception:   # noqa: BLE001 — a doubt reads as on its own: it indexes
        return False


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
    rows, walked = text_index.pending_rows(con, collection, fts_version=config.FTS_VERSION,
                                           entity_version=config.ENTITY_VERSION)
    if not rows:
        return False
    t0 = time.monotonic()

    def _after(copied):
        bundle_genesis.announce(collection, [r["uid"] for r in copied])
        reopened = bundle_genesis.reopen_finals_for_range(
            con, collection, (r["native_id"] for r in copied))
        if reopened:
            db.log_event(con, "info", "genesis",
                         f"fts crossed the range of final shard(s) {', '.join(reopened)}: "
                         f"reopened for one more pass")
    copied = text_index.copy_marks(con, collection, role, rows, after=_after)
    if not copied:
        return False
    took = time.monotonic() - t0
    _batch_log(con, "fts", collection,
               f"copied {len(copied)} documents' index marks from {role.writer}, whose text index "
               f"this collection reads ({took:.2f}s{', walking' if walked else ''})",
               docs=len(copied), secs=took, emit=True)
    sched.scheduler().demand(embed_resource(collection), collection.name)
    return True


def stage_fts(con, row, collection) -> None:
    """Index `row`, and as many other fts-pending documents as the batch caps
    allow, through ONE tantivy commit.

    A writer costs a 64 MB allocation, a commit and a merge wait no matter
    how little was written, so one writer per document is a fixed toll on
    every document in the corpus. Batching pays it once per batch instead.

    The ORDER is what keeps invariant 2: every document is indexed, THEN the
    single commit lands (inside fts.index_books), THEN the rows are marked.
    A crash anywhere before the mark leaves those documents unmarked, and
    re-running re-indexes over the same delete-then-insert keyed on book_id —
    lossless, and truthful about what is actually done. Marking before the
    commit is the one ordering that would lose data.

    Only `row` may fail the round — or, `row` deferred, the peer that leads
    in its place (`_lead`). A peer that cannot load its chunks, or
    cannot be entity-tagged, is dropped rather than blamed on `row`: it keeps
    its pending state and records its own error when its own turn comes.

    THE NEXT BATCHES PARSE WHILE THIS ONE IS WRITTEN (on a pipeline thread
    with a pool: the look-ahead above, a chain of links). This batch's rows
    past its cut go back to the head of the chain and the rows after it are
    added, before its index commit; an rdf commit adds its rows too
    (`_fts_after_rdf`); the next round takes whole links from the head. The
    ORDER above holds per batch: this batch's marks name only this batch's
    documents, written after this batch's commit; the batches behind it have
    written nothing at all until their own turn, so a stop or a crash in
    between loses only a parse.
    """
    # LOADS AND THE TANTIVY COMMIT RUN OUTSIDE ANY SQLITE TRANSACTION
    # (CLAUDE.md: long non-DB work stays outside the transaction). Chunking
    # is pure compute — a genome chromosome takes the better part of an
    # hour — and holding BEGIN IMMEDIATE across it wedged genome-hg38's
    # manifest solid (observed live: every discovery/event/acquire write
    # "database is locked" for 68+ minutes). Invariant 2's ordering is
    # untouched: index, THEN the tantivy commit, THEN the marks — only the
    # marks are SQLite writes, so the transaction opens just before them
    # (see the BEGIN IMMEDIATE below; _execute_step commits it).
    t0 = time.monotonic()
    want, budget = fts_sizes(collection)
    _prefetch_ahead(con, collection, "fts", row)
    # a collection whose records are also found by NAME (wikidata, operator
    # 2026-10-24): the same parse gives each record's names (fts.search_names)
    with_names = fts.names_capable(collection)
    # the children read refs.db to tag each document (refs.read_store): its
    # schema is made here, by the worker, before they open it
    refs.get_store()
    # (row, (ok, value)) per document, in order, `row` first: parsed while the
    # batch before was written, or here
    t_parse = time.monotonic()
    computed = _fts_take_ahead(con, row, collection)
    ahead = computed is not None
    if computed is None:
        peers = _fts_peers(con, collection, row, want - 1) if want > 1 else []
        rows = [_with_rid(con, row), *(dict(p) for p in peers)]
        # the batch's fetch/parse/chunk goes to the PARSE POOL (amendment 47):
        # one (ok, chunks) per row, in order; the selected row's failure IS the
        # round's, a peer's failure drops the peer. In the worker's rounds it
        # stops at a part boundary with the worker or its mode (P7, `_execute_step`)
        computed = list(zip(rows, parallel.fts_for_rows(collection, rows, names=with_names)))
    # THE BATCH'S TIME, SPLIT (München, 2026-11-09: normattiva-nemo's long
    # documents, batches of 1-2 at 1.6-25 s each, could not be told apart as
    # parse-bound or commit-bound from the total): the parse waited for or
    # done here, then the index commit, then the marks
    parse_s = time.monotonic() - t_parse
    names_of: dict[str, tuple | None] = {}
    entities_of: dict[str, list[str]] = {}

    def _unpack(r, value):
        names_of[r["uid"]] = value.get("names")
        entities_of[r["uid"]] = value["entities"]
        return value["chunks"]
    first_row, (ok, first) = computed[0]
    rest = computed[1:]
    deferred = None                     # the selected row, deferred (P1)
    if not ok:
        if not _deferred_row(first) or not any(o for _r, (o, _v) in rest):
            parallel.raise_for(first)
        # THE SELECTED ROW DEFERRED (P1 of the 2026-11-21 review): it stays
        # pending, untouched, and costs itself — never its batch, which a
        # large act deferred round after round would otherwise hold back for
        # as long as the lane is busy. The first peer that answered leads, and
        # answers for the batch's failure in its place (`_lead`); the deferred
        # row goes back to the look-ahead with the rows not written
        deferred = (first_row, first)
        i = next(i for i, (_r, (o, _v)) in enumerate(rest) if o)
        first_row, (ok, first) = rest[i]
        rest = rest[i + 1:]
        _lead.uid = first_row["uid"]
    chunks = _unpack(first_row, first)
    batch = [(first_row, chunks)]
    n_chunks = len(chunks)
    for peer, (ok, peer_value) in rest:
        # the chunk cap, and the batch's own size: what the look-ahead hands
        # over is whole links, and may hold more rows than a batch takes
        if n_chunks >= budget or len(batch) >= want:
            break
        if not ok:
            continue            # a peer never fails the round
        peer_chunks = _unpack(peer, peer_value)
        batch.append((peer, peer_chunks))
        n_chunks += len(peer_chunks)
    # THE NEXT BATCHES TO THE POOL NOW, before this one's index commit and
    # marks: the children parse them while this thread writes (a SQLite read
    # here, outside any transaction; nothing of them is written this round)
    if not row["fts_done"]:
        _fts_start_ahead(con, collection, computed, {r["uid"] for r, _ in batch}, want,
                         with_names)
    # PARSED AND NOT WRITTEN: the peers past the cut. The look-ahead carries
    # them into the next batch; where none is held they are parsed again, and
    # the line says which (2026-11-24: 240 MB parsed for a batch that wrote
    # 28, and no line had the number)
    past = sum(1 for _r, (o, _v) in computed if o) - len(batch)
    carried = _fts_ahead.get(str(collection.manifest_path)) is not None

    # the validity columns of a versioned collection (app/engines/validity.py), read
    # before the lock like every other load; `{}` for every other collection
    from app.engines import validity
    cols = validity.columns_for(con, collection, [int(r["native_id"]) for r, _ in batch])
    t_index = time.monotonic()
    fts.index_books(((r["lang"], int(r["native_id"]), ch, cols.get(int(r["native_id"])),
                      names_of.get(r["uid"]))
                     for r, ch in batch), collection)
    index_s = time.monotonic() - t_index

    # the tantivy commit landed; only the tags and marks remain — SQLite
    # writes, seconds for a batch. THIS is where the write lock begins
    # (unless a caller already opened one — direct callers in tests and
    # legacy paths wrap the whole stage; their commit covers these writes).
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    now = int(time.time())
    # the selected document first and unguarded: its failure IS the round's.
    # Its tags were computed by the child that cut it (parallel kind `fts`).
    marks = [(first_row["rid"], first_row["uid"], len(chunks), sum(c["tokens"] for c in chunks))]
    tags = {first_row["uid"]: entities_of[first_row["uid"]]}
    for peer, peer_chunks in batch[1:]:
        try:
            mark = (peer["rid"], peer["uid"], len(peer_chunks),
                    sum(c["tokens"] for c in peer_chunks))
            tag = entities_of[peer["uid"]]
        except Exception:   # noqa: BLE001 — indexed but left unmarked, so it
            continue        # simply re-runs; never poisons the selected row
        marks.append(mark)
        tags[peer["uid"]] = tag
    if cols:
        # A MARK FROM THE COLUMNS READ (V6 of the 2026-11-21 review): the
        # daily roll, or a neighbour's rdf, may have moved a row's validity
        # columns — and reset its fts_done — since they were read above for
        # its index rows. Inside this write transaction nothing moves them
        # now: a row whose columns are not the ones written is left unmarked,
        # its reset kept, and is indexed again with its new columns
        nid_of = {r["uid"]: int(r["native_id"]) for r, _ch in batch}
        moved = validity.moved_since(con, {nid_of[m[1]]: cols[nid_of[m[1]]] for m in marks
                                           if nid_of.get(m[1]) in cols})
        if moved:
            marks = [m for m in marks if nid_of.get(m[1]) not in moved]
            db.log_event(con, "info", "fts",
                         f"{len(moved)} document(s) left to index again: their validity columns moved "
                         f"while they were indexed (the daily roll, or a version recorded)")
    # ONE statement each for the batch (measured: scheduling-log.md,
    # 2026-11-07). Neither can fail for one row and not the others: no column
    # written is in a unique index or carries a check, and the tags are a set
    # per distinct uid — what can fail is the connection, and that fails the
    # selected row's own write as it always did. The marks first: the batch's
    # table and scope-index pages are still in the cache from its selection.
    _mark_indexed_many(con, [m for m in marks if m[0] is not None], now)
    entities.write_tags_many(con, tags)
    # these documents are embed candidates once the marks commit: a LOCAL
    # archive's demand learns them here instead of re-walking the manifest
    # (genesis._candidate_shards; "Demand is announced, not polled")
    bundle_genesis.announce(collection, [r["uid"] for r, _ in batch])
    # A document that clears fts inside a FINAL shard's id range is a
    # document the archive holds a published vector for and can no longer
    # deliver — `final` is decided from documents still UPSTREAM of fts, so
    # one that crosses fts during the pass is counted as "not waiting"
    # while never having been offered the shard. Reopening the shard is a
    # ledger write inside this same transaction, so it lands with the marks
    # that caused it or not at all (invariant 2). See
    # genesis.reopen_finals_for_range — measured 38,324 documents stranded
    # this way on pubmed.
    reopened = bundle_genesis.reopen_finals_for_range(
        con, collection, (r["native_id"] for r, _ in batch))
    # the sisters reading this index copy these marks once they commit
    # (`_execute_step`, text_index.indexed)
    _committed.fts = [m[1] for m in marks]
    if reopened:
        db.log_event(con, "info", "genesis",
                     f"fts crossed the range of final shard(s) "
                     f"{', '.join(reopened)}: reopened for one more pass, so "
                     f"their published vectors are imported rather than recomputed")
    took = time.monotonic() - t0
    _fts_measured(collection, [len(ch) for _r, ch in batch], took)
    # "parsed ahead": this batch was parsed while the one before it was
    # written (the look-ahead) — the line says which, for the log read as a
    # time series (tools/sched_measure.sh reads only the counts before it)
    _batch_log(con, "fts", collection,
               f"indexed {len(batch)} documents / {n_chunks} chunks in one commit ({took:.1f}s: "
               f"parse {parse_s:.1f}, index {index_s:.1f}, the rest {max(0.0, took - parse_s - index_s):.1f}"
               + (", parsed ahead)" if ahead else ")")
               + (f"; {past} more parsed, {'carried to the next batch' if carried else 'thrown away'}"
                  if past > 0 else "")
               + (f"; {deferred[0]['uid']} deferred, left pending ({str(deferred[1].get('msg', ''))[:200]})"
                  if deferred else ""),
               docs=len(batch), chunks=n_chunks, secs=took, emit=len(batch) > 1 or deferred is not None,
               waited=parse_s)

#: how long a collection's embed stage stays idle before its encoder's pin
#: is restored (app/engines/model_pins.py): the idle boundary of the stage (two
#: settle beats, as long as an idle on-demand embedder stayed loaded before
#: 2026-11-08; a preloaded encoder stays loaded, unpinned, after it)
PIN_IDLE_S = 120.0
#: the worker's holds on its encoders: holder -> [documents in use, last used]
_pins: dict[str, list] = {}
_pins_lock = threading.Lock()


def _pin_begin(collection, recipe) -> str:
    """THE EMBED STAGE PINS ITS ENCODER from its first batch to its idle
    boundary (operator, 2026-10-23: "model eviction during processing shall
    be forbidden … a slow down is acceptable, breaking a processing mid way
    is not"). Counted in, so a document of several hours is never released
    under itself; `_release_idle_pins` restores it once nothing has used it
    for PIN_IDLE_S. Never raises, never waits beyond model_pins' timeouts."""
    holder = f"{model_pins.WORKER}embed {collection.name}"
    with _pins_lock:
        entry = _pins.setdefault(holder, [0, 0.0])
        entry[0] += 1
    try:
        model_pins.hold(getattr(recipe, "url", None), getattr(recipe, "model", None),
                        holder, collection=collection.name)
    except Exception:   # noqa: BLE001 — a pin is a safeguard, never a gate
        pass
    return holder


def _pin_end(holder: str) -> None:
    with _pins_lock:
        entry = _pins.get(holder)
        if entry is not None:
            entry[0] = max(0, entry[0] - 1)
            entry[1] = time.time()


def _release_idle_pins(now: float | None = None) -> list[str]:
    """The settle beat's: the pins of embed stages idle for PIN_IDLE_S go,
    each model back to its state before. Under the lock, so a stage that
    starts meanwhile pins afresh rather than losing its pin."""
    now = time.time() if now is None else now
    gone: list[str] = []
    with _pins_lock:
        for holder, (n, last) in list(_pins.items()):
            if n == 0 and now - last >= PIN_IDLE_S:
                del _pins[holder]
                model_pins.release(holder)
                gone.append(holder)
    return gone


def _possessed_vectors(con, collection, row, chunks) -> dict:
    """chunk_id -> vector for this document from an accepted bundle held
    here that holds the record as it is now (app/share/possession.py
    `held_vectors`): the embed stage carries them instead of asking the
    encoder. RULE 1 — Perugia, 2026-10-23: since its resume it embedded
    12,921 chunks of gutenberg that the node's predecessor bundles, held
    there as files, already carried, and published them as 145 new bundles.
    {} for a document no held bundle covers, a collection with no Codex,
    or any doubt (the encoder then embeds, as before)."""
    codex = getattr(collection, "codex", None)
    if codex is None or not chunks:
        return {}
    try:
        from app.share import possession
        root = collections_mod.louise_root() / "collections"
        # the POSSESSION OF THE RECORD'S PART alone (`possession.holding`):
        # the whole collection's index was ~680 B a uid held, 25 GiB for
        # pubmed, built on the first embed after a start and kept (the worker
        # OOM-killed every 3–6 min, 2026-11-08). FIRST whether an accepted
        # bundle holds the record: most records of most collections are held
        # by none, and then nothing more is looked up
        found = possession.holding(root, collection.name, codex, con, row["uid"], row["native_id"])
        if found is None:
            return {}
        held, part_hash = found
        if row["uid"] not in held:
            return {}
        keys = row.keys() if hasattr(row, "keys") else ()
        # the record's hash in the current snapshot, as possession judges it:
        # the manifest's column is NULL on a peer that never filled it
        # (Perugia: all 79,659 rows) — then the part's, never the whole
        # collection's (pubmed: 40 M hashes per embed thread, the worker
        # OOM-killed at 46 GB, 2026-10-30)
        content_hash = (row["content_hash"] if "content_hash" in keys else None) or part_hash
        if not content_hash:
            return {}
        return possession.held_vectors(root, collection.name, codex, con, row["uid"], content_hash,
                                       [c["id"] for c in chunks], held=held)
    except Exception:   # noqa: BLE001 — any doubt embeds
        return {}


def _holds_all(held, book_id: int, chunks) -> bool:
    """The vector table already holds every one of these chunks, text for
    text (`held`: the group's one read, `embeddings.held_chunks`): a reused
    document asks no bundle for anything — and so builds no possession index
    (pubmed's re-embedding by reuse, 2026-10-30)."""
    if held is None or not chunks:
        return False
    have = held.of(book_id)
    if len(have) < len(chunks):
        return False                    # never written, or written in part
    return all((have.get(c.get("id")) or {}).get("text") == c.get("text") for c in chunks)


def _given(con, collection, row, chunks) -> dict:
    """`upsert_book`'s `given=`, only when a held bundle gives something."""
    got = _possessed_vectors(con, collection, row, chunks)
    return {"given": got} if got else {}


def stage_embed(con, row, collection) -> None:
    chunks = _load_chunks(row, collection)
    # lock_con serializes the delete+add pair against a concurrent bundle
    # import in another process (app/bundles/writer_lock.py). Passing it here
    # is what makes the importer's lock mean anything.
    started = time.time()
    counts = embeddings.EmbedCounts()
    stats.recorder().set_in_flight(collection.name, 1)
    pin = _pin_begin(collection, collections_mod.recipe_for(collection))
    try:
        # `stop` bounds SIGTERM to one slice: a 5,335-chunk document is
        # 5.3 h of encoder time, and "finish the current unit" has to mean
        # something shorter than that (invariant 2 — smaller where a
        # document is not possible). What is written stays written.
        from app.engines import validity
        cols = validity.columns_for(con, collection, [int(row["native_id"])]).get(int(row["native_id"]))
        embeddings.upsert_book(int(row["native_id"]), row["lang"], chunks,
                               collection, lock_con=con, stop=_embed_stop,
                               reuse=embeddings.may_reuse(row), counts=counts,
                               columns=cols, **_given(con, collection, row, chunks))
        if cols:
            # a document whose every vector was kept rewrote no row: the two
            # columns follow the version table in place (app/engines/validity.py) —
            # marked synced only while they are still the ones written (V6)
            embeddings.sync_columns(int(row["native_id"]), cols, collection, lock_con=con, refuse=True)
            validity.mark_synced_if(con, row["uid"], cols)
    finally:
        stats.recorder().set_in_flight(collection.name, 0)
        _pin_end(pin)
    # Timed around the encoder call only — not around _load_chunks, and not
    # around the manifest write below — so the figure on the Stats page is
    # the endpoint's throughput and nothing else. Comparing a CPU encoder
    # with a GPU one is the whole point of measuring it. A document whose
    # every vector was kept is not encoder work, and is not recorded.
    _record_embedded(collection, started, counts)
    bundle_ledger.clear_verification(con, row["uid"])   # no longer imported provenance
    # V6 (2026-11-21): a versioned record is marked only while its columns
    # are the ones its vectors were written with, in ONE statement (no
    # transaction here): a roll or a neighbour's record that reset it
    # meanwhile keeps its reset, and the next round writes the new columns
    sql = "UPDATE documents SET embed_done=1,embed_version=?,updated_at=? WHERE uid=?"
    params: tuple = (config.EMBED_VERSION, int(time.time()), row["uid"])
    if cols:
        cond, more = validity.still(row["uid"], cols)
        sql, params = f"{sql} AND {cond}", params + more
    if not con.execute(sql, params).rowcount and cols:
        db.log_event(con, "info", "embed",
                     "left to embed again: its validity columns moved while it was embedded "
                     "(the daily roll, or a version recorded)", row["uid"])
    db.log_event(con, "info", "embed",
                 f"embedded {counts.embedded} chunks, reused {counts.reused}"
                 + (f" ({counts.crossed} from other versions)" if counts.crossed else ""), row["uid"])


def _record_embedded(collection, started: float, counts) -> None:
    """The Stats page's encoder throughput: only what reached the encoder."""
    if counts.embedded:
        stats.recorder().record_embed(
            collection.name, seconds=time.time() - started, docs=1,
            chunks=counts.embedded, chars=counts.chars)

# The lazy queue's eligibility predicate and its cleanup, shared by every
# selector that serves the queue (_next_book, _next_embed, _embed_candidates)
# so the three cannot drift apart — they carried three copies, and the
# missing filters below were missing from all three.
#
# `error IS NULL AND retries<?` is here for the same reason the rdf and fts
# selections have it: a queued document that CANNOT be embedded was
# otherwise re-picked every round forever, and because the queue is consulted
# before rdf/fts, one such document starves the whole collection.
# CROSS JOIN is load-bearing: it pins the join order to queue -> documents
# (SQLite treats CROSS JOIN as "do not reorder"). With a plain JOIN the
# planner inverted it — SEARCH documents (in_scope, rdf_done) probing the
# queue per row — which scans every rdf-done document to serve a queue
# that is usually EMPTY. Measured live on pubmed: 4.9 s per call at 3.6M
# rdf-done rows, paid at the top of EVERY _next_book, and growing with
# rdf progress — this one query was the pipeline's ~10x brake. Queue-first
# is one tiny scan (the lazy queue holds at most a few hundred rows) plus
# one uid probe per row.
_QUEUE_ELIGIBLE = """
    SELECT d.* FROM embed_queue q CROSS JOIN documents d ON d.uid=q.uid
    WHERE d.in_scope=1 AND d.rdf_done=1 AND d.error IS NULL AND d.retries<?
      AND (d.embed_done=0 OR (d.embed_done=1 AND d.embed_version < ?))
    ORDER BY q.priority DESC, q.ts LIMIT ?"""

# NOT EXISTS, never `uid NOT IN (SELECT ...)`: the IN form materialises EVERY
# not-yet-embedded uid as a list in order to test a handful of queue rows.
# Measured live on pubmed (33.4M documents, 17 queue rows): 22.3s to delete
# ZERO. This form is one index probe per queue row. It also retires rows the
# selection above can no longer serve, so an errored or retry-exhausted
# document does not sit in the queue forever.
_QUEUE_CLEANUP = (
    "DELETE FROM embed_queue WHERE NOT EXISTS ("
    " SELECT 1 FROM documents d WHERE d.uid=embed_queue.uid"
    "  AND d.embed_done=0 AND d.error IS NULL AND d.retries<?)")

# Why no ORDER BY on the rdf/fts selections: they used to end
# `ORDER BY CAST(native_id AS INTEGER)`, and the CAST makes every index
# unusable — SQLite builds a TEMP B-TREE over the whole candidate set to
# return one row. Measured live on pubmed: 10.0s with it, 0.000s without.
# Nothing depends on the order. Each stage flips its own done flag, so the
# document leaves the candidate set and the next call returns the next one;
# every document is still processed exactly once. Index order (from
# idx_documents_scope) replaces numeric native_id order, which was only ever
# cosmetic. The backfill keeps `ORDER BY (lang='en')` — non-English first is
# a deliberate priority (rarest knowledge) — and drops only the CAST
# tiebreaker.
_RDF_PENDING = (
    "SELECT * FROM documents WHERE in_scope=1 AND rdf_done=0 AND error IS NULL "
    "AND retries<? LIMIT 1")

# Split in two so the common case is an index prefix on idx_documents_scope
# (in_scope, rdf_done, fts_done) instead of an OR that cannot use the
# fts_done column at all. See the interleaving note in _next_book.
_FTS_FRESH = (
    "SELECT * FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done=0 "
    "AND error IS NULL AND retries<? LIMIT 1")

_FTS_REINDEX = (
    "SELECT * FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done=1 "
    "AND error IS NULL AND retries<? AND (fts_version<? OR entity_version<?) "
    "LIMIT 1")

# The reindex selection above is the ONE query here that no index can
# answer: `fts_version < ?` is not in idx_documents_scope, so SQLite walks
# the whole (in_scope, rdf_done, fts_done=1) range to decide there is
# nothing to re-index. Measured on the live node: 16.7 s on wikivec, 18.3 s
# on wikipedia, 127.9 s on pubmed — PER ROUND, on exactly the collections
# that are caught up and should be cheap to skip.
#
# It is therefore walked in WINDOWS of rowid, from a per-collection cursor,
# so no round pays more than one window; when the walk reaches the end
# without a candidate the collection is marked done for this (fts_version,
# entity_version) pair and costs nothing at all until a version bumps —
# which is the only thing that can create work here.
# The window is a ROWID range, and the `+` prefixes are what make it one:
# with the scope columns indexable SQLite prefers idx_documents_scope
# (in_scope, rdf_done, fts_done, embed_done, rowid) and — because
# embed_done sits between the constrained prefix and the rowid tail — it
# cannot use `rowid>?` as a range at all, so every window re-walked the
# whole 28M-row (1,1,1) range: 5.4 s per window, measured, which is the
# same defect one level down. Forced onto the integer primary key a window
# visits exactly its own rows (~0.3 s per 200k), and the walk ends.
_REINDEX_WINDOW = 200_000        # the starting width; sizing.py adjusts it
_REINDEX_WINDOW_MIN = 1_000      # below this the walk would never finish
_REINDEX_WINDOW_MAX = 2_000_000
_FTS_REINDEX_WINDOWED = (
    "SELECT * FROM documents WHERE rowid>? AND rowid<=? "
    "AND +in_scope=1 AND +rdf_done=1 AND +fts_done=1 "
    "AND error IS NULL AND retries<? AND (fts_version<? OR entity_version<?) LIMIT 1")
# path -> (fts_version, entity_version, cursor rowid, max rowid, done)
_reindex_cursor: dict[str, tuple[int, int, int, int, bool]] = {}


def reset_reindex_cursors() -> None:
    _reindex_cursor.clear()


def _reindex_key(con, collection) -> str:
    """The cursor's identity: the manifest PATH (two collections can share
    a name and point at different files — the rule the residual sets and
    the counts cache each learned separately). Callers that pass no
    collection still get their own entry from the connection, which knows
    which collection it belongs to; keying those on "" made ONE finished
    walk suppress every other collection's re-index."""
    if collection is not None:
        key = str(collection.manifest_path)
        _remember_label(key, collection.name)
        return key
    return str(getattr(con, "collection_name", "") or id(con))


def _next_reindex(con, collection):
    """One window of the version-driven re-index walk, or None."""
    key = _reindex_key(con, collection)
    versions = (config.FTS_VERSION, config.ENTITY_VERSION)
    state = _reindex_cursor.get(key)
    if state is None or state[:2] != versions:
        top = con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
        state = (*versions, 0, int(top), False)
    if state[4]:
        return None                      # nothing to re-index at these versions
    start = state[2]
    # The window is a rowid RANGE, and what it costs depends on how many
    # rows it happens to hold — not on its width, so there is no rate to
    # size it from. It is adjusted from the last probe instead
    # (app/node/sizing.py `note_window`). Measured live at 498 ms on pubmed with
    # a fixed 200k window, on a query that runs every round of a
    # caught-up collection.
    width = sizing.sizer().window(key, default=_REINDEX_WINDOW,
                                  lo=_REINDEX_WINDOW_MIN, hi=_REINDEX_WINDOW_MAX)
    end = min(start + width, state[3])
    probe = time.monotonic()
    row = con.execute(_FTS_REINDEX_WINDOWED,
                      (start, end, config.MAX_RETRIES, *versions)).fetchone()
    sizing.sizer().note_window(
        key, seconds=time.monotonic() - probe,
        target_s=config.REINDEX_PROBE_TARGET_S, default=_REINDEX_WINDOW,
        lo=_REINDEX_WINDOW_MIN, hi=_REINDEX_WINDOW_MAX)
    if row is not None:
        # stay in this window: the batch takes its peers from it, and the
        # next round re-enters here until the window is clean
        _reindex_cursor[key] = (*versions, start, state[3], False)
        return row
    done = end >= state[3]
    _reindex_cursor[key] = (*versions, end, state[3], done)
    return None

# The inter-phase queue BELOW fts: documents that have cleared the index
# and are waiting for a vector. Bounded by the same LIMIT trick as
# _FTS_BACKLOG — the question is "are there at least N", never "how many".
_EMBED_BACKLOG = (
    "SELECT COUNT(*) FROM (SELECT 1 FROM documents WHERE in_scope=1 AND rdf_done=1 "
    "AND fts_done=1 AND embed_done=0 AND error IS NULL AND retries<? LIMIT ?)")


# Bounded on purpose: the inner LIMIT stops the count at one batch, so this
# never walks a 33M-row backlog to answer "is there a batch yet".
_FTS_BACKLOG = (
    "SELECT COUNT(*) FROM (SELECT 1 FROM documents WHERE in_scope=1 AND rdf_done=1 "
    "AND fts_done=0 AND error IS NULL AND retries<? LIMIT ?)")


_PHASE_POLL_S = 2.0
_phase_seen: dict[str, tuple[float, bool]] = {}


def reset_phase_memo() -> None:
    _phase_seen.clear()


def _archive_yields(con, collection) -> bool:
    """Should the archive pass stand aside and let fts have the thread?

    THE PHASE CONTROLLER (docs/notes/scheduling.md §10, A2 and A4). A collection's
    stages share one thread, so whichever holds it decides what every stage
    downstream gets to do. An archive pass holds it for up to
    GENESIS_PASS_BUDGET_S — 300 s — and during that time no document
    reaches `fts_done`, so nothing new becomes embeddable and the encoder
    runs dry. That is exactly the burstiness A4 is about: 1,900 embeds/s
    during a pass, zero during the parse phases.

    The rule is deliberately one-directional and cheap: **if the encoder's
    queue is below its low watermark and fts has work ready, fts goes
    first.** Nothing else is inferred, and it cannot rob the archive of its
    thread in the long run, because genesis imports vectors ONLY for
    documents with `fts_done=1` — fts is the archive's upstream as well as
    the encoder's. Running fts is never wasted work for either of them,
    which is what makes this safe without modelling who needs what.
    """
    if config.PHASE_EMBED_LOW <= 0 or _reads_shared(collection):
        return False                 # a reader's writer indexes: nothing here to yield to
    ready = con.execute(_FTS_BACKLOG, (config.MAX_RETRIES, 1)).fetchone()[0]
    if not ready:
        return False                 # nothing to feed it with; let the archive run
    # MEASURED on the node (pubmed 40M, wikivec 22M): this count costs
    # 46.9 ms cold and 3.5 ms warm, because `error IS NULL AND retries<?`
    # are not in idx_documents_scope (in_scope, rdf_done, fts_done,
    # embed_done) and so cost one table lookup per row counted.
    #
    # Dropping those two filters makes it a COVERING index scan at 0.1 ms —
    # 470x cheaper — and that is the WRONG trade, which is worth writing
    # down because the plan output makes it look free. Errored documents
    # would then count as "waiting for a vector", inflating the queue, and
    # an inflated queue is the one direction that hurts: the archive keeps
    # the thread while the encoder actually starves. Undercounting merely
    # delays the archive by one fts batch, and that batch is never wasted.
    #
    # So: keep the exact count, and bound what it can cost by asking it at
    # most every PHASE_POLL_S. The queue moves far more slowly than that.
    key = str(getattr(con, "collection_name", "") or id(con))
    now = time.monotonic()
    seen = _phase_seen.get(key)
    if seen is not None and now - seen[0] < _PHASE_POLL_S:
        return seen[1]
    waiting = con.execute(
        _EMBED_BACKLOG, (config.MAX_RETRIES, config.PHASE_EMBED_LOW)).fetchone()[0]
    verdict = waiting < config.PHASE_EMBED_LOW
    _phase_seen[key] = (now, verdict)
    return verdict


# ---- amendment 38: coverage-aware dense backfill ---------------------------
# Under "all" the local encoder takes only what a declared archive CANNOT
# cover: documents outside every non-final shard's id range. The selection
# walks the scope index in rowid order (its own order — no ORDER BY over
# the candidate set, which sorted millions of rows per round) from a
# per-collection CURSOR kept in memory, keyed on the manifest PATH, so a
# round never re-walks the covered prefix (8M rows on pubmed). The cursor
# expires after a short TTL (one index pass) and resets when a shard goes
# final (the covered ranges change): the documents in that range the archive
# did not cover sit BELOW the cursor and are now the encoder's. Without an
# archive the NEW walk has no cursor — a document that clears fts must be
# embeddable in the same round, and its index prefix ends on the candidates
# themselves. The VERSION walk is windowed either way: its prefix ends at
# embed_done=1 and matches every embedded document (2026-09-22).
_BACKFILL_SQL = (
    "SELECT rowid AS rid, * FROM documents WHERE in_scope=1 AND rdf_done=1 "
    "AND fts_done=1 AND embed_done=0 AND error IS NULL AND retries<? AND rowid>? "
    "{covered} ORDER BY rowid LIMIT ?")
#: kept for the plan checks and the report: the unwindowed version selection,
#: which nothing runs any more (`_REEMBED_WINDOWED` is what runs)
_REEMBED_SQL = (
    "SELECT rowid AS rid, * FROM documents WHERE in_scope=1 AND rdf_done=1 "
    "AND fts_done=1 AND embed_done=1 AND embed_version<? AND error IS NULL "
    "AND retries<? AND rowid>? ORDER BY rowid LIMIT ?")
# The same two selections over ONE rowid window, for the cursor walk. The
# `+` keeps the planner on the rowid range instead of the scope index: the
# window is what bounds the call, and a scope-index walk from the cursor has
# no end short of the table's (the `_FTS_REINDEX_WINDOWED` rule).
#: THE NEW WALK'S WINDOW READS THE CANDIDATES, not the rows (2026-10-30). All
#: four scope columns are equalities here, so SQLite seeks the scope index on
#: (1,1,1,0) AND the rowid range (its implicit tail): a window costs what it
#: holds of candidates. Forced onto the primary key like the version walk
#: below (whose prefix is every embedded document), each window read all its
#: rows: wikipedia's first sweep after a restart crossed 34 M rowids of its
#: covered, embedded layer 1 at ~33 k rowids/s — ~17 minutes before the
#: encoder saw one of the 18.8 M dump-layer documents behind them (München).
_BACKFILL_WINDOWED = (
    "SELECT rowid AS rid, * FROM documents WHERE rowid>? AND rowid<=? "
    "AND in_scope=1 AND rdf_done=1 AND fts_done=1 AND embed_done=0 "
    "AND error IS NULL AND retries<? {covered} ORDER BY rowid LIMIT ?")
_REEMBED_WINDOWED = (
    "SELECT rowid AS rid, * FROM documents WHERE rowid>? AND rowid<=? "
    "AND +in_scope=1 AND +rdf_done=1 AND +fts_done=1 AND +embed_done=1 "
    "AND embed_version<? AND error IS NULL AND retries<? ORDER BY rowid LIMIT ?")
_BACKFILL_WINDOW = 200_000       # the starting width; sizing.py adjusts it
_BACKFILL_CURSOR_TTL_S = 120
#: …but a VERSION sweep that found nothing waits far longer before the next.
#: A re-embed candidate is a document whose vector is older than the encoder's
#: version, and one can appear in only two ways: a version bump, which is a
#: code change and so a worker restart — and a restart clears these cursors
#: outright — or an import of older vectors, which moves the coverage epoch
#: and clears them too. Polling for it every two minutes is therefore a sweep
#: of the whole corpus that CANNOT find anything: 58 s of CPU per sweep on
#: pubmed's 40M, about a tenth of a core for ever, after the windowing above
#: had already cut it from a whole one (the node, 2026-09-22).
#: Nothing an OPERATOR asks for waits on this: every re-embed they can
#: request — `api.reindex`, a scope change — sets
#: `embed_done=0`, and that is the new walk's business, at its short wait.
_REEMBED_IDLE_TTL_S = 3600


def _idle_ttl(kind: str) -> float:
    """How long a sweep that found NOTHING waits before the next one. The new
    walk keeps the short wait — a document that clears fts below the cursor is
    work waiting on it."""
    return _REEMBED_IDLE_TTL_S if kind == "ver" else _BACKFILL_CURSOR_TTL_S
# (path, kind) -> (epoch, cursor rowid, sweep's top rowid, found in this
# sweep, idle since) — `idle since` is set when a whole sweep found nothing
_backfill_cursor: dict[tuple[str, str], tuple[int, int, int, bool, float | None]] = {}
_backfill_cursor_lock = threading.Lock()


def _covered_ranges(con, collection) -> list[tuple[int, int]]:
    """Merged id ranges of the archive's shards that are not final — what
    the archive can still deliver, so the local encoder skips them. A
    REJECTED archive covers nothing (it is not this function)."""
    if collection is None or not collection.genesis_archive:
        return []
    archive = bundle_genesis.ARCHIVES.get(collection.genesis_archive)
    if archive is None or not archive.ids_per_shard:
        return []
    rows = con.execute("SELECT shard, state, proven_at, docs FROM genesis_imports "
                       "WHERE archive=?", (archive.archive_id,)).fetchall()
    if bundle_genesis.archive_stopped(rows):
        return []           # nothing proven, something rejected: not this function
    if archive.local:
        # A LOCAL archive (wikipedia's layer 1): its shards are FILES and
        # never go final, so its declared range stays the archive's, and
        # what a read cannot cover — a straddler, a rejected file's
        # documents, text that would not load — reaches the encoder by uid
        # (`_backfill_rows`, `genesis.residual_uids`)
        return bundle_genesis.declared_spans(archive)
    # a final shard delivered all it can; a rejected one (under a proven
    # archive) never will — both release their range to the encoder
    done = {r["shard"] for r in rows if r["state"] in ("final", "rejected")}
    return bundle_genesis.declared_spans(archive, exclude=done)


def _kept_window(con, sql: str, start: int, end: int, params: tuple, n: int, keep) -> list:
    """One rowid window of `sql`, paged until `n` rows pass `keep` or the
    window is exhausted. A window whose candidates are ALL left to another
    peer returns nothing, so `_cursor_page` moves past it — never the same
    skipped head every round (`"did work" is not "made progress"`)."""
    out: list = []
    lo = start
    while len(out) < n:
        rows = con.execute(sql, (lo, end, *params, n)).fetchall()
        if not rows:
            break
        out += [r for r in rows if keep(r)]
        lo = int(rows[-1]["rid"])
        if len(rows) < n:
            break
    return out[:n]


#: manifest path -> (cursor rowid, found in this sweep, idle since) — the walk
#: over the candidates when some are another peer's (`_lead_walk`)
_lead_cursor: dict[str, tuple[int, bool, float | None]] = {}
_lead_cursor_lock = threading.Lock()
#: rows read per step of `_lead_walk`
_LEAD_PAGE = 512


def _lead_walk(con, key: str, limit: int, keep, deadline: float, on_end=None) -> list:
    """The new walk when some candidates are another peer's (04 §4.5): ON
    THE SCOPE INDEX, by rowid from a cursor — the plain walk's prefix
    (in_scope, rdf_done, fts_done, embed_done=0) with `rowid>?`, so a sweep
    reads the CANDIDATES, skipped ones included, and never the rest of the
    table (review of 45535ea: a rowid-window walk would read every row per
    sweep — the 2026-09-19 pubmed regression at 30M rows).

    The cursor resumes from the first row kept (a deferred one is selected
    again); a sweep that reaches the end having found work restarts at once
    from the top (documents below the cursor may have become candidates);
    one that found nothing waits `_BACKFILL_CURSOR_TTL_S` from its end. A
    call stops at `deadline` and the sweep carries on at the next. `on_end`
    is told each time a sweep reaches the end of the candidates (the p2p job
    batch drains the parts it found nothing in, `leading.sweep_ended`)."""
    sql = _BACKFILL_SQL.format(covered="")
    with _lead_cursor_lock:
        pos, found, idle = _lead_cursor.get(key, (-1, False, None))
    if idle is not None:
        if time.time() - idle < _BACKFILL_CURSOR_TTL_S:
            return []
        pos, found, idle = -1, False, None
    out: list = []
    restarted = False
    state = (pos, found, None)
    while True:
        rows = con.execute(sql, (config.MAX_RETRIES, pos, max(_LEAD_PAGE, limit))).fetchall()
        for r in rows:
            if keep(r):
                out.append(r)
                if len(out) >= limit:
                    break
        # a page with a few kept rows does not end the call: the round is
        # filled to `limit` (operator, 2026-12-18: "no idle slowdowns"; one
        # kept row in a page of 512 gave the card ONE document a round)
        if out and (len(out) >= limit or not rows or time.monotonic() >= deadline):
            state = (int(out[0]["rid"]) - 1, True, None)
            break
        if not rows:                               # the end of the candidates
            if on_end is not None:
                on_end()
            if found and not restarted:
                pos, found, restarted = -1, False, True
                continue
            state = (-1, False, time.time())
            break
        pos = int(rows[-1]["rid"])
        if time.monotonic() >= deadline:
            state = (pos, found, None)
            break
    with _lead_cursor_lock:
        _lead_cursor[key] = state
    return out[:limit]


def _backfill_rows(con, collection, limit: int, mode: str | None = None) -> list:
    """Dense backfill candidates under "all" and "p2p": new documents first,
    then version-driven re-embeds — both cursor-paged when an archive is
    declared, both walked from the start otherwise.

    Under "p2p" a shared collection's open parts that ANOTHER live peer leads
    (04 §4.5) are left to it (`share.leading`), in both walks: their documents are not
    candidates here, and the new walk then goes along the scope index from a
    cursor (`_lead_walk`), so a skipped head never blocks it and a sweep
    costs the candidates, never the table. No peer, no lead elsewhere:
    exactly as before."""
    ranges = _covered_ranges(con, collection)
    key = str(collection.manifest_path) if collection is not None else ""
    if collection is not None:
        _remember_label(key, collection.name)
    from app.share import leading
    # the partition is `embed = "p2p"`'s ("all p2p", 07 §7.8); under `all`
    # ("all local") this node embeds every part itself, whoever leads it
    if mode is None:
        mode = db.get_scope(con).get("embed_mode")
    # A FROZEN collection takes no bundle in, so a part it left to a leader
    # would never get vectors here: it embeds every pending part itself, as
    # under `all`, and leads none (04 §4.5, amended 2026-11-07)
    skip = leading.skip_test(collection, con) \
        if collection is not None and mode == "p2p" and not _is_frozen(collection.name) else None
    keep = None if skip is None else (lambda r: not skip(r))
    if not ranges:
        if keep is None:
            # THE NEW WALK STAYS UNBOUNDED, and must: its index prefix
            # (in_scope, rdf_done, fts_done, embed_done=0) IS the candidate set,
            # so it lands on the first candidate or on nothing, and a document
            # that clears fts has to be embeddable in the same round.
            rows = con.execute(_BACKFILL_SQL.format(covered=""),
                               (config.MAX_RETRIES, -1, limit)).fetchall()
        else:
            rows = _lead_walk(con, key, limit, keep,
                              time.monotonic() + config.BACKFILL_WALK_BUDGET_S,
                              on_end=lambda: leading.sweep_ended(collection))
            if not rows:
                # 04 §4.5 (2026-10-20): nothing left among the parts at this
                # rank — the bounty list has no leader, so the next rank's
                # parts are this peer's at the next round; never idle while
                # open parts remain; the batch drained here, the next one is
                # walked at once (no `_BACKFILL_CURSOR_TTL_S` idle in between)
                if leading.next_batch(collection):
                    with _lead_cursor_lock:
                        _lead_cursor.pop(key, None)
            if len(rows) < limit:
                # NO IDLE WHILE A CANDIDATE EXISTS (operator, 2026-12-18: "in
                # p2p embedding there must be no idle slowdowns due to not
                # having a job ready"; "The performance of local vs p2p
                # embedding must be the same"): the round is filled from the
                # head of the candidates, another peer's parts included — this
                # peer's batch first, then what would otherwise leave the card
                # waiting; a part embedded twice costs less than an idle card,
                # and the first bundle accepted closes it
                taken = {r["uid"] for r in rows}
                head = con.execute(_BACKFILL_SQL.format(covered=""),
                                   (config.MAX_RETRIES, -1, limit + len(taken))).fetchall()
                rows = list(rows) + [r for r in head if r["uid"] not in taken][:limit - len(rows)]
        # THE VERSION WALK IS WINDOWED HERE TOO. Its prefix ends at
        # embed_done=1, which is EVERY embedded document, and `embed_version`
        # is then tested row by row — so with no archive this read the whole
        # scope index for nothing: 57.8 s per call on pubmed's 40M, again and
        # again, one core of the worker for as long as the collection was set
        # to embed "all" (the node, 2026-09-22). A re-embed is never urgent —
        # the document already has a vector — so it may wait for the sweep,
        # which is exactly what the archive branch below already does.
        if len(rows) < limit:
            ver_sql = _REEMBED_WINDOWED
            rows += _cursor_page(
                con, key, "ver",
                lambda start, end, n: _window_page(
                    con, ver_sql, start, end, (config.EMBED_VERSION, config.MAX_RETRIES), n, keep),
                limit - len(rows),
                time.monotonic() + config.BACKFILL_WALK_BUDGET_S)
        return rows
    spans_sql, params = bundle_genesis.in_spans_sql(ranges)
    new_sql = _BACKFILL_WINDOWED.format(covered="AND NOT " + spans_sql)
    # ONE budget for the whole call, both walks: a call that finds nothing
    # must cost a bounded slice of the encoder's turn, never a sweep
    deadline = time.monotonic() + config.BACKFILL_WALK_BUDGET_S
    coverage = tuple(tuple(r) for r in ranges)
    rows = _cursor_page(
        con, key, "new",
        lambda start, end, n: _window_page(con, new_sql, start, end,
                                           (config.MAX_RETRIES, *params), n, keep),
        limit, deadline, coverage)
    if len(rows) < limit:
        archive = bundle_genesis.ARCHIVES.get(collection.genesis_archive or "")
        if archive is not None and archive.local:
            rows += _residual_rows(con, collection, limit - len(rows),
                                   {r["uid"] for r in rows})
    if len(rows) < limit:
        ver_sql = _REEMBED_WINDOWED
        rows += _cursor_page(
            con, key, "ver",
            lambda start, end, n: _window_page(
                con, ver_sql, start, end, (config.EMBED_VERSION, config.MAX_RETRIES), n, keep),
            limit - len(rows), deadline, coverage)
    if not rows and keep is not None:
        leading.next_batch(collection)        # as above, the archive-bounded walk
    return rows


def _window_page(con, sql: str, start: int, end: int, params: tuple, n: int, keep) -> list:
    """One rowid window of a windowed walk: as it was with no filter, paged
    through `_kept_window` when some candidates are another peer's."""
    if keep is None:
        return con.execute(sql, (start, end, *params, n)).fetchall()
    return _kept_window(con, sql, start, end, params, n, keep)


#: a LOCAL archive's residuals, by primary key: bounded by the residual set
#: (a straddler per shard boundary, the odd unloadable text), never a walk.
#: THE SCOPE'S COLUMNS CARRY A UNARY PLUS, as the windowed walks' do (pitfall
#: 20; this is its sibling, found 2026-12-19 by counting instructions): with
#: no `sqlite_stat1`, from about 50 uids up SQLite prefers
#: idx_documents_scope's four equalities to the primary key, and reads EVERY
#: document waiting for embedding to find the residuals among them — for the
#: 500 uids this sends, 322,044 instructions beside 30,003 waiting documents
#: and four times that beside four times as many; 28,016 with the plus,
#: whatever waits, the rows the same.
_RESIDUAL_SQL = ("SELECT rowid AS rid, * FROM documents WHERE uid IN ({marks}) "
                 "AND +in_scope=1 AND +rdf_done=1 AND +fts_done=1 AND +embed_done=0 "
                 "AND error IS NULL AND retries<?")
#: the uids of one statement
_RESIDUAL_PART = 500


def _residual_rows(con, collection, limit: int, seen: set) -> list:
    """The documents inside a local archive's declared range that its reads
    could not cover (`genesis.residual_uids`) — the only ones there the
    local encoder may embed (amendment 11)."""
    uids = [u for u in bundle_genesis.residual_uids(collection) if u not in seen]
    out: list = []
    stale: list[str] = []
    for i in range(0, len(uids), _RESIDUAL_PART):
        part = uids[i:i + _RESIDUAL_PART]
        got = con.execute(_RESIDUAL_SQL.format(marks=",".join("?" * len(part))),
                          (*part, config.MAX_RETRIES)).fetchall()
        eligible = {r["uid"] for r in got}
        stale += [u for u in part if u not in eligible]
        out += got
        if len(out) >= limit:
            break
    # a residual no longer eligible is asked for no more
    bundle_genesis.forget_residuals(collection, stale)
    return out[:limit]


def _cursor_page(con, key: str, kind: str, query, limit: int, deadline: float,
                 coverage: tuple = ()) -> list:
    """One bounded step of the backfill walk: rowid windows from the
    cursor, until a window holds candidates, the sweep reaches the rowid it
    started at the top of, or `deadline` passes — whichever is first.

    WHY WINDOWS. Measured live on pubmed (40M rows, 2026-09-19): one call
    that found nothing took 153 s cold and 105 s "warm", every call. The
    walk went to the end of the table in ONE query, and the cursor's age was
    stamped BEFORE that query, so a 105 s walk against a 120 s TTL left a
    cursor already expired when it was stored — every call re-walked all 40M
    rows. Its turns on the encoder rotation cost 250 s in ten minutes for
    zero documents, and the serial main loop idled the other encoders
    through all of it. Now a call costs at most BACKFILL_WALK_BUDGET_S, and
    the sweep carries on at the next call from where this one stopped.

    A sweep that FOUND NOTHING waits _BACKFILL_CURSOR_TTL_S from its END
    before the next one starts, since nothing below it can have become
    eligible faster than that matters. A sweep that found rows restarts at
    once, because documents below the cursor may have become eligible while
    it walked.

    THE SWEEP RESTARTS WHEN THE COVERAGE CHANGES, not when the process-wide
    coverage epoch moves (`coverage`: the archive's covered ranges the walk
    filters by). A shard going final releases documents below the cursor,
    and only that is a reason to start over. The epoch moved at every
    shard of every archive going final or applied, about once a minute while
    wikipedia's layer 1 imported, and each time the sweep began again at
    rowid 0, among 22 M rows its own local archive covers (whose declared
    spans never change) — so it never reached the dump layer behind them:
    18.8 M documents ready for the encoder, the producer asleep (München,
    2026-10-30).
    """
    epoch = coverage
    with _backfill_cursor_lock:
        cur = _backfill_cursor.get((key, kind))

    def fresh():
        top = int(con.execute("SELECT COALESCE(MAX(rowid), -1) FROM documents").fetchone()[0])
        return (epoch, -1, top, False, None)

    if cur is None or cur[0] != epoch:
        cur = fresh()
    elif cur[4] is not None:
        if time.time() - cur[4] < _idle_ttl(kind):
            return []               # the last sweep found nothing: not yet
        cur = fresh()
    _, pos, top, found, _ = cur
    wkey = f"{key}|backfill-{kind}"
    name = _sizing_names.get(key)
    if name:
        _remember_label(wkey, f"backfill ({kind}) {name}")
    rows: list = []
    restarted = False
    while True:
        if pos >= top:
            if rows:
                cur = (epoch, int(rows[-1]["rid"]), top, True, None)
                break
            if found and not restarted:
                # this sweep found work: start the next one now, from the
                # beginning, for what became eligible below the cursor
                _, pos, top, found, _ = fresh()
                restarted = True
                continue
            cur = (epoch, pos, top, found, None if found else time.time())
            break
        width = sizing.sizer().window(wkey, default=_BACKFILL_WINDOW,
                                      lo=_REINDEX_WINDOW_MIN, hi=_REINDEX_WINDOW_MAX)
        end = min(pos + width, top)
        probe = time.monotonic()
        got = query(pos, end, limit - len(rows))
        sizing.sizer().note_window(
            wkey, seconds=time.monotonic() - probe,
            target_s=config.REINDEX_PROBE_TARGET_S, default=_BACKFILL_WINDOW,
            lo=_REINDEX_WINDOW_MIN, hi=_REINDEX_WINDOW_MAX)
        # THE CALL FILLS ITS LIMIT ACROSS WINDOWS, within its budget. It
        # stopped at the first window holding a candidate: where candidates
        # are sparse (wikipedia's archive layer) each call brought ONE
        # document, and the 18.8 M of the dump layer behind them waited —
        # one embed batch of one document every few minutes (München,
        # 2026-10-30). The next call resumes AFTER the last row returned; a
        # document deferred meanwhile comes back with the next sweep.
        rows += got
        if got and len(rows) >= limit:
            cur = (epoch, int(rows[-1]["rid"]), top, True, None)
            break
        pos = end                       # the window gave all it had: fewer than asked
        if time.monotonic() >= deadline and pos < top:
            cur = (epoch, int(rows[-1]["rid"]), top, True, None) if rows else (epoch, pos, top, found, None)
            break
    with _backfill_cursor_lock:
        _backfill_cursor[(key, kind)] = cur
    return rows


def reset_backfill_cursors() -> None:
    with _backfill_cursor_lock:
        _backfill_cursor.clear()
    with _lead_cursor_lock:
        _lead_cursor.clear()


def _ingest_pending(con, collection=None) -> bool:
    """Does this collection still have rdf or fts work? Two LIMIT-1 index
    probes. Genesis uses it to decide whether a shard read may wait for a
    batch (rdf/fts would otherwise starve behind it) or should happen now
    (nothing else to do on this thread). A sister reading a shared text
    index has no fts work of its own: its writer indexes."""
    if con.execute(_RDF_PENDING, (config.MAX_RETRIES,)).fetchone() is not None:
        return True
    if _reads_shared(collection):
        return False
    return con.execute(_FTS_FRESH, (config.MAX_RETRIES,)).fetchone() is not None


def _next_book(con, scope, embed_allowed=True, collection=None):
    # THE ROUND IS GATED, not only the scan. rdf/fts/embed ran over
    # whatever was already in the manifest with no licence check, so a
    # withheld collection still got indexed and embedded and "withheld"
    # meant only "scan withheld, everything else proceeds". Invariant 9
    # gates the USE. `_license_allows` keeps its own once-an-hour log, so
    # asking every round does not become per-round spam.
    if collection is not None and not _license_allows(con, collection, "indexing"):
        return None, None
    # 1. priority embeds (lazy queue), regardless of backfill mode
    if embed_allowed and scope["embed_mode"] in collections_mod.EMBEDDING_MODES:
        r = con.execute(_QUEUE_ELIGIBLE,
                        (config.MAX_RETRIES, config.EMBED_VERSION, 1)).fetchone()
        if r:
            return "embed", r
        con.execute(_QUEUE_CLEANUP, (config.MAX_RETRIES,))
    # 2/3. rdf and fts INTERLEAVE, one document at a time.
    #
    # This module's contract is "stage order PER DOCUMENT: rdf -> fts ->
    # embed", but selecting rdf first made that order GLOBAL: every document
    # in the collection finished rdf before any document reached fts. On a
    # large corpus that is indistinguishable from fts never running — live,
    # wikivec sat at rdf 172,538 of 8,495,470 with fts exactly 0 — and
    # everything downstream of an fts commit waits for the whole corpus
    # instead of for one document. That includes genesis, which imports
    # published vectors only for documents with fts_done=1, so a collection
    # whose vectors need no encoder at all still could not use them.
    #
    # They interleave a BATCH at a time, not a document at a time. fts commits
    # one tantivy writer for up to FTS_BATCH_DOCS documents (see stage_fts),
    # so taking fts the instant a single document is ready would pay the full
    # writer cost per document and batching would never happen. Instead rdf
    # runs ahead until a batch is worth committing, then fts takes it.
    #
    # fts therefore lags rdf by at most one batch — against the whole corpus
    # under the old stage-global ordering. With FTS_BATCH_DOCS=1 this degrades
    # exactly to one-for-one alternation.
    # A SISTER READING A SHARED TEXT INDEX selects no fts work: its writer
    # indexes, and `_fts_copy_round` copies the marks as it does
    # (app/hold/text_index.py). Its documents waiting on the writer are deferred,
    # never re-selected round after round.
    reader = _reads_shared(collection)
    fts_row = None if reader else con.execute(_FTS_FRESH, (config.MAX_RETRIES,)).fetchone()
    if fts_row is not None:
        # the watermark is what fts will ACTUALLY take (app/node/sizing.py), not
        # the configured count: sized batches would otherwise wait for a
        # watermark of 200 and then commit 4,000
        want = (fts_sizes(collection)[0]
                if collection is not None else config.FTS_BATCH_DOCS)
        ready = con.execute(
            _FTS_BACKLOG, (config.MAX_RETRIES, want)).fetchone()[0]
        if ready >= want:
            return "fts", fts_row
    r = con.execute(_RDF_PENDING, (config.MAX_RETRIES,)).fetchone()
    if r:
        return "rdf", r
    # rdf is exhausted, so drain whatever the tail holds even if it is short
    # of a full batch — otherwise the last documents of a corpus never index.
    if fts_row is not None:
        return "fts", fts_row
    # Version-driven RE-indexing (FTS_VERSION / ENTITY_VERSION, each able to
    # force a re-run independently) comes last on purpose: a bump makes every
    # document a candidate at once, and taking those ahead of rdf would stall
    # ingestion of new documents for the length of a full re-index. It is
    # also the one selection here that cannot use the fts_done column, so
    # keeping it last means it is only reached on a caught-up collection.
    r = None if reader else _next_reindex(con, collection)
    if r:
        return "fts", r
    # 4. dense backfill only under all / p2p — coverage-aware (amendment 38):
    # what a declared archive can still deliver is not the encoder's
    if embed_allowed and scope["embed_mode"] in collections_mod.BACKFILL_MODES:
        rows = _backfill_rows(con, collection, 1, mode=scope["embed_mode"])
        if rows:
            return "embed", rows[0]
    return None, None


def _next_embed(con, scope, collection=None):
    """Embed-stage selection ONLY — the main loop's share of the pipeline
    when per-collection threads own rdf/fts. Exactly _next_book's parts 1
    (lazy queue) and 4 (backfill under 'all'), so the two selectors can
    never claim the same document: a document is embed-eligible only after
    its fts commit, and a pipeline thread never touches it again after that."""
    if scope["embed_mode"] not in collections_mod.EMBEDDING_MODES:
        return None, None
    # INVARIANT 9 GATES EMBEDDING TOO — it is use of the corpus. _next_book
    # gates its round; this selector, which the main loop uses whenever
    # pipeline threads own rdf/fts, did not, so an unacknowledged yellow or
    # red collection's documents past fts were still embedded (found by the
    # review of `louise node health`, 2026-09-13).
    if collection is not None and not _license_allows(con, collection, "embedding"):
        return None, None
    r = con.execute(_QUEUE_ELIGIBLE,
                    (config.MAX_RETRIES, config.EMBED_VERSION, 1)).fetchone()
    if r:
        return "embed", r
    con.execute(_QUEUE_CLEANUP, (config.MAX_RETRIES,))
    if scope["embed_mode"] in collections_mod.BACKFILL_MODES:
        rows = _backfill_rows(con, collection, 1, mode=scope["embed_mode"])
        if rows:
            return "embed", rows[0]
    return None, None

STAGES = {"rdf": stage_rdf, "fts": stage_fts, "embed": stage_embed}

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


def _embed_candidates(con, scope, limit: int, collection=None):
    """Up to `limit` embed-stage candidates, queue priority first — the same
    two selections _next_book makes, widened for the parallel path."""
    # invariant 9, as in _next_embed: embedding is use of the corpus
    if collection is not None and not _license_allows(con, collection, "embedding"):
        return []
    # a document whose encoder timed out waits for the endpoint to answer
    # someone else (app/engines/encoder_timeouts.py): passed over, and the read
    # widened by as many, so the rest still fill the call
    place = str(collection.manifest_path) if collection is not None else ""
    marked = encoder_timeouts.waiting(place) if place else 0
    want = limit + marked
    rows = []
    if scope["embed_mode"] in collections_mod.EMBEDDING_MODES:
        rows += con.execute(
            _QUEUE_ELIGIBLE,
            (config.MAX_RETRIES, config.EMBED_VERSION, want)).fetchall()
    if len(rows) < want and scope["embed_mode"] in collections_mod.BACKFILL_MODES:
        seen = {r["uid"] for r in rows}
        rows += [r for r in _backfill_rows(con, collection, want, mode=scope["embed_mode"])
                 if r["uid"] not in seen][: want - len(rows)]
    if marked:
        rows = [r for r in rows if not encoder_timeouts.passed_over(place, r["uid"])]
    return rows[:limit]


#: the embed stage cuts a candidate in the parse pool when the manifest says
#: it has at most this many chunks (`_embed_parallel`'s `prepared`)
EMBED_PREPARE_MAX_CHUNKS = 64
#: documents a producer keeps submitted at once when its requests are filled
#: across documents (`embeddings.Coalescer`): enough for `slots` requests of
#: the gated batch at one chunk a document (wikidata: 4 × 16), no more
EMBED_COALESCE_DOCS = 64
#: groups of embedded documents that may gather while one batch is written
#: on the writer thread (`_embed_parallel`'s `flush`); past them the stream
#: waits for the write — bounded memory, never an unbounded queue
EMBED_WRITE_BACKLOG = 4


def batch_rate(chunks: int, seconds: float) -> str:
    """The "embedded" line's tail: ' in 12.4 s, 319.8 chunks/s' — the batch's
    wall time and the rate over the chunks the encoder embedded (operator,
    2026-11-15). Minutes past 90 s; no rate where nothing was embedded."""
    seconds = max(0.0, seconds)
    took = f"{seconds:.1f} s" if seconds < 90 else f"{int(seconds // 60)} min {int(seconds % 60):02d} s"
    if chunks <= 0 or seconds <= 0:
        return f" in {took}"
    return f" in {took}, {chunks / seconds:.1f} chunks/s"


def _execute_stream(con, collection, recipe, *, slots: int | None = None,
                    keep_going=None, may_go_on=None) -> bool:
    """`_embed_parallel`, NOTED (app/node/stage_progress.py, as `_execute_step`
    is `_run_step`, noted): a step from the moment the stream has
    candidates, each batch it commits noted while it runs, so that an embed
    stage that commits nothing for the bound is said by the worker itself.
    Until 2026-12-18 only rdf and fts were noted, and with the producers on
    every document is embedded here. One dictionary write a batch committed;
    nothing of what runs when changes."""
    with stage_progress.step(getattr(collection, "name", str(collection)), "embed", None,
                             begun=False) as noted:
        noted.did = _embed_parallel(con, collection, recipe, slots=slots, keep_going=keep_going,
                                    may_go_on=may_go_on)
        return noted.did


def _embed_parallel(con, collection, recipe, *, slots: int | None = None,
                    keep_going=None, may_go_on=None) -> bool:
    """CPU-encoder collections (recipe.concurrency > 1) embed several WHOLE
    DOCUMENTS concurrently. Per-doc request concurrency cannot help a corpus
    whose documents are single chunks (PubMed abstracts); the unit of
    parallelism must be the document. Each thread derives chunks and writes
    vectors on its own manifest connection (the Lance writer lock is a real
    SQLite lock, cross-connection); manifest row updates and logging happen
    back on this thread, which owns `con`.

    WITH `slots` — the embed producers, every encoder, GPU included
    (docs/notes/scheduling.md §12). The operator's rule: at most `slots`
    documents SUBMITTED to the encoder's gate at once, and one more being
    PREPARED meanwhile (its chunks cut, its held rows read), so that the
    moment a document comes back its slot is taken by one that is ready.
    The gate admits the server's capacity at a time — one request for a GPU
    llama-server, which is what the old document-serial path guaranteed:
    the server never sees two sequences at once, the failure mode the batch
    gate guards. Without `slots` (the rollback), `recipe.concurrency`
    documents run at once, as before.

    REQUESTS FILLED ACROSS DOCUMENTS (gpu-saturation-plan.md, step 1 lever
    2): with `slots` and a gated batch above one, the documents' texts go
    through one `embeddings.Coalescer` — requests of up to the batch, `slots`
    of them at once — and up to EMBED_COALESCE_DOCS documents are submitted,
    so that requests fill when documents are short (wikidata: 1.04 chunks a
    document, ~1 text a request before). A batch of one changes nothing.

    `keep_going()` is asked before each refill: False stops taking new
    documents (a pause), and what is in flight finishes and is committed.

    ONE READ AND ONE COMMIT PER BATCH, not per document (2026-09-15).
    Measured per pubmed abstract: reading what it already held 503 ms, its
    commit 37 ms, the encoder 32 ms — ~2 documents a second with the GPU
    idle ~90 % of the time. And each one-document commit left a fragment
    that every later read scans (+0.5 ms apiece; 6,566 of them between two
    hourly compactions). So the held rows of EMBED_BATCH_DOCS candidates are
    read at once (`embeddings.held_chunks`); a worker still embeds one
    document, but leaves a one-slice document's rows in `sink`; and this
    thread commits them together (`embeddings.write_pending`), marking them
    done inside the same manifest transaction (invariant 2) — at
    EMBED_BATCH_DOCS documents, after EMBED_COMMIT_S, and when the call
    ends, SIGTERM included. A longer document still writes its own slices.
    """
    scope = db.get_scope(con)
    size = embeddings.batch_size(recipe)
    coalesce = slots is not None and size > 1
    docs = (min(slots * size, EMBED_COALESCE_DOCS) if coalesce else slots)
    window = recipe.concurrency if slots is None else docs + 1
    submitted = None if slots is None else threading.Semaphore(docs)
    group = max(window * 2, config.EMBED_BATCH_DOCS)
    rows = _embed_candidates(con, scope, group, collection)
    # whether this collection has work it could send now (the card
    # recorder's gaps, app/rage/card_record.py): yes while candidates remain, no
    # once the selection runs dry or the encoder defers
    stats.recorder().set_backlog(collection.name, bool(rows))
    if not rows:
        return _idle(NO_CANDIDATES, repeat=False)
    # it has work: a step of the stage from here (`_execute_stream` ends it)
    stage_progress.begin(collection.name, "embed", rows[0]["uid"])
    sink = embeddings.PendingWrites()
    # WHY each document was deferred, counted by reason (München, 2026-12-02:
    # "65 document(s) deferred" every 6 s named six possible causes, not
    # which); the warning says the commonest, with its count
    deferred_why: Counter = Counter()
    deferred_why_lock = threading.Lock()

    def why_deferred(why: str, n: int = 1) -> None:
        with deferred_why_lock:
            deferred_why[" ".join(str(why).split())[:200]] += n
    co = None                       # the stream's Coalescer, made with the pool below
    # chunks embedded vs kept, for the call's log line (RULE 1's numbers)
    tally = embeddings.EmbedCounts()
    tally_lock = threading.Lock()

    # connections LENT to the documents in turn, one per document in flight,
    # opened once per call: `db.connect` runs the manifest's ALTERs and its
    # schema script, and per document that was paid ~75.9 M times on wikidata
    lent: list = []
    lent_lock = threading.Lock()

    def borrow():
        with lent_lock:
            if lent:
                return lent.pop()
        return db.connect(collection, shared=True)

    def give_back(c) -> None:
        with lent_lock:
            lent.append(c)

    def prepared(group_rows) -> dict:
        """Each SHORT candidate's chunks, cut by the parse pool's children for
        the whole group at once — the threads below cut them one by one under
        the GIL, which bound short documents: pubmed ran 31 documents/s while
        the encoder answered in 5–36 ms (STATUS.md). A long document is cut
        by its own thread as before (the encoder is its cost, and a group of
        books would sit in memory), and so is one the pool could not cut,
        whose failure stays the document's own."""
        short = [r for r in group_rows if 0 < (r["chunks"] or 0) <= EMBED_PREPARE_MAX_CHUNKS]
        if not short:
            return {}
        try:
            # ASKED WITHOUT WAITING (2026-12-03, live 17:21Z): what the pool
            # cannot take at once, each thread cuts itself, as before the pool
            # cut anything. Waited for, the preparation of 128 pubmed and 130
            # wikidata documents sat ~5 min behind the pool's room
            got = parallel.chunks_for_rows(collection, short, wait_for_room=False)
        except Exception:   # noqa: BLE001 — each thread cuts its own, as before
            return {}
        return {r["uid"]: v for r, (ok, v) in zip(short, got) if ok}

    # A LONG DOCUMENT THAT DECLARES ITS PEAK IS CUT UNDER THE ADMISSION
    # (2026-12-03, the fourth worker hold: the kernel killed the MAIN process
    # at 15.4 GiB). A document past EMBED_PREPARE_MAX_CHUNKS was cut by its
    # own thread here, in the worker's process, whatever its parse holds:
    # EUR-Lex declares 26 bytes per byte, and its 236-chunk act was cut here
    # 18 s before the kill. Every other parse that carries an estimate goes
    # through the pool's admission, "never into the main process unmeasured"
    # (2026-11-20, app/engines/parallel.py `compute`). So does this one now: its peak
    # at IN_PROCESS_PEAK_BYTES or more, it is cut in a child (the large lane
    # where it is large), and deferred where there is no room — never here.
    peak_k: list[float] = []

    def heavy(row) -> bool:
        if not peak_k:
            peak_k.append(parallel.peak_per_byte(collection))
        if not peak_k[0]:
            return False
        r = dict(row)
        parallel.learn_parse_sizes(collection, [r])
        return parallel.peak_of(peak_k[0], r) >= parallel.IN_PROCESS_PEAK_BYTES

    def work(row, held, cut=None):
        if _stop.is_set():
            return (row, None, "stopped", False)
        counts = None
        try:
            # a pool thread starts with an empty context: its requests
            # declare themselves here, or they would reach the gate at the
            # process default
            with dispatch.working_as(Level.CORPUS, collection.name), \
                    embeddings.coalescing(co):
                if cut is None and heavy(row):
                    ok, got = parallel.chunks_for_rows(collection, [row])[0]
                    if not ok:
                        if _deferred_row(got):
                            why_deferred(f"its cut waits for room in the parse pool: {got.get('msg', '')}")
                            return (row, None, DEFERRED, False)
                        return (row, None, (f"{got.get('type')}: {got.get('msg')}" if isinstance(got, dict)
                                            else str(got))[:400], False)
                    cut = got
                chunks = cut if cut is not None else _load_chunks(row, collection)   # PREPARED
                tcon = borrow()
                try:
                    if submitted is not None:
                        # SUBMITTED: wait for one of the plugin's slots
                        while not submitted.acquire(timeout=1.0):
                            if _stop.is_set():
                                return (row, None, "stopped", False)
                    started = time.time()
                    counts = embeddings.EmbedCounts()
                    # the validity columns of a versioned collection, as
                    # stage_embed passes them: this path did not, so the first
                    # write created Normattiva's table WITHOUT them and every
                    # later row was stripped to fit it (2026-10-13)
                    from app.engines import validity
                    nid = int(row["native_id"])
                    cols = validity.columns_for(tcon, collection, [nid]).get(nid)
                    if cols:
                        cols_of[row["uid"]] = cols      # its mark is written from them (V6)
                    try:
                        # `stop` bounds SIGTERM to one slice of a long
                        # document (stage_embed's reason: gutenberg 4656 is
                        # 5,335 chunks); the rest resumes from what is written
                        reuse = embeddings.may_reuse(row)
                        n = embeddings.upsert_book(nid, row["lang"],
                                                    chunks, collection, lock_con=tcon,
                                                    stop=_embed_stop, held=held, sink=sink,
                                                    reuse=reuse,
                                                    counts=counts, columns=cols,
                                                    **({} if reuse and _holds_all(held, nid, chunks)
                                                       else _given(tcon, collection, row, chunks)))
                        if cols and not counts.embedded and counts.reused:
                            # every vector kept, no row rewritten: the columns
                            # follow the version table in place (app/engines/validity.py)
                            embeddings.sync_columns(nid, cols, collection, lock_con=tcon, refuse=True)
                    finally:
                        if submitted is not None:
                            submitted.release()
                finally:
                    give_back(tcon)
            # Measured HERE as well as in stage_embed, because every CPU
            # encoder in the deployment takes this path and only the GPU one
            # takes the other. Recording in stage_embed alone left the Stats
            # page permanently blank for exactly the encoders it exists to
            # compare. The recorder is lock-guarded, so several document
            # threads reporting at once is fine.
            _record_embedded(collection, started, counts)
            with tally_lock:
                tally.add(counts)
            if counts.embedded:
                # the endpoint answered: evidence for a timed-out neighbour
                encoder_timeouts.answered(endpoint, place, row["uid"])
                answered_here.append(True)
            else:
                encoder_timeouts.forget(place, row["uid"])
            return (row, n, None, sink.holds(int(row["native_id"])))
        except embeddings.EmbedInterrupted:
            # SIGTERM between two slices of a long document: what is written
            # stays, the document is NOT done, and resumes from it — never
            # an error, which would take it out of every selection
            why_deferred("stopped between two slices of it")
            return (row, None, DEFERRED, False)
        except Exception as e:  # noqa: BLE001 — isolated per document
            timeout = endpoint_timed_out(e)
            if timeout is not None:
                if counts is not None and counts.embedded:
                    # this attempt embedded part of it: not stuck, resumed later
                    encoder_timeouts.forget(place, row["uid"])
                n = encoder_timeouts.timed_out(endpoint, place, row["uid"])
                if n >= encoder_timeouts.BLAME_AFTER:
                    return (row, None, _timeout_blame(timeout, n), False)
                timed_out.append(timeout)       # the hold is made on this thread's caller
                why_deferred(f"timed out: {timeout}")
                return (row, None, DEFERRED, False)
            if platform_missing(e):
                # THE DOCUMENT waits for a file the platform must carry (a pack
                # not ready, a tokenizer): no request was made, so it says
                # nothing about the encoder and must not stop the round for the
                # documents that do not need that file. wikidata, 2026-11-14/15:
                # its pack gone from the cache, half of every group deferred,
                # the refill stopped at the first, "0 texts in 0 request(s)"
                # every 10 s for 22 hours, logged as "encoder unreachable".
                platform_waits.append(e)
                return (row, None, WAITS_PLATFORM, False)
            if transient_failure(e):
                if endpoint_misconfigured(e):
                    wrong_endpoint.append(e)    # the pause is made on this thread's caller
                if resources_exhausted(e):
                    exhausted.append(e)         # said on this thread's caller, with the census
                why_deferred(f"{type(e).__name__}: {e}")
                return (row, None, DEFERRED, False)
            return (row, None, f"{type(e).__name__}: {e}"[:400], False)

    def read_held(group_rows):
        """What these documents already hold, in ONE read. None makes each
        read its own, as before: slower, never wrong."""
        try:
            return embeddings.held_chunks(collection, [int(r["native_id"]) for r in group_rows])
        except Exception as e:  # noqa: BLE001
            _batch_log(con, "embed", collection,
                       f"one read for {len(group_rows)} documents failed "
                       f"({type(e).__name__}: {e}); each reads its own")
            return None

    # A document only commits when ALL of its chunks are done, so a large one
    # is a long silence — a yeast chromosome is ~200 chunks and DNABERT-2 on
    # CPU answers in ~5s each, which is a quarter of an hour with nothing in
    # the log. Announcing the batch is the difference between "slow" and
    # "stuck", which an operator cannot otherwise tell apart.
    pending_chunks = sum(r["chunks"] or 0 for r in rows)
    db.log_event(con, "info", "embed",
                 f"embedding {len(rows)} document(s)"
                 + (f" / {pending_chunks} chunks" if pending_chunks else "")
                 + (f" with {recipe.concurrency} workers" if slots is None
                    else f", {slots} submitted and 1 prepared at a time"))
    # the batch's wall time, for the "embedded" line's time and chunks/s (operator, 2026-11-15)
    started = time.monotonic()

    # A SLIDING WINDOW, not a batch-and-join. Measured live on the AMD
    # instance (60 s GPU trace at 1 Hz): the batch form ran ~20 s at
    # 90-100 % and then sat ~9 s idle — every batch ended with a tail where
    # one or two workers embedded the longest book alone, then a full stop
    # while the main loop turned around. 30 % of the GPU wasted, in a
    # rhythm the operator could see. Now a worker that finishes is handed
    # the next candidate immediately, results commit on THIS thread as they
    # land, and the call keeps refilling for EMBED_STREAM_S before draining
    # — the round loop still gets control back, just less often. Nothing
    # about the requests changes: one document per worker, one text per
    # request (the batch gate's rule), document-serial inside a worker.
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    in_flight: dict = {}          # future -> uid
    seen: set[str] = {r["uid"] for r in rows}
    first_held = read_held(rows)
    first_cut = prepared(rows)
    queue: list = [(r, first_held, first_cut.get(r["uid"])) for r in rows]
    # THE STREAM IS COUNTED FROM ITS FIRST GROUP READY (2026-12-03, live
    # 17:21Z): counted from before it, a preparation longer than the stream
    # left `refill` nothing to submit — "0 texts in 0 request(s)", no line of
    # what became of the documents, and the same batch asked again
    deadline = time.time() + getattr(config, "EMBED_STREAM_S", 120.0)
    # THE STREAM GOES ON ACROSS ITS DEADLINE (München, 2026-12-09; the operator:
    # "idle gaps between jobs", then "B"): at EMBED_STREAM_S the call stopped
    # refilling, drained its window to the last straggler, wrote its last
    # batch, closed its pool, coalescer and connections and returned; the next
    # call selected, read and cut a new group before its first request — the
    # card idle at every boundary, every 2 min. Now, with `may_go_on` (the
    # producer's own checks: embedding on, licence, vector writes, its gate,
    # the same recipe), the deadline is a ROLLOVER: the "embedded" line is
    # said for the window, its counters start again, `seen` is cut back to
    # what is still unmarked, and the stream keeps its window full. It ends
    # as before on a stop, a pause, a deferral, an empty selection, or
    # `may_go_on` false at a rollover. Without `may_go_on` the deadline ends
    # the call, as before.
    ending = False
    done_total = 0
    awaiting: dict[int, str] = {}   # book_id -> uid: embedded, its batch not yet committed
    waiting_since = 0.0
    done = deferred = 0
    wrong_endpoint: list[BaseException] = []   # 404/401/…: the collection's embedding pauses
    timed_out: list[BaseException] = []        # read timeouts: the endpoint held as busy
    exhausted: list[BaseException] = []        # out of files or space: said with the census
    answered_here: list[bool] = []             # a document the encoder answered
    platform_waits: list[BaseException] = []   # documents waiting for a platform file (work)
    endpoint = encoder_timeouts.endpoint_of(recipe)
    place = str(collection.manifest_path)

    from app.engines import validity as validity_mod
    versioned = validity_mod.declared(collection) is not None

    #: uid -> the validity columns its vectors were written with (`work`):
    #: its mark is written only while the version table holds them (V6)
    cols_of: dict[str, dict] = {}

    def mark_done(uids, c=None) -> None:
        # the rows just written carry the version table's columns: synced
        # (app/engines/validity.py), as stage_embed marks them — each only while they
        # are still its columns (V6). `c`: the connection whose transaction
        # wrote them (the batch writer's, `write_batch`), this thread's otherwise
        from app.store import embed_marks
        embed_marks.mark_embedded(c or con, collection, uids, synced=versioned,
                                  columns={u: cols_of.pop(u) for u in uids if u in cols_of} or None)

    def record_error(uid, err, c=None) -> None:
        c = c or con
        missing = origin_missing.path_of(err)
        c.execute(
            "UPDATE documents SET retries=retries+1, error=?, updated_at=? "
            "WHERE uid=?", (f"embed: {origin_missing.message(missing) if missing else err}"[:500],
                            int(time.time()), uid))
        if missing:
            _say_origin_missing(c, collection, "embed", missing)
        db.log_event(c, "error", "embed", err, uid)

    def commit(row, n, err, buffered) -> None:
        nonlocal done, deferred, waiting_since
        if err == "stopped":
            return
        if err == DEFERRED:
            # the encoder was not answering: leave the row exactly as it was
            deferred += 1
            return
        if err == WAITS_PLATFORM:
            # untouched too, and the round goes on (work's reason)
            return
        if err is not None:
            record_error(row["uid"], err)
        elif buffered:
            # embedded and not yet written: its batch's commit marks it
            if not awaiting:
                waiting_since = time.time()
            awaiting[int(row["native_id"])] = row["uid"]
        else:
            mark_done([row["uid"]])
            done += 1
            stage_progress.committed(collection.name, "embed")

    # THE BATCH IS WRITTEN OFF THE STREAM (München, 2026-12-08; the operator:
    # "Fix the gpu idle"). The commit ran on THIS thread, and while it waited
    # for the manifest's write lock (`vector_write_lock`, BEGIN IMMEDIATE,
    # held meanwhile by the corpus scan's batches and a compaction) no
    # finished document was collected and none submitted: the window drained
    # and the encoder sat idle. Measured live on wikidata, 32 py-spy samples
    # of this thread over a minute: 34 % in the flush (31 % on the lock
    # alone) with 0 documents at the encoder, 13 % with the window full; the
    # card busy 18 % over 10 min (schedule-report --gpu) while the engine
    # alone embeds 72-76 texts/s; passes of 1.5 to 34 chunks/s.
    # Now ONE writer thread, on its own manifest connection, commits a batch
    # while this thread keeps collecting and refilling; at most one batch is
    # being written and the next one gathers meanwhile. Unchanged: one Lance
    # commit and one transaction per batch, the marks inside it (invariant
    # 2), batches committed in order. Back-pressure: past
    # EMBED_WRITE_BACKLOG groups awaiting, this thread waits for the write.
    # The standard form is a single-writer queue (the "group commit" of
    # databases); a fuller one would also keep the pool and the lent
    # connections across calls, which this change does not touch.
    writer = None                   # ThreadPoolExecutor(1), made with the first batch
    writing = None                  # the future of the batch being written
    writing_uids: set = set()       # its documents, unmarked until it lands (`refill`)
    wcon: list = []                 # the writer's connection, opened on its own thread

    def writer_con():
        if not wcon:
            wcon.append(db.connect(collection, shared=True))
        return wcon[0]

    def write_batch(batch, docs) -> tuple[int, int]:
        """On the writer thread: ONE Lance commit for the batch, marked done
        inside the same manifest transaction. Returns (written, deferred)."""
        c = writer_con()
        uids = [batch[d.book_id] for d in docs]
        try:
            embeddings.write_pending(docs, collection, lock_con=c,
                                     on_written=lambda: mark_done(uids, c))
            return len(uids), 0
        except Exception as e:  # noqa: BLE001
            if transient_failure(e):
                # nothing marked: embedded again later
                why_deferred(f"the write: {type(e).__name__}: {e}", len(uids))
                return 0, len(uids)
        # not the moment's fault: one document at a time, so that only the
        # one at fault is recorded as such
        ok = dfr = 0
        for doc in docs:
            uid = batch[doc.book_id]
            try:
                embeddings.write_pending([doc], collection, lock_con=c,
                                         on_written=lambda u=uid: mark_done([u], c))
                ok += 1
            except Exception as e:  # noqa: BLE001
                if transient_failure(e):
                    dfr += 1
                    why_deferred(f"the write: {type(e).__name__}: {e}")
                else:
                    record_error(uid, f"{type(e).__name__}: {e}"[:400], c)
        return ok, dfr

    def collect_write(block: bool) -> None:
        nonlocal writing, done, deferred
        if writing is None or (not block and not writing.done()):
            return
        fut, writing = writing, None
        writing_uids.clear()
        ok, dfr = fut.result()
        done += ok
        deferred += dfr
        if ok:
            stage_progress.committed(collection.name, "embed")

    def flush(block: bool = False, final: bool = False) -> None:
        """Hand what was embedded since the last batch to the writer, unless
        a batch is being written: then it keeps gathering. `block`: wait for
        the batch being written first (back-pressure); `final`: and for this
        one too (the call's end, SIGTERM included)."""
        nonlocal writer, writing
        collect_write(block or final)
        if writing is not None or not awaiting:
            return
        batch = dict(awaiting)
        awaiting.clear()
        docs = sink.take(list(batch))
        if writer is None:
            writer = ThreadPoolExecutor(max_workers=1,
                                        thread_name_prefix=f"embed-write-{collection.name}")
        import contextvars
        writing_uids.update(batch.values())
        writing = writer.submit(contextvars.copy_context().run, write_batch, batch, docs)
        if final:
            collect_write(True)

    def settle_empty(group_rows, held) -> list:
        """The candidates the CURRENT chunker cut to nothing (`chunks` = 0,
        `tokens` = 0, written by this `FTS_VERSION`) and that hold no vector:
        marked done here, in one transaction, without a slot, a cut or an
        encoder call — what their trip through a stream ended in anyway
        (`upsert_book` writes nothing, `mark_done`). wikipedia's dump layer:
        15.76 M of the 18.8 M remaining are redirects, ~85 % of every
        stream from rowid 35 M on, 12 ms of cutting each (München,
        2026-10-30). A document that still holds vectors takes the normal
        path, whose delete removes them. Returns the rest."""
        nonlocal done
        if held is None:
            return list(group_rows)
        empty = [r for r in group_rows
                 if not (r["chunks"] or 0) and not (r["tokens"] or 0)
                 and r["fts_version"] == config.FTS_VERSION and not held.of(r["native_id"])]
        if not empty:
            return list(group_rows)
        uids = [r["uid"] for r in empty]
        own = not con.in_transaction
        try:
            if own:
                con.execute("BEGIN IMMEDIATE")
            mark_done(uids)
            if own:
                con.execute("COMMIT")
        except Exception as e:  # noqa: BLE001 — the manifest held: they take the normal path
            if own and con.in_transaction:
                con.execute("ROLLBACK")
            if not transient_failure(e):
                raise
            return list(group_rows)
        done += len(uids)
        gone = set(uids)
        return [r for r in group_rows if r["uid"] not in gone]

    def refill(pool) -> None:
        nonlocal queue
        while len(in_flight) < window and not _stop.is_set() \
                and not ending and (keep_going is None or keep_going()):
            if not queue:
                # candidates committed by THIS thread are already out of the
                # selection; the ones in flight or awaiting their batch's
                # commit are not, hence `seen`
                # ...and with the batch written off the stream, the ones
                # being written are not either: the read is widened by as
                # many unmarked documents as the call holds, so it is handed
                # the next group and not the same one again (2026-12-08)
                unmarked = len(in_flight) + len(awaiting) + len(writing_uids)
                fresh = [r for r in _embed_candidates(con, scope, group + unmarked, collection)
                         if r["uid"] not in seen][:group]
                if not fresh:
                    stats.recorder().set_backlog(collection.name, False)
                    return
                seen.update(r["uid"] for r in fresh)
                held = read_held(fresh)
                fresh = settle_empty(fresh, held)
                if not fresh:
                    # every one was cut to nothing and is marked: the next group
                    # (wikipedia's redirects, ~85 % of a stream: the node,
                    # 2026-11-01, raised `pop from empty list` every few seconds)
                    continue
                cut = prepared(fresh)
                queue = [(r, held, cut.get(r["uid"])) for r in fresh]
            row, held, cut = queue.pop(0)
            in_flight[pool.submit(work, row, held, cut)] = row["uid"]
        stats.recorder().set_in_flight(collection.name, len(in_flight))

    def say_embedded() -> None:
        # how long the batch took and its rate (operator, 2026-11-15: "shall report in how much
        # time the chunks have been embedded and the resulting chunks/s of the batch"): the wall
        # time from the batch's announcement (or the last rollover) to now, over the chunks the
        # encoder embedded — reused ones cost no encoder time and are not counted in the rate
        db.log_event(con, "info", "embed",
                     f"embedded {done} document(s) at concurrency "
                     f"{recipe.concurrency if slots is None else slots}: "
                     f"{tally.embedded} chunks embedded, {tally.reused} reused"
                     + batch_rate(tally.embedded, time.monotonic() - started))

    def rollover() -> None:
        """At the deadline: go on (the window's line said, its counters
        started again, `seen` cut back to what is still unmarked), or end the
        stream when the producer's checks no longer hold (`may_go_on`)."""
        nonlocal deadline, ending, done, done_total, started, tally
        if ending or time.time() < deadline:
            return
        if may_go_on is None or not may_go_on():
            ending = True               # what is in flight finishes; nothing new is taken
            return
        if done:
            say_embedded()
        done_total += done
        done = 0
        with tally_lock:
            tally = embeddings.EmbedCounts()
        started = time.monotonic()
        deadline = time.time() + getattr(config, "EMBED_STREAM_S", 120.0)
        # what is marked is out of the selection by itself; `seen` keeps only
        # what is not yet, so it never grows with the stream's length
        seen.intersection_update(set(in_flight.values()) | set(awaiting.values()) | writing_uids
                                 | {q[0]["uid"] for q in queue})

    # the first group's empty documents, as every refill's (`settle_empty`)
    left = {r["uid"] for r in settle_empty([q[0] for q in queue], first_held)}
    queue = [q for q in queue if q[0]["uid"] in left]
    pin = _pin_begin(collection, recipe)
    try:
        if coalesce:
            co = embeddings.Coalescer(recipe, size=size, lanes=slots, name=collection.name)
        with ThreadPoolExecutor(max_workers=window) as pool:
            refill(pool)
            while in_flight:
                finished, _ = wait(list(in_flight), return_when=FIRST_COMPLETED)
                for fut in finished:
                    in_flight.pop(fut)
                    commit(*fut.result())
                if len(awaiting) >= group or (
                        awaiting and time.time() - waiting_since >= config.EMBED_COMMIT_S):
                    # the writer behind by EMBED_WRITE_BACKLOG groups: wait for it
                    flush(block=len(awaiting) >= EMBED_WRITE_BACKLOG * group)
                else:
                    collect_write(False)
                # a dead encoder must not be walked document by document:
                # stop refilling as soon as a deferral shows up; and when a
                # whole group's worth has waited for the platform with nothing
                # embedded, the rest of the corpus is not walked this round
                rollover()
                if deferred == 0 and not (len(platform_waits) >= group and not (done or done_total)
                                          and not awaiting):
                    refill(pool)
                stats.recorder().set_in_flight(collection.name, len(in_flight))
        flush(final=True)   # what was embedded is written, SIGTERM included
    finally:
        if writer is not None:
            # a batch being written ends its transaction before the call returns
            writer.shutdown(wait=True)
        for c in wcon:
            c.close()
        if co is not None:
            co.close()
            db.log_event(con, "info", "embed",
                         f"requests filled across documents: {co.texts} texts in "
                         f"{co.requests} request(s) of up to {size}")
        stats.recorder().set_in_flight(collection.name, 0)
        if deferred or _stop.is_set() or (keep_going is not None and not keep_going()):
            stats.recorder().set_backlog(collection.name, False)   # held back, not waiting
        _pin_end(pin)
        with lent_lock:
            for c in lent:
                c.close()
            lent.clear()
    if exhausted:
        say_exhausted(con, "embed", exhausted[-1])
    if wrong_endpoint:
        _pause_embedding(con, collection, wrong_endpoint[-1])
    elif done or done_total:
        _endpoint_answered(con, collection)
    if timed_out and not answered_here:
        # timed out and answered nobody: a hung backend is sent nothing more
        # for a while (an answer to anyone else releases it)
        _hold_busy(con, collection, endpoint, timed_out[-1])
    if done:
        say_embedded()
    if platform_waits:
        # the serial path's one line, not "encoder unreachable" every round
        _say_platform_missing(con, collection, "embed", platform_waits[-1])
    if deferred:
        said = "; ".join(f"{n} × {why}" for why, n in deferred_why.most_common(3))
        more = len(deferred_why) - 3
        db.log_event(con, "warn", "embed",
                     f"{deferred} document(s) deferred: "
                     + (said + (f"; {more} other reason(s)" if more > 0 else "") if said
                        else "no reason recorded")
                     + "; untouched, and retried when it answers again")
    # Nothing embedded and something deferred means the endpoint is down:
    # report no work so the caller yields the round rather than spinning
    # through the rest of the corpus against a dead encoder.
    if not (done or done_total):
        _idle(f"{len(rows)} candidate(s) selected, none embedded"
              + (": each deferred (the line above says why)" if deferred else ""))
    return bool(done or done_total)

# Acquisition runs in a BACKGROUND THREAD per collection (§5.2's "download ∥
# checksum ∥ parse" axis). Observed live: a `grow full` on PubMed put a
# multi-hour 45 GB fetch inside the round loop and froze every collection's
# pipeline for the duration — the single-threaded worker must keep rounding
# while bytes move. One thread per collection at most; run_acquisition gets
# its OWN manifest connection (its threading contract: the calling thread
# owns the con exclusively; SQLite WAL + busy_timeout handle cross-connection
# writes). Completion raises a flag the main loop turns into a discovery
# scan, so newly fetched files enter the pipeline without waiting for the
# next interval.
#: Per-collection removal signal, independent of WORKER_PIPELINE_THREADS —
#: `_sync_pipeline_threads` mints its own only in pipeline mode and runs
#: LATER in the round than `_sync_collections`, so neither could serve the
#: byte-moving threads. They stopped only on SIGTERM: a retired collection
#: went on fetching from its origin and draining its archive.
_gone: dict[str, threading.Event] = {}


def _gone_event(name: str) -> threading.Event:
    return _gone.setdefault(name, threading.Event())


#: name -> set while the collection is paused on its own (`node pause
#: <collection>`): set by `_hold_locks` BEFORE it retires the collection's
#: threads, cleared when it holds the collection again — so a fetch its pause
#: stopped tells that from a retirement (`_acquire_worker`)
_own_pauses: dict[str, threading.Event] = {}


def _own_pause_event(name: str) -> threading.Event:
    return _own_pauses.setdefault(name, threading.Event())



def _switch_event(switch: str, name: str) -> threading.Event:
    """A SWITCH OF app/fetch_switches.toml AS THE EVENT THIS PROCESS SETS FOR
    IT, for collection `name`: the round loop reads the node's store once a
    round and sets these (`_note_pause_from_state`, `_hold_locks`,
    `_sync_frozen`, `_apply_acquire_change`), so a fetch in flight polls an
    event and never the store. A switch with no event here is refused: one
    added to the table must be given the event that carries it."""
    if switch == fetch_switches.STOP:
        return _stop
    if switch == fetch_switches.PAUSE:
        return _own_pause_event(name)
    if switch == fetch_switches.GONE:
        return _gone_event(name)
    if switch == fetch_switches.MODE:
        return _paused
    if switch == fetch_switches.FREEZE:
        return _frozen_event(name)
    if switch == fetch_switches.ORIGIN_OFF:
        return _acquire_off_event(name)
    raise KeyError(f"no event carries the switch {switch!r} in this process")


def _fetch_stop(fetcher: str, name: str, *more: threading.Event) -> "_AnyStop":
    """THE STOP A FETCH OF COLLECTION `name` ENDS AT, COMPOSED FROM ITS ROW
    (app/fetch_switches.toml `in_flight`, in the row's order — the first set
    is the one `fired` names): the ONE place a fetch's stop is put together
    (docs/notes/architecture-layout.md §5.8). Three were written by hand, and
    each lacked a switch once — the mode (seed-only's ten hours, 2026-09-13),
    the freeze and "do not fetch" (2026-11-26), the intake's own (2026-12-18).
    `more`: an event that is no switch (the corpus fetch's "`[fetch]`
    changed", which starts it again). Built at each asking: a collection
    that runs again has fresh events (`_hold_locks`, `_gone.pop`)."""
    events = {switch: _switch_event(switch, name) for switch in fetch_switches.in_flight(fetcher)}
    stop = _AnyStop(*events.values(), *more)
    stop.of = events
    # the row's switches that say the collection is LEAVING, apart (the
    # table's `leaves`): what a unit that begins something asks
    leaving = [events[s] for s in fetch_switches.leaving() if s in events]
    stop.leaves = _AnyStop(*leaving) if leaving else None
    return stop


def _intake_stop(name: str) -> "_AnyStop":
    """THE STOP `name`'s INTAKE FROM PEERS ENDS AT (app/share/transport.py
    `stop_of`): the process's, the collection's own pause, its retirement,
    the node's mode fetching nothing and its freeze — the row of the
    worker's own fetch without `acquire_enabled`, which is of the ORIGIN
    alone (07 §7.8). Its `leaves` (`_fetch_stop`) is what tells a frozen
    collection, which still applies its producers' withdrawals, from one
    being paused or forgotten, which begins nothing
    (app/share/transport.py `left`)."""
    return _fetch_stop(fetch_switches.INTAKE, name)


def _history_stop(name: str) -> "_AnyStop":
    """THE STOP A READER'S HISTORY FETCH FOR `name` ENDS AT, between its
    units (app/ask/history.py `fetch`): its row's — the process's, the
    collection's own pause, its retirement and the node's mode fetching
    nothing. Until 2026-12-18 it read the process's stop alone: a
    collection paused, or forgotten, while a question's fetch ran had its
    versions landed all the same — into a folder the forget had removed,
    which the landing made again. NOT its freeze nor `acquire_enabled`:
    whether a reader's question may fetch under either is a rule nobody
    wrote (the row's `open` cells, asked of the operator)."""
    return _fetch_stop(fetch_switches.HISTORY, name)


_acquire_threads: dict[str, threading.Thread] = {}
_acquire_done: dict[str, bool] = {}      # collection -> did it fetch anything
#: collections whose corpus fetch the node's PAUSE stopped or refused — not
#: SIGTERM, not retirement. The main loop re-arms them on the first round
#: the node is no longer paused (`_rearm_paused_aborts`). Guarded by
#: _acquire_lock.
_paused_aborts: set[str] = set()
#: name -> when to ask again a fetch another writer's claim refused (`_acquire_worker`,
#: `_rearm_paused_aborts`). Guarded by `_acquire_lock`.
_claim_retries: dict[str, float] = {}
#: THE ORIGIN'S EPISODE ASKED AGAIN (München, 2026-12-04, D132:
#: eurlex5-nemo-1024's startup fetch met Cellar's 500 on a listing page after
#: its four attempts, was logged "failed", and nothing asked it again until
#: the discovery 360 minutes away; the node's resume asks only what a pause
#: stopped). A pass the origin's episode ended is a DEFERRAL (CLAUDE.md:
#: deferral is not failure), asked again by `_claim_retries` in
#: `_episode_retry_s(k)`: 5, 10, 20, 40, then every 60 minutes while the
#: episodes follow one another. app/acquire/backoff.py's doubling, without its
#: jitter: one client per collection, and the wait is said in the line.
#: name -> the episodes in a row that ended its passes. Guarded by `_acquire_lock`.
_episodes: dict[str, int] = {}
EPISODE_RETRY_BASE_S = 300.0
EPISODE_RETRY_CAP_S = 3600.0


def _episode_retry_s(k: int) -> float:
    """The wait before asking again a fetch the origin's episode ended,
    the `k`-th in a row (k >= 1)."""
    policy = acquire_backoff.Policy(base_s=EPISODE_RETRY_BASE_S, cap_s=EPISODE_RETRY_CAP_S)
    return acquire_backoff.wait_s(k, policy, draw=lambda _lo, hi: hi)


def _origins_episode(e: BaseException) -> bool:
    """Did the origin end this pass — a timeout, a dropped connection, its
    5xx after the attempts — rather than the request or our code? Read as the
    engine reads a file's fault (`engine.transient`)."""
    if isinstance(e, httpx.TransportError):
        return True
    return isinstance(e, AcquireTransportError) and acquire_engine.transient(f"{type(e).__name__}: {e}")
#: re-arms whose collection the node holds and does not run this round (paused
#: on its own, another writer's lock): asked once it runs again. Guarded by
#: `_acquire_lock`.
_paused_waiting: set[str] = set()
#: name -> why it is re-armed, where that is not the node's resume. Guarded by
#: `_acquire_lock`.
_rearm_reason: dict[str, str] = {}
_acquire_lock = threading.Lock()


#: "DO NOT FETCH" TAKES EFFECT AT ONCE (Legal and München, 2026-11-26). Per
#: collection: set when its file's `acquire_enabled` goes from on to off
#: (`_apply_acquire_switch`), so a fetch ALREADY RUNNING ends at its next unit
#: — as a pause and a freeze end it. Until then the switch was read where a
#: fetch STARTS and nowhere else: EUR-Lex5.next's went on asking Cellar for
#: 4 min 45 s after the worker had read `acquire_enabled = false` and logged
#: "config changed", 164 more files, until `node pause` aborted it — while a
#: newer bulk dump sat unused (CLAUDE.md, the bulk first: a pass that asks
#: the API while the bulk is unused is a defect). The same omission as
#: seed-only's ten hours of 2026-09-13 below, one switch further.
_acquire_off_events: dict[str, threading.Event] = {}
_acquire_off_lock = threading.Lock()


def _acquire_off_event(name: str) -> threading.Event:
    with _acquire_off_lock:
        return _acquire_off_events.setdefault(name, threading.Event())


#: A `[fetch]` EDIT REACHES THE FETCH IN FLIGHT (app/acquire/fetch_settings.py).
#: Per collection: set when its file's `[fetch]` changes while its corpus fetch
#: runs (`_apply_fetch_change`), so that fetch ends at its next unit and starts
#: again under the new values (`_acquire_worker`'s re-arm). A pass fixes its
#: connections, workers and rate at its start, and the hot reload did not
#: count `fetch` as a change: the Met's trial (2026-12-04, München), applied a
#: minute after the worker's restart, never reached the pass that had begun —
#: 458k units, days at the old pace.
_fetch_changed_events: dict[str, threading.Event] = {}
FETCH_CHANGED_REASON = "its [fetch] changed"


def _fetch_changed_event(name: str) -> threading.Event:
    with _acquire_off_lock:
        return _fetch_changed_events.setdefault(name, threading.Event())


def _apply_fetch_change(con, prev, kept) -> None:
    """The collection's file changed its `[fetch]`: the corpus fetch in flight
    ends at its unit, what landed kept, nothing marked failed, and starts
    again under the new values; said once. Nothing running: the next fetch
    reads them."""
    before, after = getattr(prev, "fetch", None), getattr(kept, "fetch", None)
    if before == after:
        return
    with _acquire_lock:
        t = _acquire_threads.get(kept.name)
        running = t is not None and t.is_alive()
        if running:
            _fetch_changed_event(kept.name).set()
    was = before.stated() if before is not None else "none"
    now = after.stated() if after is not None else "none"
    db.log_event(con, "info", "acquire",
                 f"{kept.name}: its [fetch] changed ({was} -> {now}): "
                 + ("the corpus fetch in flight ends at its next unit and starts again under the new "
                    "values — what landed is kept, nothing is marked failed" if running
                    else "the next corpus fetch applies it"))


def _apply_acquire_switch(con, prev, kept) -> None:
    """The collection's file turned its acquisition off (or on): published to
    the fetch in flight. Off: its corpus fetch and its archive fetch end at
    their unit, the `.part` kept and the offset committed, no error on any
    document; said once. On: nothing to stop — the discovery the same change
    asks starts the fetch (`_acquire`, which lifts the event)."""
    if prev.acquire_enabled and not kept.acquire_enabled:
        _acquire_off_event(kept.name).set()
        with _acquire_lock:
            running = [what for what, threads in (("corpus fetch", _acquire_threads),
                                                  ("archive fetch", _archive_threads))
                       if (t := threads.get(kept.name)) is not None and t.is_alive()]
        db.log_event(con, "info", "acquire",
                     f"{kept.name}: acquisition turned off (`acquire_enabled = false`): "
                     + (f"the {' and the '.join(running)} in flight end(s) at the next unit — what landed is "
                        f"kept, nothing is marked failed" if running else "nothing is being fetched")
                     + "; what is there is still scanned, parsed, indexed and embedded")
    elif kept.acquire_enabled and not prev.acquire_enabled:
        _acquire_off_event(kept.name).clear()
        # TURNED ON AGAIN WHILE THE FETCH THE "OFF" STOPPED STILL UNWINDS: the
        # discovery this change asks reaches `_acquire`, which finds the thread
        # alive and the event clear, and returns — the fetch was lost (the
        # third read, run, in the production order: this edit first). Asked
        # again once that thread is gone, by the re-arm a pause's stop uses
        with _acquire_lock:
            t = _acquire_threads.get(kept.name)
            if t is not None and t.is_alive():
                _paused_aborts.add(kept.name)
                _rearm_reason[kept.name] = ACQUIRE_ON_REASON


def _background_priority() -> None:
    """Acquisition, archive fetches and discovery yield the CPU to the
    encoder feeders like indexing does (docs/notes/scheduling.md §12) —
    measured 2026-09-19, gutenberg's rsync listing held the GIL parsing
    dates while its encoder sat idle. Threads they spawn inherit it.

    Never the MAIN thread: nice cannot be raised back without
    CAP_SYS_NICE, and a caller that ran one of these inline there (a test,
    a CLI) would leave the whole process's main thread lowered for good."""
    if threading.current_thread() is threading.main_thread():
        return
    if producers_enabled(bool(config.WORKER_PIPELINE_THREADS)):
        _lower_own_priority(config.BACKGROUND_NICE)


def _acquire_worker(collection, spec, profile: str, reason: str) -> None:
    _background_priority()
    con = db.connect(collection)
    fetched_any = False
    restart: str | None = None
    stop: _AnyStop | None = None
    own_pause: threading.Event | None = None
    try:
        # `_paused` IS PART OF THE STOP, and for ten hours it was not.
        #
        # The main loop sets `_paused` for both `paused` and `seed-only`,
        # and both promise no downloads — docs/07 defines `node pause` as
        # "no work", and seed-only is "downloads and processing stand down
        # exactly like pause". But this stop was SIGTERM-or-removed only,
        # so a fetch already in flight never looked at the state again.
        # A gutenberg fetch is one rsync over the whole mirror, hours long.
        #
        # Measured 2026-09-13: seed-only was set at 22:45 and cleared at
        # 08:50 the next morning, and 204,486 files (160.3 GB) were fetched
        # inside that window — in every one of its ten hours, not a burst
        # at an edge. The operator asked why the node was still
        # downloading while it said "seeding only". It was, the whole time.
        #
        # Stopping here reuses the SIGTERM path end to end, which is why it
        # is safe: rsync's leader is SIGTERMed within `_POLL_SECONDS` and
        # ends itself and its receiver in under a second (its group is
        # SIGKILLed only past a bound), `--partial` leaves a truthful `.part`, the row is
        # recorded by `_upsert_aborted` — no error, no retry burned — and
        # the next run resumes by Range. `acquire-only` does not set
        # `_paused`, so it keeps fetching, which is that mode's whole point.
        # A FREEZE IS PART OF THE STOP too (07 §7.3 `node freeze`): a fetch
        # already running when the collection is frozen ends at its unit, its
        # `.part` kept and the offset committed; the unfreeze asks it again
        # ...AND SO IS ITS FILE TURNING ACQUISITION OFF (`_acquire_off_event`)
        # its own pause BEFORE the retirement it causes: `fired` names the first set
        # ...AND ITS FILE'S `[fetch]` CHANGING (`_fetch_changed_event`): started
        # again below, under the new values. Composed from the fetcher's row
        # (`_fetch_stop`), and the pause's event taken FROM the stop: the one
        # it polls is the one `fired` is compared with
        stop = _fetch_stop(fetch_switches.CORPUS, collection.name, _fetch_changed_event(collection.name))
        own_pause = stop.of[fetch_switches.PAUSE]
        result = acquire_engine.run_acquisition(
            con, collection, spec, profile, stop=stop)
        fetched_any = bool(result.get("fetched"))
        # A PASS THAT ASKS TO BE STARTED AGAIN (a fetch trial's first refusal
        # ended it: app/acquire/engine.py `_end_trial`), so the next one
        # applies what the file and the trial's outcome now say
        restart = result.get("restart")
        with _acquire_lock:
            _episodes.pop(collection.name, None)        # the origin answered this pass
        try:
            db.log_event(con, "info", "acquire", f"corpus fetch ({reason}): {result}")
        except sqlite3.OperationalError:
            pass    # the pass is done: a busy manifest's line is no reason to fetch again
    except (LicenseAckRequiredError, DiskPreflightError) as e:
        db.log_event(con, "error", "acquire", str(e))
    except acquire_claim.AcquisitionBusy as e:
        # ANOTHER WRITER'S CLAIM: a deferral, never a failure, and ASKED AGAIN
        # when that claim goes stale if its holder does not renew it — a dead
        # holder whose claim is younger than its staleness (a worker a crash
        # killed and a container that did not restart the host) refused the
        # startup fetch of its successor, said "re-run once the claim goes
        # stale", and nothing did (München, 2026-11-26, D6: 101 minutes)
        retry_at = time.time() + e.retry_in
        with _acquire_lock:
            _claim_retries[collection.name] = retry_at
        db.log_event(con, "warn", "acquire",
                     f"corpus fetch ({reason}) deferred — another writer holds the acquisition claim "
                     f"({e.holder}, claimed {e.held_for} s ago); asked again in {e.retry_in:.0f} s, "
                     f"when it would be stale"[:400])
    except sqlite3.OperationalError as e:
        if not _busy_error(e):
            # NOT A BUSY MANIFEST (read-only, full, an I/O error): retried every
            # 30 s it would list the origin again each time, for ever (the fifth
            # read, run) — said as what it is, and left to the next discovery
            db.log_event(con, "error", "acquire",
                         f"corpus fetch ({reason}) failed: the manifest refused it: "
                         f"{type(e).__name__}: {e}"[:400])
            return
        # The manifest was busy past the busy timeout — a discovery pass
        # streaming millions of rows can starve this thread. A deferral, not a
        # failure, and ASKED AGAIN, as a refusal is (`_claim_retries`): the
        # completion flag asks nothing for a fetch that fetched nothing, and the
        # fetch was lost until the interval's discovery (the fourth read, run).
        # What landed before a mid-pass busy write is scanned by the discovery
        # the retried fetch asks, or by the next one
        # WHAT LANDED BEFORE IT is scanned: the pass tells how many it fetched
        # (`engine`: `e.fetched`), and the completion below asks the scan — the
        # retried fetch may land nothing and ask none (the sixth read, run)
        fetched_any = bool(getattr(e, "fetched", 0))
        with _acquire_lock:
            _claim_retries[collection.name] = time.time() + CLAIM_READ_AGAIN_S
            _retry_reason[collection.name] = "the manifest was busy"
        try:
            db.log_event(con, "warn", "acquire",
                         f"corpus fetch ({reason}) deferred — manifest busy "
                         f"({e}); retrying in {CLAIM_READ_AGAIN_S:.0f} s")
        except sqlite3.OperationalError:
            pass                    # the retry is armed: the line is a courtesy
    except acquire_cutoff_hold.CutoffHold as e:
        # A PERIOD'S CUTOFF HOLDS THE FETCH until its snapshot is made
        # (app/acquire/cutoff_hold.py; the snapshot keeper makes it): asked
        # again every RETRY_S, never a failure
        wait = max(1.0, float(e.retry_in or 0.0))
        with _acquire_lock:
            _claim_retries[collection.name] = time.time() + wait
            _retry_reason[collection.name] = f"snapshot {e.period}"
        try:
            db.log_event(con, "info", "acquire",
                         f"corpus fetch ({reason}) held — {e}; asked again in {wait:.0f} s"[:600])
        except sqlite3.OperationalError:
            pass                    # the retry is armed: the line is a courtesy
    except acquire_engine.ListingDeferred as e:
        # THE ORIGIN REFUSED THE LISTING, or it was not asked while the endpoint
        # cools down after a refusal (the engine's `_list_once`): asked again
        # when the endpoint may be, by the spec's own refusal rule (the Met:
        # 10 s doubling to 5 min, then every 5 min; operator 2026-12-01)
        wait = max(1.0, float(e.retry_in or 0.0))
        with _acquire_lock:
            _claim_retries[collection.name] = time.time() + wait
            _retry_reason[collection.name] = "the origin's refusal"
        at = time.strftime("%H:%M:%SZ", time.gmtime(time.time() + wait))
        try:
            db.log_event(con, "warn", "acquire",
                         f"corpus fetch ({reason}) deferred — {e}; asked again in {wait:.0f} s, at {at}"[:400])
        except sqlite3.OperationalError:
            pass                    # the retry is armed: the line is a courtesy
    except (httpx.TransportError, AcquireTransportError) as e:
        if not _origins_episode(e):
            # the request's own fault or ours (a 4xx, a parse): said as a
            # failure, and left to a person, as before
            db.log_event(con, "error", "acquire",
                         f"corpus fetch ({reason}) failed: {type(e).__name__}: {e}"[:400])
            return
        # THE ORIGIN DID NOT ANSWER — a timeout, a reset, a refused
        # connection, its 5xx after the attempts: the origin's state, not the
        # collection's (CLAUDE.md: deferral is not failure). What landed is
        # kept and checkpointed. Asked again in `_episode_retry_s` — never
        # every round, which would hammer an origin that is down, and never
        # left to the discovery 360 minutes away (D132, `_episodes`). Logged
        # as an ERROR until 2026-10-13 (normattiva: one ReadTimeout); the
        # app's TransportError until 2026-12-04 (eurlex5-nemo-1024: Cellar's 500)
        with _acquire_lock:
            k = _episodes[collection.name] = _episodes.get(collection.name, 0) + 1
            wait = _episode_retry_s(k)
            _claim_retries[collection.name] = time.time() + wait
            _retry_reason[collection.name] = "the origin's episode"
        at = time.strftime("%H:%MZ", time.gmtime(time.time() + wait))
        try:
            db.log_event(con, "warn", "acquire",
                         f"corpus fetch ({reason}) deferred — the origin did not answer; asked again "
                         f"in {wait / 60:.0f} min, at {at} (episode {k} in a row): "
                         f"{type(e).__name__}: {e}"[:400])
        except sqlite3.OperationalError:
            pass                    # the retry is armed: the line is a courtesy
    except Exception as e:   # noqa: BLE001 — a fetch must never kill its thread silently
        db.log_event(con, "error", "acquire",
                     f"corpus fetch ({reason}) failed: {type(e).__name__}: {e}"[:400])
    finally:
        con.close()
        with _acquire_lock:
            # a `[fetch]` edit during this pass (`_apply_fetch_change`): taken
            # here, under the lock it is set under, whatever stopped the pass
            changed_ev = _fetch_changed_event(collection.name)
            changed = changed_ev.is_set()
            changed_ev.clear()
            # only a fetch that actually LANDED files needs a rescan; a
            # no-op fetch requesting one is how the acquire/discover loop
            # sustained itself
            _acquire_done[collection.name] = fetched_any
            # A FETCH THE PAUSE STOPPED MUST BE RESTARTED BY THE RESUME.
            #
            # Marked HERE, in the same critical section that reports the
            # fetch done — never earlier. The second review reproduced why:
            # marked in the try body, the name was visible while this thread
            # still had a closing log write to make (busy_timeout 60 s); a
            # resume inside that window consumed the re-arm, `_acquire` saw
            # this thread still alive and returned silently, and then this
            # `finally` reported done with the name no longer pending — so
            # the next round queued `acquire=False` and the 360-minute gap
            # came straight back. Now "done" and "stopped by the pause" are
            # published together or not at all, and `_rearm_paused_aborts`
            # also waits for the thread to be gone.
            #
            # From `stop.fired`, which records WHICH event stopped it — not
            # from `_paused` now, since the operator may already have
            # resumed while rsync's terminate grace ran.
            if stop is not None and stop.fired is _paused and not _stop.is_set():
                _paused_aborts.add(collection.name)
            # ...AND ONE ITS COLLECTION'S OWN PAUSE STOPPED (`node pause
            # <collection>`: `_hold_locks` retires it) — by the collection's
            # resume: the re-arm keeps it while the collection is not run and
            # drops it if the collection is gone (München, 2026-11-26, D7: the
            # resume asked no fetch, which stood still until a hand toggle).
            # A retirement alone (`hold collection forget`) is not a pause
            elif stop is not None and own_pause is not None and stop.fired is own_pause \
                    and not _stop.is_set():
                _paused_aborts.add(collection.name)
                _rearm_reason[collection.name] = "the collection resumed"
            # ...AND ONE ITS `[fetch]` CHANGED UNDER, OR A TRIAL'S END ASKED
            # AGAIN: started again at once, under the values the file and the
            # trial's outcome now give (the re-arm waits for this thread to go)
            if changed and not _stop.is_set() and collection.name not in _paused_aborts:
                _paused_aborts.add(collection.name)
                _rearm_reason[collection.name] = FETCH_CHANGED_REASON
            elif restart and not _stop.is_set() and collection.name not in _paused_aborts:
                _paused_aborts.add(collection.name)
                _rearm_reason[collection.name] = restart


# ---- frozen collections (07 §7.3 `node freeze`; docs/notes/collection-freeze.md) ----
#
# A frozen collection is RUN on the version it holds; what stops is its
# updates: the fetch (`_acquire`, `_acquire_archive`, and the stop of a fetch
# in flight), the scan of its origin (`_scan_only`), and — in app/share — every
# intake from peers. The set is read from state/node.sqlite once a round by
# the main loop (`_sync_frozen`), as the pause is, and every gate here reads
# that one copy.
_frozen_names: frozenset[str] = frozenset()
#: per collection: set while it is frozen, so a fetch or a scan in flight ends at its unit
_frozen_events: dict[str, threading.Event] = {}
_frozen_lock = threading.Lock()
#: collections unfrozen and not yet caught up: a discovery with its fetch is
#: asked for each once the node runs it (a paused one waits for its resume)
_catch_up_owed: set[str] = set()


def _frozen_event(name: str) -> threading.Event:
    with _frozen_lock:
        return _frozen_events.setdefault(name, threading.Event())


def _is_frozen(name: str) -> bool:
    return name in _frozen_names


def _sync_frozen(node_con=None) -> tuple[set[str], set[str]]:
    """The frozen set read from the node's store and published to every gate
    here: `(frozen now, unfrozen since the last read)`. An unreadable store
    keeps the last set — a freeze is never lifted by a read that failed."""
    global _frozen_names
    try:
        now = frozenset(node_state.frozen_collections(node_con))
    except Exception:   # noqa: BLE001 — the last set stands
        return set(_frozen_names), set()
    with _frozen_lock:
        before = _frozen_names
        _frozen_names = now
        for name in now:
            _frozen_events.setdefault(name, threading.Event()).set()
        for name, ev in _frozen_events.items():
            if name not in now:
                ev.clear()
        unfrozen = set(before - now)
        _catch_up_owed.update(unfrozen)
        _catch_up_owed.difference_update(now)
    return set(now), unfrozen


def _catch_up_unfrozen(active, last_discover, pipeline: bool, cons=None) -> list[str]:
    """UNFREEZE: everything resumes and catches up. For each collection
    unfrozen that the node runs now: a discovery WITH its fetch — what the
    freeze held back, and whatever a stopped fetch left — as the resume after
    a pause asks (`_rearm_paused_aborts`). A stale queued request is taken
    first: requests are first-reason-wins, and an `acquire=False` left in the
    queue would beat this one. One that is not run now (paused) stays owed."""
    with _frozen_lock:
        if not _catch_up_owed:
            return []                       # the idle round costs nothing
        live = {c.name: c for c in active}
        due = sorted(n for n in _catch_up_owed if n in live)
        _catch_up_owed.difference_update(due)
    for name in due:
        _take_discovery_request(name)
        try:
            if pipeline:
                _request_discovery(name, "unfrozen", acquire=True)
            elif cons is not None and name in cons:
                _discover(cons[name], live[name], "unfrozen")
            last_discover[name] = time.time()
        except Exception as e:   # noqa: BLE001 — one collection's catch-up, not the round
            with _frozen_lock:
                _catch_up_owed.add(name)
            try:
                db.log_event(cons[name], "warn", "acquire",
                             f"unfrozen: the catch-up discovery failed, retried next round: "
                             f"{type(e).__name__}: {e}"[:400])
            except Exception:   # noqa: BLE001 — the log is a courtesy
                pass
    return due


def _say_frozen(con, collection, what: str) -> None:
    """A frozen collection's deferral, said once an hour per kind (CLAUDE.md:
    deferral is not failure — nothing is written to any document)."""
    if time.time() - _said.get((collection.name, f"frozen-{what}"), 0.0) <= 3600.0:
        return                              # said this hour: not even the store is read
    since = node_state.frozen_since(collection.name) or {}
    by = f" by {since['by']!r}" if since.get("by") else ""
    when = f" since {since['when']}" if since.get("when") else ""
    says = {"fetch": "nothing is fetched from its origin",
            "scan": "its origin is not scanned: no document is re-opened or added because a file changed"}
    _say_once(con, collection.name, f"frozen-{what}",
              f"{collection.name} is frozen{when}{by}: {says.get(what, what)}; it is parsed, indexed, "
              f"embedded and searched as it is, and catches up when unfrozen "
              f"(`louise node unfreeze {collection.name}`)")


def _acquire(con, collection, reason: str) -> None:
    """Starts (or skips, if one is already running) the background fetch for
    a collection that has opted in. Off by default (acquire_enabled False) so
    a hand-populated deployment sees no surprise outbound traffic."""
    if not collection.acquire_enabled:
        return
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    if spec is None:
        return
    if _is_frozen(collection.name):
        # FROZEN (07 §7.3 `node freeze`): the fetch stage does nothing — a
        # deferral, said once an hour; the unfreeze asks the fetch again
        _say_frozen(con, collection, "fetch")
        return
    if not collection.profile:
        # `collection.profile or "demo"` used to stand below. A collection
        # with acquisition ON and no profile declared is a configuration
        # error, and answering it by fetching the DEMO slice is the wrong
        # kind of answer: the operator asked for a corpus and silently got
        # a sample, with the Library's "fetched N of M" counting against
        # the sample's denominator so it even looked complete.
        #
        # Observed live 2026-09-11: gutenberg's `profile = "full"` was lost
        # in a TOML rewrite and nothing said so — the card read
        # "(hand-populated)" and a background fetch would have pulled demo.
        now = time.time()
        if now - _profile_nagged.get(collection.name, 0.0) > 3600:
            _profile_nagged[collection.name] = now
            db.log_event(con, "warn", "acquire",
                         f"{collection.name}: acquisition is enabled but no "
                         f"profile is declared, so there is nothing to fetch. "
                         f"Set `profile` in collections/{collection.name}.toml "
                         f"(offered: {', '.join(sorted(spec.profiles))})")
        return
    if _paused.is_set():
        # Don't START a fetch the stop would abort in its first second —
        # mirrors `_acquire_archive`. But REMEMBER it. The first version
        # returned here recording nothing, on the belief that "the next
        # discovery after resume calls here again". It does not: that
        # discovery is DISCOVER_INTERVAL_MIN away (360 min). Checked after
        # the spec and profile gates, so only a collection that WOULD fetch
        # is re-armed; one that turns out to need nothing costs a single
        # no-op fetch, which requests no rescan and so cannot loop.
        with _acquire_lock:
            _paused_aborts.add(collection.name)
        return
    off = _acquire_off_event(collection.name)
    with _acquire_lock:
        existing = _acquire_threads.get(collection.name)
        if existing is not None and existing.is_alive():
            if off.is_set():
                # TURNED OFF AND ON AGAIN while the fetch the "off" stopped is
                # still unwinding: this call would return silently and the
                # next fetch would wait for the next discovery, 360 minutes
                # away. Asked again once that thread is gone, by the re-arm a
                # pause's stop uses (`_rearm_paused_aborts`)
                off.clear()
                _paused_aborts.add(collection.name)
            return
        off.clear()                 # acquisition is on here (checked above): nothing to stop
        # a retry another writer's claim left owes nothing once a fetch starts:
        # asked after it, it would pay a full discovery for a fetch that ran —
        # nor does the re-arm "acquisition turned on" left (the fourth read, run:
        # the old thread ended before the change's discovery came, a fresh fetch
        # ran, and the re-arm asked a discovery and a fetch more)
        _claim_retries.pop(collection.name, None)
        _retry_reason.pop(collection.name, None)
        if _rearm_reason.get(collection.name) == ACQUIRE_ON_REASON:
            _rearm_reason.pop(collection.name, None)
            _paused_aborts.discard(collection.name)
        thread = threading.Thread(
            target=_acquire_worker,
            args=(collection, spec, collection.profile or "demo", reason),
            name=f"acquire-{collection.name}", daemon=True)
        _acquire_threads[collection.name] = thread
        # STARTED UNDER THE LOCK THAT REGISTERED IT: registered, not yet started,
        # it read as not alive, and a second `_acquire` meanwhile (a retry beside
        # a discovery) started a second pass on the same pending list (the sixth
        # read, run); `retire_collection` could not join it either
        thread.start()
    try:
        db.log_event(con, "info", "acquire",
                     f"corpus fetch ({reason}) started in the background")
    except sqlite3.OperationalError:
        pass                        # a courtesy line on a busy manifest: the fetch runs all the same


_archive_threads: dict[str, threading.Thread] = {}
_archive_log_state: dict[str, dict] = {}


def _archive_worker(collection, reason: str) -> None:
    _background_priority()
    con = db.connect(collection)
    try:
        state = _archive_log_state.setdefault(collection.name, {})
        # The same omission as the corpus fetch above, and the same fix: a
        # genesis archive shard is a multi-GB download (NCBI's shard 8 was
        # 3.05 GB), and `_acquire_archive` checked `_paused` only before
        # STARTING one — so a shard already downloading ignored a pause.
        result = bundle_genesis_fetch.run_fetcher(
            con, collection,
            stop=_fetch_stop(fetch_switches.ARCHIVE, collection.name),
            log_state=state)
        if result.get("fetched"):
            db.log_event(con, "info", "genesis",
                         f"archive fetch ({reason}): landed {len(result['fetched'])} "
                         f"shard(s), stopped: {result['reason']}")
    except LicenseAckRequiredError as e:
        db.log_event(con, "error", "genesis", str(e))
    except sqlite3.OperationalError as e:
        db.log_event(con, "warn", "genesis",
                     f"archive fetch ({reason}) deferred — manifest busy ({e})")
    except Exception as e:   # noqa: BLE001 — a fetch must never kill its thread silently
        db.log_event(con, "error", "genesis",
                     f"archive fetch ({reason}) failed: {type(e).__name__}: {e}"[:400])
    finally:
        con.close()


_archive_last_kick: dict[str, float] = {}
_ARCHIVE_KICK_INTERVAL_S = 600


def _acquire_archive(con, collection, reason: str, force: bool = False) -> None:
    """Amendment 38: a REMOTE genesis archive is the collection's second
    acquisition stream — its shards download on their own thread, under
    the `archive` budget class (behind the corpus), whenever the corpus
    fetch would run. Same opt-in (acquire_enabled), same license gate.
    Called every round from _run_one_step: restarts are throttled to one
    per _ARCHIVE_KICK_INTERVAL_S unless `force` (a shard just went final
    and freed a cache slot)."""
    if not collection.acquire_enabled or not collection.genesis_archive:
        return
    if _paused.is_set() or _is_frozen(collection.name):
        return                  # frozen: no archive shard is downloaded (07 §7.3 `node freeze`)
    archive = bundle_genesis.ARCHIVES.get(collection.genesis_archive)
    if archive is None or archive.local:
        return
    now = time.time()
    with _acquire_lock:
        existing = _archive_threads.get(collection.name)
        if existing is not None and existing.is_alive():
            return
        if not force and now - _archive_last_kick.get(collection.name, 0.0) \
                < _ARCHIVE_KICK_INTERVAL_S:
            return
        _archive_last_kick[collection.name] = now
        thread = threading.Thread(target=_archive_worker, args=(collection, reason),
                                  name=f"archive-{collection.name}", daemon=True)
        _archive_threads[collection.name] = thread
    thread.start()


def _remote_archive(collection) -> bool:
    archive = bundle_genesis.ARCHIVES.get(collection.genesis_archive or "")
    return archive is not None and not archive.local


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
    from ..store import vector_index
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
    from ..store import vector_index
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


def _vector_writes_allowed(collection, con=None) -> bool:
    """Whether this collection's vector writers may run.

    NOT BELOW THE DISK FLOOR (operator, 2026-10-18; app/store/disk_guard.py): a
    vector store whose filesystem is short of space takes no more rows from
    any writer — a deferral, said in the event log, never an error on a
    document.

    For a BUILD or a REFRESH they always may, and that is deliberate
    (2026-08-28). This used to answer "not while the index maintainer is
    working", and with a 41-minute pass reached every few minutes of work
    the collection stood down for most of its life. Lance is MVCC — 210
    concurrent delete+add writes measured during `optimize()`, zero errors
    — and a rare commit conflict surfaces as an exception that
    `vector_store_contended` turns into a deferral: the document is
    untouched and retried, never errored.

    A COMPACTION, and a table's FIRST vector index build (2026-11-24:
    legi_F's lost its one commit after 70 minutes to its own embed writes),
    are the exceptions (2026-09-18). A compaction rewrites fragments,
    so a writer committing underneath takes its commit away rather than
    merely racing it: three of wikipedia's passes died that way in two
    days, 40–51 minutes of work each, against an archive import committing
    about twice a second. It is also rare by construction — only past
    `VECTOR_INDEX_COMPACT_FRAGMENTS` small fragments — so waiting for one
    is affordable where waiting for every refresh was not.
    """
    from ..store import disk_guard, vector_index
    if vector_index.rewriting(collection):
        return False
    short = disk_guard.vectors_short(collection)
    if short:
        disk_guard.signal(con, collection, short)
        return False
    return True


def vector_store_contended(exc: BaseException) -> bool:
    """Is this failure the vector store's optimistic concurrency (another
    writer or a maintenance pass committing first) rather than the
    document's fault? Then it is a DEFERRAL: nothing is written to the
    document and it is retried, exactly as for a busy manifest."""
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(s in text for s in (
        "commit conflict", "commitconflict", "concurrent update",
        "retryable commit", "conflicting transaction", "version conflict"))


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


def _lower_own_priority(offset: int) -> int | None:
    """Put the CALLING thread at the process's base nice + `offset`, never
    lower than that; the new value, or None where the platform does not
    allow it (then it runs unniced).

    A TARGET, not a step. Nice is inherited by the threads a thread starts,
    so a relative step compounds: live 2026-09-20, the fetch started from a
    discovery started from a (lowered) pipeline thread sat at nice 15 —
    below the parse pool, which scheduling.md §10 A1 forbids ("fetching:
    never starve it of CPU"). The base is the main thread's (its tid is the
    pid)."""
    try:
        tid = threading.get_native_id()
        target = min(19, os.getpriority(os.PRIO_PROCESS, os.getpid()) + offset)
        if os.getpriority(os.PRIO_PROCESS, tid) < target:
            os.setpriority(os.PRIO_PROCESS, tid, target)
        return os.getpriority(os.PRIO_PROCESS, tid)
    except (AttributeError, OSError):
        return None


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
    return (not _stop.is_set()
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
    build."""
    from ..hold import annotations_stream, cascade_keeper, claim_index
    _lower_own_priority(INDEX_MAINTAINER_NICE)

    def log(m: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} [node info:annotations] {m}", flush=True)
    root = collections_mod.louise_root() / "collections"
    try:
        annotations_stream.sweep(root, log)
    except Exception as e:   # noqa: BLE001 — a safeguard, never a boot blocker
        log(f"the workspaces of stopped creates were not cleared: {type(e).__name__}: {e}")
    failed: dict[str, str] = {}
    derived: dict[str, Any] = {}
    while not _stop.is_set():
        _claim_index_poke.clear()
        if _maintenance_allowed():
            try:
                cascade_keeper.keep_round(root, stop=_stop.is_set, log=log, failed=derived)
            except Exception as e:   # noqa: BLE001 — the thread outlives a bad pass
                log(f"the annotations cascade's round failed: {type(e).__name__}: {e}")
            try:
                claim_index.maintain(root, stop=_stop.is_set, log=log, failed=failed, isolated=True)
            except Exception as e:   # noqa: BLE001 — the thread outlives a bad pass
                log(f"claim index pass failed: {type(e).__name__}: {e}")
        deadline = time.monotonic() + CLAIM_INDEX_INTERVAL_S
        while not _stop.is_set() and not _claim_index_poke.is_set() and time.monotonic() < deadline:
            _stop.wait(1.0)


#: the pauses this worker's update keeper made, by name ("by" of the pause)
UPDATE_PAUSE_BY = "the update pass (worker)"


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
    _lower_own_priority(INDEX_MAINTAINER_NICE)
    rechecked: dict[str, float] = {}
    while not _stop.is_set():
        try:
            if config.UPDATE_KEEPER:
                _update_beat(rechecked)
        except Exception as e:   # noqa: BLE001 — the thread outlives a bad beat
            print(f"{time.strftime('%H:%M:%S')} [node warn:update] the update keeper's beat failed: "
                  f"{type(e).__name__}: {e}", flush=True)
        _stop.wait(config.UPDATE_BEAT_S)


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
        return _is_frozen(name)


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
    if _acquire_off_event(name).is_set():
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
    from ..hold import lock as lock_mod
    from ..hold import update as update_mod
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
        from ..engines import oom_hold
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
        from ..hold import update as update_mod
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
    from ..hold import lock as lock_mod
    from ..hold import update as update_mod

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
        if _stop.is_set():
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
                    and time.monotonic() < deadline and not _stop.is_set():
                _stop.wait(2.0)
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
            if (_stop.is_set() or not update_mod.window_open()[0]
                    or not update_mod.step_allowed(step, node_state.worker_state())):
                return True
            why_off = _update_switched_off(name)
            if why_off and not switched:
                switched.append(why_off)
                log(f"{name}: {why_off} while its update pass runs: the pass ends at its unit")
            return bool(why_off)
        from ..engines import oom_hold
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


def _fill_content_hashes(con, collection) -> int:
    """09 §9.5's `content_hash` onto the manifest's rows that have none,
    from the current snapshot's records — once per snapshot (the caller's).
    Only `hold records build` wrote the column, so a peer that FETCHED its
    SHARD never had it: NULL on all 79,659 of Perugia's gutenberg rows
    (2026-10-23), and the freshness check, verify-on-use and the embed
    stage's possession lookup each read it. Never overwrites a value: a
    records build writes the column as its shards close, ahead of the
    snapshot that will carry them."""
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
    for s_ in snap.shards:
        pairs = [(h, u) for u, h in possession.part_records(root, collection.name, snap, s_) if h]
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
        should_stop=lambda: (_stop.is_set() or collection.name in node_state.paused_collections()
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
    (invariant 2), so the pass runs once, an unreadable part included."""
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
    from ..hold import collection as col
    from ..share import seeder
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
            if (_stop.is_set() or collection.name in node_state.paused_collections()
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
    from ..ask import facets as ask_facets, traverse as ask_traverse
    from ..hold import collection as col
    from ..share import seeder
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
    try:
        did = _fill_content_hashes(con, collection) or did
    except Exception as e:   # noqa: BLE001 — one fill, not the maintainer
        failed = True
        db.log_event(con, "warn", "ask", f"content hashes: {type(e).__name__}: {e}"[:300])
    try:
        got = ask_traverse.index_edges(con, shard_tree, snap)
        did = did or bool(got["shards"])
    except Exception as e:   # noqa: BLE001 — one index, not the maintainer
        failed = True
        db.log_event(con, "warn", "ask", f"edges: {type(e).__name__}: {e}"[:300])
    try:
        # bounded whatever the collection's size (app/ask/facets.py): the
        # 2026-10-07 pass over pubmed reached 34 GB and the kernel killed the
        # worker; a field too wide to count says so, and stops with the node
        built = ask_facets.build(con, codex, index_dir, snapshot_id=snap.snapshot_id,
                                 stop=_stop.is_set, shard_dir=shard_tree, snapshot=snap,
                                 log=lambda m: db.log_event(con, "warn", "ask", m[:400]))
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
    if not failed and not _stop.is_set():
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
    from ..hold import anchor as anchor_mod
    root = collections_mod.louise_root() / "collections"
    now = time.time()
    try:
        if not anchor_mod.due(root, collection.name, codex, now=now):
            return False
        before = anchor_mod.status(root, collection.name, codex, now=now)["state"]
        st = anchor_mod.refresh(root, collection.name, codex, now=now, stop=_stop,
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
    from ..bundles import verify_on_use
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
    from ..hold import collection as col, equivalence, forgery, trust_file
    from ..share import attest, seeder
    from ..bundles import verify_on_use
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
            from ..store import identity
            from ..bundles import keys as node_keys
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
    _lower_own_priority(INDEX_MAINTAINER_NICE)
    from ..store import at_work
    #: manifest path -> (the holding it was opened in, the connection)
    cons: dict[str, tuple[int, object]] = {}
    while not _stop.wait(INDEX_MAINTAINER_INTERVAL_S):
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


def _drain_remote_archive(con, collection, stop) -> bool:
    """One genesis round for the collection's declared archive: kick the
    fetcher (throttled inside), apply the next shard with work, and — when
    a shard went final — land the next one into the freed cache slot.
    Returns True when a shard was worked (the caller skips its idle sleep
    / its own selection this round). Failures are ledgered inside
    drain_next_shard; anything unexpected is logged, never raised."""
    if not collection.genesis_archive:
        return False
    if not _vector_writes_allowed(collection, con):
        return False            # the index maintainer holds the table, or the disk is short
    if not _license_allows(con, collection, "archive import"):
        return False            # vectors are USE of the corpus they describe
    _acquire_archive(con, collection, "round")
    # AFTER the fetch, before the apply: what a copy in quarantine keeps doing
    # is "the fetch its operator asked for" — it is what makes it testable —
    # and what waits is the import (03 §3.6)
    if not _quarantine_allows(con, collection, "archive import"):
        return False
    # THE MODE IS ONE OF A PASS'S STOPS (operator, 2026-09-19: "pause: nothing
    # is running"). A pass asks its stop at every row and was only ever given
    # SIGTERM or its collection's removal, so one in flight when the node was
    # paused ran on to the end of its budget — up to 300 s. It ends at its
    # next row now: what is flushed is committed, the rest is partial and
    # resumes, exactly as under SIGTERM.
    stop = _AnyStop(stop, _parse_held) if stop is not None else _AnyStop(_parse_held)
    try:
        result = bundle_genesis.drain_next_shard(
            con, collection, stop=stop, eager=not _ingest_pending(con, collection))
    except Exception as e:   # noqa: BLE001 — an archive must never crash the worker
        db.log_event(con, "error", "genesis",
                     f"unexpected genesis failure: {type(e).__name__}: {e}"[:400])
        return False
    if result is None:
        return False
    if result.get("state") == "final":
        _acquire_archive(con, collection, "shard final", force=True)
    return True


def _finish_completed_acquires(cons, all_collections, last_discover,
                                pipeline: bool = False) -> None:
    """Turn finished background fetches into discovery scans: on the
    collection's pipeline thread when one exists, otherwise inline on the
    main thread (which owns the per-collection cons)."""
    with _acquire_lock:
        done = dict(_acquire_done)
        _acquire_done.clear()
        paused_off = set(_paused_aborts)
    # A fetch the PAUSE stopped is not a finished fetch. Its post-fetch
    # rescan would be `acquire=False` — and `_request_discovery` is
    # first-reason-wins, so no later acquire=True could replace it — and it
    # would stamp the discovery clock. The fetch would then not come back for
    # DISCOVER_INTERVAL_MIN. Left to `_rearm_paused_aborts` instead, whose
    # acquire=True discovery picks up what landed AND restarts the fetch.
    for name in paused_off:
        done.pop(name, None)
    if pipeline:
        # Filtered on the live set, exactly as the non-pipeline branch below
        # already does. A fetch that finished AFTER its collection was
        # retired re-armed a discovery request for a dead name; the retired
        # collection's pipeline thread is still polling until
        # `_sync_pipeline_threads` runs later in the round, so the request
        # could be taken and a scan started against a collection just taken
        # out of service.
        live = {c.name for c in all_collections}
        for name, fetched in done.items():
            if fetched and name in live:   # nothing landed → nothing to rescan
                _request_discovery(name, "background fetch finished",
                                    acquire=False)
        return
    for collection in all_collections:
        if done.get(collection.name) and collection.name in cons:
            # invariant 9, "not discovered": the fetch that raised this flag
            # passed the gate when it STARTED; the terms can change before
            # it ends (audit, 2026-09-13)
            if not _license_allows(cons[collection.name], collection, "corpus scan"):
                continue
            if _parse_held.is_set():
                # download/seeding only: what landed is scanned when
                # everything runs again (app/store/node_state.py: MODE_RUNS)
                _owe_scan(collection.name)
                continue
            if _is_frozen(collection.name):
                # frozen under the fetch: what it landed is the unfreeze's to
                # scan (`_catch_up_unfrozen`), never read into the version held
                continue
            db.log_event(cons[collection.name], "info", "discover",
                         "background fetch finished — scanning")
            stats = discovery.sync_collection(cons[collection.name], collection, stop=_stop)
            if stats.get("added") or stats.get("changed"):
                db.log_event(cons[collection.name], "info", "discover",
                             f"picked up {stats.get('added', 0)} new, "
                             f"{stats.get('changed', 0)} changed books")
            last_discover[collection.name] = time.time()


#: how soon a claim that could not be read (the manifest busy) is read again
CLAIM_READ_AGAIN_S = 30.0
CLAIM_FREE_REASON = "the claim that refused it is no longer held"
#: name -> why a retry was armed where it is not a refusal (`_claim_retries`). Guarded by `_acquire_lock`.
_retry_reason: dict[str, str] = {}


def _busy_error(e: BaseException) -> bool:
    """Is this sqlite3 error a BUSY or LOCKED manifest (a deferral), not one
    that refuses the write (read-only, full, I/O, schema)?"""
    code = getattr(e, "sqlite_errorcode", None)
    if code is not None:
        return code & 0xFF in (5, 6)          # SQLITE_BUSY, SQLITE_LOCKED (and their extended codes)
    text = str(e).lower()
    return "locked" in text or "busy" in text
ACQUIRE_ON_REASON = "acquisition turned on again"


def _retry_refused_fetches(due: list[str], all_collections, cons, known) -> None:
    """The fetches another writer's claim refused, their time come: the claim
    read first (one control row) — still held, put off to its next staleness;
    unread, put off CLAIM_READ_AGAIN_S; free, THE FETCH ITSELF is asked
    (`_acquire`, whose gates — acquisition off, frozen, paused — make the
    others free), never a discovery: a discovery request queues behind the
    scan already running and then walks the whole corpus again (the read of
    2026-11-26: EUR-Lex5.next's 18 minutes). A collection not run this round
    waits for it (`_paused_waiting`); one no longer held is dropped."""
    live = {c.name: c for c in all_collections}
    held = {c.name for c in (known or ())}
    for n in due:
        try:
            busy = (acquire_claim.busy_for(cons[n])
                    if cons is not None and n in cons else None)
        except Exception:   # noqa: BLE001 — the manifest busy: read again soon
            with _acquire_lock:
                if n in _claim_retries:
                    _claim_retries[n] = time.time() + CLAIM_READ_AGAIN_S
            continue
        with _acquire_lock:
            if n not in _claim_retries:
                continue
            if busy is not None:
                _claim_retries[n] = time.time() + busy
                continue
            t = _acquire_threads.get(n)
            if t is not None and t.is_alive():
                # THE REFUSED THREAD STILL ENDING (its log write may wait out the
                # busy timeout): `_acquire` would return silently beside it and
                # the retry would be gone — D6 again (the third read, run)
                _claim_retries[n] = time.time() + CLAIM_READ_AGAIN_S
                continue
            del _claim_retries[n]
            if n not in live:
                if n in held:
                    _paused_waiting.add(n)
                    _rearm_reason[n] = CLAIM_FREE_REASON
                continue
        with _acquire_lock:
            why = _retry_reason.pop(n, CLAIM_FREE_REASON)
        # OFF THE MAIN LOOP: `_acquire` writes its line on the manifest it is
        # given, and a busy one (the reason a retry may be armed) held the main
        # loop the busy timeout, 60 s (the fifth read, run). A thread of its
        # own, with a connection of its own
        threading.Thread(target=_acquire_retried, args=(live[n], why), name=f"acquire-retry-{n}",
                         daemon=True).start()


def _acquire_retried(collection, why: str) -> None:
    """`_acquire` for a retried fetch, on its own connection. A fetch that
    cannot be started is asked again in CLAIM_READ_AGAIN_S."""
    from ..store import at_work
    # A UNIT INTO A COLLECTION THE NODE RUNS (app/store/at_work.py `unit`): this
    # thread was started by a round that ran the collection, and connected —
    # and started its fetch — whatever had happened since: a pause, a forget
    # (the connection made its folder again), a command holding its lock
    with at_work.unit(collection.name, "a fetch asked again") as mine:
        if not mine:
            # let go since: asked again by a round, which keeps the retry for a
            # collection that waits and drops it for one no longer held
            with _acquire_lock:
                _claim_retries[collection.name] = time.time() + CLAIM_READ_AGAIN_S
                _retry_reason[collection.name] = why
            return
        con = None
        try:
            con = db.connect(collection)
            _acquire(con, collection, why)
        except Exception as e:   # noqa: BLE001 — one collection's fetch, not the worker
            with _acquire_lock:
                _claim_retries[collection.name] = time.time() + CLAIM_READ_AGAIN_S
                _retry_reason[collection.name] = why
            if con is not None:
                try:
                    db.log_event(con, "warn", "acquire",
                                 f"{why}: the fetch could not be started, asked again in "
                                 f"{CLAIM_READ_AGAIN_S:.0f} s: {type(e).__name__}: {e}"[:400])
                except Exception:   # noqa: BLE001
                    pass
        finally:
            if con is not None:
                con.close()


#: "ASK THE ORIGIN AGAIN" (app/rage/ask_again.py; operator, 2026-12-10): the
#: collections whose re-check was asked while their fetch was running, asked
#: once it ends. Guarded by `_acquire_lock`.
_ask_again_owed: set[str] = set()
#: the threads `_ask_again` started, by collection: one still starting its
#: fetch counts as running (review of 44a0ec9c, 4: a second press while the
#: first thread had not yet registered its fetch started a second thread)
_ask_again_threads: dict[str, threading.Thread] = {}
ASK_AGAIN_REASON = "the origin asked again for what it held back"


def _ask_again(active, node_con=None) -> list[str]:
    """ASK THE ORIGIN AGAIN: a collection whose re-check was asked (the
    Library's Options, `hold collection ask-again`) has its fetch started now,
    off the main loop as a retry's is: the pass reads the request from the
    collection's manifest (app/acquire/engine.py). One whose fetch is running
    waits for it to end (that pass read its plan before the request). One the
    node does not run now (paused, locked) keeps the request in its manifest,
    for its next pass. The names started, sorted; O(1) on a round with none."""
    asked = node_state.take_ask_again(node_con)
    with _acquire_lock:
        if not asked and not _ask_again_owed:
            return []
        _ask_again_owed.update(asked)
        live = {c.name: c for c in active}
        _ask_again_owed.intersection_update(live)    # not run now: its manifest keeps the request
        due = sorted(n for n in _ask_again_owed
                     if not any((t := threads.get(n)) is not None and t.is_alive()
                                for threads in (_acquire_threads, _ask_again_threads)))
        _ask_again_owed.difference_update(due)
        for n in due:
            # registered and started under the lock, as `_acquire`'s own are
            t = threading.Thread(target=_ask_again_fetch, args=(live[n],), name=f"acquire-again-{n}",
                                 daemon=True)
            _ask_again_threads[n] = t
            t.start()
    return due


def _ask_again_fetch(collection) -> None:
    """The fetch `_ask_again` asked, on its own connection, where the request
    is still owed: a pass that started meanwhile and took it leaves nothing
    to start one more listing for."""
    from ..store import at_work
    from ..rage import ask_again
    with at_work.unit(collection.name, "the origin asked again") as mine:
        if not mine:
            return      # let go since the round that started this: its manifest keeps the request
        try:
            con = db.connect(collection)
        except Exception:   # noqa: BLE001 — its manifest keeps the request: the next pass takes it
            return
        try:
            if ask_again.pending(con) is None:
                return
        except Exception:   # noqa: BLE001 — asked: the pass reads it again
            pass
        finally:
            con.close()
    _acquire_retried(collection, ASK_AGAIN_REASON)


def _runs_again(name: str) -> None:
    """The node holds `name` again (`_hold_locks`): a re-arm that waited for
    it is pending now — O(1), so a round with one waiting walks no list."""
    with _acquire_lock:
        if name in _paused_waiting:
            _paused_waiting.discard(name)
            if _rearm_reason.get(name) == CLAIM_FREE_REASON:
                # a free claim's retry: the FETCH again, due now, never a discovery
                _rearm_reason.pop(name, None)
                _claim_retries[name] = time.time()
            else:
                _paused_aborts.add(name)


def _rearm_paused_aborts(all_collections, last_discover, pipeline: bool,
                         cons=None, known=None) -> list[str]:
    """Restart the corpus fetches the node's pause stopped or refused.
    Returns the names re-armed.

    Called on EVERY round the node is not paused, not only on the
    transition: a fetch can finish unwinding after the resume and land its
    name here a round late, and a transition-only hook would miss it for
    good.

    A NAME WHOSE OLD FETCH THREAD IS STILL ALIVE STAYS PENDING for the next
    round. Re-arming it now would reach `_acquire`, which refuses to start
    a second fetch beside a live one and returns silently — the race the
    second review reproduced, which lost the restart entirely.

    Only collections still live are re-armed — one retired during the pause
    is dropped here, not kept forever. A stale queued request is taken first
    because discovery requests are first-reason-wins: an `acquire=False`
    left in the queue would silently beat the `acquire=True` this needs.

    Without pipeline threads there are no requests, so this runs `_discover`
    itself. The first version only cleared the interval stamp and left the
    interval check to do it — and with DISCOVER_INTERVAL_MIN=0 ("startup
    only") that check never runs, so the fetch was lost until a restart.

    `known`: every collection the node holds. One of them not run this round
    (`all_collections` is the round's: one paused on its own, or another
    writer's lock) WAITS for it (`_paused_waiting`, back by `_runs_again`
    when the node holds it again), not dropped as retired — its fetch was
    lost so (2026-11-26).

    A FETCH ANOTHER WRITER'S CLAIM REFUSED (`_claim_retries`) is asked again
    when the claim it met is no longer held — read first, one control row:
    while its holder renews it, it is put off to the claim's next staleness
    and nothing is asked (the read of 2026-11-26: re-armed blindly, a holder
    renewing every 60 s cost a full discovery every five minutes, longer than
    EUR-Lex5.next's 18-minute walk) — and then the fetch itself
    (`_retry_refused_fetches`).
    """
    due: list[str] = []
    with _acquire_lock:
        if _claim_retries:
            now = time.time()
            due = [n for n, at in _claim_retries.items() if at <= now]
    if due:
        _retry_refused_fetches(due, all_collections, cons, known)
    with _acquire_lock:
        if not _paused_aborts:
            # THE IDLE ROUND COSTS NOTHING. This runs every round the node
            # is not paused and almost always has nothing to do; it must not
            # walk the collection list to find that out (CLAUDE.md: a
            # per-round cost scales with the work available, never with the
            # size of a list). Third review, 2026-09-13.
            return []
        pending = set(_paused_aborts)
        live = {c.name: c for c in all_collections}
        held = {c.name for c in (known or ())}
        still_running = set()
        for name in pending:
            thread = _acquire_threads.get(name)
            if thread is not None and thread.is_alive():
                still_running.add(name)
        _paused_aborts.clear()
        _paused_aborts.update(still_running)
        not_run = pending - still_running - live.keys()
        _paused_waiting.update(not_run & held)
        for name in not_run - held:
            _rearm_reason.pop(name, None)            # retired: dropped
        rearmed = sorted((pending - still_running) & live.keys())
        reasons = {name: _rearm_reason.pop(name, "resume after pause") for name in rearmed}
        # Forget "done" for what this re-arms, under the SAME lock. Third
        # review, 2026-09-13: `_finish_completed_acquires` and this function
        # read the mark at different moments of one round, so a fetch whose
        # `finally` landed between them was re-armed here AND left
        # `_acquire_done` set — and the next round's `_finish` treated it as
        # a normal completion: an acquire=False rescan in pipeline mode, a
        # second inline full scan otherwise (1,083 s at wikivec scale).
        # Nothing was lost — the acquire=True request queued first wins —
        # but the work was paid twice. The discovery armed here scans
        # whatever the stopped fetch landed, so the flag has nothing left to
        # ask for.
        for name in rearmed:
            _acquire_done.pop(name, None)
    failed: list[str] = []
    for name in rearmed:
        _take_discovery_request(name)
        # EACH NAME ON ITS OWN. Third review, 2026-09-13, reproduced: every
        # pending name was cleared above, then `_discover` ran for each with
        # no guard — so one scan raising (a corpus-mount OSError, a non-lock
        # sqlite error, a busy `apply_scope`) left this function and aborted
        # the round, and every name after it was already cleared, never
        # discovered, its stamp still fresh: back in 360 minutes, or never
        # with DISCOVER_INTERVAL_MIN=0. A regression against the version
        # before, which only popped stamps and so retried by itself. A name
        # that fails is kept for the next round instead.
        why = reasons[name]
        try:
            if pipeline:
                _request_discovery(name, why, acquire=True)
                last_discover[name] = time.time()
            elif cons is not None and name in cons:
                _discover(cons[name], live[name], why)
                last_discover[name] = time.time()
            else:
                last_discover.pop(name, None)
        except Exception as e:   # noqa: BLE001 — one collection's scan, not the round
            failed.append(name)
            try:
                db.log_event(cons[name], "warn", "acquire",
                             f"{why}: discovery failed, retrying next "
                             f"round: {type(e).__name__}: {e}"[:400])
            except Exception:   # noqa: BLE001 — the log is a courtesy
                pass
    if failed:
        with _acquire_lock:
            _paused_aborts.update(failed)
            for name in failed:
                if reasons[name] != "resume after pause":
                    _rearm_reason.setdefault(name, reasons[name])
    return [n for n in rearmed if n not in failed]

def _drain_bundle_inbox(con, collection) -> int:
    """Import any bundles waiting in this collection's inbox.

    This is the alternative implementation of the embed stage
    (architecture-v2.md §5): a document covered by an accepted bundle reaches
    embed_done=1 without the embed stage ever computing a vector for it.

    Outcomes move the directory so the inbox drains:
      accepted / rejected -> processed, moved aside with the verdict recorded
      retryable           -> LEFT IN PLACE (the embed endpoint being down says
                             nothing about the bundle, so it is retried next
                             round rather than discarded)

    A bundle never crashes the worker: import_bundle catches its own errors and
    returns a summary, and anything unexpected is caught here.
    """
    inbox = bundle_importer.inbox_dir(collection)
    if not inbox.is_dir():
        return 0
    # INVARIANT 9, "not imported": a bundle is vectors OF the corpus, use
    # like any other. Every other way data arrives asked the gate; this one
    # did not, and a bundle landed in an unacknowledged collection
    # (verification pass, 2026-09-13, reproduced). Left in the inbox, so it
    # imports once the terms are acknowledged.
    if not _license_allows(con, collection, "bundle import"):
        return 0
    if not _quarantine_allows(con, collection, "bundle import"):
        return 0
    processed = 0
    for entry in sorted(inbox.iterdir()):
        if _stop.is_set():
            break
        if not entry.is_dir():
            continue
        try:
            result = bundle_importer.import_bundle(con, collection, entry, stop=_stop)
        except Exception as e:   # noqa: BLE001 - defense in depth; must never escape
            db.log_event(con, "error", "bundle",
                         f"unexpected import failure for {entry.name}: "
                         f"{type(e).__name__}: {e}"[:400])
            continue
        if result.get("retryable"):
            db.log_event(con, "warn", "bundle",
                         f"{entry.name}: {result['error']} — will retry")
            continue
        destination = "done" if result.get("ok") else "rejected"
        if result.get("ok"):
            db.log_event(con, "info", "bundle",
                         f"{entry.name}: imported {result.get('chunks', 0)} chunks "
                         f"across {result.get('uids', 0)} document(s)")
        else:
            db.log_event(con, "warn", "bundle",
                         f"{entry.name}: rejected — {result['error']}"[:400])
        try:
            target = inbox.parent / destination
            target.mkdir(parents=True, exist_ok=True)
            entry.rename(target / entry.name)
        except OSError:
            pass   # leaving it in place is safe: re-import is a ledger no-op
        processed += 1
    return processed


def _scan_only(con, collection, reason: str, stop=None) -> None:
    """Scan WITHOUT starting a fetch — see _request_discovery(acquire=False)."""
    # The same gate `_discover` has. This path had none, and it is reachable
    # for any collection whose discovery request carried acquire=False — so
    # a yellow source with no acknowledgement was scanned and indexed
    # through it while the acquiring path correctly refused. Invariant 9
    # binds the USE, not the route that reached it.
    if not _license_allows(con, collection, "corpus scan"):
        return
    pass_only = reason == PASS_ONLY
    # A SCAN IS PARSING, and "download/seeding only" parses nothing
    # (operator, 2026-09-19; app/store/node_state.py: MODE_RUNS). It is owed, not
    # dropped: what landed meanwhile is scanned when everything runs again.
    # The pass alone lands nothing and owes nothing: the stages that wait
    # for it ask again when they run again.
    if _parse_held.is_set():
        if not pass_only:
            _owe_scan(collection.name)
        return
    frozen = _frozen_event(collection.name)
    if pass_only:
        # THE PASS ALONE (`PASS_ONLY`): no corpus walk — the origin's folder
        # has nothing to say about which slices the node holds
        db.log_event(con, "info", "discover",
                     "slice scope: the pass alone, over the manifest — no corpus scan is needed for it")
        held = _AnyStop(stop, _parse_held) if stop is not None else _AnyStop(_parse_held)
        stats: dict = {}
    elif _is_frozen(collection.name):
        # FROZEN (07 §7.3 `node freeze`): the origin is not enumerated, so no
        # document is re-opened because its file changed on disk and none is
        # added — a corpus mounted from elsewhere changes without a fetch. The
        # scan waits WHOLE: its cursor moves past what it reads, and a scan
        # that read a change and left the row alone would lose it for the
        # unfreeze (docs/notes/collection-freeze.md §1). The slice scope and
        # the embed selection below run over the manifest as it is, under
        # the stop without the freeze
        _say_frozen(con, collection, "scan")
        held = _AnyStop(stop, _parse_held) if stop is not None else _AnyStop(_parse_held)
        stats = {}
    else:
        # a freeze set under a running scan ends it at its next batch, its
        # cursor committed that far: the rest is the unfreeze's
        held = _AnyStop(stop, _parse_held, frozen) if stop is not None else _AnyStop(_parse_held, frozen)
        db.log_event(con, "info", "discover", f"corpus scan ({reason})")
        stats = discovery.sync_collection(con, collection, stop=held)
        if stats.get("again") and held.fired is None:
            # A WALK THAT ENDED SHORT ON ITS OWN (DiscoverState.again: wikidata's
            # pack pass out of room in its bound, or its pool failed) is asked
            # again at the next round. Left to the interval, the rest waited
            # DISCOVER_INTERVAL_MIN: stopped at 17:26:28Z on 2026-12-03, next
            # asked ~23:10Z. Each such pass first waits its own bound (600 s
            # for room) or turns serial, so the ask does not spin
            _owe_scan(collection.name, f"asked again: {stats['again']}"[:200])
    if not held.is_set():
        # WHAT THE NODE HOLDS IS WHAT IT PROCESSES (app/engines/slice_scope.py): a
        # collection whose one origin holds every slice is narrowed to the
        # slices its file names, before its stages select anything
        out = slice_scope.apply(con, collection, stop=held,
                                log=lambda m, _con=con: db.log_event(_con, "info", "discover", m))
        if out.get("deferred"):
            db.log_event(con, "info", "discover", f"slice scope waits: {out['deferred'][:400]}")
        # WHICH DOCUMENTS THE ENCODER SPENDS ON (app/engines/embed_select.py; operator,
        # 2026-11-02: wikipedia's "smart" choice, its default), after the
        # slices: computed for what the scan just made the manifest
        if not held.is_set():
            out = embed_select.apply(con, collection, stop=held,
                                     log=lambda m, _con=con: db.log_event(_con, "info", "discover", m))
            if out.get("deferred"):
                db.log_event(con, "info", "discover", f"embed selection waits: {out['deferred'][:400]}")
    if held.fired is frozen:
        db.log_event(con, "info", "discover",
                     "corpus scan stopped: the collection is frozen; it goes on from here when unfrozen")
    if held.fired is _parse_held:
        # the mode changed under a running scan: it ended at its next ref,
        # its progress committed and its cursor that far — and the rest is owed
        _owe_scan(collection.name)
        db.log_event(con, "info", "discover",
                     "corpus scan stopped: the node's mode runs no parsing now; "
                     "it goes on from here when everything runs again")
    if (held.fired is stop and isinstance(stop, _AnyStop) and stop.fired is not None
            and stop.fired is not _stop and not _stop.is_set()):
        # THE COLLECTION'S OWN STOP cut it short — `node pause <collection>`
        # (07 §7.3) retires its threads at their unit: the scan is owed to its
        # RESUME. Nothing asked for it before (2026-11-25): the log said
        # "resumes next scan", and the next scan was the interval's, hours
        # away. A stopping node owes nothing: the next start scans.
        _owe_scan(collection.name, OWED_BY_PAUSE)
        db.log_event(con, "info", "discover",
                     "corpus scan stopped: the collection is paused; it is asked for "
                     "again when the collection is resumed")
    if stats.get("added") or stats.get("changed"):
        db.log_event(con, "info", "discover",
                     f"picked up {stats.get('added', 0)} new, "
                     f"{stats.get('changed', 0)} changed books")


_license_nagged: dict[str, float] = {}
#: last "collection is not served" reason per collection, so a broken TOML
#: is reported once and not every five seconds — see _sync_collections
_bad_toml_nagged: dict[str, str] = {}

#: last "no profile declared" warning per collection — see _acquire
_profile_nagged: dict[str, float] = {}

#: (collection, what) -> when it was last said: a waiting thread says why
#: once an hour, not every idle beat
_said: dict[tuple[str, str], float] = {}


#: how often a stage that waits says what it waits for
WAIT_SAID_EVERY_S = 300.0


def _wait_for_slice_scope(con, collection) -> bool:
    """THE STAGES WAIT BEHIND THE SLICE SCOPE, AND SAY SO (2026-11-25:
    EUR-Lex5.next stood with "0 units in 7 turns", one line said an hour
    before, and no scan coming). Every WAIT_SAID_EVERY_S: where the pass is
    (row N of M), and what brings it up to date — a scan running or asked
    for, which runs the pass at its end, or THE PASS ALONE, asked for now
    (`PASS_ONLY`: since 2026-11-25 a wait with no scan running and none
    queued asks for the pass by itself, not for a corpus scan). Every wait
    has its request. Returns whether the pass was asked for."""
    name = collection.name
    # ONCE A PERIOD, the line and the request together: this runs at every
    # idle pass of the thread, and a scan that cannot run now (the licence,
    # the mode) must not be started again every few seconds. Between two
    # periods the wait costs one dictionary lookup.
    if time.time() - _said.get((name, "slice-scope"), 0.0) <= WAIT_SAID_EVERY_S:
        return False
    running = scan_running(name)
    with _discover_req_lock:
        queued = _discover_requests.get(name)
    asked = False
    if not running and queued is None:
        # THE PASS ALONE (`PASS_ONLY`): it reads the manifest, so nothing
        # waits for a corpus scan that has nothing to find
        _request_discovery(name, PASS_ONLY, acquire=False)
        asked = True
    where = slice_scope.waits(con, collection)
    _say_once(con, name, "slice-scope",
              f"waiting for the slice scope: {where} — "
              + ("a scan is running, and brings it up to date at its end" if running else
                 "its pass alone is asked for" if queued is not None and queued[0] == PASS_ONLY else
                 "a scan is asked for, and brings it up to date at its end" if queued is not None else
                 "no scan was running or asked for: its pass ALONE is asked for now, over the manifest "
                 "(no corpus scan is needed for it)")
              + "; nothing is parsed, indexed or embedded until then (app/engines/slice_scope.py)",
              every_s=WAIT_SAID_EVERY_S)
    return asked


def _say_once(con, name: str, what: str, message: str, every_s: float = 3600.0) -> None:
    now = time.time()
    if now - _said.get((name, what), 0.0) > every_s:
        _said[(name, what)] = now
        db.log_event(con, "info", "worker", message)


#: the collection's manifest PATH -> (when it was last said, what was said).
#: Keyed on the path, never the name (CLAUDE.md): two collections can share a
#: name across roots, and one's silence must not swallow the other's reason.
_quarantine_nagged: dict[str, tuple[float, str]] = {}


def _quarantine_allows(con, collection, use: str) -> bool:
    """03 §3.6: for a copy in quarantine nothing is embedded, contributed,
    imported or certified — what goes on is what makes it testable: its
    fetch, its tests, its gate. ONE derivation (`app/hold/copy_state.py`), the
    same the search and `hold collection show` read.

    WHILE THE NODE ONLY REPORTS (`platform.toml`: `[node] quarantine`, the
    first of step 14's two deploys) this allows everything and says what it
    WOULD withhold, so the operator sees the day enforcement would bite
    before it does. Logged when the state changes, and hourly. Never raises:
    a state that cannot be derived is reported and withholds nothing here —
    the licence gate has already failed closed on its own."""
    from ..hold import copy_state
    try:
        state = copy_state.of(collection)
    except Exception as e:   # noqa: BLE001
        state, why = None, f"its state cannot be derived ({type(e).__name__}: {e})"
    else:
        if state.in_use:
            _quarantine_nagged.pop(str(collection.manifest_path), None)
            return True
        why = f"{state.state}: " + "; ".join(state.reasons)
    enforcing = copy_state.enforced()
    now = time.time()
    place = str(collection.manifest_path)
    last = _quarantine_nagged.get(place)
    if last is None or last[1] != why or now - last[0] > 3600:
        _quarantine_nagged[place] = (now, why)
        db.log_event(con, "warn", "control",
                     (f"{use} withheld — {why}" if enforcing else
                      f"REPORT ONLY, nothing is withheld — this copy is not in use yet "
                      f"and {use} would wait — {why}")[:900])
    return not enforcing


def _embedding_allowed(con, collection) -> bool:
    """THE GATE FIRST, QUARANTINE SECOND. The gate is one of the tests that
    clear a quarantine (03 §3.6, condition 3), so it must run for a copy
    that is in one; asking in the other order would leave an untested run
    untested for ever."""
    if _integrity_halts(con, collection):
        return _idle("an integrity check halts it")
    if _endpoint_pause_holds(con, collection):
        # a wrong endpoint (404, 401, …): asked again on a bound
        return _idle("its endpoint answered wrongly (404, 401, …): asked again on a bound")
    if _endpoint_busy_holds(collection):
        # it timed out answering nobody: asked again on a bound
        return _idle("its endpoint timed out: asked again on a bound")
    if _preload_holds(con, collection):
        # the keeper is still loading after a start: bounded, and said
        return _idle("the keeper is still loading after a start")
    if not backend_gate.embed_allowed(con, collection, stop=_stop.is_set):
        from ..engines import run_check
        return _idle(run_check.why_not() or "its encoder's gate holds it (the gate's own lines say why)")
    return (_quarantine_allows(con, collection, "embedding")
            or _idle("its quarantine holds embedding"))


#: when (monotonic) this worker process started: what "after a start" is
#: measured from (`resident.holds_embedding`)
_BORN = time.monotonic()
#: collection -> when its wait for the preload was last said
_preload_said: dict[str, float] = {}
PRELOAD_SAY_EVERY_S = 300.0


def _preload_holds(con, collection) -> bool:
    """A COLLECTION'S OWN EMBEDDING WAITS FOR THE KEEPER'S PRELOAD AFTER A
    START (app/engines/resident.py `holds_embedding`: gutenberg, 2026-11-25 — its
    first embedding beside thirteen loads met a card with 1.5 GiB free, a
    context failed its canary, and the run was gated again forty minutes
    later). A deferral, never an error; bounded there; said once and then
    every PRELOAD_SAY_EVERY_S, and once more when it ends."""
    why = resident.holds_embedding(_BORN)
    name = collection.name
    now = time.monotonic()
    if why is None:
        if _preload_said.pop(name, None) is not None:
            db.log_event(con, "info", "embed", "embedding goes on: the keeper's preload after the start "
                                               "has ended (or its bound has passed)")
        return False
    if now - _preload_said.get(name, -1e9) >= PRELOAD_SAY_EVERY_S:
        _preload_said[name] = now
        db.log_event(con, "info", "embed",
                     f"embedding waits: {why}. A collection's embedding and its gate do not start beside "
                     f"those loads (a context created on a full card fails its canary); at most "
                     f"{resident.START_HOLD_S / 60:.0f} min after a start (app/engines/resident.py)")
    return True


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


def _settle_wanted(collection) -> bool:
    """Would `_settle_the_run` look at `collection` now (its gate test OPEN,
    or its verdict outdated)? No manifest opened. Never raises."""
    from ..hold import copy_state
    from ..engines import run_check
    try:
        if not run_check.applies(collection):
            return False
        gate = copy_state.of(collection).test("gate")
        return (gate is not None and gate.status == copy_state.OPEN) or run_check.verdict_outdated(collection)
    except Exception:   # noqa: BLE001
        return False


def _settle_the_run(con, collection) -> None:
    """A version-3 copy whose encoder's run is not yet tested is gated AT
    ONCE (03 §3.3), whether or not it has anything to embed: a collection
    that arrived whole from its peers has no embed work to reach the gate
    through, and would wait in quarantine for ever. So is one whose verdict
    is about another run than any process last heard (`run_check.
    verdict_outdated`): a run tested before is RE-CHECKED by itself too. Costs
    a dictionary lookup a round — `embed_allowed` caches its verdict."""
    from ..hold import copy_state
    from ..engines import run_check
    if not run_check.applies(collection):
        return
    try:
        gate = copy_state.of(collection).test("gate")
    except Exception:   # noqa: BLE001
        return
    if (gate is not None and gate.status == copy_state.OPEN) or run_check.verdict_outdated(collection):
        if _endpoint_busy_holds(collection):
            return              # held as busy after a timeout: asked when the hold ends (encoder_timeouts)
        if _preload_holds(con, collection):
            return              # not beside the keeper's loads after a start: the next round
        backend_gate.embed_allowed(con, collection, stop=_stop.is_set)


def _license_allows(con, collection, use: str) -> bool:
    """Invariant 9 / amendment 36, for EVERY way data arrives: a yellow-
    or red-class collection without a valid acknowledgement of its terms
    (the origin's, or the pack's byte-exact copy) is not scanned and its
    archive is not applied. Logged once an hour per collection."""
    from ..engines import licensing
    try:
        if licensing.state_for(collection) != licensing.MISSING:
            return True
        why = (f"license_class={licensing.license_class_for(collection)} needs an "
               f"acknowledgement of the terms")
    except Exception as e:   # noqa: BLE001 — FAIL CLOSED, as search and health do
        # this raised into the round, while search withheld the collection
        # and health called it fine: three answers to one fault
        # (verification pass, 2026-09-13)
        why = f"its license state cannot be judged ({type(e).__name__}: {e})"
    now = time.time()
    if now - _license_nagged.get(collection.name, 0.0) > 3600:
        _license_nagged[collection.name] = now
        db.log_event(con, "warn", "control",
                     f"{use} withheld: {why} — a hand-populated or packed folder "
                     f"is not a bypass (invariant 9)")
    return False


def _discover(con, collection, reason: str, stop=None) -> None:
    """Start what is to be fetched, then scan what is there. The two halves
    answer to different activities of the node's mode (app/store/node_state.py):
    the fetch runs wherever FETCH does, the scan only where PARSE does —
    `_scan_only` holds that gate, so there is one."""
    _acquire(con, collection, reason)
    _acquire_archive(con, collection, reason)
    _scan_only(con, collection, reason, stop=stop)


# Discovery scans, one thread per collection at most, OFF the pipeline
# thread. A scan used to run on the pipeline thread itself, so a collection
# did no rdf, fts or genesis for the scan's whole duration — measured live
# on wikivec: 1,083 s after every restart (the corpus is still being
# enumerated), and restarts are frequent. The scan is the one stage whose
# unit is the corpus; everything else is per document. Now it runs beside
# the pipeline: its writes are short batched transactions
# (discovery.DISCOVER_BATCH_REFS) against the same WAL manifest, which the
# pipeline's busy_timeout and `manifest_contended` deferral already
# tolerate, and it stops at the next ref on SIGTERM or collection removal
# with its progress committed and its cursor advanced exactly that far.
_scan_threads: dict[str, threading.Thread] = {}
_scan_lock = threading.Lock()


class _AnyStop:
    """is_set() when any of the given events is — the scan must stop both
    on SIGTERM and when its collection is removed mid-run, and a DOWNLOAD
    must also stop when the node is paused or seed-only (`_paused`)."""
    def __init__(self, *events: threading.Event) -> None:
        self._events = events
        #: the event that made is_set() return True, once one has — so a
        #: caller can tell WHY its work stopped after the fact. A pause
        #: lifted while the fetch was still unwinding (rsync's 10 s
        #: terminate grace) must still read as "the pause stopped this", or
        #: nothing re-arms it (`_paused_aborts`). Written from several
        #: threads; every writer stores an event that was genuinely set at
        #: the time, so the race is benign.
        self.fired: threading.Event | None = None
        #: for a stop composed from a fetcher's row (`_fetch_stop`): the event
        #: that stands for each switch of the row — so the fetch can tell
        #: WHICH switch fired from the very events its stop polls
        self.of: dict[str, threading.Event] = {}
        #: the switches of the row that say the collection is LEAVING the
        #: node's hands (app/fetch_switches.toml `leaves`: its pause, its
        #: retirement), apart — without the freeze
        self.leaves: "_AnyStop | None" = None

    def is_set(self) -> bool:
        for e in self._events:
            if e.is_set():
                # THE FIRST ONE, kept: a collection's resume clears its pause
                # while the fetch still unwinds, and a later poll read the
                # retirement the pause caused instead — no re-arm (the read of
                # 2026-11-26, run)
                if self.fired is None:
                    self.fired = e
                return True
        return False


def scan_running(name: str) -> bool:
    with _scan_lock:
        t = _scan_threads.get(name)
        return t is not None and t.is_alive()


def _start_scan(collection, reason: str, acquire: bool, gone: threading.Event) -> bool:
    """Start this collection's scan on its own thread, unless one is already
    running (then the caller keeps the request queued). Returns whether a
    thread was started."""
    with _scan_lock:
        current = _scan_threads.get(collection.name)
        if current is not None and current.is_alive():
            return False
        thread = threading.Thread(target=_scan_worker,
                                  args=(collection, reason, acquire, gone),
                                  name=f"scan-{collection.name}", daemon=True)
        _scan_threads[collection.name] = thread
        thread.start()
        return True


def _scan_worker(collection, reason: str, acquire: bool, gone: threading.Event) -> None:
    _background_priority()
    con = db.connect(collection)            # connections are thread-affine
    stop = _AnyStop(_stop, gone)
    try:
        if acquire:
            _discover(con, collection, reason, stop=stop)
        else:
            _scan_only(con, collection, reason, stop=stop)
        _last_discover[collection.name] = time.time()
    except Exception:   # noqa: BLE001 — a scan must never take a thread down silently
        try:
            db.log_event(con, "error", "discover",
                         f"scan failed:\n{traceback.format_exc()[:1200]}")
        except Exception:
            print(traceback.format_exc()[:1200], flush=True)
    finally:
        con.close()
        with _scan_lock:
            if _scan_threads.get(collection.name) is threading.current_thread():
                del _scan_threads[collection.name]

# Errors that mean "the endpoint is not there", never "this document is
# bad". Deliberately narrow: only connection ESTABLISHMENT failures. A read
# timeout is excluded because an oversized document can genuinely cause one,
# and mislabelling that as a deferral would retry it forever.
_ENDPOINT_DOWN_ERRNOS = frozenset(
    {errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH})


#: HTTP answers that mean "not now", never "not this document": a server
#: still loading its weights (llama.cpp answers 503 "Loading model" until
#: they are in — 41 pubmed documents were blocked by it across two app
#: restarts on 2026-09-15), one overloaded (429), or a proxy that lost it
#: (502/504). A 500 is NOT here: it can be the document's own failure.
_ENDPOINT_BUSY_STATUS = frozenset({429, 502, 503, 504})


def _http_status(exc: BaseException | None) -> int | None:
    """The HTTP status behind an exception, however deep: the embed client
    wraps the server's answer in a RuntimeError (`raise … from e`)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code
        exc = exc.__cause__ or exc.__context__
    return None


def manifest_contended(exc: BaseException) -> bool:
    """Is this failure another writer holding the manifest, not the document?

    Same principle as endpoint_unavailable below, and the acquire path has
    always drawn it (see its docstring: "a manifest busy past its timeout is
    logged as a deferral"). The document stages never did, so a lock timeout
    recorded a permanent error and dropped a perfectly good document out of
    the pipeline until a human pressed "clear errors & retry".

    It went unnoticed while every stage held the write lock for microseconds.
    It stopped being unnoticeable when fts began committing a whole batch and
    gutenberg was on embed_mode=all: an embed runs inside _execute_step's
    transaction and can take minutes, busy_timeout is 60s, so the fts batch
    behind it lost the lock and errored documents that had nothing wrong with
    them (observed live: six in the first minutes, still accruing).
    """
    from ..bundles.writer_lock import VectorWriteBusy
    # The vector write lock IS the manifest's lock (`BEGIN IMMEDIATE`),
    # timed out. Its class was recognised nowhere, so on 2026-09-15 it was
    # written as an error onto four pubmed documents at a deploy's restart.
    return isinstance(exc, VectorWriteBusy) or (
        isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower())


def endpoint_unavailable(exc: BaseException) -> bool:
    """Is this failure the encoder's absence rather than the document's fault?

    It matters because of what recording an error DOES: the backfill query
    requires `error IS NULL`, so an errored document drops out of embedding
    even with retries left, and only comes back when a human presses "clear
    errors & retry". Observed live — three documents accumulated across one
    morning of restarts, each one a connection refused against an encoder
    that was simply being restarted, and none of them would ever have
    retried on their own.

    The acquire path already draws this distinction: a manifest busy past
    its timeout is logged as a deferral and retried next round rather than
    counted as a failure, because nothing was wrong with the work.
    """
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    # a connection dropped mid-answer, or an answer that is not HTTP: the
    # endpoint's state (amended 2026-10-09). A bare READ TIMEOUT stays out —
    # an oversized document can genuinely cause one; the embed client's own
    # (`EndpointTimedOut`, a ConnectionError below) is a deferral, and only
    # `encoder_timeouts`' evidence ever puts one on a document.
    if isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError, httpx.PoolTimeout)):
        return True
    # the embed client's own verdict on an HTTP answer (embeddings.py):
    # EndpointBusy and EndpointMisconfigured are ConnectionErrors, below
    if isinstance(exc, ConnectionError):      # ConnectionRefusedError et al
        return True
    if _http_status(exc) in _ENDPOINT_BUSY_STATUS:
        return True
    return isinstance(exc, OSError) and exc.errno in _ENDPOINT_DOWN_ERRNOS


def endpoint_misconfigured(exc: BaseException | None) -> embeddings.EndpointMisconfigured | None:
    """The embed client's "this endpoint is the wrong one, or refuses us"
    (404, 405, 401, 403, …) however deep it is wrapped; None otherwise. A
    deferral like any other — and one that waiting does not heal, so the
    collection's embedding PAUSES with it as the reason (`_pause_embedding`)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, embeddings.EndpointMisconfigured):
            return exc
        exc = exc.__cause__ or exc.__context__
    return None


#: How often a collection paused for a wrong endpoint asks it again: one
#: attempt with real work, then paused again if it still refuses. Bounded,
#: never a hot loop; a change to the collection's [encoder] retries at once.
ENDPOINT_RETRY_S = 300.0
#: collection place (its manifest's path, never its name) ->
#: (the recipe the pause is about, the reason, the next attempt at)
_endpoint_paused: dict[str, tuple[object, str, float]] = {}
_endpoint_paused_lock = threading.Lock()
#: who wrote the embed_gate state: only a pause of ours is lifted by us
_ENDPOINT_BY = "endpoint"


def _recipe_or_none(collection):
    try:
        return collections_mod.recipe_for(collection)
    except Exception:   # noqa: BLE001 — no recipe: nothing to compare
        return None


def _set_gate_state(con, allowed: bool, reason: str, *, only_ours: bool = False) -> None:
    """The surface the backend gate and the run check write their pauses to
    (`backend_gate.GATE_STATE_KEY`): the Library card and `hold collection
    show` read it. Never breaks the caller."""
    try:
        if only_ours:
            current = backend_gate.gate_state(con) or {}
            if current.get("by") != _ENDPOINT_BY:
                return
        db.set_control(con, backend_gate.GATE_STATE_KEY, json.dumps(
            {"allowed": allowed, "reason": reason[:400], "ts": int(time.time()),
             "by": _ENDPOINT_BY}))
    except Exception:   # noqa: BLE001 — a status write must never break the stage
        pass


def _pause_embedding(con, collection, exc: BaseException) -> None:
    """The endpoint refused as a wrong one would: embedding for this
    collection pauses, with the reason in its log and on the gate's surface,
    until its [encoder] changes or the endpoint answers again. No document
    is touched. Logged on a change of reason only, so a retry every
    ENDPOINT_RETRY_S that meets the same refusal says nothing new."""
    reason = str(endpoint_misconfigured(exc) or exc)[:400]
    place = str(collection.manifest_path)
    with _endpoint_paused_lock:
        before = _endpoint_paused.get(place)
        _endpoint_paused[place] = (_recipe_or_none(collection), reason,
                                   time.time() + ENDPOINT_RETRY_S)
    if before is None or before[1] != reason:
        db.log_event(con, "error", "embed",
                     (f"[{collection.name}] embedding PAUSED: {reason} — asked again "
                      f"every {int(ENDPOINT_RETRY_S)} s, and at once when the "
                      f"collection's [encoder] changes")[:900])
        _set_gate_state(con, False, reason)


def _endpoint_answered(con, collection) -> None:
    """An embed succeeded: a pause for a wrong endpoint, if any, is over."""
    place = str(collection.manifest_path)
    if place not in _endpoint_paused:          # the common case: one lookup
        return
    with _endpoint_paused_lock:
        if _endpoint_paused.pop(place, None) is None:
            return
    db.log_event(con, "info", "embed",
                 f"[{collection.name}] embedding enabled: the endpoint answers again")
    _set_gate_state(con, True, "the endpoint answers again", only_ours=True)


def _endpoint_pause_holds(con, collection) -> bool:
    """Is this collection's embedding paused for a wrong endpoint? A change
    to its [encoder] lifts the pause at once (and has the gate look at the
    new endpoint afresh); otherwise one attempt is let through every
    ENDPOINT_RETRY_S, and a refusal pauses it again."""
    place = str(collection.manifest_path)
    entry = _endpoint_paused.get(place)
    if entry is None:
        return False
    recipe, _, retry_at = entry
    now_recipe = _recipe_or_none(collection)
    if now_recipe != recipe:
        with _endpoint_paused_lock:
            _endpoint_paused.pop(place, None)
        from ..engines import run_check
        run_check.forget(collection)
        backend_gate._cache.pop(collection.name, None)
        db.log_event(con, "info", "embed",
                     f"[{collection.name}] embedding enabled: the collection's [encoder] "
                     f"changed; the endpoint is asked again")
        _set_gate_state(con, True, "the collection's [encoder] changed", only_ours=True)
        return False
    now = time.time()
    if now < retry_at:
        return True
    with _endpoint_paused_lock:
        _endpoint_paused[place] = (recipe, entry[1], now + ENDPOINT_RETRY_S)
    return False        # one attempt; `_pause_embedding` again if it refuses


def endpoint_timed_out(exc: BaseException | None) -> embeddings.EndpointTimedOut | None:
    """The embed client's "the encoder took the request and did not answer
    in time" however deep it is wrapped; None otherwise. A deferral (it is
    an EndpointBusy) — and the one failure that COULD be a document's own,
    so it is put on a document only by `encoder_timeouts`' evidence: the
    same document timing out again and again while the endpoint answers
    others. A bare httpx.ReadTimeout from elsewhere is not this."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, embeddings.EndpointTimedOut):
            return exc
        exc = exc.__cause__ or exc.__context__
    return None


def _timeout_blame(exc: BaseException, n: int) -> str:
    """The error put on a document that kept timing out alone."""
    return (f"EndpointTimedOut: timed out {n} times while the endpoint answered "
            f"other documents in between — this document's own: {exc}")[:400]


def _hold_busy(con, collection, endpoint, exc: BaseException) -> None:
    """The encoder timed out and answered no document: hold it as busy —
    nothing sent to it for `encoder_timeouts.hold`'s bound, doubling while it
    stays silent, released by its first answer. No document is touched."""
    seconds = encoder_timeouts.hold(endpoint)
    db.log_event(con, "warn", "embed",
                 (f"[{collection.name}] the encoder timed out and answered no "
                  f"document ({exc}); held as busy for {int(seconds)} s — no "
                  f"document is blamed for a hung endpoint")[:900])


def _endpoint_busy_holds(collection) -> bool:
    """Is this collection's encoder held as busy after a timeout?"""
    if not encoder_timeouts.any_held():
        return False                            # the common case: no lookup
    return encoder_timeouts.held(
        encoder_timeouts.endpoint_of(_recipe_or_none(collection))) > 0


#: (collection, stage) -> when its platform-missing deferral was last said
_platform_said: dict[tuple[str, str], float] = {}
PLATFORM_SAY_EVERY_S = 600.0


def platform_missing(exc: BaseException) -> bool:
    """Is a file or package the platform must carry missing (app/format/chunking.py
    `PlatformMissing`), anywhere in the exception's chain? By class, and by
    name for one that crossed the parse pool's pickling."""
    from app.format.chunking import PlatformMissing
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, PlatformMissing) or any(c.__name__ in ("PlatformMissing", "TokenizerMissing")
                                                 for c in type(e).__mro__):
            return True
        e = e.__cause__ or e.__context__
    return False


def _say_origin_missing(con, collection, stage: str, path: str) -> None:
    """Once per missing file per collection (app/node/origin_missing.py): the
    documents that read it are set aside with an error naming it, and the
    maintainer clears them by itself once the file is back."""
    if origin_missing.note(collection, path):
        db.log_event(con, "warn", stage,
                     f"origin missing: {path} — the documents that read it are set aside (an error "
                     f"naming this file) and cleared by themselves once it is back, checked every "
                     f"{origin_missing.HEAL_EVERY_S / 60:.0f} min; a rename or a mount that is gone?")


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
    while not _stop.wait(history_mod.POLL_S):
        try:
            active = [t for t in active if t.is_alive()]
            for rid, request in history_mod.take(n=history_mod.CONCURRENT - len(active)):
                t = threading.Thread(target=history_mod.serve_one, args=(rid, request),
                                     kwargs={"halt": _stop, "stop_for": _history_stop},
                                     name=f"history-{rid}", daemon=True)
                t.start()
                active.append(t)
            if time.monotonic() - swept > 60:
                history_mod.sweep()
                swept = time.monotonic()
        except Exception as e:   # noqa: BLE001 — the server must never die
            print(f"{time.strftime('%H:%M:%S')} [node warn:history] {type(e).__name__}: {e}"[:300], flush=True)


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


def _say_platform_missing(con, collection, stage: str, exc: BaseException) -> None:
    """Once per PLATFORM_SAY_EVERY_S per collection and stage: every document
    of the stage defers for the same reason, and one line says it."""
    key = (str(getattr(collection, "manifest_path", "") or getattr(collection, "name", "")), stage)
    now = time.monotonic()
    if now - _platform_said.get(key, -PLATFORM_SAY_EVERY_S) < PLATFORM_SAY_EVERY_S:
        return
    _platform_said[key] = now
    db.log_event(con, "warn", stage,
                 f"{stage} deferred — the platform is missing what it needs ({exc}); no document "
                 f"is marked: the deploy that brings it resumes them all")


#: the process's or the host's own resources — never a document's (CLAUDE.md:
#: "Deferral is not failure"): open files, the process's (EMFILE, 24) or the
#: system's (ENFILE, 23), and space (ENOSPC, 28; EDQUOT, 122). Lance says them
#: in its own words ("Too many open files (os error 24)"). Memory is NOT here:
#: a document too large to embed fails the same way every time, and deferred
#: it would hold its collection's round for ever.
_EXHAUSTED_ERRNOS = frozenset({errno.EMFILE, errno.ENFILE, errno.ENOSPC, errno.EDQUOT})
_EXHAUSTED_TEXT = re.compile(r"os error (?:24|23|28|122)\b|too many open files|"
                             r"no space left on device|disk quota exceeded", re.IGNORECASE)
_exhausted_said = [0.0]


def resources_exhausted(exc: BaseException) -> bool:
    """Did this fail because the process ran out of open files, or the disk
    of space (München, 2026-11-11: normattiva:5853072486171192420 was written
    "embed: RuntimeError: lance error: … Too many open files (os error 24)"
    and left every selection)? The cause and context chain is read too."""
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, OSError) and e.errno in _EXHAUSTED_ERRNOS:
            return True
        if _EXHAUSTED_TEXT.search(str(e)):
            return True
        e = e.__cause__ or e.__context__
    return False


def say_exhausted(con, stage: str, exc: BaseException) -> None:
    """The deferral said with what holds the files, at most once a minute
    (app/format/fdlimit.py `census`): the next exhaustion names its holder."""
    now = time.time()
    if now - _exhausted_said[0] < 60.0:
        return
    _exhausted_said[0] = now
    from ..format import fdlimit
    db.log_event(con, "warn", stage,
                 f"{stage} deferred — the process ran out of a resource ({type(exc).__name__}: "
                 f"{str(exc)[:200]}); {fdlimit.said(fdlimit.census())}. The documents are "
                 f"untouched and retried")


def transient_failure(exc: BaseException) -> bool:
    """The moment's fault, not the document's: the encoder away or busy,
    the manifest or the vector store held by another writer. ONE test for
    both embed paths — the parallel one (every encoder at concurrency > 1,
    pubmed's among them) asked only `endpoint_unavailable`, so a 503 or a
    vector-lock timeout there was written onto the document as an error,
    which takes it out of every selection until a human clears it.

    AND THE ENCODER'S RUN (03 §3.3). An answer that named a run this peer
    has not validated — or named none — wrote nothing, and that is the
    endpoint's state, never the document's: the document is untouched and
    stays selectable, while `backend_gate.embed_allowed` gates the new run
    at once or pauses the collection's embedding and says why."""
    from ..engines import parallel
    return (endpoint_unavailable(exc) or manifest_contended(exc)
            or vector_store_contended(exc) or run_not_validated(exc) or platform_missing(exc)
            or resources_exhausted(exc)
            # a document too large to parse beside what runs now (2026-11-19):
            # the pool's large lane defers it; nothing is wrong with it
            or isinstance(exc, parallel.MemoryWait)
            # its batch stopped at a part boundary (the worker stopping, its
            # mode holding parsing, a look-ahead let go of; 2026-11-21, P7)
            or isinstance(exc, parallel.Stopped)
            # the vector table lacks the validity columns the collection
            # declares: the TABLE's state, repaired once by `hold vectors
            # validity-columns`; every document defers until then (2026-10-13)
            or isinstance(exc, embeddings.ValidityColumnsMissing))


def run_not_validated(exc: BaseException) -> bool:
    from ..hold import embedder as hold_embedder, runs as hold_runs
    return isinstance(exc, (hold_runs.RunUnvalidated, hold_runs.RunRefused,
                            hold_embedder.GateDeferred))


def _execute_step(con, collection, stage, row) -> bool:
    """`_run_step`, NOTED: when the step started, on which document, and
    whether it ended with something committed — what `app/node/stage_progress.py`
    reads to say, by itself, that a stage has made no progress (the lessons
    of EUR-Lex5.next, G3). Two dictionary writes a step; nothing of what
    runs when changes."""
    with stage_progress.step(getattr(collection, "name", str(collection)), stage, row["uid"]) as noted:
        noted.did = _run_step(con, collection, stage, row)
        return noted.did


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
    _committed.rdf = _committed.fts = ()
    _deferral.memory = False
    _lead.uid = None
    if stage not in _NO_OUTER_TRANSACTION:
        con.execute("BEGIN IMMEDIATE")
    try:
        # THE WORKER'S ROUNDS STOP WITH THE WORKER (P7 of the 2026-11-21
        # review): the parse pool's work for rdf and fts honours the worker's
        # stop and its mode at the next part boundary (`parallel.controlled`);
        # a direct caller of a stage (a deposit indexing its document) is not
        # one of the rounds, and its parse runs to its end as before
        with parallel.controlled(stop=_parse_stop() if stage in ("rdf", "fts") else None):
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
        if manifest_contended(e):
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
        if resources_exhausted(e):
            # the process out of open files, or the disk out of space: the
            # node's state, never the document's (2026-11-11)
            say_exhausted(con, stage, e)
            return False
        if vector_store_contended(e):
            # the vector store's optimistic concurrency: another writer or
            # the index maintainer committed first. Same rule as above —
            # a deferral, never an error on the document.
            db.log_event(con, "warn", stage,
                         f"{stage} deferred — vector store busy ({e}); "
                         f"the document is untouched and will be retried")
            return False
        if run_not_validated(e):
            # 03 §3.3: the answer named a run this peer has not validated,
            # or none. Nothing was written and nothing is wrong with the
            # document; the next `embed_allowed` gates the run or pauses the
            # collection's embedding with the reason.
            db.log_event(con, "warn", stage,
                         f"{stage} deferred — {e}; the document is untouched "
                         f"and will be retried")
            return False
        timeout = endpoint_timed_out(e) if stage == "embed" else None
        if timeout is not None:
            # The encoder did not answer in time: the endpoint's, by default
            # (2026-10-09: a hung LocalAI backend errored three gutenberg
            # documents). Deferred and held as busy — unless THIS document
            # keeps timing out while the endpoint answers others.
            endpoint = encoder_timeouts.endpoint_of(_recipe_or_none(collection))
            n = encoder_timeouts.timed_out(endpoint, str(collection.manifest_path),
                                           row["uid"])
            if n < encoder_timeouts.BLAME_AFTER:
                _hold_busy(con, collection, endpoint, timeout)
                db.log_event(con, "warn", stage,
                             f"{stage} deferred — {timeout}", row["uid"])
                return False
            blame = _timeout_blame(timeout, n)
            con.execute(
                "UPDATE documents SET retries=retries+1, error=?, updated_at=? WHERE uid=?",
                (f"{stage}: {blame}"[:500], int(time.time()), row["uid"]))
            db.log_event(con, "error", stage, blame, row["uid"])
            return True
        if endpoint_misconfigured(e):
            # The endpoint is the wrong one or refuses us (404, 401, …): the
            # same deferral, and the collection's embedding pauses with the
            # reason until its [encoder] changes or the endpoint answers
            # (2026-10-09: 4,295 gutenberg documents errored for a doubled
            # `/v1/embeddings` in the url).
            _pause_embedding(con, collection, e)
            return False
        if endpoint_unavailable(e):
            # Nothing is wrong with this document, so nothing is written to
            # it: no error, no retry increment. The backend gate owns the
            # endpoint's health; this stage simply yields the round.
            # ...and where it STOOD ASIDE for a person's question, said as that
            # wait, at info: the encoder is not away (the node, 2026-12-11)
            from ..engines import run_check
            person = run_check.for_a_person(e)
            why = "waits for a person's question" if person else "encoder unreachable"
            db.log_event(con, "info" if person else "warn", stage,
                         f"{stage} deferred — {why} ({e}); "
                         f"the document is untouched and will be retried")
            return False
        if platform_missing(e):
            # a file or package the PLATFORM must carry is missing (a
            # tokenizer the image was to fetch): the same for every
            # document, the fault of none — deferred, said once a while
            _say_platform_missing(con, collection, stage, e)
            return False
        if transient_failure(e):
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
        failed = getattr(_lead, "uid", None) or row["uid"]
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
        con.execute(
            "UPDATE documents SET retries=retries+1, error=?, updated_at=? WHERE uid=?",
            (f"{stage}: {origin_missing.message(missing) if missing else e}"[:500],
             int(time.time()), failed))
        if missing:
            _say_origin_missing(con, collection, stage, missing)
        db.log_event(con, "error", stage, f"{type(e).__name__}: {e}", failed)
        return True
    if stage == "embed":
        _endpoint_answered(con, collection)
        if encoder_timeouts.watching():         # evidence matters only beside a timeout
            encoder_timeouts.answered(
                encoder_timeouts.endpoint_of(_recipe_or_none(collection)),
                str(collection.manifest_path), row["uid"])
    if stage == "rdf":
        # committed: its rows are text-index candidates, parsed from now on
        # while this thread goes on (the look-ahead's chain, stage_fts)
        _fts_after_rdf(con, collection)
    # committed: the sisters sharing this text index learn of it
    # (app/hold/text_index.py) — a reader its own new rows, every reader of a
    # writer the documents it just indexed
    try:
        if stage == "rdf" and _committed.rdf:
            text_index.parsed(collection, _committed.rdf)
        elif stage == "fts" and _committed.fts:
            text_index.indexed(collection, _committed.fts)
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
    _settle_the_run(con, collection)     # an untested run is gated at once (03 §3.3)
    # Imported vectors are cheaper than computed ones, so drain the inbox
    # before looking for local work: a bundle may satisfy the very document
    # the embed stage was about to pick up.
    if _drain_bundle_inbox(con, collection):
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
        if not _archive_yields(con, collection) and \
                _drain_remote_archive(con, collection, _stop):
            return True
    scope = db.get_scope(con)
    if pipeline_active or cpu_paused:
        stage, row = _next_embed(con, scope, collection)
        if stage == "embed" and not _embedding_allowed(con, collection):
            return False        # rdf/fts continue on the pipeline thread, or the profile's pause ends
    else:
        if _fts_copy_round(con, collection):
            return True             # a reader's index stage (app/hold/text_index.py)
        stage, row = _next_book(con, scope, collection=collection)
        if stage == "embed" and not _embedding_allowed(con, collection):
            # The endpoint failed its behavioral baseline (or is down).
            # Embedding pauses — the document is untouched, never errored —
            # while rdf/fts work continues. embed_allowed() logged the
            # transition and caches the verdict, so this costs nothing per
            # round until the TTL expires.
            stage, row = _next_book(con, scope, embed_allowed=False, collection=collection)
    if stage == "embed" and row is not None and encoder_timeouts.passed_over(
            str(collection.manifest_path), row["uid"]):
        # it timed out and the endpoint has answered nobody since: another
        # document is asked first (app/engines/encoder_timeouts.py), or none
        rows = _embed_candidates(con, scope, 1, collection)
        if rows:
            row = rows[0]
        elif pipeline_active or cpu_paused:
            return False
        else:
            stage, row = _next_book(con, scope, embed_allowed=False, collection=collection)
    if stage == "embed" and not _vector_writes_allowed(collection, con):
        return False            # index rewrite in progress, or the disk short: deferred, not an error
    if stage == "embed":
        recipe = collections_mod.recipe_for(collection)
        if recipe.concurrency > 1:
            return _execute_stream(con, collection, recipe)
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
_paused = threading.Event()          # set = the mode fetches nothing: paused, seed-only
# set = "download/seeding only": the bytes keep moving and NOTHING reads
# them — no scan, no rdf, no fts, no index maintenance, no embedding
# (operator, 2026-09-19; app/store/node_state.py: MODE_RUNS). What lands is
# scanned when everything runs again (`_scan_owed`). This mode used to go
# on scanning, which is parsing under a button that says download. Moving
# bytes is nearly free; the other stages run every core hot, which matters
# when the node lives in a room someone sits in.
_acquire_only = threading.Event()


def _looks_held() -> bool:
    """The node is PAUSED (`node pause`, or seed-only: nothing fetched,
    parsed or embedded): no run check's look starts, and one running stops at
    its gate's next slice as a paused collection's does (app/engines/run_check.py
    `hold_looks_while`). NOT download only: that is QUERY MODE's run mode
    (app/store/node_mode.py `QUERY_RUN`), where a run a question hears must still be
    gated, or the collection's search refuses its answers until embed mode."""
    return _paused.is_set()


def _hold_looks_to_the_mode() -> None:
    from ..engines import run_check
    run_check.hold_looks_while(_looks_held)


_hold_looks_to_the_mode()


class _ParseHeld:
    """`is_set()` while the node's mode runs no parsing. A STOP for a scan,
    beside SIGTERM and the collection's removal: a scan already running when
    the mode changes ends at its next ref, its progress committed and its
    cursor exactly that far — it is resumable by construction — where a pause
    used to wait for it to finish (1,083 s on wikivec)."""

    def is_set(self) -> bool:
        return _paused.is_set() or _acquire_only.is_set()


_parse_held = _ParseHeld()
#: EMBEDDING STOPS WITH THE MODE TOO, at the same unit SIGTERM already has: a
#: slice (invariant 2; EMBED_SLICE_CHUNKS). Seen live the evening this landed
#: (2026-09-19): in "download/seeding only" the producers took no new document,
#: and the two in flight went on — the model pool served 470 embedding requests in the
#: next 100 s, and a large book is thousands of chunks (5.3 h for the largest).
#: "Pause: nothing is running" cannot wait hours. `upsert_book` raises
#: EmbedInterrupted between slices; what is written stays, the document is
#: deferred untouched, and it resumes from there when everything runs again.
_embed_stop = _AnyStop(_stop, _parse_held)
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


#: collections whose corpus may have changed, or whose scan was cut short,
#: while the mode ran no parsing: scanned when everything runs again
_scan_owed: set[str] = set()
_scan_owed_lock = threading.Lock()
#: why each is owed, where it is not the mode's doing: the reason its scan
#: is asked with (`_owed_why`)
_scan_owed_why: dict[str, str] = {}
OWED_BY_MODE = "landed while the node parsed nothing"
OWED_BY_PAUSE = "resume: its pause cut the last scan short"


def _owe_scan(name: str, why: str | None = None) -> None:
    with _scan_owed_lock:
        _scan_owed.add(name)
        if why:
            _scan_owed_why[name] = why


def _take_owed_scans() -> set[str]:
    with _scan_owed_lock:
        owed = set(_scan_owed)
        _scan_owed.clear()
    return owed


def _owed_why(name: str) -> str:
    """The reason an owed scan is asked with, taken once."""
    with _scan_owed_lock:
        return _scan_owed_why.pop(name, OWED_BY_MODE)


#: A STEP-SISTER'S READINGS REACH HER CARD (operator, 2026-12-14: "Unless
#: the webui is not showing any progress"): the read stage tells the worker
#: each reading it writes (`ReadProducer.landed`), and her scan is owed at most
#: once per READ_SCAN_EVERY_S — not per reading (a scan walks every reading
#: she holds, a stat each), never left to DISCOVER_INTERVAL_MIN (360 min),
#: which kept 37 Louvre readings off her card for as long.
READ_SCAN_EVERY_S = 120.0
_read_landed: dict[str, float] = {}       # name -> time the newest reading landed
_read_scanned: dict[str, float] = {}      # name -> time her last such scan was owed


def _reading_landed(name: str) -> None:
    with _scan_owed_lock:
        _read_landed[name] = time.time()


def _owe_read_scans(now: float | None = None) -> list[str]:
    """Owe a scan to each step-sister whose readings landed since her last
    one was owed, once READ_SCAN_EVERY_S has passed since it. Returns the
    names owed. A reading landing inside the window is owed at its end."""
    now = time.time() if now is None else now
    owed: list[str] = []
    with _scan_owed_lock:
        for name, at in list(_read_landed.items()):
            last = _read_scanned.get(name, 0.0)
            if at > last and now - last >= READ_SCAN_EVERY_S:
                _read_scanned[name] = now
                owed.append(name)
    for name in owed:
        _owe_scan(name, "her new readings landed")
    return owed


def _request_owed_scans(active, held_names: set[str], pipeline: bool, cons, last_discover) -> list[str]:
    """The scans owed, asked for where their collection runs this round —
    and KEPT OWED where it does not: a collection paused on its own (`node
    pause <collection>`) is not in `active`, and its scan is its resume's
    (2026-11-25: EUR-Lex5.next's scan was cut short by its pause, its resume
    asked for none, and the stages stood behind the slice scope for thirty
    minutes until the worker was restarted). One no longer held owes
    nothing. Returns the names asked for."""
    owed = _take_owed_scans()
    if not owed:
        return []                                   # the idle round costs nothing
    asked: list[str] = []
    for collection in active:
        if collection.name not in owed:
            continue
        why = _owed_why(collection.name)
        if pipeline:
            _request_discovery(collection.name, why, acquire=False)
        else:
            _scan_only(cons[collection.name], collection, why)
            last_discover[collection.name] = time.time()
        asked.append(collection.name)
    for name in owed - set(asked):
        if name in held_names:
            _owe_scan(name)                          # its reason stays where it is
        else:
            with _scan_owed_lock:
                _scan_owed_why.pop(name, None)
    return asked

# Discovery requests, drained by the owning collection's pipeline thread.
#
# Startup discovery used to run SERIALLY ON THE MAIN THREAD for every
# collection before the round loop began — so after each restart nothing
# processed (no rdf, no fts, no embed, no pipeline threads at all) until
# the slowest scan finished. Observed live at five collections, two of
# them ~19M documents: minutes of dead time per restart, and it defeated
# the point of per-collection threads. Now the main loop only REQUESTS a
# scan and each thread runs its own, so a slow scan costs its own
# collection and nobody else.
_discover_requests: dict[str, tuple[str, bool]] = {}   # name -> (reason, acquire)
_discover_req_lock = threading.Lock()

#: The CURRENT Collection object per name, republished by `_sync_collections`
#: every round. A pipeline thread is started once and lives for the life of
#: the worker, so the object it was handed at start is frozen — and every
#: Tier-2 field the thread reads froze with it: `profile`, `acquire_enabled`,
#: `license_ack`, `extras`, `peer_source`, the `[encoder]` recipe. Hot reload
#: then worked only for the main loop's own list, while `_sync_collections`
#: promised in its own docstring that "profile/acquire toggles apply
#: immediately".
#:
#: Observed live 2026-09-12: gutenberg's `profile = "full"` was added to its
#: TOML, the main loop SAW the change and requested a discovery — and the
#: pipeline thread ran that discovery against its startup object, whose
#: profile was still None, so `_acquire` returned early and the fetch never
#: started. Nothing said so: the "no profile declared" warning is rate
#: limited to once an hour and had already been spent.
_live_collections: dict[str, object] = {}
_live_lock = threading.Lock()


def _publish_collections(collections) -> None:
    with _live_lock:
        _live_collections.clear()
        _live_collections.update({c.name: c for c in collections})


def _live_collection(collection):
    """The current object for this collection, or the one given.

    PATHS ARE NOT HOT-RELOADED. A thread holds an open connection to the
    manifest it was started against, so a TOML that repointed the data
    directories mid-run would leave the thread writing to one database and
    the main loop to another. That case still needs a restart — it always
    did, and `_sync_collections` says so — and it is refused here rather
    than half-applied.
    """
    with _live_lock:
        fresh = _live_collections.get(collection.name)
    if fresh is None:
        return collection
    if fresh.manifest_path != collection.manifest_path or _identity(fresh) != _identity(collection):
        return collection       # another collection under the name: this thread is stopped
    return fresh
# When each collection was last scanned; module-level because both the
# main loop (interval trigger) and the pipeline threads (completion) write
# it. run_forever passes this same object to _sync_collections.
_last_discover: dict[str, float] = {}
# idle-log throttle for collections whose pipeline thread owns everything
_pipeline_idle_log: dict[str, float] = {}


#: THE SLICE-SCOPE PASS ALONE, asked for as a scan request that walks nothing
#: (2026-11-25, EUR-Lex5.next: a release reset the pass to row 0 of
#: 1,025,283, and 627,868 released rows waited EIGHTEEN MINUTES for a corpus
#: scan with nothing to find — the pass's only producer was a scan's end.
#: The pass itself took fourteen seconds). The pass reads the manifest, not
#: the corpus: where the stages wait for it and no scan is running or asked
#: for, it is asked for by itself, on the scan thread, which is its writer.
PASS_ONLY = "slice scope: the pass alone"


def _request_discovery(name: str, reason: str, *, acquire: bool = True) -> None:
    """First reason wins: a queued 'startup' must not be relabeled by a
    later 'interval' before the thread has run it — but a real scan takes
    the place of a queued PASS_ONLY (the scan runs the pass at its end, and
    must not be lost to it), and a PASS_ONLY never takes a real scan's.

    `acquire=False` asks for a PLAIN scan. The post-fetch scan must use it:
    its job is to pick up what a fetch just landed, and if it started
    another fetch, that fetch's completion would request another scan —
    which is exactly the tight acquire↔discover loop this grew when
    discovery moved onto the pipeline threads (observed live: one cycle
    every ~5 seconds, starving rdf/fts/embed entirely)."""
    with _discover_req_lock:
        queued = _discover_requests.get(name)
        if queued is None or (queued[0] == PASS_ONLY and reason != PASS_ONLY):
            _discover_requests[name] = (reason, acquire)


def _take_discovery_request(name: str) -> tuple[str, bool] | None:
    with _discover_req_lock:
        return _discover_requests.pop(name, None)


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
        while not _stop.is_set():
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
            if _stop.is_set():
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
        if _stop.is_set():
            break
        con = cons[collection.name]
        round_deadline = time.time() + config.WORKER_ROUND_BUDGET_S
        while not _stop.is_set():
            if not _run_one_step(con, collection, last_idle_log,
                                 pipeline_active=pipeline):
                break
            worked = True
            if time.time() >= round_deadline:
                break
    return worked


def _pipeline_worker(collection, gone: threading.Event) -> None:
    producers = producers_enabled(True)
    # indexing and parsing yield the CPU to the threads feeding the encoders
    # (operator, 2026-09-19; docs/notes/scheduling.md §12) — only with
    # producers: in the rollback this thread may embed
    _background_priority()
    # this thread comes back for its text-index look-ahead (stage_fts)
    _ahead_here.on = True
    con = db.connect(collection)
    db.log_event(con, "info", "worker",
                 f"pipeline thread started for {collection.name!r}")
    # a reader of a shared text index walks its pending rows once: the
    # pushes of its writer's commits are in memory, and a stop loses them
    text_index.walk_again(collection)
    last_idle = 0.0
    try:
        while not _stop.is_set() and not gone.is_set():
            if _paused.is_set():
                time.sleep(2)
                continue
            # THE COLLECTION YIELDS TO THE WORKER'S MEMORY (app/engines/memory_yield.py;
            # the rule an operator's monitor held until 2026-11-25): nothing
            # new of it starts while the worker is over its line — its parts
            # in flight finish — and its own log says why, with the numbers
            yielding = memory_yield.said(collection.name)
            if yielding is not None:
                _say_once(con, collection.name, "memory-yield", yielding, every_s=WAIT_SAID_EVERY_S)
                time.sleep(config.WORKER_IDLE_SLEEP)
                continue
            # Tier-2 is DESIRED STATE (invariant 10) and this thread outlives
            # every edit to it, so the object is re-read each round rather
            # than held from thread start — see `_live_collection`.
            collection = _live_collection(collection)
            try:
                # this collection's scans are REQUESTED here (acquisition
                # kickoff, startup scan, interval rescans, post-fetch
                # rescans all arrive from the main loop) and run on their
                # own thread beside this one — see _start_scan. One at a
                # time: while a scan runs the request stays queued, and the
                # pipeline below keeps working. Discovery runs in EVERY
                # non-paused mode: it is what starts fetches and picks up
                # what they land.
                if not scan_running(collection.name):
                    request = _take_discovery_request(collection.name)
                    if request:
                        reason, acquire = request
                        _start_scan(collection, reason, acquire, gone)
                if _acquire_only.is_set():
                    time.sleep(config.WORKER_IDLE_SLEEP)
                    continue
                if not slice_scope.ready(con, collection):
                    # the slices held are not applied to in_scope yet (the
                    # scan thread does it): nothing outside them is processed
                    _wait_for_slice_scope(con, collection)
                    time.sleep(config.WORKER_IDLE_SLEEP)
                    continue
                if not embed_select.ready(con, collection):
                    # the embed selection is not applied yet (the scan thread
                    # does it): nothing is embedded that it would decline
                    _say_once(con, collection.name, "embed-select",
                              f"waiting for the embed selection ({embed_select.policy(collection)}): "
                              f"it is computed after the next scan (app/engines/embed_select.py)")
                    if not scan_running(collection.name):
                        _request_discovery(collection.name, "embed selection", acquire=False)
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
                if producers and _drain_bundle_inbox(con, collection):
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
                if not _archive_yields(con, collection) and \
                        _drain_remote_archive(con, collection, gone):
                    continue
                # a sister reading a shared text index: its writer's marks
                # copied, as its index stage (app/hold/text_index.py)
                if _fts_copy_round(con, collection):
                    continue
                scope = db.get_scope(con)
                stage, row = _next_book(con, scope, embed_allowed=False, collection=collection)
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
                if manifest_contended(e):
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
        drop_fts_ahead(collection)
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
        if name not in live or _thread_identity.get(thread.name) != _identity(live[name]):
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
            _thread_identity[thread.name] = _identity(collection)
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


def producers_enabled(pipeline: bool) -> bool:
    return bool(pipeline and config.WORKER_EMBED_PRODUCERS)


def _embedding_stands_down() -> bool:
    """THE NODE'S MODE, READ BY THE PRODUCER ITSELF (München, 2026-12-02:
    the node paused, wikidata's producer selected 130 documents and deferred
    65 every 6 s, 73+ times, "0 texts in 0 request(s)"). `_paused` and
    `_acquire_only` are set by the main loop's round, which a long round
    holds back; the producer asks the one table every gate asks
    (node_state.runs: the run mode, the network choice, the profile).
    Unreadable: it stands down, as everywhere."""
    if _paused.is_set() or _acquire_only.is_set():
        return True
    try:
        return not node_state.runs(node_state.worker_state(), node_state.EMBED)
    except Exception:   # noqa: BLE001 — an unreadable state runs nothing
        return True


#: WHY A PRODUCER HAS NO STREAM (2026-12-04, live: after a restart every
#: producer slept at "no work" for nine minutes, the card at 6 W, work ready,
#: and not one line said which of a dozen refusals held them). Each refusal on
#: the producer's path names itself here, on the producer's own thread;
#: `_say_idle` says it once per change, again every IDLE_SAY_EVERY_S while it
#: holds — but "nothing to embed" only once, since it is the resting state.
_idle_local = threading.local()
#: collection -> (the reason last said, when, monotonic)
_idle_said: dict[str, tuple[str, float]] = {}
IDLE_SAY_EVERY_S = 600.0
NO_CANDIDATES = ("no document waits for embedding (each in scope is embedded, "
                 "errored, or not yet through rdf and fts)")


def _idle(why: str, *, repeat: bool = True) -> bool:
    """False, with its reason kept for the calling producer (`_say_idle`)."""
    _idle_local.why = (why, repeat)
    return False


def _say_idle(con, collection) -> None:
    """The producer's one line on why it has no stream: on change, and again
    every IDLE_SAY_EVERY_S while the reason holds (unless it is the resting
    "nothing to embed")."""
    why, repeat = getattr(_idle_local, "why", None) or (
        "no stream, and no reason given (a defect: name it)", True)
    now = time.monotonic()
    last = _idle_said.get(collection.name)
    if last is not None and last[0] == why and (
            not repeat or now - last[1] < IDLE_SAY_EVERY_S):
        return
    _idle_said[collection.name] = (why, now)
    db.log_event(con, "info", "embed", f"embedding idle: {why}"[:500])


def _producer_step(con, collection) -> bool:
    """One stream of this collection's embedding, or False when it has
    none to do now — switched off, unlicensed, its encoder failing its
    baseline, or its vector table under maintenance: each a deferral."""
    scope = db.get_scope(con)
    if scope["embed_mode"] not in collections_mod.EMBEDDING_MODES:
        return _idle(f"embedding is off for it (embed_mode {scope['embed_mode']!r})", repeat=False)
    if not _license_allows(con, collection, "embedding"):
        return _idle("its licence terms are not acknowledged")
    if not _vector_writes_allowed(collection, con):
        from ..store import vector_index
        return _idle("its vector table is being rewritten (a compaction, or its first index "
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
        return _execute_stream(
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
        live = _live_collection(collection)
        return (db.get_scope(con)["embed_mode"] in collections_mod.EMBEDDING_MODES
                and _license_allows(con, live, "embedding")
                and _vector_writes_allowed(live, con)
                and _embedding_allowed(con, live)
                and collections_mod.recipe_for(live) == recipe)
    except Exception:   # noqa: BLE001 — a check that cannot be made ends the stream
        return False


def _embed_producer(collection, gone: threading.Event) -> None:
    con = db.connect(collection)
    db.log_event(con, "info", "worker",
                 f"embed producer started for {collection.name!r}")
    try:
        while not _stop.is_set() and not gone.is_set():
            if _embedding_stands_down():
                stats.recorder().set_backlog(collection.name, False)
                time.sleep(2)
                continue
            collection = _live_collection(collection)
            try:
                _idle_local.why = None
                if not _producer_step(con, collection):
                    stats.recorder().set_backlog(collection.name, False)
                    _say_idle(con, collection)
                    time.sleep(config.WORKER_IDLE_SLEEP)
                else:
                    _idle_said.pop(collection.name, None)   # the next idle is said afresh
            except Exception as e:   # noqa: BLE001 — a producer must outlive any stream
                stats.recorder().set_backlog(collection.name, False)
                if manifest_contended(e):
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
        if name not in live or _thread_identity.get(thread.name) != _identity(live[name]):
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
            _thread_identity[thread.name] = _identity(collection)
            thread.start()


# --------------------------------------------------------------------------
# THE MODEL PASS: a step-sister's figures read between questions
# (docs/notes/step-read-stage.md; app/hold/model_pass.py, app/hold/read_stage.py)

#: the pass (one, the node's), its thread, and each step-sister's producer by
#: name: (what the name holds, the describer it asks, the producer)
_model_pass = None
_model_pass_thread: threading.Thread | None = None
_readers: dict[str, tuple[tuple[str, str, str], Any]] = {}
#: what each flow last said (`_say_read`)
_read_said: dict[str, str | None] = {}
_read_logs: dict[str, Any] = {}


def _read_log(collection):
    """The reader's log line on its collection (`db.log_event`, stage `read`):
    one connection, opened on first use by the pass, shared with its prepare
    thread under a lock."""
    lock = threading.Lock()
    held: dict[str, Any] = {}

    def log(level: str, msg: str) -> None:
        with lock:
            con = held.get("con")
            if con is None:
                try:
                    con = held["con"] = db.connect(collection, shared=True)
                except Exception as e:   # noqa: BLE001 — the line still goes out
                    print(f"[{collection.name} {level}:read] {msg} (log store: {e})", flush=True)
                    return
            db.log_event(con, level, "read", msg[:1500])
    return log


def _say_read(name: str, why: str | None) -> None:
    """A flow's reason to stand aside, said ONCE per change (and its end)."""
    if _read_said.get(name) == why:
        return
    was = _read_said.get(name)
    _read_said[name] = why
    log = _read_logs.get(name)
    if log is None:
        print(f"{time.strftime('%H:%M:%S')} [node info:read] {name}: {why}", flush=True)
        return
    if why is not None:
        log("info", f"reader idle: {why}")
    elif was is not None:
        log("info", "reader reads again")


def _reader_stands_down(collection) -> str | None:
    """What holds a step-sister's reading beside the mode rule (the producer's
    own): the run mode — paused and seed-only run nothing; query mode's
    acquire-only reads, as its chat model is resident there (§3) — the node
    profile's quiet hours, and her licence (invariant 9)."""
    from ..engines import licensing
    try:
        state = node_state.worker_state()
    except Exception:   # noqa: BLE001 — an unreadable state runs nothing
        return "the node's run mode could not be read"
    if state not in ("running", "acquire-only"):
        return f"the node's run mode is {state}: no figure is read"
    if not node_state.profile_runs(node_state.EMBED):
        return "the node profile in force holds model work now"
    try:
        if licensing.state_for(collection) == licensing.MISSING:
            return "her licence terms are not acknowledged (invariant 9)"
    except Exception as e:   # noqa: BLE001 — fail closed
        return f"her licence state cannot be judged ({type(e).__name__}: {e})"
    # EMBED OFF DESCRIBES NOTHING, its read gate included (db.model_work_off,
    # the one rule for every model path of a collection)
    off = db.model_work_off(collection)
    if off:
        return f"{off} — no image is described"
    return None


def _mode_chats() -> tuple[str, dict[str, str]]:
    """The node's mode of use, and each mode's chat model (`[models]`)."""
    from ..store import node_mode
    return node_mode.current(), {m: config.chat_model_for(m) for m in node_mode.MODES}


def _sync_model_pass(collections) -> None:
    """Offer the pass a READ PRODUCER per step-sister the node runs now (a
    paused or unlocked one is not in `collections`, so it leaves the pass),
    and start the pass's thread at the first. No I/O here: the pass resolves
    each producer's card group on its own thread."""
    global _model_pass, _model_pass_thread
    from ..hold import codex as cx, model_pass, read_stage
    steps = [c for c in collections if c.plugin == cx.STEP_PLUGIN]
    if not steps and _model_pass is None:
        return
    describer = config.image_to_text_model() or ""
    server = config.CHAT_URL.removesuffix("/v1")
    root = collections_mod.louise_root() / "collections"
    live: dict[str, tuple[tuple[str, str, str], Any]] = {}
    for c in steps:
        if not describer:
            _say_read(c.name, "no describer is named (platform.toml [models] image_to_text): "
                              "no figure is read")
            continue
        key = (_identity(c), describer, server)
        held = _readers.get(c.name)
        if held is None or held[0] != key:
            _read_logs[c.name] = _read_log(c)
            held = (key, read_stage.ReadProducer(
                root, c.name, corpus_root=Path(c.corpus_dir), server=server, model=describer,
                vega_url=config.VEGA_URL, mode_chat=_mode_chats,
                stands_down=lambda c=c: _reader_stands_down(c), log=_read_logs[c.name],
                question=dispatch.question_held, stop=_stop.is_set,
                landed=lambda n=c.name: _reading_landed(n), quiet=dispatch.question_quiet_s))
        live[c.name] = held
    _readers.clear()
    _readers.update(live)
    if _model_pass is None:
        from ..store import at_work
        _model_pass = model_pass.Pass(question=dispatch.question_held, stop=_stop.is_set,
                                      say=_say_read,
                                      door=lambda n: at_work.unit(n, "its figures' reading"),
                                      runs=at_work.held)
    _model_pass.offer([p for _, p in live.values()])
    if live and (_model_pass_thread is None or not _model_pass_thread.is_alive()):
        _model_pass_thread = threading.Thread(target=_model_pass.run, kwargs={"sleep": _stop.wait},
                                              name="model-pass", daemon=True)
        _model_pass_thread.start()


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
    if _model_pass_thread is not None:
        _joined(_model_pass_thread.join, left)
    # a run check's look runs on a thread of its own (app/engines/run_check.py `_Look`):
    # its gate asks the stop between slices and ends at the next one, keeping
    # nothing, its twin let go and its claim released
    from ..engines import run_check
    _joined(run_check.join_gates, left)
    # scans stop at their next ref and commit the batch so far; give them
    # the same deadline so that commit lands before the process exits
    with _scan_lock:
        scans = list(_scan_threads.values())
    for thread in scans:
        _joined(thread.join, left)
    # Corpus and archive fetches too. They were never joined: a SIGTERM
    # abandoned them as daemon threads mid-pass — a listing unstoppable
    # anyway, a claim row left behind for the next boot to wait out. Their
    # stops include `_stop` and every phase of a pass now honours it, the
    # listing included, so each ends at its unit (a truthful `.part`, the
    # claim released) inside this same deadline.
    with _acquire_lock:
        fetches = list(_acquire_threads.values())
    fetches += list(_archive_threads.values())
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


def _effective_embed_mode(collection, con=None) -> str:
    """The mode the worker acts on: the runtime scope where it can be read,
    else the file's, else the default."""
    if con is not None:
        try:
            mode = db.get_scope(con).get("embed_mode")
            if mode:
                return str(mode)
        except Exception:   # noqa: BLE001 — the file's word then
            pass
    return collection.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE


def _release_embedder(collection, con=None, reason: str = "") -> list[str]:
    """A COLLECTION SET TO `off` DROPS ITS ENCODERS FROM THE PRELOAD SET, AND
    NOTHING IS UNLOADED. Returns the models dropped; never raises.

    The rule of 2026-10-14, "an embedder is held only for a collection that
    embeds everything": the worker's start-up run check loads every
    collection's encoder to settle its run for search, and LocalAI keeps a
    model until evicted — gutenberg's 4B embedder (embed on-demand) held
    9.9 GB of the card all night, the card crossed LocalAI's eviction
    threshold (then 0.68), and its reclaimer evicted the chat model five
    seconds into every load; each Ask answer ended in a 500. So this
    unloaded the embedder of a collection whose mode was not "all".

    AMENDED 2026-11-08 (operator, the final rule of option A's trial: "It
    applies to any collection, on demand or all embedding preloads the
    model. Chat, speech, rerankers, madlad are preloaded too, nothing is
    evicted only because it's idle, only if space is claimed"). The
    2026-10-14 rule held because the card did not fit: measured 30,267 of
    32,656 MiB (92.7 %) with every model resident (München, 2026-11-07),
    under the reclaimer's 0.95 (9cd77b3), with LocalAI's idle watchdog off
    (3a00b65). Now an on-demand, all or p2p collection's encoders are
    preloaded (app/engines/resident.py) — preloaded, not pinned: the reclaimer
    evicts the least-recently-used model when space is claimed — and a
    switch to `off` drops them from the set at once (`resident.forget`), so
    no load behind the keeper's last beat makes them; unloaded by nobody:
    the model stays until LocalAI's reclaimer needs its space."""
    if _effective_embed_mode(collection, con) in collections_mod.EMBEDDING_MODES:
        return []
    try:
        gone = resident.forget(collection.name)
    except Exception:   # noqa: BLE001 — the keeper's next beat drops it
        return []
    if gone and con is not None:
        db.log_event(con, "info", "control",
                     f"embedder(s) {', '.join(gone)} no longer preloaded"
                     f"{(' on ' + reason) if reason else ''}: embed is "
                     f"{_effective_embed_mode(collection, con)!r}; left loaded until LocalAI "
                     f"needs the space (nothing is unloaded for being idle, 2026-11-08)")
    return gone


#: Louise's embedders on the model runner are VeGa's (docs/notes/vega.md):
#: `vega-<model>`. Chat, reranking and translation are not, and are never swept.
EMBEDDER_PREFIX = model_load.EMBEDDER_PREFIX


def _sweep_unheld_embedders(collections, con=None) -> list[str]:
    """NO HELD COLLECTION, NO EMBEDDER ON THE CARD (operator, 2026-10-14:
    deposit-granite was removed and vega-granite stayed loaded). On every
    runner a held collection's encoder lives on, each loaded `vega-` model
    that no held collection names — as its document model or its query
    model — is unloaded, unless a process outside the worker leases it
    (node_state.lease_encoder: `share contribute`, `hold vectors build`).
    Returns what went; never raises.

    AMENDED 2026-11-08 (operator: "nothing is evicted only because it's
    idle, only if space is claimed"): the sweep's second rule, of 2026-10-14
    and 2026-10-19 — a model named only by collections that do not embed
    everything, unloaded once nobody had asked it anything for two settle
    beats (IDLE_BEATS) — is gone, in every mode and whatever the switches.
    It held because the card did not fit; measured 30,267 of 32,656 MiB
    (92.7 %) with every model resident. Such a model (an `off` collection's
    query encoder, loaded by a search) stays until LocalAI's reclaimer needs
    its space. A model NO held collection names is not idle but orphaned
    (a collection removed), and goes as before."""
    servers: set[str] = set()
    named: set[str] = set()
    for c in collections:
        try:
            r = collections_mod.recipe_for(c)
        except Exception:   # noqa: BLE001 — no encoder declared
            continue
        if not r:
            continue
        for url in (r.url, getattr(r, "query_url", None)):
            if url:
                servers.add(model_load.server_of(url))
        for m in (r.model, getattr(r, "query_model", None)):
            if m:
                named.add(m)
    # a process embedding outside the worker leases its model (Perugia,
    # 2026-10-19: `share contribute` with a model the sweep thought idle)
    try:
        leased = node_state.leased_encoders(now=time.time())
    except Exception:   # noqa: BLE001 — the store unreadable: nothing known, as before
        leased = set()
    gone: list[str] = []
    for server in sorted(servers):
        loaded = model_load.activity(server)
        if loaded is None:
            continue
        for m in sorted(loaded):
            if not m.startswith(EMBEDDER_PREFIX) or m in named or (server, m) in leased:
                continue
            if model_load.unload(server, m):
                gone.append(m)
    if con is not None and gone:
        db.log_event(con, "info", "control",
                     f"embedder(s) {', '.join(gone)} unloaded: no held collection names them")
    return gone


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
    _node_line("control")(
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
                if _identity(previous_by_name[n]) != _identity(current_by_name[n])}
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
    _publish_collections(current)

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
            _release_embedder(kept, cons[kept.name], "the switch")
        if prev.acquire_enabled != kept.acquire_enabled:
            _apply_acquire_switch(cons[kept.name], prev, kept)     # a fetch in flight ends at its unit
        if getattr(prev, "fetch", None) != getattr(kept, "fetch", None):
            _apply_fetch_change(cons[kept.name], prev, kept)       # ...and starts again under the new values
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
                _request_discovery(kept.name, "config-changed")
            else:
                _discover(cons[kept.name], kept, "config-changed")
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
                _request_discovery(kept.name, "embed choice changed", acquire=False)
            else:
                _scan_only(cons[kept.name], kept, "embed choice changed")
                last_discover[kept.name] = time.time()

    for name in sorted(replaced):
        if name in _locks:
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
        _gone.pop(added.name, None)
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
        db.drop_catalog_fts(cons[added.name])
        _apply_tier2_embed_mode(cons[added.name], added, "add")
        db.log_event(cons[added.name], "info", "worker",
                     f"collection {added.name!r} added — discovering")
        stale = bundle_ledger.sweep_stale(cons[added.name])
        if stale:
            db.log_event(cons[added.name], "warn", "bundle",
                         f"{len(stale)} stale bundle import(s) swept")
        if pipeline:
            _request_discovery(added.name, "added")
        else:
            _discover(cons[added.name], added, "added")
        last_discover[added.name] = time.time()

    for gone in sorted(known - now_names):
        _leave(gone, cons, current, previous_by_name, last_discover,
               "removed — ingestion stopped, data kept")

    # the files applied: an annotations collection added or adopted is
    # looked at by the claim index keeper now, not at its next interval
    _poke_claim_index()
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


def _identity(c) -> str:
    """What a name holds: its Codex's collection_id, else its manifest's path."""
    codex = getattr(c, "codex", None)
    return getattr(codex, "collection_id", None) or str(Path(c.manifest_path))


def _leave(gone: str, cons, current, previous_by_name, last_discover, why: str) -> None:
    """A collection the worker stops holding: its threads signalled, its
    handles (manifest, text index, catalog, vectors) closed and forgotten."""
    db.log_event(cons[gone], "info", "worker", f"collection {gone!r} {why}")
    # its embedders leave the card when no held collection names them
    _sweep_unheld_embedders(current, cons[gone])
    # Signal the byte-moving threads HERE, not at _sync_pipeline_threads:
    # that runs later in the round and not at all in non-pipeline mode or
    # while the node is paused. Waking the transfer manager is required
    # too — a thread parked in the token bucket or on an endpoint slot
    # checks the predicate only after its wait returns, so setting the
    # event without the wake is inert for the whole wait cap.
    _gone_event(gone).set()
    try:
        get_manager().wake_all()
    except Exception:   # noqa: BLE001 — never let telemetry stop a removal
        pass
    for table in (_acquire_threads, _acquire_done, _archive_threads,
                  _archive_log_state, _archive_last_kick, _sizing_names,
                  _license_nagged, _profile_nagged, _pipeline_idle_log):
        table.pop(gone, None)
    # ...and what waited to fetch it again: a collection made again under this
    # name owes none of it (`_gone.pop` at re-add, the same lesson)
    with _acquire_lock:
        for table in (_claim_retries, _rearm_reason, _retry_reason, _episodes):
            table.pop(gone, None)
        _paused_waiting.discard(gone)
        _paused_aborts.discard(gone)
    _own_pauses.pop(gone, None)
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
    _take_discovery_request(gone)   # never scan a removed collection


# Telemetry must not be published by the thread whose work it describes. The
# main loop blocks inside _embed_parallel for the whole batch — a quarter of
# an hour on a CPU encoder — so publishing from there means in-flight work
# becomes visible only once it has stopped being in flight, which is exactly
# backwards. A tiny dedicated thread keeps the Stats and Network pages honest
# while the loop is busy.
STATS_PUBLISH_INTERVAL_S = 10.0
# How often the scheduler's own accounting reaches the worker log. Rarely:
# it is a slow-moving fairness statement, not a rate, and the log read as a
# time series is the first benchmark anyone has (docs/notes/scheduling.md §7).
SHARES_LOG_INTERVAL_S = 600.0
_last_shares_log = 0.0


# Sizing keys hold a manifest PATH, because that is the only identity two
# collections cannot share (CLAUDE.md: key on physical identity, never on a
# name). A path is the wrong thing to PRINT, though: every manifest is
# called `manifest.db`, and the default collection's sits at the data root
# rather than in a directory named after it — so deriving a label from the
# path gave "manifest.db" five times, and then "data". The name is
# registered here beside the key instead: physical identity for the
# lookups, a human name for the log.
_sizing_names: dict[str, str] = {}


def _remember_label(key: str, label: str) -> None:
    _sizing_names[key] = label


def _sizing_label(key: str) -> str:
    known = _sizing_names.get(key)
    if known:
        return known
    stage, sep, path = key.partition(":")
    if not sep:
        stage, path = "", key
    name = Path(path).parent.name or Path(path).name
    return f"{stage} {name}".strip()


def read_cache_line(stats: dict) -> str | None:
    """`backend.READ_CACHE.stats()` as one log line, or None when no reader
    has used it in this process."""
    readers = {n: r for n, r in stats["readers"].items() if r["units"] or r["hits"] or r["misses"]}
    if not readers:
        return None
    mib = 1 << 20
    return (f"read cache (this process) — {stats['bytes'] / mib:.1f} of {stats['budget'] / mib:.0f} MiB, "
            f"{stats['units']} units, {stats['evictions']} evictions, {stats['releases']} Arrow releases; "
            + "; ".join(f"{n}: {r['bytes'] / mib:.1f} MiB in {r['units']} units, "
                        f"{r['hits']:,} hits / {r['misses']:,} misses since start"
                        + (f" ({r['joined']:,} of them joined a load in flight)" if r.get("joined") else "")
                        for n, r in sorted(readers.items())))


def lance_cache_line(stats: dict | None) -> str | None:
    """`embeddings.lance_cache_stats()` as one log line — Lance's index and
    metadata caches of this process, under their one budget — or None
    before any vector table was opened here."""
    if stats is None:
        return None
    mib = 1 << 20
    return (f"vector store caches (this process) — {stats['bytes'] / mib:.1f} of "
            f"{stats['budget'] / mib:.0f} MiB, {stats['items']:,} items")


#: how often the beat reads the engine's own count of the contexts it created
#: back for RAGE's keeps (`_read_engine_counts`): one read of VeGa, bounded
#: (run_check.COUNTS_TIMEOUT_S), and none while no run was heard. A keep
#: RAGE's clock judged long enough and the engine did not is raised at the
#: next reading, so the interval is how long a stream pays creations it
#: cannot see — at most a few of them at this one
KEEPS_READ_INTERVAL_S = 30.0
_last_keeps_read = 0.0


def _read_engine_counts(con) -> None:
    """Hand RAGE the engine's count for each model's run (app/rage/keep.py
    `observe`; docs/notes/idle-context-brief.md §10): the creation's
    measured time, and the contexts created that RAGE's clock did not expect
    — the way to the client and back, which only the engine sees. A keep it
    raises is logged with its collection. From the beat, never from a thread
    that embeds."""
    global _last_keeps_read
    now = time.time()
    if now - _last_keeps_read < KEEPS_READ_INTERVAL_S:
        return
    _last_keeps_read = now
    from ..engines import run_check
    for (url, model), count in run_check.engine_counts().items():
        for line in rage_keep.observe(url, model, count):
            # a context that did not reproduce its canary is an error to read,
            # not a line among the scheduler's (app/rage/keep.py "THE CANARY'S RECORD")
            # — and its run goes back to the gate, whoever's request it was
            # (run_check.canary_failed: a person's query from the web process
            # is in the engine's count and in nobody's exception here)
            # ...counted as the ENGINE's: it confirms a failure a refused
            # request of this process already counted, and counts only what
            # nobody here saw (run_check.canary_failed: one discard, one failure)
            discarded = rage_keep.discarded_in(line)
            if discarded:
                run_check.canary_failed(url, model, by_engine=discarded)
            db.log_event(con, "error" if discarded else "info", "sched", line)


def _log_shares(con, live_paths=None) -> None:
    """Publish what each collection actually GOT from each contended
    resource. Without this the fair share is an assertion; with it, a
    scheduling change can be judged on the general picture instead of on
    whichever collection happened to be busy when someone looked."""
    global _last_shares_log
    now = time.time()
    if now - _last_shares_log < SHARES_LOG_INTERVAL_S:
        return
    _last_shares_log = now
    for resource, flows in sched.scheduler().snapshot().items():
        busy = {n: e for n, e in flows.items() if e["turns"]}
        if not busy:
            continue
        parts = [
            f"{n}: {e['share']:.0%} in {e['turns']} turns "
            f"({e['seconds']:.0f}s, {e['units']} units, "
            f"quantum {e['quantum_s']:.1f}s"
            + (f", {e['overruns']} overruns" if e["overruns"] else "")
            + (f", units cost {e['suggest_floor_s']:.1f}s"
               if e["suggest_floor_s"] else "")
            + ")"
            for n, e in sorted(busy.items())
        ]
        # CUMULATIVE since the worker start, not a round's figures: München
        # read 36 turns / 1 unit / 1,067 s as "1,067 s a round" (2026-10-28)
        db.log_event(con, "info", "sched", f"{resource} (since start) — " + "; ".join(parts))
    # THE PARSE POOL'S ADMISSION — the time average of tasks IN FLIGHT,
    # capped at the pool size. Everything else here measures how long
    # something took; this says whether the pool was ALLOWED work, and its
    # absence is why admission handed wikipedia 3 of 11 children for a day
    # while every other instrument reported "slow" (2026-09-23,
    # docs/notes/scheduling.md §11). A number well below `processes()` while
    # a collection has parse work queued is the defect it exists to show.
    #
    # It is NOT how many children were running, and the wording says so on
    # purpose: `compute` submits a whole batch at once, so the slots stay in
    # flight through the straggler tail while the early-finishing children
    # idle. Measured the night this was written, the two read 73-81 % and
    # 34 % over comparable windows. For running children, sample state R at
    # 1 Hz — tools/sched_measure.sh.
    pool = parallel.occupancy()
    if pool["elapsed_s"] > 0:
        db.log_event(con, "info", "sched",
                     f"parse pool — {pool['slots_in_flight']:.1f} of "
                     f"{pool['processes']} slots in flight "
                     f"({pool['utilisation']:.0%}) over {pool['elapsed_s']:.0f}s")
    # THE READ CACHE of THIS process (app/engines/backend.py `READ_CACHE`): one byte
    # budget for every reader, what each holds, and its hits and misses
    # since start. The parse children's caches are their own, and their
    # numbers do not reach this process: a part answers with its rows'
    # results and nothing else, and no channel is built for this. A child
    # is read from outside: `grep RssAnon /proc/<pid>/status`.
    cache_line = read_cache_line(backend.READ_CACHE.stats())
    if cache_line:
        db.log_event(con, "info", "sched", cache_line)
    # ...and the VECTOR STORE's (app/engines/embeddings.py `lance_session`): Lance's
    # caches, native memory, one budget for every table this process opened
    lance_line = lance_cache_line(embeddings.lance_cache_stats())
    if lance_line:
        db.log_event(con, "info", "sched", lance_line)
    # EACH EMBEDDING STREAM'S GAPS, and its keep where its model takes one
    # (app/rage/keep.py): how idle a model was when a collection's next
    # request was ready — what a model that creates its context per request
    # must be told to bridge (docs/notes/idle-context-brief.md §2). Counted
    # by the requests themselves, published here
    for line in rage_keep.lines():
        db.log_event(con, "info", "sched", line)
    # ...and what the units themselves now cost, which is what the sizes
    # above are derived from (app/node/sizing.py). A batch that drifts away from
    # BATCH_TARGET_S is visible here before it is visible as unfairness.
    sizes = sizing.sizer().snapshot()
    if live_paths is not None:
        # Filter on READ. Neither the sizer nor the scheduler prunes on
        # removal, so a retired collection kept printing `unit costs` and
        # `windows` lines with frozen numbers for the life of the process.
        # The keys are `{stage}:{manifest_path}` for rates and the BARE
        # manifest path for windows, so match on the path component.
        def _live(key):
            return any(str(p) == key or key.endswith(":" + str(p))
                       for p in live_paths)
        sizes = {"rates": {k: v for k, v in sizes["rates"].items() if _live(k)},
                 "windows": {k: v for k, v in sizes["windows"].items() if _live(k)}}
    if sizes["rates"]:
        db.log_event(con, "info", "sched", "unit costs — " + "; ".join(
            f"{_sizing_label(k)}: {v * 1000:.1f} ms/doc" if v < 1
            else f"{_sizing_label(k)}: {v:.1f} s/doc"
            for k, v in sorted(sizes["rates"].items())))
    # The adapted window widths. These live only in this process, so
    # `sched_report --queries` CANNOT see them — it times the static
    # default and therefore always reports the "before" number. Without
    # this line there is no way to tell whether the controller is working.
    if sizes["windows"]:
        db.log_event(con, "info", "sched", "windows — " + "; ".join(
            f"{_sizing_label(k)}: {v:,} rowids"
            for k, v in sorted(sizes["windows"].items())))
    # The encoder gates (docs/notes/scheduling.md §12), cumulative since
    # start: per level, requests admitted, the time they waited to be, and
    # the time they held the server. A corpus level that waits while
    # nothing interactive runs, or an encoder whose served time does not
    # grow while documents wait, is the defect this exists to show.
    for name, g in dispatch.snapshot().items():
        if g["levels"]:
            db.log_event(con, "info", "sched", f"gate {name} — " + "; ".join(
                f"{lvl}: {s['admitted']} admitted, waited {s['waited_s']:.0f}s, "
                f"served {s['served_s']:.0f}s" for lvl, s in g["levels"].items()))
    # ...and what corpus work's stand-aside for a person's query cost each
    # collection (dispatch.stood_aside, §12), cumulative since start: the
    # requests that waited, how long, and how many of them it deferred. The
    # wait happens BEFORE a gate, so the gate lines above never showed it.
    stood = dispatch.stood_aside()
    if stood:
        db.log_event(con, "info", "sched", "stood aside for a person's query (since start) — "
                     + "; ".join(f"{p or '(unnamed)'}: {s['waits']} requests, {s['seconds']:.1f}s"
                                 + (f", {s['deferred']} deferred" if s["deferred"] else "")
                                 for p, s in stood.items()))


#: set while run_forever's loop runs. The stats beat acts on the node state
#: only then: a beat with no main loop behind it has nobody to clear what it
#: sets (`_note_pause_from_state` never clears).
_main_loop_live = threading.Event()


def _control_state_for_beat(node_con) -> str | None:
    """The node state the stats beat may act on — from state/node.sqlite,
    where the main loop reads it too (app/store/node_state.py) — or None when
    there is no main loop to agree with.

    ONE SOURCE, NOT TWO. The beat once read `load_all()[0]` while the main
    loop read its FILTERED `all_collections[0]`. When they differed, the
    beat's collection had no worker_state, which reads 'paused', so the
    beat set `_paused` every 10 s while the main loop cleared it and
    re-armed the fetch every round: a fetch stopped and restarted per beat,
    each with a full listing (the second review, 2026-09-13). The node
    store removed the choice of collection altogether.

    None without a main loop is not only defensive: `test_stats.py` runs a
    real `_stats_publisher` with no main loop against a fresh config, whose
    state defaults to 'paused'. The beat set `_paused`, nothing cleared it,
    and five pipeline-thread tests later in the suite idled until timeout.
    """
    if not _main_loop_live.is_set():
        return None
    try:
        return node_state.worker_state(node_con)
    except Exception:   # noqa: BLE001 — telemetry must never decide by raising
        return None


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
    _node_line("control")(f"node mode {said}: runs {', '.join(runs) if runs else 'nothing'} "
                          f"(read from {node_state.path()})")


#: (the node's mode of use, its budget) as the worker last acted on them
_node_mode_seen: list = [None, None]
#: how long a switch waits for an answer in flight before it unloads the chat
#: model that answer is using
MODE_ANSWER_WAIT_S = 120.0
#: how long a switch waits for the room of the mode's chat model, and how often
#: it asks again (`_mode_models`). Into a mode that does not embed, the old
#: mode's idle pins go at once and a batch's as it ends; into one that embeds
#: they go by themselves, PIN_IDLE_S after their last batch and at the next
#: settle beat (60 s): the wait covers that, plus a batch (the second read of
#: 2026-11-26: at 120 s it gave up before the pins it waited for went)
MODE_ROOM_WAIT_S = PIN_IDLE_S + 60.0 + 60.0
MODE_ROOM_POLL_S = 5.0


def _rate_said(bps: int | None) -> str:
    return "unlimited" if bps is None else f"{bps / 1_000_000:.1f} MB/s"


def _apply_node_mode(node_con, *, manager=None, start=None) -> str:
    """The node's MODE OF USE (embed or chat, app/store/node_mode.py; operator,
    2026-11-25), acted on once a round: its network budget set on the
    transfer manager (from platform.toml's `[modes]`, re-read when the file
    changed, so the page's edit needs no restart), ONE LINE when the mode or
    its budget changes and at the first read, and — at a SWITCH, never at
    a first read that finds the mode it last acted on — the chat model the
    node no longer uses unloaded and the one it does loaded, behind
    (`_mode_models`): a round never waits for a model. Returns the mode."""
    from ..store import node_mode, platform_config
    mode = node_mode.apply_budget(manager or get_manager(), node_con)
    in_force = node_mode.budget(mode, platform_config.seen())
    before, budget_before = _node_mode_seen
    if before == mode and budget_before == in_force:
        return mode
    _node_mode_seen[:] = [mode, in_force]
    if before is None:
        # THE FIRST READ OF THIS PROCESS: a switch made while the worker was
        # down (a cron job's, during a deploy) is still a switch — the store
        # remembers the mode whose chat model was last made the node's
        before = node_mode.applied(node_con)
        if before is None:
            node_mode.set_applied(node_con, mode)
        said = "read" if before in (None, mode) else f"{before} -> {mode}, switched while the worker was down"
    else:
        said = "budget changed" if before == mode else f"{before} -> {mode}"
    _node_line("control")(
        f"node in {mode} mode ({said}): chat model {config.chat_model_for(mode)}; network budget "
        f"down {_rate_said(in_force['down'])}{'' if in_force['down_own'] else ' ([budget])'}, "
        f"up {_rate_said(in_force['up'])}{'' if in_force['up_own'] else ' ([budget])'}")
    if before is not None and before != mode:
        node_mode.forget()          # this process's own readers follow at once
        node_mode.set_applied(node_con, mode)
        (start or _start_mode_models)(before, mode)
    return mode


#: the switches started (`_start_mode_models`): a switch's thread whose number
#: is no longer the last one stops — a newer switch owns the models now
_mode_gen = [0]


def _start_mode_models(before: str, mode: str) -> None:
    _mode_gen[0] += 1
    threading.Thread(target=_mode_models, args=(before, mode), kwargs={"gen": _mode_gen[0], "expect": mode},
                     daemon=True, name="mode-models").start()


def _live_call() -> bool:
    """An interactive call RUNNING now anywhere on the node — a question's
    step, a keeper's warm, an external client's answer: the claim as written,
    which a running call refreshes to at most INTERACTIVE_CLAIM_TTL_S ahead.
    A question's linger is written further ahead, and holds no model. Never
    raises. (The reads of the mode switch, 2026-11-26: a question read off the
    claim stopped the switch for a keeper's warm and for a linger; read off
    marks of its own, it missed overlapping questions and every route outside
    the Ask page. A call running is all the switch must not stand beside.)"""
    now = time.time()
    # ANY PROCESS's row (`dispatch.claims`: one a process): with one row for
    # all, one process's end wrote 0 over another's call still running, and a
    # linger hid a call (the fifth read, run)
    return any(now < c <= now + config.INTERACTIVE_CLAIM_TTL_S + 1.0 for c in dispatch.claims())


def _keeper_loading() -> bool:
    """The keeper's loads in this process (`resident._warm_all`): they make
    their room before they take the claim, and a switch's room made beside one
    would count the card twice (the fifth read)."""
    return resident.warming()


def _cold_loading() -> bool:
    """A cold load running in this process (`model_load.loading`) — an embed
    producer's encoder warmed behind its batch, a gate's model — other than the
    chat model the switch loads itself: its bytes are not on the card's
    reading yet, and a room counted beside it would let both over the line (the
    seventh read: the switch to embed mode counted the 9B's room while the
    producers' encoders were loading)."""
    from ..engines import model_load
    chat = (model_load.server_of(config.CHAT_URL), config.CHAT_MODEL)
    return any(key != chat for key in model_load.loading())


def _busy_for_room() -> bool:
    return _live_call() or _keeper_loading() or _cold_loading()


def _mode_models(before: str, mode: str, *, wait_s: float = MODE_ANSWER_WAIT_S,
                 question=None, sleep=None, room_wait_s: float = MODE_ROOM_WAIT_S,
                 clock=time.monotonic, busy=None, gen: int | None = None,
                 expect: str | None = None) -> dict:
    """A switch's models, off the round's thread: the chat model of the mode
    left is unloaded (LocalAI's `/backend/shutdown`, `model_load.unload` —
    its memory is what the switch is for), after any answer in flight has
    ended or `wait_s` has passed and any load of it has ended, and the chat
    model of the mode entered is loaded (`llm.warm`) once its room is made
    from the models used least recently — asked again until it is, within
    `room_wait_s`, never beside a call running (`busy`), never sent into a
    card that cannot hold it. A newer switch (`gen`) or a store no longer on
    the mode the round read (`expect`) ends it. Where both modes name one
    model nothing is unloaded. Never raises: a model that does not load is
    said, and loads at its first question as it always did."""
    from ..engines import llm, model_evict
    from ..store import node_mode
    log = _node_line("models")
    old, new = config.chat_model_for(before), config.chat_model_for(mode)
    out = {"old": old, "new": new, "unloaded": False, "loaded": False}
    if old == new:
        log(f"{mode} mode: both modes name {new}: nothing unloaded "
            f"(set [models] chat_large and chat_small on the System page)")
        return out
    # AN ANSWER IN FLIGHT holds a refreshed claim (`dispatch.call`); a linger
    # holds no model, and waited for it cost every switch within five minutes
    # of a question its whole 120 s (the fifth read)
    question = question or _live_call
    busy = busy or _busy_for_room
    sleep = sleep or _stop.wait
    server = model_load.server_of(config.CHAT_URL)

    def newer() -> bool:
        return gen is not None and _mode_gen[0] != gen

    def stale() -> str | None:
        """A SWITCH BACK (the second and third reads, run: a switch back during
        the answer's wait unloaded the chat model the node had gone back to;
        one before this thread first read the store loaded the wrong one): a
        newer switch's thread, or the store not on the mode the round read.
        The store is read where a step is about to be taken, not at each poll:
        a misread there would end the switch for good."""
        if newer():
            return "a newer switch owns the models"
        if expect is not None:
            now_mode = node_mode.current()
            if now_mode != expect:
                node_mode.forget()          # read once more: a misread is not a switch back
                now_mode = node_mode.current()
            if now_mode != expect:
                return f"the node switched again (now {now_mode}, chat model {config.chat_model_for(now_mode)})"
        return None

    def said(what: str) -> dict:
        log(f"{mode} mode: {old} {'unloaded' if out['unloaded'] else 'was not unloaded'}; {new} not loaded "
            f"by the switch — {what}")
        return out
    until = time.monotonic() + wait_s
    while question() and time.monotonic() < until and not _stop.is_set() and not newer():
        sleep(1.0)
    # A LOAD OF THE OLD MODEL STILL RUNNING (an earlier switch's, the keeper's):
    # unloaded now, `unload` finds it not listed and does nothing, and its load
    # then ends on a card the new model shares (the fourth read, run: both chat
    # models resident in embed mode). Waited for, within its load bound
    loading = clock() + model_load.load_timeout_s(old)
    while model_load.in_flight(server, old) and clock() < loading and not _stop.is_set() and not newer():
        sleep(1.0)
    try:
        # what it holds NOW (a model at rest holds far under its largest); its
        # largest only where it was not read
        now_held = (model_load.held_sizes(server, max_age_s=0.0) or {}).get(old)
        gives = (now_held[1] if now_held is not None else model_evict.need_of(config.CHAT_URL, old)) or 0
        card_before = resident._card() if gives else None
    except Exception:   # noqa: BLE001 — unread: nothing waited for
        gives, card_before = 0, None
    gone = stale()
    if gone is not None:
        log(f"{mode} mode: nothing unloaded or loaded by the switch — {gone}")
        return out
    try:
        out["unloaded"] = model_load.unload(config.CHAT_URL, old)
    except Exception as e:   # noqa: BLE001 — the runner keeps it; the load below makes its own room
        log(f"{mode} mode: {old} was not unloaded ({type(e).__name__}: {e})")
    if out["unloaded"] and card_before is not None:
        # THE DRIVER SHOWS WHAT THE STOP GAVE BACK before the room is counted
        # (the card's reading lags a process's exit): counted from a reading
        # that still holds it, the room would stop models the switch need not
        # stop. Half of what it held, within ROOM_WAIT_S
        settle = clock() + model_evict.ROOM_WAIT_S
        while clock() < settle and not _stop.is_set():
            try:
                card = resident._card()
            except Exception:   # noqa: BLE001
                card = None
            if card is None or card[1] <= card_before[1] - gives // 2:
                break
            sleep(model_evict.ROOM_POLL_S)
    # THE ROOM FIRST, AND WAITED FOR (München, 2026-11-26, the switch to query
    # mode at 10:44:41Z): the room for the 35B was asked while the embed mode's
    # batches still pinned their encoders — "10,172 MiB over the line", nothing
    # could give way, nothing said so — and the load went into the full card and
    # died for device memory 75.2 s later; the first question waited behind it
    # and the reload (48.9 s to its first word). Asked again until the room is
    # there, bounded — made for the operator's own switch whatever the run mode
    # (`make_room_for`: paused and seed-only make none for a preload, the fourth
    # read) — and never beside a call running: a question's load ahead makes its
    # own room, and one made beside it could unload what it just loaded. A load
    # in flight or the model there already: nothing to make
    room = None
    waited_busy = False
    until = clock() + room_wait_s
    while not _stop.is_set() and not newer():
        if not resident.node_embeds():
            # INTO A MODE THAT DOES NOT EMBED the old mode's pins hold nothing
            # back: the idle ones go now, a batch's as it ends (RULE 1) — not
            # PIN_IDLE_S and a beat later. Read at each ask (unread: embedding)
            try:
                _release_idle_pins(time.time() + PIN_IDLE_S)
            except Exception:   # noqa: BLE001 — they go by themselves at the beat
                pass
        try:
            ids = model_load.loaded_models(server)
            if (ids is not None and new in ids and new not in model_load.parked(server)) \
                    or model_load.in_flight(server, new):
                room, waited_busy = None, False
                break
            if busy():
                # A CALL RUNNING: no room made beside it, and none made before it
                # trusted after it — its own cold load may take what was freed,
                # and the load below goes with the cold-load hook off (the sixth
                # read, run). Asked again once nobody is beside it: still there,
                # it costs one reading of the card
                waited_busy, room = True, None
                if clock() >= until:
                    break
                sleep(MODE_ROOM_POLL_S)
                continue
            waited_busy = False
            if room is None or room.fits is False:
                room = model_evict.make_room_for(config.CHAT_URL, new, horizon=time.time(), page=True)
        except Exception:   # noqa: BLE001 — not told: the load goes as before
            room = None
            break
        if room.fits is not False:
            # THE ROOM MADE, AND STILL NOBODY BESIDE IT right before the load (the
            # fifth read, run: a question begun while the room was made took it, and
            # the load still went): a call begun meanwhile sends it round again and
            # the room is made again after it (the sixth read: the call's own load
            # may have taken it); one still running at the bound means no load
            if busy():
                waited_busy, room = True, None
                if clock() < until:
                    sleep(MODE_ROOM_POLL_S)
                    continue
            break
        # a refusal that unloaded or parked something has made what room it can:
        # asked again, it would stop again what the keeper loads back between asks
        if room.unloaded or room.parked or clock() >= until:
            break
        sleep(MODE_ROOM_POLL_S)
    gone = None if _stop.is_set() else stale()
    if _stop.is_set() or gone is not None or waited_busy or (room is not None and room.fits is False):
        # NO LOAD GOES: a room made by paging on an earlier ask is not left marked
        # as paged for the first question's load (the seventh read, run)
        model_evict.room_unused(config.CHAT_URL, new)
    if _stop.is_set():
        return out                        # the worker stops: the model loads at the first question
    if gone is not None:
        return said(gone)
    if waited_busy:
        return said(f"a call was still running on the card when the {room_wait_s:.0f} s wait ended; "
                    f"it loads at the first question")
    if room is not None and room.fits is False:
        log(f"{mode} mode: {new} not loaded now — no room on the card"
            + ("" if room.unloaded or room.parked else f" after {room_wait_s:.0f} s")
            + f" ({room.why}); it loads when there is room, or at the first question")
    else:
        try:
            if room is not None and room.fits:
                # made above: the cold-load hook does not make it again; its promise to the host ends here
                with model_evict.room_made(config.CHAT_URL, new):
                    llm.warm()
            else:
                llm.warm()                        # nothing made or told: the hook asks, as before
            # LOADED IS WHAT THE RUNNER LISTS: a load that failed (HTTP 500, out of
            # device memory) raises nothing from the warm (the fifth read, run)
            ids = model_load.loaded_models(server, 0.0)
            out["loaded"] = True if ids is None else new in ids
        except Exception as e:   # noqa: BLE001 — it loads at the first question
            log(f"{mode} mode: {new} did not load now ({type(e).__name__}: {str(e)[:200]}); "
                f"it loads at the first question")
    log(f"{mode} mode: {old} {'unloaded' if out['unloaded'] else 'was not loaded'}; "
        f"{new} {'loaded' if out['loaded'] else 'not loaded'}")
    return out


_profile_watch: list = []


def _say_profile() -> None:
    """ONE LINE when the node profile in force changes — above all when its
    mode suspends processing and when it lets it run again (operator,
    2026-11-02: "suspend processing during the quiet time frames"): "profile
    quiet: processing suspended until 08:00 (downloads, seeding and searches
    go on)". The gates themselves read it through `node_state.runs`."""
    from ..store import cpu_limit
    if not _profile_watch:
        _profile_watch.append(cpu_limit.Watch(_node_line("control")))
    try:
        _profile_watch[0].limit()
    except Exception:   # noqa: BLE001 — a log line never stops the round
        pass


def _note_pause_from_state(state: str) -> None:
    """Set `_paused` if the node's state says so, and NEVER clear it — see
    the comment at the call in `_stats_publisher`. Stopping late is the
    bug; resuming a round late is harmless, so this can only ever make the
    stop prompter, never make the node do work it was told not to."""
    if not fetch_switches.mode_fetches(state):           # paused, seed-only
        _paused.set()


#: the manifests whose run this process has settled for search (keyed by path)
_settled_for_search: set[str] = set()
SETTLE_BEAT_S = 60.0


def holds_vectors(collection) -> bool:
    lance = getattr(collection, "lance_dir", None)
    if not lance:
        return False
    if (Path(lance) / "chunks.lance").is_dir():
        return True
    from ..store import vector_parts         # a split store: any part with a table
    return bool(vector_parts.is_split(collection) and vector_parts.values(collection))


def _node_line(stage: str):
    """A logger for a node-level thread with no manifest of its own: the
    line on stdout, naming the collection in its message."""
    def log(m: str) -> None:
        db.say_line(f"{time.strftime('%H:%M:%S')} [node info:{stage}] {m[:500]}")     # one write: never run together
    return log


#: how long the exit waits for the shelf mover's copy to stop at its block
SHELF_STOP_WAIT_S = 30.0
#: how often the publisher looks for finished led parts (config.PUBLISH_BEAT_S)
PUBLISH_BEAT_S = config.PUBLISH_BEAT_S
#: the publisher's last pass per collection, for whoever asks; written by the
#: publisher thread, read by node show / the Library — a summary a pass, not telemetry per unit
_publish_state: dict[str, dict] = {}
#: the control row `publish:<collection>` in node.sqlite carries the same summary
PUBLISH_KEY = node_state.PUBLISHED_KEY
#: what the publisher said once per collection and will not repeat until it changes
_publish_said: dict[str, str] = {}


class _Until:
    """A stop that is also a deadline: `once` and `export` ask `is_set()`
    between units, so a pass yields at its budget and the next beat resumes
    (CLAUDE.md: a pipeline thread never waits without a bound).

    AND THE MODE (2026-10-23): `still()` says whether the work may go on —
    the node's mode still embeds, the collection is not paused. The beat
    asked it once, at its start, so a pass begun before the operator's
    seed-only went on embedding into the card they had asked for (München:
    the publisher pinned and embedded with pubmed's encoder at 13:03, the
    node seed-only since 12:25). Asked at most every STILL_S."""

    STILL_S = 5.0

    def __init__(self, deadline: float, stop: threading.Event,
                 still: Callable[[], bool] | None = None):
        self.deadline, self.stop, self.still = deadline, stop, still
        self._asked, self._ok = 0.0, True

    def is_set(self) -> bool:
        if self.stop.is_set() or time.monotonic() >= self.deadline:
            return True
        if self.still is not None and time.monotonic() - self._asked >= self.STILL_S:
            self._asked = time.monotonic()
            try:
                self._ok = bool(self.still())
            except Exception:   # noqa: BLE001 — unreadable: runs nothing, as everywhere
                self._ok = False
        return not self._ok


def _publish_pass(collection, codex, con, *, stop, log) -> dict:
    """One publisher pass over `collection` (app/share/contribute.py `once`,
    `build=False`): the open parts whose vectors this node holds — the
    embed stage's output under `embed = "p2p"`, and anything held before —
    bundled, through this node's own ladder, recorded in the coverage map
    and, where this node serves the collection, announced. No GPU beyond
    each bundle's sixteen challenge rows (09 §9.7)."""
    from contextlib import closing
    from ..engines import encoder_use
    from ..store import identity
    from ..bundles import keys as node_keys
    from ..share import contribute, coverage as cov, peers
    root = collections_mod.louise_root() / "collections"
    key = node_keys.load_signing_key()
    own = identity.own()
    recipe = collections_mod.recipe_for(collection)
    # the encoder is pinned while the pass embeds and restored when it ends
    # (app/engines/model_pins.py); a `worker ` holder, so a killed worker's is dropped at boot
    holder = f"{model_pins.WORKER}publisher {collection.name}"
    embed, _before_write = encoder_use.callables(codex, recipe, root=root, name=collection.name, stop=stop,
                                                 holder=holder, log=log)
    now = time.time()
    # 04 §4.2: announced only where it is served — the file shares and the mode seeds
    from ..share import precision as precision_mod
    serving = precision_mod.shares(collection) and \
        node_state.runs(node_state.worker_state(), node_state.SEED)
    # A FROZEN collection bundles only its parts still current upstream (04
    # §4.3, §4.5, amended 2026-11-07): judged against the newest snapshot it
    # has read (app/share/frozen.py); not frozen, nothing is filtered
    from ..hold import collection as col
    from ..share import frozen as frozen_mod, seeder
    aligned = frozen_mod.alignment_for(root, collection,
                                       seeder.current_snapshot(col.shard_dir_of(root, collection.name)))
    with closing(peers.connect()) as node_con:
        live = cov.live_peers(codex, node_con, now=now, own_key=own,
                              own_benchmarks=cov.own_benchmarks(root, collection.name, codex, own))
        try:
            return contribute.once(
                root, collection.name, codex, key=key, own_key=own, embed=embed,
                vectors_for=lambda ids: embeddings.vectors_by_chunk_id(ids, collection=collection),
                held_books=lambda ids: embeddings.books_with_vectors(ids, collection=collection),
                write=None, live=live, con=con, node_con=node_con, now=now, stop=stop, log=log,
                batch=config.EMBED_SLICE_CHUNKS, serving=serving, collection=collection, build=False,
                parts=aligned.shard if aligned is not None else None)
        finally:
            encoder_use.release(holder)


def _publisher_beat(budget_s: float | None = None) -> dict[str, dict]:
    """One beat of the publisher: every SHARED public collection this worker
    runs (holds the lock of), where the mode embeds, gets a pass bounded by
    `budget_s`. Shared, not "p2p": `share` says what the node makes
    available — every embedding it holds, as bundles, whatever `embed`
    says (07 §7.8; a node whose embed is off still bundles what an archive
    or an earlier run gave it) — and `p2p` only adds the build, which is the
    embed stage's. So the parts a night under p2p finished at 05:58 leave
    at 06:00 under on-demand, not at the next night's flip (the node's
    choice, 2026-10-19). Returns the passes made, by collection. Never
    raises; a refusal or a deferral is said once per collection."""
    from contextlib import closing
    from ..store import at_work
    from ..hold import embedder as emb
    from ..share import contribute, counting
    budget_s = config.PUBLISH_BUDGET_S if budget_s is None else budget_s
    done: dict[str, dict] = {}
    try:
        mode = node_state.worker_state()
        if not node_state.runs(mode, node_state.EMBED):
            return done
        collections = collections_mod.load_all()
        paused = node_state.paused_collections()
    except Exception:   # noqa: BLE001 — the next beat
        return done
    for c in collections:
        if _stop.is_set():
            break
        # the operator has not paused it (whether the node runs it — its lock
        # held here — is asked below, by the unit, after it is registered)
        if c.name in paused or c.name not in _locks:
            continue
        codex = getattr(c, "codex", None)
        if codex is None or getattr(codex, "privacy", "public") != "public":
            continue
        from ..share import precision as precision_mod
        if not precision_mod.shares(c):
            continue                         # 04 §4.2: nothing leaves a node that does not serve it,
            #                                  nor one whose space is below half precision (2026-12-06)
        # A UNIT INTO A COLLECTION THE NODE RUNS (app/store/at_work.py `unit`): the lock
        # was asked above, once; a pass lasts up to its budget, and the
        # retirement waited for nothing of this thread — the lock went while
        # the pass bundled. Registered, THEN asked
        with at_work.unit(c.name, "its publish pass") as mine:
            if not mine:
                continue
            con = None
            try:
                con = db.connect(c)

                def say(m: str, _con=con) -> None:
                    db.log_event(_con, "info", "share", m[:500])
                def still(_name=c.name) -> bool:
                    return (node_state.runs(node_state.worker_state(), node_state.EMBED)
                            and _name not in node_state.paused_collections()
                            and at_work.held(_name))       # its retirement ends the pass at its next ask
                out = _publish_pass(c, codex, con, stop=_Until(time.monotonic() + budget_s, _stop, still),
                                    log=say)
                _publish_state[c.name] = {
                    "at": time.time(), "snapshot": out.get("snapshot_id"), "peers": out.get("peers"),
                    "probed": out.get("probed", 0), "bundled": len(out.get("held", [])),
                    "awaiting": len(out.get("awaiting", [])), "left_to_fetch": len(out.get("left_to_fetch", [])),
                    "accepted": len(out.get("accepted", [])), "refused": len(out.get("refused", [])),
                    "announced": out.get("events", 0), "interrupted": bool(out.get("interrupted"))}
                # the last pass, for `node show` in another process (app/node/node_show.py):
                # a summary a pass, in the node's store
                try:
                    with closing(node_state.connect()) as ncon:
                        db.set_control(ncon, f"{PUBLISH_KEY}{c.name}", json.dumps(_publish_state[c.name], sort_keys=True))
                except Exception:   # noqa: BLE001 — telemetry
                    pass
                _publish_said.pop(c.name, None)
                done[c.name] = out
                if out.get("bundles") or out.get("refused"):
                    say(f"[{c.name}] publish: {len(out['held'])} part(s) bundled from vectors held here, "
                        f"{len(out['accepted'])} accepted, {out['events']} announced, {len(out['refused'])} refused; "
                        f"{len(out['awaiting'])} led part(s) await the embed stage, "
                        f"{len(out['left_to_fetch'])} left to the fetch"
                        + (" — interrupted at the budget, resumes next beat" if out.get("interrupted") else ""))
            except (contribute.ContributeRefused, emb.GateDeferred, counting.CoverageUnknown) as e:
                if _publish_said.get(c.name) != str(e) and con is not None:
                    _publish_said[c.name] = str(e)
                    db.log_event(con, "info", "share", f"[{c.name}] publish: not this beat — {e}"[:500])
            except Exception as e:   # noqa: BLE001 — one collection, not the thread
                why = f"{type(e).__name__}: {e}"
                if _publish_said.get(c.name) != why:
                    _publish_said[c.name] = why
                    _node_line("publish")(f"{c.name}: pass failed: {why}")
            finally:
                if con is not None:
                    con.close()
    return done


def _publisher() -> None:
    """07 §7.8 "all p2p": "embeds the parts rendezvous gives this node, with
    the cascade, and publishes as it goes". The embed stage does the first
    (`_backfill_rows` under "p2p", app/share/leading.py); this thread does
    the second, for every SHARED collection whatever its embed mode: every
    PUBLISH_BEAT_S, where the mode embeds, the open parts whose vectors
    this node holds are bundled and announced (`_publish_pass`), one
    collection at a time, each pass bounded by PUBLISH_BUDGET_S and
    resumable. Its own thread: a pass reads parts and
    hashes bundles for minutes, and would idle a pipeline thread or the
    GPU loop (scheduling.md §1). Until 2026-10-19 publishing was the
    `share contribute` command's alone, which needs the collection's
    writer lock — the lock this worker holds for as long as it runs the
    collection — so a node could publish only with the collection paused."""
    while not _stop.wait(PUBLISH_BEAT_S):
        try:
            _publisher_beat()
        except Exception:   # noqa: BLE001 — never the thread
            pass


#: paused collections whose kept statements this process re-checked for search
_rechecked_paused: dict[str, dict[str, str]] = {}


def _settle_runs_for_search() -> None:
    """03 §3.3: a kept statement is re-checked once per process before the
    vector leg relies on it, and the re-check ran only inside the embed
    path. A collection that holds vectors and does not embed here — every
    peer that imports bundles and spends nothing on embedding — never had
    it, and its vector leg was withheld for the life of the process (the
    node, after taking in the second peer's bundles, 2026-10-07). This
    thread settles the run of every version-3 collection holding vectors
    once, through the same `embed_allowed` the embed path calls (cached,
    locked, logged; never raises), and retries a deferral at its next beat.
    Its own thread: a re-check embeds sixteen texts, and a new run the
    whole set."""
    from ..store import at_work
    from ..engines import run_check
    while not _stop.wait(SETTLE_BEAT_S):
        try:
            collections = collections_mod.load_all()
        except Exception:   # noqa: BLE001 — the next beat
            continue
        # the pins of embed stages past their idle boundary, back to their
        # state before; what dead holders left; a failed restore, retried
        # (app/engines/model_pins.py)
        try:
            _release_idle_pins()
            with _pins_lock:
                live = set(_pins)
            model_pins.reconcile(live=live, own_idle_s=PIN_IDLE_S)
        except Exception:   # noqa: BLE001 — never the thread
            pass
        # and each beat, the embedders no held collection names (a removal
        # made while the worker was down, a model loaded by hand)
        try:
            gone = _sweep_unheld_embedders(collections)
            if gone:
                _node_line("control")(f"embedder(s) {', '.join(gone)} unloaded: named by no "
                                      f"held collection")
        except Exception:   # noqa: BLE001 — never the thread
            pass
        # A SETTLE SERVES SEARCH, so it runs in every mode but the node's
        # PAUSE — `node pause` or seed-only, the modes that fetch nothing
        # (`_looks_held`, 16138515): there the encoder is not loaded for it
        # (operator, 2026-10-23: the node suspended because the operator
        # needs the GPU). Download only is QUERY MODE's run mode
        # (app/store/node_mode.py QUERY_RUN): held to EMBED here, as it was, no
        # start re-checked a kept statement there, and the web withheld
        # every vector leg for the whole of query mode (the node, 2026-12-09
        # 19:47Z, deploy 656832ab: pubmed and wikidata on the text leg alone).
        # Nor for a collection the node has paused.
        # The vector leg of an unsettled collection waits; search answers
        # from its other legs meanwhile. The node's MODE alone, not the
        # profile's: a settle serves searches, and a profile never limits a
        # query (decision 6) — a worker restarted in a quiet window would
        # otherwise answer without its vector leg until the window ended.
        try:
            settles = node_state.mode_runs(node_state.worker_state(), node_state.FETCH)
            paused = node_state.paused_collections()
        except Exception:   # noqa: BLE001 — unreadable: runs nothing, as everywhere
            settles, paused = False, set()
        if not settles:
            continue
        for c in collections:
            if _stop.is_set():
                return
            key = str(getattr(c, "manifest_path", c.name))
            if not run_check.applies(c) or not holds_vectors(c):
                continue
            if c.name in paused or not at_work.held(c.name):
                # PAUSED, STILL SEARCHED: its kept statements re-checked read
                # only, nothing gated or written (`run_check.recheck_paused`);
                # once per process, a deferral asked again at the next beat.
                # AND ONE A `hold` COMMAND HOLDS (not paused: the worker stood
                # aside for its write lock, 07 §7.7): the same read-only
                # look, its lock never asked for — it was settled here, written
                # under the command's lock (2026-12-19)
                # A VERDICT, held or not, once per process and run heard; a
                # DEFERRAL (raised: the encoder away, the re-check
                # inconclusive) asked again at the next beat
                if run_check.paused_verdict_due(c, _rechecked_paused.get(key)):
                    try:
                        _rechecked_paused[key] = run_check.recheck_paused(
                            c, stop=_stop.is_set,
                            log=lambda m, n=c.name: _node_line("control")(f"{n}: {m}"),
                            because=("the collection is paused" if c.name in paused
                                     else "a command holds the collection"))
                    except Exception:   # noqa: BLE001 — a deferral: the next beat
                        pass
                continue
            if key in _settled_for_search:
                # SETTLED ONCE, AND STILL HELD TO THE RUNS HEARD SINCE (the seventh
                # read, run): with embed producers — the node's setting — the
                # round's `_settle_the_run` never runs, so a run a question heard
                # first, or a look that did not settle, was never looked at again
                # for a collection with nothing to embed (one on `off`). Looked
                # at here when its verdict is outdated or its gate test OPEN: a
                # dictionary lookup each beat otherwise, no connection opened
                if not _settle_wanted(c):
                    continue
                # A UNIT INTO A COLLECTION THE NODE RUNS (app/store/at_work.py `unit`,
                # here and below): this thread asked "paused?" and nothing
                # else, so a collection a `hold` command held — not paused —
                # was settled under that command's lock, its connection made
                # the manifest of one being made, and the retirement waited
                # for nothing of this thread. Registered, THEN asked
                with at_work.unit(c.name, "its run's settling") as mine:
                    if not mine:
                        continue
                    con = None
                    try:
                        con = db.connect(c)
                        _settle_the_run(con, c)
                    except Exception:   # noqa: BLE001 — one collection, not the thread
                        pass
                    finally:
                        if con is not None:
                            con.close()
                continue
            if _endpoint_busy_holds(c):
                continue            # held as busy by the embed stage: asked when the hold ends
            with at_work.unit(c.name, "its run's settling") as mine:
                if not mine:
                    continue
                con = None
                try:
                    con = db.connect(c)
                    if run_check.embed_allowed(con, c, stop=lambda n=c.name: _stop.is_set() or not at_work.held(n)):
                        _settled_for_search.add(key)
                        # the settle loaded the embedder: a collection on `off`
                        # does not preload it, and it stays until LocalAI needs
                        # the space (2026-11-08: nothing unloaded for being idle)
                        _release_embedder(c, con, reason="the start-up run check")
                except Exception:   # noqa: BLE001 — one collection, not the thread
                    pass
                finally:
                    if con is not None:
                        con.close()


#: how long a stopping worker waits for the resident keeper to give its pins
#: back (each unpin is bounded by model_pins.CALL_TIMEOUT_S); one it did not
#: finish is restored by the next boot's reconcile
RESIDENT_STOP_WAIT_S = 30.0


def _served_now(collections) -> list:
    """The collections the worker serves, of `collections`: those its boot
    check did not refuse (the live set `_publish_collections` keeps) and
    `node pause <collection>` has not paused."""
    with _live_lock:
        live = set(_live_collections)
    try:
        paused = node_state.paused_collections()
    except Exception:   # noqa: BLE001 — unreadable: none known paused
        paused = set()
    return [c for c in collections if (not live or c.name in live) and c.name not in paused]


def _resident_keeper() -> None:
    """THE RESIDENT SET, preloaded (app/engines/resident.py; a trial, operator
    2026-11-08: "keep every model Ask uses resident on the card"; preloaded,
    not pinned: the reclaimer evicts the least-recently-used model when
    space is claimed; within the budget the set fits under the reclaimer's
    line with a measured working margin, amended 2026-11-08). One beat at
    once — a booted worker loads what the set lacks — and every
    SETTLE_BEAT_S after, on its own thread: a run check on the settle
    thread can embed a whole set for minutes, and an
    evicted model is loaded again within a beat of the card having room
    for it. The loads it starts run on a thread of their own, one at a time
    (`resident._warm_all`). Each collection's embed mode is read as
    `_release_embedder` reads it — the Library's override, else the file —
    over this thread's own manifest connections, keyed by path (SQLite is
    thread-affine; caches key on physical identity). A stopping worker
    forgets the set, so a load behind its last beat makes no other; it
    pins nothing, so there is nothing to give back."""
    cons: dict[str, object] = {}

    def embed_mode(c) -> str:
        key = str(c.manifest_path)
        con = cons.get(key)
        if con is None:
            try:
                con = cons[key] = db.connect(c, make=False)    # a reader: it makes no manifest
            except Exception:   # noqa: BLE001 — the file's word then
                return _effective_embed_mode(c)
        return _effective_embed_mode(c, con)
    try:
        while not _stop.is_set():
            try:
                collections = collections_mod.load_all()
                # a handle is to the FILE it opened: one whose collection left,
                # or whose manifest was made again at its path, is closed
                # (`db.stale`, 2026-12-19) and opened when next asked
                paths = {str(c.manifest_path): c for c in collections}
                for stale in [k for k, kept in cons.items() if k not in paths or db.stale(kept, paths[k])]:
                    try:
                        cons.pop(stale).close()
                    except Exception:   # noqa: BLE001
                        cons.pop(stale, None)
                resident.beat(_served_now(collections), embed_mode=embed_mode, stop=_stop.is_set)
            except Exception:   # noqa: BLE001 — never the thread; the next beat
                pass
            try:
                # a voice with no encoding under this engine and this clip is
                # pinged once, off this thread (app/ask/voice_ping.py)
                from ..ask import voice_ping
                voice_ping.beat(preloads=resident.preloads()[0], question=resident._question_now,
                                stop=_stop.is_set, say=model_pins.node_event)
            except Exception:   # noqa: BLE001 — never the thread; the next beat
                pass
            if _stop.wait(SETTLE_BEAT_S):
                break
    finally:
        try:
            resident.clear()
        except Exception:   # noqa: BLE001 — the process ends anyway
            pass
        for con in cons.values():
            try:
                con.close()
            except Exception:   # noqa: BLE001
                pass


def _gossip_beat(collections, con) -> None:
    """04 §4.2: this node's digest once an hour to its neighbours and the
    peer list — and at once to one not yet sent to; events received
    forwarded once (9c); every byte drawn from the UP bucket first, and a
    stop ends the round. `con` is None when the node holds nothing: the
    line goes to stdout alone (there is no event table to keep it in)."""
    def log(m: str) -> None:
        if con is not None:
            db.log_event(con, "info", "share", m[:500])
        else:
            print(f"{time.strftime('%H:%M:%S')} [node info:share] {m[:500]}", flush=True)
    try:
        from app.share import gossip as share_gossip
        share_gossip.beat(collections, stop=_stop, log=log)
    except Exception:   # noqa: BLE001 — telemetry must never kill the worker
        pass


def _stats_publisher() -> None:
    from ..acquire import seeding
    con = None          # state/node.sqlite (`db.control`) — this thread's own
    node_con = None     # state/node.sqlite — this thread's own (SQLite is thread-affine)
    seed_cons: dict[str, object] = {}
    while not _stop.wait(STATS_PUBLISH_INTERVAL_S):
        try:
            collections = collections_mod.load_all()
            # Evict BEFORE the empty guard: this thread keeps its own
            # connection map, so a retired collection's write-capable
            # handle (and its -wal/-shm) stayed open until the process
            # exited — on a manifest the node had stopped touching and, on
            # this deployment, was about to delete.
            # ...and a handle kept by NAME outlived the manifest it opened: a
            # collection forgotten and made again under the name, or one whose
            # manifest a carry replaced, was seeded from the file that left.
            # `db.keep_open` (2026-12-19): closed where the collection left or
            # its file is another; opened where a manifest is there — NEVER
            # MADE here: a paused collection with no manifest yet
            # (`_unborn_paused`), one a maker holds, one forgotten since the
            # list was read are not seeded this beat, and none of them ends
            # the beat of the others. The main loop makes a manifest, after
            # asking who holds the collection (`_sync_collections`)
            db.keep_open(seed_cons, collections)
            if not collections:
                # A NODE THAT HOLDS NOTHING STILL SPEAKS: its digest is how a
                # peer learns it exists and where to send its own (04 §4.2).
                # The second peer, fresh, stayed silent here (2026-10-07):
                # nobody heard of it, so nobody's digest named it a swarm.
                _gossip_beat([], None)
                continue
            if con is None:                   # the node's telemetry: state/node.sqlite
                con = db.control()
            db.publish_worker_stats(con, stats.recorder().snapshot())
            # pinned now, left pinned, failed calls (app/engines/model_pins.py)
            db.publish_model_pins(con, model_pins.counters())
            # SEEDING lives on this thread: it is telemetry-shaped work
            # (start published torrents, gate on the worker state, credit
            # uploaded bytes to the UP bucket, publish the table) and the
            # pipeline threads never touch it — per-collection connections
            # are this thread's own (SQLite is thread-affine), opened above.
            if node_con is None:
                node_con = node_state.connect()
            # A PAUSE IS SEEN WITHIN ONE BEAT, not one main-loop round. The
            # main loop sets `_paused` once per round, and nothing inside a
            # round checks it — an embed stream runs 120 s, a bundle inbox
            # import is unbounded, a local genesis pass holds ~300 s — so a
            # fetch kept downloading for minutes after the operator clicked
            # seed-only (at the incident's 4.4 MB/s, ~1.3 GB per 5 minutes).
            #
            # SET ONLY, NEVER CLEAR. Stopping late is the bug; resuming a
            # round late is harmless. So the main loop stays the sole owner
            # of the resume path — clearing `_paused` and re-arming the
            # fetches a pause aborted — and this thread only makes the stop
            # prompt. It can never make the node do work it was told not to.
            #
            # From state/node.sqlite, where the main loop reads it too
            # (`_control_state_for_beat`) — and so does the seeder's gate
            # below, which used to read `load_all()[0]`'s manifest and so
            # obeyed the Library while the main loop, reading its filtered
            # first collection, did not.
            beat_state = _control_state_for_beat(node_con)
            if beat_state is not None:
                _note_pause_from_state(beat_state)
            try:
                # 04 §4.3: the members of every shared collection's current
                # snapshot, published to the seeder below and announced (9b)
                from app.acquire import transport_torrent as _tt
                from app.share import gossip as share_gossip, seeder as share_seeder
                share_seeder.sync(collections, seed_cons, con,
                                  node_state.worker_state(node_con),
                                  session=_tt.get_session() if _tt._session is not None else None,
                                  port=share_gossip.own_port(),     # [node] address's, as peers reach it
                                  peer_port=share_gossip.peer_port(),   # the swarm's, for its key
                                  log=lambda m: db.log_event(con, "info", "share", m[:500]))
            except Exception:   # noqa: BLE001 — telemetry must never kill the worker
                pass
            _gossip_beat(collections, con)
            seeding.tick(collections, seed_cons, con,
                         node_state.worker_state(node_con))
            db.publish_worker_rates(con, get_manager().rates())
            # `collections`, not `all_collections`: that name is not bound
            # here, so this raised NameError every beat, the except below
            # swallowed it, and the fair-share lines never reached the log
            _read_engine_counts(con)
            _log_shares(con, [c.manifest_path for c in collections])
            # an idle parse pool gives its memory back (app/engines/parallel.py
            # release_idle; München 2026-10-28: 10.8 GiB held through a pause)
            released = parallel.release_idle(config.PARSE_IDLE_RELEASE_S)
            if released:
                db.log_event(con, "info", "sched",
                             f"parse pool released: {released} children idle "
                             f"{config.PARSE_IDLE_RELEASE_S:.0f} s; the next parse starts a fresh pool")
        except Exception:   # noqa: BLE001 — telemetry must never kill the worker
            pass
    for c_con in seed_cons.values():
        c_con.close()
    if con is not None:
        con.close()
    if node_con is not None:
        node_con.close()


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
        while not _stop.is_set():
            try:
                if time.time() - swept > JOB_SWEEP_S:
                    jobs.sweep(con)
                    swept = time.time()
                done = jobs.run_next(con, node_state.worker_state(con),
                                     log=lambda m: print(m, flush=True))
            except sqlite3.Error:
                _stop.wait(JOB_POLL_S)
                continue
            except Exception:                           # noqa: BLE001
                # the thread must outlive what it runs, or no job runs again
                print("[error:jobs] node: " + traceback.format_exc()[:1500], flush=True)
                _stop.wait(JOB_POLL_S)
                continue
            if done is None or done.state == jobs.QUEUED:
                _stop.wait(JOB_POLL_S)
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
    threading.Thread(target=memory_trace.watch, args=(_stop, config.louise_root() / "state"),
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
    _publish_collections(all_collections)

    for c in all_collections:
        db.log_event(cons[c.name], "info", "worker", "worker started")
        db.ensure_browse_index(cons[c.name])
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
    threading.Thread(target=_stats_publisher, name="stats-publisher",
                     daemon=True).start()
    # the card's record, second by second (app/rage/card_record.py): its busy
    # time from the GPU probe, the gates' served time, the gaps. Telemetry
    # on its own thread; nothing to record without a probe
    if config.GPU_PROBE_URL:
        card = card_record.CardRecorder(config.GPU_PROBE_URL, card_record.directory())
        threading.Thread(target=card.run, args=(_stop,), name="card-record",
                         daemon=True).start()
    # the vector index maintainer: its own thread, so an hour-long build or
    # a compaction never idles a pipeline thread or the GPU loop
    threading.Thread(target=_index_maintainer, name="index-maintainer",
                     daemon=True).start()
    # the fetches a question asks for (app/ask/history.py): first in line
    threading.Thread(target=_history_server, name="history-requests", daemon=True).start()
    # the annotations collections' derived state: the workspaces a stopped
    # create left, and a large snapshot's claim index (`_claim_index_keeper`)
    threading.Thread(target=_claim_index_keeper, name="claim-index", daemon=True).start()
    # the update by cadence, at night, one collection at a time (`_update_keeper`)
    threading.Thread(target=_update_keeper, name="update-keeper", daemon=True).start()
    # the work the web queues because it holds no private key (app/node/jobs.py);
    # what a stopped worker left running is queued again first
    requeued = jobs.requeue_running(node_con)
    if requeued:
        print(f"[info:jobs] node: job(s) {requeued} interrupted by the last stop "
              f"are queued again", flush=True)
    # deposit writes queued by the LocalAGI routes (app/node/jobs.py DEPOSIT): their
    # own thread, so an agent's memory never waits behind a create
    from . import jobs as jobs_mod
    threading.Thread(target=jobs_mod.serve_deposits, args=(_stop,),
                     kwargs={"log": lambda m: print(m, flush=True)},
                     name="deposits", daemon=True).start()
    # any command POSTed to its route (07 §7.4, app/surfaces/api_commands.py): one at
    # a time, on a thread of its own — a records build must not hold a create
    command_thread = threading.Thread(target=jobs_mod.serve_commands, args=(_stop,),
                                      kwargs={"log": lambda m: print(m, flush=True)},
                                      name="commands", daemon=True)
    command_thread.start()
    # a deposit collection's URL sources (06 §6.7): their own thread, since a
    # sitemap is many pages and a clone takes minutes
    from ..hold import sources as sources_mod
    threading.Thread(target=sources_mod.serve, args=(_stop,),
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
    threading.Thread(target=question_card.watch, args=(_stop.is_set,), name="question-watch",
                     daemon=True).start()
    # MADLAD's slots, the platform file's `[translate] slots` (app/engines/translate_slots.py)
    from app.engines import translate_slots
    threading.Thread(target=translate_slots.reconcile, args=(_stop.is_set,),
                     kwargs={"log": model_pins.node_event, "sleep": _stop.wait},
                     name="translate-slots", daemon=True).start()
    try:
        model_pins.reconcile(boot=True)
    except Exception:   # noqa: BLE001 — a safeguard, never a boot blocker
        pass
    # ONE CHAT MODEL ON THE CARD AT A TIME (operator, 2026-12-14): the served
    # file of each chat model platform.toml names, a line for any outside the
    # group (app/engines/chat_group.py); off the boot's thread, an HTTP read each
    from app.engines import chat_group
    threading.Thread(target=chat_group.say_outside, args=(_node_line("models"),),
                     name="chat-group", daemon=True).start()
    # the runs of collections that hold vectors and do not embed here,
    # settled for search (03 §3.3; `_settle_runs_for_search`)
    threading.Thread(target=_settle_runs_for_search, name="settle-runs", daemon=True).start()
    # every model Ask uses, preloaded and not pinned (app/engines/resident.py; a
    # trial, operator 2026-11-08)
    resident_thread = None
    if os.getenv("LOUISE_RESIDENT", "1") != "0":
        resident_thread = threading.Thread(target=_resident_keeper, name="resident", daemon=True)
        resident_thread.start()
    # 07 §7.8 "all p2p", the publishing half: the open parts whose vectors
    # this node holds, bundled and announced as the embed stage finishes
    # them (`_publisher`); its own thread, a pass is minutes of IO and hashing
    threading.Thread(target=_publisher, name="publisher", daemon=True).start()
    # 07 §7.8 `state`, the bytes (operator, 2026-12-07, "C"): an offline
    # collection's folder to the archive root and back, a box's indexes
    # pruned, in the background (app/hold/shelf_mover.py); its own thread, a move
    # is minutes to hours of copying, one collection at a time
    from ..hold import shelf_mover
    shelf_thread = threading.Thread(target=shelf_mover.loop, args=(_stop, _node_line("shelf")),
                                    name="shelf-mover", daemon=True)
    shelf_thread.start()
    # 03 §3.2: the plan, once per cadence per collection, in a child process,
    # one at a time (app/node/scheduled_checks.py)
    from . import scheduled_checks
    check_thread = threading.Thread(target=scheduled_checks.loop, args=(_stop, _node_line("check")),
                                    name="scheduled-checks", daemon=True)
    check_thread.start()
    from ..share import transport as share_transport
    threading.Thread(target=share_transport.loop, args=(_stop,),
                     kwargs={"log": lambda m: print(f"{time.strftime('%H:%M:%S')} [node info:share] {m}", flush=True),
                             # record shards promoted: a plain scan, at once (9f)
                             "on_promoted": lambda name: _request_discovery(name, "members promoted",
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
    _sync_frozen(node_con)
    with _frozen_lock:
        _catch_up_owed.clear()              # a boot is no unfreeze: the startup discovery runs anyway
    # restart = new documents are considered. With pipeline threads this is
    # QUEUED rather than run here: scanning five collections serially before
    # the loop starts meant nothing processed at all until the slowest scan
    # finished (minutes, at 19M-document collections).
    for c in all_collections:
        if pipeline:
            _request_discovery(c.name, "startup")
        else:
            _discover(cons[c.name], c, "startup")

    last_discover = _last_discover
    last_discover.update({c.name: time.time() for c in all_collections})
    last_idle_log: dict[str, float] = {}
    # THE NODE'S OWN LOG AND TELEMETRY: state/node.sqlite (`db.control`;
    # operator, 2026-11-28, choice A) — never the first collection's
    # manifest, which a damaged header (EUR-Lex5.next's) took down with it
    control_con = db.control()
    _main_loop_live.set()

    while not _stop.is_set():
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
                _sync_model_pass(active)
            except Exception as e:   # noqa: BLE001 — never the round's end
                print(f"[warn:read] the model pass was not synced: {type(e).__name__}: {e}", flush=True)
            # the frozen set, once a round, as the pause is (07 §7.3 `node freeze`)
            _sync_frozen(node_con)
            _finish_completed_acquires(cons, all_collections, last_discover,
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
            _apply_embedding_choice(_apply_node_mode(node_con), all_collections, cons)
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
                _paused.set()       # pipeline threads idle at the same gate
                time.sleep(2)
                continue
            _paused.clear()
            # Re-arm the fetches a pause stopped, BEFORE the interval check
            # below — without pipeline threads, that check is what runs them.
            _rearm_paused_aborts(active, last_discover, pipeline, cons=cons, known=all_collections)
            # and catch up what a freeze held back, once it is lifted
            _catch_up_unfrozen(active, last_discover, pipeline, cons=cons)
            # and ask the origin again what it held back, where one asked
            _ask_again(active, node_con)
            # download/seeding only: fetching continues — the pipeline
            # threads still drain discovery requests, which is what starts a
            # fetch — and NOTHING reads what lands: the scan is owed
            # (`_scan_only`), rdf/fts stand down on their threads, and this
            # loop skips embed/genesis/bundles below
            if node_state.runs(state, node_state.PARSE):
                _acquire_only.clear()
                _owe_read_scans()
                # what landed, or was cut short, while nothing was parsed —
                # or while the collection itself was paused
                _request_owed_scans(active, {c.name for c in all_collections}, pipeline,
                                    cons, last_discover)
            else:
                _acquire_only.set()
            if pipeline:
                # after the pause gate: a paused worker starts no threads,
                # and running ones idle on _paused
                _sync_pipeline_threads(active)
            any_work = False
            for collection in active:
                if _stop.is_set():
                    break
                con = cons[collection.name]
                if (config.DISCOVER_INTERVAL_MIN > 0 and
                        time.time() - last_discover.get(collection.name, 0.0)
                        > config.DISCOVER_INTERVAL_MIN * 60):
                    if pipeline:
                        _request_discovery(collection.name, "interval")
                        # stamped at REQUEST time so a long scan cannot
                        # queue a second request behind itself
                        last_discover[collection.name] = time.time()
                    else:
                        _discover(con, collection, "interval")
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
            if producers_enabled(pipeline):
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
            if manifest_contended(e):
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
    _main_loop_live.clear()         # the beat stands down with the loop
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
    return 130 if _stop.is_set() else 0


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
    threading.Thread(target=oom_hold.watch, args=(_stop, _on_oom_kill), name="oom-watch", daemon=True).start()
    # ...and the watcher that makes a collection yield BEFORE the kernel acts
    threading.Thread(target=memory_yield.watch, args=(_stop, _node_line("memory")),
                     name="memory-yield", daemon=True).start()
    # A BATCH IN FLIGHT SAYS ON WHAT (app/engines/pool_progress.py): which unit a stage
    # has been waiting on, how big, how long — once a minute, from here
    from ..engines import pool_progress
    threading.Thread(target=pool_progress.watch, args=(_stop, _node_line("pool")),
                     name="pool-progress", daemon=True).start()
    # ...AND A STAGE THAT MAKES NO PROGRESS SAYS SO (app/node/stage_progress.py): one
    # step that has not ended, or steps tried and none committing, for 30 min
    threading.Thread(target=stage_progress.watch, args=(_stop, _node_line("progress")),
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
    lock = _locks.pop(name, None)       # the node holds it only while it runs it; let go at the end
    threads: list[threading.Thread] = []
    pipe = _pipeline_threads.pop(name, None)
    if pipe is not None:
        pipe[1].set()
        threads.append(pipe[0])
    producer = _embed_producers.pop(name, None)
    if producer is not None:
        producer[1].set()
        threads.append(producer[0])
    _gone_event(name).set()             # scans and fetches stop at their next unit
    with _scan_lock:
        scan = _scan_threads.get(name)
    with _acquire_lock:
        fetch = _acquire_threads.get(name)
        # its archive fetch too (2026-12-19): told by the same event, and
        # never waited for — a shard still landing when the lock went
        archive = _archive_threads.get(name)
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
    with _scan_lock:
        late = [_scan_threads.get(name)]
    with _acquire_lock:
        late += [_acquire_threads.get(name), _archive_threads.get(name)]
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
    _gone.pop(name, None)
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


# ---- the one writer per collection (07 §7.7) -------------------------------
#: the write lock of every collection this worker runs, by name
_locks: dict[str, object] = {}
#: the lock of one the node runs no more and whose folder a job of this
#: process is removing (`retire_collection(keep=True)`, `let_go`): no unit
#: starts into it (it is out of `_locks`) and no other process takes it
_leaving: dict[str, object] = {}
_lock_nagged: dict[str, str] = {}


def _node_holds(name: str) -> bool:
    return name in _locks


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
    for name in list(_locks):
        if name not in live or name in paused:
            if name in live:
                _own_pause_event(name).set()   # told before the retirement: a fetch re-armed by the resume
            retire_collection(name)          # the end of its current unit first
            lock = _locks.pop(name, None)
            if lock is not None:
                lock.release()
    for name, c in live.items():
        if name in paused or name in _locks or name in _leaving:
            continue
        # A COLLECTION FORGOTTEN SINCE THIS ROUND'S LIST WAS READ: its folder is
        # gone, and taking its lock would make it again (`lock.take` creates the
        # state folder) — a stray <root>/<name>/state/ after `forget`, which
        # ends the pause LAST, so a round that read the list before the forget
        # and the pauses after it took the lock (staging of 3217a3cb, 2026-11-29)
        if not Path(c.manifest_path).parent.parent.is_dir():
            continue
        try:
            _locks[name] = lock_mod.take(Path(c.manifest_path).parent, name,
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
            ev = _own_pauses.get(name)
            if ev is not None and ev.is_set():
                _own_pauses.pop(name, None)
            _runs_again(name)
            _lock_nagged.pop(name, None)
        except lock_mod.Held as e:
            if _lock_nagged.get(name) != str(e) and cons and name in cons:
                _lock_nagged[name] = str(e)
                db.log_event(cons[name], "info", "worker",
                             f"collection {name!r} not run this round: {e}"[:500])
    return [c for c in collections if c.name in _locks]


def _release_locks() -> None:
    for name in list(_locks):
        _locks.pop(name).release()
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
