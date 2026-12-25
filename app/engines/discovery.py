"""Corpus discovery — idempotent per-collection sync against the manifest.

Cheap gate: (mtime, size) from the plugin's discover() pass. Only when that
changes do we call fetch() to hash content; only when the hash actually
differs do we reset downstream stage flags for that one document. A
no-change run is just a stat scan — discover() never touches file content.
"""
import contextlib
import dataclasses
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
import time
from typing import Any

from ..store import db
from ..plugins.base import DiscoverState, DocRef, ScanStopped
from ..plugins import cursor
from ..rage import rows as _rows
from ..rage import scan



def _clear_cursor_if_manifest_is_new(con, collection) -> bool:
    """Drop a scan cursor that has outlived its manifest.

    The cursor and the manifest are two halves of one fact — "these
    containers are already enumerated INTO THIS MANIFEST" — and nothing
    tied them together. They live in the same directory, so a manifest
    that is replaced while `state/` is kept leaves a cursor claiming work
    the new manifest never did, and every container it names is skipped as
    unchanged. Permanently: the skip writes no rows, so nothing ever
    disagrees with the cursor again.

    Found on the migrated pubmed collection, 2026-09-11: 150 containers of
    30,000 documents each — 4,500,000 documents, an exact round number
    because it is 150 whole files — were in the cursor and in neither the
    manifest nor any error log. The records build then ran against the
    short manifest and produced a SHARD that verified internally while
    being 11% incomplete, which is precisely the artefact docs/01 promise 8
    is about.

    One `LIMIT 1` read: an EMPTY manifest with a non-empty cursor is the
    signature, and it cannot be anything legitimate — a cursor is only
    ever written after rows were committed to the manifest beside it.
    """
    state_dir = collection.manifest_path.parent
    plugin = collection.plugin
    path = state_dir / f"{plugin}_scan_cursor.json"
    if not path.is_file():
        return False
    try:
        if con.execute("SELECT 1 FROM documents LIMIT 1").fetchone() is not None:
            return False
    except Exception:       # noqa: BLE001 — no documents table yet is "new"
        pass
    if not cursor.load(state_dir, plugin):
        return False
    cursor.clear(state_dir, plugin)
    db.log_event(con, "warn", "discover",
                 f"scan cursor for {plugin!r} named containers this manifest "
                 f"has no documents from — it outlived the manifest beside "
                 f"it. Cleared; this scan re-enumerates the whole corpus")
    return True


def _clear_cursor_if_relocated(con, collection, root) -> bool:
    """True when stored locators no longer live under the corpus root, in
    which case the scan cursor is dropped so discovery re-enumerates.

    Deliberately tolerant: a plugin whose locator is not a filesystem path
    under the root (or a collection with nothing discovered yet) simply
    reads as "not relocated" and nothing happens.
    """
    try:
        row = con.execute("SELECT path FROM documents "
                          "WHERE path IS NOT NULL LIMIT 1").fetchone()
    except sqlite3.Error:
        return False
    if row is None or not row["path"]:
        return False
    stored = str(row["path"])
    prefix = str(root)
    if stored.startswith(prefix):
        return False
    from ..plugins import cursor as scan_cursor
    scan_cursor.clear(collection.manifest_path.parent, collection.plugin)
    db.log_event(con, "info", "discover",
                 f"corpus moved (stored locators point outside {prefix}); "
                 f"scan cursor cleared so locators can be refreshed")
    return True


# Refs per manifest transaction. sync_collection used to run in autocommit
# — one transaction per row — and the "COMMIT every 2000" below it never
# fired because nothing had BEGUN one. Measured live on wikivec: 1.5 M rows
# in 1,083 s, almost all of it SQLite per-statement commit overhead (the
# same economics rdf batching fixed: each dirty page hits the WAL once per
# batch instead of once per row). An interrupted batch re-yields next scan
# — the cursor only advances past containers whose rows are committed.
DISCOVER_BATCH_REFS = 2000
# the unenumerable containers a scan's stats name (`stats["unenumerable"]`),
# beside their count: enough to act on, bounded for a run that fails whole
UNENUMERABLE_KEPT = 10


#: how often a scan says where it is, at most (operator, 2026-11-25: "Every
#: problem encountered with a collection must become a lesson learned
#: reflected in RAGE" — a scan of 970 k units was silent for up to 55 minutes)
SAY_EVERY_S = 60.0


def _span(seconds: float) -> str:
    return f"{seconds / 60:.0f} min" if seconds >= 90 else f"{seconds:.0f} s"


class _Progress:
    """A SCAN SAYS WHERE IT IS, one line every SAY_EVERY_S at most, in the
    collection's log. Three speakers, whichever has something to say:
    - the SOURCE (`DiscoverState.say`): the position of a walk that yields
      nothing while it runs;
    - the orchestrator (`refs`): the units taken and written so far;
    - a HEARTBEAT on a thread of its own, only when neither spoke for a whole
      period: a source that walks in silence and never calls `say` is still
      said to be walking. On another thread because telemetry is published
      by someone other than the thread doing the work (CLAUDE.md): the scan's
      own thread is inside the source's walk and cannot speak.
    A scan shorter than one period says nothing. The heartbeat prints the
    line (a manifest connection is its thread's alone); the two others write
    the collection's event as every scan line does."""

    def __init__(self, con, every_s: float | None = None) -> None:
        self.con = con
        self.every_s = SAY_EVERY_S if every_s is None else every_s
        self.t0 = self.last = time.monotonic()
        self.taken = 0
        self._owner = threading.current_thread()
        self._end = threading.Event()
        self._thread: threading.Thread | None = None
        self.counts: dict | None = None
        self.timing: dict = {}
        self.said: str | None = None         # the source's last word on where it is

    def tally(self) -> str:
        """What the batches so far did and where their write phase went:
        the split a slow scan is diagnosed by (München, 2026-12-18: the
        wikidata rescan's log said only "units taken"). Empty before the
        first batch."""
        c, t = self.counts, dict(self.timing)
        if not c:
            return ""
        what = ", ".join(f"{c.get(k, 0):,} {k}" for k in ("added", "changed", "relocated", "withdrawn",
                                                           "missing", "superseded"))
        if not t.get("statements"):
            return f"; {what}"
        return (f"; {what}; writes {t.get('statements', 0):,} statements in {t.get('write_s', 0.0):.1f} s, "
                f"lock waited {t.get('lock_s', 0.0):.1f} s, commits {t.get('commit_s', 0.0):.1f} s")

    def _line(self, message: str) -> None:
        text = f"corpus scan: {message}{self.tally()} ({_span(time.monotonic() - self.t0)} in)"
        if threading.current_thread() is self._owner:
            db.log_event(self.con, "info", "discover", text)
        else:
            who = getattr(self.con, "collection_name", "")
            print(f"{time.strftime('%H:%M:%S')} [{who + ' ' if who else ''}info:discover] {text}", flush=True)

    def _due(self) -> bool:
        now = time.monotonic()
        if now - self.last < self.every_s:
            return False
        self.last = now
        return True

    def source(self, message: Any) -> bool:
        """`DiscoverState.say`: the source's own word on where it is."""
        self.said = str(message)[:300]
        if not self._due():
            return False
        self._line(self.said)
        return True

    def always(self, message: Any) -> None:
        """`DiscoverState.log`: a line the source must not lose to the
        pace — why it waits or stops. Said now, and counted as said, so the
        heartbeat stays quiet behind it."""
        self.last = time.monotonic()
        self._line(str(message)[:300])

    def refs(self, taken: int, counts: dict) -> None:
        self.taken = taken
        self.counts = counts
        if taken % 512 == 0 and self._due():
            self._line(f"{taken:,} units taken so far, {counts['added']:,} new, {counts['changed']:,} changed")

    def _beat(self) -> None:
        while not self._end.wait(self.every_s) and self._owner.is_alive():
            if self._due():
                # the source's last word, if it gave one (a walk that says
                # where it is once per chunk file is still there, not silent)
                where = (f"last at: {self.said}" if self.said is not None else
                         "and the source has not said where it is (DiscoverState.say)")
                self._line(f"still walking; {self.taken:,} units taken so far, {where}")

    def __enter__(self) -> "_Progress":
        self._thread = threading.Thread(target=self._beat, name="scan-progress", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._end.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def sync_collection(con, collection, *, stop=None, adopt: bool = False,
                    wait_turn: bool | None = None) -> dict:
    """`_sync_collection` in its folder's turn (app/engines/scan_share.py,
    W1): a sister's scan of the same origin folder, in any process, is
    waited for and its hashes taken, never read again. Only a thread that may
    wait does (`wait_turn`; by default the scan thread's
    `scan_share.waiting()`, and an operator pass says True): any other caller
    — a round of the main loop, a request — finding the turn taken scans
    nothing now and DEFERS, as from a locked manifest: `interrupted` with its
    `busy`, no error, scanned again next time. A stop while waiting scans
    nothing either. `adopt` reads no bytes and takes no turn."""
    if adopt:
        return _sync_collection(con, collection, stop=stop, adopt=adopt)
    from . import scan_share
    wait = scan_share.may_wait() if wait_turn is None else bool(wait_turn)
    with scan_share.turn(collection, stop, wait=wait,
                         say=lambda m: db.log_event(con, "info", "discover", f"corpus scan {m}")) as t:
        if t.ours:
            return _sync_collection(con, collection, stop=stop, adopt=adopt)
    stats = {"seen": 0, "added": 0, "changed": 0, "missing_txt": 0, "secs": 0.0, "interrupted": True}
    if t.stopped:
        db.log_event(con, "info", "discover",
                     f"discovery interrupted (stop requested) while waiting for {t.holder} of the same "
                     f"origin folder — nothing scanned, resumes next scan {stats}")
    else:
        stats["busy"] = f"{t.holder} holds the origin folder's scan"[:200]
        db.log_event(con, "info", "discover",
                     f"corpus scan deferred: {t.holder} of the same origin folder runs; this one is not "
                     f"waited for here, and scans again next time, taking its hashes")
    return stats


def _sync_collection(con, collection, *, stop=None, adopt: bool = False) -> dict:
    """Enumerate the corpus and upsert what changed. Streams; commits every
    DISCOVER_BATCH_REFS refs and tells the plugin (DiscoverState.committed,
    on_commit) so its scan cursor can be saved as it goes. `stop` (an
    object with is_set(), e.g. the worker's SIGTERM event) ends the scan at
    the next ref: the batch so far is committed, the cursor covers exactly
    the containers whose rows are durable, and the result carries
    `interrupted=True` — the next scan resumes from there. Invariant 2: the
    resumable unit of a scan is one batch of refs.

    `adopt` is `louise dev carry --resign`'s and nothing else's (02 §2.4
    A1d): a document whose signature or locator moved takes the new ones as
    a fresh discovery would write them — `txt_hash` unset — and keeps every
    stage mark, because its text is provably the same text. Never fetches."""
    t0 = time.time()
    plugin = collection.plugin_instance()
    root = collection.corpus_dir
    if not root.is_dir():
        if getattr(collection, "slices", None) == ():
            # holds no slice (07 §7.8 `slices = []`): nothing was fetched,
            # so there is no origin yet and nothing to scan — not an error
            return {"seen": 0, "added": 0, "changed": 0, "missing_txt": 0,
                    "secs": 0.0}
        db.log_event(con, "error", "discover", f"corpus dir not found: {root}")
        return {"error": f"corpus dir not found: {root}"}

    # HAS THE CORPUS MOVED? Locators are absolute paths, and the scan cursor
    # is keyed on a container's BASENAME plus (mtime, size) — so a dataset
    # remounted somewhere else looks completely unchanged to it, every
    # container is skipped, and not one ref is emitted to carry the new
    # path. The stored locators then point at a mount that no longer exists
    # and every stage fails with FileNotFoundError.
    #
    # Observed live: renaming the genome collection's ZFS dataset blocked all
    # 17 of its documents, and rescanning did not help because the file
    # genuinely had not changed.
    #
    # One LIMIT 1 read answers it, so collections that have NOT moved pay a
    # single indexed row read and nothing else. Clearing the cursor is the
    # right hammer only here: re-enumeration is what regenerates the
    # locators, and the relocation branch below then updates them without
    # touching any stage flag (the bytes are the same bytes).
    _clear_cursor_if_relocated(con, collection, root)
    _clear_cursor_if_manifest_is_new(con, collection)

    state = DiscoverState(corpus_root=root,
                           state_dir=collection.manifest_path.parent,
                           snapshot=getattr(collection, "snapshot", None),
                           stop=stop)
    seen = 0
    # STREAMING with last-write-wins BY ORDER. A source may yield the same
    # uid more than once in one sweep (PubMed updatefiles revising a baseline
    # record; a delete tombstone after the record it retracts) — plugins
    # enumerate containers in sorted/chronological order, so applying refs in
    # arrival order gives the same final state the old buffered de-dup did:
    # the later ref hits the ordinary mtime/size→hash change gate and wins.
    # The buffer itself had to go: a cold-cursor scan of full PubMed is ~26M
    # refs — the "revisit at millions of records" moment the previous
    # docstring named, arrived. Progress commits as the scan streams, one
    # transaction per DISCOVER_BATCH_REFS, which makes an interrupted giant
    # scan resumable: rows written so far stand, and the plugin's cursor is
    # only advanced past containers whose rows are committed.
    counts = {"seen": 0, "added": 0, "changed": 0, "missing": 0,
              "container_errors": 0, "relocated": 0, "resigned": 0, "retired": 0,
              "superseded": 0, "withdrawn": 0, "hashes_taken": 0}

    withdraw = withdrawer(collection)
    # a manifest empty when the scan begins holds no row a new id supersedes
    superseded = con.execute("SELECT 1 FROM documents LIMIT 1").fetchone() is not None
    interrupted = False
    batch: list[DocRef] = []
    batch_uids: set[str] = set()
    with _Progress(con) as progress, _Pipeline(
            con, plugin, collection, counts, stop, state, withdraw=withdraw, adopt=adopt,
            superseded=superseded, timing=progress.timing) as pipe:
        state.say = progress.source
        state.log = progress.always
        refs = plugin.discover(state)
        try:
            for ref in refs:
                if stop is not None and stop.is_set():
                    interrupted = True
                    if hasattr(refs, "close"):
                        refs.close()
                    break
                uid = f"{ref.source_id}:{ref.native_id}"
                # A batch is decided against the manifest BEFORE its writes, so two
                # refs for one uid in the same batch (a PubMed revision following
                # its baseline record, a tombstone after the record it retracts)
                # would both plan as new. Flushing first keeps last-write-wins by
                # arrival order exact: the later ref sees the earlier one committed.
                if batch and (uid in batch_uids or len(batch) >= DISCOVER_BATCH_REFS):
                    if not pipe.submit(batch, batch_uids, wait=True):
                        interrupted = True      # stop arrived while the manifest was contended
                        batch = []
                        break
                    batch, batch_uids = [], set()
                batch.append(ref)
                batch_uids.add(uid)
                state.received = pipe.taken + len(batch)
                progress.refs(state.received, counts)
        except ScanStopped:
            # the stop heard INSIDE the source's walk (DiscoverState.stopped,
            # cursor.Progress), between two refs: the same end as a stop heard
            # at a ref, never a walk read as whole (what it did not reach is
            # not missing)
            interrupted = True
        if batch:
            # the tail (or the batch a stop request cut short): one attempt if
            # stopping — a contended manifest must not hold SIGTERM past its
            # grace; what is not committed is simply re-enumerated next scan
            if not pipe.submit(batch, batch_uids, wait=not interrupted):
                interrupted = True          # not committed: the next scan re-enumerates it
        if not pipe.finish():
            interrupted = True              # the last batch in flight was not committed
    if not interrupted and (counts["added"] or counts["changed"]
                            or counts["relocated"] or counts["missing"]):
        # a pure stat pass changed nothing in_scope could depend on; scope
        # CONFIG changes apply through their own endpoint (api set_scope)
        apply_scope(con)
    stats = {"seen": counts["seen"], "added": counts["added"],
             "changed": counts["changed"], "missing_txt": counts["missing"],
             "secs": round(time.time() - t0, 1)}
    if counts["relocated"]:
        stats["relocated"] = counts["relocated"]
    if counts["resigned"]:
        stats["resigned"] = counts["resigned"]
    if counts["container_errors"]:
        stats["container_errors"] = counts["container_errors"]
        # their names travel with the count, so the update that refuses a
        # run read in part names them after the log has rotated away
        stats["unenumerable"] = list(counts.get("unenumerable") or [])
    if counts["superseded"]:
        stats["superseded"] = counts["superseded"]
    if counts["withdrawn"]:
        stats["withdrawn"] = counts["withdrawn"]
    if counts["hashes_taken"]:
        # units whose hash a sister's scan of the same folder gave (W1)
        stats["hashes_taken"] = counts["hashes_taken"]
    if state.again and not interrupted:
        stats["again"] = str(state.again)[:200]
    if getattr(state, "busy", None) and not interrupted:
        stats["busy"] = str(state.busy)[:200]
    if interrupted:
        stats["interrupted"] = True
        db.log_event(con, "info", "discover",
                     f"discovery interrupted (stop requested) — progress committed, "
                     f"resumes next scan {stats}")
    else:
        db.log_event(con, "info", "discover", f"discovery done {stats}")
    # an update by cadence waiting on this scan of its new run hears that
    # it read the run whole (app/hold/update.py `note_scan`): after the
    # last commit, by whichever process scanned
    try:
        from ..hold import update as update_mod
        update_mod.note_scan(collection, stats)
    except Exception as e:   # noqa: BLE001 — a scan never fails on its note
        db.log_event(con, "warn", "discover", f"the update marker was not told of this scan: {e}"[:300])
    return stats


def withdrawer(collection):
    """06 §6.1's deletion signal for `_apply_batch`: what the origin
    retracted, or a row a unit no longer yields, leaves every index it is in
    (app/engines/unindexable.py) — before the batch writing its tombstone commits,
    so a stop in between re-enumerates and withdraws it again, never leaves
    one marked that still answers."""
    def withdraw(c, uids) -> None:
        from . import unindexable
        unindexable.withdraw_many(c, collection, uids)
    return withdraw


def register(con, collection, refs: list[DocRef], *, stop=None) -> dict:
    """The given refs into the manifest as a scan applies them
    (`_apply_batch`), and nothing else: a cost per ref, never a walk of the
    corpus — for units the worker itself just placed (app/ask/history.py
    `adopt`). A scope config that narrows anything is re-applied; the slice
    pass (app/engines/slice_scope.py) is the caller's, as after a scan."""
    counts = {"seen": 0, "added": 0, "changed": 0, "missing": 0, "container_errors": 0, "relocated": 0,
              "retired": 0,
              "resigned": 0, "superseded": 0, "withdrawn": 0}
    refs = [r for r in refs if r is not None]
    if not refs:
        return counts
    plugin = collection.plugin_instance()
    # its retirements and its language moves withdraw from THIS collection's
    # indexes, as a scan's do (architecture's review of #799, 2026-11-23: called
    # without either, a retired row's index rows stayed, and a regroup read
    # the default collection's)
    if not _apply_batch(con, plugin, refs, counts, stop, wait=True,
                        withdraw=withdrawer(collection), collection=collection):
        counts["interrupted"] = True
        return counts
    scope = db.get_scope(con)
    if counts["added"] and any(scope.get(k) for k in ("languages", "book_ids", "sample_per_lang", "limit")):
        apply_scope(con)
    db.log_event(con, "info", "discover", f"registered {len(refs)} unit(s) placed by the worker: "
                                          f"added {counts['added']}, changed {counts['changed']}")
    return counts


class _Pipeline:
    """A scan's batches, each DECIDED on the scan's thread while the one
    before it is WRITTEN on a thread of its own (München's profile of the
    wikidata rescan, 2026-12-18: rows 21 %, hashes 35 %, the write phase
    37 % of the scan thread — one after the other). STANDARD: a two-stage
    pipeline with a one-slot queue (a single-thread executor and at most
    one batch in flight); the writes stay in arrival order, one writer.

    What keeps the decisions exact: a batch is decided against the
    manifest as its predecessors COMMITTED it. Batch N+1 is decided while N
    is in flight only when no uid of N+1 is in N (`submit`) and the source
    names no alternative ids (`superseded_ids`, whose rows a batch reads
    beyond its own uids); otherwise N is settled first, as the scan did
    before. The writer has its own manifest connection, opened and closed
    on its thread. `committed` (the cursor's word, `_signal_committed`)
    moves only when a batch's commit is known, on the scan's thread; a
    batch not committed ends the scan as interrupted and nothing after it
    is written."""

    def __init__(self, con, plugin, collection, counts: dict, stop, state, *, withdraw,
                 adopt: bool, superseded: bool, timing: dict) -> None:
        self.con, self.plugin, self.collection, self.counts = con, plugin, collection, counts
        self.stop, self.state, self.withdraw = stop, state, withdraw
        self.adopt, self.superseded, self.timing = adopt, superseded, timing
        self.applied = 0                      # refs durably written
        self.taken = 0                        # refs handed over (decided or in flight)
        self.failed = False
        self._pending: tuple | None = None    # (future, refs, uids)
        self._wcon = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scan-write")
        self._alts = superseded and getattr(plugin, "superseded_ids", None) is not None

    def __enter__(self) -> "_Pipeline":
        return self

    def __exit__(self, *exc) -> None:
        self.finish()

    def _write(self, plan: "_Plan", wait: bool) -> bool:
        if self._wcon is None:
            self._wcon = db.connect(self.collection)
        return _commit(self._wcon, plan, self.counts, self.stop, wait=wait, withdraw=self.withdraw,
                       collection=self.collection, timing=self.timing)

    def _settle(self) -> bool:
        if self._pending is None:
            return not self.failed
        fut, n, _ = self._pending
        self._pending = None
        if fut.result():
            self.applied += n
            _signal_committed(self.state, self.applied)
            return True
        self.failed = True
        return False

    def submit(self, batch: list, uids: set, *, wait: bool) -> bool:
        """Decide `batch` and hand it to the writer. False: a batch could
        not be committed — this one or the one before it."""
        if self.failed:
            return False
        if self._pending is not None and (self._alts or not uids.isdisjoint(self._pending[2])):
            if not self._settle():
                return False
        plan = _decide(self.con, self.plugin, batch, self.counts, adopt=self.adopt,
                       superseded=self.superseded, collection=self.collection)
        if not self._settle():
            return False
        self._pending = (self._pool.submit(self._write, plan, wait), len(batch), set(uids))
        self.taken += len(batch)
        return True

    def finish(self) -> bool:
        """The batch in flight settled, the writer's connection closed and
        its thread ended. True when everything handed over is committed."""
        try:
            ok = self._settle()
        finally:
            if self._pool is not None:
                def close() -> None:
                    if self._wcon is not None:
                        self._wcon.close()
                        self._wcon = None
                self._pool.submit(close).result()
                self._pool.shutdown(wait=True)
                self._pool = None
        return ok


def _signal_committed(state, n: int) -> None:
    state.committed = n
    for hook in state.on_commit:
        hook()


def _superseded(order, ref, row) -> bool:
    """LAST WRITE WINS BY THE ORIGIN'S ORDER, not by arrival. A plugin whose
    origin supersedes a document by a later unit (PubMed: a revision in a
    later update file, 06 §6.2) declares `origin_order(locator)`; a ref from
    an EARLIER place than the unit the row holds is superseded and changes
    nothing. Without it a cleared cursor — a relocation, the Library's
    rescan, a new manifest — re-applied every baseline record over its
    revision and then the revision over it again: two changes and a re-embed
    for every revised document, the old text served in between."""
    if order is None or row is None or not row["path"]:
        return False
    here, held = order(ref.locator), order(row["path"])
    return here is not None and held is not None and here < held


def _withdrawn_later(plugin, order, ref, row) -> bool:
    """A DELETION the origin made AFTER the unit this ref comes from: the
    row is a tombstone (the plugin's `tombstone_reason` names its error) and
    the ref's place in the origin's order is not after the unit the row
    still names. A tombstone keeps the locator of the last unit that
    supplied the record (02 §2.2), and under in-order application every
    unit between that one and the deletion would have moved it, so only a
    LATER unit re-adds the record. Without this a PubMed baseline file
    walked again — its stamp moved, or the cursor's word (`DocRef.look`) —
    revived every article a later update file had retracted: its fetch
    hashed against the tombstone's empty hash read as changed and cleared
    the error, and the update file that deleted it, unchanged, was not
    walked again."""
    if order is None or row is None or not row["path"] or row["error"] is None:
        return False
    reason = getattr(plugin, "tombstone_reason", None)
    if reason is None or reason(row["error"]) is None:
        return False
    here, held = order(ref.locator), order(row["path"])
    return here is not None and held is not None and here <= held


def _other_unit(order, ref, row) -> bool:
    """The ref names ANOTHER origin unit than the row (a PubMed record in a
    later update file), which is a content question whatever the two
    containers' (mtime, size) — equal by chance, they read as a relocation
    and the revision was never hashed. A moved corpus keeps every unit's
    place, so it is not this."""
    if order is None or row is None or not row["path"]:
        return False
    here, held = order(ref.locator), order(row["path"])
    return here is not None and held is not None and here != held


def _looks(order, ref, row) -> bool:
    """THE GATE (RAGE's scan, app/rage/scan.py): whether a held document is
    fetched and hashed. Its stamp moved, its unit is another, or the cursor
    says its container's BYTES moved under an unchanged stat (`DocRef.look`)
    — a container plugin's refs carry the container's stat, so without the
    cursor's word the gate dropped what the cursor saw. A row whose stamp was
    racy holds none (`scan.recorded`): NULL equals no stamp, so it is looked
    at again.

    A REF WITH NO STAMP AT ANOTHER LOCATOR is looked at too (CLAUDE.md: a
    file's change is judged by its content). Wikidata's refs carry no
    (mtime, size), and a dump the cursor never saw gives no word
    (`Progress.moved`), so every entity of the next dump read here as
    "relocated": its path moved, its txt_hash and marks kept, never hashed
    — and the update's records build took the previous dump's line for it
    (2026-12-18: wikidata 2026-11, records failing their family slice)."""
    return (ref.look or row["mtime"] != ref.mtime or row["size"] != ref.size
            or _other_unit(order, ref, row) or scan.unstamped_move(ref, row))


def _carried(order, ref, row, now: int) -> bool:
    """A row holding exactly the stamp this plugin recorded before RAGE's
    (`DocRef.carried_from`), for the same unit, with no word from the cursor
    and a settled new stamp: today's gate would have skipped it, so it is
    re-stamped without a fetch (RULE 1 — nothing is re-read because a stamp's
    formula changed)."""
    return (not ref.look and ref.carried_from is not None and scan.settled(ref.mtime, now)
            and (row["mtime"], row["size"]) == tuple(ref.carried_from)
            and (row["mtime"], row["size"]) != (ref.mtime, ref.size)
            and not _other_unit(order, ref, row))


def _racy(ref, now: int) -> bool:
    """A stamp the gate cannot record yet (`scan.recorded` keeps NULL): its
    unit is hashed NOW wherever the write would otherwise leave `txt_hash`
    NULL (a new row, a revived one, a re-signed one), so the next scan's
    look finds the same bytes instead of reading an unhashed row as changed
    — git's racily clean entry, whose content is checked, not its stat."""
    return ref.mtime is not None and not scan.settled(ref.mtime, now)


def _held_hash(plugin, ref, row, ctx: dict | None = None) -> str | None:
    """THE HELD UNIT'S HASH where the row never recorded one: a row the first
    scan wrote has no `txt_hash` (discovery hashes on a LATER pass, when its
    signature moves), so the next run of a dated dump (02 §2.7, amended
    2026-11-17) read every such page as changed — re-parsed, re-indexed and
    re-embedded though not a byte of it moved. While the unit the row still
    names is on disk (the previous run stays until the next snapshot is
    published, 06 §6.2), its bytes are hashed and compared instead; gone, or
    unreadable, it proves nothing, and the page is changed, as before. For a
    plugin whose next run moves a unit's locator and nothing else
    (`ORIGIN_MOVES_ALONE`, wikipedia); PubMed's update files supersede by
    content and keep their own path (`_other_unit`, unchanged).

    ONCE AMONG SISTERS (W1, `ctx`: `scan_share.held_context`): a sister's
    hash of the same old unit is taken from the folder's derived ledger
    under the racily-clean rule (`scan_share.held_hash`), else it is hashed
    and recorded there."""
    if not getattr(plugin, "ORIGIN_MOVES_ALONE", False) or not row["path"] or row["path"] == ref.locator:
        return None
    old = dataclasses.replace(ref, locator=row["path"])
    try:
        if ctx:
            from . import scan_share
            return scan_share.held_hash(plugin, old, ctx, lambda: plugin.fetch(old).raw_hash)
        return plugin.fetch(old).raw_hash
    except Exception:   # noqa: BLE001 — the old unit unreadable: no evidence
        return None


def hash_one(plugin, task: dict) -> tuple[str, str | None]:
    """The parse pool's "discover-hash" work, one ref (app/engines/parallel.py): the
    hash of the bytes `fetch` gives for the ref, and — where the row names
    another unit and never recorded a hash — the held unit's (`_held_hash`).
    A fetch of the ref that fails raises: the caller then fetches it here, in
    the scan's own process, and meets the same failure the serial scan did."""
    ref = task["ref"]
    # a hash a sister's row gave (`scan_share.taken`): the ref's bytes are
    # not read again, only the held unit's where that is asked
    raw_hash = task.get("taken") or plugin.fetch(ref).raw_hash
    held = task.get("held")
    return raw_hash, (_held_hash(plugin, ref, {"path": held}, task.get("ledger")) if held else None)


def _hashes(plugin, collection, need: list, now: int | None = None,
            tally: dict | None = None) -> dict[str, tuple[str, str | None]]:
    """THE HASHES A BATCH NEEDS, ON THE PARSE POOL (CLAUDE.md: multi-threading
    is a must): `uid -> (the ref's raw hash, the held unit's or None)` for
    every `(uid, ref, row)` whose signature moved. A dated dump's next run
    moves every page's signature, so its scan is ALL hashing — decompress
    the page's stream, re-serialise it, hash it, and the old run's copy too
    (`_held_hash`) — and on the scan's one thread it was ~1,700 pages/s
    whatever the node's cores (2026-11-17, 50,500 synthetic pages). The rows
    go to `parallel.compute` with the ref's locator as their `path`, so the
    pool cuts the batch along wikipedia's multistream chunks
    (`plugin_io.work_span`) and a chunk is decompressed once. In order, one
    answer per ref; a ref whose task failed is left out and fetched by the
    caller in-process. No pool (one process, the tests) or no `collection`
    (`register`): computed here, the same function.

    A SISTER'S HASH FIRST (W1, app/engines/scan_share.py `taken`): a ref whose
    hash her row over the same folder gives, under this gate's own rule
    (`_looks` false for her row), is not fetched; only its held unit is, where
    asked."""
    if not need:
        return {}
    held_too = bool(getattr(plugin, "ORIGIN_MOVES_ALONE", False))
    tasks = [{"uid": uid, "native_id": ref.native_id, "path": ref.locator, "ref": ref,
              "held": (row["path"] if row is not None and held_too and not row["txt_hash"]
                       and row["path"] and row["path"] != ref.locator else None)}
             for uid, ref, row in need]
    out: dict[str, tuple[str, str | None]] = {}
    if collection is not None:
        from . import scan_share
        order = getattr(plugin, "origin_order", None)
        theirs = scan_share.taken(collection, need, int(time.time()) if now is None else now,
                                  looks=lambda ref, row: _looks(order, ref, row))
        if tally is not None and theirs:
            tally["hashes_taken"] = tally.get("hashes_taken", 0) + len(theirs)
        ledger = scan_share.held_context(collection) if any(t["held"] for t in tasks) else None
        if ledger is not None:
            for t in tasks:
                if t["held"]:
                    t["ledger"] = ledger
        rest = []
        for t in tasks:
            h = theirs.get(t["uid"])
            if h is None:
                rest.append(t)
            elif t["held"]:
                rest.append({**t, "taken": h})
            else:
                out[t["uid"]] = (h, None)
        tasks = rest
        if not tasks:
            return out
    if collection is None:
        for t in tasks:
            # a failure is left out: fetched again by the caller, which raises as before
            with contextlib.suppress(Exception):
                out[t["uid"]] = hash_one(plugin, t)
        return out
    from . import parallel
    got = parallel.compute("discover-hash", collection, tasks)
    out.update({t["uid"]: tuple(v) for t, (ok, v) in zip(tasks, got) if ok})
    return out


def _forget_validity(con, uid: str, day: int | None = None) -> None:
    """A retired document's validity row out, its Work's chain recomputed
    on the collection's day (inside the batch's transaction)."""
    from app.engines import validity
    validity.forget(con, uid, day=day)


def _forget_validity_many(con, uids: list[str], day: int | None = None) -> None:
    """The batch's retired documents' validity rows out, each Work's chain
    recomputed once (`validity.forget_many`), inside the batch's transaction."""
    from app.engines import validity
    validity.forget_many(con, uids, day=day)


ROWS_AT_ONCE = _rows.AT_ONCE
_ROW_COLS = ("path,mtime,size,txt_hash,lang,fts_done,fts_version,native_id,error,in_scope,"
             "rdf_done,embed_done")


def _rows_of(con, uids: list[str]) -> dict[str, Any]:
    """Every uid's documents row, None where it has none: RAGE's batched
    read (app/rage/rows.py), not one point read per ref."""
    return _rows.by_key(con, "documents", "uid", _ROW_COLS.split(","), uids,
                        readers=_rows.readers_for(con) if len(uids) > _rows.AT_ONCE else None)


def _apply_batch(con, plugin, batch: list, counts: dict, stop, *, wait: bool,
                 withdraw, collection, adopt: bool = False, superseded: bool = True,
                 timing: dict | None = None) -> bool:
    """Apply one batch of refs to the manifest. Two phases, so the write
    lock is held only for the writes:

    1. DECIDE, holding nothing: read each document's row, and for one whose
       (mtime, size) moved call fetch() to hash it — seconds on a gz
       container or a parquet shard, which must never sit inside a
       transaction that rdf/fts are waiting on.
    2. WRITE under `BEGIN IMMEDIATE` — the RESERVED lock taken up front so a
       concurrent commit makes us WAIT (busy_timeout) rather than fail: a
       deferred BEGIN that had already read would fail its upgrade
       instantly (WAL snapshot conflict), which is exactly what happened the
       first time this scan ran beside the pipeline thread. An embed step
       elsewhere can hold the lock longer than busy_timeout, so a lock
       failure is retried (with `wait`) until it succeeds or `stop` says
       otherwise; `counts` are merged only on commit.

    A ref the origin's order supersedes (`_superseded`) is counted and
    changes nothing. A DELETION (`DocRef.deleted`, 06 §6.1) of a document
    the indexes hold is withdrawn from them by `withdraw` in the decide
    phase, before its tombstone is written, and its stage marks are reset so
    that a later re-add is indexed again.

    Returns False only when the batch could not be committed (stop while
    contended, `wait=False`, or a withdrawal the indexes refused); the
    caller then treats the scan as interrupted — nothing half-applied,
    nothing in the cursor past it."""
    plan = _decide(con, plugin, batch, counts, adopt=adopt, superseded=superseded, collection=collection)
    return _commit(con, plan, counts, stop, wait=wait, withdraw=withdraw, collection=collection,
                   timing=timing)


@dataclasses.dataclass
class _Plan:
    """One batch DECIDED (`_decide`) and not yet written (`_commit`): what
    the write phase needs, and nothing it must read again."""
    local: dict
    unenumerable: list
    writes: list
    to_withdraw: list
    regroup: dict


def _decide(con, plugin, batch: list, counts: dict, *, adopt: bool, superseded: bool,
            collection) -> _Plan:
    """Phase 1 of `_apply_batch`: the rows and the hashes read, every ref
    decided, holding no lock and writing nothing to the manifest (a
    container scan report is logged). `counts` only names the keys."""
    # `shown` on the COLLECTION's day (its Codex's clock), as the rdf stage
    # recomputes a chain (architecture's review of #799: the UTC day here)
    from app.engines import validity as _validity
    vday = _validity.today(collection) if collection is not None else None
    now = int(time.time())
    local = {k: 0 for k, v in list(counts.items()) if isinstance(v, int)}   # merged on another thread
    unenumerable: list[str] = []             # what a failed scan names (UNENUMERABLE_KEPT of them)
    writes: list[tuple[str, tuple]] = []
    order = getattr(plugin, "origin_order", None)
    to_withdraw: list[str] = []
    forgotten: list[str] = []                # retired here: their validity rows out, once, after the loop
    regroup: dict[str, list[int]] = {}       # group -> documents whose language left it
    # THE ROWS AND THE HASHES FIRST: every document's row read once, and the
    # fetch-and-hash of those whose signature moved done for the whole batch
    # at once on the parse pool (`_hashes`) — the per-ref decisions below are
    # the same, in the same order, from the same values (nothing is written
    # before phase 2, so a row read here is the row the loop would read)
    rows_of: dict[str, Any] = _rows_of(con, [
        f"{r.source_id}:{r.native_id}" for r in batch if r.scope != "container" and (
            not r.error or order is not None or getattr(r, "deleted", False))])
    need: list = []
    # the ids a NEW or revived unit could have had (`superseded_ids`, asked
    # once per ref — EUR-Lex's dates its unit) and their rows, read with the
    # batch like the rest
    alts_fn = getattr(plugin, "superseded_ids", None) if superseded else None
    alts_of: dict[int, list[str]] = {}
    for ref in batch:
        if ref.scope == "container" or ref.error:
            continue
        uid = f"{ref.source_id}:{ref.native_id}"
        row = rows_of[uid]
        if _superseded(order, ref, row) or _withdrawn_later(plugin, order, ref, row):
            continue
        if alts_fn is not None and (row is None or db.is_degraded(row)):
            alts_of[id(ref)] = [u for u in (f"{ref.source_id}:{a}" for a in alts_fn(ref)) if u != uid]
        if row is None or adopt:
            if _racy(ref, now):
                need.append((uid, ref, row))     # its hash goes with its NULL stamp
            continue
        if not _carried(order, ref, row, now) and _looks(order, ref, row):
            need.append((uid, ref, row))
    alt_rows = _rows_of(con, [u for us in alts_of.values() for u in us])
    hashed = _hashes(plugin, collection, need, now, tally=local if "hashes_taken" in local else None)

    def racy_hash(uid: str, ref) -> str | None:
        """The hash written beside a NULL (racy) stamp (`_racy`); None for a
        settled one, as before — or where the pool's fetch failed, which
        leaves the row as a scan without the rule would."""
        return hashed[uid][0] if _racy(ref, now) and uid in hashed else None
    for ref in batch:
        uid = f"{ref.source_id}:{ref.native_id}"
        if ref.scope == "container":
            # A container that could not be enumerated is a scan REPORT, not
            # a document (DocRef.scope). Storing it as one minted a
            # filename-keyed row nothing ever removed, which an operator's
            # "clear errors & retry" then fed to the rdf stage forever.
            # Logging it keeps it visible (the System page merges every
            # collection's events) and lets a later clean scan heal it by
            # simply not reporting it again.
            local["container_errors"] += 1
            unenumerable.append(f"{ref.locator or ref.native_id}: {ref.error}"[:300])
            db.log_event(con, "warn", "discover",
                         f"container not enumerable: {ref.error}", None)
            continue      # a scan report is not a document, so it is not "seen"
        local["seen"] += 1
        if ref.error:
            held = None
            if order is not None or getattr(ref, "deleted", False):
                held = rows_of[uid]          # read with the batch, before any write
            if _superseded(order, ref, held):
                local["superseded"] += 1
                continue
            local["missing"] += 1
            if getattr(ref, "deleted", False):
                # the origin retracted it: out of every index it is in, and
                # its marks reset (a re-add is a new document to index). The
                # row keeps its locator — the last unit that supplied the
                # record, which its line in a part still names (02 §2.2)
                # whatever its error: a document errored at one stage may
                # be in another's index (fts done, embed "origin missing")
                if held is not None and (held["rdf_done"] or held["fts_done"] or held["embed_done"]):
                    to_withdraw.append(uid)
                elif held is not None and held["error"] == ref.error and not (
                        held["rdf_done"] or held["fts_done"] or held["embed_done"]):
                    continue                # tombstoned already: applied twice, nothing changes
                writes.append((
                    "INSERT INTO documents(uid,source,native_id,path,error,updated_at) "
                    "VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(uid) DO UPDATE SET error=excluded.error,rdf_done=0,fts_done=0,"
                    "embed_done=0,summary_done=0,updated_at=excluded.updated_at",
                    (uid, ref.source_id, ref.native_id, ref.locator, ref.error, now)))
                continue
            writes.append((
                "INSERT INTO documents(uid,source,native_id,path,error,updated_at) "
                "VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(uid) DO UPDATE SET error=excluded.error",
                (uid, ref.source_id, ref.native_id, ref.locator, ref.error, now)))
            continue
        txt_name = ref.extra.get("txt_name")
        # `lang` WHEN THE PLUGIN CAN SUPPLY IT CHEAPLY, and it is worth an
        # explicit column rather than being left to the rdf stage.
        # `slicing.slice_hint` exists so the planning pass does not cost a
        # full parse per document, and gutenberg's hint is the manifest's
        # `lang` — which nothing set until the rdf stage, long after
        # `records build` needs it. Measured 2026-09-10 on 77,866 books:
        # the hint never fired, pass 1 parsed every book SINGLE-THREADED to
        # learn its language, 19.2 documents/s for 68 minutes, and pass 2
        # then parsed the same corpus again. Every other plugin's hint
        # answers from the locator or a derived index; gutenberg's was the
        # one that could not.
        lang = ref.extra.get("lang")
        row = rows_of[uid]
        if _superseded(order, ref, row):
            local["superseded"] += 1
            continue
        revived = row is not None and db.is_degraded(row)
        if revived:
            # a unit whose form came back to an id it had: that row is the
            # document again, derived afresh; its sibling is retired below
            writes.append((
                "UPDATE documents SET path=?,txt_name=?,mtime=?,size=?,txt_hash=?,error=NULL,retries=0,"
                "rdf_done=0,fts_done=0,embed_done=0,summary_done=0,in_scope=1,updated_at=? WHERE uid=?",
                (ref.locator, txt_name, scan.recorded(ref.mtime, now), ref.size,
                 racy_hash(uid, ref), now, uid)))
            writes.append(("DELETE FROM degraded WHERE uid=?", (uid,)))
            local["changed"] += 1
        if row is None:
            writes.append((
                "INSERT INTO documents(uid,source,native_id,path,txt_name,lang,"
                "mtime,size,txt_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (uid, ref.source_id, ref.native_id, ref.locator, txt_name, lang,
                 scan.recorded(ref.mtime, now), ref.size, racy_hash(uid, ref), now)))
            local["added"] += 1
        if row is None or revived:
            # ONE UNIT, ONE DOCUMENT (2026-11-21: EUR-Lex5 held 37,695 units
            # twice — a unit re-formed into a Formex package took its id from
            # the wrapper's OJ day, its old row the tree's, and nothing ever
            # retired the old one). A new id at a unit: the ids the plugin says
            # the same unit could have had, held at this very locator, are
            # retired — out of every index, their validity row forgotten,
            # tombstoned with the reason. Asked of new ids only: nothing in
            # steady state, a primary-key read each when a form changes.
            # asked only where a row can be held under another id: a manifest
            # empty when the scan began holds none (architecture's review of
            # #799, 2026-11-23: EUR-Lex's answer unpacks the package and
            # parses the tree again, doubling a first scan on its one thread)
            for uid_alt in alts_of.get(id(ref), ()):
                held = alt_rows[uid_alt]     # read with the batch, before any write
                if held is None or held["path"] != ref.locator or db.is_degraded(held):
                    continue
                if held["rdf_done"] or held["fts_done"] or held["embed_done"]:
                    to_withdraw.append(uid_alt)
                forgotten.append(uid_alt)
                # KEPT AND DEGRADED, NOT AN ERROR (operator, 2026-11-29: "Keep
                # the newer and mark it as degraded"): out of every selection,
                # its reason in `degraded` (db.degrade's two writes)
                writes.append((
                    "UPDATE documents SET in_scope=?,error=NULL,rdf_done=0,fts_done=0,embed_done=0,"
                    "summary_done=0,updated_at=? WHERE uid=?", (db.SCOPE_DEGRADED, now, uid_alt)))
                writes.append((
                    "INSERT INTO degraded(uid,by,why,at) VALUES(?,?,?,?) ON CONFLICT(uid) DO UPDATE SET "
                    "by=excluded.by,why=excluded.why,at=excluded.at", (uid_alt, uid, db.SUPERSEDED_WHY, now)))
                local["retired"] += 1
        elif adopt and (row["mtime"] != ref.mtime or row["size"] != ref.size
                        or row["path"] != ref.locator):
            # A1d: the new parser's signature and locator, as a fresh scan
            # would write them (no txt_hash), every stage mark kept — the
            # caller proves the text unchanged (hold/carry.py `resign`)
            writes.append((
                "UPDATE documents SET path=?,txt_name=?,lang=COALESCE(?,lang),"
                "mtime=?,size=?,txt_hash=?,updated_at=? WHERE uid=?",
                (ref.locator, txt_name, lang, scan.recorded(ref.mtime, now), ref.size,
                 racy_hash(uid, ref), now, uid)))
            local["resigned"] += 1
        elif _carried(order, ref, row, now):
            # the plugin's old stamp, the same unit: re-stamped, not fetched,
            # as the same-bytes branch below writes it; a new locator as the
            # relocated branch does, with it
            if row["path"] != ref.locator:
                writes.append((
                    "UPDATE documents SET path=?,txt_name=?,mtime=?,size=?,error=NULL,"
                    "retries=0,updated_at=? WHERE uid=?",
                    (ref.locator, txt_name, scan.recorded(ref.mtime, now), ref.size, now, uid)))
                local["relocated"] += 1
            else:
                writes.append(("UPDATE documents SET mtime=?,size=? WHERE uid=?",
                               (scan.recorded(ref.mtime, now), ref.size, uid)))
        elif _withdrawn_later(plugin, order, ref, row) and _looks(order, ref, row):
            local["superseded"] += 1                # the origin deleted it after this unit
        elif _looks(order, ref, row):
            if uid in hashed:                       # the pool's (`_hashes`), no lock held
                raw_hash, held_of = hashed[uid]
            else:                                   # its task failed: here, as before
                raw_hash = plugin.fetch(ref).raw_hash
                held_of = None if row["txt_hash"] else _held_hash(plugin, ref, row)
            held_hash = row["txt_hash"] or held_of
            if raw_hash != held_hash:
                # A LANGUAGE THAT LEAVES ITS GROUP here, not in the rdf stage
                # (2026-11-21: discovery wrote the new `lang` in this same
                # UPDATE, so the rdf stage saw no move and the old group's
                # rows stayed — the pubmed duplicate by another path)
                old = row["lang"]
                if (lang and old and lang != old and (row["fts_done"] or (row["fts_version"] or 0) > 0)
                        and row["native_id"] is not None):
                    from app.store import fts
                    for g in set(fts.groups_for_lang(collection, old)) - set(fts.groups_for_lang(collection, lang)):
                        regroup.setdefault(g, []).append(int(row["native_id"]))
                writes.append((
                    "UPDATE documents SET path=?,txt_name=?,lang=COALESCE(?,lang),"
                    "mtime=?,size=?,txt_hash=?,"
                    "rdf_done=0,fts_done=0,embed_done=0,summary_done=0,error=NULL,"
                    "retries=0,updated_at=? WHERE uid=?",
                    (ref.locator, txt_name, lang, scan.recorded(ref.mtime, now), ref.size,
                     raw_hash, now, uid)))
                local["changed"] += 1
            elif row["path"] != ref.locator:
                # the same bytes, re-stamped AND somewhere else: the locator
                # is refreshed now, as the relocated branch below would on
                # the next scan — until then the stale path kept the corpus
                # reading as moved, and every start re-enumerated it
                writes.append((
                    "UPDATE documents SET path=?,txt_name=?,mtime=?,size=?,txt_hash=?,error=NULL,"
                    "retries=0,updated_at=? WHERE uid=?",
                    (ref.locator, txt_name, scan.recorded(ref.mtime, now), ref.size, raw_hash,
                     now, uid)))
                local["relocated"] += 1
            else:
                writes.append(("UPDATE documents SET mtime=?,size=? WHERE uid=?",
                               (scan.recorded(ref.mtime, now), ref.size, uid)))
        elif row["path"] != ref.locator:
                # RELOCATED, not changed. The locator is an absolute path into
                # the corpus, so remounting a dataset somewhere else — a
                # rename, a move to another pool — invalidates every stored
                # locator while mtime and size stay exactly as they were. The
                # branch above can never notice: it is keyed on content
                # identity, and location is not content.
                #
                # Observed live: renaming the genome collection's dataset left
                # all 17 documents pointing at the old mount, and every one
                # failed the embed stage with FileNotFoundError. Rescanning did
                # not help, because the file really was unchanged.
                #
                # Stage flags are deliberately NOT reset: the bytes are the
                # same bytes, so the parse, the index and the vectors all stay
                # valid. The error and the retry count ARE cleared — the only
                # thing wrong was where we were looking, and a document
                # blocked for that reason should unblock itself rather than
                # wait for someone to press a button.
            writes.append((
                "UPDATE documents SET path=?,txt_name=?,error=NULL,retries=0,"
                "updated_at=? WHERE uid=?",
                (ref.locator, txt_name, now, uid)))
            local["relocated"] += 1

    if forgotten:
        # every retired version out, then each Work's chain once (2026-11-25:
        # one `forget` a row, the same Work recomputed for each of its
        # languages, ~900 rows a minute after EUR-Lex5.next's walk)
        writes.append((_forget_validity_many, (forgotten, vday)))
    return _Plan(local, unenumerable, writes, to_withdraw, regroup)


def _commit(con, plan: _Plan, counts: dict, stop, *, wait: bool, withdraw, collection,
            timing: dict | None = None) -> bool:
    """Phase 2 of `_apply_batch`: the withdrawals, the writes under
    `BEGIN IMMEDIATE`, the counts merged on commit. False: not committed."""
    local, unenumerable, writes = plan.local, plan.unenumerable, plan.writes
    to_withdraw, regroup = plan.to_withdraw, plan.regroup
    if to_withdraw and withdraw is not None:
        # BEFORE the tombstones commit (app/engines/unindexable.py's order): a stop or
        # a crash in between leaves the batch uncommitted, the cursor short of
        # it, and the next scan withdraws again — idempotent — never a
        # tombstoned document that still answers a search
        try:
            withdraw(con, to_withdraw)
        except Exception as e:  # noqa: BLE001 — an index busy or broken: deferred, nothing written
            db.log_event(con, "warn", "discover",
                         f"{len(to_withdraw)} retracted document(s) could not leave the "
                         f"indexes yet ({type(e).__name__}: {e}); the batch is deferred "
                         f"and retried next scan"[:400])
            return False
        local["withdrawn"] += len(to_withdraw)
    if regroup:
        # the old group's rows go before the marks commit (#769's order): a
        # stop between leaves rows a later scan or verify finds again
        from app.store import fts
        try:
            for g, books in sorted(regroup.items()):
                fts.delete_books(g, books, collection)
        except Exception as e:  # noqa: BLE001 — an index busy: deferred, nothing written
            db.log_event(con, "warn", "discover",
                         f"{sum(map(len, regroup.values()))} document(s) whose language changed could not "
                         f"leave their old text-index group yet ({type(e).__name__}: {e}); deferred"[:400])
            return False
    waited = False
    t_lock = time.monotonic()
    while True:
        try:
            con.execute("BEGIN IMMEDIATE")
            t_write = time.monotonic()
            for sql, params in writes:
                if callable(sql):
                    sql(con, *params)
                else:
                    con.execute(sql, params)
            t_commit = time.monotonic()
            con.execute("COMMIT")
            if timing is not None:
                # where a batch's write phase went, for the scan's progress
                # line (`_Progress.tally`): waiting for the lock, the
                # statements, the commit — measured, not inferred
                t_end = time.monotonic()
                timing["lock_s"] = timing.get("lock_s", 0.0) + (t_write - t_lock)
                timing["write_s"] = timing.get("write_s", 0.0) + (t_commit - t_write)
                timing["commit_s"] = timing.get("commit_s", 0.0) + (t_end - t_commit)
                timing["statements"] = timing.get("statements", 0) + len(writes)
            break
        except sqlite3.OperationalError as e:
            try:
                if con.in_transaction:
                    con.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            if "locked" not in str(e).lower() and "busy" not in str(e).lower():
                raise
            if not wait or (stop is not None and stop.is_set()):
                return False
            if not waited:
                db.log_event(con, "warn", "discover",
                             f"discovery waiting for the manifest ({e}); the batch "
                             f"is intact and will be retried")
                waited = True
            time.sleep(2)
    # ONCE MORE AFTER THE COMMIT (architecture's review of #799, defect 7): the
    # rows above were decided outside the write lock and withdrawn before it,
    # so the worker's text-index stage could index a retired row, or a moved
    # one into its old group, in between. From this commit on it cannot: a
    # tombstone carries an error (no stage selects it) and a moved row's
    # language is its new one. Both are idempotent; a failure here leaves at
    # most a stray row, which `dev rederive --verify` deletes (its strays)
    if to_withdraw and withdraw is not None:
        try:
            withdraw(con, to_withdraw)
        except Exception as e:  # noqa: BLE001 — committed already: said, verify's to repair
            db.log_event(con, "warn", "discover", f"{len(to_withdraw)} retired document(s): their second "
                                                  f"withdrawal failed ({type(e).__name__}: {e}); "
                                                  f"`dev rederive --verify` removes any stray row"[:400])
    if regroup:
        from app.store import fts
        try:
            for g, books in sorted(regroup.items()):
                fts.delete_books(g, books, collection)
        except Exception as e:  # noqa: BLE001 — as above
            db.log_event(con, "warn", "discover", f"the old text-index groups of {sum(map(len, regroup.values()))} "
                                                  f"moved document(s): their second deletion failed "
                                                  f"({type(e).__name__}: {e}); `dev rederive --verify` "
                                                  f"removes any stray row"[:400])
    for k, v in local.items():
        counts[k] += v
    if unenumerable:
        kept = counts.setdefault("unenumerable", [])
        kept.extend(unenumerable[:max(0, UNENUMERABLE_KEPT - len(kept))])
    return True


def apply_scope(con):
    """Recompute documents.in_scope from the current scope config.

    native_id is TEXT (generic across plugins); Gutenberg's ids are numeric,
    so ordering/comparison here casts to INTEGER to match pre-refactor
    int-`id` behavior exactly. A future non-numeric-id plugin will need a
    per-plugin ordering hook — out of scope for P0.1 (single Gutenberg
    collection).
    """
    scope = db.get_scope(con)
    # WHERE in_scope=0, not unconditional: `SET in_scope=1` over a 33M-row
    # manifest rewrites every page and holds the write lock for MINUTES —
    # observed live as "database is locked" errors in every other thread
    # the moment the startup scans ran beside the pipelines. With nothing
    # scoped out (the common case) this touches zero rows via the
    # idx_documents_scope prefix. Semantics identical: widen, then narrow.
    con.execute("UPDATE documents SET in_scope=1 WHERE in_scope=0")
    # EVERY NARROWING IS OF in_scope=1 ALONE (review, 2026-11-29): a HELD row
    # (2, rederive) or a DEGRADED one (3, a superseded duplicate) set to 0 here
    # would be widened to 1 by the next pass, back in every selection
    if scope["languages"]:
        marks = ",".join("?" for _ in scope["languages"])
        con.execute(
            f"UPDATE documents SET in_scope=0 WHERE in_scope=1 AND lang IS NOT NULL "
            f"AND lang NOT IN ({marks})", scope["languages"])
    if scope["book_ids"]:
        marks = ",".join("?" for _ in scope["book_ids"])
        con.execute(
            f"UPDATE documents SET in_scope=0 WHERE in_scope=1 AND CAST(native_id AS INTEGER) "
            f"NOT IN ({marks})", scope["book_ids"])
    if scope["sample_per_lang"]:
        n = int(scope["sample_per_lang"])
        con.execute("""
            UPDATE documents SET in_scope=0 WHERE in_scope=1 AND uid NOT IN (
              SELECT uid FROM (
                SELECT uid, ROW_NUMBER() OVER (
                  PARTITION BY lang ORDER BY CAST(native_id AS INTEGER)) rn
                FROM documents WHERE in_scope=1) WHERE rn<=?)""", (n,))
    if scope["limit"]:
        con.execute("""
            UPDATE documents SET in_scope=0 WHERE in_scope=1 AND uid NOT IN (
              SELECT uid FROM documents WHERE in_scope=1
              ORDER BY CAST(native_id AS INTEGER) LIMIT ?)""",
            (int(scope["limit"]),))
    # the widening above undid the slices' narrowing (app/engines/slice_scope.py): its
    # pass starts again, and the collection's stages wait for it
    from . import slice_scope
    slice_scope.invalidate(con)
