"""The local VECTOR INDEX over a collection's Lance table — pack-format.md
§5 / appendix A, architecture-v2.md §8 ("ANN indexes are local, built over
imported vectors, never shared").

Without one every semantic query is a flat scan: measured 90 ms per 100k
rows and 13 s on the 15.8M-row wikivec table. A bucket (IVF) index answers
in milliseconds at 98 % of results within 0.001 cosine of the exact top-10
(IVF-FLAT), or with product-quantised codes plus re-ranking on the stored
f16 vectors (IVF-PQ: 96 B/vector in the index, 0.98 within 0.001 with
refine ×50; WITHOUT re-ranking recall drops to 0.66 on MedCPT's tight
cone, so the refine factor is not optional).

Lifecycle, all off the GPU loop:
  ensure()   the worker's entry point: prunes, then builds or refreshes;
  prune()    drops superseded Lance VERSIONS. Cheap, needs no disk
             headroom, runs on a plain interval and is gated on nothing
             else — see its docstring for what happened when it was
             neither of those things;
  refresh()  folds rows added since into the index (Lance's optimize:
             new fragments are flat-scanned until then) once
             VECTOR_INDEX_REFRESH_ROWS have accumulated. This one
             COMPACTS, so it is gated on free space;
  query()    applies nprobes / refine_factor when an index exists — the
             ONE place search learns whether to probe or scan.

Lance is a versioned store and that is the trap this module exists to
avoid: every write leaves a manifest, and a manifest pins the fragments
it referenced, so a table grows with its write COUNT and not with its
row count. Pruning and compaction are different operations with opposite
disk profiles — pruning only deletes, compaction writes before it
deletes — and they must not share a free-space guard.

Distance: L2 over unit vectors (embeddings.py L2-normalises client-side),
which orders exactly like cosine — the same metric the flat scan used.
"""
import math
import threading
import time
from pathlib import Path
from datetime import timedelta

from . import config, db
from ..engines import embeddings

VECTOR_COLUMN = "vector"
BOOK_COLUMN = "book_id"
#: the column a reader's language filter prefilters on (`lang IN (…)`).
#: Without an index Lance evaluates it over every row before the search:
#: wikipedia, 146 M rows, 2,107 ms median against 86 ms unfiltered (München,
#: 2026-10-31). A BITMAP — Lance's own index for a column of few values —
#: answers it from the index (3 M rows here: 178 ms → 15 ms, built in 0.6 s)
LANG_COLUMN = "lang"

_state_lock = threading.Lock()
_has_index: dict[str, tuple[float, bool]] = {}     # lance dir -> (checked_at, has index)
_pruned_at: dict[str, float] = {}                  # lance dir -> monotonic of last prune (absent = never)
_HAS_INDEX_TTL_S = 60.0
# Lance dirs under maintenance right now (a build or a refresh in this
# process). The worker's vector WRITERS — the embed step, an archive pass —
# stand down for that collection meanwhile (a deferral, never an error),
# so a compaction never races a delete-then-insert; rdf/fts/discovery and
# every query continue. Process-local: the maintainer and the writers are
# threads of the one worker; the web process never writes vectors.
_busy: set[str] = set()


def busy(collection) -> bool:
    with _state_lock:
        return str(collection.lance_dir) in _busy


class maintenance:
    """`with maintenance(collection):` marks it busy for the duration."""
    def __init__(self, collection):
        self.key = str(collection.lance_dir)

    def __enter__(self):
        with _state_lock:
            _busy.add(self.key)
        return self

    def __exit__(self, *exc):
        with _state_lock:
            _busy.discard(self.key)
        return False


#: Lance dirs whose fragments are being REWRITTEN right now (a compaction).
#: Writers of that collection stand down for these and only these — see
#: `rewrite` and worker_acquire._vector_writes_allowed.
_rewriting: set[str] = set()


def rewriting(collection) -> bool:
    with _state_lock:
        return str(collection.lance_dir) in _rewriting


#: lance dir -> commits in flight in this process (`writing`)
_writers: dict[str, int] = {}
_writers_changed = threading.Condition(_state_lock)
#: how long a compaction waits for the writes in flight before it gives up
#: its turn (a write is one delete+add commit: seconds, never minutes)
REWRITE_DRAIN_S = 60.0


class RewriteInProgress(RuntimeError):
    """A write refused while this collection's fragments are being
    rewritten. Worded as a retryable commit conflict on purpose: that is
    what the worker already takes for a deferral, never a document error."""


#: how long a write waits for a rewrite (a compaction, a vector index build or
#: retrain) to end before it defers. A light compaction takes seconds
#: (gutenberg 3 s, pubmed 6 s, 2026-10-30), but a BUILD holds the table for
#: minutes — gutenberg-nemo's ivf_pq over 106,891 rows 447 s, eurlex5-nemo's
#: retrain over 800,908 rows 277 s (München, 2026-12-07) — and a write
#: refused at 60 s threw its batch's vectors away: 35 documents each, after
#: 21 min of the card's work for gutenberg-nemo, embedded again later. A
#: write now waits the rewrite out, up to REWRITE_WAIT_S, in slices that ask
#: whether the process is stopping (`set_stop`), so a stop is never held.
REWRITE_WAIT_S = 1800.0
#: the slice a waiting write asks the stop in
REWRITE_WAIT_SLICE_S = 2.0
_stop_requested = None


def set_stop(fn) -> None:
    """The process's stop (the worker's `_stop.is_set`): a write waiting for a
    rewrite gives up its wait — a deferral — the moment it is set."""
    global _stop_requested
    _stop_requested = fn


class writing:
    """`with writing(collection):` around one commit to the vector table:
    held off while a compaction rewrites it — waited for up to
    REWRITE_WAIT_S, then refused as a retryable commit conflict — and
    counted while in flight so the compaction can wait for it
    (embeddings._write_lock)."""

    def __init__(self, collection, *, wait_s: float | None = None):
        self.key = str(collection.lance_dir)
        self.wait_s = REWRITE_WAIT_S if wait_s is None else wait_s

    def __enter__(self):
        deadline = time.monotonic() + self.wait_s
        with _state_lock:
            while self.key in _rewriting:
                left = deadline - time.monotonic()
                stopping = _stop_requested is not None and _stop_requested()
                if left <= 0 or stopping:
                    raise RewriteInProgress(
                        f"retryable commit conflict: {self.key} is being rewritten (a compaction or a vector "
                        f"index build); this write waits for the next turn"
                        + (" — the process is stopping" if stopping else
                           f" — not ended within {self.wait_s:.0f} s"))
                _writers_changed.wait(min(left, REWRITE_WAIT_SLICE_S))
            _writers[self.key] = _writers.get(self.key, 0) + 1
        return self

    def __exit__(self, *exc):
        with _state_lock:
            n = _writers.get(self.key, 1) - 1
            if n:
                _writers[self.key] = n
            else:
                _writers.pop(self.key, None)
            _writers_changed.notify_all()
        return False


def in_flight(collection) -> int:
    with _state_lock:
        return _writers.get(str(collection.lance_dir), 0)


class rewrite(maintenance):
    """`maintenance`, plus exclusivity against this collection's OWN
    writers.

    A compaction rewrites fragments, and a writer that commits underneath
    takes the rewrite's commit away: three of wikipedia's passes died that
    way in two days — "Retryable commit conflict … Rewrite" (2026-09-16,
    twice) and "Too many concurrent writers … retry_timeout of 30 s"
    (2026-09-17) — after 40–51 minutes of work each, against an archive
    import committing about twice a second.

    Refreshes deliberately do NOT use this (amendment 52: Lance is MVCC, a
    concurrent delete+add during `optimize()` is supported, and they run
    often enough that standing writers down cost the collection most of its
    life). A compaction is rare by construction — only when
    `VECTOR_INDEX_COMPACT_FRAGMENTS` small fragments have accumulated — and
    so is a table's FIRST vector index build, once per table (2026-11-24:
    legi_F's lost its one commit after 70 minutes to the embed writes), so
    the exclusivity they need is affordable."""

    def __init__(self, collection, *, drain_s: float | None = None):
        super().__init__(collection)
        self.drain_s = REWRITE_DRAIN_S if drain_s is None else drain_s

    def __enter__(self):
        """New writes are refused from here on; the ones in flight are
        waited for (bounded), so the rewrite's commit is the only one."""
        super().__enter__()
        deadline = time.monotonic() + self.drain_s
        with _state_lock:
            _rewriting.add(self.key)
            while _writers.get(self.key, 0):
                left = deadline - time.monotonic()
                if left <= 0:
                    n = _writers.get(self.key, 0)
                    _rewriting.discard(self.key)
                    _busy.discard(self.key)
                    raise RewriteInProgress(f"compaction deferred: {n} write(s) still in flight "
                                            f"after {self.drain_s:.0f} s")
                _writers_changed.wait(left)
        return self

    def __exit__(self, *exc):
        with _state_lock:
            _rewriting.discard(self.key)
            _writers_changed.notify_all()
        return super().__exit__(*exc)


def free_bytes(collection) -> int | None:
    """Free space on the filesystem holding this collection's vectors."""
    try:
        import shutil
        return shutil.disk_usage(collection.lance_dir).free
    except Exception:   # noqa: BLE001 — a missing dir must not stop maintenance
        return None


def _started(con, log, msg: str) -> None:
    """The line a long Lance call writes BEFORE it runs."""
    if con is not None:
        db.log_event(con, "info", "index", msg)
    elif log:
        log(msg)


def refresh_due(st: dict | None, *, quiet: bool = False) -> bool:
    """New rows since the build reach both the absolute and the
    fractional threshold: 50k rows AND 2 % of the table by default — a
    16.8M-row table refreshes every ~340k rows, a 300k-row table every
    50k — and never more than VECTOR_INDEX_REFRESH_MAX_ROWS (500k): every
    query flat-scans the unindexed rows, so a 147.7M-row table waiting for
    2 % searched in 1.1 s instead of 57 ms (2026-11-08, config.py).

    `quiet`: no new rows came in for a whole pass (`_quiet`). The table is
    finished or resting, and what it holds unindexed would be scanned by
    every query for good. The absolute floor alone applies then."""
    if not st or not st.get("indexed"):
        return False
    unindexed = st.get("unindexed_rows")
    if unindexed is None:
        return False
    if quiet:
        return unindexed >= config.VECTOR_INDEX_REFRESH_ROWS
    need = max(config.VECTOR_INDEX_REFRESH_ROWS,
               min(int(config.VECTOR_INDEX_REFRESH_FRACTION * int(st.get("rows") or 0)),
                   config.VECTOR_INDEX_REFRESH_MAX_ROWS))
    return unindexed >= need


_unindexed_seen: dict[str, tuple[int, float]] = {}   # lance dir -> (unindexed, seen since)


def _quiet(collection, st: dict) -> bool:
    """The table's unindexed count has not moved for a whole index pass
    (VECTOR_INDEX_REFRESH_S). Keyed on the table's path, not its name."""
    unindexed = st.get("unindexed_rows")
    if unindexed is None:
        return False
    key, now = str(collection.lance_dir), time.monotonic()
    seen = _unindexed_seen.get(key)
    if seen is None or unindexed != seen[0]:
        _unindexed_seen[key] = (unindexed, now)
        return False
    return now - seen[1] >= config.VECTOR_INDEX_REFRESH_S


_shape_seen: dict[str, tuple[tuple, float]] = {}       # lance dir -> ((rows, fragments), seen since)
#: lance dir -> (the fragments its last idle compaction left, compacted?, when)
_idle_compacted: dict[str, tuple[int, bool, float]] = {}


def _idle(collection, st: dict) -> bool:
    """No write for a whole index pass (VECTOR_INDEX_REFRESH_S): the row
    count and the fragment count have not moved. Every commit adds a
    fragment, so a write of any size restarts the clock; the index's own
    refresh moves neither. Keyed on the table's path, not its name."""
    shape = (st.get("rows"), st.get("fragments"))
    if None in shape:
        return False
    key, now = str(collection.lance_dir), time.monotonic()
    seen = _shape_seen.get(key)
    if seen is None or seen[0] != shape:
        _shape_seen[key] = (shape, now)
        return False
    return now - seen[1] >= config.VECTOR_INDEX_REFRESH_S


def fewest_fragments(rows: int) -> int:
    """The fragments a full compaction leaves: one per
    VECTOR_INDEX_FRAGMENT_ROWS rows, one at least."""
    return max(1, math.ceil(int(rows) / config.VECTOR_INDEX_FRAGMENT_ROWS))


def idle_compact_due(collection, st: dict | None) -> bool:
    """THE IDLE COMPACTION (operator, 2026-11-14: "Always compact tables
    regularly during idle times"). A table that no write touched for a whole
    pass (`_idle`) and holds more fragments than a full compaction leaves
    (`fewest_fragments`) is compacted, whatever its count of small ones.

    Why: the two thresholds left a finished table in pieces for good.
    Normattiva's 7.96 M rows sat in 201 fragments, under the light
    compaction's 256 small ones and far under the full one's 4,000, while
    its dense leg took 9.77 s against DAR's 0.24 s at 13 fragments
    (2026-11-14). An idle table costs no writer a deferral (`compact` takes
    it exclusively), so the full pass's cost is paid when nothing waits.

    Once per shape: a compaction that left this table as it is now is not
    run again until a write changes it; one that did not compact (low disk,
    a lost commit) is tried again a pass later, not every pass."""
    if not st:
        return False
    fragments, rows = st.get("fragments"), st.get("rows")
    if not fragments or rows is None or fragments <= fewest_fragments(rows):
        return False
    last = _idle_compacted.get(str(collection.lance_dir))
    if last is not None and last[0] == fragments and (
            last[1] or time.monotonic() - last[2] < config.VECTOR_INDEX_REFRESH_S):
        return False
    if _left_as_is(collection, st):
        return False
    return _idle(collection, st)


#: beside the table (the LanceDB directory, outside the dataset Lance manages):
#: the shape the last idle compaction left
IDLE_LEFT_FILE = ".idle-compacted.json"


def _left_as_is(collection, st: dict) -> bool:
    """A compaction ALREADY left this table in this shape (rows, fragments),
    by the record kept beside it — across restarts. The memory above is the
    process's: eurlex5-nemo-1024's "compacted 10 small fragment(s) of 13 into
    13" ran at every one of the day's 8 restarts (München, 2026-12-07), its
    13 fragments being all Lance merges them into."""
    import json
    try:
        got = json.loads((Path(collection.lance_dir) / IDLE_LEFT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(got, dict) and got.get("fragments") == st.get("fragments")
            and got.get("rows") == st.get("rows"))


def _remember_left(collection, after: dict) -> None:
    import json
    import os
    p = Path(collection.lance_dir) / IDLE_LEFT_FILE
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps({"fragments": after.get("fragments"), "rows": after.get("rows"),
                                   "at": int(time.time())}), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                                    # remembered in this process only, as before


def _idle_compact(collection, con, st: dict, log=None) -> dict | None:
    """The idle compaction when it is due (`idle_compact_due`), and what it
    left remembered; None when it is not."""
    if not idle_compact_due(collection, st):
        return None
    out = compact(collection, con, log=log)
    left = (out.get("after") or {}).get("fragments") or st.get("fragments")
    _idle_compacted[str(collection.lance_dir)] = (left, bool(out.get("compacted")), time.monotonic())
    if out.get("compacted") and out.get("after"):
        _remember_left(collection, out["after"])        # across restarts (`_left_as_is`)
    return out


#: lance dir -> when the take-over to the data pool was last tried
_take_over_tried: dict[str, float] = {}


class _Stop:
    """`vector_place.move`'s stop, asked between two files: set once the
    maintainer may not go on (the worker's `_maintenance_allowed`)."""

    def __init__(self, go):
        self.go = go

    def is_set(self) -> bool:
        return not self.go()


def take_over_due(collection, st: dict | None) -> bool:
    """A table in the build area that has stopped being built.

    THE SEARCHED TABLES STAY ON THE DATA POOL (operator 2026-11-07,
    storage-tiering.md §8; vector_place's docstring). A collection made in
    the build area (`hold collection new`, cases A and F) was moved off it
    only by case F's swap or by hand. The other paths left it there,
    searched from ssd3: Normattiva for a day after a hand `rename` carried
    its link (2,031 ms against 180 on ssd4 at k=100, 5,012 against 330 at
    k=400, München 2026-11-14), NeuRIS since it was made. Due: the table is
    behind a link into the build area, the node runs the collection (the
    maintainer skips a paused one, so case F's successor waits for its
    swap), and no write touched it for a whole pass (`_idle`). Tried again
    a pass after a refusal (no room, a writer), not on every turn.

    Only a link INTO THE BUILD AREA itself: a link to anywhere else — a
    Lance root's folder while `LOUISE_LANCE_ROOT` is unset, say (storage-
    tiering.md §12) — is never moved by itself, or a lost setting would copy
    every searched table into its collection's folder unattended."""
    from . import vector_place
    lance = collection.lance_dir
    if vector_place.tier(lance) != vector_place.BUILD or not st \
            or not vector_place.in_area(vector_place.physical(lance)):
        return False
    last = _take_over_tried.get(str(collection.lance_dir))
    if last is not None and time.monotonic() - last < config.VECTOR_INDEX_REFRESH_S:
        return False
    return _idle(collection, st)


def take_over(collection, con=None, *, log=None, may_continue=None) -> dict:
    """The table moved from the build area to the data pool by the app's own
    `vector_place.move` (copy, verify, atomic switch, source removed; a stop
    resumes at the next file). The collection is not paused: the worker
    holds its write lock, and `rewrite` stands its own vector writers down
    for the move (a deferral, never an error), every part of a split table
    with it; the web never writes vectors."""
    from contextlib import ExitStack

    from ..engines import embeddings
    from . import vector_parts, vector_place
    link = Path(collection.lance_dir)
    root, name, key = link.parent.parent, link.parent.name, str(link)
    _take_over_tried[key] = time.monotonic()

    def say(level: str, msg: str) -> None:
        if con is not None:
            db.log_event(con, level, "index", msg)
        elif log:
            log(msg)
    try:
        plan = vector_place.plan(root, name, vector_place.HOT)
    except vector_place.PlaceError as e:
        say("warn", f"its vector table stays in the build area: {e}")
        return {"moved": False, "reason": str(e)}
    if plan.get("refusal"):
        say("warn", f"its vector table is searched from the build area and stays there: {plan['refusal']}")
        return {"moved": False, "reason": plan["refusal"]}
    if plan.get("nothing"):
        return {"moved": False, "reason": plan["nothing"]}
    say("info", f"its vector table is searched from the build area: moving it to the data pool; "
                f"this collection's vector writes wait until it ends. {plan.get('say', '')}")
    views = [collection] + (list(vector_parts.views(collection)) if vector_parts.is_split(collection) else [])
    try:
        with ExitStack() as stack:
            for v in views:
                stack.enter_context(rewrite(v))
            out = vector_place.move(root, name, vector_place.HOT, stop=_Stop(may_continue or (lambda: True)),
                                    log=lambda m: say("info", m))
    except (RewriteInProgress, vector_place.PlaceError, vector_place.MoveMismatch, OSError) as e:
        say("warn", f"moving its vector table to the data pool deferred: {type(e).__name__}: {e}"[:500])
        return {"moved": False, "reason": str(e)}
    for v in views:
        embeddings.forget(v)
        forget(v)
    if out.get("interrupted"):
        say("info", "moving its vector table to the data pool stopped between two files; it resumes there")
    return out


def _take_over_if_due(collection, con=None, *, log=None, may_continue=None) -> dict | None:
    from . import vector_place
    if vector_place.tier(collection.lance_dir) != vector_place.BUILD:
        return None                                 # the common case: no stat read
    if may_continue is not None and not may_continue():
        return None
    if vector_place.unreachable(collection.lance_dir):
        return None                                 # said where the collection is refused
    if not take_over_due(collection, stats(collection)):
        return None
    return take_over(collection, con, log=log, may_continue=may_continue)


def _parts(collection):
    """A split collection's parts (app/store/vector_parts.py), each a collection
    of its own; None for a single table, or for a part itself."""
    from . import vector_parts
    if vector_parts.is_split(collection):
        return vector_parts.views(collection)
    return None


def _lang_part(collection) -> bool:
    """A part of a collection split by `lang`: every row has the part's
    language, so its `lang` BITMAP would answer nothing (no search filters
    the column there)."""
    return (getattr(collection, "vector_part", None) is not None
            and Path(collection.lance_dir).name.startswith("lang="))


def _table(collection):
    conn = embeddings._conn(collection)
    if embeddings.TABLE not in conn.table_names():
        return None
    return conn.open_table(embeddings.TABLE)


def drop_every_index(table_dir: Path) -> list[str] | None:
    """Every index of the vector table in `table_dir` dropped, and the
    versions that held them removed: the names dropped, or None where the
    directory holds no table. For BOXING a collection (app/hold/shelf.py
    `prune`, docs/notes/collection-states.md): an OFFLINE pass under the
    node-wide worker lock, so no reader holds an old version and
    `cleanup_old_versions(older_than=0)` is safe. Lance's own calls
    (`drop_index`, `cleanup_old_versions`); the worker builds what a table
    lacks once it is online (`ensure`)."""
    import lancedb
    conn = lancedb.connect(str(table_dir))
    if embeddings.TABLE not in conn.table_names():
        return None
    tbl = conn.open_table(embeddings.TABLE)
    names = [ix.name for ix in tbl.list_indices()]
    for n in names:
        tbl.drop_index(n)
    if names:
        tbl.cleanup_old_versions(older_than=timedelta(0), delete_unverified=True)
    return names


def _dataset(tbl):
    """The Lance dataset behind a lancedb table, or None where the Lance
    package is absent.

    `Table.optimize()` welds three jobs into one call — drop superseded
    versions, compact fragments, fold new rows into the index — and they
    earn their cost on different triggers. `cleanup_old_versions` and
    `optimize.compact_files` reach two of them apart, and both route
    through this handle, which raises without `pylance`. Measured on a
    clone of wikipedia's 155 GiB table (2026-09-17): the cleanup alone took
    18.5 s and dropped 2,176 versions and 479 MB, where the welded call had
    been costing 40–51 minutes of ~10 cores every hour."""
    try:
        return tbl.to_lance()
    except Exception:   # noqa: BLE001 — no pylance: the welded call still works
        return None


def purge_deleted(collection, lock_con=None) -> dict:
    """Make the table's deletions physical, for an erasable collection
    (02 §2.9: an erase leaves no trace).

    Lance deletes by writing a deletion file beside the data file, and keeps
    every older version of the table until it is cleaned up — so a deleted
    row's text and vector stay on disk twice over. This rewrites every
    fragment that has a deletion (`materialize_deletions_threshold=0`),
    drops every version but the current one, and, where a vector index was
    built (its partitions were trained on the rows now gone), trains it
    again. Called after an erase, never by the maintainer: a large curated
    table would pay this per document."""
    import datetime

    parts = _parts(collection)
    if parts is not None:
        return {"purged": True, "parts": {p.vector_part: purge_deleted(p, lock_con) for p in parts}}
    tbl = _table(collection)
    if tbl is None:
        return {"purged": False, "reason": "no vector table"}
    ds = _dataset(tbl)
    if ds is None:
        raise RuntimeError("the Lance dataset API (pylance) is required to make "
                           "an erase physical (02 §2.9)")
    from . import lance_child
    with embeddings._write_lock(lock_con):
        # in a child: Lance keeps the index files it read open (lance_child)
        metrics = lance_child.compact_files(ds, materialize_deletions=True,
                                            materialize_deletions_threshold=0.0)
        forget(collection)              # the child committed: the table as it is now
        stats = _dataset(_table(collection)).cleanup_old_versions(
            older_than=datetime.timedelta(0), delete_unverified=True)
    retrained = False
    if _vector_indices(embeddings._conn(collection).open_table(embeddings.TABLE)):
        build(collection)
        with embeddings._write_lock(lock_con):
            _dataset(_table(collection)).cleanup_old_versions(
                older_than=datetime.timedelta(0), delete_unverified=True)
        retrained = True
    return {"purged": True,
            "fragments_rewritten": getattr(metrics, "fragments_removed", None),
            "bytes_removed": getattr(stats, "bytes_removed", None),
            "index_retrained": retrained}


#: Lance's merge of a new column (`add_columns`) REFUSES "Not supported:
#: Missing too many rows in merge, run compaction to materialize deletions
#: first" (pubmed on the node, 2026-11-07, `hold vectors source-hashes
#: --apply`, a format-2.1 table). Measured, pylance 9.0.1:
#:   - formats 2.0 and 2.1: refused exactly when a fragment's FIRST READ
#:     BATCH is all deleted — its first `batch_size` rows (1,024 by
#:     default; a deleted head of 4,095 rows passes at 4,096 and is refused
#:     at 4,096 rows). Runs anywhere else, aligned or not, the tail
#:     included, pass, and the merged values are right at any batch size.
#:     So the merge reads in batches longer than the longest deleted head
#:     (`merge_batch_rows`) and nothing is rewritten;
#:   - the legacy format (0.1): refused by a deleted run in a row group at
#:     any batch size — the route Lance's error names, `materialize_deletions`.
#: The first diagnosis (#375) read pubmed as legacy; it is 2.1, and its
#: refusal was a fragment whose head a document's delete-then-insert emptied.
MERGE_REFUSED = "Missing too many rows in merge"
#: the merge's read batch at least: Lance's own default
MERGE_BATCH_MIN = 1024
#: the longest batch the merge is given (book_id in, 16 bytes out: ~100 MB);
#: a fragment whose deleted head is longer is compacted instead
MERGE_BATCH_MAX = 1 << 22


def deleted_head(frag) -> int:
    """How many rows at the head of a fragment are deleted: the offset of
    its first live row (its physical rows when none is live)."""
    t = frag.to_table(columns=[], with_row_address=True, limit=1)
    if t.num_rows == 0:
        return int(frag.physical_rows)
    return int(t.column("_rowaddr")[0].as_py()) & 0xFFFFFFFF


def merge_batch_rows(head: int) -> int:
    """The read batch a merge needs beside a deleted head of `head` rows:
    the smallest power of two above it, MERGE_BATCH_MIN at least."""
    b = MERGE_BATCH_MIN
    while b <= head:
        b <<= 1
    return b


class CompactionNoRoom(RuntimeError):
    """Not enough free space for the compaction a merge needs first."""


def materialize_options() -> dict:
    """`compact_files` options that make EVERY deletion physical: the full
    compaction's own target fragment size (`compact`), with the
    materialize threshold at 0 — Lance's default, 10 % of a fragment
    deleted, would leave the fragments below it, and one of those is
    enough to refuse the merge."""
    return {"target_rows_per_fragment": config.VECTOR_INDEX_FRAGMENT_ROWS,
            "materialize_deletions": True, "materialize_deletions_threshold": 0.0}


def _dir_bytes(path: str) -> int:
    import os
    total = 0
    for base, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return total


def stray_temp_files(collection) -> list[Path]:
    """The partial files a KILLED Lance writer leaves in the table's
    `data/` (`.tmp*`, the object store's write-then-rename): no version
    references them, so `cleanup_old_versions` never sees them. Measured
    2026-11-07: four compactions killed by SIGKILL left 2.5 GiB of them on a
    1.1 GiB table, and the rerun then refused for room. Only a pass that
    holds the table alone may remove them (`materialize_deletions`: the
    collection paused, its lock held)."""
    import os
    tbl = _table(collection)
    if tbl is None:
        return []
    data = Path(_dataset(tbl).uri) / "data"
    try:
        return [data / n for n in os.listdir(data) if n.startswith(".tmp")]
    except OSError:
        return []


def deletions_plan(collection, *, force: bool = False) -> dict | None:
    """What a column merge on this table needs first, read-only (the dry run
    of `hold vectors source-hashes`): the table's file format and row ids,
    its fragments with deletions, and — when a compaction is NEEDED (the
    legacy format with a deletion, or `force`) — what Lance's own planner
    (`lance.optimize.Compaction.plan`, `materialize_options`) would rewrite:
    fragments, rows, data bytes, and the index bytes a compaction re-maps
    (a table without stable row ids; with them the index stays). `room`:
    free space for all of it, written before anything old is dropped.
    None without a table."""
    import os
    from lance.optimize import Compaction
    tbl = _table(collection)
    if tbl is None:
        return None
    ds = _dataset(tbl)
    frags = ds.get_fragments()
    with_del = [f for f in frags if f.num_deletions]
    fmt = str(ds.data_storage_version)
    legacy = fmt.startswith("0.") or fmt == "legacy"
    heads = {} if legacy else {f.fragment_id: deleted_head(f) for f in with_del}
    too_long = sorted(i for i, h in heads.items() if merge_batch_rows(h) > MERGE_BATCH_MAX)
    longest = max((h for i, h in heads.items() if i not in too_long), default=0)
    needed = bool(with_del) and (legacy or force or bool(too_long))
    out = {"format": fmt, "legacy_format": legacy, "stable_row_ids": bool(ds.has_stable_row_ids),
           "version": ds.version, "fragments": len(frags),
           "fragments_with_deletions": len(with_del),
           "deleted_rows": sum(int(f.num_deletions) for f in with_del),
           "longest_deleted_head": None if legacy else max(heads.values(), default=0),
           "merge_batch_rows": MERGE_BATCH_MIN if needed else merge_batch_rows(longest),
           "needed": needed,
           "why": ("a legacy-format (0.1) table with deletions: Lance's merge refuses a "
                   "deleted run in a row group at any batch size" if needed and legacy else
                   f"{len(too_long)} fragment(s) whose deleted head is longer than "
                   f"{MERGE_BATCH_MAX:,} rows" if needed and too_long else
                   "Lance refused the merge" if needed else
                   "no deletion" if not with_del else
                   f"format {fmt}: the merge reads {merge_batch_rows(longest):,} rows a batch, more "
                   f"than the longest deleted head of a fragment ({longest:,}); Lance refuses only a "
                   f"fragment whose first batch is all deleted (measured)")}
    if not needed:
        return out
    plan = Compaction.plan(ds, materialize_options())
    ids = {m.id for t in plan.tasks for m in t.fragments}
    by_id = {f.fragment_id: f for f in frags}
    data = os.path.join(ds.uri, "data")
    rows = data_bytes = 0
    for i in ids:
        f = by_id[i]
        rows += int(f.physical_rows)
        for d in f.data_files():
            size = d.file_size_bytes
            if not size:
                try:
                    size = os.path.getsize(os.path.join(data, d.path))
                except OSError:
                    size = 0
            data_bytes += int(size)
    index_bytes = 0
    if not ds.has_stable_row_ids:
        for ix in ds.list_indices():
            uuid = ix.get("uuid") if isinstance(ix, dict) else getattr(ix, "uuid", None)
            if uuid:
                index_bytes += _dir_bytes(os.path.join(ds.uri, "_indices", str(uuid)))
    stray = 0
    for f in stray_temp_files(collection):
        try:
            stray += f.stat().st_size
        except OSError:
            pass
    # the strays are removed before the compaction: their space counts as free
    free = free_bytes(collection)
    free = None if free is None else free + stray
    need = data_bytes + index_bytes + int(config.VECTOR_INDEX_MIN_FREE_GB * 2**30)
    out.update({"rewrite": {"fragments": len(ids), "rows": rows, "data_bytes": data_bytes,
                            "index_bytes_remapped": index_bytes,
                            "deletions_left": sum(1 for f in with_del if f.fragment_id not in ids)},
                "free_bytes": free, "needed_bytes": need, "stray_temp_bytes": stray,
                "room": free is None or free >= need})
    return out


def materialize_deletions(collection, lock_con=None, *, log=None, force: bool = False) -> dict:
    """Every deletion of the table made physical, so a column can be merged
    beside every fragment (`MERGE_REFUSED`): Lance's own route, the one its
    error names — `compact_files` with `materialize_options` — under
    `rewrite` (this process's writers stand down; across processes the
    caller's collection is paused and its lock held) and the manifest's
    vector write lock. One commit: a stop before it leaves the table as it
    was, and the rerun plans it again. Lance re-maps the indexes in that
    commit (a table without stable row ids; with them they stay), so the
    vector index and the book_id index still answer. Old versions are kept,
    as after every compaction: the maintainer's prune drops them
    (VECTOR_INDEX_KEEP_VERSIONS_H). Raises CompactionNoRoom before writing
    anything when the free space is short, RuntimeError when a deletion is
    left."""
    plan = deletions_plan(collection, force=force)
    if plan is None or not plan["needed"]:
        return {"compacted": False, "plan": plan}
    rw = plan["rewrite"]
    say = log or (lambda _m: None)
    strays = stray_temp_files(collection)
    if strays:
        size = sum(f.stat().st_size for f in strays if f.exists())
        for f in strays:
            f.unlink(missing_ok=True)
        say(f"removed {len(strays)} partial file(s) a killed writer left, {size / 2**30:.2f} GiB")
    if not plan["room"]:
        raise CompactionNoRoom(
            f"the compaction this merge needs rewrites {rw['data_bytes'] / 2**30:.1f} GiB of data "
            f"and re-maps {rw['index_bytes_remapped'] / 2**30:.1f} GiB of index before anything old "
            f"is dropped: {plan['needed_bytes'] / 2**30:.1f} GiB needed, "
            f"{(plan['free_bytes'] or 0) / 2**30:.1f} GiB free")
    say(f"compaction started (deletions materialized): {rw['fragments']} of {plan['fragments']} "
        f"fragment(s), {rw['rows']:,} rows, {rw['data_bytes'] / 2**30:.1f} GiB, "
        f"{plan['deleted_rows']:,} deleted rows dropped; this collection's vector writes wait")
    t0 = time.monotonic()
    from . import lance_child
    with rewrite(collection), embeddings._write_lock(lock_con):
        # in a child: Lance keeps the index files it read open (lance_child)
        metrics = lance_child.compact_files(_dataset(_table(collection)), **materialize_options())
    forget(collection)
    dt = time.monotonic() - t0
    after = deletions_plan(collection, force=True)
    if after and after["fragments_with_deletions"]:
        raise RuntimeError(f"{after['fragments_with_deletions']} fragment(s) still have deletions "
                           f"after the compaction")
    say(f"compacted in {dt:.0f} s: {getattr(metrics, 'fragments_removed', '?')} fragment(s) "
        f"rewritten into {getattr(metrics, 'fragments_added', '?')}; version {plan['version']} -> "
        f"{after['version'] if after else '?'}")
    return {"compacted": True, "seconds": round(dt, 1), "plan": plan,
            "fragments_removed": getattr(metrics, "fragments_removed", None),
            "fragments_added": getattr(metrics, "fragments_added", None),
            "version": after["version"] if after else None}


def compact_table(tbl, *, vectors: bool = False) -> dict:
    """A small table's fragments compacted and its `book_id` BTREE rebuilt,
    in one call: the `figures` table after a pass (app/store/figure_vectors.py,
    docs/notes/figure-embeddings.md D3), whose commits are a few hundred
    figures each. Lance's own `compact_files`, in a child (lance_child).
    `vectors`: from `config.VECTOR_INDEX_MIN_ROWS` rows its IVF index is
    built again by `build_table`'s rule, in its own child as every build."""
    from . import lance_child
    t0 = time.monotonic()
    metrics = lance_child.compact_files(_dataset(tbl))
    tbl.checkout_latest()
    scalar = build_scalar_table(tbl)
    out = {"compacted": True, "seconds": round(time.monotonic() - t0, 1), "rows": scalar["rows"],
           **{k: getattr(metrics, k, None) for k in lance_child.METRICS}}
    if vectors and scalar["rows"] >= config.VECTOR_INDEX_MIN_ROWS:
        out["vector_index"] = build_table(tbl)
        tbl.checkout_latest()
    return out


def query_table(q, tbl):
    """`query` for a table by handle (the `figures` table): its probing
    parameters where it has an IVF index, a flat scan otherwise."""
    if _vector_indices(tbl):
        q = q.nprobes(config.VECTOR_INDEX_NPROBES)
        if (config.VECTOR_INDEX_TYPE or "").lower() != "ivf_flat" and config.VECTOR_INDEX_REFINE > 0:
            q = q.refine_factor(config.VECTOR_INDEX_REFINE)
    return q


def _vector_indices(tbl) -> list:
    try:
        return [ix for ix in tbl.list_indices()
                if VECTOR_COLUMN in (getattr(ix, "columns", None) or [])
                and "IVF" in str(getattr(ix, "index_type", "")).upper()]
    except Exception:   # noqa: BLE001 — an older table/format simply has none
        return []


def _scalar_indices(tbl) -> list:
    try:
        return [ix for ix in tbl.list_indices()
                if BOOK_COLUMN in (getattr(ix, "columns", None) or [])]
    except Exception:   # noqa: BLE001
        return []


def _lang_indices(tbl) -> list:
    try:
        return [ix for ix in tbl.list_indices()
                if LANG_COLUMN in (getattr(ix, "columns", None) or [])]
    except Exception:   # noqa: BLE001
        return []


def lang_indexed(tbl) -> bool | None:
    """Whether the `lang` column has its BITMAP; None for a table without
    the column (nothing to index)."""
    schema = getattr(tbl, "schema", None)
    if schema is None or LANG_COLUMN not in schema.names:
        return None
    return bool(_lang_indices(tbl))


def build_lang_table(tbl, *, log=None) -> dict:
    """A BITMAP index on `lang` (LANG_COLUMN explains the cost it removes)."""
    from lancedb.index import Bitmap
    rows = tbl.count_rows()
    t0 = time.monotonic()
    tbl.create_index(LANG_COLUMN, config=Bitmap(), replace=True)
    dt = time.monotonic() - t0
    if log:
        log(f"lang index built over {rows} rows in {dt:.0f}s")
    return {"built": True, "kind": "bitmap", "column": LANG_COLUMN, "rows": rows,
            "seconds": round(dt, 1)}


def build_lang(collection, *, log=None) -> dict:
    parts = _parts(collection)
    if parts is not None:
        return {"built": True, "parts": {p.vector_part: build_lang(p, log=log) for p in parts
                                         if not _lang_part(p)}}
    tbl = _table(collection)
    if tbl is None:
        return {"built": False, "reason": "no vector table"}
    return build_lang_table(tbl, log=log)


def build_scalar(collection, *, log=None) -> dict:
    """A BTREE index on `book_id` — the column EVERY write filters on.

    Every vector write is delete-then-insert keyed on the document
    (invariant 2), so each one evaluates `book_id IN (...)` over the whole
    table: measured on the reference node at 0.90 s per 500-document
    genesis flush on wikivec (35M rows) and 0.59 s on pubmed (16M) — about
    a fifth of an archive pass, paid again by every local embed and by
    every reader lookup. Minutes to build, then those predicates are index
    probes."""
    parts = _parts(collection)
    if parts is not None:
        return {"built": True, "parts": {p.vector_part: build_scalar(p, log=log) for p in parts}}
    tbl = _table(collection)
    if tbl is None:
        return {"built": False, "reason": "no vector table"}
    return build_scalar_table(tbl, log=log)


def build_scalar_table(tbl, *, log=None) -> dict:
    """`build_scalar` on a table by handle (`build_table`'s twin)."""
    rows = tbl.count_rows()
    t0 = time.monotonic()
    tbl.create_scalar_index(BOOK_COLUMN, index_type="BTREE", replace=True)
    dt = time.monotonic() - t0
    out = {"built": True, "kind": "btree", "column": BOOK_COLUMN, "rows": rows,
           "seconds": round(dt, 1)}
    if log:
        log(f"book_id index built over {rows} rows in {dt:.0f}s")
    return out


def has_index(collection) -> bool:
    """Cached per Lance dir for a minute: the query path asks per query.
    A split collection: whether any of its parts has one (each part's
    query asks its own)."""
    parts = _parts(collection)
    if parts is not None:
        return any(has_index(p) for p in parts)
    key = str(collection.lance_dir)
    now = time.monotonic()
    with _state_lock:
        hit = _has_index.get(key)
        if hit is not None and now - hit[0] < _HAS_INDEX_TTL_S:
            return hit[1]
    tbl = _table(collection)
    value = bool(tbl is not None and _vector_indices(tbl))
    with _state_lock:
        _has_index[key] = (now, value)
    return value


def forget(collection) -> None:
    with _state_lock:
        _has_index.pop(str(collection.lance_dir), None)


def partitions_for(rows: int) -> int:
    """About sqrt(N), clamped: 256 at 100k rows, 4096 at 16M."""
    return int(min(4096, max(256, 2 ** round(math.log2(max(1.0, math.sqrt(rows)))))))


def build(collection, *, index_type: str | None = None, partitions: int | None = None,
          log=None) -> dict:
    """Train and build the index now (CLI, or ensure()). Replaces an
    existing one. Returns what was built. A split collection: each part,
    its partitions by its own rows (`partitions_for`)."""
    parts = _parts(collection)
    if parts is not None:
        return {"built": True, "parts": {p.vector_part: build(p, index_type=index_type,
                                                              partitions=partitions, log=log)
                                         for p in parts}}
    tbl = _table(collection)
    if tbl is None:
        return {"built": False, "reason": "no vector table"}
    from . import lance_child
    try:
        out = build_table(tbl, index_type=index_type, partitions=partitions, log=log)
    except lance_child.ChildLost as e:
        # THE OOM RULE (CLAUDE.md): a build killed for memory is not tried
        # again by itself — `ensure` reads this mark and stands down; the
        # operator's `hold index build`, run once the cause is known, clears it
        _mark_killed(collection, tbl.count_rows(), str(e))
        raise
    forget(collection)
    killed_mark(collection).unlink(missing_ok=True)
    return out


#: beside a table whose index build was killed (`killed_mark`)
KILLED_MARK = ".vector-index-build-killed.json"


def killed_mark(collection) -> Path:
    """The mark a killed build leaves in the collection's LanceDB directory."""
    return Path(collection.lance_dir) / KILLED_MARK


_killed_said: set[str] = set()       # lance dirs whose killed build was said, in this process


def _killed_stands_down(collection, con=None, log=None) -> bool:
    """A build of this table was killed (`killed_mark`): the worker builds
    nothing for it until the operator's `hold index build`, run once the
    cause is known, clears the mark — said once a process, as an error."""
    mark = killed_mark(collection)
    if not mark.is_file():
        return False
    key = str(collection.lance_dir)
    if key not in _killed_said:
        _killed_said.add(key)
        msg = (f"vector index build NOT tried again: the last was killed ({mark.read_text(encoding='utf-8')[:300]}); "
               f"`louise hold index build {collection.name} --vector` once the cause is known clears {mark}")
        if con is not None:
            db.log_event(con, "error", "index", msg)
        elif log:
            log(msg)
    return True


def _peak_said(out: dict) -> str:
    peak = out.get("peak_rss_bytes")
    return f", peak memory {peak / 2**30:.2f} GiB in its own process" if peak else ""


def _mark_killed(collection, rows: int, why: str) -> None:
    import json
    mark = killed_mark(collection)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(json.dumps({"when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "rows": rows,
                                "why": why}), encoding="utf-8")


def build_table(tbl, *, index_type: str | None = None, partitions: int | None = None,
                log=None) -> dict:
    """`build` on a table by handle: the same index, by the same rule, on a
    table that is not (yet) the collection's — `vector_rewrite` builds the
    rewritten copy's before it swaps it in, so searches never scan. Built in
    a single-use child (`lance_child.create_index`): its peak memory is the
    build's own, and a memory kill takes the child, never the caller."""
    from . import lance_child
    rows = tbl.count_rows()
    if rows == 0:
        return {"built": False, "reason": "empty table"}
    kind = (index_type or config.VECTOR_INDEX_TYPE).lower()
    k = int(partitions or partitions_for(rows))
    dim = int(tbl.schema.field(VECTOR_COLUMN).type.list_size)
    sample = sample_rate_for(k, dim)
    if kind == "ivf_flat":
        options = {"distance_type": "l2", "num_partitions": k, "sample_rate": sample}
    else:
        kind = "ivf_pq"
        # 8 dims per sub-vector: 768 -> 96, 1024 -> 128, 4096 -> 512
        sub = max(1, dim // 8)
        while dim % sub:
            sub -= 1
        options = {"distance_type": "l2", "num_partitions": k, "num_sub_vectors": sub, "sample_rate": sample}
    got = lance_child.create_index(tbl, VECTOR_COLUMN, kind, options)
    dt, peak = float(got.seconds), getattr(got, "peak_rss_bytes", None)
    out = {"built": True, "type": kind, "partitions": k, "rows": rows, "sample_rate": sample,
           "seconds": round(dt, 1), "peak_rss_bytes": peak}
    if log:
        log(f"vector index built: {kind}, {k} partitions over {rows} rows "
            f"(k-means on {sample} a partition) in {dt:.0f}s"
            + (f", peak memory {peak / 2**30:.2f} GiB in its own process" if peak else ""))
    return out


def sample_rate_for(partitions: int, dim: int) -> int:
    """The vectors a partition IVF's k-means trains on (Lance's `sample_rate`,
    256 by default), held as float32 under VECTOR_INDEX_TRAIN_BYTES and never
    under 39 a partition: 4096 partitions of 2048 dims, 8.6 GB at the default,
    train at 128 (4.3 GB); every table of 1024 dims or fewer at 2048
    partitions keeps the default."""
    per = max(1, int(partitions) * int(dim) * 4)
    return int(max(39, min(256, config.VECTOR_INDEX_TRAIN_BYTES // per)))


def segments(collection) -> dict | None:
    """The vector index's segments as Lance counts them — `rows` of each, the
    base first, and `partitions` — read in a child (app/store/lance_child.py), or
    None: no index, no pylance, or a read that failed (the callers then do
    what they did before)."""
    tbl = _table(collection)
    if tbl is None:
        return None
    idx = _vector_indices(tbl)
    name = getattr(idx[0], "name", None) if idx else None
    ds = _dataset(tbl) if name else None
    if ds is None:
        return None
    from . import lance_child
    try:
        got = lance_child.segments(ds, name)
    except Exception:   # noqa: BLE001 — a child lost, an older Lance: the old rule
        return None
    rows = [int(r) for r in (getattr(got, "rows", None) or [])]
    return {"rows": rows, "partitions": list(getattr(got, "partitions", None) or [])} if rows else None


_segments_read_at: dict[str, float] = {}   # lance dir -> when its segments were last read


def retrain_check_due(collection) -> bool:
    """Once per VECTOR_INDEX_REFRESH_S per table, in this process: the
    segments read costs a child (~1-2 s). Keyed on the table's path."""
    key, now = str(collection.lance_dir), time.monotonic()
    with _state_lock:
        last = _segments_read_at.get(key)
        if last is not None and now - last < config.VECTOR_INDEX_REFRESH_S:
            return False
        _segments_read_at[key] = now
        return True


def stats(collection) -> dict | None:
    parts = _parts(collection)
    if parts is not None:
        return _stats_of_parts({p.vector_part: stats(p) for p in parts})
    tbl = _table(collection)
    if tbl is None:
        return None
    rows = tbl.count_rows()
    indices = _vector_indices(tbl)
    book_id_indexed = bool(_scalar_indices(tbl))
    lang = None if _lang_part(collection) else lang_indexed(tbl)
    # fragments decide whether a COMPACTION is worth its cost (compact_due)
    fragments = small_fragments = None
    try:
        fs = dict(tbl.stats())["fragment_stats"]
        fragments, small_fragments = fs.get("num_fragments"), fs.get("num_small_fragments")
    except Exception:   # noqa: BLE001 — an older table simply does not say
        pass
    if not indices:
        return {"rows": rows, "indexed": False, "book_id_indexed": book_id_indexed,
                "lang_indexed": lang,
                "fragments": fragments, "small_fragments": small_fragments}
    name = getattr(indices[0], "name", None)
    unindexed = n_indices = None
    try:
        st = tbl.index_stats(name) if name else None
        unindexed = getattr(st, "num_unindexed_rows", None) if st is not None else None
        # the base and its deltas (`refresh` writes one per call)
        n_indices = getattr(st, "num_indices", None) if st is not None else None
    except Exception:   # noqa: BLE001
        pass
    return {"rows": rows, "indexed": True, "name": name,
            "type": str(getattr(indices[0], "index_type", "")),
            "unindexed_rows": unindexed, "indices": n_indices,
            "book_id_indexed": book_id_indexed, "lang_indexed": lang,
            "fragments": fragments, "small_fragments": small_fragments}


def _stats_of_parts(per: dict) -> dict | None:
    """A split collection's stats: the parts' summed, each part's under
    `parts`. Unindexed rows count a part with no index whole."""
    have = {v: s for v, s in per.items() if s}
    if not have:
        return None

    def total(field):
        vals = [s.get(field) for s in have.values()]
        return None if any(v is None for v in vals) else sum(vals)
    unindexed = [s.get("unindexed_rows") if s.get("indexed") else s.get("rows") for s in have.values()]
    langs = [s.get("lang_indexed") for s in have.values() if s.get("lang_indexed") is not None]
    first = next((s for s in have.values() if s.get("indexed")), {})
    return {"rows": sum(s["rows"] for s in have.values()),
            "indexed": all(s.get("indexed") for s in have.values()),
            "name": first.get("name"), "type": first.get("type"),
            "unindexed_rows": None if any(u is None for u in unindexed) else sum(unindexed),
            "indices": max((s.get("indices") or 0 for s in have.values()), default=0) or None,
            "book_id_indexed": all(s.get("book_id_indexed") for s in have.values()),
            "lang_indexed": all(langs) if langs else None,
            "fragments": total("fragments"), "small_fragments": total("small_fragments"),
            "parts": have}


def prune(collection, con=None, *, log=None) -> dict:
    """Delete Lance versions older than the retention window.

    Lance is a versioned store: every write — every `add`, every
    delete-then-insert — leaves a manifest, and a manifest pins the data
    fragments it referenced. So a table grows with its write COUNT and not
    with its row count, and something has to drop the old versions.

    MEASURED on the reference node 2026-09-10, with the app stopped:

        table     rows         versions   data      _versions   _indices
        pubmed    35,457,919     29,007   76.2 GiB   36.6 GiB    3.7 GiB
        wikivec   91,238,804     13,656  208.7 GiB    2.9 GiB   63.0 GiB

    The `data` columns are honest — 91 M chunks at 1024 f16 dimensions IS
    about 209 GiB — so this is not a story about fragments piling up. It
    is about **29,007 retained manifests costing 36.6 GiB on one table**,
    and about whatever share of wikivec's 63 GiB of indices belongs to
    superseded generations.

    WHY IT NEVER RAN — two independent reasons, both fixed by calling this
    from `ensure` on its own interval:

      1. it was reachable only through `refresh`, which `refresh_due`
         gates on UNINDEXED ROWS. A table with an index and few new rows
         never pruned; a table with NO index never pruned at all, because
         `refresh_due` returns False without one. Version growth is caused
         by writes and has nothing to do with either condition.
      2. it shared a FLAT free-space floor with compaction, which
         deadlocks: under the floor nothing ran, so nothing was freed, so
         free space never climbed back over it. That floor is now
         proportional to the table — see `headroom_ok`.

    A NOTE ON THE CALL. Pruning and compaction have opposite disk
    profiles: pruning only deletes, compaction writes before it deletes.
    They ought to be separable, and since 2026-09-17 (`pylance`, operator)
    they are: `cleanup_old_versions` drops versions and touches nothing
    else — 18.5 s on wikipedia's 155 GiB table against 40–51 minutes for
    the welded `optimize()`, which was running EVERY HOUR and starving the
    index refresh behind it. Compaction moved to `compact`, on its own
    trigger. Without the Lance package this falls back to the welded call,
    and only that path needs headroom.
    """
    parts = _parts(collection)
    if parts is not None:
        return {"parts": {p.vector_part: prune(p, con, log=log) for p in parts}}
    tbl = _table(collection)
    if tbl is None:
        return {"pruned": False, "reason": "no table"}
    keep = timedelta(hours=max(0.0, config.VECTOR_INDEX_KEEP_VERSIONS_H))
    ds = _dataset(tbl)
    if ds is not None:
        t0 = time.monotonic()
        try:
            # `delete_unverified` stays FALSE by omission: it would remove
            # files Lance cannot prove are unreferenced, which is exactly
            # the file a concurrent writer has written and not yet
            # committed. This only deletes, so it needs no headroom — and
            # on a tight pool it is the work that relieves it.
            st = ds.cleanup_old_versions(older_than=keep)
        except Exception as e:                          # noqa: BLE001
            msg = f"version prune skipped: {type(e).__name__}: {e}"
            if con is not None:
                db.log_event(con, "warn", "index", msg)
            elif log:
                log(msg)
            return {"pruned": False, "reason": str(e)}
        dt = time.monotonic() - t0
        # NO VERSION LISTING HERE. `list_versions()` walks every retained
        # manifest — 10.3 s on wikipedia's 7,891 of them (2026-09-18) —
        # which would have doubled the cost of an 18.5 s cleanup to fill in
        # a log line. What the call returns already says what went.
        removed = int(getattr(st, "old_versions", 0) or 0)
        freed = int(getattr(st, "bytes_removed", 0) or 0)
        out = {"pruned": True, "seconds": round(dt, 1),
               "versions_removed": removed, "bytes_freed": freed}
        if removed:
            msg = (f"pruned {removed} superseded Lance version(s) "
                   f"({dt:.0f}s, {freed / 2**30:.1f} GiB freed)")
            if con is not None:
                db.log_event(con, "info", "index", msg)
            elif log:
                log(msg)
        return out

    if not headroom_ok(collection, tbl):
        # `optimize` compacts as well as prunes (see the docstring), so it
        # does need headroom. What it must not have is a flat floor no
        # table can climb back over.
        free = free_bytes(collection)
        msg = (f"version prune deferred: {(free or 0) / 2**30:.0f} GiB free is "
               f"under what a compaction of this table needs")
        if con is not None:
            db.log_event(con, "warn", "index", msg)
        elif log:
            log(msg)
        return {"pruned": False, "reason": "low disk"}
    before = _versions(tbl)
    v0 = _version(tbl)
    t0 = time.monotonic()
    try:
        # `delete_unverified` stays FALSE by omission: it would remove
        # files Lance cannot prove are unreferenced, which is exactly the
        # file a concurrent writer has just written and not yet committed.
        tbl.optimize(cleanup_older_than=keep)
    except Exception as e:                              # noqa: BLE001
        # A prune that fails is not a failure of the caller: the table is
        # intact and larger than it needs to be, which is a cost and not
        # a fault. Never let it break an embed pass.
        msg = f"version prune skipped: {type(e).__name__}: {e}"
        if con is not None:
            db.log_event(con, "warn", "index", msg)
        elif log:
            log(msg)
        return {"pruned": False, "reason": str(e)}
    dt = time.monotonic() - t0
    latest = _table(collection) or tbl
    after, v1 = _versions(latest), _version(latest)
    # Writers keep committing while optimize runs (pubmed's embed adds a
    # version per document), and every version they add is inside the
    # window, so before - after undercounts by that many: on 2026-09-15 it
    # logged "pruned -1656" for a 146 s run. The version number counts them.
    written = None if (v0 is None or v1 is None) else max(0, v1 - v0)
    removed = None if None in (before, after, written) else before + written - after
    out = {"pruned": True, "seconds": round(dt, 1),
           "versions_before": before, "versions_after": after,
           "versions_written": written, "versions_removed": removed}
    if removed and removed > 0:
        msg = (f"pruned {removed} superseded Lance version(s), "
               f"{after} kept ({dt:.0f}s)")
        if con is not None:
            db.log_event(con, "info", "index", msg)
        elif log:
            log(msg)
    return out


def _versions(tbl) -> int | None:
    try:
        return len(tbl.list_versions())
    except Exception:                                   # noqa: BLE001
        return None


def _version(tbl) -> int | None:
    """The table's latest version number; it grows by one per commit."""
    try:
        return int(tbl.version)
    except Exception:                                   # noqa: BLE001
        return None


def table_bytes(collection) -> int | None:
    """Bytes on disk under the table directory."""
    import os
    root = str(collection.lance_dir)
    if not os.path.isdir(root):
        return None
    total = 0
    for base, _, files in os.walk(root):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return total


def headroom_ok(collection, tbl=None) -> bool:
    """Is there room for a compaction of THIS table?

    The guard this replaces was a flat 150 GiB of free space, and it
    deadlocked: below the floor nothing ran, so nothing was ever freed,
    so free space never climbed back over the floor. A collection could
    only get further from being able to fix itself.

    A proportional test cannot deadlock the same way, because the thing
    it scales with is the thing the operation shrinks. The fraction comes
    from the one measurement on record — a compaction of a 291 GiB table
    took free space down by 23 GiB before releasing anything, which is
    about 8 % — with `VECTOR_INDEX_COMPACT_HEADROOM` at 0.25 for margin,
    and an absolute floor underneath for the case where the pool is in
    trouble for reasons that have nothing to do with this table.
    """
    free = free_bytes(collection)
    if free is None:
        return True                    # cannot tell: do not block maintenance
    size = table_bytes(collection)
    need = config.VECTOR_INDEX_MIN_FREE_GB * 2**30
    if size:
        need = max(need, int(size * config.VECTOR_INDEX_COMPACT_HEADROOM))
    return free >= need


def compact_due(st: dict | None) -> bool:
    """Enough small fragments for a rewrite to earn its cost. One commit
    leaves one fragment, and a stream of small writes makes them faster
    than any pass retires them (wikipedia's import: ~1/s); every read and
    write then pays for them. But compacting that table cost 40–51 minutes
    of ~10 cores, so a handful is never worth it."""
    if not st:
        return False
    small = st.get("small_fragments")
    return small is not None and small >= config.VECTOR_INDEX_COMPACT_FRAGMENTS


def light_compact_due(st: dict | None) -> bool:
    """Small fragments enough for the LIGHT compaction (`compact(light=True)`)
    — the full one due or not: it runs first (`ensure`), and the full pass
    is then due only if small fragments remain."""
    if not st:
        return False
    small = st.get("small_fragments")
    return small is not None and small >= config.VECTOR_INDEX_LIGHT_COMPACT_FRAGMENTS


def small_fragments(collection) -> int | None:
    """The table's small fragments, and nothing else `stats` asks (the row
    count, the index statistics): the light compaction's one question, put
    every VECTOR_INDEX_LIGHT_CHECK_S. None when there is no table or it does
    not say."""
    tbl = _table(collection)
    if tbl is None:
        return None
    try:
        return dict(tbl.stats())["fragment_stats"].get("num_small_fragments")
    except Exception:   # noqa: BLE001 — an older table simply does not say
        return None


def light(collection, con=None, *, log=None) -> dict | None:
    """THE LIGHT COMPACTION ON ITS OWN CADENCE (2026-10-30): when the small
    fragments reach VECTOR_INDEX_LIGHT_COMPACT_FRAGMENTS and nothing else
    holds the table, `compact(light=True)`; None when not due. The index
    maintainer asks it every VECTOR_INDEX_LIGHT_CHECK_S, between the index's
    own passes (`ensure`, every VECTOR_INDEX_REFRESH_S), which run it first
    too. Once a pass, it let wikipedia's table drift from 206 small fragments
    to 2,101 in half an hour and held_chunks of 128 from 0.43 s to 2.45 s
    (München, #107's AFTER)."""
    parts = _parts(collection)
    if parts is not None:
        did = {p.vector_part: out for p in parts if (out := light(p, con, log=log))}
        return ({"compacted": any(o.get("compacted") for o in did.values()), "parts": did}
                if did else None)
    if busy(collection) or rewriting(collection):
        return None
    if not light_compact_due({"small_fragments": small_fragments(collection)}):
        return None
    return compact(collection, con, log=log, light=True)


def compact(collection, con=None, *, log=None, light: bool = False) -> dict:
    """Merge the small fragments a stream of small writes leaves behind.

    LIGHT (2026-10-30): the small fragments alone, `materialize_deletions`
    off, so no large fragment is rewritten — seconds, not the full pass's
    40–51 minutes — and then the book_id index's new rows folded in as a
    delta (`_refresh_scalar`). Lance's own two calls; the full compaction is
    unchanged.

    IT TAKES THE TABLE EXCLUSIVELY (`rewrite`), which `prune` never did
    and a refresh deliberately does not. A compaction rewrites fragments,
    and a writer that commits underneath takes its commit away: three of
    wikipedia's passes died that way in two days — twice as "Retryable
    commit conflict … Rewrite" (2026-09-16) and once as "Too many
    concurrent writers" (2026-09-17) — after 40–51 minutes of work each.
    So this collection's embed step and archive pass defer while it runs
    (a deferral, never an error), and it is rare enough by construction to
    make that affordable.
    """
    tbl = _table(collection)
    if tbl is None:
        return {"compacted": False, "reason": "no table"}
    if not headroom_ok(collection, tbl):
        free = free_bytes(collection)
        msg = (f"compaction deferred: {(free or 0) / 2**30:.0f} GiB free is under "
               f"what compacting this table needs "
               f"({config.VECTOR_INDEX_COMPACT_HEADROOM:.0%} of it); it writes the "
               f"new fragments before it drops the old")
        if con is not None:
            db.log_event(con, "warn", "index", msg)
        elif log:
            log(msg)
        return {"compacted": False, "reason": "low disk"}
    before = stats(collection) or {}
    what = "light compaction" if light else "compaction"
    _started(con, log, f"{what} started: {before.get('small_fragments')} small fragment(s) "
                       f"of {before.get('fragments')}, {before.get('rows')} rows; this "
                       f"collection's vector writes wait until it ends")
    ds = _dataset(tbl)
    t0 = time.monotonic()
    try:
        from . import lance_child
        with rewrite(collection):
            # in a child: Lance keeps the index files it read open (lance_child)
            if ds is not None and light:
                lance_child.compact_files(
                    ds, target_rows_per_fragment=config.VECTOR_INDEX_FRAGMENT_ROWS,
                    materialize_deletions=False)
                forget(collection)      # the child committed: the table as it is now
                _refresh_scalar(_dataset(_table(collection)))
            elif ds is not None:
                lance_child.compact_files(
                    ds, target_rows_per_fragment=config.VECTOR_INDEX_FRAGMENT_ROWS)
            elif light:
                return {"compacted": False, "reason": "no lance dataset"}
            else:
                tbl.optimize(cleanup_older_than=timedelta(
                    hours=max(0.0, config.VECTOR_INDEX_KEEP_VERSIONS_H)))
    except Exception as e:                              # noqa: BLE001
        # A compaction that loses its commit is not the caller's failure:
        # the table is intact and merely more fragmented than it could be.
        msg = f"{what} skipped: {type(e).__name__}: {e}"
        if con is not None:
            db.log_event(con, "warn", "index", msg)
        elif log:
            log(msg)
        return {"compacted": False, "reason": str(e)}
    forget(collection)
    dt = time.monotonic() - t0
    after = stats(collection) or {}
    msg = (f"{'light-' if light else ''}compacted {before.get('small_fragments')} small fragment(s) of "
           f"{before.get('fragments')} into {after.get('fragments')} ({dt:.0f}s)"
           + ("; the book_id index's new rows indexed" if light else ""))
    if con is not None:
        db.log_event(con, "info", "index", msg)
    elif log:
        log(msg)
    return {"compacted": True, "seconds": round(dt, 1), "before": before, "after": after}


def _refresh_scalar(ds) -> None:
    """The book_id index's new rows folded in as a DELTA (Lance's
    `optimize_indices` for that index alone), its deltas merged into one
    past VECTOR_INDEX_MAX_INDICES. Cheap (0.2 s for 100k rows on the bench),
    and what keeps every `book_id IN (...)` an index probe."""
    if ds is None:
        return
    # one entry per delta segment: the names, once each
    names = sorted({ix.get("name") for ix in ds.list_indices()
                    if BOOK_COLUMN in (ix.get("fields") or []) and ix.get("name")})
    if not names:
        return
    ds.optimize.optimize_indices(index_names=names, num_indices_to_merge=0)
    try:
        n = ds.stats.index_stats(names[0]).get("num_indices")
    except Exception:   # noqa: BLE001 — an older dataset simply does not say
        n = None
    if n is not None and n > config.VECTOR_INDEX_MAX_INDICES:
        ds.optimize.optimize_indices(index_names=names, num_indices_to_merge=n - 1)


def prune_due(collection) -> bool:
    """Once per VECTOR_INDEX_PRUNE_S per collection, in this process."""
    key = str(collection.lance_dir)
    now = time.monotonic()
    with _state_lock:
        last = _pruned_at.get(key)
        # None means NEVER, and that is not the same as "long ago": under a
        # monotonic clock that starts near zero — a fresh container — a
        # sentinel of 0.0 reads as "pruned moments ago" and suppresses the
        # first prune of the process. Caught by the interval test.
        if last is not None and now - last < config.VECTOR_INDEX_PRUNE_S:
            return False
        _pruned_at[key] = now
    return True


def ensure(collection, con=None, *, log=None, may_continue=None) -> dict | None:
    """The worker's automatic path: build when the table is big enough and
    has no index; refresh when enough unindexed rows accumulated. Returns
    what it did, or None for nothing.

    `may_continue` is asked before each heavy step — the prune, then the
    index work. Each is a Lance call of minutes that cannot be interrupted
    once started, so a pause is honoured BETWEEN them; the worker passes
    its `_maintenance_allowed`. Absent, every step runs (the CLI)."""
    # a SEARCHED table read from the build area first: the whole table at
    # once (a split one's parts with it), before anything rewrites it there
    moved = _take_over_if_due(collection, con, log=log, may_continue=may_continue)
    if moved is not None:
        return moved
    parts = _parts(collection)
    if parts is not None:
        # each part on its own, the pause asked between them as between steps
        did = {}
        for p in parts:
            if may_continue is not None and not may_continue():
                break
            out = ensure(p, con, log=log, may_continue=may_continue)
            if out:
                did[p.vector_part] = out
        return {"parts": did} if did else None
    go = may_continue or (lambda: True)
    if not go():
        return None
    st = stats(collection)
    if st is None:
        return None
    # THE LIGHT COMPACTION BEFORE EVERYTHING (2026-10-30): seconds, and every
    # read and write pays for each small fragment it leaves. Queued behind a
    # 253 s prune and a 305 s refresh, it let wikipedia's table sit at ~2,000
    # small fragments for part of half an hour (München: they come back at
    # 70–80 a minute; held_chunks of 128 0.08–0.25 s just after a pass,
    # 0.40–0.71 s at 339 small ones)
    lighted = None
    if light_compact_due(st):
        lighted = compact(collection, con, log=log, light=True)
        if not go():
            return lighted
        st = stats(collection) or st
    # BEFORE any of the index work, and independent of all of it: drop
    # superseded versions. This is what keeps the table from growing
    # without bound, it costs no disk headroom, and it must not be
    # reachable only through a path that a table without an index — or
    # without new rows — never takes. See `prune`.
    if prune_due(collection):
        pruned = prune(collection, con, log=log)
        if pruned.get("bytes_freed"):
            st = stats(collection) or st
        if not go():
            return pruned               # paused while the prune ran
    # the book_id index FIRST: it is cheap and every write pays for its
    # absence (build_scalar explains), including the writes the vector
    # index build itself waits behind
    if st["rows"] >= config.VECTOR_INDEX_MIN_ROWS and not st.get("book_id_indexed", False):
        with maintenance(collection):
            out = build_scalar(collection, log=log)
            # the lang BITMAP in the same step: as cheap (LANG_COLUMN)
            if out.get("built") and st.get("lang_indexed") is False:
                out["lang"] = build_lang(collection, log=log)
        if con is not None and out.get("built"):
            db.log_event(con, "info", "index",
                         f"book_id index built ({out['rows']} rows, {out['seconds']}s) — "
                         f"delete-then-insert writes probe instead of scanning")
        return out
    # a table indexed on book_id before the lang BITMAP existed gets it
    # here (LANG_COLUMN). `is False`: a table without the column has none
    if st["rows"] >= config.VECTOR_INDEX_MIN_ROWS and st.get("lang_indexed") is False:
        with maintenance(collection):
            out = build_lang(collection, log=log)
        if con is not None and out.get("built"):
            db.log_event(con, "info", "index",
                         f"lang index built ({out['rows']} rows, {out['seconds']}s) — "
                         f"a language filter reads the index instead of every row")
        return out
    if not st["indexed"]:
        if st["rows"] < config.VECTOR_INDEX_MIN_ROWS:
            # too small for an index; its fragments are still merged when idle
            return _idle_compact(collection, con, st, log)
        if _killed_stands_down(collection, con, log):
            return None
        if con is not None:
            db.log_event(con, "info", "index",
                         f"building the vector index over {st['rows']} rows "
                         f"({config.VECTOR_INDEX_TYPE}) — minutes to an hour on a large table; "
                         f"queries keep scanning meanwhile; this collection's vector writes "
                         f"wait (rdf/fts continue)")
        # THE FIRST BUILD TAKES THE TABLE, as a compaction does (2026-11-24).
        # It is one commit at the end of minutes to an hour; legi_F's, after
        # 70 minutes over 2,207,323 rows, lost it to the collection's own
        # embed commits ("Too many concurrent writers … retry_timeout of
        # 30 s", 01:39:35Z) and was to start again from nothing. It happens
        # once per table, so the writers' wait is affordable; a refresh, run
        # often and short, keeps them going (amendment 52, `rewrite`)
        with rewrite(collection):
            out = build(collection, log=log)
        if con is not None and out.get("built"):
            db.log_event(con, "info", "index",
                         f"vector index built ({out['type']}, {out['partitions']} partitions, "
                         f"{out['rows']} rows, {out['seconds']}s{_peak_said(out)}) — semantic queries "
                         f"probe instead of scan")
        return out
    # THE BASE TRAINED AGAIN ONCE THE TABLE OUTGREW IT (2026-12-01,
    # app/store/index_segments.py). A delta assigns its rows to the base's
    # centroids, and the base is trained once: wikidata's ~100k-row base held
    # 34.7M rows in 512 partitions, 2.9 s a query. A retrain is the build
    # again, sized by the table, and takes it as the first build does.
    if config.VECTOR_INDEX_RETRAIN_GROWTH > 1.0 and retrain_check_due(collection):
        from . import index_segments
        seg = segments(collection)
        parts_of = (seg["partitions"][0] if seg and seg["partitions"] else None)
        wanted = partitions_for(int(st["rows"]))
        if seg is not None and (index_segments.retrain_due(seg["rows"], config.VECTOR_INDEX_RETRAIN_GROWTH)
                                or index_segments.undersized(parts_of, wanted, int(st["rows"]))):
            if not go() or _killed_stands_down(collection, con, log):
                return None
            if con is not None:
                db.log_event(con, "info", "index",
                             f"retraining the vector index over {st['rows']} rows ({wanted} partitions): "
                             f"its base holds {seg['rows'][0]} rows in {parts_of} partitions, and its "
                             f"{len(seg['rows']) - 1} delta(s) {sum(seg['rows'][1:])} more over "
                             f"those centroids — minutes to an hour on a large table; queries use "
                             f"the old index meanwhile; this collection's vector writes wait")
            with rewrite(collection):
                out = build(collection, log=log)
            if con is not None and out.get("built"):
                db.log_event(con, "info", "index",
                             f"vector index retrained ({out['type']}, {out['partitions']} partitions, "
                             f"{out['rows']} rows, {out['seconds']}s{_peak_said(out)})")
            return {**out, "retrained": True}
    # THE INDEX BEFORE THE FRAGMENTS. An unindexed row is scanned by every
    # query; a small fragment only makes reads and writes dearer. Run as one
    # welded `optimize()` on a clock, the compaction always went first and
    # the refresh starved: wikipedia sat at 4.7M unindexed rows against a
    # 1.34M threshold while the hourly pass spent 40–51 minutes compacting
    # (2026-09-17).
    # AND THE FRAGMENTS IN THE SAME PASS (2026-10-14). Returning after the
    # refresh starved the compaction instead: normattiva embeds faster than
    # the refresh threshold, so every pass found a refresh due and none ever
    # compacted — 33,701 fragments, 19,347 of them outside the book_id index,
    # every per-document read 1–1.7 s, embedding by reuse down to ~17
    # documents a minute. The index still goes first; the compaction follows
    # when it is due, between the two `may_continue` is asked again.
    did = None
    if refresh_due(st, quiet=_quiet(collection, st)):
        with maintenance(collection):
            did = refresh(collection, con, log=log)
        if not go():
            return did
        st = stats(collection) or st
    # (the light compaction ran first, above — even where the full pass is
    # due: wikipedia's 8,246 small fragments sent it to the full one, 4.5
    # minutes of ~10 cores lost to a writer, while the light one merged 9,232
    # in 33 s. The full pass is due only if small fragments remain.)
    if lighted is not None:
        # one compaction a pass: the next pass reads the fragments again
        return {"refresh": did, "compact": lighted} if did is not None else lighted
    if compact_due(st):
        out = compact(collection, con, log=log)
        return {"refresh": did, "compact": out} if did is not None else out
    # neither threshold reached: an idle table is compacted all the same
    # (operator 2026-11-14, `idle_compact_due`). Not after a refresh in the
    # same pass: the refresh itself is not a write, but the next pass finds
    # the table as idle as this one
    if did is None and (out := _idle_compact(collection, con, st, log)) is not None:
        return out
    return did


def refresh(collection, con=None, *, log=None) -> dict:
    """Fold the rows added since the build into the index (Lance's
    optimize: compaction + index update) AND prune superseded versions.

    The pruning window is explicit because the default is not a tuning
    choice, it is a disk bill: `optimize()` with no argument keeps seven
    days of versions, and a collection fed by archive import makes a version
    per flush. Measured on the reference node: wikivec at 522,650 retained
    versions, 177 GB of `_versions` beside 291 GB of live data, on a pool
    with 116 GB free. `delete_unverified` stays False so a file that might
    still be referenced by an in-flight reader is never removed.
    """
    tbl = _table(collection)
    if tbl is None:
        return {"refreshed": False}
    free = free_bytes(collection)
    if not headroom_ok(collection, tbl):
        # optimize() COMPACTS before it prunes: it writes the new fragments
        # first and only then deletes the old ones, so it needs headroom and
        # temporarily makes a full disk fuller. Observed on the reference
        # node at 92% full — a compaction of wikivec's 291 GB table took
        # free space DOWN from 116 GB to 93 GB before it had freed anything.
        # A maintenance pass must never be the thing that fills the pool.
        #
        # The test is PROPORTIONAL to the table (headroom_ok) rather than a
        # flat floor, because a flat floor deadlocks: under it nothing runs,
        # so nothing is freed, so free space never rises back over it.
        msg = (f"vector index refresh SKIPPED: {(free or 0) / 2**30:.0f} GiB free is "
               f"under what compacting this table needs "
               f"({config.VECTOR_INDEX_COMPACT_HEADROOM:.0%} of it, floor "
               f"{config.VECTOR_INDEX_MIN_FREE_GB:.0f} GiB); "
               f"compaction needs headroom before it releases any")
        if con is not None:
            db.log_event(con, "warn", "index", msg)
        elif log:
            log(msg)
        return {"refreshed": False, "reason": "low disk", "free_gb": free / 2**30}
    before = stats(collection) or {}
    # SAID BEFORE IT RUNS (München, 2026-10-23): normattiva's night of
    # 01:00–06:00 logged nothing, and the one refresh line of 10-22 read
    # 20,838 s. A call that cannot be interrupted and logs only when it ends
    # is indistinguishable from a hang for hours.
    _started(con, log, f"vector index refresh started: {before.get('unindexed_rows')} "
                       f"unindexed rows of {before.get('rows')}, {before.get('fragments')} "
                       f"fragment(s); this collection's maintenance waits until it ends")
    ds = _dataset(tbl)
    t0 = time.monotonic()
    merged = None
    if ds is not None:
        # THE INDEX ONLY (2026-09-17): folding new rows in is what a
        # refresh is for, and `optimize()` would compact the whole table
        # on the way — the cost that kept this from running at all.
        #
        # AS A DELTA (2026-10-23). With no argument Lance folds the new rows
        # into the NEWEST index — on normattiva the 7.5M-row base, rewritten
        # whole (713 -> 719 partitions): 404.9 s for 591,591 rows on a clone,
        # against 93.1 s for a delta over the new rows alone (München; the
        # night's 20,838 s was that call starved at nice 10 under load 11.6
        # on 12 cores). A delta costs with the NEW rows, never with the table.
        #
        # IN A CHILD (2026-11-12): Lance keeps open every index file the call
        # reads, for the life of the process, and the prune deletes the ones
        # merged away: the worker pinned 4.5 GiB of them (app/store/lance_child.py).
        from . import index_segments, lance_child
        lance_child.optimize_indices(ds, num_indices_to_merge=0)
        # and the newest deltas merge BY SIZE TIERS (2026-12-01,
        # app/store/index_segments.py), the base never (retraining it is `build`):
        # merging every delta past a cap rewrote every row since the base at
        # each merge (wikidata: ~9 GB, twice in one morning). Measured
        # 2026-10-23 (IVF_PQ, nprobes 30, refine 30): 24 ms a query up to 5
        # indices, 36 ms at 9, 41 ms at 13 — VECTOR_INDEX_MAX_INDICES the
        # ceiling. Where Lance's per-segment counts cannot be read, the old
        # rule: every delta merged past the ceiling.
        forget(collection)
        seg = segments(collection)
        if seg is not None:
            k = index_segments.merge_count(seg["rows"], config.VECTOR_INDEX_MAX_INDICES)
        else:
            n = (stats(collection) or {}).get("indices")
            k = n - 1 if n is not None and n > config.VECTOR_INDEX_MAX_INDICES else 0
        if k >= 2:
            again = _dataset(_table(collection))
            if again is not None:
                lance_child.optimize_indices(again, num_indices_to_merge=k)
                merged = k
    else:
        tbl.optimize(cleanup_older_than=timedelta(
            hours=max(0.0, config.VECTOR_INDEX_KEEP_VERSIONS_H)))
    forget(collection)
    dt = time.monotonic() - t0
    after = stats(collection) or {}
    msg = (f"vector index refreshed: {before.get('unindexed_rows')} unindexed rows folded in "
           f"({dt:.0f}s); {after.get('unindexed_rows')} remain"
           + (f"; {after.get('indices')} index(es)" if after.get("indices") is not None else "")
           + (f", {merged} delta(s) merged into one" if merged else ""))
    if con is not None:
        db.log_event(con, "info", "index", msg)
    elif log:
        log(msg)
    return {"refreshed": True, "seconds": round(dt, 1), "before": before, "after": after}


def query(q, collection):
    """Apply the probing parameters to a Lance query builder when the
    collection has an index; leave a flat scan alone otherwise."""
    if has_index(collection):
        q = q.nprobes(config.VECTOR_INDEX_NPROBES)
        if (config.VECTOR_INDEX_TYPE or "").lower() != "ivf_flat" and config.VECTOR_INDEX_REFINE > 0:
            q = q.refine_factor(config.VECTOR_INDEX_REFINE)
    return q
