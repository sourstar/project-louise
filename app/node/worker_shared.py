"""WHAT THE WORKER'S RUNNERS SHARE (docs/notes/architecture-layout.md, stage 6c;
scheduling.md §1): the stop every wait is woken by, the node's mode and the
collections paused or frozen as each runner reads them, the licence gate
(invariant 9), the collection locks the node holds and the collections it
serves now, the pins on the encoder, the batch log, and the selections two
stages read (rdf's pending and fts's fresh rows, the look-ahead's two
statements, the reindex cursor). Each was the worker module's own top level,
used by more than one of the modules its stages, keepers and publishers went
to; nothing here starts a thread or imports one of them."""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from pathlib import Path
from app.engines import collections as collections_mod, parallel, model_pins
from app.store import config, db, node_state
from app.node import sizing
from app.hold import text_index


_stop = threading.Event()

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


def _batch_key(collection, stage: str) -> str:
    """Sizing is per collection AND per stage, keyed on the manifest PATH:
    two collections can share a name and point at different corpora, and a
    document costs what its own corpus makes it cost."""
    key = f"{stage}:{collection.manifest_path}"
    _remember_label(key, f"{stage} {collection.name}")
    return key


#: the text index's recent documents' chunk counts, by batch key: the
#: median the batch's document count is derived from (`fts_sizes`)
_fts_doc_chunks: dict[str, "deque[int]"] = {}
_fts_cpd_lock = threading.Lock()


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


#: the uids a stage's batch wrote, for what runs after its commit
#: (`_execute_step`): the shared text index's pushes (app/hold/text_index.py)
_committed = threading.local()

#: THE ROW A BATCH'S FAILURE IS RECORDED ON, when it is not the selected row
#: (`uid`; defect 2 of the EUR-Lex5 review, 2026-11-23): the selected row
#: deferred, the peer that leads in its place (P1). Its failure — its own, or
#: the batch's (an index commit, the marks), which the lead always answered
#: for — was written by `_execute_step` onto the SELECTED row's uid: the
#: deferred row errored out of every selection, the failing lead untouched.
#: Set by `stage_rdf` / `stage_fts`, reset and read by `_execute_step`
_lead = threading.local()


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


def _scanned_rows(collection) -> None:
    """A scan added or changed documents: a sister that copies the parse walks
    her pending parse again, so what no sister holds in that version is found
    as hers to parse (`text_index.parse_split`; a sister pushes only what she
    parses herself). A walk is windowed: bounded per round."""
    try:
        if text_index.copies_parse(collection):
            text_index.walk_parse_again(collection)
    except Exception:   # noqa: BLE001 — a push lost is a walk at the next start
        pass


def _copies_parse(collection) -> bool:
    """A sister whose rdf stage copies her writer's parse
    (`text_index.copies_parse`): never selected for rdf here."""
    if collection is None:
        return False
    return text_index.copies_parse(collection)


#: how long a collection's embed stage stays idle before its encoder's pin
#: is restored (app/engines/model_pins.py): the idle boundary of the stage (two
#: settle beats, as long as an idle on-demand embedder stayed loaded before
#: 2026-11-08; a preloaded encoder stays loaded, unpinned, after it)
PIN_IDLE_S = 120.0
#: the worker's holds on its encoders: holder -> [documents in use, last used]
_pins: dict[str, list] = {}
_pins_lock = threading.Lock()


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

# THE RDF PROBE FROM A CURSOR (2026-12-23, München's py-spy of wikipedia's
# pipeline thread: 35 % of its samples in `_RDF_PENDING`, 0.48 s a call on
# the live manifest, asked at every drain step). The scope index holds no
# `error` and no `retries`, so the probe above reads the row of every
# document in error or out of retries before the first one it may return —
# 38,349 withdrawn pages of zhwiki at rowids 58–60M, the first pending one at
# 87,896,204. An error removes a document from every selection until a human
# intervenes (CLAUDE.md), so the walk past them is paid for nothing. Here the
# probe goes on from where it last found a pending document, a window of the
# rowid key at a time (the `+`s keep the scope index out of the plan, as
# text_index._R_WALK's): the backlog is parsed in rowid order, so the next
# pending row is the first one read. The whole probe above runs once per
# RDF_PROBE_REFRESH_S, and whenever RDF_PROBE_WINDOWS windows found nothing —
# so a document reopened below the cursor (a revision, an error cleared) is
# seen within that, never lost; new documents come above it.
# Standard not adopted: a partial index `... WHERE error IS NULL AND
# retries<MAX` would answer it from the index — a schema change, and an
# index build on a 90M-row manifest; worth it if a second probe needs it.
_RDF_PENDING_WINDOW = (
    "SELECT rowid AS _rid, * FROM documents WHERE rowid>=? AND rowid<? AND +in_scope=1 "
    "AND +rdf_done=0 AND error IS NULL AND retries<? ORDER BY rowid LIMIT 1")
_TOP_ROWID = "SELECT MAX(rowid) FROM documents"
_ROWID_OF = "SELECT rowid FROM documents WHERE uid=?"
RDF_PROBE_WINDOW = 50_000
RDF_PROBE_WINDOWS = 4
RDF_PROBE_REFRESH_S = 300.0
#: manifest path -> [cursor rowid, monotonic time of the whole probe]
_rdf_cursor: dict[str, list] = {}
_rdf_cursor_lock = threading.Lock()


def rdf_pending_row(con, collection, retries: int | None = None):
    """A document waiting for rdf (`_RDF_PENDING`'s answer), read from the
    collection's cursor; None when there is none. Keyed on the manifest's
    path (physical identity)."""
    retries = config.MAX_RETRIES if retries is None else retries
    if collection is None:                 # a caller that names none: the whole probe
        return con.execute(_RDF_PENDING, (retries,)).fetchone()
    key = str(collection.manifest_path)
    now = time.monotonic()
    with _rdf_cursor_lock:
        state = _rdf_cursor.get(key)
    if state is not None and now - state[1] < RDF_PROBE_REFRESH_S:
        lo = state[0]
        top = con.execute(_TOP_ROWID).fetchone()[0] or 0
        for _ in range(RDF_PROBE_WINDOWS):
            if lo > top:
                return None              # nothing at or above the cursor: until the refresh
            r = con.execute(_RDF_PENDING_WINDOW, (lo, lo + RDF_PROBE_WINDOW, retries)).fetchone()
            if r is not None:
                with _rdf_cursor_lock:
                    state[0] = r["_rid"]
                return r
            lo += RDF_PROBE_WINDOW
            with _rdf_cursor_lock:
                state[0] = lo
    r = con.execute(_RDF_PENDING, (retries,)).fetchone()
    if r is not None:
        at = con.execute(_ROWID_OF, (r["uid"],)).fetchone()[0]
    else:
        at = (con.execute(_TOP_ROWID).fetchone()[0] or 0) + 1
    with _rdf_cursor_lock:
        _rdf_cursor[key] = [at, now]
    return r


def reset_rdf_cursors() -> None:
    with _rdf_cursor_lock:
        _rdf_cursor.clear()

# Split in two so the common case is an index prefix on idx_documents_scope
# (in_scope, rdf_done, fts_done) instead of an OR that cannot use the
# fts_done column at all. See the interleaving note in _next_book.
_FTS_FRESH = (
    "SELECT * FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done=0 "
    "AND error IS NULL AND retries<? LIMIT 1")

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

# path -> (fts_version, entity_version, cursor rowid, max rowid, done)
_reindex_cursor: dict[str, tuple[int, int, int, int, bool]] = {}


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


_license_nagged: dict[str, float] = {}


def _license_allows(con, collection, use: str) -> bool:
    """Invariant 9 / amendment 36, for EVERY way data arrives: a yellow-
    or red-class collection without a valid acknowledgement of its terms
    (the origin's, or the pack's byte-exact copy) is not scanned and its
    archive is not applied. Logged once an hour per collection."""
    from app.engines import licensing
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


def _recipe_or_none(collection):
    try:
        return collections_mod.recipe_for(collection)
    except Exception:   # noqa: BLE001 — no recipe: nothing to compare
        return None


_paused = threading.Event()          # set = the mode fetches nothing: paused, seed-only
# set = "download/seeding only": the bytes keep moving and NOTHING reads
# them — no scan, no rdf, no fts, no index maintenance, no embedding
# (operator, 2026-09-19; app/store/node_state.py: MODE_RUNS). What lands is
# scanned when everything runs again (`_scan_owed`). This mode used to go
# on scanning, which is parsing under a button that says download. Moving
# bytes is nearly free; the other stages run every core hot, which matters
# when the node lives in a room someone sits in.
_acquire_only = threading.Event()


class _ParseHeld:
    """`is_set()` while the node's mode runs no parsing. A STOP for a scan,
    beside SIGTERM and the collection's removal: a scan already running when
    the mode changes ends at its next ref, its progress committed and its
    cursor exactly that far — it is resumable by construction — where a pause
    used to wait for it to finish (1,083 s on wikivec)."""

    def is_set(self) -> bool:
        return _paused.is_set() or _acquire_only.is_set()


_parse_held = _ParseHeld()

_scan_owed_lock = threading.Lock()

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


#: WHY A PRODUCER HAS NO STREAM (2026-12-04, live: after a restart every
#: producer slept at "no work" for nine minutes, the card at 6 W, work ready,
#: and not one line said which of a dozen refusals held them). Each refusal on
#: the producer's path names itself here, on the producer's own thread;
#: `_say_idle` says it once per change, again every IDLE_SAY_EVERY_S while it
#: holds — but "nothing to embed" only once, since it is the resting state.
_idle_local = threading.local()


def _idle(why: str, *, repeat: bool = True) -> bool:
    """False, with its reason kept for the calling producer (`_say_idle`)."""
    _idle_local.why = (why, repeat)
    return False


def _identity(c) -> str:
    """What a name holds: its Codex's collection_id, else its manifest's path."""
    codex = getattr(c, "codex", None)
    return getattr(codex, "collection_id", None) or str(Path(c.manifest_path))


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


#: set while run_forever's loop runs. The stats beat acts on the node state
#: only then: a beat with no main loop behind it has nobody to clear what it
#: sets (`_note_pause_from_state` never clears).
_main_loop_live = threading.Event()


def _node_line(stage: str):
    """A logger for a node-level thread with no manifest of its own: the
    line on stdout, naming the collection in its message."""
    def log(m: str) -> None:
        db.say_line(f"{time.strftime('%H:%M:%S')} [node info:{stage}] {m[:500]}")     # one write: never run together
    return log


# ---- the one writer per collection (07 §7.7) -------------------------------
#: the write lock of every collection this worker runs, by name
_locks: dict[str, object] = {}
