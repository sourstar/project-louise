"""`pack build` — a collection's documents become record shards
(pack-format.md §2, §3, §14 step 2), resumably.

Two passes over the collection's MANIFEST (never a fresh crawl of the
origin: the manifest is the deduplicated, tombstoned, in-scope view that
discovery already maintains — a PubMed revision arriving later than its
baseline record is already resolved there):

  1. PLAN — every in-scope, error-free document gets its SLICE (the
     plugin's scheme, from a cheap hint where the locator or manifest
     says enough, else a parse) into a build database beside the pack.
  2. PACK — per slice, in native-id order, records_per_shard records
     become one shard; the shard file lands atomically and is recorded
     in the same build database AFTER the rename (invariant 2: the mark
     follows the durable write). A re-run skips recorded shards; a stop
     between shards resumes at the next one; a stop inside a shard
     discards the buffer (bounded: one shard of work).

Then the manifest: slices, shards with their hashes, layers, license,
the terms text copied in, signed with the node key when one is set.
"""
import bisect
import contextvars
import json
import os
import shutil
import sqlite3
import struct
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path

from ..store import config, db
from ..format import layers as layers_mod
from ..engines import parallel, plugin_io
from ..hold import shard as shard_mod, records as hold_records
from ..plugins.base import UnindexableDocument
from . import cutoff as cutoff_mod, held_index, manifest as manifest_mod, records, slicing

BUILD_DIR = ".build"
BUILD_DB = "build.db"
RECORDS_DIR = "records"
TERMS_FILE = "TERMS.txt"
VALIDATION_FILE = "validation.json"
PLAN_PAGE = 5000
PLAN_PAGE_SQL = ("SELECT rowid, uid, native_id, path, lang, in_scope, error FROM documents "
                 "WHERE rowid>? ORDER BY rowid LIMIT ?")
#: the plan's walk in the parse pool's children: rowids per window, each
#: window read and sliced by one child, committed by the build in rowid order
PLAN_WINDOW = 50_000
PLAN_WINDOW_SQL = ("SELECT rowid, uid, native_id, path, lang, in_scope, error FROM documents "
                   "WHERE rowid>? AND rowid<=? ORDER BY rowid")
#: the in-memory record's key for its parse's issues (app/store/issues.py) — not a
#: 09 §9.5 key, so no line could carry it even if it were left on
ISSUES_KEY = "_issues"
#: a `skipped` row's reason for a document the origin retracted, followed by
#: 09 §9.4's tombstone reason (`hold snapshot create` reads it back:
#: app/hold/snapshot.py `build_tombstone_reasons`)
TOMBSTONE_PREFIX = "tombstone: "


class BuildError(RuntimeError):
    pass


class PastCutoff(BuildError):
    """A record dated after the cutoff at an origin that replaces records in
    place (app/pack/cutoff.py `REFUSES_PAST_CUTOFF`): the build is refused,
    and that period's snapshot cannot be made (app/hold/update.py's live
    chain records it missed)."""


def _refuse_uncredited_origin(collection, record: dict) -> None:
    """06 §6.4 (main 8068727): a record located IN an archive — its
    `origin` a URL under a registered archive's base — must be located in
    one the Codex credits, for the reason an uncredited archive's vectors
    are refused at import (§6.6). Aborts the build like a missing
    `origin_hash`: a record standing on work its collection never declared
    cannot be repaired by the peer who receives it. A URL can hold no raw
    `|`, so a straddling record's pieces split safely there."""
    from ..bundles.genesis import ARCHIVES
    credited = set()
    for c in layers_mod._archive_credits(collection):
        credited.add(getattr(c, "archive", None)
                     or (c.get("archive") if isinstance(c, dict) else None))
    for piece in str(record.get("origin") or "").split("|"):
        if "://" not in piece:
            continue
        for a in ARCHIVES.values():
            if a.base_url and piece.startswith(a.base_url.rstrip("/") + "/") \
                    and a.archive_id not in credited:
                raise BuildError(
                    f"{record['uid']}: located in archive {a.archive_id!r}, which "
                    f"this collection does not credit (06 §6.4); it credits "
                    f"{', '.join(sorted(x for x in credited if x)) or 'no archive'}")


@dataclass
class BuildResult:
    pack_dir: Path
    slices: int
    shards: int
    records: int
    chunks: int
    skipped: int
    interrupted: bool
    manifest_path: Path | None
    #: the skipped rows by kind — `(kind, count, one uid)`, the most first
    #: (`skipped_kinds`) — so the build SAYS what it left out
    skipped_by_kind: tuple[tuple[str, int, str], ...] = ()


def _build_db(pack_dir: Path) -> sqlite3.Connection:
    d = pack_dir / BUILD_DIR
    d.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(d / BUILD_DB, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS plan(uid TEXT PRIMARY KEY, slice TEXT NOT NULL, ord INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS shards(
      slice TEXT NOT NULL, n INTEGER NOT NULL, path TEXT NOT NULL,
      records INTEGER, chunks INTEGER, bytes INTEGER, sha256 TEXT,
      first_uid TEXT, last_uid TEXT, last_ord INTEGER, id_min INTEGER, id_max INTEGER,
      layers TEXT, written_at INTEGER,
      -- 09 §9.4's shard entry. `root` is the BitTorrent v2 pieces root the
      -- transport and the `roots` check compare; `sha256` above is a plain
      -- digest of the file and is NOT it. `records_root` and `chunks_root`
      -- are what equivalence, inheritance and the `chunks` check compare,
      -- and neither depends on the compressor.
      root TEXT, records_root TEXT, chunks_root TEXT,
      first_native_id TEXT, last_native_id TEXT,
      PRIMARY KEY(slice, n));
    CREATE TABLE IF NOT EXISTS skipped(uid TEXT PRIMARY KEY, reason TEXT);
    """)
    return con


def _meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def _set_meta(con, key, value) -> None:
    con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))


def _origin_plugin(collection) -> str:
    """The plugin whose scheme applies."""
    return collection.plugin


#: the plan's read order (slice, ord, uid). BUILT ONCE THE PLAN IS DONE, not
#: kept up row by row: the plan's commit is the build DB's single writer, and
#: a second growing B-tree per row was half its cost — bulk load, then index,
#: SQLite's own advice. Bench, 5 M synthetic rows in windows of 50,000:
#: 197 k rows/s with the index kept, 274 k without (+5.6 s to build it); on
#: wikidata's 75.9 M rows the kept index ran ~75–78 k rows/s (München,
#: 2026-10-30, multicore-audit.md item 11).
PLAN_INDEX = "CREATE INDEX IF NOT EXISTS idx_plan_slice ON plan(slice, ord, uid)"


def _plan_rows(page, plugin, origin: str, scheme, context) -> tuple[list, list]:
    """A page of manifest rows planned: `(uid, slice, ord)` for each, and
    `(uid, reason)` for each that could not be (recorded, never fatal)."""
    rows, skipped = [], []
    reason_of = getattr(plugin, "tombstone_reason", None)
    for row in page:
        if row["error"] is not None and reason_of is not None:
            # 06 §6.1's deletion signal, as the manifest holds it: the origin
            # RETRACTED this document. Recorded so that `hold snapshot create`
            # writes the tombstone with the origin's reason (09 §9.4,
            # `retracted`), never the `withdrawn` it gives a record that is
            # merely gone
            why = reason_of(row["error"])
            if why is not None:
                skipped.append((row["uid"], f"{TOMBSTONE_PREFIX}{why}"))
        # DEGRADED (in_scope 3) is held out of every stage, the records
        # included (06 §6.1, 07 §7.8: "the newer is the record in use"; one
        # unit, one document): its successor is the record
        if not db.makes_a_record(row["in_scope"], row["error"]):
            continue
        slice_name = slicing.slice_hint(origin, row, context)
        if slice_name is None:
            try:
                doc = plugin_io.canonical_doc(plugin, row)
                slice_name = slicing.slice_of(scheme, doc, int(row["native_id"]), context)
            except (UnindexableDocument, Exception) as e:   # noqa: BLE001 — recorded, never fatal
                skipped.append((row["uid"], f"plan: {type(e).__name__}: {e}"[:200]))
                continue
        try:
            ord_ = int(row["native_id"])
        except (TypeError, ValueError):
            ord_ = 0
        rows.append((row["uid"], slicing.check_slice_name(slice_name), ord_))
    return rows, skipped


#: this process's slicing context, by the manifest's path (a child computes
#: its own once: the family map and the pack's codes, read-only)
_plan_contexts: dict[str, object] = {}


def _plan_window(collection, origin: str, lo: int, hi: int) -> tuple[list, list]:
    """`_plan_rows` of the manifest rows with lo < rowid <= hi, read by this
    process through its own read-only connection — a child of the parse
    pool (`parallel.each_part`)."""
    key = str(collection.manifest_path)
    if key not in _plan_contexts:
        _plan_contexts[key] = slicing.context_for(collection, log=lambda *_: None)
    con = sqlite3.connect(Path(collection.manifest_path).resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        page = con.execute(PLAN_WINDOW_SQL, (lo, hi)).fetchall()
    finally:
        con.close()
    return _plan_rows(page, collection.plugin_instance(), origin, slicing.scheme_for(origin),
                      _plan_contexts[key])


def plan(collection, con_src, con_build, *, log=print, stop=None) -> int:
    """Pass 1. Resumable by rowid cursor. Returns rows planned this run.

    The walk is cut into rowid windows that the parse pool's children read
    and slice (`_plan_window`); this process commits them in rowid order,
    so the cursor means what it meant. Serial where the node allows one
    process. On wikidata's 75.9 M rows the serial walk ran on one core at
    70–74 k rows/s, 17–19 min (München, 2026-10-30; multicore-audit.md
    item 11)."""
    plugin = collection.plugin_instance()
    origin = _origin_plugin(collection)
    scheme = slicing.scheme_for(origin)
    # what the slicing needs beyond a record — wikidata's family map, pinned
    # by the Codex (pack-format.md §2, amended 2026-10-24); None elsewhere
    try:
        context = slicing.context_for(collection, log=log, stop=stop)
    except slicing.ContextUnavailable as e:
        raise BuildError(str(e)) from None
    last = int(_meta(con_build, "plan_rowid", -1))
    planned = 0
    t0 = time.monotonic()
    # a build DB made before the index was deferred has it: dropped while the
    # plan is walked, made again with `plan_done`
    con_build.execute("DROP INDEX IF EXISTS idx_plan_slice")

    def commit(rows, skipped, upto) -> None:
        nonlocal last, planned, t0
        con_build.execute("BEGIN IMMEDIATE")
        con_build.executemany("INSERT OR REPLACE INTO skipped(uid,reason) VALUES(?,?)", skipped)
        con_build.executemany("INSERT OR REPLACE INTO plan(uid,slice,ord) VALUES(?,?,?)", rows)
        last = upto
        _set_meta(con_build, "plan_rowid", last)
        con_build.execute("COMMIT")
        planned += len(rows)
        if time.monotonic() - t0 > 30:
            log(f"[pack build] planned {planned} documents so far")
            t0 = time.monotonic()

    top = con_src.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
    if parallel.processes() > 1 and top - last > PLAN_WINDOW:
        windows = [(collection, origin, lo, min(lo + PLAN_WINDOW, top))
                   for lo in range(last, top, PLAN_WINDOW)]
        results = parallel.each_part(_plan_window, windows)
        try:
            for (_c, _o, _lo, hi), (rows, skipped) in zip(windows, results):
                commit(rows, skipped, hi)
                if stop is not None and stop.is_set():
                    return planned
        finally:
            results.close()
    # serially: the whole walk on a one-process node, and on every node
    # what was admitted after the windows were cut
    while True:
        if stop is not None and stop.is_set():
            return planned
        # A pure ROWID walk: with `in_scope=1 AND error IS NULL` in the
        # WHERE clause SQLite may pick the scope index and sort every
        # matching row for ORDER BY rowid (a TEMP B-TREE per page — the
        # quadratic trap, observed as 500 rows/s on a 7M-row manifest).
        # The filter is applied here instead; the page size is in rowids.
        page = con_src.execute(PLAN_PAGE_SQL, (last, PLAN_PAGE)).fetchall()
        if not page:
            break
        rows, skipped = _plan_rows(page, plugin, origin, scheme, context)
        commit(rows, skipped, page[-1]["rowid"])
    # the index and the mark in one transaction: a plan marked done always
    # has its read order
    t1 = time.monotonic()
    con_build.execute("BEGIN IMMEDIATE")
    con_build.execute(PLAN_INDEX)
    _set_meta(con_build, "plan_done", "1")
    con_build.execute("COMMIT")
    log(f"[pack build] plan indexed in {time.monotonic() - t1:.1f}s")
    return planned


@dataclass(frozen=True)
class HeldRecords:
    """RECORD LINES ALREADY BUILT, taken instead of parsing (RULE 1; 02 §2.7,
    amended 2026-10-24): a daughter that changes only the slicing — a family
    map — or a re-creation that does, reuses the record lines of the
    collection it comes from byte for byte. `shard_dir` holds the parts,
    `paths` lists them (a snapshot's shards, relative to `shard_dir`). Each
    record is cut into chunks again for its part's `chunks_root` — the
    chunker, never the parser."""
    shard_dir: Path
    paths: tuple[str, ...]
    #: the parser the held lines were written by, where it is not the
    #: build's own: each line the build's parser says it would write
    #: differently (`line_moved_since`) is parsed again, the rest taken
    #: (pubmed 8 → 9, 2026-11-08); None where the parsers are the same
    parser_from: int | None = None


def held_records_of(root: Path, name: str, *, parser_from: int | None = None) -> HeldRecords:
    """The records a held collection's latest snapshot lists."""
    from ..hold import carry as carry_mod, collection as col
    snap = carry_mod.latest_snapshot(Path(root), name)
    return HeldRecords(col.shard_dir_of(Path(root), name), tuple(s.path for s in snap.shards),
                       parser_from)


#: THREADS reading the held parts' indexes: the read is a seek, a small zstd
#: frame and a JSON decode per part, mostly waiting on the disk (37,501 parts
#: of wikipedia-v8 on tank), so several in flight; the inserts stay in order,
#: one transaction per part, which is what makes the pass resumable
HELD_INDEX_READERS = 8

#: where a build keeps its held index (app/pack/held_index.py): flat sorted
#: files, not SQLite (operator, 2026-12-09)
HELD_INDEX_DIR = "held"


def _held_index(con_build, pack_dir: Path, held: HeldRecords, log, stop=None) -> bool:
    """uid → (part, frame, line) over every part `held` lists, from each
    part's own trailing index (no record decoded), as app/pack/held_index.py
    builds it; resumable, a stop honoured between its units. The indexes are
    read by HELD_INDEX_READERS threads, a bounded window ahead of the build
    (operator, 2026-10-30: "multi threading is a must, not an option").
    False when `stop` was set."""
    # the SQLite index of earlier builds (main up to 6d1914c) is dropped:
    # its pages go back to build.db's free list
    if con_build.execute("SELECT 1 FROM sqlite_master WHERE name IN ('held', 'held_in')").fetchone():
        con_build.execute("BEGIN IMMEDIATE")
        con_build.execute("DROP TABLE IF EXISTS held")
        con_build.execute("DROP TABLE IF EXISTS held_in")
        con_build.execute("COMMIT")
    total = con_build.execute("SELECT COUNT(*) FROM plan").fetchone()[0]

    def parts_from(start: int):
        with ThreadPoolExecutor(max_workers=HELD_INDEX_READERS, thread_name_prefix="held-index") as ex:
            window: deque = deque()
            ahead = iter(range(start, len(held.paths)))
            try:
                for k in ahead:
                    window.append(ex.submit(records.read_index, held.shard_dir / held.paths[k]))
                    if len(window) >= 2 * HELD_INDEX_READERS:
                        break
                while window:
                    fut = window.popleft()
                    nxt = next(ahead, None)
                    if nxt is not None:
                        window.append(ex.submit(records.read_index, held.shard_dir / held.paths[nxt]))
                    yield fut.result().uids
            finally:
                for f in window:
                    f.cancel()

    return held_index.build(pack_dir / BUILD_DIR / HELD_INDEX_DIR, held.paths, parts_from, total, log,
                            stop=stop)


#: a held build's task row names its document and where the children look
#: it up themselves: the build's held index and the parts' root. The
#: build's thread sends a uid, nothing it had to read (2026-10-30)
HELD_INDEX, HELD_DIR = "_held_index", "_held_dir"
#: the parser version the held lines were written by (`HeldRecords.parser_from`)
HELD_FROM = "_held_parser"

#: this process's read-only handles, by path (a child keeps them across tasks)
_ro_cons: dict[str, sqlite3.Connection] = {}


def _ro(path: str) -> sqlite3.Connection:
    con = _ro_cons.get(path)
    if con is None:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60, check_same_thread=False)
        con.row_factory = sqlite3.Row
        _ro_cons[path] = con
    return con


#: what `prefetch_held` attaches to a row: its `held` row (or None) and its
#: manifest row (or None), looked up for a whole part at once
HELD_AT, HELD_SRC = "_held_at", "_held_src"


def prefetch_held(collection, rows: list[dict]) -> None:
    """A part's held entries (one index lookup) and manifest rows (`IN`
    queries), attached to each row (HELD_AT, HELD_SRC) — `held_or_parsed`
    looked each up alone: two point queries a record, 34 % of a busy child
    in wikidata-bge's build (München's py-spy, 2026-10-31). In the child,
    on its own copies."""
    if not rows:
        return
    uids = sorted({r["uid"] for r in rows})
    held = held_index.lookup(rows[0][HELD_INDEX], uids)
    src: dict[str, dict] = {}
    man = _ro(str(collection.manifest_path))
    for i in range(0, len(uids), 900):
        part = uids[i:i + 900]
        marks = ",".join("?" * len(part))
        for r in man.execute("SELECT uid, native_id, path, lang, txt_hash FROM documents "
                             f"WHERE uid IN ({marks})", part):
            src[r["uid"]] = dict(r)
    for r in rows:
        r[HELD_AT] = held.get(r["uid"])
        r[HELD_SRC] = src.get(r["uid"])


def held_or_parsed(collection, plugin, row: dict) -> tuple[dict, int, bytes, dict[str, str]]:
    """The parse pool's "held-record" work, one document, found BY THE
    CHILD: its held line from the build database, its chunks cut again
    (`_record_from_line`) — or, where no held line is for it, its manifest
    row, PARSED, as a build by the book would: skipped, it left the SHARD
    quietly short of a record the manifest lists (invariant 11; 2026-10-30).

    IN THE POOL, not in the build's own process: taken in one process,
    wikipedia-v8's rebuild of 52.9 M records ran on one core of the eight
    the profile allowed (München, 2026-10-30: 75-97 % of one core, ~9 k
    records/s), the second time a records build ran single-threaded."""
    found = row[HELD_AT] if HELD_AT in row else \
        held_index.lookup(row[HELD_INDEX], [row["uid"]]).get(row["uid"])
    line = None
    for path, frame, at_line in found or ():
        got = records.read_record_at(os.path.join(row[HELD_DIR], path), int(frame), int(at_line))
        if got.get("uid") == row["uid"]:    # a key two uids share: the other's line is not this one
            line = got
            break
    src = None
    if line is not None:
        # A LINE ANOTHER PARSER WROTE, whose line the build's parser writes
        # with its `origin` alone rewritten (`carried_origin`: wikipedia 5 ->
        # 6, the page in place of the byte range; 02 §2.4 A1c): that line,
        # never parsed. Otherwise the line as held, and `moved` says whether
        # the build's parser writes it differently (`line_moved_since`)
        line, moved = _from_parser(plugin, row.get(HELD_FROM), line)
        # A HELD LINE IS TAKEN UNLESS THE MANIFEST PROVES ITS UNIT CHANGED
        # (2026-10-31): wikipedia's archive-layer lines were cut from
        # locators without the page_props segment; their rows now name the
        # whole unit, and its hash (txt_hash) is not the line's origin_hash.
        # Such a line is parsed again, so the record holds what the origin
        # gives (invariant 11). No txt_hash (a re-discovered row) is no
        # evidence: the line is taken, as RULE 1 has it.
        src = row[HELD_SRC] if HELD_SRC in row else _ro(str(collection.manifest_path)).execute(
            "SELECT uid, native_id, path, lang, txt_hash FROM documents WHERE uid=?",
            (row["uid"],)).fetchone()
        # THE SAME BYTES AT ANOTHER LOCATOR — a page of a dated dump's next
        # run — needs nothing here since wikipedia's parser 6 (09 §9.5 amended
        # 2026-11-17, "Choice B"): the line's `origin` names the page, not its
        # bytes, so the row's origin IS the line's and the line is taken as it
        # is. Parser 5's lines named the run's byte range and were carried
        # here with the row's `origin` until then (ORIGIN_MOVES_ALONE, retired
        # from the build); an update of a collection on 5 is refused
        # (app/hold/update.py `origin_names_run`)
        if (src is None or not src["txt_hash"] or src["txt_hash"] == line.get("origin_hash")) \
                and not moved and _moved_origin(collection, plugin, src, line) is None:
            if not _judges_parts(collection, plugin):
                return _record_from_line(collection, line)
            # A UNIT WITH PARTS BESIDE IT (the Met's, the Louvre's images):
            # RAGE's held unit, unchanged (app/rage/unit_parts.py; operator,
            # 2026-12-24) — its own file by content, each part by its size,
            # its degraded mark — and then its plates go with the line, for
            # the part's container; otherwise parsed, as by the book
            if src is not None and src["path"]:
                got = plugin.held_unit(Path(src["path"]), line)
                if got.moved is None:
                    return _record_from_line(collection, line, plates=got.plates)
    if src is None:
        src = row[HELD_SRC] if HELD_SRC in row else _ro(str(collection.manifest_path)).execute(
            "SELECT uid, native_id, path, lang FROM documents WHERE uid=?", (row["uid"],)).fetchone()
    if src is None:
        raise LookupError(f"{row['uid']}: neither held nor in the manifest")
    return _record_of(collection, plugin, {k: src[k] for k in ("uid", "native_id", "path", "lang")})


def _parser_moved(plugin, parser_from, line: dict) -> bool:
    """The held line was written by another parser (`parser_from`) and the
    build's own says it would write this one differently
    (`line_moved_since`): it is parsed again, as a build by the book
    would. A plugin that declares no rule has every line parsed — and
    `records build` refuses such a source before it gets here."""
    return _from_parser(plugin, parser_from, line)[1]


def _from_parser(plugin, parser_from, line: dict) -> tuple[dict, bool]:
    """`(the line the build's parser writes for a held line parser
    `parser_from` wrote, whether it must be parsed instead)`. The same
    parser: the line, taken. A plugin that writes the line with its `origin`
    rewritten (`carried_origin(origin, native_id, version)`, a pure
    function of the line; wikipedia 5 -> 6) and its `keys` as it orders them
    (`carried_keys`; wikidata 3 -> 4): the rewritten line, taken
    (02 §2.4 A1c, 02 §2.7 amended 2026-11-17). Else the line, parsed again
    where `line_moved_since` says it moved, or where the plugin declares no
    rule at all."""
    if parser_from is None or int(parser_from) == int(getattr(plugin, "PARSER_VERSION", -1)):
        return line, False
    carry = getattr(plugin, "carried_origin", None)
    if callable(carry) and line.get("origin"):
        got = carry(line["origin"], line.get("native_id"), int(parser_from))
        # and its `keys` as the build's parser writes them (`carried_keys`:
        # wikidata 3 -> 4 sorts them, 09 §9.5) — a line taken with the old
        # order would be a parser-4 record parser 4 never writes
        keys = plugin_io.carried_keys(plugin, line.get("keys"), int(parser_from)) if got is not None else None
        if got is not None and keys is not None:
            return {**line, "origin": got, "keys": keys}, False
    moved = getattr(plugin, "line_moved_since", None)
    return line, (True if not callable(moved) else bool(moved(line, int(parser_from))))


def _origin_moved(collection, plugin, src, line: dict) -> bool:
    """The row locates its record in ANOTHER origin unit than the held line
    names — the same bytes, sent again in a later PubMed update file
    (docs/notes/pubmed-updatefiles.md §4): a build by the book writes the
    row's `origin`, so the line is parsed again rather than taken with the
    old one. A row with no locator, or one the base does not reach, proves
    nothing and the line is taken, as before."""
    return _moved_origin(collection, plugin, src, line) is not None


def _moved_origin(collection, plugin, src, line: dict) -> str | None:
    """`_origin_moved`'s answer as the row's own `origin` (09 §9.5), or None
    where the line's still holds."""
    if src is None or not src["path"] or not line.get("origin"):
        return None
    try:
        # a Row's `in` reads its values, never its keys
        nid = src["native_id"] if "native_id" in src.keys() else None  # noqa: SIM118
        here = plugin_io.record_origin(plugin, src["path"], collection.corpus_dir, nid)
    except (plugin_io.OriginOutsideBase, ValueError, OSError):
        return None
    return here if here != line["origin"] else None


def _judges_parts(collection, plugin) -> bool:
    """Its records carry figures (09 §9.3 `record_line` >= 2) and its plugin
    judges a held unit's parts (`held_unit`, app/rage/unit_parts.py)."""
    return (int(getattr(getattr(collection, "codex", None), "record_line", 1) or 1) >= 2
            and callable(getattr(plugin, "held_unit", None)))


def _record_from_line(collection, line: dict, *, plates: dict[str, str] | None = None
                      ) -> tuple[dict, int, bytes, dict[str, str]]:
    """`_record_of`'s answer for a record line already built: the line as
    it is, its layer, and its chunks cut again for the part's
    `chunks_root` (a pure function of the line's sections, invariant 3).
    `plates`: a held unit's plates ({sha256: href}, `held_unit`), named for
    the part's figures container as a parse names them."""
    native_id = int(line["native_id"])
    resolved = _layers_of(collection)
    layer = resolved.index(native_id)
    chunks = 0
    chunk_blob = bytearray()
    for c in resolved.chunker_at(layer)(
            line["uid"], native_id, [tuple(s) for s in line.get("sections") or []],
            title=line.get("title")):
        chunks += 1
        chunk_blob += hold_records.chunk_contribution(c["id"], c["text"])
    return {**line, "layer": layer, "chunks": chunks}, layer, bytes(chunk_blob), dict(plates or {})


#: PROCESSES writing the parts. In the build's own thread, compression
#: (zstd 9, ~37 ms per MB) and the pieces root were most of its time
#: (München's samples, 2026-10-30); on writer THREADS (#68) they still
#: shared its GIL — write_shard's index and the pieces root's per-block
#: loop are Python — and the build reached ~6 of 8 cores. A writer process
#: gets the part's encoded lines and returns its file's ShardInfo and three
#: roots. The records' order, the parts' numbering and every database write
#: stay in the build's thread. Serial (one parse process: the tests, a
#: one-core node), the writers are threads.
def part_writers() -> int:
    return max(2, parallel.processes() // 2)


def figure_writers() -> int:
    """Parts whose figures containers are written at once (`FIGURE_WRITERS`,
    2 by default; München, 2026-12-24: the Louvre's update wrote one part's
    container at a time, its readers latency-bound on small files, the parse
    pool idle behind it). Each part's container is its own spool and file;
    the parts are still recorded in their order (`commit_written`)."""
    return max(1, int(config.FIGURE_WRITERS))


def writer_answer(fut, what: str):
    """A part writer's answer. A writer the kernel killed for memory ends
    the pass as a parse child's kill does — MemoryKilled, exit 137, held by
    its supervisor — never as a crash run again (München, 2026-12-09,
    18:20:32Z: louise-write killed at 2.41 GB anon, the BrokenProcessPool
    read as exit 1, the retry relaunched at 18:21:34Z)."""
    try:
        return fut.result()
    except BrokenProcessPool as e:
        parallel.raise_if_killed(what, e, killed="a part writer")
        raise


def writer_submit(pool, what: str, fn, *args):
    """`pool.submit(fn, *args)`, a kill noticed at the submit read as
    `writer_answer` reads it."""
    try:
        return pool.submit(fn, *args)
    except BrokenProcessPool as e:
        parallel.raise_if_killed(what, e, killed="a part writer")
        raise


def part_writer_pool():
    """The build's writers, made ONCE per build (a spawned process imports
    the app: ~1-2 s, measured per slice when the parse pool respawned)."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    from ..engines import oom_hold
    if parallel.processes() <= 1:
        return ThreadPoolExecutor(max_workers=part_writers(), thread_name_prefix="part-writer")
    oom_hold.baseline()                     # read BEFORE a writer can be killed
    return ProcessPoolExecutor(max_workers=part_writers(), mp_context=multiprocessing.get_context("spawn"),
                               initializer=parallel.child_start,
                               initargs=(parallel.name_process, parallel.WRITE_COMM))


#: THE LINE TRAVELS COMPRESSED (München's profile of wikidata's held build,
#: 2026-10-31: the build's own process at `_recv` 34.8 %, `_send` 15.6 %,
#: `dumps` 6.7 % — every line crossed child → build → part writer, two pipes
#: on one Python thread, ~6,700 records/s on 6.4 of 12 cores). Encoded in
#: the child, a line is compressed there too (zstd level 1, the codec the
#: part itself uses), and only the part's writer expands it: measured with
#: ~5 KB wikidata-like lines, 4.8× fewer bytes and 22 → 6-7 µs of the
#: receiving process per record. Lossless, so every part's bytes are the
#: same. The standard alternative — shared memory, no copy at all — needs
#: /dev/shm sized in every container and a lifecycle per block; it pays
#: only if this is not enough.
SHIP_LEVEL = 1

#: IN BATCHES, not a line at a time (python-hot-spots.md "C", 2026-11-02): a
#: pyarrow `compress` call costs a fixed 25-42 µs whatever the line's size —
#: 15-18 % of the child for small records. A child's task compresses its
#: lines together, SHIP_BATCH_RECORDS or SHIP_BATCH_BYTES at a time,
#: whichever comes first, and each record carries `(batch, start, end)`: its
#: line is `raw[start:end]` of the batch's expanded bytes. One task's answer
#: is pickled as one object, so a batch crosses the pipe ONCE however many
#: records name it (pickle's memo). A batch a part boundary cuts in two goes
#: to both parts' writers — at most two batches a part — which is why a
#: batch stays small: 64 records amortise the call 64 times, and against
#: the 2,000 records of a wikipedia part (20,000 wikidata, 30,000 pubmed) two
#: shared batches are at most ~6 % more bytes for its writer; a book over
#: SHIP_BATCH_BYTES is a batch of its own. Lines compressed together also
#: compress better than one by one. The bytes written are the same: the same
#: lines in the same order, lossless. THE STANDARD ALTERNATIVE: a zstd
#: context REUSED across calls (python-zstandard's ZstdCompressor; the
#: stdlib's compression.zstd from Python 3.14) compresses a line as its own
#: frame without the fixed cost pyarrow's one-shot call pays. It needs a new
#: dependency or 3.14, and pays only if a part's writer must never receive
#: another part's lines.
SHIP_BATCH_RECORDS = 64
SHIP_BATCH_BYTES = 256 << 10


def ship_lines(results: list[tuple[bool, object]]) -> None:
    """IN PLACE: every answered record's line — `with_line`'s bytes under
    LINE_KEY — replaced by its place in a compressed batch,
    `((compressed, raw_size), start, end)`, the batch tuple SHARED by its
    records. Lines in result order; a failed row, or a record whose line
    the child did not encode (a Parquet part), is left as it is."""
    import pyarrow as pa
    codec = None
    members: list[tuple[dict, int, int]] = []
    lines: list[bytes] = []
    size = 0

    def flush() -> None:
        nonlocal codec, size
        if not lines:
            return
        if codec is None:
            codec = pa.Codec("zstd", compression_level=SHIP_LEVEL)
        raw = b"".join(lines)
        batch = (bytes(codec.compress(raw)), len(raw))
        for record, start, end in members:
            record[LINE_KEY] = (batch, start, end)
        members.clear()
        lines.clear()
        size = 0

    for ok, value in results:
        if not ok or not isinstance(value, tuple) or not value or not isinstance(value[0], dict):
            continue
        record = value[0]
        line = record.get(LINE_KEY)
        if not isinstance(line, bytes):
            continue
        members.append((record, size, size + len(line)))
        lines.append(line)
        size += len(line)
        if len(lines) >= SHIP_BATCH_RECORDS or size >= SHIP_BATCH_BYTES:
            flush()
    flush()


def _shipped(x) -> bool:
    """Is `x` a line's place in a batch (`ship_lines`)?"""
    return isinstance(x, tuple) and len(x) == 3 and isinstance(x[0], tuple)


def _unship_all(shipped: list) -> list[bytes]:
    """The lines, each batch expanded ONCE however many of them it holds.
    A raw line (bytes) is taken as it is: encoded, never shipped."""
    import pyarrow as pa
    codec = None
    expanded: dict[int, bytes] = {}       # id(batch) -> its raw bytes; the batches live in `shipped`
    out: list[bytes] = []
    for x in shipped:
        if isinstance(x, (bytes, bytearray)):
            out.append(bytes(x))
            continue
        batch, start, end = x
        raw = expanded.get(id(batch))
        if raw is None:
            if codec is None:
                codec = pa.Codec("zstd")
            comp, size = batch
            raw = expanded[id(batch)] = bytes(codec.decompress(comp, decompressed_size=size))
        out.append(raw[start:end])
    return out


def _unship(shipped) -> bytes:
    """One line, as `_unship_all` gives it."""
    return _unship_all([shipped])[0]


def _write_part(path: Path, buf: list[dict], lines: list | None, record_line: int,
                chunk_blobs: list[bytes]):
    """One closed part's bytes and its three roots (09 §9.4), in a writer
    process (or thread): what `close_shard` did inline, in the same order.
    `lines` arrive as the child shipped them (`ship_lines`), and are
    expanded a batch at a time as they are written (`_unship_stream`)."""
    if lines is not None:
        lines = _unship_stream(lines)
    info = records.write_shard(path, buf, record_line=record_line, lines=lines)
    return (info, shard_mod.pieces_root_of(path),
            hold_records.records_root(r["content_hash"] for r in buf),
            hold_records.chunks_root_of(b"".join(chunk_blobs)))


def _write_part_columns(path: Path, cols: tuple, batches: list, batch_sizes, at_batch, at_start,
                        at_end, record_line: int, chunk_blob: bytes):
    """`_write_part` for a part whose every line was shipped by the child,
    handed over as COLUMNS: what `write_shard` reads of a record when its
    line is given (uid, native_id, chunks), the content hashes for the
    records root, and the lines as the compressed BATCHES that hold them
    (`ship_lines`) with, per record, its batch's number and its line's two
    offsets. A list of dicts and a tuple a line were pickled object by
    object on the build's GIL — `_send` 35 % of its threads after #149
    (München, 2026-10-31); this is a few objects a part. Each batch is
    expanded once. The bytes written are the same: the same lines, in the
    same order.

    STREAMED (München, 2026-12-09, 18:20:32Z: the wikidata retry's writer
    killed at 2.41 GB anon in a 16 GiB container beside twelve ~1 GB parse
    children): every batch was expanded at once and every line then COPIED
    out of it, the part held twice — measured +1,004 MiB for a 477 MiB part,
    2.10x its bytes. A line is now a view into its batch, expanded when its
    first line is reached and let go once the frame that holds its last line
    is written: the writer holds what it was sent (compressed) and one
    frame. The bytes written are the same."""
    uids, native_ids, chunks, hashes = cols
    lines = _lines_streamed(batches, batch_sizes, at_batch, at_start, at_end)
    recs = [{"uid": u, "native_id": n, "chunks": c} for u, n, c in zip(uids, native_ids, chunks)]
    info = records.write_shard(path, recs, record_line=record_line, lines=lines)
    return (info, shard_mod.pieces_root_of(path), hold_records.records_root(hashes),
            hold_records.chunks_root_of(chunk_blob))


def _lines_streamed(batches: list, batch_sizes, at_batch, at_start, at_end):
    """Each record's line, in order, as a view into its batch: a batch is
    expanded when the first line in it is reached, and only the views that
    `write_shard`'s open frame still holds keep it. A batch met again after
    another (never, as the children ship) is expanded again — the same
    bytes, a second decompression."""
    import pyarrow as pa
    codec = pa.Codec("zstd")
    open_k, raw = -1, memoryview(b"")
    for k, a, b in zip(at_batch, at_start, at_end):
        if k != open_k:
            raw = memoryview(codec.decompress(batches[k], decompressed_size=batch_sizes[k]))
            open_k = k
        yield raw[a:b]


def _unship_stream(shipped: list):
    """`_unship_all`'s lines one at a time, a batch expanded when its first
    line is reached and held only by its lines' views (`_lines_streamed`).
    A raw line (bytes) is taken as it is."""
    import pyarrow as pa
    codec = None
    open_id, raw = None, memoryview(b"")
    for x in shipped:
        if isinstance(x, (bytes, bytearray)):
            yield bytes(x)
            continue
        batch, start, end = x
        if id(batch) != open_id:
            if codec is None:
                codec = pa.Codec("zstd")
            comp, size = batch
            raw = memoryview(codec.decompress(comp, decompressed_size=size))
            open_id = id(batch)
        yield raw[start:end]


def _columns_of(buf: list[dict], lines: list) -> tuple | None:
    """The columnar hand-over of a part (`_write_part_columns`): the
    columns, the distinct batches its lines are in (in order of first use)
    and their raw sizes, and per record its batch's number and offsets — or
    None when a line was not shipped by the child (the part goes as
    before)."""
    from array import array
    if not lines or not all(_shipped(x) for x in lines):
        return None
    cols = ([r["uid"] for r in buf], [r.get("native_id") for r in buf],
            [r.get("chunks") for r in buf], [r["content_hash"] for r in buf])
    batches: list[bytes] = []
    sizes = array("q")
    number: dict[int, int] = {}          # id(batch) -> its place in `batches`; alive in `lines`
    at_batch, at_start, at_end = array("q"), array("q"), array("q")
    for batch, start, end in lines:
        k = number.get(id(batch))
        if k is None:
            k = number[id(batch)] = len(batches)
            batches.append(batch[0])
            sizes.append(batch[1])
        at_batch.append(k)
        at_start.append(start)
        at_end.append(end)
    return cols, batches, sizes, at_batch, at_start, at_end


#: a record's line, written by the pool's child (`with_line`) and taken by
#: the part's writer: encoding every line in the build's own process was its
#: largest serial cost (München's stack samples, 2026-10-30: json.dumps in
#: `canonical_line` under `write_shard`, in the main thread)
LINE_KEY = "_line"


#: what the build's own thread reads of a record once its line is encoded:
#: the ordering and the part (uid, native_id), the roots and the manifest
#: (content_hash), the refusals (origin_hash, origin), the index (chunks),
#: the cutoff (date, and `extra`'s RECORD_EXTRA_KEYS) and the issues
PARENT_KEYS = ("uid", "native_id", "content_hash", "origin_hash", "chunks", "origin", "date",
               ISSUES_KEY, LINE_KEY)


def _slim(record: dict) -> dict:
    """The record as the build's thread needs it, its line encoded: the
    article's text crossed back from the child twice (in the dict and in
    the line) and was unpickled under the GIL only to be dropped
    (2026-10-30)."""
    out = {k: record[k] for k in PARENT_KEYS if k in record}
    extra = record.get("extra") or {}
    kept = {k: extra[k] for k in cutoff_mod.RECORD_EXTRA_KEYS if k in extra}
    if kept:
        out["extra"] = kept
    return out


def with_line(collection, got: tuple[dict, int, bytes, dict[str, str]]):
    """The child's answer with the record's line already encoded — the same
    `canonical_line` the writer would call, on the same dict, which the
    parent changes in nothing the line holds (it removes only ISSUES_KEY,
    no key of the line's shape) — and the record SLIMMED to what the
    parent reads (`_slim`). A Parquet part encodes its own cells from the
    whole record, and a figures line (`record_line` 2) has its plates
    written by the parent: both keep the record whole. The line is left
    raw here; its task ships the task's lines together (`ship_lines`)."""
    from app.hold.codex import container_of
    record, layer, blob, plates = got
    codex = getattr(collection, "codex", None)
    record_line = int(getattr(codex, "record_line", 1) or 1)
    if container_of(codex) == "parquet":
        return got
    record[LINE_KEY] = records.canonical_line(record, record_line=record_line)
    if record_line != 1:
        return got
    return _slim(record), layer, blob, plates


#: the layers of the collection the running records task cuts
#: (`compute_records`), resolved once for the task and dropped with it
_task_layers: contextvars.ContextVar = contextvars.ContextVar("pack_build_task_layers", default=None)


def _layers_of(collection) -> layers_mod.Resolved:
    """The running task's resolution when it was made for THIS collection
    object (identity, never a name), else one made now: a record cut
    outside a task (the CLI's, `hold check`'s origin line) resolves its
    layers once, where `layer_index` and `chunker_for_document` resolved
    them three times."""
    got = _task_layers.get()
    if got is not None and got.collection is collection:
        return got
    return layers_mod.Resolved(collection)


def compute_records(kind: str, collection, rows: list[dict]) -> list[tuple[bool, object]]:
    """The parse pool's "record" and "held-record" task (`parallel._compute`,
    in a child or in-process): one (ok, value) per row, in order — the
    value `with_line`'s answer, a failure `{"type", "msg"}` for its row
    alone — and the task's lines then shipped in batches (`ship_lines`).

    What does not change from one record to the next is resolved once a
    task, not once a record: the plugin, and the collection's layers
    (python-hot-spots.md "C": `layers_for` three times a record, 6-15 % of
    the child). A layer resolution that fails is left to each row, which
    then fails on its own as it did."""
    if kind == "held-record":
        # the part's lookups in two queries, not two per record (prefetch_held)
        rows = [dict(r) for r in rows]    # the caller's rows unchanged (inline, they are its own)
        try:
            prefetch_held(collection, rows)
        except Exception:   # noqa: BLE001 — each row then looks itself up, as before
            pass
    try:
        plugin = collection.plugin_instance()
    except Exception as e:   # noqa: BLE001 — every row's own failure, as when each asked
        return [(False, {"type": type(e).__name__, "msg": str(e)[:500]}) for _ in rows]
    try:
        resolved = layers_mod.Resolved(collection)
    except Exception:   # noqa: BLE001 — each row resolves, and fails, on its own
        resolved = None
    make = held_or_parsed if kind == "held-record" else _record_of
    # THE PLATES READ ONCE (app/pack/plate_cache.py): a parsed record's plates,
    # just read by its fetch, kept on the fast cache for its shard's container
    from . import plate_cache
    keep = (plate_cache.place(collection)
            if kind == "record" and getattr(plugin, "PLATE_CACHE", False) else None)
    out: list[tuple[bool, object]] = []
    token = _task_layers.set(resolved)
    try:
        for row in rows:
            try:
                value = with_line(collection, make(collection, plugin, row))
                out.append((True, value))
                if keep is not None and not row.get(NO_PLATE_CACHE):
                    plate_cache.keep_record(plugin, row, value[3], keep)
            except Exception as e:   # noqa: BLE001 — recorded per document by the build
                out.append((False, {"type": type(e).__name__, "msg": str(e)[:500]}))
    finally:
        _task_layers.reset(token)
    ship_lines(out)
    return out


def _refuse_unsorted_keys(plugin, uid: str, keys) -> None:
    """09 §9.5: a record's `keys` are sorted by bytes. A plugin parsing at its
    CURRENT parser that writes them otherwise is this code's defect, never
    the document's: the build stops (a ShardFormatError ends it, below).
    A kept older parser writes the order it always wrote, byte for byte
    (invariant 3; wikidata 3's own id first, operator's "B" 2026-12-12)."""
    keys = list(keys or [])
    if keys == sorted(keys, key=lambda k: k.encode("utf-8")):
        return
    from ..engines.collections import PLUGIN_REGISTRY
    current = PLUGIN_REGISTRY.get(getattr(plugin, "source_id", None))
    if current is not None and int(getattr(plugin, "PARSER_VERSION", -1)) < \
            int(getattr(current, "PARSER_VERSION", -1)):
        return
    raise records.ShardFormatError(f"{uid}: `keys` not sorted by bytes (09 §9.5), the parser wrote "
                                   f"{keys[:4]}{'…' if len(keys) > 4 else ''}")


def _record_of(collection, plugin, row) -> tuple[dict, int, bytes, dict[str, str]]:
    # a unit the row's locator names only in part is never cut (invariant 11):
    # the build stops, below, as for an origin it cannot locate
    why = plugin_io.stale_unit(plugin, row, collection)
    if why:
        raise plugin_io.StaleUnit(f"{row['uid']}: {why}")
    doc = plugin_io.canonical_doc(plugin, row)
    _refuse_unsorted_keys(plugin, row["uid"], doc.keys)
    native_id = int(row["native_id"])
    sections = [[name or "", body or ""] for name, body in doc.sections]
    resolved = _layers_of(collection)
    layer = resolved.index(native_id)
    # The chunks are counted AND folded into this document's contribution to
    # the shard's `chunks_root` (09 §9.4) in one pass. It is done here, in
    # the parse pool's child, because parse + chunk + hash per document is
    # the whole cost of a pack pass (amendment 47) and re-chunking in the
    # parent to compute the root would double it. The parent concatenates
    # these blobs in record order and hashes once.
    chunks = 0
    chunk_blob = bytearray()
    for c in resolved.chunker_at(layer)(doc.uid, native_id, doc.sections, title=doc.title):
        chunks += 1
        chunk_blob += hold_records.chunk_contribution(c["id"], c["text"])
    record = {
        "uid": doc.uid, "native_id": str(row["native_id"]), "lang": doc.language or "und",
        "title": doc.title or "", "creators": list(doc.creators or []),
        "date": doc.date, "subjects": list(doc.subjects or []), "keys": list(doc.keys or []),
        "sections": sections, "extra": dict(doc.extra or {}),
        "layer": layer, "chunks": chunks,
        # 09 §9.5's `origin`, relative to the origin base and never an
        # absolute local path: the record travels, and this machine's
        # `/mnt/…` locates nothing on the peer that receives it. Half of
        # invariant 11 — `origin_hash` below is the hash of the bytes this
        # locates — and what makes `records-vs-origin` a check a stranger
        # can run at all.
        "origin": plugin_io.record_origin(plugin, row["path"],
                                          collection.corpus_dir, row["native_id"]),
        "content_hash": records.content_hash(doc.title or "", sections),
        "origin_hash": doc.raw_hash,
    }
    # 09 §9.5's `figures`, iff the Codex says `record_line` 2. Written from
    # the key's PRESENCE, never from emptiness: `record_line` 1 is defined
    # as the line WITHOUT the key, so a figureless book in a plates
    # collection carries `"figures": []` and a book in a text collection
    # carries no key at all. `record_line` is inside `collection_id`, so
    # the two shapes are two different collections and a line that guessed
    # would put one collection's records under the other's id.
    #
    # After `content_hash`, and that is the whole design: a figure is not
    # text, its caption already lives in `sections`, so gaining plates
    # changes no content hash and re-uses every text vector (02 §2.3).
    plates: dict[str, str] = {}
    line = int(getattr(getattr(collection, "codex", None), "record_line", 1) or 1)
    if line >= 3:
        # 09 §9.5 `origin_gaps`: what the origin did not give for this record,
        # as the parse found it (`CanonicalDoc.origin_gaps`); `[]` when whole.
        # After `content_hash`: what the record holds is unchanged
        record["origin_gaps"] = records.origin_gaps(getattr(doc, "origin_gaps", None))
    if line >= 2:
        record["figures"] = [f.as_record() for f in (doc.figures or [])]
        # WHERE THE BYTES ARE, for the container pass — {hash: href}, and
        # never the bytes themselves. The child has the epub open and could
        # hand them over for free, but the corpus holds ~51 GB of plates
        # and every one of them would be pickled back through the pool.
        # An href is a few dozen bytes and the parent re-opens the book,
        # which is still in the page cache.
        #
        # DISTINCT plates, where `figures` above lists APPEARANCES: the
        # container stores each once (09 §9.5), and a book repeating one
        # plate 703 times would otherwise read it 703 times. Every plate
        # is here whatever its type or size — SVG, GIF, over a cap — since
        # 08 §8.7's amendment of 2026-10-25 ("Every plate"): the container
        # stores opaque bytes and only display applies the closed list. A
        # `carried` False entry (a record from before it) has no bytes to
        # fetch, and the container must not hold any.
        plates = {f.sha256: f.href for f in (doc.figures or []) if f.carried}
    # THE ORIGIN'S INCONSISTENCIES this parse met (06 §6.1, amended
    # 2026-10-25), beside the record and never in its line: `canonical_line`
    # writes 09 §9.5's keys alone, and `pack_slices` pops this one before the
    # record is buffered. A list (possibly empty) means "parsed"; a record
    # taken from a held line has none, and records nothing.
    record[ISSUES_KEY] = [(i.code, i.detail) for i in (doc.issues or [])]
    # NOTE: no validation here. This runs in a parse-pool child, where an
    # exception becomes one skipped row rather than a failed build — so a
    # fidelity defect raised here would quietly DROP documents from the
    # pack, which is worse than what it was meant to prevent. The check
    # belongs in pack_slices, in the process that can abort.
    return record, layer, bytes(chunk_blob), plates


def _refuse_too_many_figures(record: dict) -> None:
    """08 §8.7's cap on what a record may name: over it the BUILD aborts, as
    for a missing `origin_hash` — dropping figures would re-aim every
    `[Illustration…]` marker after them (09 §9.5)."""
    from ..hold import figures as figures_mod
    n = len(record.get("figures") or [])
    if n > figures_mod.MAX_PER_RECORD:
        raise ValueError(f"{record['uid']}: names {n:,} figures, over 08 §8.7's "
                         f"{figures_mod.MAX_PER_RECORD:,} per record; not packed")


def _unreadable(uid: str, wanted: dict, e: Exception) -> ValueError:
    return ValueError(
        f"{uid}: the record names {len(wanted)} plate(s) and they "
        f"could not be read ({type(e).__name__}: {e}). A record line "
        f"may not name a plate its container cannot carry (09 §9.5); "
        f"fix the plugin, do not pack.")


def _spool_in_threads(plugin, by_record: dict, spool, readers: int, cache: Path | None = None) -> None:
    """THE PLATES READ IN THREADS, ONE PLATE A READ (München, 2026-12-02:
    met.next's plates read one at a time, ~20 MB/s from an HDD pool that
    serves several streams): a plugin whose plates are separate files says
    how many to read at once (`PLATE_READERS`); a bounded window of single
    plates is in flight — `readers` plates in memory at most, never a whole
    record's — and the spool takes them on this thread in the records' order.
    A plugin reading a container (gutenberg's epub: one open a book) or
    streaming its plates (`iter_figures`) stays on the serial path."""
    from collections import deque
    tasks = iter([(uid, row, {h: href}) for uid, (row, wanted) in by_record.items() for h, href in wanted.items()])
    wanted_of = {uid: wanted for uid, (_row, wanted) in by_record.items()}

    from . import plate_cache

    from ..hold import figures as figures_mod

    def read(row, one) -> list:
        # read, verified and compressed HERE, on the reader's thread (`figures.frame_of`):
        # the spool below only appends frames, in the records' order
        (h,) = one
        kept = plate_cache.get(cache, h)         # read once: the parse kept it (plate_cache)
        got = [(h, kept)] if kept is not None else list(plugin_io.figure_items(plugin, row, one))
        return [figures_mod.frame_of(figure_hash, plate) for figure_hash, plate in got]
    with ThreadPoolExecutor(max_workers=readers, thread_name_prefix="plate-read") as ex:
        ahead: deque = deque()

        def submit() -> bool:
            t = next(tasks, None)
            if t is None:
                return False
            ahead.append((t[0], ex.submit(read, t[1], t[2])))
            return True
        while len(ahead) < readers and submit():
            pass
        while ahead:
            uid, fut = ahead.popleft()
            try:
                got = fut.result()
            except Exception as e:
                for _u, f in ahead:
                    f.cancel()
                raise _unreadable(uid, wanted_of[uid], e) from e
            submit()
            for figure_hash, length, frame in got:
                spool.add_frame(figure_hash, length, frame)


def _figures_done(part: dict) -> bool:
    """A part's container, written by the figures writer, is whole (or none is due)."""
    f = part.get("figures")
    return f is None or f.done()


#: a row the parse must keep no plates of (app/pack/plate_cache.py): its
#: slice's containers are in the SHARD, so each part's is carried or built
#: from the SHARD's frames (`_figures_of_part`), and a plate kept for it
#: would be written to the fast cache only to be thrown away
NO_PLATE_CACHE = "_no_plate_cache"


def _check_threads() -> int:
    """Threads checking a held container's frames (`figures.reproduced`):
    the node profile's cores, two at least (one reads while one checks), and
    no more than the snapshot hashes containers with (snapshot.py)."""
    return max(2, min(8, parallel.processes()))


def _held_container(held: Path | None, slice_name: str, shard_n: int) -> Path | None:
    """The SHARD's container of part `shard_n` of `slice_name`, where it holds one."""
    if held is None:
        return None
    p = Path(held) / shard_mod.figures_path(slice_name, shard_n)
    return p if p.is_file() else None


def _held_own_figures(collection, held: HeldRecords, held_figures: Path | None) -> bool:
    """Held lines with figures are taken (RULE 1; RAGE's held unit,
    app/rage/unit_parts.py, operator 2026-12-24): they are this collection's
    own — the SHARD the build promotes into, whose containers each part is
    carried or spooled from — and its plugin judges a held unit's parts."""
    if held_figures is None:
        return False
    try:
        own = Path(held.shard_dir).resolve() == Path(held_figures).resolve()
    except OSError:
        return False
    return own and _judges_parts(collection, collection.plugin_instance())


def _carries_containers(held: Path | None, slice_name: str) -> bool:
    """The SHARD holds containers of `slice_name`: its parts' are carried or
    built from them, so the parse keeps no plates (NO_PLATE_CACHE)."""
    if held is None:
        return False
    from ..hold import figures as figures_mod
    return bool(figures_mod.containers(Path(held), slice_name))


def _carry_figures(held: Path | None, pack_dir: Path, slice_name: str, shard_n: int,
                   plates: dict, log, cache: Path | None = None) -> bool:
    """THE CONTAINER CARRIED (RULE 1; the Met's weekly snapshot, 2026-12-12:
    every build rewrote its twelve containers, ~280 GB, and kept ~0.86 TB of
    plates on the fast cache, to change a few hundred records). True where
    the SHARD's container of this part is, byte for byte, the one
    `_write_figures` would write for `plates` (`figures.differs`: the same
    plate digests, laid out by `write_frames`, each frame this writer's):
    then nothing is written. The SHARD keeps its file — promotion moves only
    what staging holds (records._promote_records) — and `snapshot create`
    hashes it there, where it hashes every container (`_figures_shards`).

    A container of this part an earlier, stopped run left in staging goes:
    the SHARD's is the part's, and promoting the other would replace it.
    False, with the reason said, where the container must be written."""
    held_path = _held_container(held, slice_name, shard_n)
    if held_path is None:
        return False
    from ..hold import figures as figures_mod
    why = figures_mod.differs(held_path, plates, threads=_check_threads())
    if why is not None:
        log(f"[pack build] {slice_name}: shard {shard_n}'s container is written again: {why}")
        return False
    staged = figures_mod.path_for(pack_dir, slice_name, shard_n)
    staged.unlink(missing_ok=True)
    staged.with_name(staged.name + ".tmp").unlink(missing_ok=True)
    from . import plate_cache
    plate_cache.drop(cache, plates)          # left by a stopped run: the SHARD's container holds them
    log(f"[pack build] {slice_name}: shard {shard_n}'s container carried — its {len(plates)} plate(s) "
        f"are the SHARD's, byte for byte (nothing written)")
    return True


def _figures_of_part(plugin, pack_dir: Path, slice_name: str, shard_n: int, plates: dict, log,
                     cache: Path | None = None, held: Path | None = None) -> None:
    """A closed part's container: carried where the SHARD holds it as it
    would be written (`_carry_figures`), else written (`_write_figures`),
    from the SHARD's frames where they are this writer's. `held`: the SHARD
    the build promotes into; None (the legacy `pack build`) writes it."""
    if _carry_figures(held, pack_dir, slice_name, shard_n, plates, log, cache):
        return
    _write_figures(plugin, pack_dir, slice_name, shard_n, plates, log, cache, held=held)


def _spool_held(held: Path | None, slice_name: str, shard_n: int, plates: dict, spool) -> int:
    """The plates of `plates` the SHARD's container of this part already
    holds, spooled from it VERBATIM where each frame is this writer's for its
    bytes (`figures.reproduced`) — what `spool.add` would write for them, so
    the container is the same bytes, and those plates are read neither from
    the origin nor from the fast cache. A part re-issued with one plate more
    reads one plate. The number spooled; a frame that is not this writer's
    (another, or damaged) is read from the origin as before."""
    held_path = _held_container(held, slice_name, shard_n)
    if held_path is None:
        return 0
    from ..hold import figures as figures_mod
    try:
        index = figures_mod.read_index(held_path)
    except (OSError, ValueError, struct.error):          # FigureError is a ValueError
        return 0
    want = {figures_mod.bare(h) for h in plates}
    entries = sorted((h, e) for h, e in index.items() if h in want)
    n = 0
    frames = figures_mod.reproduced(held_path, entries, threads=_check_threads())
    try:
        for h, length, frame in frames:
            if frame is not None:
                spool.add_frame(h, length, frame)
                n += 1
    finally:
        frames.close()
    return n


def _write_figures(plugin, pack_dir: Path, slice_name: str, shard_n: int,
                   plates: dict, log, cache: Path | None = None, held: Path | None = None) -> None:
    """The shard's figures container (09 §9.5), read back from the origin —
    but the plates the SHARD's container of this part already holds, which
    are taken from it where each frame is this writer's (`_spool_held`).

    THE SECOND PASS the format asks for. Every plate the shard's records
    name is read from the book it came from and stored once, ordered by
    hash; `figures.write_container` verifies each against the name the
    record gave it before anything lands.

    A plate that CANNOT be read aborts the build, like `origin_hash` above
    and for the same reason: a record line naming a plate the container
    does not hold fails `hold check`'s `figures` row on every peer that
    receives it, and no peer can repair it. Dropping the entry instead is
    not available either — `figures[N]` is the Nth `[Illustration…]`
    marker in the text, so removing one silently re-aims every marker
    after it at the wrong picture.
    """
    from ..hold import figures as figures_mod

    # ONE OPEN PER BOOK, not one per plate. The plates are grouped by the
    # record that names them before anything is read: gutenberg's corpus
    # holds ~700,000 images over ~48,000 illustrated books, and a book with
    # 100 plates read one at a time is 100 re-opens of the same zip plus
    # 100 re-applications of the reading rule. That is a per-item cost
    # scaling with the corpus, which is a bug however fast it looks on a
    # three-book fixture.
    by_record: dict[str, tuple[dict, dict[str, str]]] = {}
    for figure_hash, (row, href) in plates.items():
        by_record.setdefault(row["uid"], (row, {}))[1][figure_hash] = href

    # ONE PLATE HELD AT A TIME (RAGE's plates, 2026-11-28): each is compressed
    # as it is read and spooled beside the pack; the container is written from
    # the spool in hash order — the same bytes `write_container` writes
    # (an unnamed file beside the container it becomes: on the pack's own
    # disk or the fast cache's, never a tmpfs, and nothing left behind whatever ends the pass)
    from . import plate_cache
    # ON THE FAST DRIVE where the build has its plate cache there and room
    # (`plate_cache.spool_dir`, München 2026-12-25: origin, spool and container
    # on one saturated vdev), else beside the pack
    spool = figures_mod.FrameSpool(plate_cache.spool_dir(cache)
                                   or figures_mod.container_dir(pack_dir, slice_name))
    readers = int(getattr(plugin, "PLATE_READERS", 1) or 1)
    reused = 0
    try:
        # the plates the SHARD's container of this part already holds, from
        # it (`_spool_held`): only the others are read below
        reused = _spool_held(held, slice_name, shard_n, plates, spool)
        if reused:
            left = {uid: (row, {h: href for h, href in wanted.items() if h not in spool})
                    for uid, (row, wanted) in by_record.items()}
            by_record = {uid: v for uid, v in left.items() if v[1]}
        if readers > 1 and not hasattr(plugin, "iter_figures"):
            _spool_in_threads(plugin, by_record, spool, readers, cache)
        else:
            for uid, (row, wanted) in by_record.items():
                rest = {}
                for h, href in wanted.items():
                    kept = plate_cache.get(cache, h)
                    if kept is not None:
                        spool.add(h, kept)
                    else:
                        rest[h] = href
                try:
                    for figure_hash, plate in (plugin_io.figure_items(plugin, row, rest) if rest else ()):
                        spool.add(figure_hash, plate)
                except Exception as e:
                    raise _unreadable(uid, wanted, e) from e
    except Exception:
        spool.close()
        raise
    missing = sorted(h for h in plates if h not in spool)
    if missing:
        spool.close()
        # The plugin answered without raising and came back short. Named
        # here rather than discovered by `write_container`, whose error
        # would be about a hash it was never given.
        raise ValueError(
            f"{plates[missing[0]][0]['uid']}: the {plugin.source_id!r} plugin "
            f"returned no bytes for {len(missing)} named plate(s), first "
            f"{missing[0][:19]}… (09 §9.5)")
    path = figures_mod.path_for(pack_dir, slice_name, shard_n)
    info = spool.write(path)
    plate_cache.drop(cache, plates)          # the container holds them now
    log(f"[pack build] {slice_name}: shard {shard_n} carries {info.figures} "
        f"plate(s), {info.bytes / 1e6:.1f} MB"
        + (f" ({reused} taken from the SHARD's container, {info.figures - reused} read)" if reused else ""))


def _with_manifest_rows(con_src, srcs: list[dict]) -> None:
    """Each row's manifest fields (uid, native_id, path, lang), in place,
    by `IN` queries of 900."""
    by_uid = {s["uid"]: s for s in srcs}
    for uid, row in _manifest_rows(con_src, list(by_uid)).items():
        by_uid[uid].update(row)


def _manifest_rows(con_src, uids: list[str]) -> dict[str, dict]:
    """uid -> its manifest fields (uid, native_id, path, lang), by `IN`
    queries of 900: the one statement the build reads them by."""
    found: dict[str, dict] = {}
    for i in range(0, len(uids), 900):
        part = uids[i:i + 900]
        for r in con_src.execute("SELECT uid, native_id, path, lang FROM documents WHERE uid IN "
                                 f"({','.join('?' * len(part))})", part):
            found[r["uid"]] = dict(r)
    return found


def pack_slices(collection, con_src, con_build, pack_dir: Path, *, records_per_shard: int,
                until: str | None = None, log=print, stop=None,
                closed: dict[str, dict[int, tuple[str, str]]] | None = None,
                held: HeldRecords | None = None, held_figures: Path | None = None
                ) -> tuple[int, int, int, int, bool]:
    """Pass 2 (`_pack_slices`), with the part writers and the figures
    writer made once for every slice and stopped after the last, whatever
    ends it. `held_figures`: the SHARD the build promotes into, whose
    containers are carried where unchanged (`_figures_of_part`)."""
    with part_writer_pool() as part_pool, \
            ThreadPoolExecutor(max_workers=figure_writers(), thread_name_prefix="figures-writer") as figures_pool:
        got = _pack_slices(collection, con_src, con_build, pack_dir, records_per_shard=records_per_shard,
                           until=until, log=log, stop=stop, closed=closed, held=held,
                           part_pool=part_pool, figures_pool=figures_pool, held_figures=held_figures)
    if not got[4]:
        # a whole pass: the plates the parse kept and no container took
        # (app/pack/plate_cache.py) go; a stopped one keeps them for its resume
        from . import plate_cache
        plate_cache.clear(plate_cache.place(collection))
    return got


def _pack_slices(collection, con_src, con_build, pack_dir: Path, *, records_per_shard: int,
                 until: str | None = None, log=print, stop=None,
                 closed: dict[str, dict[int, tuple[str, str]]] | None = None,
                 held: HeldRecords | None = None, part_pool, figures_pool=None,
                 held_figures: Path | None = None
                 ) -> tuple[int, int, int, int, bool]:
    """Pass 2. Returns (shards written, records, chunks, skipped, interrupted).
    `until`: the snapshot cutoff (cutoff.py) — records outside it are
    skipped here, where the document is parsed anyway, so shards stay
    full and the result is a pure function of (manifest, cutoff).

    `closed`: {slice: {n: (first_id, last_id)}}, the CLOSED parts of the
    previous snapshot (02 §2.2: "a closed part never changes again except to
    be re-issued … fewer afterwards if a tombstoned record is dropped from
    it, never more, and never refilled"). Part n is then cut where the
    previous part n ended, not after `records_per_shard` records: a record
    dropped from it leaves it one shorter and moves nothing after it; a
    part whose every record went is a number left empty. Only past the
    closed parts are records counted into `records_per_shard`. Without it
    (a slice's first build, the legacy `pack build`) every part is counted.
    Until 2026-10-12 a fresh build re-cut every slice by count, so one book
    gone from the origin re-issued every later part of its slice.

    A Codex whose slicing cuts parts BY CONTENT (`slicing.parts`, 02 §2.2
    amended 2026-10-24) keeps no closed parts: a record ends its part by its
    own uid's fingerprint (slicing.ends_part), so the layout is a pure
    function of each slice's records — a from-scratch build, a resumed one
    and a daughter's give the same parts byte for byte."""
    content_rule = slicing.parts_rule_of(getattr(getattr(collection, "codex", None), "slicing", None))
    closed = {} if content_rule is not None else (closed or {})
    plugin = collection.plugin_instance()
    from . import plate_cache
    plates_kept = plate_cache.place(collection) if getattr(plugin, "PLATE_CACHE", False) else None
    origin = _origin_plugin(collection)
    # THE SHARD'S SHAPE, from the Codex and never from a record (09 §9.5):
    # `record_line` 2 writes the `figures` key on every line, `[]` included,
    # and it is inside `collection_id`, so it cannot vary within a build.
    record_line = int(getattr(getattr(collection, "codex", None),
                              "record_line", 1) or 1)
    from app.hold.codex import container_of
    from app.hold.shard import PART_SUFFIX
    part_suffix = PART_SUFFIX[container_of(getattr(collection, "codex", None))]
    # How this source's ids sort within a slice (09 §9.3's `slicing.order`).
    # A plugin that has not declared it yet sorts by bytes, which is what
    # `slicing.SCHEMES` has always done for a slice with no numeric key.
    order = getattr(plugin, "native_id_order", "bytes")
    slices = [r["slice"] for r in con_build.execute("SELECT DISTINCT slice FROM plan ORDER BY slice")]
    written = n_records = n_chunks = n_skipped = 0
    # THE ORIGIN'S INCONSISTENCIES (06 §6.1, amended 2026-10-25): what each
    # parse met, recorded in the manifest a page at a time (app/store/issues.py —
    # one keyed read per page, a write only where a document has or had
    # one), logged once each, and summed here for the build's own line
    from ..store import issues as issues_mod
    codes = issues_mod.declared(plugin)
    page_issues: list[tuple[str, list]] = []
    met: dict[str, int] = {}
    undated_out = 0

    def flush_issues() -> None:
        if page_issues:
            issues_mod.record_many(con_src, page_issues, codes=codes)
            page_issues.clear()

    def say_issues() -> None:
        if met:
            log(f"[pack build] {collection.name}: origin inconsistencies met — "
                + ", ".join(f"{c} {n:,}" for c, n in sorted(met.items()))
                + f" (`louise hold issues list {collection.name}`)")
        if undated_out:
            # 06 §6.2 excludes them; the operator's choice A forbids doing it
            # silently (STATUS, 2026-10-25)
            log(f"[pack build] {collection.name}: {undated_out:,} record(s) EXCLUDED from the "
                f"snapshot cut at {until}: no cutoff date — a defect to fix, flagged as "
                f"`cutoff-undated`")

    for slice_name in slices:
        done = con_build.execute(
            "SELECT n, last_ord, last_uid FROM shards WHERE slice=? ORDER BY n DESC LIMIT 1",
            (slice_name,)).fetchone()
        # 09 §9.4: "the shard number within the slice, FROM 1"; 02 §2.2:
        # "shards are numbered 00001… per slice in the order they are
        # created". This numbered from 0 until 2026-09-08. It matters more
        # than a filename: the shard path is in the snapshot's shard entry,
        # in the member name (09 §9.16) and in a bundle header's `shard`
        # field (§9.7), so two peers that number differently disagree about
        # which shard a bundle covers. Fixed before any Codex exists, which
        # is the last moment it is free.
        #
        # A build RESUMED across this change keeps its own numbering — the
        # `+ 1` continues from what is there — so a pack half-built under
        # the old rule stays contiguous rather than growing a hole.
        next_n = (done["n"] + 1) if done else 1
        bounds = closed.get(slice_name, {})
        bound_ns = sorted(bounds)
        # THE PLATES NOT KEPT where this slice's containers are in the SHARD:
        # each part's is carried, or built from the SHARD's frames, and a
        # plate new to it is read from the origin (`_figures_of_part`)
        no_plate_cache = (int(record_line) >= 2 and getattr(plugin, "PLATE_CACHE", False)
                          and _carries_containers(held_figures, slice_name))

        def bounds_after(n: int, ns: list[int] = bound_ns) -> int | None:
            """The next closed part's number after `n`, or None."""
            i = bisect.bisect_right(ns, n)
            return ns[i] if i < len(ns) else None

        def bounds_ahead(n: int, ns: list[int] = bound_ns, b: dict = bounds) -> int:
            """`n`, or — a number skipped (a closed part none of whose records
            is left, never refilled) — the next closed part's number."""
            if n in b:
                return n
            nxt = bounds_after(n - 1, ns)
            return nxt if nxt is not None else n
        params: list = [slice_name]
        after = ""
        if done:
            after = " AND (ord > ? OR (ord = ? AND uid > ?))"
            params += [done["last_ord"], done["last_ord"], done["last_uid"]]
        rows = con_build.execute(
            f"SELECT uid, ord FROM plan WHERE slice=?{after} ORDER BY ord, uid", params).fetchall()
        if not rows:
            continue
        buf: list[dict] = []
        layer_counts: dict[int, int] = {}
        chunk_blobs: list[bytes] = []
        # {hash: (manifest row, href)} for the shard being filled — the
        # plates its records name, each listed once however often it
        # appears. The row travels with the href because reading a plate
        # means re-opening the book it came from.
        shard_plates: dict[str, tuple[dict, str]] = {}
        t0 = time.monotonic()

        # parts written by the writer threads, committed HERE in their order:
        # a part is recorded in the build database only once its file is
        # whole, as before, so a stop or a crash resumes after the last one
        # recorded and a file not yet recorded is written again
        writing: deque = deque()

        def commit_written(*, every: bool = False) -> None:
            nonlocal written, n_records, n_chunks
            while writing and (every or (writing[0][0].done() and _figures_done(writing[0][1]))
                               or len(writing) > 2 * part_writers()):
                fut, part = writing.popleft()
                info, root, records_root, chunks_root = writer_answer(fut, f"{slice_name} part {part['n']}")
                # 09 §9.5's figures container, `figures/<slice>/<NNNNN>.fig.zst`,
                # BEFORE the shard is recorded: the two are re-issued together
                # because a plate arriving rewrites a record line and so moves
                # the shard's own root, and a shard recorded without its
                # container would be served naming plates nothing holds. Written
                # by the figures writer since the part closed (`close_shard`),
                # waited for here
                if part.get("figures") is not None:
                    part["figures"].result()
                elif int(record_line) >= 2 and part["plates"]:
                    _figures_of_part(plugin, pack_dir, slice_name, part["n"], part["plates"], log, plates_kept,
                                     held_figures)
                # 09 §9.4's shard entry. Three roots, and each answers a
                # different question: `root` is what the transport and the
                # `roots` check compare (it depends on the compressor, which the
                # platform image pins); `records_root` is what equivalence
                # (03 §3.4), inheritance (02 §2.7) and `records-vs-origin`
                # compare, and does not; `chunks_root` is what the `chunks`
                # check reproduces, and without it that check could compare only
                # a count (09 §9.5).
                pbuf = part["buf"]
                newest = _newest_key(origin, pbuf)
                undated_uid = _first_undated(origin, pbuf)
                con_build.execute("BEGIN IMMEDIATE")
                if newest is not None:
                    # THE NEWEST RECORD DATE THE BUILD HOLDS (cutoff.py), with
                    # the part that holds it, in the same transaction: what
                    # `snapshot create` checks a period's cutoff against
                    prior = _meta(con_build, NEWEST_KEY)
                    if prior is not None and newest > prior:
                        _set_meta(con_build, NEWEST_KEY, newest)
                if undated_uid is not None and _meta(con_build, UNDATED_KEY) == "":
                    # A RECORD WITH NO CUTOFF DATE KEPT (a build without a
                    # cutoff): a cut at one leaves it out (06 §6.2,
                    # `cutoff-undated`), so this build is not that cut
                    _set_meta(con_build, UNDATED_KEY, undated_uid)
                con_build.execute(
                    "INSERT OR REPLACE INTO shards(slice,n,path,records,chunks,bytes,sha256,first_uid,"
                    "last_uid,last_ord,id_min,id_max,layers,written_at,"
                    "root,records_root,chunks_root,first_native_id,last_native_id) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (slice_name, part["n"], part["rel"], info.records, info.chunks, info.bytes, info.sha256,
                     info.first_uid, info.last_uid, part["last_ord"], info.id_min, info.id_max,
                     json.dumps(part["layers"], sort_keys=True), int(time.time()),
                     root, records_root, chunks_root,
                     pbuf[0]["native_id"], pbuf[-1]["native_id"]))
                con_build.execute("COMMIT")

                # 09 §9.5's `content_hash`, onto the manifest, for the shard
                # that just closed. It is computed above either way; storing it
                # is what lets an arriving bundle's `possession.json` (§9.7) be
                # checked with ONE indexed lookup over its uids instead of
                # re-reading and re-hashing shards per bundle — a per-bundle
                # cost that would scale with the corpus.
                #
                # A separate database, so not the shard's transaction: the
                # shards live in the staging build db and `documents` in the
                # manifest, and SQLite has no transaction across the two. It is
                # safe because it is idempotent and re-runnable (invariant 2) —
                # a crash between the two leaves NULLs, and the next build over
                # that shard writes them again.
                con_src.execute("BEGIN IMMEDIATE")
                con_src.executemany(
                    "UPDATE documents SET content_hash=? WHERE uid=?",
                    [(r["content_hash"], r["uid"]) for r in pbuf])
                con_src.execute("COMMIT")

                written += 1
                n_records += info.records
                n_chunks += info.chunks

        def settle() -> None:
            """Every part in flight written and recorded: before any return,
            and at each slice's end, so what the build says it wrote is
            recorded."""
            commit_written(every=True)

        def close_shard(last_row) -> None:
            nonlocal buf, layer_counts, chunk_blobs, shard_plates, next_n
            if not buf:
                return
            # the part's container (09 §9.5 "The file"): the Codex's, version 9
            rel = f"{RECORDS_DIR}/{slice_name}/{slicing.shard_name(next_n)}{part_suffix}"
            lines = [r.pop(LINE_KEY, None) for r in buf]
            columns = _columns_of(buf, lines)
            what = f"{slice_name} part {next_n}"
            if columns is not None:
                fut = writer_submit(part_pool, what, _write_part_columns, pack_dir / rel, *columns,
                                    record_line, b"".join(chunk_blobs))
            else:
                fut = writer_submit(part_pool, what, _write_part, pack_dir / rel, buf,
                                    None if None in lines else lines, record_line, chunk_blobs)
            # THE FIGURES WRITER (München, 2026-12-02: met.next's plates were
            # read on this thread at each part's commit, the parse pool idle
            # meanwhile — the window refills only while this loop pulls
            # pages): the container is written beside the next pages' parsing,
            # and the part is recorded once both its file and its container are
            # whole, in order, as before
            figures = (figures_pool.submit(_figures_of_part, plugin, pack_dir, slice_name, next_n, shard_plates, log,
                                           plates_kept, held_figures)
                       if figures_pool is not None and int(record_line) >= 2 and shard_plates else None)
            writing.append((fut, {"n": next_n, "rel": rel, "buf": buf, "last_ord": int(last_row["ord"]),
                                  "layers": layer_counts, "plates": shard_plates, "figures": figures}))
            next_n += 1
            buf, layer_counts, chunk_blobs, shard_plates = [], {}, [], {}
            commit_written()

        last_row = None
        done_rows = 0
        # records are computed by the PARSE POOL (app/engines/parallel.py) a page
        # at a time — parse + chunk + hash per document is the whole cost
        # of a pack pass, and it is pure Python (amendment 47)
        page_size = max(50, min(records_per_shard, 500))
        if held is not None:
            # a held line costs a decode and a re-cut, not a parse: pages of
            # 500 cut ~31-record tasks whose round trip cost more than their
            # work (München, 2026-10-30), so a part's worth goes at once
            page_size = max(page_size, min(records_per_shard, 4000))
        # THE PAGES STREAM (parallel.compute_pages): the pool computes the
        # next pages while this thread writes the current one, instead of a
        # barrier per page — München's profile, 2026-10-24: one page at a
        # time kept ~1.3 of 4 cpus busy on wikipedia-v8, 47.8 % of the
        # children's samples idle behind each page's longest article
        pending: deque = deque()

        def pages_of():
            for page_start in range(0, len(rows), page_size):
                page = rows[page_start:page_start + page_size]
                uids = [prow["uid"] for prow in page]
                found = _manifest_rows(con_src, uids)
                if no_plate_cache:
                    for src in found.values():
                        src[NO_PLATE_CACHE] = True
                srcs = [found.get(u) for u in uids]
                pending.append((page, srcs))
                yield [s for s in srcs if s is not None]
        # THE NODE PROFILE'S CORES (app/store/cpu_limit.py, operator 2026-10-27):
        # the pool keeps at most that many parts in flight, re-read at each
        # page; 0 pauses at a page boundary — the pages in flight are taken
        # and the parts they complete committed, the open part's records stay
        # buffered — until a profile allows cores again. A stop meanwhile is
        # this loop's stop at a page boundary. Bytes never depend on it.
        say = lambda m: log(f"[pack build] {collection.name}: {m}")   # noqa: E731
        halted: list[bool] = []

        def held_pages():
            # held lines go through the SAME pool as parsing, and the
            # children find each document themselves (`held_or_parsed`):
            # this thread reads nothing for them, it names the uids
            index_dir, held_dir = str(pack_dir / BUILD_DIR / HELD_INDEX_DIR), str(held.shard_dir)
            for page_start in range(0, len(rows), page_size):
                page = rows[page_start:page_start + page_size]
                srcs = [{"uid": prow["uid"], HELD_INDEX: index_dir, HELD_DIR: held_dir,
                         **({HELD_FROM: held.parser_from} if held.parser_from is not None else {})}
                        for prow in page]
                if int(record_line) >= 2:
                    # a held unit's plates are paired with its manifest row,
                    # which a plate new to its part's container is read from
                    # (`_write_figures`), as a parsed record's are
                    _with_manifest_rows(con_src, srcs)
                pending.append((page, srcs))
                yield srcs

        def guarded(raw):
            try:
                yield from raw
            except parallel.Interrupted:
                halted.append(True)
        stream = guarded(parallel.compute_pages("held-record", collection, held_pages(), stop=stop, say=say)
                         if held is not None else
                         parallel.compute_pages("record", collection, pages_of(), stop=stop, say=say))
        for results in stream:
            page, srcs = pending.popleft()
            if stop is not None and stop.is_set():
                stream.close()                 # what the pool still holds is cancelled
                settle()
                say_issues()
                log(f"[pack build] stop requested — {slice_name}: {len(buf)} buffered records "
                    f"discarded, resumes at shard {next_n}")
                return written, n_records, n_chunks, n_skipped, True
            computed = iter(results)
            for prow, src in zip(page, srcs):
                done_rows += 1
                if src is None:
                    n_skipped += 1
                    continue
                ok, value = next(computed)
                if not ok and value.get("type") in ("OriginOutsideBase", "StaleUnit", "ShardFormatError"):
                    # A record that cannot locate its origin bytes is not made,
                    # and the build stops, as for a missing `origin_hash`: a
                    # skipped record is a quietly incomplete SHARD (invariant 11).
                    # So is one the format cannot say (ShardFormatError, from
                    # `records.origin_gaps` in `_record_of`): that is this
                    # code's defect, never the document's — the Louvre's 17
                    # "not-admitted" records were skipped by it, 2026-12-12
                    raise BuildError(f"{prow['uid']}: {value.get('type')}: {value.get('msg')}")
                if not ok:
                    n_skipped += 1
                    con_build.execute("INSERT OR REPLACE INTO skipped(uid,reason) VALUES(?,?)",
                                      (prow["uid"], f"pack: {value.get('type')}: {value.get('msg')}"[:200]))
                    continue
                record, layer, chunk_blob, plates = value
                found = record.pop(ISSUES_KEY, None)
                if found is not None:
                    found = list(found)
                    why = cutoff_mod.undated(origin, record)
                    if why is not None:
                        found.append(("cutoff-undated", why + (
                            f"; excluded from the snapshot cut at {until}" if until else "")))
                    page_issues.append((src["uid"], found))
                    for code, _ in found:
                        met[code] = met.get(code, 0) + 1
                if not record.get("origin_hash"):
                    # CORPUS FIDELITY (invariant 11). `origin_hash` is the
                    # only link between a packed record and the origin bytes
                    # it was parsed from, and it is what `records-vs-origin`
                    # checks against. A pack written with nulls here looks
                    # entirely valid — every content_hash verifies, every
                    # shard hashes, the manifest signs — while being
                    # permanently unverifiable against its source.
                    #
                    # So this aborts the BUILD. Skipping the record instead
                    # would ship a quietly incomplete pack, and a pack is
                    # published once and adopted by peers who cannot repair
                    # either fault.
                    raise ValueError(
                        f"{record['uid']}: the {collection.plugin!r} plugin "
                        f"returned no raw_hash, so this record could never be "
                        f"verified against its origin (CLAUDE.md invariant 11). "
                        f"Fix the plugin's canonical_doc; do not pack.")
                _refuse_uncredited_origin(collection, record)
                _refuse_too_many_figures(record)
                if record["uid"] != src["uid"]:
                    n_skipped += 1
                    con_build.execute("INSERT OR REPLACE INTO skipped(uid,reason) VALUES(?,?)",
                                      (prow["uid"], f"pack: parsed uid {record['uid']} != manifest uid"))
                    continue
                outside = cutoff_mod.excluded(origin, record, until)
                if (outside is not None and outside.startswith("after cutoff")
                        and cutoff_mod.refuses(origin)):
                    # A LAST-CHANGE DATE AT AN ORIGIN THAT REPLACES IN PLACE
                    # (cutoff.py): this record's state at the cutoff is gone,
                    # so neither leaving it out nor keeping it is the origin
                    # at the cutoff. Refused, named, before a part is promoted
                    raise PastCutoff(
                        f"{record['uid']}: {outside} — {collection.name}'s origin replaces a record in "
                        f"place and dates it by its last change ({cutoff_mod.rule_for(origin)}), so its "
                        f"state at the cutoff is no longer held. It landed after the period closed: the "
                        f"period's snapshot is made before the fetch lands anything past its cutoff "
                        f"(app/acquire/cutoff_hold.py); a snapshot within the next period holds it "
                        f"(09 §9.4). Nothing was promoted")
                if outside is not None:
                    n_skipped += 1
                    undated_out += outside.startswith("no cutoff date")
                    con_build.execute("INSERT OR REPLACE INTO skipped(uid,reason) VALUES(?,?)",
                                      (prow["uid"], f"cutoff: {outside}"[:200]))
                    continue
                # 02 §2.2: a record whose `native_id` sorts before the OPEN
                # shard's first id is REFUSED, naming the record and the
                # shard, rather than placed out of order. That is what makes
                # shard ranges a partition of the id space, which 05 §5.5
                # needs to resolve a uid to a shard from a snapshot alone,
                # and what stops two honest peers cutting one cutoff into
                # different shards. Like the origin_hash refusal above it
                # aborts the build rather than skipping the record: a shard
                # cut two ways is not repairable by the peer who receives it.
                # A CLOSED PART OWNS A FIXED RANGE (02 §2.2, amended
                # 2026-12-09, operator: "A"): [its first id, the next closed
                # part's first id); the slice's first closed part also owns
                # every id below its own first; the last closed part ends at
                # its last id, past which the open part fills as before. A
                # record new to the run inside a range — a page undeleted, a
                # draft promoted, keeping its old id — RE-ISSUES that part one
                # record larger, as a changed page re-issues its part. Until
                # then one in a GAP between two closed parts was refused (the
                # 2026-11 update of wikipedia: '1000080371867' between 00043
                # and 00044 of lang=en/pages=80M). A pure function of the
                # previous snapshot's first ids. A part none of whose records
                # is left is a number skipped (`bounds_ahead`).
                key = hold_records.order_key(record["native_id"], order)
                next_n = bounds_ahead(next_n)
                while next_n in bounds:
                    nxt = bounds_after(next_n)
                    if nxt is not None:
                        past = key >= hold_records.order_key(bounds[nxt][0], order)
                    else:
                        past = key > hold_records.order_key(bounds[next_n][1], order)
                    if not past:
                        break
                    if buf:
                        close_shard(last_row)
                    else:
                        next_n += 1
                    next_n = bounds_ahead(next_n)
                if (next_n in bounds and next_n != bound_ns[0] and not buf
                        and key < hold_records.order_key(bounds[next_n][0], order)):
                    # reached only by a build resumed across an order it did
                    # not keep: the ids came out of order, never placed
                    raise hold_records.RecordsError(
                        f"{record['native_id']!r} sorts before {bounds[next_n][0]!r}, the first id of "
                        f"{slice_name}/{next_n:05d}, after the part before it was closed: the slice's "
                        f"records came out of order (02 §2.2), so this record is refused rather than "
                        f"placed in the wrong part")
                hold_records.refuse_out_of_order(
                    record["native_id"], buf[0]["native_id"] if buf else None,
                    order, slice_=slice_name, n=next_n)
                buf.append(record)
                chunk_blobs.append(chunk_blob)
                for figure_hash, href in plates.items():
                    shard_plates.setdefault(figure_hash, (src, href))
                layer_counts[layer] = layer_counts.get(layer, 0) + 1
                last_row = prow
                if (slicing.ends_part(record["uid"], len(buf), content_rule) if content_rule is not None
                        else next_n not in bounds and len(buf) >= records_per_shard):
                    close_shard(last_row)
                    if time.monotonic() - t0 > 30:
                        log(f"[pack build] {slice_name}: shard {next_n - 1} written "
                            f"({done_rows}/{len(rows)} records of the slice)")
                        t0 = time.monotonic()
                    if stop is not None and stop.is_set():
                        # the unit is a shard: what the page still holds is
                        # recomputed on resume
                        stream.close()
                        settle()
                        flush_issues()
                        say_issues()
                        log(f"[pack build] stop requested — {slice_name}: resumes at shard {next_n}")
                        return written, n_records, n_chunks, n_skipped, True
            flush_issues()
        if halted:
            settle()
            say_issues()
            log(f"[pack build] stop requested while the node profile paused the build — "
                f"{slice_name}: {len(buf)} buffered records discarded, resumes at shard {next_n}")
            return written, n_records, n_chunks, n_skipped, True
        close_shard(last_row)
        settle()
        log(f"[pack build] {slice_name}: {next_n - 1} shard(s)")   # next_n is the NEXT index: one past the last written
    say_issues()
    return written, n_records, n_chunks, n_skipped, False


def _license_of(origin_plugin: str) -> tuple[str, Path | None]:
    from ..acquire import specs
    spec = specs.ACQUIRE_REGISTRY.get(origin_plugin)
    if spec is None:
        from ..engines.collections import PLUGIN_REGISTRY
        plugin = PLUGIN_REGISTRY.get(origin_plugin)
        cls = getattr(getattr(plugin, "license_class", None), "value", "yellow")
        return cls, None
    return spec.license_class.value, spec.terms_text_path


def write_manifest(collection, con_build, pack_dir: Path, *, snapshot: str, name: str,
                   records_per_shard: int, until: str | None = None, sign: bool = True,
                   log=print) -> Path:
    import hashlib
    origin = _origin_plugin(collection)
    scheme = slicing.scheme_for(origin)
    license_class, terms_path = _license_of(origin)
    terms_sha = None
    if terms_path is not None and terms_path.is_file():
        data = terms_path.read_bytes()             # byte-exact: never re-encoded (invariant 9)
        (pack_dir / TERMS_FILE).write_bytes(data)
        terms_sha = hashlib.sha256(data).hexdigest()
    publisher = None
    key = None
    if sign and config.NODE_KEY_PATH:
        from ..bundles import keys as node_keys
        key = node_keys.load_signing_key()
        publisher = node_keys.public_key_hex(key)
    m = manifest_mod.new_manifest(
        plugin=origin, name=name, snapshot=snapshot, license_class=license_class,
        terms_sha256=terms_sha, slicing={**slicing.describe_for(collection, scheme),
                                         "records_per_shard": records_per_shard},
        layers=[l.as_manifest() for l in layers_mod.layers_for(collection)],
        cleaning_version=config.CLEANING_VERSION,
        origin={"plugin": origin, "corpus_snapshot": getattr(collection, "snapshot", None),
                "source_collection": collection.name,
                "cutoff": {"until": until, "rule": cutoff_mod.rule_for(origin)} if until else None},
        publisher_hex=publisher)
    m["closed"] = bool(until)      # a dated snapshot: nothing later belongs to it
    slices: dict[str, dict] = {}
    shards = []
    for r in con_build.execute("SELECT * FROM shards ORDER BY slice, n"):
        s = slices.setdefault(r["slice"], {"shards": 0, "records": 0, "chunks": 0, "bytes": 0})
        s["shards"] += 1
        s["records"] += r["records"] or 0
        s["chunks"] += r["chunks"] or 0
        s["bytes"] += r["bytes"] or 0
        shards.append({"slice": r["slice"], "n": r["n"], "path": r["path"], "sha256": r["sha256"],
                       "bytes": r["bytes"], "records": r["records"], "chunks": r["chunks"],
                       "ids": [r["first_uid"], r["last_uid"]],
                       "id_min": r["id_min"], "id_max": r["id_max"],
                       "layers": json.loads(r["layers"] or "{}"), "index_min": None})
    m["slices"] = slices
    m["shards"] = shards
    m["records"] = sum(s["records"] for s in slices.values())
    m["chunks"] = sum(s["chunks"] for s in slices.values())
    m["skipped"] = int(con_build.execute("SELECT COUNT(*) FROM skipped").fetchone()[0])
    if key is not None:
        m = manifest_mod.sign(m, key)
    (pack_dir / VALIDATION_FILE).write_text(json.dumps(
        {"checks": ["signature", "roots", "records", "chunks", "license"], "sample": 0.05}, indent=1) + "\n",
        encoding="utf-8")
    path = manifest_mod.write(pack_dir, m)
    log(f"[pack build] manifest: {len(slices)} slice(s), {len(shards)} shard(s), "
        f"{m['records']} records, {m['chunks']} chunks"
        + (", signed" if key is not None
           # `hold records build` asks for no signature: its manifest is staging,
           # and the snapshot is what is signed — the old wording named a
           # missing NODE_KEY_PATH on a worker that had one (2026-10-07)
           else ", unsigned (the snapshot carries the signature)" if not sign
           else ", UNSIGNED (no NODE_KEY_PATH)"))
    return path


def build(collection, pack_dir: Path, *, snapshot: str | None = None, name: str | None = None,
          records_per_shard: int | None = None, until: str | None = None, sign: bool = True,
          log=print, stop=None, closed: dict | None = None, held: HeldRecords | None = None,
          held_figures: Path | None = None) -> BuildResult:
    """`held`: take each record's line from records already built (the parts
    of the collection it comes from) instead of parsing it — RULE 1, for a
    daughter or re-creation whose records are the same records
    (`HeldRecords`). `held_figures`: the SHARD this build is promoted into
    (`hold records build`); a part's figures container it already holds as
    the build would write it is carried, not written (`_figures_of_part`)."""
    from ..engines import licensing
    if licensing.state_for(collection) == licensing.MISSING:
        # a pack carries the data onward: it must not carry data whose
        # terms were never acknowledged here (invariant 9)
        raise BuildError(
            f"{collection.name}: license_class={licensing.license_class_for(collection)} "
            f"requires an acknowledgement of the terms before its data is packed")
    pack_dir = Path(pack_dir)
    pack_dir.mkdir(parents=True, exist_ok=True)
    origin = _origin_plugin(collection)
    scheme = slicing.scheme_for(origin)
    rps = int(records_per_shard or scheme.records_per_shard)
    until = cutoff_mod.check_until(until)
    snapshot = snapshot or until or time.strftime("%Y-%m-%d", time.gmtime())
    name = name or collection.name
    con_src = db.connect(collection)
    con_build = _build_db(pack_dir)
    try:
        prior = _meta(con_build, "plugin")
        if prior and prior != origin:
            raise BuildError(f"{pack_dir} was started for plugin {prior}, not {origin}")
        prior_until = _meta(con_build, "until")
        if prior_until is not None and prior_until != (until or ""):
            # the cutoff decides which records exist: resuming under another
            # one would mix two snapshots in one pack
            raise BuildError(f"{pack_dir} was started with --until {prior_until or 'none'}; "
                             f"a different cutoff needs a new pack directory")
        _set_meta(con_build, "until", until or "")
        if (_meta(con_build, NEWEST_KEY) is None
                and con_build.execute("SELECT 1 FROM shards LIMIT 1").fetchone() is None):
            # tracked from the first part on; a build resumed from parts
            # written before it was tracked leaves it unset — unknown, never 0
            _set_meta(con_build, NEWEST_KEY, "")
            _set_meta(con_build, UNDATED_KEY, "")
        _set_meta(con_build, "plugin", origin)
        _set_meta(con_build, "records_per_shard", rps)
        if _meta(con_build, "plan_done") == "1":
            con_build.execute(PLAN_INDEX)   # a no-op on every plan this code marked done
        else:
            n = plan(collection, con_src, con_build, log=log, stop=stop)
            if stop is not None and stop.is_set() and _meta(con_build, "plan_done") != "1":
                log(f"[pack build] stop requested during planning ({n} planned this run); resumes")
                return BuildResult(pack_dir, 0, 0, 0, 0, 0, True, None)
            total = con_build.execute("SELECT COUNT(*) FROM plan").fetchone()[0]
            log(f"[pack build] plan: {total} documents in "
                f"{con_build.execute('SELECT COUNT(DISTINCT slice) FROM plan').fetchone()[0]} slice(s)")
        if held is not None:
            if int(getattr(getattr(collection, "codex", None), "record_line", 1) or 1) != 1 \
                    and not _held_own_figures(collection, held, held_figures):
                raise BuildError(f"{collection.name}: records with figures are reused only from its own "
                                 f"SHARD, and only where its plugin judges a held unit's parts "
                                 f"(app/rage/unit_parts.py): another's figure containers would have "
                                 f"to travel too")
            if not _held_index(con_build, pack_dir, held, log, stop=stop):
                log("[pack build] stop requested while indexing the held records; resumes")
                return BuildResult(pack_dir, 0, 0, 0, 0, 0, True, None)
        written, n_rec, n_chunks, n_skip, interrupted = pack_slices(
            collection, con_src, con_build, pack_dir, records_per_shard=rps, until=until,
            log=log, stop=stop, closed=closed, held=held, held_figures=held_figures)
        if interrupted:
            return BuildResult(pack_dir, 0, written, n_rec, n_chunks, n_skip, True, None)
        manifest_path = write_manifest(collection, con_build, pack_dir, snapshot=snapshot,
                                       name=name, records_per_shard=rps, until=until, sign=sign,
                                       log=log)
        totals = con_build.execute(
            "SELECT COUNT(*) n, COUNT(DISTINCT slice) s, SUM(records) r, SUM(chunks) c FROM shards").fetchone()
        skipped = con_build.execute("SELECT COUNT(*) FROM skipped").fetchone()[0]
        return BuildResult(pack_dir, totals["s"] or 0, totals["n"] or 0, totals["r"] or 0,
                           totals["c"] or 0, skipped, False, manifest_path,
                           skipped_kinds(con_build))
    finally:
        con_build.close()
        con_src.close()


def skipped_kinds(con_build) -> tuple[tuple[str, int, str], ...]:
    """The build's `skipped` rows by kind — the reason up to its second
    colon ("pack: UnindexableDocument", "plan: …", "cutoff: …", "tombstone:
    …") — as `(kind, count, the first uid)`, the most first. A build that
    leaves documents out says which and why (2026-12-12: 696 records of the
    Louvre's 713 and not a word on the 17)."""
    kinds: dict[str, list] = {}
    for uid, reason in con_build.execute("SELECT uid, reason FROM skipped ORDER BY uid"):
        head = str(reason or "").split(":")
        kind = ":".join(head[:2]).strip() if len(head) > 2 else str(reason or "").strip()
        got = kinds.setdefault(kind or "unknown", [0, uid])
        got[0] += 1
    return tuple(sorted(((k, n, u) for k, (n, u) in kinds.items()), key=lambda t: (-t[1], t[0])))


def say_skipped(result: "BuildResult") -> str:
    """`result`'s skipped rows in words, or "" where it skipped none."""
    if not result.skipped:
        return ""
    shown = "; ".join(f"{n} {kind} (e.g. {uid})" for kind, n, uid in result.skipped_by_kind[:5])
    more = len(result.skipped_by_kind) - 5
    return (f"{result.skipped} document(s) SKIPPED, no record made: {shown}"
            + (f"; {more} other kind(s)" if more > 0 else "")
            + f" — each reason in {BUILD_DIR}/{BUILD_DB}'s `skipped` table")


#: build.db meta: the newest per-record cutoff date among the records the
#: build wrote (app/pack/cutoff.py `record_key`); "" where none carried one,
#: absent where the build predates it (2026-12-12)
NEWEST_KEY = "newest_key"


#: build.db meta: the uid of the first record the build KEPT with no cutoff
#: date under a per-record rule ("" for none; absent where the build predates
#: it) — kept only by a build without a cutoff, which a cut would have left out
UNDATED_KEY = "undated_uid"


def _newest_key(plugin: str, records) -> str | None:
    keys = [k for k in (cutoff_mod.record_key(plugin, r) for r in records) if k is not None]
    return max(keys) if keys else None


def _first_undated(plugin: str, records) -> str | None:
    if plugin not in cutoff_mod.KEY_OF:
        return None
    return next((str(r.get("uid")) for r in records if cutoff_mod.record_key(plugin, r) is None), None)


def staged_newest(pack_dir: Path) -> str | None:
    """The newest record date the staged build holds ("" for none dated), or
    None where no build is staged or it predates the record."""
    return _staged_meta(pack_dir, NEWEST_KEY)


def staged_undated(pack_dir: Path) -> str | None:
    """The first record the staged build kept with no cutoff date ("" for
    none), or None where no build is staged or it predates the record."""
    return _staged_meta(pack_dir, UNDATED_KEY)


def staged_until(pack_dir: Path) -> str | None:
    """The cutoff a staged build was started to ("" for none), or None where
    no build is staged — read without creating anything."""
    return _staged_meta(pack_dir, "until")


def _staged_meta(pack_dir: Path, key: str) -> str | None:
    path = Path(pack_dir) / BUILD_DIR / BUILD_DB
    if not path.is_file():
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        con.close()
    return row[0] if row else None


def clean_build_state(pack_dir: Path) -> None:
    shutil.rmtree(Path(pack_dir) / BUILD_DIR, ignore_errors=True)
