"""The Wikidata dump's PACK and LABEL TABLE — the derived files one streaming
pass over `wikidata-<date>-all.json.bz2` leaves beside it (docs/notes/
wikidata-build-plan.md §2 "The pack", "Why textification is the PARSER's").

The dump is one bz2 stream of ~100 GB, ~1.5 TB of JSON, one entity a line:
nothing in it is addressable without a pass, and a line's text names other
lines' labels. So the pass writes, under `<dump dir>/.pack/<dump name>/`:

- `NNNNN.parquet`, one file per `CHUNK` entities in dump order — columns
  `index` (the line's ordinal, the locator's member), `id`, `kind`,
  `native_id` (ids.py), `modified`, `lastrevid`, `pruned` and `line` (the
  line's exact bytes, zstd by the writer; `origin_hash` is over them); row
  groups of `ROW_GROUP` rows, so a record is one small read;
- `labels.sqlite` (on the FAST cache when the node names the two caches
  apart, `labels_path`: it is read at random): `label(id, lang, label)` for the languages asked and
  `mul` — of EVERY entity, pruned ones included, since a pruned article is
  still a value other entities name; `language(id, code)`, the Wikimedia
  language code (P424) of every language item; and `name(id, lang,
  label)`, the name by names.py's order of every entity with no English
  and no `mul` label (operator, 2026-10-24: an id is meaningless to a
  reader) — written by a pass over the pack's own lines AFTER the chunks,
  since a name may need the code of a language item later in the dump;
- the CLASS TREE and the FAMILIES (version 3, 2026-10-24, operator: "Go
  with A"; families.py): `subclass(id, parent)`, every item's P279 links,
  and `chunk_top`, each chunk's largest item number — a pass over the
  pack's own lines after the names; from them `families-<h>.json`, the
  family map this dump gives (the map a collection created on this dump
  pins, `creation_map`), and for a map, `families-<h>.u8`: one byte an
  entity, its family code in dump order — what the records build slices by
  without parsing 75.9 M documents (`family_code_at`) — with
  `families-<h>.report.json`, each family's size and the classes that fill
  it, read before `create` (the family list is fixed for the collection's
  life);
- `meta.json`: the dump's size and mtime, PACK_VERSION, the languages, the
  files complete so far — the RESUME POINT.

Resumable at the chunk (invariant 2): each chunk file is written to a tmp
and renamed, its labels committed in the same step, then `meta.json`
rewritten. A build stopped by SIGTERM or a crash RESUMES BY SEEKING
(operator 2026-12-07, "B"; `_seek_point`, `_positioned`): the dump's block
index (app/engines/bz2_blocks.py — the one `records-vs-origin` reads, indexed_bzip2)
gives the last block that begins on a byte before the resume point; the
pass decodes from there through a view of the file, reads the entity line
the block begins with, and trusts the seek only where that line's id is the
committed chunk's row at that ordinal. Where the index does not reach the
point, its own resumable pass is carried there first — the decoding a skip
would do, kept for every later resume. Without an index (another builder
holds it, the file is not one stream, the seek unconfirmed) the resume
re-reads the stream from its start and SKIPS the lines of complete chunks
without parsing them, as before: measured 2026-12-07 on the node, 19 M
entities in 11 min 41 s, a cost that grew with the pass.
Like PubMed's pack a cache, never a member, never exchanged; a dump of
another size, mtime or PACK_VERSION rebuilds it — but a complete version-1
pack is UPGRADED in place (RULE 1, named): version 2 adds the `language`
and `name` tables and changes nothing else, so their rows come from two
passes over the pack's own lines (`_finish`, each resumable at a chunk)
instead of a new pass over the bz2; the chunk files and the `label` rows
are those a version-2 pass writes, byte for byte
(tests/test_plugins_wikidata_names.py). A complete version-2 pack is
upgraded to 3 the same way: the class tree and the families, from its own
lines. Parser 2 reads a pack of version 2 or later whose names are done
(`ready`): anything else defers; the families do not hold it up.

ON EVERY CORE (2026-10-20, the operator: "squeeze everything from the
cpu"). The serial pass ran at ~29 MB/s of JSON on one core of twelve —
measured on the node: bz2 decompresses at 76 MB/s, `json.loads` parses at
48 MB/s, one after the other in one thread. With `config.PARSE_PROCESSES`
> 1 (the parse pool's size; 1 in the test suite) the pass is split: THIS
process decompresses and cuts the lines (`dump.iter_lines`, no parse), a
pool of spawned children (never forked: the worker holds SQLite
connections and threads; nice 10, as the parse pool's) each parses a SLICE
of a chunk (`SUB` entities); this process's one writer thread puts each
answered slice into its chunk's tmp file as soon as the slices before it
are there (`_ChunkStream`, 2026-12-07), and the chunks are committed
strictly in order — labels, rename, meta — so the files, the labels and the
resume point are the serial pass's, byte for byte. A child
that fails or does not answer within `CHUNK_TIMEOUT_S` ends the pass at the
last committed chunk (resumable, nothing lost; deferral, never an error)
and the rest of this process's life runs serial. Decompression itself is
one stream: `lbzip2` on the PATH decompresses it on several cores (the
same bytes), else the standard library's bz2 — or, after a seek,
indexed_bzip2's parallel reader on the view (the same bytes; it lets the
GIL go while it reads, 1.7.0 probed 2026-12-07).
"""
from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import multiprocessing
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import Future, ProcessPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

import pyarrow as pa
import pyarrow.parquet as pq

from app.store import config, cpu_limit, derived
from app.engines import parallel
from app.engines.backend import RECHECK_S, forget_rechecked, read_cache, rechecked
from app.plugins.wikidata import dump as dump_mod, families, ids, names

#: 2 (2026-10-24): the `name` table; 3 (2026-10-24): the class tree and the
#: families (families.py); a complete 1 or 2 is upgraded in place
PACK_VERSION = 3
#: entities per chunk file: the resume granularity and the index listing's unit
CHUNK = 100_000
#: rows per Parquet row group: one record is one row-group read
#: rows per Parquet row group in a chunk file: what one entity's line costs
#: to read, since a group is decompressed whole. 1,000 until 2026-10-30: a
#: records build reading a sparse family read 1,000 lines for each one it
#: kept — ~29 % of a child (München's py-spy). A pack written before is
#: regrouped in place (`regroup`); `line` reads either layout.
ROW_GROUP = 64
#: `P31` values that make an entity a scholarly article: not a record (the
#: design's corpus left them out; invariant 11 allows pruning whole entities)
PRUNED_CLASSES = frozenset({"Q13442814"})
PACK_DIRNAME = derived.BESIDE                       # app/store/derived.py: one name for every template
#: how long the pass waits for one child's chunk before it stops (resumable)
CHUNK_TIMEOUT_S = 1800.0
#: a failed pool turns the rest of this process's passes serial
_parallel_failed = False

SCHEMA = pa.schema([
    pa.field("index", pa.int64()),
    pa.field("id", pa.string()),
    pa.field("kind", pa.string()),
    pa.field("native_id", pa.string()),
    pa.field("modified", pa.string()),
    pa.field("lastrevid", pa.int64()),
    pa.field("pruned", pa.bool_()),
    pa.field("line", pa.binary()),
])

_LABELS_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS label (id TEXT NOT NULL, lang TEXT NOT NULL, label TEXT NOT NULL, "
    "PRIMARY KEY (id, lang)) WITHOUT ROWID"
)
_NAMES_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS name (id TEXT PRIMARY KEY, lang TEXT NOT NULL, label TEXT NOT NULL) WITHOUT ROWID"
)
_LANGUAGES_SCHEMA = "CREATE TABLE IF NOT EXISTS language (id TEXT PRIMARY KEY, code TEXT NOT NULL) WITHOUT ROWID"
#: version 3: every item's P279 links (item numbers), each chunk's largest
#: item number, and per family map each chunk's summary for the report
_SUBCLASS_SCHEMA = ("CREATE TABLE IF NOT EXISTS subclass (id INTEGER NOT NULL, parent INTEGER NOT NULL, "
                    "PRIMARY KEY (id, parent)) WITHOUT ROWID")
_CHUNK_TOP_SCHEMA = "CREATE TABLE IF NOT EXISTS chunk_top (chunk INTEGER PRIMARY KEY, max_item INTEGER NOT NULL)"
_FAMILY_CHUNK_SCHEMA = ("CREATE TABLE IF NOT EXISTS family_chunk (map TEXT NOT NULL, chunk INTEGER NOT NULL, "
                        "summary TEXT NOT NULL, PRIMARY KEY (map, chunk)) WITHOUT ROWID")
#: the labels whose absence gives an entity a `name` row: the plugin's
#: fallback language and `mul` — what every text's chain ends with
NAMED_UNLESS = ("en", "mul")


class PackError(RuntimeError):
    """The pack cannot be built or read as the dump stands."""


class NotYet(PackError):
    """The pack lacks a part its own pass has not written YET: the class
    tree, the family codes under the dump's own map. A deferral, never a
    failure: the worker's next scan of the collection builds it
    (`slicing.context_for` defers on it). 2026-12-03, live 17:26Z: a pack
    pass stopped before its class tree, and the slice scope right after it
    raised this as a plain PackError, which the scan logged as "scan
    failed" with a traceback."""


class Position(str):
    """A line that says WHERE a pass is ("23 chunk files, 2,300,000
    entities"), as against one that says why it waits or stops. A caller
    keeping one line a minute keeps these to its pace and says every other
    line (`source.WikidataSource.discover`); anything else prints it as the
    str it is."""


#: the pack's LABEL TABLE (module docstring): its file, and its kind on the fast
#: cache when the node names the two caches apart (`labels_path`)
LABELS = "labels.sqlite"
LABELS_KIND = "wikidata-labels"


def labels_path(dump: Path) -> Path:
    """Where the dump's LABEL TABLE belongs. In the pack's directory, as
    always — or, when the node names the two caches apart (app/store/derived.py,
    operator 2026-11-14: the chunk files, a decompressed archive a parse
    streams through, on the files cache), on the FAST cache,
    `<CACHE_DIR>/wikidata-labels/<tag of the dump>/labels.sqlite`: it is read
    at random, ~15 lookups a document, and from spinning disks it was the
    whole cost of a parse. ONE place for a configuration, never a fallback a
    reader might take: a table not there yet DEFERS its reader, and the
    pack's writer carries it there (`carry_labels`)."""
    if derived.apart("wikidata-pack", LABELS_KIND):
        return derived.place_kept(LABELS_KIND, dump) / LABELS
    return pack_dir(dump) / LABELS


def _labels_elsewhere(dump: Path) -> list[Path]:
    """Where an earlier configuration may have left the label table: the
    pack's directory, the fast cache's place — not `labels_path`."""
    here = labels_path(dump)
    fast = derived.place(LABELS_KIND, dump)
    return [c for c in (pack_dir(dump) / LABELS, None if fast is None else fast / LABELS)
            if c is not None and c != here]


def _drop_labels(dump: Path) -> None:
    """The label table gone from every place it may be (a pack started over)."""
    for c in (labels_path(dump), *_labels_elsewhere(dump)):
        for p in (c, c.with_name(c.name + "-wal"), c.with_name(c.name + "-shm")):
            p.unlink(missing_ok=True)


def want(dump: Path) -> None:
    """A reader needs this dump's pack and found it gone — evicted while
    idle (app/store/derived.py `evict_idle`, operator 2026-11-14: "only upon
    need"): `WANTED` written where the pack belongs, so the next scan builds
    it even for a dump it has seen (source.py `discover`) and the evictor
    leaves it be. Never fails; a pack beside its dump is never evicted."""
    t = _target(dump)
    if not derived.cached(t):
        return
    with contextlib.suppress(OSError):
        t.mkdir(parents=True, exist_ok=True)
        (t / derived.WANTED).touch()


def wanted(dump: Path) -> bool:
    return (_target(dump) / derived.WANTED).exists()


def _unwant(dump: Path) -> None:
    (_target(dump) / derived.WANTED).unlink(missing_ok=True)


def _missing(dump: Path, what: str):
    """The deferral of a reader that found the pack (or its table) gone:
    the pack asked for, the document parsed once it is back."""
    from app.format.chunking import PlatformMissing
    want(dump)
    return PlatformMissing(f"{what}: the pack is built again upon need (the next scan); this document is "
                           f"parsed then")


def carry_labels(dump: Path, *, log: Callable[[str], None] | None = None) -> bool:
    """UNDER THE PACK'S WRITER LOCK (`WRITER`): the label table carried to
    `labels_path` from where an earlier configuration left it. SQLite's own
    online backup (the library's consistent copy, the WAL's committed pages
    included) into a temporary file of the writer's own, renamed whole; then
    the old copy removed, so no configuration ever reads a stale one (RULE 1:
    the same bytes, no pass over the dump). False when nothing was carried."""
    here = labels_path(dump)
    if here.is_file():
        return False
    src = next((c for c in _labels_elsewhere(dump) if c.is_file()), None)
    if src is None:
        return False
    here.parent.mkdir(parents=True, exist_ok=True)
    for stale in derived._named(here.parent, LABELS + ".", ".carry"):
        stale.unlink(missing_ok=True)
    tmp = here.with_name(f"{LABELS}.{os.getpid()}.carry")
    t0 = time.monotonic()
    s = sqlite3.connect(src)
    try:
        d = sqlite3.connect(tmp)
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()
    os.replace(tmp, here)
    for p in (src, src.with_name(src.name + "-wal"), src.with_name(src.name + "-shm")):
        p.unlink(missing_ok=True)
    with _files_lock:
        _tables.clear()
        _codes_cache.clear()
        _ready.clear()
    if log is not None:
        log(f"[wikidata] pack: {Path(dump).name}: label table carried to {here} from {src} "
            f"({here.stat().st_size / 2**30:.2f} GiB, {time.monotonic() - t0:.0f} s)")
    return True


def labels_uri(dump: Path) -> str:
    """The label table's file URI, for a reader to open with `?mode=ro`; a
    table not at its place yet DEFERS the reader (`labels_path`: never a
    fallback)."""
    path = labels_path(dump)
    if not path.is_file():
        raise _missing(dump, f"the label table of {Path(dump).name} is not at {path}")
    return path.resolve().as_uri()


def _labels_or_refuse(dump: Path, meta: dict[str, Any]) -> None:
    """A pack with chunks written and no label table where it belongs, nor
    anywhere `carry_labels` looks, is refused in plain words: writing on
    would give an empty table to a pack whose earlier chunks named labels
    — a wrong pack that passes every check — and starting over would cost
    the whole pass over the dump. The operator restores the table, or
    removes the pack's meta.json to rebuild."""
    if int(meta.get("chunks") or 0) > 0 and not labels_path(dump).is_file():
        raise PackError(f"{Path(dump).name}: the pack has {meta.get('chunks')} chunk(s) and no label table at "
                        f"{labels_path(dump)} (nor at {', '.join(map(str, _labels_elsewhere(dump))) or 'any other place'}): "
                        f"restore it there, or remove {_meta_path(pack_dir(dump))} to rebuild the pack")


def _beside(dump: Path) -> Path:
    return Path(dump).parent / PACK_DIRNAME / Path(dump).name


def _target(dump: Path) -> Path:
    """Where the dump's pack belongs: on the node's fast drive when one is
    named (`derived.place`, operator 2026-10-20 — the label table is read at
    random, ~15 lookups a document, and from tank's spinning disks that was
    the whole cost of a parse), else beside the dump as before. The place is
    kept per process (`derived.place_kept`: its realpath was ~7 % of a
    records-build child); WHICH of the two holds the pack is still asked
    every time (`pack_dir`, two stats)."""
    from app.store import derived
    place = derived.place_kept("wikidata-pack", dump)
    return _beside(dump) if place is None else place / Path(dump).name


def pack_dir(dump: Path) -> Path:
    """Where the dump's pack IS: its place (`_target`) once a pack is there,
    or — while the one built beside the dump has not been carried yet
    (`adopt_beside`: ~100 GB, many minutes, renamed whole at the end) —
    beside the dump. A reader never meets a place still being filled: on
    2026-10-20 the fts stage read the fast drive while the copy ran, and
    file") before wikidata was paused. Asked of the files once a second
    per process (`backend.rechecked`): the adoption renames the place whole,
    and the copy left beside the dump stays readable meanwhile."""
    # THE FAST PATH, a str and a dict lookup: building `_target`'s Paths on
    # every line was still 4.6 % of a build child after #98 (München,
    # 2026-10-30). The answer stands for RECHECK_S, keyed on the fast drive
    # too (`derived.place_kept`'s own key), and the adoption forgets it.
    key = str(dump)
    now = time.monotonic()
    hit = _dirs.get(key)
    if hit is not None and now - hit[0] < RECHECK_S and hit[1] == derived.places_key():
        return hit[2]
    target = _target(dump)                  # kept per process and per fast drive (`place_kept`)
    old = _beside(dump)
    got = old if (target != old and not _meta_path(target).is_file() and _meta_path(old).is_file()) else target
    _dirs[key] = (now, derived.places_key(), got)
    derived.used(got)                       # at most once an hour, only in a cache (`derived.used`)
    return got


#: str(dump) -> (when asked, the fast drive's key, the directory holding its pack)
_dirs: dict[str, tuple[float, str, Path]] = {}


def adopt_beside(dump: Path, *, log: Callable[[str], None] | None = None) -> bool:
    """A pack built beside the dump before the fast drive was named, carried
    there once (`derived.adopt`: whole or not at all; the original left for
    the operator), so the pass resumes from its last chunk and nothing is
    rebuilt (RULE 1). A directory there without a meta.json holds no pack
    (a pass that started before the copy finished) and is replaced."""
    import shutil
    from app.store import derived
    target, old = _target(dump), _beside(dump)
    if target == old or _meta_path(target).is_file() or not _meta_path(old).is_file():
        return False
    if target.exists():
        shutil.rmtree(target)
    t0 = time.monotonic()
    done = derived.adopt(old, target)
    _dirs.clear()                                                # landed: read there from now on
    if done and log is not None:
        log(f"[wikidata] pack: {Path(dump).name}: adopted into the fast drive {target} from {old} "
            f"in {time.monotonic() - t0:.0f} s (left in place there)")
    return done


def _signature(dump: Path) -> tuple[int, int]:
    st = Path(dump).stat()
    return st.st_size, st.st_mtime_ns


def _meta_path(d: Path) -> Path:
    return d / "meta.json"


#: meta.json parsed, by its path, its mtime and its size: read once while it
#: stands, not once per document's line (a records build asks it ~75.9 M times)
_metas: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


def _write_meta(d: Path, meta: dict[str, Any]) -> None:
    """meta.json written whole (tmp + replace), and this process's answers
    about it forgotten: the writer reads what it wrote. One place for the
    four writes the inventory found (2026-10-30)."""
    tmp = _meta_path(d).with_name(f"meta.json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(meta, sort_keys=True), encoding="utf-8")
    os.replace(tmp, _meta_path(d))
    forget_rechecked(lambda k: k[0] == "wikidata meta stamp")
    _dirs.clear()


def read_meta(dump: Path) -> dict[str, Any] | None:
    path = _meta_path(pack_dir(dump))
    try:
        st = rechecked(("wikidata meta stamp", str(path)), path.stat)
        stamp = (st.st_mtime_ns, st.st_size)
        got = _metas.get(str(path))
        if got is not None and got[0] == stamp:
            return dict(got[1])
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    _metas[str(path)] = (stamp, meta)
    return dict(meta)


def _meta_matches(meta: dict[str, Any] | None, dump: Path, languages: tuple[str, ...]) -> bool:
    if not meta:
        return False
    size, mtime = _signature(dump)
    return (meta.get("pack_version") == PACK_VERSION and meta.get("size") == size
            and meta.get("mtime_ns") == mtime and tuple(meta.get("languages") or ()) == tuple(languages))


def is_complete(dump: Path, languages: tuple[str, ...]) -> bool:
    """The pack covers the whole dump as it is now, its names and its
    families included."""
    adopt_beside(dump)
    meta = read_meta(dump)
    return (_meta_matches(meta, dump, languages) and bool(meta.get("complete")) and bool(meta.get("names_done"))
            and bool(meta.get("families_done")) and labels_path(dump).is_file())


def chunk_path(d: Path, chunk: int) -> Path:
    return d / f"{chunk:05d}.parquet"


def is_pruned(obj: dict) -> bool:
    """An entity whose `P31` (any rank) names a pruned class."""
    for st in (obj.get("claims") or {}).get("P31") or ():
        if not isinstance(st, dict):
            continue
        dv = ((st.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(dv, dict) and dv.get("id") in PRUNED_CLASSES:
            return True
    return False


def _labels_of(obj: dict, languages: tuple[str, ...]) -> list[tuple[str, str, str]]:
    eid = obj.get("id")
    out = []
    labels = obj.get("labels") or {}
    for lang in (*languages, "mul"):
        v = labels.get(lang)
        if isinstance(v, dict) and isinstance(v.get("value"), str) and v["value"]:
            out.append((eid, lang, v["value"]))
    return out


def _name_of(obj: dict, codes: dict[str, str]) -> tuple[str, str, str] | None:
    """The `name` row of an entity with no English and no `mul` label."""
    if names.has_label(obj, NAMED_UNLESS):
        return None
    got = names.display_name(obj, codes)
    return (str(obj.get("id")), got[0], got[1]) if got else None


def _language_of(obj: dict) -> tuple[str, str] | None:
    """The `language` row of a language item: its Wikimedia code (P424)."""
    code = names.language_code_of(obj)
    return (str(obj.get("id")), code) if code else None


def _row(entity: dump_mod.Entity, pruned: bool) -> dict[str, Any]:
    obj = entity.obj
    eid = str(obj.get("id") or "")
    if not ids.is_entity_id(eid):
        raise PackError(f"line {entity.index}: not an item or property id: {eid!r}")
    lastrevid = obj.get("lastrevid")
    return {"index": entity.index, "id": eid, "kind": ids.kind_of(eid), "native_id": ids.native_id_of(eid),
            "modified": str(obj.get("modified") or ""), "lastrevid": int(lastrevid) if isinstance(lastrevid, int) else -1,
            "pruned": pruned, "line": entity.raw}


def _write_chunk(table: pa.Table, tmp: Path) -> None:
    pq.write_table(table, tmp, compression="zstd", compression_level=3, row_group_size=ROW_GROUP)


#: Arrow's binary chunk limit (kBinaryMemoryLimit): `from_pylist` starts a new
#: chunk at the value that would take the current one past it
_BINARY_LIMIT = 2**31 - 2


def _split_points(lengths: Iterable[int], limit: int = _BINARY_LIMIT) -> list[int]:
    """Where `from_pylist` cuts a binary column of these value lengths."""
    out: list[int] = []
    cum = 0
    for i, n in enumerate(lengths):
        if cum + n > limit:
            out.append(i)
            cum = 0
        cum += n
    return out


def _as_serial_table(tables: list[pa.Table], limit: int = _BINARY_LIMIT) -> pa.Table:
    """A chunk's slices as the table the serial pass builds with ONE
    `from_pylist`: one chunk per column, and `line` cut exactly where
    from_pylist cuts it. The Parquet writer's pages follow the chunks: the
    same content cut elsewhere is other bytes — measured on the node,
    chunk 00000 (3.5 GB of JSON, cut at row 61,707): slices concatenated
    gave sha256 743458c0…, this gives the serial pass's 655c8fe2…."""
    import pyarrow.compute as pc

    t = pa.concat_tables(tables)
    cols = []
    for name in t.column_names:
        c = t.column(name)
        if name != "line":
            cols.append(c.combine_chunks())
            continue
        lengths = pc.binary_length(c).to_pylist() if len(c) else []
        bounds = [0, *_split_points(lengths, limit), len(c)]
        cols.append(pa.chunked_array([c.slice(a, b - a).combine_chunks() for a, b in zip(bounds, bounds[1:])],
                                     type=pa.binary()))
    return pa.Table.from_arrays(cols, schema=SCHEMA)


#: rows per window of `_write_slices`: a multiple of ROW_GROUP, so every
#: row group the writer forms is the one the whole table gives; ~40 MB of the
#: `line` column copied at a time (a chunk's row is ~20 KB of JSON)
WRITE_WINDOW = ROW_GROUP * 32


def _write_slices(tables: list[pa.Table], tmp: Path, *, limit: int = _BINARY_LIMIT,
                  window: int = WRITE_WINDOW) -> None:
    """The file `_write_chunk(_as_serial_table(tables))` writes, BYTE FOR BYTE,
    without the chunk's second copy (2026-12-03, the sixth worker kill: this
    writer, a thread of the worker's MAIN process, took Arrow's pool 2.2 ->
    4.3 GB in one second in `_as_serial_table`'s `combine_chunks`, and the
    kernel killed the process at 17.0 GB five seconds later). One
    ParquetWriter — what `pq.write_table` itself opens — is handed the chunk
    a window of rows at a time: each window's columns cut exactly as the
    serial table's are (one chunk; `line` at `_split_points`), and a window
    is a multiple of ROW_GROUP, so the row groups, pages and statistics are
    the same. What is copied at once is one window."""
    import pyarrow.compute as pc

    t = pa.concat_tables(tables)
    n = len(t)
    if not n or window % ROW_GROUP:
        _write_chunk(_as_serial_table(tables, limit), tmp)
        return
    line = t.column("line")
    cuts = _split_points(pc.binary_length(line).to_pylist(), limit)
    with pq.ParquetWriter(tmp, SCHEMA, compression="zstd", compression_level=3) as w:
        for a in range(0, n, window):
            b = min(a + window, n)
            bounds = [a, *(c for c in cuts if a < c < b), b]
            cols = []
            for name in t.column_names:
                if name == "line":
                    cols.append(pa.chunked_array([line.slice(x, y - x).combine_chunks()
                                                  for x, y in itertools.pairwise(bounds)], type=pa.binary()))
                else:
                    cols.append(t.column(name).slice(a, b - a).combine_chunks())
            w.write_table(pa.Table.from_arrays(cols, schema=SCHEMA), row_group_size=ROW_GROUP)


class _ChunkStream:
    """A chunk's file written AS ITS SLICES COME, in order: the file
    `_write_slices` writes from all of them, BYTE FOR BYTE (2026-12-07: the
    main process held the open chunk's answered slices until the whole chunk
    was written, 4.6 GiB at 19 M, and that room refused the pass's next
    child). The one ParquetWriter `_write_slices` opens is handed rows as soon
    as a whole row group's worth is there: every write a multiple of
    ROW_GROUP rows (at most `window`), so the row groups, pages and statistics
    are its; `line` cut where `_split_points` cuts the whole chunk, the
    running sum carried from slice to slice. Between slices it keeps a COPY of
    fewer than ROW_GROUP rows, so a slice is let go when `add` returns. One
    thread at a time."""

    def __init__(self, tmp: Path, *, limit: int = _BINARY_LIMIT, window: int = WRITE_WINDOW) -> None:
        if window < ROW_GROUP or window % ROW_GROUP:
            raise ValueError(f"a window is a multiple of ROW_GROUP ({ROW_GROUP}), not {window}")
        self.tmp, self._limit, self._window = tmp, limit, window
        self._writer: pq.ParquetWriter | None = None
        self._pending: list[pa.Table] = []      # rows given and not in the file, in order
        self._pending_rows = 0
        self._given = 0                          # rows given: the chunk's next row
        self._written = 0                        # rows in the file
        self._cum = 0                            # `line` bytes since from_pylist's last cut
        self._cuts: list[int] = []               # its cuts past the file's end, as rows of the chunk

    def add(self, table: pa.Table) -> None:
        import pyarrow.compute as pc

        if len(table):
            for i, n in enumerate(pc.binary_length(table.column("line")).to_pylist()):
                if self._cum + n > self._limit:          # `_split_points`, carried across slices
                    self._cuts.append(self._given + i)
                    self._cum = 0
                self._cum += n
            self._given += len(table)
            self._pending.append(table)
            self._pending_rows += len(table)
        while self._pending_rows >= ROW_GROUP:
            self._write(min(self._window, self._pending_rows // ROW_GROUP * ROW_GROUP))
        if self._pending:
            # fewer than ROW_GROUP rows, rebuilt from their values: nothing of
            # the slice's buffers kept (a slice of them would keep them whole)
            self._pending = [pa.Table.from_pylist(pa.concat_tables(self._pending).to_pylist(), schema=SCHEMA)]

    def _write(self, k: int) -> None:
        t = pa.concat_tables(self._pending)
        a, b = self._written, self._written + k
        bounds = [0, *(c - a for c in self._cuts if a < c < b), k]
        line = t.column("line")
        cols = []
        for name in t.column_names:
            if name == "line":
                cols.append(pa.chunked_array([line.slice(x, y - x).combine_chunks()
                                              for x, y in itertools.pairwise(bounds)], type=pa.binary()))
            else:
                cols.append(t.column(name).slice(0, k).combine_chunks())
        if self._writer is None:
            self._writer = pq.ParquetWriter(self.tmp, SCHEMA, compression="zstd", compression_level=3)
        self._writer.write_table(pa.Table.from_arrays(cols, schema=SCHEMA), row_group_size=ROW_GROUP)
        self._written = b
        self._cuts = [c for c in self._cuts if c > b]
        rest = t.slice(k)
        self._pending = [rest] if len(rest) else []
        self._pending_rows -= k

    def close(self) -> None:
        """The rest written and the file closed: `_write_slices`'s file."""
        if self._pending_rows:
            self._write(self._pending_rows)
        if self._writer is None:                 # no row at all: `_write_slices`'s own empty file
            _write_slices([SCHEMA.empty_table()], self.tmp)
            return
        w, self._writer = self._writer, None
        w.close()

    def abandon(self) -> None:
        """No file: what was written is removed. Never raises."""
        w, self._writer, self._pending, self._pending_rows = self._writer, None, [], 0
        if w is not None:
            with contextlib.suppress(Exception):
                w.close()
        with contextlib.suppress(OSError):
            self.tmp.unlink(missing_ok=True)


def _nothing(_f=None) -> None:
    return None


def _lines_bytes(lines: list[bytes]) -> int:
    """What a slice's lines hold in this process: their bytes and each bytes
    object's header (`sys.getsizeof`)."""
    return sum(map(sys.getsizeof, lines))


def _result_bytes(result: tuple[int, list, list, pa.Table]) -> int:
    """What a slice's answer holds in this process until its chunk is
    written: its table (`nbytes`, Arrow's pool) and its label and language
    rows (`sys.getsizeof` of each tuple and its strings, Python's own
    allocator — a shared string counted twice: the safe side)."""
    _pruned, labels, codes, table = result
    return int(table.nbytes) + _rows_bytes(labels, codes)


def _rows_bytes(labels: list[tuple[str, str, str]], codes: list[tuple[str, str]]) -> int:
    """A slice's label and language rows in this process, kept until its
    chunk's commit: each tuple and its strings (`sys.getsizeof`)."""
    return sum(sys.getsizeof(t) + sum(map(sys.getsizeof, t)) for rows in (labels, codes) for t in rows)


#: entities per child task: a chunk is cut into these so a task is ~1/10 of
#: a chunk's bytes (a chunk of 100,000 is 1.0–1.3 GB of JSON on the node,
#: 2026-10-20 — eleven children each holding a whole one would need ~30 GB)
SUB = 5_000


def _rows_job(lines: list[bytes], start: int,
              languages: tuple[str, ...]) -> tuple[int, list[tuple[str, str, str]], list[tuple[str, str]],
                                                   pa.Table]:
    """In a child: a slice of a chunk's lines parsed exactly as the serial
    pass parses them. Returns (pruned, labels, language codes, the slice's
    rows as a table of SCHEMA) — the parent writes the chunk's file from its
    slices."""
    rows: list[dict[str, Any]] = []
    labels: list[tuple[str, str, str]] = []
    codes: list[tuple[str, str]] = []
    pruned_n = 0
    for i, raw in enumerate(lines):
        try:
            obj = json.loads(raw)
        except ValueError as e:
            raise dump_mod.DumpError(f"entity {start + i}: not JSON ({e})") from None
        if not isinstance(obj, dict) or not isinstance(obj.get("id"), str):
            raise dump_mod.DumpError(f"entity {start + i}: an entity is an object with an `id`")
        pruned = is_pruned(obj)
        pruned_n += pruned
        rows.append(_row(dump_mod.Entity(start + i, raw, obj), pruned))
        labels.extend(_labels_of(obj, languages))
        code = _language_of(obj)
        if code is not None:
            codes.append(code)
    return pruned_n, labels, codes, pa.Table.from_pylist(rows, schema=SCHEMA)


def _child_nice() -> None:
    """A pack child: named (the hold's table places it), and nice."""
    parallel.name_process(parallel.PACK_COMM)
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass


def processes() -> int:
    """The pass's worker processes: the parse pool's size (1 = serial)."""
    return 1 if _parallel_failed else max(1, int(getattr(config, "PARSE_PROCESSES", 1)))


@contextmanager
def _decompressed(dump: Path, threads: int) -> Iterator[Any]:
    """The dump's bytes: through `lbzip2` on several cores when it is on the
    PATH (a non-zero exit is a stream it could not decode: truncated), else
    `dump.open_dump`."""
    exe = shutil.which("lbzip2") if str(dump).endswith(".bz2") else None
    if exe is None:
        with dump_mod.open_dump(dump) as f:
            yield f
        return
    proc = subprocess.Popen([exe, "-d", "-c", "-n", str(max(1, threads)), str(dump)],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1 << 20)
    try:
        yield proc.stdout
    finally:
        proc.stdout.close()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


#: A RESUME SEEKS (operator 2026-12-07, "B"). A resume that the dump's block
#: index places within this many entity lines of its point reads them (a few
#: blocks: ~70 entities a 900 kB block); placed farther — or not at all —
#: the index's own resumable pass is first carried to the point
#: (`bz2_blocks.build(until=)`), the decoding a skip from the start would do,
#: kept for every later resume. Measured before it (2026-12-07, 08:16-08:28Z
#: on the node): 19,000,000 entities skipped in 11 min 41 s, ~37 s a million
SEEK_SLACK = 20_000


def _line_id(line: bytes) -> str | None:
    try:
        obj = json.loads(dump_mod._strip_line(line))
    except ValueError:
        return None
    return obj.get("id") if isinstance(obj, dict) and isinstance(obj.get("id"), str) else None


def _row_id(d: Path, ordinal: int, chunk: int) -> str | None:
    """The id of entity `ordinal` as the pack's committed chunk holds it —
    its `index` column checked — else None."""
    try:
        f = pq.ParquetFile(chunk_path(d, ordinal // chunk))
        row = ordinal % chunk
        for g in range(f.metadata.num_row_groups):
            n = f.metadata.row_group(g).num_rows
            if row < n:
                t = f.read_row_group(g, columns=["index", "id"])
                return t.column("id")[row].as_py() if t.column("index")[row].as_py() == ordinal else None
            row -= n
    except (OSError, pa.ArrowException):
        return None
    return None


def _seek_point(dump: Path, skip: int, threads: int, say: Callable[[str], None],
                stop: Callable[[], bool] | None) -> Any:
    """Where the dump's block index lets a resume after `skip` entities
    begin (`bz2_blocks.SeekPoint`), None where it cannot, or STOPPED: the
    stop asked while the index's pass was carried to the point."""
    from app.engines import bz2_blocks
    if skip <= 0 or not str(dump).endswith(".bz2"):
        return None
    want = skip - 1                    # the last skipped line: read and checked against the pack
    point = bz2_blocks.seek_point(dump, dump_mod.LINES, want)
    if want - (point.first if point is not None else 0) <= SEEK_SLACK:
        # near enough to read: no carry, so a resume this short asks its stop
        # no sooner than the skip did (every SKIP_STOP_EVERY lines)
        return point
    done = (bz2_blocks.progress(dump) or (0, 0))[0]
    say(f"[wikidata] pack: {dump.name}: placing entity {skip:,} in the dump's block index (its pass "
        f"carried from byte {done:,}) — the decoding a skip would do, kept for every later resume")

    def every(at: int, total: int) -> None:
        say(Position(f"[wikidata] pack: {dump.name}: placing entity {skip:,}: block index at byte {at:,} "
                     f"of {total:,} ({at / max(1, total):.1%})"))

    try:
        bz2_blocks.build(dump, dump_mod.LINES, threads=threads, stop=stop, until=want, every=every)
    except bz2_blocks.Incomplete as e:
        if e.why != bz2_blocks.PLACED:
            return STOPPED if stop is not None and stop() else point
    except derived.Busy:               # another process carries it: the point it has, never a wait
        return point
    except (bz2_blocks.BlockIndexError, ImportError, OSError) as e:
        say(f"[wikidata] pack: {dump.name}: no block index ({type(e).__name__}: {e}); the resume skips")
        return point
    return bz2_blocks.seek_point(dump, dump_mod.LINES, want) or point


#: `_seek_point`'s answer when the stop was asked: the pass ends, nothing read
STOPPED = object()


@contextmanager
def _positioned(dump: Path, d: Path, point: Any, chunk: int, threads: int, say: Callable[[str], None],
                whole: Callable[[], Any]) -> Iterator[tuple[Any, int]]:
    """(stream, the entity line it begins on): from `point` (a block the
    dump's index placed) where its first entity line is the one the pack
    holds at that ordinal — read, and compared by id with the committed
    chunk's row — else the whole dump from its start (`whole()`, ordinal
    0), the resume then skipping as before the index. A seek the pack's own
    rows do not confirm is never trusted."""
    from app.engines import bz2_blocks
    if point is not None:
        with contextlib.ExitStack() as opened:
            try:
                stream = opened.enter_context(bz2_blocks.open_at(dump, point, threads=threads))
                got, why = _line_id(stream.readline()), None
            except Exception as e:     # noqa: BLE001 — the seek is an optimisation: the start is the fallback
                got, why = None, f"{type(e).__name__}: {e}"
            want = _row_id(d, point.first, chunk)
            if why is None and got is not None and got == want:
                say(f"[wikidata] pack: {dump.name}: resuming at entity {point.first:,} ({got}), block at byte "
                    f"{point.bit // 8:,} — the dump's block index")
                yield stream, point.first + 1
                return
            say(f"[wikidata] pack: {dump.name}: the block index places entity {point.first:,} at byte "
                f"{point.bit // 8:,}, where " + (why or f"the dump has {got!r} and the pack {want!r}")
                + ": read from the start")
    with whole() as stream:
        yield stream, 0


def build(dump: Path, *, languages: tuple[str, ...] = ("en",), log: Callable[[str], None] | None = None,
          stop: Callable[[], bool] | None = None, chunk: int = CHUNK,
          workers: int | None = None) -> dict[str, Any]:
    """One streaming pass, or its continuation. Returns the meta written:
    `{complete, chunks, entities, pruned, ...}`; `complete` False when `stop`
    ended the pass at a chunk boundary (resumable, nothing lost). `workers`:
    the pass's processes (default `processes()`); 1 is the serial pass.
    ONE WRITER of the pack at a time, across processes: a second one gets
    `derived.Busy` at once and defers (`WRITER`)."""
    dump = Path(dump)
    say = log or (lambda m: None)
    adopt_beside(dump, log=say)
    d = pack_dir(dump)
    d.mkdir(parents=True, exist_ok=True)
    with derived.writing(d / WRITER, f"the pack build of {dump.name}"):
        carry_labels(dump, log=say)
        meta = _build(dump, d, languages=languages, say=say, stop=stop, chunk=chunk, workers=workers)
        if meta.get("complete") and meta.get("families_done"):
            _unwant(dump)                   # a reader asked for it (`want`): it is back
        return meta


#: the pack's writer lock (`derived.writing`): the build, the codes pass and
#: the regroup each write files the others read or replace — two of them at
#: once, from a scan and a records build, or two scans of collections on one
#: dump, had nothing between them but a thread lock (2026-10-30 inventory)
WRITER = "writer.lock"


def _build(dump: Path, d: Path, *, languages: tuple[str, ...], say: Callable[[str], None],
           stop: Callable[[], bool] | None, chunk: int, workers: int | None) -> dict[str, Any]:
    size, mtime = _signature(dump)
    meta = read_meta(dump)
    n_workers = processes() if workers is None else max(1, int(workers))
    if not _meta_matches(meta, dump, languages) and _upgradable(meta, dump, languages):
        return _finish(dump, d, meta, say=say, stop=stop, workers=n_workers, upgrade=True)
    newer = (meta or {}).get("pack_version")
    if isinstance(newer, int) and newer > PACK_VERSION:
        # A NEWER CODE'S PACK is never started over (München, 2026-10-24: the
        # deployed version-1 worker would have unlinked the 100 GB a version-2
        # upgrade had just written, had its scan reached the dump): refused,
        # left as it is, for the code that wrote it
        raise PackError(f"{dump.name}: its pack is version {newer}, written by newer code than this "
                        f"(version {PACK_VERSION}); left untouched")
    if not _meta_matches(meta, dump, languages):
        # another dump, an older version or other languages: start over
        for p in d.glob("*.parquet"):
            p.unlink()
        _drop_labels(dump)
        meta = {"pack_version": PACK_VERSION, "size": size, "mtime_ns": mtime, "languages": list(languages),
                "chunk": chunk, "chunks": 0, "entities": 0, "pruned": 0, "complete": False, "dump": dump.name}
        _write_meta(d, meta)
    if meta.get("complete"):
        _labels_or_refuse(dump, meta)
        return meta if meta.get("families_done") else _finish(dump, d, meta, say=say, stop=stop, workers=n_workers)
    if meta.get("chunk") != chunk:
        raise PackError(f"the pack was started with chunk {meta.get('chunk')}; resume with the same")
    done_chunks = int(meta["chunks"])
    skip = done_chunks * chunk
    _labels_or_refuse(dump, meta)
    labels_file = labels_path(dump)
    labels_file.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(labels_file, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute(_LABELS_SCHEMA)
    con.execute(_LANGUAGES_SCHEMA)
    rows: list[dict[str, Any]] = []
    labels: list[tuple[str, str, str]] = []
    codes: list[tuple[str, str]] = []
    pruned_n = int(meta["pruned"])
    t0 = time.monotonic()

    def flush_chunk(chunk_no: int, complete: bool) -> None:
        nonlocal rows, labels, codes, done_chunks
        if rows:
            tmp = chunk_path(d, chunk_no).with_name(f"{chunk_no:05d}.parquet.tmp")
            table = pa.Table.from_pylist(rows, schema=SCHEMA)
            pq.write_table(table, tmp, compression="zstd", compression_level=3, row_group_size=ROW_GROUP)
            con.execute("BEGIN IMMEDIATE")
            con.executemany("INSERT OR REPLACE INTO label (id, lang, label) VALUES (?, ?, ?)", labels)
            con.executemany("INSERT OR REPLACE INTO language (id, code) VALUES (?, ?)", codes)
            con.execute("COMMIT")
            os.replace(tmp, chunk_path(d, chunk_no))
            done_chunks = chunk_no + 1
            meta.update(chunks=done_chunks, entities=done_chunks * chunk if not complete else meta["entities"])
        meta.update(pruned=pruned_n, complete=complete)
        _write_meta(d, meta)
        rows, labels, codes = [], [], []

    say(f"[wikidata] pack: {dump.name}: {'resuming after' if skip else 'starting;'} {skip} entities"
        if skip else f"[wikidata] pack: {dump.name}: starting")
    if n_workers > 1:
        try:
            result = _build_parallel(dump, d, meta, con, languages=languages, say=say, stop=stop,
                                     chunk=chunk, workers=n_workers, t0=t0)
        finally:
            con.close()
        return _finish(dump, d, result, say=say, stop=stop, workers=n_workers) if result.get("complete") \
            else result
    watch = cpu_limit.Watch(lambda m: say(f"[wikidata] pack: {dump.name}: {m}"))
    point = _seek_point(dump, skip, n_workers, say, stop)
    if point is STOPPED:
        con.close()
        return meta
    with _positioned(dump, d, point, chunk, n_workers, say, lambda: dump_mod.open_dump(dump)) as (stream, at):
        result = dump_mod.ReadResult()
        count = 0
        chunk_no = done_chunks
        for entity in dump_mod.iter_entities(stream, result=result, start_index=at, skip=skip - at, stop=stop,
                                             inside=at > 0):
            obj = entity.obj
            pruned = is_pruned(obj)
            if pruned:
                pruned_n += 1
            rows.append(_row(entity, pruned))
            labels.extend(_labels_of(obj, languages))
            code = _language_of(obj)
            if code is not None:
                codes.append(code)
            count += 1
            if len(rows) >= chunk:
                flush_chunk(chunk_no, complete=False)
                chunk_no += 1
                say(Position(f"[wikidata] pack: {dump.name}: {skip + count} entities, {chunk_no} chunk file(s), "
                             f"{time.monotonic() - t0:.0f} s"))
                if stop is not None and stop():
                    con.close()
                    return meta
                # the node profile's pause (app/store/cpu_limit.py), at this chunk's commit
                if watch.limit().cores == 0 and not cpu_limit.wait_while_paused(stop, watch):
                    con.close()
                    return meta
        if result.stopped:                 # asked during the resume's skip: nothing read, nothing owed
            con.close()
            return meta
        # the tail: the last, partial chunk — complete only when the stream ended whole
        if not result.complete:
            if rows:
                say(f"[wikidata] pack: {dump.name}: the stream ended {result.truncated_at or 'unexpectedly'}: "
                    f"{len(rows)} entities of an incomplete chunk not written")
            con.close()
            raise PackError(f"{dump.name}: the dump ended before its closing bracket (truncated download?)")
        meta["entities"] = skip + count
        flush_chunk(chunk_no, complete=True)
    con.close()
    say(f"[wikidata] pack: {dump.name}: complete — {meta['entities']} entities, {meta['pruned']} pruned, "
        f"{meta['chunks']} chunk file(s), {time.monotonic() - t0:.0f} s")
    return _finish(dump, d, meta, say=say, stop=stop, workers=n_workers)


# ---- after the chunks: the codes and the names, from the pack's own lines --------------------

#: an English or mul label, as the dump writes one: `"en":{"language":"en","value":"<not empty>`
_NAMED_LABEL = re.compile(rb'"en":\{"language":"en","value":"[^"]|"mul":\{"language":"mul","value":"[^"]')


def _upgradable(meta: dict[str, Any] | None, dump: Path, languages: tuple[str, ...]) -> bool:
    """A COMPLETE version-1 or version-2 pack of this very dump and
    languages: version 2 only adds the `language` and `name` tables, version
    3 the class tree and the families, so it is upgraded, not rebuilt."""
    if not meta or meta.get("pack_version") not in (1, 2) or not meta.get("complete"):
        return False
    size, mtime = _signature(dump)
    return (meta.get("size") == size and meta.get("mtime_ns") == mtime
            and tuple(meta.get("languages") or ()) == tuple(languages))


def maybe_unnamed(line: bytes) -> bool:
    """False only when the line certainly has an English or `mul` label, so
    no `name` row: the label map runs from `"labels":` to `"descriptions":`
    (a JSON string cannot hold an unescaped quote, so neither key occurs in
    a value, and the dump writes the labels first). Anything else is parsed."""
    a = line.find(b'"labels":')
    b = line.find(b'"descriptions":', a) if a >= 0 else -1
    return a < 0 or b < 0 or _NAMED_LABEL.search(line, a, b) is None


def _lines(path: str) -> Iterator[tuple[int, bytes]]:
    pf = pq.ParquetFile(path)
    for g in range(pf.num_row_groups):
        t = pf.read_row_group(g, columns=["index", "line"])
        yield from zip(t.column("index").to_pylist(), t.column("line").to_pylist())


def _parsed(path: str, index: int, raw: bytes) -> dict:
    try:
        return json.loads(raw)
    except ValueError as e:
        raise PackError(f"{Path(path).name}: entity {index} is not JSON ({e})") from None


def _languages_job(path: str) -> list[tuple[str, str]]:
    """One chunk file's `language` rows (a version-1 pack's upgrade): only
    the lines that name P424 are parsed."""
    out = []
    for index, raw in _lines(path):
        if b'"P424":[' in raw:
            row = _language_of(_parsed(path, index, raw))
            if row is not None:
                out.append(row)
    return out


_CODES: dict[str, str] = {}


def _set_codes(codes: dict[str, str]) -> None:
    _CODES.clear()
    _CODES.update(codes)


def _names_init(codes: dict[str, str]) -> None:
    """A names child: the language codes, once; nice as every pack child."""
    _child_nice()
    _set_codes(codes)


def _names_job(path: str) -> list[tuple[str, str, str]]:
    """One chunk file's `name` rows: every line read, the unnamed ones parsed."""
    out = []
    for index, raw in _lines(path):
        if maybe_unnamed(raw):
            row = _name_of(_parsed(path, index, raw), _CODES)
            if row is not None:
                out.append(row)
    return out


# ---- the class tree and the families (version 3) ---------------------------------------------

def _subclass_job(path: str) -> tuple[list[tuple[int, int]], int]:
    """One chunk file's P279 links between items (child, parent; the
    non-deprecated values, families.item_values) and its largest item
    number — of every entity, pruned ones included: the class tree is the
    dump's. Only the lines that name P279 anywhere are parsed — a line
    without the bytes `"P279"` has no such statement, however it is spaced."""
    ids_ = pq.read_table(path, columns=["id"]).column("id").to_pylist()
    top = max((q for q in map(families.number, ids_) if q is not None), default=0)
    edges: list[tuple[int, int]] = []
    for index, raw in _lines(path):
        if b'"P279"' not in raw:
            continue
        obj = _parsed(path, index, raw)
        q = families.number(obj.get("id"))
        if q is None:
            continue
        for parent in families.item_values((obj.get("claims") or {}).get("P279")):
            edges.append((q, parent))
    return edges, top


def _write_subclass(con: sqlite3.Connection, k: int, result: tuple[list[tuple[int, int]], int]) -> None:
    edges, top = result
    con.executemany("INSERT OR REPLACE INTO subclass (id, parent) VALUES (?, ?)", edges)
    con.execute("INSERT OR REPLACE INTO chunk_top (chunk, max_item) VALUES (?, ?)", (k, top))


#: a codes child's map and the walk of the classes newer than it
_FMAP: dict[str, Any] = {}
#: per chunk and family, the classes kept for the report
REPORT_CLASSES = 200


def _set_fmap(raw: bytes, walked: dict[int, int]) -> None:
    _FMAP.clear()
    _FMAP.update(map=families.load_map(raw), walked=walked)


def _codes_init(raw: bytes, walked: dict[int, int]) -> None:
    """A codes child: the map and the walk, once; nice as every pack child."""
    _child_nice()
    _set_fmap(raw, walked)


def _codes_job(path: str) -> tuple[int, bytes, dict[str, Any]]:
    """One chunk file's family codes, one byte an entity in dump order, and
    its summary (records and pruned per family, the classes that decided);
    a line without the bytes `"P31"` and `"P1435"` anywhere has neither
    statement, and is not parsed."""
    from collections import Counter
    fmap, walked = _FMAP["map"], _FMAP["walked"]
    pf = pq.ParquetFile(path)
    out = bytearray()
    start = None
    records: Counter = Counter()
    pruned_n: Counter = Counter()
    deciding: Counter = Counter()
    walked_n = 0
    for g in range(pf.num_row_groups):
        t = pf.read_row_group(g, columns=["index", "id", "pruned", "line"])
        for index, eid, pruned, raw in zip(t.column("index").to_pylist(), t.column("id").to_pylist(),
                                           t.column("pruned").to_pylist(), t.column("line").to_pylist()):
            if start is None:
                start = index
            if eid[:1] != "Q" or (b'"P31"' not in raw and b'"P1435"' not in raw):
                code, by = families.family_and_class({"id": eid}, fmap)
            else:
                code, by = families.family_and_class(_parsed(path, index, raw), fmap, walked)
            out.append(code)
            (pruned_n if pruned else records)[code] += 1
            if by is not None:
                deciding[(code, by)] += 1
                walked_n += by > fmap.max_item
    top: dict[str, list[list[int]]] = {}
    for (code, cls), n in deciding.most_common():
        got = top.setdefault(str(code), [])
        if len(got) < REPORT_CLASSES:
            got.append([cls, n])
    summary = {"records": {str(c): n for c, n in sorted(records.items())},
               "pruned": {str(c): n for c, n in sorted(pruned_n.items())},
               "classes": top, "walked": walked_n}
    return int(start or 0), bytes(out), summary


def _hex(sha: str) -> str:
    return sha.split(":", 1)[1][:16]


def map_path(d: Path, sha: str) -> Path:
    return d / f"families-{_hex(sha)}.json"


def codes_path(d: Path, sha: str) -> Path:
    return d / f"families-{_hex(sha)}.u8"


def report_path(d: Path, sha: str) -> Path:
    return d / f"families-{_hex(sha)}.report.json"


def _codes_pass(dump: Path, d: Path, meta: dict[str, Any], con: sqlite3.Connection, fmap: families.FamilyMap, *,
                say: Callable[[str], None], stop: Callable[[], bool] | None, workers: int) -> bool:
    """Every entity's family code under `fmap`, chunk by chunk into its
    `.u8` (preallocated, written at the chunk's first index, synced before
    the resume point moves), then the report. The classes newer than the
    map are walked over THIS dump's links (families.walk). True when done."""
    done = dict(meta.get("families_codes") or {})
    if done.get(fmap.sha256):
        return True
    rows = con.execute("SELECT id, parent FROM subclass WHERE id > ?", (fmap.max_item,)).fetchall()
    walked = families.walk((r[0] for r in rows), (r[1] for r in rows), fmap)
    if walked:
        say(f"[wikidata] pack: {dump.name}: {len(walked)} classes newer than the map's dump "
            f"{fmap.dump}, placed by this dump's P279 links")
    out = codes_path(d, fmap.sha256)
    total = int(meta.get("entities") or 0)
    if not out.is_file() or out.stat().st_size != total:
        with open(out, "wb") as f:
            f.truncate(total)

    def write(con: sqlite3.Connection, k: int, result: tuple[int, bytes, dict[str, Any]]) -> None:
        start, codes, summary = result
        with open(out, "r+b") as f:
            f.seek(start)
            f.write(codes)
            f.flush()
            os.fsync(f.fileno())
        con.execute("INSERT OR REPLACE INTO family_chunk (map, chunk, summary) VALUES (?, ?, ?)",
                    (fmap.sha256, k, json.dumps(summary, sort_keys=True)))

    if not _lines_pass(dump, d, meta, con, what=f"codes_{_hex(fmap.sha256)}", job=_codes_job, insert=write,
                       say=say, stop=stop, workers=workers, init=_codes_init, serial_init=_set_fmap,
                       init_args=(fmap.raw, walked)):
        return False
    _write_report(dump, d, con, fmap, say=say)
    meta.pop(f"codes_{_hex(fmap.sha256)}_chunks", None)
    done[fmap.sha256] = True
    meta["families_codes"] = done
    _write_meta(d, meta)
    return True


def _write_report(dump: Path, d: Path, con: sqlite3.Connection, fmap: families.FamilyMap, *,
                  say: Callable[[str], None]) -> None:
    """Each family's records and pruned entities, and the classes that put
    the most entities in it (merged from each chunk's first
    `REPORT_CLASSES`: exact counts for every class that leads a chunk), with
    their labels — what is read before `create` pins the map."""
    from collections import Counter
    records: Counter = Counter()
    pruned_n: Counter = Counter()
    classes: dict[int, Counter] = {}
    walked_n = 0
    for (raw,) in con.execute("SELECT summary FROM family_chunk WHERE map=? ORDER BY chunk", (fmap.sha256,)):
        s = json.loads(raw)
        records.update({int(c): n for c, n in s["records"].items()})
        pruned_n.update({int(c): n for c, n in s["pruned"].items()})
        for c, pairs in s["classes"].items():
            classes.setdefault(int(c), Counter()).update({cls: n for cls, n in pairs})
        walked_n += int(s.get("walked") or 0)
    labels_of = LabelTable(dump)

    def label(q: int) -> str | None:
        for lang in ("en", "mul"):
            got = labels_of(f"Q{q}", lang)
            if got:
                return got
        return None
    # `walked_entities`: entities decided by a class newer than the map,
    # placed by this dump's links — 0 on the map's own dump, by definition
    report = {"map": fmap.sha256, "map_dump": fmap.dump, "dump": dump.name, "walked_entities": walked_n,
              "families": [{"family": f, "records": records.get(code, 0), "pruned": pruned_n.get(code, 0),
                            "roots": [[q, label(q)] for q in fmap.roots.get(f, ())],
                            "top_classes": [[q, label(q), n] for q, n in classes.get(code, Counter()).most_common(
                                50 if code == fmap.other else 25)]}
                           for code, f in enumerate(fmap.families, 1)],
              # well-known classes and the family the map gives them (families.PROBES)
              "probes": [[q, label(q), fmap.name(fmap.code_of_class(q))] for q in families.PROBES]}
    tmp = report_path(d, fmap.sha256).with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, report_path(d, fmap.sha256))
    say(f"[wikidata] pack: {dump.name}: families under map {fmap.sha256[:23]}… — " + ", ".join(
        f"{f} {records.get(code, 0)}" + (f" (+{pruned_n[code]} pruned)" if pruned_n.get(code) else "")
        for code, f in enumerate(fmap.families, 1)) + f"; report {report_path(d, fmap.sha256).name}")


#: WHAT ONE PACK CHILD HOLDS while it computes. Each slice or chunk file a
#: child is handed reserves this from the worker's parse budget
#: (`parallel.reserve`) until it is answered: the pass ran in the worker's
#: cgroup beside the parse pool and asked nothing of its admission, which had
#: granted eleven parts at the resume. MEASURED: 0.37 GiB each at the third
#: worker hold (10:41Z), then 549-1,112 MiB each at the fourth (13:43:55-
#: 13:48:21Z, eleven children, 9.0-9.7 GiB in all; München's "Held by"
#: lines): the largest, rounded up, as the parse pool's undeclared part is.
CHILD_BYTES = int(1.1 * 2 ** 30)
#: one wait for room, while nothing of the pass computes: a stop is seen
#: within it
ROOM_WAIT_S = 5.0
#: the longest a pass waits for room with nothing of it computing: then it
#: ends as a stop does, resumable at its chunk (a pipeline thread never waits
#: without a bound)
ROOM_WAIT_MAX_S = 600.0


def _room(computing: bool, stop: Callable[[], bool] | None, say: Callable[[str], None],
          what: str) -> Callable[[], None] | None:
    """One child's memory (`CHILD_BYTES`) from the worker's parse budget.
    With something of the pass computing: asked once (None: the caller waits
    for what computes, whose answers give room back). With nothing computing:
    waited for at this boundary in bounded slices, said once, until `stop`
    asks or ROOM_WAIT_MAX_S has passed (None: the pass ends as a stop does,
    resumable). With no limit to read, granted at once."""
    give = parallel.reserve(CHILD_BYTES, who=f"the wikidata pack's child ({what})")
    if give is not None or computing:
        return give
    say(f"[wikidata] pack: {what}: waiting for room in the worker's memory for one more child "
        f"({CHILD_BYTES / 2 ** 30:.1f} GiB; {parallel.room_said(CHILD_BYTES)})")
    until = time.monotonic() + ROOM_WAIT_MAX_S
    while not (stop is not None and stop()):
        if time.monotonic() >= until:
            say(f"[wikidata] pack: {what}: no room for a child in {ROOM_WAIT_MAX_S:.0f} s: the pass stops "
                f"here, resumable at its chunk ({parallel.room_said(CHILD_BYTES)})")
            return None
        # with nothing of it computing, the parse pool's idle children give
        # back what they keep when that is the room (`parallel.reserve`'s
        # `beside`; 2026-12-07, fifteen of them kept 12.4 GiB at 19 M)
        give = parallel.reserve(CHILD_BYTES, wait_s=ROOM_WAIT_S, beside=f"the wikidata pack's child ({what})")
        if give is not None:
            return give
    return None


def _lines_pass(dump: Path, d: Path, meta: dict[str, Any], con: sqlite3.Connection, *, what: str,
                job: Callable[[str], Any], insert: str | Callable[[sqlite3.Connection, int, Any], None],
                say: Callable[[str], None], stop: Callable[[], bool] | None, workers: int,
                init: Callable | None = None, serial_init: Callable | None = None, init_args: tuple = ()) -> bool:
    """`job` over every chunk file in order, its rows committed per chunk
    with the resume point (`<what>_chunks`) in the meta. `insert` is the
    statement the rows go through, or a callable `(con, chunk, result)`
    that writes them inside the same transaction. True when every chunk is
    done; False when `stop` asked or the pool failed (resumable)."""
    global _parallel_failed
    from collections import deque
    from concurrent.futures.process import BrokenProcessPool

    files = [str(p) for p in chunk_files(dump)]
    key = f"{what}_chunks"
    start = int(meta.get(key) or 0)
    t0 = time.monotonic()

    def commit(k: int, rows: Any) -> bool:
        con.execute("BEGIN IMMEDIATE")
        if callable(insert):
            insert(con, k, rows)
        else:
            con.executemany(insert, rows)
        con.execute("COMMIT")
        meta[key] = k + 1
        _write_meta(d, meta)
        if (k + 1) % 50 == 0 or k + 1 == len(files):
            say(Position(f"[wikidata] pack: {dump.name}: {what}, {k + 1} of {len(files)} chunk files, "
                         f"{time.monotonic() - t0:.0f} s"))
        return not (stop is not None and stop()) or k + 1 == len(files)

    # THE NODE PROFILE'S CORES (app/store/cpu_limit.py, operator 2026-10-27): at
    # most that many chunk files computing at once, re-read at each chunk's
    # commit; 0 pauses there — what is computing finishes and is committed,
    # then a bounded wait that honours `stop` (False: resumable, as a stop)
    watch = cpu_limit.Watch(lambda m: say(f"[wikidata] pack: {dump.name}: {what}: {m}"))
    n = 1 if _parallel_failed else workers
    if n <= 1:
        if serial_init is not None:
            serial_init(*init_args)
        for k in range(start, len(files)):
            if watch.limit().cores == 0 and not cpu_limit.wait_while_paused(stop, watch):
                return False
            if not commit(k, job(files[k])):
                return False
        return True
    hung = False
    from app.engines import parallel
    ex = ProcessPoolExecutor(max_workers=n, mp_context=multiprocessing.get_context("spawn"),
                             initializer=parallel.child_start, initargs=(init or _child_nice, *init_args))
    try:
        nxt = start
        pending: deque = deque()
        lim = watch.limit()

        def fill() -> bool:
            # computing (not merely answered and waiting for its turn to
            # commit) below the profile's cores, and each one with its
            # child's memory reserved (`_room`); the parent holds at most
            # n + 2 results either way. False: stopped while waiting for room
            nonlocal nxt
            while nxt < len(files) and len(pending) < n + 2 and lim.cores != 0 \
                    and sum(1 for _k, f in pending if not f.done()) < cpu_limit.cap(n + 2, lim):
                # pending — computing, or answered and waiting for its commit —
                # gives room back on its own: ask once; with nothing pending, wait
                give = _room(bool(pending), stop, say, f"{dump.name}: {what}")
                if give is None:
                    return bool(pending)
                try:
                    fut = ex.submit(job, files[nxt])
                except BaseException:
                    give()
                    raise
                fut.add_done_callback(lambda _f, g=give: g())
                pending.append((nxt, fut))
                nxt += 1
            return True
        if not fill():
            return False
        while True:
            if not pending:
                if nxt >= len(files):
                    return True
                # paused, with nothing computing: wait at this boundary
                if not cpu_limit.wait_while_paused(stop, watch):
                    return False
                lim = watch.limit()
                if not fill():
                    return False
                continue
            k, fut = pending.popleft()
            if not commit(k, fut.result(timeout=CHUNK_TIMEOUT_S)):
                return False
            lim = watch.limit()                  # a chunk's commit: the unit boundary
            if not fill():
                return False
    except (BrokenProcessPool, TimeoutError) as e:
        _parallel_failed = True
        hung = isinstance(e, TimeoutError)
        say(f"[wikidata] pack: {dump.name}: the {what} pool failed ({type(e).__name__}: {e}); stopped after "
            f"{meta.get(key, start)} chunk(s), resumable; the next pass of this process is serial")
        return False
    finally:
        if hung:
            # a stuck child is terminated: a pool left to finish would be
            # joined by the interpreter's exit for as long as it is stuck
            parallel.discard(ex)
        else:
            ex.shutdown(wait=True, cancel_futures=True)


def _finish(dump: Path, d: Path, meta: dict[str, Any], *, say: Callable[[str], None],
            stop: Callable[[], bool] | None, workers: int, upgrade: bool = False) -> dict[str, Any]:
    """After the chunks, each from the pack's own lines and resumable at a
    chunk: the language codes (a version-1 pack's upgrade; a build wrote
    them with the chunks), the names (`names_done`: parser 2 may read from
    here on), the class tree, the family map this dump gives and every
    entity's code under it with the report (`families_done`); upgrading,
    then the version. Returns the meta, `complete` False while this has not
    ended — the caller defers and the next pass resumes."""
    _labels_or_refuse(dump, meta)
    con = sqlite3.connect(labels_path(dump), isolation_level=None)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        for schema in (_LANGUAGES_SCHEMA, _NAMES_SCHEMA, _SUBCLASS_SCHEMA, _CHUNK_TOP_SCHEMA, _FAMILY_CHUNK_SCHEMA):
            con.execute(schema)
        if upgrade:
            say(f"[wikidata] pack: {dump.name}: version {meta.get('pack_version')} → {PACK_VERSION} from the "
                f"pack's own lines (RULE 1: no pass over the dump)")
        if upgrade and meta.get("pack_version") == 1 and not meta.get("languages_done"):
            if not _lines_pass(dump, d, meta, con, what="languages", job=_languages_job,
                               insert="INSERT OR REPLACE INTO language (id, code) VALUES (?, ?)",
                               say=say, stop=stop, workers=workers):
                return {**meta, "complete": False}
            meta["languages_done"] = True
            _write_meta(d, meta)
        if not meta.get("names_done"):
            codes = dict(con.execute("SELECT id, code FROM language").fetchall())
            if not _lines_pass(dump, d, meta, con, what="names", job=_names_job,
                               insert="INSERT OR REPLACE INTO name (id, lang, label) VALUES (?, ?, ?)",
                               say=say, stop=stop, workers=workers, init=_names_init, serial_init=_set_codes,
                               init_args=(codes,)):
                return {**meta, "complete": False}
            for k in ("languages_chunks", "names_chunks", "languages_done"):
                meta.pop(k, None)
            meta["names_done"] = True
            _write_meta(d, meta)
            say(f"[wikidata] pack: {dump.name}: {len(codes)} language codes, "
                f"{con.execute('SELECT COUNT(*) FROM name').fetchone()[0]} names")
        if not meta.get("subclass_done"):
            if not _lines_pass(dump, d, meta, con, what="subclass", job=_subclass_job, insert=_write_subclass,
                               say=say, stop=stop, workers=workers):
                return {**meta, "complete": False}
            meta.pop("subclass_chunks", None)
            meta["max_item"] = int(con.execute("SELECT COALESCE(MAX(max_item), 0) FROM chunk_top").fetchone()[0])
            meta["subclass_done"] = True
            _write_meta(d, meta)
            say(f"[wikidata] pack: {dump.name}: the class tree — "
                f"{con.execute('SELECT COUNT(*) FROM subclass').fetchone()[0]} P279 links, "
                f"the largest item Q{meta['max_item']}")
        if not meta.get("families_map"):
            raw = _creation_map(dump, con, int(meta["max_item"]))
            sha = "sha256:" + hashlib.sha256(raw).hexdigest()
            tmp = map_path(d, sha).with_suffix(".tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, map_path(d, sha))
            meta["families_map"] = sha
            _write_meta(d, meta)
            say(f"[wikidata] pack: {dump.name}: its family map {sha} ({len(raw)} bytes, {map_path(d, sha).name})")
        fmap = families.load_map(map_path(d, meta["families_map"]).read_bytes())
        if not _codes_pass(dump, d, meta, con, fmap, say=say, stop=stop, workers=workers):
            return {**meta, "complete": False}
        meta["families_done"] = True
        if upgrade:
            meta["pack_version"] = PACK_VERSION
        _write_meta(d, meta)
        return meta
    finally:
        con.close()


def _creation_map(dump: Path, con: sqlite3.Connection, max_item: int) -> bytes:
    """The family map of this dump's own class tree (families.build_map)."""
    from array import array
    child, parent = array("q"), array("q")
    for c, p in con.execute("SELECT id, parent FROM subclass"):
        child.append(c)
        parent.append(p)
    return families.build_map(child, parent, max_item=max_item, dump=Path(dump).name)


_ready: set[str] = set()
_codes_cache: dict[str, dict[str, str]] = {}


def ready(dump: Path) -> bool:
    """A pack of version 2 or later, complete, whose names are done: what
    parser 2 reads — the families (version 3) do not hold it up."""
    key = str(pack_dir(dump))
    if key in _ready:
        return True
    meta = read_meta(dump) or {}
    version = meta.get("pack_version")
    ok = (isinstance(version, int) and 2 <= version <= PACK_VERSION and bool(meta.get("complete"))
          and bool(meta.get("names_done")))
    if ok:
        _ready.add(key)
    return ok


def language_codes(dump: Path) -> dict[str, str]:
    """Language item id → Wikimedia code, from a ready pack; a pack not
    ready DEFERS the document (a text or title written without the names
    would be wrong, not missing)."""
    key = str(pack_dir(dump))
    with _files_lock:
        got = _codes_cache.get(key)
    if got is not None:
        return got
    if not ready(dump):
        from app.format.chunking import PlatformMissing
        if read_meta(dump) is None:
            raise _missing(dump, f"the wikidata pack of {Path(dump).name} is not there")
        raise PlatformMissing(f"the wikidata pack of {Path(dump).name} is not ready for parser 2 "
                              f"(version {(read_meta(dump) or {}).get('pack_version')}, names not done): the "
                              f"next scan finishes it, and this document is parsed then")
    con = sqlite3.connect(labels_uri(dump) + "?mode=ro", uri=True)
    try:
        got = dict(con.execute("SELECT id, code FROM language").fetchall())
    finally:
        con.close()
    with _files_lock:
        _codes_cache[key] = got
    return got


# ---- the families, read ----------------------------------------------------------------------

def creation_map(dump: Path) -> bytes:
    """The bytes of the family map this dump's own class tree gives under
    the CODE's family list and roots (families.py) — what a collection
    created, or a daughter continued, on this dump pins (its sha256 in the
    Codex, the bytes a SHARD member). The pack's own pass computed it with
    the list of its day; a family added to the code since gives another map,
    built here from the pack's class tree (a minute, no pass over the lines)
    and kept beside it, named by its hash. Refused, in plain words, until
    the class tree is done."""
    meta = read_meta(dump) or {}
    if not meta.get("subclass_done"):
        raise PackError(f"the family map of {Path(dump).name} is not built yet (pack version "
                        f"{meta.get('pack_version')}): the worker's next scan of the collection builds it "
                        f"from the pack's own lines — about an hour — and `create` reads it then")
    d = pack_dir(dump)
    sha = meta.get("families_map")
    if sha:
        raw = map_path(d, sha).read_bytes()
        if "sha256:" + hashlib.sha256(raw).hexdigest() != sha:
            raise PackError(f"{map_path(d, sha)} does not hash to {sha}, the pack's own record of it")
        if _code_rules(raw):
            return raw
    con = sqlite3.connect(labels_uri(dump) + "?mode=ro", uri=True)
    try:
        raw = _creation_map(dump, con, int(meta["max_item"]))
    finally:
        con.close()
    sha = "sha256:" + hashlib.sha256(raw).hexdigest()
    if not map_path(d, sha).is_file():
        tmp = map_path(d, sha).with_name(f".{map_path(d, sha).name}.{os.getpid()}.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, map_path(d, sha))
    return raw


def _code_rules(raw: bytes) -> bool:
    """A map written with the code's own family list, roots and fallback."""
    m = json.loads(raw)
    return (m.get("families") == list(families.FAMILIES)
            and m.get("roots") == {f: sorted(int(r) for r in rs) for f, rs in families.ROOTS.items()}
            and m.get("fallback", []) == sorted(families.FALLBACK))


_codes_views: dict[tuple[str, str], Any] = {}


def family_codes(dump: Path, sha: str):
    """Every entity's family code under the map `sha`, one byte an entity in
    dump order (a read-only memory map), or None while the pack has not
    computed them for that map."""
    d = pack_dir(dump)
    key = (str(d), sha)
    with _files_lock:
        got = _codes_views.get(key)
    if got is not None:
        return got
    meta = read_meta(dump) or {}
    if not (meta.get("families_codes") or {}).get(sha):
        return None
    import mmap
    with open(codes_path(d, sha), "rb") as f:
        view = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) if os.fstat(f.fileno()).st_size else b""
    with _files_lock:
        _codes_views[key] = view
    return view


#: (the dump as the locator names it, the map) -> its codes, once found. The
#: bytes are a pure function of the dump and the map wherever the pack sits,
#: and a memory map stays readable when a carried pack's old copy goes; so
#: where the pack is (`pack_dir`: a realpath through the /data links and two
#: stats) is asked once, not once a document. Asked once a document, it was
#: the whole cost of the records build's plan: one core, ~11,700
#: documents/s, 1 h 48 min for 75.9 M (München's py-spy, 2026-10-30).
_codes_by_dump: dict[tuple[str, str], Any] = {}


def family_code_at(dump: Path, sha: str, index: int) -> int | None:
    """Entity `index`'s family code under the map `sha`; None while not computed."""
    key = (str(dump), sha)
    view = _codes_by_dump.get(key)
    if view is None:
        view = family_codes(dump, sha)
        if view is None:                # not computed yet: asked again next time
            return None
        _codes_by_dump[key] = view
    if not 0 <= index < len(view):
        return None
    code = view[index]
    return code or None


def ensure_codes(dump: Path, raw_map: bytes, *, log: Callable[[str], None] | None = None,
                 stop: Callable[[], bool] | None = None, workers: int | None = None) -> bool:
    """The family codes of this dump's entities under a PINNED map — the
    collection's, which for a later dump is not the dump's own: a pass over
    the pack's lines, resumable at a chunk, the classes newer than the map
    walked over this dump's links. Needs the pack's class tree (version 3).
    True when the codes are there."""
    say = log or (lambda m: None)
    fmap = families.load_map(raw_map)
    d = pack_dir(dump)
    meta = read_meta(dump) or {}
    if (meta.get("families_codes") or {}).get(fmap.sha256):
        return True
    if not meta.get("subclass_done"):
        raise NotYet(f"the pack of {Path(dump).name} has no class tree yet (version {meta.get('pack_version')}): "
                        f"the worker's next scan builds it")
    if meta.get("families_map") == fmap.sha256 and not meta.get("families_done"):
        # the pack's OWN pass computes these codes (`_finish`, in the
        # worker's scan): a second pass beside it would race it for the
        # meta, so this one waits for it instead
        raise NotYet(f"the family codes of {Path(dump).name} under its own map are being computed by the "
                        f"pack's pass (the worker's scan of the collection): the build runs once it is done")
    n = processes() if workers is None else max(1, int(workers))
    with derived.writing(d / WRITER, f"the family codes of {Path(dump).name}"):
        meta = read_meta(dump) or {}          # again, under the lock: a writer may have just finished
        if (meta.get("families_codes") or {}).get(fmap.sha256):
            return True
        carry_labels(dump, log=say)
        _labels_or_refuse(dump, meta)
        con = sqlite3.connect(labels_path(dump), isolation_level=None)
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute(_FAMILY_CHUNK_SCHEMA)
            return _codes_pass(dump, d, meta, con, fmap, say=say, stop=stop, workers=n)
        finally:
            con.close()


class _Slice:
    """One slice handed to the pool. Its answer's callback sets the holds,
    then `ready`; the writer drops `future` once the slice is in its chunk's
    file, and the answer goes with it (a done future keeps its result)."""
    __slots__ = ("future", "ready", "table_held", "rows_held")

    def __init__(self, future: Future) -> None:
        self.future: Future | None = future
        self.ready = threading.Event()
        self.table_held: Callable[[], None] = _nothing
        self.rows_held: Callable[[], None] = _nothing

    def let_go(self) -> None:
        """Its answer and its holds given back (each hold once)."""
        self.future = None
        self.table_held()
        self.rows_held()


class _Writing:
    """One chunk's file, written by the pass's writer thread
    (`_ChunkStream`): its slices come through `inbox` in order, `_END`
    closing it."""
    __slots__ = ("chunk_no", "inbox", "slices", "future", "closed", "final")

    def __init__(self, chunk_no: int) -> None:
        self.chunk_no = chunk_no
        self.inbox: queue.SimpleQueue = queue.SimpleQueue()
        self.slices: list[_Slice] = []
        self.future: Future | None = None
        self.closed = self.final = False


_END = object()


class _Ended(Exception):
    """The pass ended under a chunk's writer: that file is abandoned."""


def _give_back_heap(say: Callable[[str], None], what: str) -> None:
    """After a chunk's commit, the main process's freed heap goes back to the
    system (`parallel.give_back_heap`; 2026-12-07, main at 10.9 GB with the
    open chunk held and its freed heap kept): said when it gave back at least
    TRIM_SAY_BYTES, so what it frees is read off the log, not assumed."""
    got = parallel.give_back_heap()
    if got is not None and got[0] - got[1] >= parallel.TRIM_SAY_BYTES:
        before, after, ms = got
        say(f"[wikidata] pack: {what}: the committed chunk's freed heap given back, anon "
            f"{before >> 20} -> {after >> 20} MiB ({ms:.0f} ms)")


def _tmp_path(d: Path, chunk_no: int, token: str) -> Path:
    """A parallel pass's own tmp name: a child left running by a timed-out
    pass can never write into a later pass's file."""
    return chunk_path(d, chunk_no).with_name(f"{chunk_no:05d}.parquet.{token}.tmp")


def _build_parallel(dump: Path, d: Path, meta: dict[str, Any], con: sqlite3.Connection, *,
                    languages: tuple[str, ...], say: Callable[[str], None],
                    stop: Callable[[], bool] | None, chunk: int, workers: int, t0: float) -> dict[str, Any]:
    """`build`'s pass on `workers` processes (module docstring): the same
    files, labels and meta as the serial pass, committed in chunk order.

    STREAMED (2026-12-07, the operator's "Do it"): an answered slice goes into
    its chunk's file as soon as the slices before it have — one writer
    thread, one `_ChunkStream` per chunk, the file `_write_slices` wrote from
    the whole chunk, byte for byte — and is let go. Until then the main
    process held a chunk's answers until the chunk was complete and written:
    4.6 GiB at 19 M, whose room refused the pass's next child. What it keeps
    of a chunk until its commit is the label and language rows."""
    global _parallel_failed
    from concurrent.futures.process import BrokenProcessPool

    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures

    done = int(meta["chunks"])
    skip = done * chunk
    sub = max(1, min(SUB, chunk))
    #: slices handed out and not yet in their chunk's file: bounded, so the
    #: parent holds at most this many slices' lines or answers (~SUB entities
    #: each); a writer behind makes the reader wait (`keep_up`)
    max_slices = workers + 2
    state = {"next": done, "pruned": int(meta["pruned"])}
    streams: deque[_Writing] = deque()    # the chunks being written, in order; the last may be open
    flow = threading.Condition()
    counts = {"out": 0, "in": 0}          # slices handed out / written into their chunk's file
    ending = threading.Event()            # set under `flow`: no answer is held after it
    token = f"{os.getpid()}-{time.monotonic_ns()}"
    for stale in d.glob("*.parquet.*.tmp"):          # an earlier parallel pass's, never committed
        stale.unlink(missing_ok=True)
    ex = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                             initializer=parallel.child_start, initargs=(_child_nice,))
    writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wikidata-pack-writer")
    hung = False

    # THE NODE PROFILE'S CORES (app/store/cpu_limit.py, operator 2026-10-27): at
    # most that many slices computing, looked up (cached) before each slice
    # is handed to the pool; the children are kept. 0 pauses at that
    # boundary: the slices computing finish, every chunk they complete is
    # written and committed, the open chunk's answers go to its file, and a
    # bounded wait honours `stop` (then the pass ends as a stop does,
    # resumable)
    watch = cpu_limit.Watch(lambda m: say(f"[wikidata] pack: {dump.name}: {m}"))

    def computing() -> list[Future]:
        out = []
        for s in streams:
            for rec in s.slices:
                f = rec.future
                if f is not None and not f.done():
                    out.append(f)
        return out

    def admit() -> bool:
        """Room for one more slice under the profile; False when stopped during a pause."""
        while True:
            lim = watch.limit()
            if lim.cores == 0:
                running = computing()
                if running:
                    done_, _ = wait_futures(running, timeout=CHUNK_TIMEOUT_S)
                    if not done_:
                        raise TimeoutError(f"no slice answered for {CHUNK_TIMEOUT_S:.0f} s")
                    continue
                if not commit_closed():        # every complete chunk written and committed
                    return False
                if not cpu_limit.wait_while_paused(stop, watch):
                    return False
                continue
            running = computing()
            if len(running) < cpu_limit.cap(workers, lim):
                # and the child's memory (`_room`): with slices computing,
                # one of them answering gives room back
                give = _room(bool(running), stop, say, dump.name)
                if give is not None:
                    room.append(give)
                    return True
                if not running:
                    # stopped, or no room in ROOM_WAIT_MAX_S, with nothing
                    # computing: every complete chunk is written and
                    # committed first, as at a pause; resumable at its chunk
                    commit_closed()
                    return False
            done_, _ = wait_futures(running, timeout=CHUNK_TIMEOUT_S, return_when=FIRST_COMPLETED)
            if not done_:
                raise TimeoutError(f"no slice answered for {CHUNK_TIMEOUT_S:.0f} s")

    #: the room `admit` took, handed to the slice submitted next
    room: list[Callable[[], None]] = []

    # WHAT THIS PROCESS HOLDS OF THE PASS IS COUNTED (2026-12-03, the sixth
    # worker kill: the main process held a chunk's slices, 2.2 GB of Arrow,
    # and 40 M Python objects, outside every reservation). A slice's lines
    # are counted from its submission to its child's answer; its table from
    # that answer until it is in its chunk's file; its label and language
    # rows until its chunk's commit (`parallel.hold`: resident already,
    # nothing to refuse — the budget and the next admissions see them). The
    # child's own room (`_room`) is given back at the answer, as before.
    def answered(f: Future, rec: _Slice, give: Callable[[], None], lines_held: Callable[[], None]) -> None:
        try:
            if not f.cancelled() and f.exception() is None:
                _pruned, labels, codes, table = f.result()
                with flow:
                    if not ending.is_set():
                        rec.table_held = parallel.hold(int(table.nbytes), "the wikidata pack's answered slice")
                        rec.rows_held = parallel.hold(_rows_bytes(labels, codes), "the wikidata pack's label rows")
        finally:
            give()
            lines_held()
            rec.ready.set()

    def writing_of(chunk_no: int) -> _Writing:
        if streams and streams[-1].chunk_no == chunk_no:
            return streams[-1]
        s = _Writing(chunk_no)
        s.future = writer.submit(stream, s)
        streams.append(s)
        return s

    def submit(lines: list[bytes], line_start: int, chunk_no: int) -> None:
        give = room.pop()
        lines_held = parallel.hold(_lines_bytes(lines), "the wikidata pack's lines sent to a child")
        try:
            fut = ex.submit(_rows_job, lines, line_start, languages)
        except BaseException:
            give()
            lines_held()
            raise
        rec = _Slice(fut)
        s = writing_of(chunk_no)
        s.slices.append(rec)
        with flow:
            counts["out"] += 1
        s.inbox.put(rec)
        fut.add_done_callback(lambda f: answered(f, rec, give, lines_held))

    def close_open(final: bool = False) -> None:
        s = streams[-1]
        s.closed, s.final = True, final
        s.inbox.put(_END)

    # THE WRITER THREAD: one chunk's file after the other, each slice as
    # soon as it has answered and the slices before it are in the file.
    # Every wait is bounded (CHUNK_TIMEOUT_S for an answer) and ends with
    # the pass (`ending`).
    def next_of(s: _Writing) -> Any:
        while True:
            try:
                item = s.inbox.get(timeout=1.0)
            except queue.Empty:
                if ending.is_set():
                    raise _Ended() from None
                continue
            if ending.is_set():
                raise _Ended()
            return item

    def answer_of(rec: _Slice) -> tuple[int, list, list, pa.Table]:
        until = time.monotonic() + CHUNK_TIMEOUT_S
        while not rec.ready.wait(1.0):
            if ending.is_set():
                raise _Ended()
            if time.monotonic() >= until:
                raise TimeoutError(f"no slice answered for {CHUNK_TIMEOUT_S:.0f} s")
        f = rec.future
        if f is None or ending.is_set():
            raise _Ended()
        return f.result()                  # the slice's own error, raised here

    def stream(s: _Writing) -> tuple[int, list, list]:
        out = _ChunkStream(_tmp_path(d, s.chunk_no, token))
        pruned_n, labels, codes = 0, [], []
        try:
            while True:
                rec = next_of(s)
                if rec is _END:
                    break
                p, lab, cod, table = answer_of(rec)
                out.add(table)
                del table
                rec.future = None          # its answer goes with its future
                rec.table_held()
                pruned_n += p
                labels.extend(lab)
                codes.extend(cod)
                with flow:
                    counts["in"] += 1
                    flow.notify_all()
            out.close()
        except BaseException:
            out.abandon()
            raise
        return pruned_n, labels, codes

    def failed() -> _Writing | None:
        """The oldest chunk whose writer failed, if any."""
        return next((s for s in streams if s.future.done() and s.future.exception() is not None), None)

    def raise_failed() -> None:
        """A chunk's writer that failed: its error, raised in this thread —
        AFTER the chunks before it, written whole, are committed. One writer
        thread writes the chunks in order, so when one fails the ones before
        it are closed and done; raising first left a complete chunk to the
        `finally` that deletes uncommitted files (2026-12-07: the deploy's
        tests, `assert [] == ['00000.parquet']`, as the timing fell)."""
        bad = failed()
        if bad is None:
            return
        while streams and streams[0] is not bad and streams[0].closed and streams[0].future.done():
            commit_head()
        bad.future.result()

    def keep_up() -> None:
        """At most `max_slices` slices out of their chunk's file: the reader
        waits for the writer (bounded; a failed writer raises here, outside
        `flow`: its chunks before it are committed first)."""
        until = time.monotonic() + CHUNK_TIMEOUT_S
        while True:
            with flow:
                if counts["out"] - counts["in"] < max_slices:
                    return
                if failed() is None:
                    if time.monotonic() >= until:
                        raise TimeoutError(f"no slice written for {CHUNK_TIMEOUT_S:.0f} s")
                    flow.wait(0.5)
                    continue
            raise_failed()

    def write_meta() -> None:
        _write_meta(d, meta)

    def commit_head() -> None:
        """The oldest chunk, its file closed: labels, rename, meta — in order."""
        s = streams[0]
        pruned, labels, codes = s.future.result(timeout=CHUNK_TIMEOUT_S)
        con.execute("BEGIN IMMEDIATE")
        con.executemany("INSERT OR REPLACE INTO label (id, lang, label) VALUES (?, ?, ?)", labels)
        con.executemany("INSERT OR REPLACE INTO language (id, code) VALUES (?, ?)", codes)
        con.execute("COMMIT")
        os.replace(_tmp_path(d, s.chunk_no, token), chunk_path(d, s.chunk_no))
        streams.popleft()
        for rec in s.slices:                # the chunk is on disk: its rows are given back
            rec.let_go()
        s.slices.clear()
        s.future = None
        del labels, codes
        state["pruned"] += pruned
        state["next"] = s.chunk_no + 1
        if s.final:
            meta.update(chunks=state["next"], pruned=state["pruned"], complete=True)
        else:
            meta.update(chunks=state["next"], entities=state["next"] * chunk, pruned=state["pruned"],
                        complete=False)
        write_meta()
        _give_back_heap(say, dump.name)
        if not s.final:
            say(Position(f"[wikidata] pack: {dump.name}: {state['next'] * chunk} entities, "
                         f"{state['next']} chunk file(s), {time.monotonic() - t0:.0f} s"))
            if stop is not None and stop():          # as the serial pass: after each chunk
                state["stopped"] = True

    def commit_ready() -> bool:
        """The oldest chunks whose files are closed, committed, without
        waiting. False once `stop` asked after a commit."""
        raise_failed()
        while streams and streams[0].closed and streams[0].future.done():
            commit_head()
            if state.get("stopped"):
                return False
        return True

    def commit_closed() -> bool:
        """Every complete chunk written and committed (the open one stays
        open). False once `stop` asked after a commit."""
        while streams and streams[0].closed:
            commit_head()
            if state.get("stopped"):
                return False
        return True

    try:
        result = dump_mod.ReadResult()
        lines: list[bytes] = []
        line_start = skip                  # the index of `lines[0]`
        in_chunk = 0                       # lines of the open chunk submitted or held
        chunk_no = done
        point = _seek_point(dump, skip, workers, say, stop)
        if point is STOPPED:
            return meta
        with _positioned(dump, d, point, chunk, workers, say, lambda: _decompressed(dump, workers)) as (stream_, at):
            for _index, raw in dump_mod.iter_lines(stream_, result=result, start_index=at, skip=skip - at,
                                                   stop=stop, inside=at > 0):
                lines.append(raw)
                in_chunk += 1
                if len(lines) < sub and in_chunk < chunk:
                    continue
                keep_up()
                if not admit():
                    return meta
                submit(lines, line_start, chunk_no)
                line_start += len(lines)
                lines = []
                if in_chunk >= chunk:
                    close_open()
                    in_chunk = 0
                    chunk_no += 1
                if not commit_ready():
                    return meta
        if result.stopped:                 # asked during the resume's skip: nothing was submitted
            return meta
        if not commit_closed():
            return meta
        if not result.complete:
            if lines or streams:
                say(f"[wikidata] pack: {dump.name}: the stream ended {result.truncated_at or 'unexpectedly'}: "
                    f"{in_chunk} entities of an incomplete chunk not written")
            raise PackError(f"{dump.name}: the dump ended before its closing bracket (truncated download?)")
        meta["entities"] = line_start + len(lines)
        if lines:
            keep_up()
            if not admit():
                return meta
            submit(lines, line_start, chunk_no)
        if streams:
            close_open(final=True)
            if not commit_closed():
                return meta
        else:
            meta.update(pruned=state["pruned"], complete=True)
            write_meta()
        say(f"[wikidata] pack: {dump.name}: complete — {meta['entities']} entities, {meta['pruned']} pruned, "
            f"{meta['chunks']} chunk file(s), {time.monotonic() - t0:.0f} s, {workers} processes")
        return meta
    except (BrokenProcessPool, TimeoutError) as e:
        _parallel_failed = True
        hung = isinstance(e, TimeoutError)
        say(f"[wikidata] pack: {dump.name}: the pool failed ({type(e).__name__}: {e}); stopped after "
            f"{meta['chunks']} chunk(s), resumable; the next pass of this process is serial")
        return meta
    finally:
        with flow:
            ending.set()
        for s in streams:
            s.inbox.put(_END)              # a writer waiting for its next slice wakes, and ends
        # the running children finish (one slice, bounded) unless one hung,
        # which is terminated (`parallel.discard`): a pool left to finish
        # would be joined by the interpreter's exit for as long as it is stuck
        if hung:
            parallel.discard(ex)
        else:
            ex.shutdown(wait=True, cancel_futures=True)
        writer.shutdown(wait=True)
        for s in streams:                  # a pass that ends drops what it held, and its uncommitted files
            for rec in s.slices:
                rec.let_go()
            _tmp_path(d, s.chunk_no, token).unlink(missing_ok=True)
        streams.clear()


# ---- reading ---------------------------------------------------------------------------------

_files_lock = threading.Lock()
#: (file key, row group) -> {index: line}, budgeted in bytes (app/engines/backend.py)
#: the line bytes kept per process, WHATEVER THE FILES' GROUPING. Counted in
#: groups (128, #88) the cache held 16 times more of a pack still written by
#: 1,000 than of one regrouped by 64: records-build children of 5.7 GB
#: against ~0.65 GB before, and an OOM at 32 g with 12 and with 6 of them
#: (München, 2026-10-30). 256 MiB is about the 8 groups of 1,000 kept
#: before #88; the most recent group is always kept. The budget is the
#: process's ONE read budget (config.READ_CACHE_BYTES), shared with every
#: other reader (app/engines/backend.py `READ_CACHE`, 2026-11-07).
_groups = read_cache("wikidata pack")


def chunk_files(dump: Path) -> list[Path]:
    d = pack_dir(dump)
    meta = read_meta(dump) or {}
    return [chunk_path(d, i) for i in range(int(meta.get("chunks") or 0))]


def native_ids(path: Path, table: pa.Table | None = None):
    """A chunk file's native ids as int64 (the column is a string)."""
    import pyarrow.compute as pc
    col = (table if table is not None else pq.read_table(path, columns=["native_id"])).column("native_id")
    return pc.cast(col, pa.int64()).to_numpy()


def index_columns(path: Path) -> pa.Table:
    """A chunk file's index columns — everything but the lines."""
    return pq.read_table(path, columns=["index", "id", "kind", "native_id", "modified", "lastrevid", "pruned"])


#: (path, mtime_ns, size) -> (the open file, its row groups' first rows):
#: a chunk file's own layout, so a pack regrouped file by file reads right
#: while the regrouping runs; the open file is kept (opening it per line was
#: ~1 % of a records-build child)
_layouts: "OrderedDict[tuple, tuple[Any, list[int], Any]]" = OrderedDict()
_MAX_LAYOUTS = 8


def _layout(path: Path) -> tuple[tuple, Any, list[int], Any]:
    """`(key, the open file, its groups' first rows, the lock its reads take)`
    — one reader object is not read by two threads at once."""
    st = rechecked(("wikidata chunk stat", str(path)), path.stat)
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _files_lock:
        got = _layouts.get(key)
        if got is not None:
            _layouts.move_to_end(key)
            return (key, *got)
    pf = pq.ParquetFile(path)
    starts, at = [], 0
    for i in range(pf.metadata.num_row_groups):
        starts.append(at)
        at += pf.metadata.row_group(i).num_rows
    entry = (pf, starts, threading.Lock())
    with _files_lock:
        _layouts[key] = entry
        while len(_layouts) > _MAX_LAYOUTS:
            _layouts.popitem(last=False)
    return (key, *entry)


def line(dump: Path, index: int) -> bytes:
    """Entity `index`'s own line bytes, from its row group (cached)."""
    import bisect
    meta = read_meta(dump) or {}
    chunk = int(meta.get("chunk") or CHUNK)
    path = chunk_path(pack_dir(dump), index // chunk)
    fkey, pf, starts, reading = _layout(path)
    group = bisect.bisect_right(starts, index % chunk) - 1
    def load() -> tuple[dict, int]:
        if not 0 <= group < len(starts):
            raise PackError(f"{path.name}: no row group for entity {index}")
        with reading:
            t = pf.read_row_group(group, columns=["index", "line"])
        return dict(zip(t.column("index").to_pylist(), t.column("line").to_pylist())), t.column("line").nbytes
    # one read per group at a time (app/engines/backend.py `get_or_load`)
    got = _groups.get_or_load((fkey, group), load)
    try:
        return got[index]
    except KeyError:
        raise PackError(f"{path.name}: entity {index} not in row group {group}") from None


def _regroup_file(path: str, row_group: int) -> bool:
    """One chunk file rewritten with row groups of `row_group` rows — the same
    rows in the same order, replaced atomically (a reader holding the old
    file keeps reading it). False when it already is."""
    p = Path(path)
    src = pq.ParquetFile(p)
    md = src.metadata
    if all(md.row_group(i).num_rows <= row_group for i in range(md.num_row_groups)):
        return False
    tmp = p.with_name(p.name + ".regroup")
    # STREAMED, one source group at a time: the file read whole was 3.6+ GB
    # in a child, and a 12 g cap held two of them (München, 2026-10-30). The
    # rows a group leaves over open the next, so group g holds rows
    # g*row_group.. as `work_span` assumes.
    left = None
    with pq.ParquetWriter(tmp, src.schema_arrow, compression="zstd", compression_level=3) as w:
        for i in range(md.num_row_groups):
            t = src.read_row_group(i)
            if left is not None:
                t = pa.concat_tables([left, t])
            full = t.num_rows - t.num_rows % row_group
            if full:
                w.write_table(t.slice(0, full), row_group_size=row_group)
            left = t.slice(full) if full < t.num_rows else None
        if left is not None:
            w.write_table(left, row_group_size=row_group)
    os.replace(tmp, p)
    return True


def regroup(dump: Path, *, row_group: int = ROW_GROUP, workers: int = 1, log=print,
            stop: Callable[[], bool] | None = None) -> dict[str, int]:
    """Every chunk file of the dump's pack with row groups of `row_group`
    rows, file by file — resumable (a regrouped file is skipped), safe beside
    a running build (`line` reads each file's own layout). The pack's lines
    are byte for byte what they were; only their grouping changes."""
    # the pack's one writer: two regroups would write the same `.regroup`
    # file, and a build beside one would write the files it replaces
    try:
        with derived.writing(pack_dir(dump) / WRITER, f"the regroup of {Path(dump).name}"):
            return _regroup(dump, row_group=row_group, workers=workers, log=log, stop=stop)
    except derived.Busy as e:
        raise PackError(str(e)) from None


def _regroup(dump: Path, *, row_group: int, workers: int, log, stop) -> dict[str, int]:
    files = [str(f) for f in chunk_files(dump) if Path(f).is_file()]
    done = skipped = 0
    t0 = time.monotonic()
    tasks = [(f, row_group) for f in files]
    from app.engines import parallel
    keep = parallel.processes()
    try:
        config.PARSE_PROCESSES = max(1, int(workers))
        for (f, _), changed in zip(tasks, parallel.each_part(_regroup_file, tasks)):
            done += bool(changed)
            skipped += not changed
            if (done + skipped) % 20 == 0:
                log(f"[wikidata] regroup: {done + skipped}/{len(files)} file(s), {done} rewritten, "
                    f"{time.monotonic() - t0:.0f} s")
            if stop is not None and stop():
                break
    finally:
        config.PARSE_PROCESSES = keep
    log(f"[wikidata] regroup: {done} file(s) rewritten, {skipped} already grouped by {row_group}, "
        f"{time.monotonic() - t0:.0f} s")
    return {"files": len(files), "rewritten": done, "skipped": skipped}


class LabelTable:
    """`labels(id, lang)` over the pack's sqlite, one connection per thread,
    a bounded cache in front: the textifier asks for every referenced id.
    `lang` = `names.NAME` reads the `name` table — of a version-2 pack only:
    on a pack still being upgraded the lookup DEFERS the document (a text
    written without the names would be a wrong text, not a missing one)."""

    def __init__(self, dump: Path, cache: int = 200_000):
        self.dump = Path(dump)
        self.path = labels_path(dump)
        self._local = threading.local()
        self._cache: OrderedDict = OrderedDict()
        self._max = cache
        self._lock = threading.Lock()

    def _con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            if not self.path.is_file():
                raise _missing(self.dump, f"the label table of {self.dump.name} is not at {self.path}")
            uri = self.path.resolve().as_uri() + "?mode=ro"
            con = sqlite3.connect(uri, uri=True, check_same_thread=False)
            self._local.con = con
        return con

    def __call__(self, entity_id: str, lang: str) -> Optional[str]:
        key = (entity_id, lang)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        if lang == names.NAME:
            if not ready(self.dump):
                from app.format.chunking import PlatformMissing
                raise PlatformMissing(f"the wikidata pack of {self.dump.name} has no names yet (version "
                                      f"{(read_meta(self.dump) or {}).get('pack_version')}): the next scan "
                                      f"finishes it, and this document is parsed then")
            row = self._con().execute("SELECT label FROM name WHERE id=?", (entity_id,)).fetchone()
        else:
            row = self._con().execute("SELECT label FROM label WHERE id=? AND lang=?", key).fetchone()
        got = row[0] if row else None
        with self._lock:
            self._cache[key] = got
            while len(self._cache) > self._max:
                self._cache.popitem(last=False)
        return got


_tables: dict[str, LabelTable] = {}


def labels(dump: Path) -> LabelTable:
    key = str(pack_dir(dump))
    with _files_lock:
        t = _tables.get(key)
        if t is None:
            t = _tables[key] = LabelTable(dump)
    return t


def reset_caches() -> None:
    _metas.clear()
    _dirs.clear()
    forget_rechecked(lambda k: str(k[0]).startswith("wikidata "))
    with _files_lock:
        _groups.clear()
        _layouts.clear()
        _tables.clear()
        _codes_cache.clear()
        _ready.clear()
        _codes_views.clear()
