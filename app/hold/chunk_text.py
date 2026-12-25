"""SISTERS HOLD A CHUNK'S TEXT ONCE AND CUT A DOCUMENT ONCE (B2 and W2 of
docs/notes/sisters-share-the-work.md; operator, 2026-12-20, "le sorelle
condividono tutto il materiale che possono condividere, e se ci sono lavori
in corso da fare, questo viene fatto una sola volta"; the choice "3. A").

THE CHUNK KEY (`chunk_key`) says that two collections cut a record into the
same chunks under the same ids: the plugin (the chunk id's `source`), the
cleaning, and the layers whole as the text index reads them
(`text_index._layer_key`: chunker, version, params, rule, input, and an
`archive:` rule's coverage). Not the encoder, the space, the slices or the
update: those decide vectors and which documents are held, never a chunk's
text. Each document is still taken only where both rows name the SAME record
(`content_hash`, 09 §9.5: "the same hash means the same chunks").

SISTERS SHARE AN ORIGIN (`group_key`, 2026-12-21: München's dry run of the
migration named louvre-described met-described's writer — one plugin, one
cut, two corpora). The writer is elected among the collections of one chunk
key AND one origin (the Codex's `origin`, as the parse share and the text
index key it): no row of two corpora ever matches, but a reader's record
binds her writer (a rename, a forget, a carry or a refit of the writer
refuses while she depends on her), and a binding with nothing shared is a
false one. A record keeps the chunk key alone, as written.

THE WRITER, one per key on the node: the sister some reader already reads
from; else the sister whose text index her sisters read; else the first of
the group by name. Every member computes the same answer. A reader's choice
is STATIC: written once, in her `state/chunk-text.json`, before the first
NULL text is (app/engines/chunk_text.py), and never moved by the system
after — the text index's rule (app/hold/text_index.py).

W2, THE CUT ONCE (`take`): where her writer's table already holds a document
whole for her record (the writer's manifest marks it embedded with the same
`content_hash`, and every row of it carries that `source_hash` under the
ids her layer gives), the reader takes its chunks from there: no record
read, no parse, no chunking. Invariant 3 holds: the cut is a pure function of
the record and the layer, and both are the same. A pair layer is never taken
(its `fields` are not stored).

B2, THE TEXT ONCE: a chunk taken so is written with a NULL `text`
(`embeddings._rows_for`); everything else she embeds keeps its own. The read
of a NULL text is app/engines/chunk_text.py's `resolve`, for every reader of
the column. `migrate` rewrites a held reader's table without the texts her
writer holds; `restore` gives them back (the repair a forget of the writer
names). A rename, a forget, a carry that moves it or a refit of a writer
refuse while a reader depends on her (`depends`).

Standardized alternative, not adopted: content-addressed storage of texts
(a table keyed on the chunk text's hash, read by every space) would hold a
text once whatever cut it; it is a new table and a new read path for every
collection, where this join reuses the writer's own table and needs nothing
of collections that have no sister.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from app.engines import chunk_text as reads
from app.store import collection_files as cf, sister_queries
from app.engines.chunk_text import RECORD, TEXT_AT, record_at

#: how long a group stays cached (held files and records change rarely)
GROUP_TTL_S = 10.0
#: the migration's journal, under a reader's `state/`
JOURNAL = "chunk-text-migrate.json"
#: the compaction's bound on one commit: the source files of the fragments
#: rewritten at once (the peak extra of the rewrite is about this)
BATCH_BYTES = 4 << 30
#: rows a migration's read takes at once
SCAN_ROWS = 32_768
#: a migration's added column, renamed onto `text` once written
NEW_COLUMN = "text_b2"

quiet: Callable[[str], None] = lambda *_a, **_k: None   # noqa: E731


# ---- the key and the writer ------------------------------------------------

def chunk_key(collection) -> str | None:
    """BLAKE2b-128 over what decides a chunk's id and text, given the record;
    None without a Codex (nothing to share)."""
    from . import text_index
    codex = getattr(collection, "codex", None)
    if codex is None or getattr(codex, "space", None) is None:
        return None
    try:
        body = {"plugin": codex.plugin, "cleaning_version": codex.cleaning_version,
                "layers": [text_index._layer_key(layer, codex) for layer in codex.layers]}
    except Exception:   # noqa: BLE001 — a layer that cannot be read is never shared
        return None
    return text_index._digest(body)


def _origin(collection) -> Any:
    """Her corpus: the Codex's `origin`, as the text index reads it."""
    from . import text_index
    return text_index._plain(getattr(getattr(collection, "codex", None), "origin", None))


def group_key(collection) -> str | None:
    """The key of her sisters for the text once: the chunk key and the
    ORIGIN (the module's docstring); None where the chunk key is."""
    from . import text_index
    key = chunk_key(collection)
    if key is None:
        return None
    return text_index._digest({"chunk": key, "origin": _origin(collection)})


def _held(root: Path, name: str) -> bool:
    from . import text_index
    return text_index._held(root, name)


def _root_of(collection) -> Path | None:
    lance = getattr(collection, "lance_dir", None)
    if lance is None:
        return None
    return reads._whole_lance(collection).parent.parent


def record(root: Path, name: str) -> dict | None:
    return reads.read_record(record_at(root, name))


_readers_cache: dict[str, tuple[float, dict[str, list[str]]]] = {}
_lock = threading.Lock()


def invalidate() -> None:
    with _lock:
        _readers_cache.clear()
        _groups.clear()
    reads.invalidate()


def _all_readers(root: Path) -> dict[str, list[str]]:
    """writer -> the held collections whose record names her, by name."""
    root = Path(root)
    now = time.monotonic()
    with _lock:
        hit = _readers_cache.get(str(root))
        if hit is not None and now - hit[0] < GROUP_TTL_S:
            return {k: list(v) for k, v in hit[1].items()}
    out: dict[str, list[str]] = {}
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.name.startswith(".") or not d.is_dir():
            continue
        rec = record(root, d.name)
        if rec is not None and _held(root, d.name):
            out.setdefault(rec["writer"], []).append(d.name)
    with _lock:
        _readers_cache[str(root)] = (now, out)
    return {k: list(v) for k, v in out.items()}


def readers(root: Path, name: str) -> list[str]:
    """The held collections that read their chunk texts from `name`'s table."""
    return _all_readers(root).get(name, [])


def write_record(root: Path, name: str, writer: str, key: str | None) -> None:
    """Her static record, synced (the file, then its directory): written
    before the first NULL text, so a NULL is never without its writer."""
    from . import text_index
    from app.store import vector_place
    # the places she reads, from the collections root: what says, from the
    # disk alone, that she reads inside her writer's folder
    # (`collection_files.pointing`, `change.pointed_from`)
    reads_at = [f"{writer}/{vector_place.TABLE_DIR}", f"{writer}/state/manifest.sqlite"]
    text_index._write_json(record_at(root, name), {"writer": writer, "key": key, "reads": reads_at},
                           durable=True)
    invalidate()


#: str(root) -> (when, {key: writer name})
_groups: dict[str, tuple[float, dict[str, str]]] = {}


def _held_collections(root: Path) -> list:
    from . import deposit
    out = []
    root = Path(root)
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.name.startswith(".") or not d.is_dir():
            continue
        try:
            if deposit.held_file(root, d.name).is_file():
                out.append(_load(root, d.name))
        except Exception:   # noqa: BLE001 — a file that does not load holds no group
            continue
    return out


#: how the held collections are listed (a test stands in its own)
LOAD_HELD: Callable[[Path], list] = _held_collections


def elect(root: Path, members: list[tuple[str, str | None]]) -> dict[str, str]:
    """{key: writer} for the held collections `(name, key)`: the same answer
    whoever asks. A group of one has no writer."""
    from . import text_index
    by_key: dict[str, list[str]] = {}
    for n, k in members:
        if k is not None:
            by_key.setdefault(k, []).append(n)
    taken = _all_readers(root)
    out: dict[str, str] = {}
    for k, names in by_key.items():
        names = sorted(names)
        if len(names) < 2:
            continue
        already = [n for n in names if taken.get(n)]
        indexes = [n for n in names if set(text_index.readers(root, n)) & set(names)]
        out[k] = (already or indexes or names)[0]
    return out


def writer_for(collection) -> str | None:
    """Her writer's name, or None: she writes her own texts (alone, the
    writer of her group, or a reader of nobody). Her record where she has
    one; otherwise the group's election."""
    root = _root_of(collection)
    if root is None:
        return None
    name = collection.name
    rec = record(root, name)
    if rec is not None:
        # her record's writer while it still cuts as she does: a refit of her
        # layers leaves her own texts hers (her older NULL rows still read
        # theirs, by id and record, app/engines/chunk_text.py)
        return rec["writer"] if _held(root, rec["writer"]) and rec.get("key") == chunk_key(collection) else None
    key = group_key(collection)
    if key is None or readers(root, name):
        return None
    now = time.monotonic()
    with _lock:
        hit = _groups.get(str(root))
    if hit is None or now - hit[0] >= GROUP_TTL_S:
        try:
            members = [(c.name, group_key(c)) for c in LOAD_HELD(root)]
        except Exception:   # noqa: BLE001 — a doubt: she writes her own
            return None
        hit = (now, elect(root, members))
        with _lock:
            _groups[str(root)] = hit
    w = hit[1].get(key)
    return None if w is None or w == name else w


# ---- W2: the cut taken from the writer --------------------------------------

def _writer_marks(root: Path, writer: str, uids: list[str]) -> dict[str, str]:
    """uid -> content_hash of the writer's documents embedded whole."""
    import sqlite3
    path = cf.at(root / writer, "state/manifest.sqlite")
    if not path.is_file() or not uids:
        return {}
    out: dict[str, str] = {}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        for i in range(0, len(uids), 500):
            part = uids[i:i + 500]
            marks = ",".join("?" for _ in part)
            for uid, ch in con.execute(
                    sister_queries.EMBEDDED_HASHES.format(marks=marks), part):
                out[uid] = ch
    finally:
        con.close()
    return out


def _her_tables_keep_sources(collection) -> bool:
    """Every table of hers that exists has `source_hash` (a NULL text is
    only ever written where the row says which record it is of)."""
    from app.engines import embeddings
    from app.store import vector_parts
    views = vector_parts.views(collection) if vector_parts.is_split(collection) else [collection]
    for v in views:
        tbl = embeddings._committed_table(embeddings._conn(v))
        if tbl is not None and embeddings.SOURCE_COLUMN not in tbl.schema.names:
            return False
    return True


def take(collection, rows: Iterable) -> dict[str, list[dict]]:
    """uid -> the document's chunks, taken from her writer's table, for each
    of `rows` her writer holds whole for the same record (the module's W2).
    {} for every doubt: she cuts it herself, as before."""
    try:
        return _take(collection, list(rows))
    except Exception:   # noqa: BLE001 — a doubt cuts as before
        return {}


def _take(collection, rows: list) -> dict[str, list[dict]]:
    from app.engines import embeddings
    from app.format import chunking, layers as layers_mod
    if not rows or layers_mod.has_pair_layer(collection):
        return {}
    w = writer_for(collection)
    if w is None:
        return {}
    root = _root_of(collection)
    want = {r["uid"]: r for r in rows if r["content_hash"]}
    marks = _writer_marks(root, w, sorted(want))
    want = {u: r for u, r in want.items() if marks.get(u) == r["content_hash"]}
    if not want or not _her_tables_keep_sources(collection):
        return {}
    if record(root, collection.name) is None:
        write_record(root, collection.name, w, chunk_key(collection))
    writer = reads.writer_of(collection)
    if writer is None:
        return {}
    by_book: dict[int, list[dict]] = {}
    for r in reads.writer_rows(writer, [int(r["native_id"]) for r in want.values()],
                               ("id", "book_id", "seq", "chapter", "text")):
        by_book.setdefault(int(r["book_id"]), []).append(r)
    out: dict[str, list[dict]] = {}
    for uid, row in want.items():
        nid = int(row["native_id"])
        got = sorted(by_book.get(nid, ()), key=lambda r: int(r["seq"]))
        src = embeddings.source_bytes(row["content_hash"])
        version = layers_mod.layer_of(collection, nid, row).version
        if not got or src is None or [int(r["seq"]) for r in got] != list(range(len(got))):
            continue
        if any(r.get(embeddings.SOURCE_COLUMN) != src or r.get("text") is None
               or r["id"] != f"{uid}:{r['seq']}:{version}" for r in got):
            continue
        out[uid] = [{"id": r["id"], "book_id": nid, "seq": int(r["seq"]), "chapter": r["chapter"] or "",
                     "text": r["text"], "tokens": chunking._est_tokens(r["text"]),
                     "source": row["content_hash"], TEXT_AT: w} for r in got]
    return out


# ---- the last resort of a shown text: the record cut again ------------------

def recut(collection, by_book: dict[int, dict[str, Any]]) -> dict[str, tuple[str, Any]]:
    """chunk id -> (text, its record's source bytes) for the chunks of
    `by_book`'s documents, cut again from her own records (the embed stage's
    own read, `record_source.title_sections_and_source`, and
    `layers.chunks_for_document`: invariant 3's pure function)."""
    import sqlite3
    from app.engines import embeddings
    from app.format import layers as layers_mod
    from app.store import vector_parts
    from . import record_source
    path = Path(collection.manifest_path)
    if not path.is_file() or not by_book:
        return {}
    source = vector_parts._source_id(collection)
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        keys = [f"{source}:{b}" for b in by_book]
        rows = []
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            rows += con.execute(sister_queries.ROWS_BY_UIDS.format(marks=",".join("?" * len(part))),
                                part).fetchall()
    finally:
        con.close()
    plugin = collection.plugin_instance()
    pair = layers_mod.has_pair_layer(collection)
    out: dict[str, tuple[str, Any]] = {}
    for row in rows:
        try:
            title, sections, src = record_source.title_sections_and_source(collection, row, plugin, pair=pair)
            for c in layers_mod.chunks_for_document(collection, row, sections, title=title):
                out[c["id"]] = (c["text"], embeddings.source_bytes(src))
        except Exception:   # noqa: BLE001 — a record that cannot be read resolves nothing
            continue
    return out



def install() -> None:
    """The record cut again, as the engines' last resort for a SHOWN text
    (app/engines/chunk_text.py `RECUT`): a process that shows hits calls it."""
    reads.RECUT = recut


install()


# ---- what depends on a writer ----------------------------------------------

def depends(root: Path, name: str, verb: str) -> str | None:
    """Why `verb` (rename, forget, carry, refit) of `name` is refused while a
    sister reads her chunk texts from its table, or None."""
    invalidate()
    rs = readers(root, name)
    if not rs:
        return None
    them = ", ".join(rs)
    return (f"{verb} {name}: {them} read{'s' if len(rs) == 1 else ''} its chunk texts from {name}'s vector "
            f"table (state/{RECORD}; app/hold/chunk_text.py): first give each its texts back "
            f"(`chunk_text.restore`, " + "; ".join(f"`{r}`" for r in rs) + "); nothing was changed")


def lost(root: Path, name: str) -> str | None:
    """What `name` reads of a sister's chunk texts that is not where it
    reads it (`hold.change.broken`'s `chunk-text`), or None: her record names
    a writer whose vector table is not there, or her table says it holds
    NULL texts (`reads.MARK`) and no record names whose. Bounded: a stat
    and, without a record, one read of each table's manifest."""
    from app.engines import spaces
    from app.store import vector_place
    root = Path(root)
    rec = reads.read_record(record_at(root, name))
    if rec is not None:
        w = rec["writer"]
        table = vector_place.table_dir(root, w)
        if not (root / w).is_dir() or not table.exists():
            return (f"{name} reads its chunk texts from {w}'s vector table (state/{RECORD}), and "
                    f"{table} is not there")
        return None
    lance = cf.at(root / name, "lance")
    if lance.is_dir() and any(reads.marked(d) for d in spaces._table_dirs(lance)):
        return (f"{name}'s vector table holds chunk texts read at a sister's (NULL, 09 §9.6) and no "
                f"state/{RECORD} says whose")
    return None


def carry_record(root: Path, from_name: str, to_name: str) -> bool:
    """A carry that moves or copies a reader's vector table carries her
    record with it: the NULL texts in it are read where hers were."""
    rec = record(root, from_name)
    if rec is None or rec["writer"] == to_name:
        return False
    write_record(root, to_name, rec["writer"], rec.get("key"))
    return True


# ---- the migration of a held reader (the node stopped) -----------------------

def _journal(root: Path, name: str) -> Path:
    return cf.at(Path(root) / name, "state/chunk-text-migrate.json")


def _load(root: Path, name: str):
    """The collection as the node runs it (its held file) under the node's
    own root; elsewhere its local side as every `hold` verb builds it
    (`records.local_collection`) — `deposit.held_file`'s one rule."""
    from app.engines import collections as collections_mod
    from . import collection as col, deposit, records as rec
    held = deposit.held_file(root, name)
    if held != Path(root) / f"{name}.toml":       # the node's own root: its CONFIG_DIR
        return collections_mod._load_one(held)
    return rec.local_collection(root, name, col.read(root, name, exact=True))


#: how one collection is loaded for the migration (a test stands in its own)
LOAD: Callable[[Path, str], Any] = _load


def _dataset(view):
    import lance
    from app.engines import embeddings
    path = Path(view.lance_dir) / f"{embeddings.TABLE}.lance"
    return lance.dataset(str(path)) if path.exists() else None


def _views(collection) -> list:
    from app.store import vector_parts
    return vector_parts.views(collection) if vector_parts.is_split(collection) else [collection]


def _dropped_fields(ds) -> set[int]:
    """Field ids a fragment's files carry that the schema no longer has: the
    bytes of a dropped column, freed only when the fragment is rewritten."""
    live = set()

    def walk(fields):
        for f in fields:
            live.add(f.id())
            walk(f.children() if hasattr(f, "children") else [])
    walk(ds.lance_schema.fields())
    dead: set[int] = set()
    for frag in ds.get_fragments():
        for d in frag.data_files():
            dead |= {i for i in d.fields if i not in live}
    return dead


def _to_rewrite(ds) -> list:
    dead = _dropped_fields(ds)
    if not dead:
        return []
    return [f for f in ds.get_fragments() if any(set(d.fields) & dead for d in f.data_files())]


def _coverage(ds) -> dict[int, frozenset[str]]:
    """fragment id -> the index segments (their uuids) that cover it, as
    Lance's own `describe_indices` states them."""
    out: dict[int, set[str]] = {}
    for ix in ds.describe_indices():
        for seg in ix.segments:
            for fid in seg.fragment_ids or ():
                out.setdefault(int(fid), set()).add(str(seg.uuid))
    return {k: frozenset(v) for k, v in out.items()}


def _next_group(ds, todo: list, cap: int) -> list:
    """The next fragments to rewrite in ONE compaction: never fragments an
    index segment covers beside fragments it does not (the node, 2026-12-21
    23:04Z, eurlex5-nemo-1024: Lance refuses "a rewrite group that was a
    split of indexed and non-indexed data" — the fragments appended after
    the last index build are not covered). Lance's own planner splits its
    groups at the same boundaries; ours are of exactly the fragments that
    carry a dropped column. Within one coverage, at most `cap` bytes."""
    cover = _coverage(ds)
    classes: dict[frozenset[str], list] = {}
    for f in todo:
        classes.setdefault(cover.get(f.fragment_id, frozenset()), []).append(f)
    return _batches(next(iter(classes.values())), cap)[0]


def _frag_bytes(frag) -> int:
    return sum(int(d.file_size_bytes or 0) for d in frag.metadata.files)


def _batches(frags: list, cap: int) -> list[list]:
    out: list[list] = []
    cur: list = []
    size = 0
    for f in frags:
        b = _frag_bytes(f)
        if cur and size + b > cap:
            out.append(cur)
            cur, size = [], 0
        cur.append(f)
        size += b
    if cur:
        out.append(cur)
    return out


def _disk(path: Path) -> int:
    total = 0
    for dirpath, _d, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def _decide(view, writer, batch, *, nulled: Callable[[list], None] | None = None) -> list:
    """Each row's text after the migration: None where her writer holds the
    same chunk id with the same `source_hash` and the same text byte for
    byte; her own text otherwise. `nulled` is given (text hash, chunk id,
    book id) of each row whose text goes."""
    from app.engines import embeddings
    ids = batch.column("id").to_pylist()
    texts = batch.column("text").to_pylist()
    srcs = embeddings._sources_of(batch) if embeddings.SOURCE_COLUMN in batch.schema.names else [None] * len(ids)
    books = {int(b) for b in batch.column("book_id").to_pylist()}
    theirs = {r["id"]: (r.get("text"), r.get(embeddings.SOURCE_COLUMN))
              for r in reads.writer_rows(writer, books, ("id", "text"))}
    out = []
    for i, t, s in zip(ids, texts, srcs):
        w = theirs.get(i)
        out.append(None if (t is None or (s is not None and w is not None and w == (t, s))) else t)
    if nulled is not None:
        books_ = batch.column("book_id").to_pylist()
        nulled([(embeddings.chunk_text_hash(t), i, int(b))
                for i, t, n, b in zip(ids, texts, out, books_) if t is not None and n is None])
    return out


def _note_hashes(root: Path, name: str) -> Callable[[list], None]:
    """(text hash, chunk id, book id) of the rows a migration leaves NULL,
    into her manifest's `chunk_hashes` (06 §6.3): the text each vector was
    made for stays named once her writer moves on, so her next version of
    the record carries those vectors (`embeddings._null_text_hashes`). An
    entry of the same row first goes: one row, one text."""
    import sqlite3
    path = cf.at(Path(root) / name, "state/manifest.sqlite")

    def note(items: list) -> None:
        if not items or not path.is_file():
            return
        con = sqlite3.connect(path, timeout=60, isolation_level=None)
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("BEGIN IMMEDIATE")
            con.executemany("DELETE FROM chunk_hashes WHERE native_id=? AND chunk_id=?",
                            [(b, i) for _h, i, b in items])
            con.executemany("INSERT OR REPLACE INTO chunk_hashes(text_hash, chunk_id, native_id) "
                            "VALUES(?,?,?)", items)
            con.execute("COMMIT")
        finally:
            con.close()
    return note


def _eligibility(root: Path, name: str, collection) -> tuple[str | None, str | None]:
    """(her writer, why she keeps her own texts)."""
    from app.format import layers as layers_mod
    rec = record(root, name)
    w = rec["writer"] if rec is not None else writer_for(collection)
    if w is None:
        if readers(root, name):
            return None, "she is a writer: her table keeps its texts"
        return None, "no held sister cuts her chunks alike (her layers, cleaning or plugin differ): OWN"
    if not _held(root, w):
        return None, f"her writer {w} is not held"
    if layers_mod.has_pair_layer(collection):
        return None, "a pair layer: its chunks are kept by their record (OWN)"
    try:
        theirs = LOAD(root, w)
        if chunk_key(theirs) != chunk_key(collection):
            return None, f"{w}'s layers cut other chunks: OWN"
        if _origin(theirs) != _origin(collection):
            return None, f"{w} holds another origin: OWN"
    except Exception as e:   # noqa: BLE001
        return None, f"{w} does not load ({type(e).__name__}): nothing is decided"
    return w, None


def survey_table(view, writer) -> dict[str, Any]:
    """What a table's migration would free and cost, read only: its rows, the
    texts her writer holds (their bytes as Arrow holds them), the column's
    bytes on disk, and the peak extra (the kept texts written as a new
    column, then the largest batch of fragments rewritten at once)."""
    from app.engines import embeddings
    ds = _dataset(view)
    out: dict[str, Any] = {"table": str(view.lance_dir)}
    if ds is None:
        return {**out, "rows": 0}
    names = ds.schema.names
    out["rows"] = ds.count_rows()
    out["disk_bytes"] = _disk(Path(view.lance_dir) / f"{embeddings.TABLE}.lance")
    if "text" not in names:
        return {**out, "says": "no text column"}
    if embeddings.SOURCE_COLUMN not in names:
        return {**out, "says": "no source_hash column: `hold vectors source-hashes` first; nothing is dropped"}
    ids = {f.name(): f.id() for f in ds.lance_schema.fields()}
    disk = {s.id: s.bytes_on_disk for s in ds.stats.data_stats().fields}
    text_disk = int(disk.get(ids.get("text"), 0))
    drop = drop_bytes = kept_bytes = null_now = 0
    for batch in ds.to_batches(columns=["id", "book_id", "text", embeddings.SOURCE_COLUMN],
                               batch_size=SCAN_ROWS):
        new = _decide(view, writer, batch)
        for t, n in zip(batch.column("text").to_pylist(), new):
            if t is None:
                null_now += 1
            elif n is None:
                drop += 1
                drop_bytes += len(t.encode("utf-8"))
            else:
                kept_bytes += len(t.encode("utf-8"))
    total = drop_bytes + kept_bytes
    freed = int(text_disk * drop_bytes / total) if total else 0
    kept_disk = text_disk - freed
    largest = max((sum(_frag_bytes(f) for f in b) for b in _batches(ds.get_fragments(), BATCH_BYTES)),
                  default=0)
    left = _to_rewrite(ds)
    if left:
        # A MIGRATION CUT SHORT after its swap (the node, 2026-12-21): her texts are
        # dropped already, under the yes that run was given; what is left is the
        # rewrite of these fragments, which frees the dropped column's bytes. Said,
        # never counted in `freed_bytes` — a yes to this plan is not a yes to that one
        out["finishing_fragments"] = len(left)
        out["finishing_file_bytes"] = sum(_frag_bytes(f) for f in left)
    return {**out, "null_now": null_now, "drop_rows": drop, "drop_text_bytes": drop_bytes,
            "kept_text_bytes": kept_bytes, "text_disk_bytes": text_disk,
            "freed_bytes": freed if drop else 0, "peak_extra_bytes": (kept_disk + largest) if drop else 0}


def prepare(root: Path, name: str, c, *, dry_run: bool = True,
            log: Callable[[str], None] = quiet) -> dict[str, Any] | None:
    """The migration's first step: `hold vectors source-hashes` (app/hold/
    vector_sources.py, the same `survey` and `apply`) on her tables that have
    no `source_hash` column — without it no text of hers can be shown to be
    her writer's, and nothing would be dropped. None where every table has
    the column. The node stopped, as for the migration."""
    from app.engines import embeddings
    from app.store import db
    from . import lock as lock_mod, vector_sources
    lacking = [v for v in _views(c) if (ds := _dataset(v)) is not None
               and embeddings.SOURCE_COLUMN not in ds.schema.names]
    if not lacking:
        return None
    con = db.connect(c)
    try:
        if dry_run:
            return {"source_hashes": "would be added first (`hold vectors source-hashes`); the texts each "
                                     "frees are counted once they are", **vector_sources.survey(root, name, c, con)}
        log(f"[chunk-text] {name}: {len(lacking)} table(s) without source_hash: `hold vectors source-hashes` first")
        return vector_sources.apply(root, name, c, con, state_dir=lock_mod.state_dir(root, name), log=log)
    finally:
        con.close()


def migrate(root: Path, name: str, *, dry_run: bool = True, log: Callable[[str], None] = quiet,
            batch_bytes: int = BATCH_BYTES) -> dict[str, Any]:
    """B2's migration of one held READER, the node stopped: each of her
    tables rewritten without the texts her writer holds (`_decide`), with
    Lance's own operations — `add_columns` (a batch UDF writing the kept
    texts as a new column), `drop_columns` and `alter_columns` (the new column
    renamed onto `text`), then the fragments that still carry the dropped
    column's bytes rewritten by Lance's distributed compaction
    (`Compaction.plan` / `CompactionTask.execute` / `Compaction.commit`,
    which remaps the indexes) in batches of `batch_bytes`, each followed by
    `cleanup_old_versions`. Resumable at any cut: each step is read back from
    the table's schema and fragments, and the journal says what was done.

    `dry_run`: the report alone, per table: rows, texts dropped and their
    bytes, bytes freed on disk, the peak extra. Nothing is written.

    Its first step is `prepare` (`hold vectors source-hashes` where a table
    has no `source_hash`), so the saving is real on a table written before
    the column. The texts it leaves NULL have their hashes recorded in her
    `chunk_hashes` (`_note_hashes`)."""
    root = Path(root)
    invalidate()
    c = LOAD(root, name)
    w, why = _eligibility(root, name, c)
    out: dict[str, Any] = {"collection": name, "dry_run": dry_run}
    if w is None:
        return {**out, "own": why}
    out["writer"] = w
    prepared = prepare(root, name, c, dry_run=dry_run, log=log)
    if prepared is not None:
        out["prepare"] = prepared
    writer_c = None
    if record(root, name) is None:
        if dry_run:
            out["record"] = "would be written"
        else:
            write_record(root, name, w, chunk_key(c))
    writer_c = reads.writer_of(c) if not dry_run else _writer_stand_in(root, c, w)
    tables = []
    for view in _views(c):
        if dry_run:
            tables.append(survey_table(view, writer_c))
        else:
            tables.append(_migrate_table(root, name, view, writer_c, log=log, batch_bytes=batch_bytes))
            ds = _dataset(view)
            if ds is not None and "text" in ds.schema.names and ds.count_rows(filter="text IS NULL"):
                # the table says it holds texts read elsewhere (`reads.MARK`)
                reads.set_mark(view.lance_dir, True)
    out["tables"] = tables
    if dry_run:
        out["freed_bytes"] = sum(t.get("freed_bytes", 0) for t in tables)
        out["peak_extra_bytes"] = max((t.get("peak_extra_bytes", 0) for t in tables), default=0)
        # what cannot be counted yet: a table of hers, or of her writer's,
        # without `source_hash` matches nothing in this survey and would only
        # after `prepare` (sisters_migrate.prepare) — the size the operator
        # says yes to must be the size `apply` deletes (CLAUDE.md RULE 1)
        unsized = unsized_tables(root, name, c, w)
        if unsized:
            out["unsized"] = unsized
    else:
        _journal(root, name).unlink(missing_ok=True)
    return out


def lacking_sources(collection) -> list[str]:
    """Her vector tables (their folders) that hold rows and no `source_hash`
    column: no text of theirs can be shown to be a sister's."""
    from app.engines import embeddings
    return [str(v.lance_dir) for v in _views(collection)
            if (ds := _dataset(v)) is not None and embeddings.SOURCE_COLUMN not in ds.schema.names]


def unsized_tables(root: Path, name: str, c, writer: str) -> dict[str, list[str]]:
    """{collection: tables without `source_hash`} for her and her writer:
    what a dry run cannot size until `hold vectors source-hashes` ran on them."""
    out: dict[str, list[str]] = {}
    mine = lacking_sources(c)
    if mine:
        out[name] = mine
    try:
        theirs = lacking_sources(LOAD(Path(root), writer))
    except Exception:   # noqa: BLE001 — eligibility loaded her already; nothing to add
        theirs = []
    if theirs:
        out[writer] = theirs
    return out


def _writer_stand_in(root: Path, c, w: str):
    """Her writer read as `writer_of` reads it, before her record exists."""
    import dataclasses
    from app.store import vector_place
    return dataclasses.replace(c, name=w, lance_dir=vector_place.table_dir(root, w),
                               manifest_path=cf.at(root / w, "state/manifest.sqlite"),
                               fts_dir=cf.at(root / w, "index"), vector_part=None)


def _steps(root: Path, name: str) -> dict[str, str]:
    """table -> the step the journal last wrote for it."""
    try:
        got = json.loads(_journal(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dict(got.get("tables") or {})


def _note(root: Path, name: str, table: str, step: str) -> None:
    from . import text_index
    p = _journal(root, name)
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = {}
    got.setdefault("tables", {})[table] = step
    text_index._write_json(p, got, durable=True)


def _migrate_table(root: Path, name: str, view, writer, *, log, batch_bytes: int,
                   decide: Callable | None = None) -> dict[str, Any]:
    import lance
    import pyarrow as pa
    from app.engines import embeddings
    if decide is None:
        nulled = _note_hashes(root, name)
        decide = (lambda batch: _decide(view, writer, batch, nulled=nulled))
    ds = _dataset(view)
    where = str(view.lance_dir)
    if ds is None:
        return {"table": where, "rows": 0}
    before = _disk(Path(view.lance_dir) / f"{embeddings.TABLE}.lance")
    names = ds.schema.names
    if "text" in names and embeddings.SOURCE_COLUMN not in names:
        return {"table": where, "says": "no source_hash column: `hold vectors source-hashes` first; nothing dropped"}
    step = _steps(root, name).get(where)
    if NEW_COLUMN not in names and "text" in names and step in (None, "adding"):
        # 1. the kept texts, as a new column (Lance's add_columns: one new
        #    data file per fragment, the rest untouched)
        @lance.batch_udf(output_schema=pa.schema([pa.field(NEW_COLUMN, pa.string())]))
        def kept(batch):
            return pa.RecordBatch.from_arrays([pa.array(decide(batch), pa.string())], names=[NEW_COLUMN])
        _note(root, name, where, "adding")
        ds.add_columns(kept, read_columns=["id", "book_id", "text", embeddings.SOURCE_COLUMN],
                       batch_size=SCAN_ROWS)
        ds = _dataset(view)
        names = ds.schema.names
        log(f"[chunk-text] {name}: {where}: the kept texts written")
    if NEW_COLUMN in names:
        # 2. the old column dropped, the new one renamed onto it
        _note(root, name, where, "swapping")
        if "text" in names:
            ds.drop_columns(["text"])
            ds = _dataset(view)
        ds.alter_columns({"path": NEW_COLUMN, "name": "text"})
        ds = _dataset(view)
        log(f"[chunk-text] {name}: {where}: the text column swapped")
    # 3. the fragments still carrying the dropped column's bytes, rewritten
    rewritten = 0
    while True:
        todo = _to_rewrite(ds)
        if not todo:
            break
        _note(root, name, where, "rewriting")
        group = _next_group(ds, todo, batch_bytes)
        _compact(ds, group)
        ds = _dataset(view)
        ds.cleanup_old_versions(older_than=timedelta(0))
        rewritten += len(group)
        log(f"[chunk-text] {name}: {where}: {rewritten} fragment(s) rewritten, {len(todo) - len(group)} to go")
    ds.cleanup_old_versions(older_than=timedelta(0))
    after = _disk(Path(view.lance_dir) / f"{embeddings.TABLE}.lance")
    _note(root, name, where, "done")
    embeddings.forget(view)
    return {"table": where, "rows": ds.count_rows(), "fragments_rewritten": rewritten,
            "bytes_before": before, "bytes_after": after, "freed_bytes": before - after}


#: CompactionOptions as pylance 9.0.1 serialises them (requirements.txt pins
#: it): what a task is built with when the dataset offers no plan to copy
#: them from (a table of one fragment)
_OPTIONS = {"target_rows_per_fragment": 1 << 40, "max_rows_per_group": 1024, "max_bytes_per_file": None,
            "materialize_deletions": True, "materialize_deletions_threshold": 0.1, "num_threads": None,
            "batch_size": None, "io_buffer_size": None, "defer_index_remap": False,
            "index_remap_mode": "Direct", "compaction_mode": None, "enable_binary_copy": False,
            "enable_binary_copy_force": False, "binary_copy_read_batch_bytes": 16777216,
            "max_source_fragments": None, "max_overlays_per_fragment": 10}


def _compact(ds, frags: list) -> None:
    """Lance's distributed compaction over exactly `frags`: one task, executed
    and committed (the indexes remapped by the commit)."""
    import lance.optimize as lo
    options = dict(_OPTIONS)
    try:
        plan = lo.Compaction.plan(ds, {"target_rows_per_fragment": 1 << 40})
        if plan.num_tasks():
            options = json.loads(plan.tasks[0].json())["options"]
    except Exception:   # noqa: BLE001 — the pinned form
        pass
    task = {"read_version": ds.version, "options": options,
            "task": {"fragments": [f.metadata.to_json() for f in frags]}}
    done = lo.CompactionTask.from_json(json.dumps(task)).execute(ds)
    lo.Compaction.commit(ds, [done])


def restore(root: Path, name: str, *, dry_run: bool = True, log: Callable[[str], None] = quiet,
            batch_bytes: int = BATCH_BYTES) -> dict[str, Any]:
    """A reader's texts given back from her writer's table (the repair a
    forget, a rename or a carry of the writer names): every NULL text of
    hers filled — strict, the text her vector was made for, else the record
    cut again — the column swapped and the fragments rewritten as `migrate`
    does, then her record removed. A text that resolves nowhere stays NULL
    and is counted; the record is then kept."""
    root = Path(root)
    invalidate()
    c = LOAD(root, name)
    rec = record(root, name)
    out: dict[str, Any] = {"collection": name, "dry_run": dry_run}
    if rec is None:
        return {**out, "says": "she reads no one's chunk texts"}
    out["writer"] = rec["writer"]
    from app.engines import embeddings
    tables = []
    unresolved = 0
    for view in _views(c):
        ds = _dataset(view)
        if ds is None:
            continue
        nulls = ds.count_rows(filter="text IS NULL")
        if dry_run:
            tables.append({"table": str(view.lance_dir), "null_rows": nulls})
            continue
        missing: list[int] = [0]

        def give_back(batch, view=view, missing=missing):
            texts = batch.column("text").to_pylist()
            if all(t is not None for t in texts):
                return texts
            srcs = embeddings._sources_of(batch)
            need = {i: s for i, t, s in zip(batch.column("id").to_pylist(), texts, srcs) if t is None}
            got = reads.resolve(view, need, strict=True)
            left = {i: s for i, s in need.items() if i not in got}
            if left:
                by_book: dict[int, dict] = {}
                for i, s in left.items():
                    b = reads._book_of(i)
                    if b is not None:
                        by_book.setdefault(b, {})[i] = s
                for i, (t, s) in recut(c, by_book).items():
                    if i in left and s is not None and s == left[i]:
                        got[i] = t
            missing[0] += len(need) - len(got)
            return [got.get(i) if t is None else t for i, t in zip(batch.column("id").to_pylist(), texts)]
        res = _migrate_table(root, name, view, None, log=log, batch_bytes=batch_bytes, decide=give_back) \
            if nulls else {"table": str(view.lance_dir), "null_rows": 0}
        res["unresolved"] = missing[0]
        unresolved += missing[0]
        if not missing[0]:
            reads.set_mark(view.lance_dir, False)
        tables.append(res)
    out["tables"] = tables
    if not dry_run:
        _journal(root, name).unlink(missing_ok=True)
        if unresolved == 0:
            record_at(root, name).unlink(missing_ok=True)
            invalidate()
            out["record"] = "removed"
        else:
            out["record"] = f"kept: {unresolved} text(s) resolve nowhere"
    return out


def survey(root: Path) -> dict[str, Any]:
    """Every held collection by chunk key and origin (`group_key`): the writer of each group and, for
    each other member, `migrate`'s dry run; a collection alone in its key is
    listed as OWN."""
    root = Path(root)
    invalidate()
    held = LOAD_HELD(root)
    keyed = [(c.name, group_key(c)) for c in held]
    writers = elect(root, keyed)
    out: dict[str, Any] = {"writers": {}, "readers": {}, "own": []}
    for c, (n, k) in zip(held, keyed):
        if k is None or k not in writers:
            out["own"].append(n)
        elif writers[k] == n and record(root, n) is None:
            out["writers"][n] = chunk_key(c)          # the key her readers' records keep
        else:
            out["readers"][n] = migrate(root, n, dry_run=True)
    return out
