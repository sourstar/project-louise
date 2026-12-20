"""A READING SISTER'S CHUNK TEXT IS HER WRITER'S (B2 of
docs/notes/sisters-share-the-work.md; operator, 2026-12-20, choice A: "le
sorelle condividono tutto il materiale che possono condividere"; 09 §9.6, the
rest form).

Each collection's `chunks` table holds a vector and the chunk's `text`. Two
sisters whose layers give the same cut (app/hold/chunk_text.py `chunk_key`)
hold the same text under the same chunk id — `{source}:{native_id}:{seq}:
{chunker version}` names no collection (app/format/chunking.py `_mk`) — so the
text is stored ONCE: in the WRITING sister's own table, which keeps it and is
never rewritten. A READING sister's row of such a chunk keeps `text` NULL
and her static record, `<name>/state/chunk-text.json` (`{"writer", "key",
"reads"}`: the writer by name, the chunk key, and the places in the writer's
folder she reads, from the collections root), names the table it is read
from.

THE RULE OF A NULL: a reader's row has a NULL `text` only where, when it was
written, her writer's table held the same chunk id with the same
`source_hash` (09 §9.6: the record's `content_hash`, which fixes the chunk
texts — "the same hash means the same chunks", 09 §9.5). Everywhere else she
stores the text herself: a document she embeds before her writer, a table
without `source_hash`, a pair layer.

THIS MODULE IS THE ONE READ OF A NULL TEXT: `resolve` and its wrappers. Every
read of the column goes through it (tests/test_chunk_text.py holds the
readers to it):
- STRICT (what writes, carries, compares or verifies — the embed stage's
  reuse, `cross_carry`, a bundle's verification, a copy): the writer's text
  only where her row has the reader's `source_hash`, the text the vector was
  made for; otherwise it stays unresolved and the caller does what it does
  for a text it does not hold (embeds again, checks nothing).
- LENIENT (what is SHOWN — a search hit, the reader's view, the LLM's
  context): strict first; then the writer's current text for the id (her
  record moved on and the reader will follow it); then the record cut again
  (`RECUT`, which the hold layer installs: the same pure function of the
  same record, invariant 3). A hit's text is resolvable while the reader
  holds the record. A text SHOWN that is not the one its vector was made
  for (the writer's, or the record cut again, under another `source_hash`)
  is MARKED: the row carries `DIFFERS` (`text_version_differs`), so a page
  says the passage shown is a later version than the one matched — never
  passed off as the matched text, never hidden.

`RECUT` is installed by app/hold/chunk_text.py (a dependency inverted: the
engines layer does not import the hold layer, app/layout.toml).
"""
from __future__ import annotations

import dataclasses
import json
import threading
from pathlib import Path
from typing import Any, Callable, Iterable

from ..store import collection_files as cf

#: a reader's static record, under her `state/`
RECORD = "chunk-text.json"
#: the key a chunk dict carries when its text is her writer's: the embed
#: stage writes NULL for it (`embeddings._rows_for`)
TEXT_AT = "text_at"
#: the key a SHOWN row carries when its text is another version of its
#: record than the one its vector was made for (lenient reads only)
DIFFERS = "text_version_differs"

#: the vector table's schema metadata key a table holding a NULL text
#: carries (set with the first such row, removed by a restore that gives
#: every text back): what lets `hold.change.broken` see, in one read of the
#: table's manifest, a table whose texts are read elsewhere and no record
#: naming where
MARK = "louise.chunk_text"

#: (collection, {book_id: {chunk_id: source bytes or None}}) -> {chunk_id:
#: (text, source bytes or None)}: the record cut again, by the hold layer
RECUT: Callable[[Any, dict[int, dict[str, Any]]], dict[str, tuple[str, Any]]] | None = None

#: str(record file) -> (mtime_ns, its content)
_records: dict[str, tuple[int, dict | None]] = {}
_lock = threading.Lock()


def _whole_lance(collection) -> Path:
    """`<root>/<name>/lance`, for a split collection's part too."""
    lance = Path(collection.lance_dir)
    return lance.parent if getattr(collection, "vector_part", None) is not None else lance


def record_file(collection) -> Path:
    return cf.at(_whole_lance(collection).parent, "state/chunk-text.json")


def record_at(root: Path, name: str) -> Path:
    return cf.at(Path(root) / name, "state/chunk-text.json")


def read_record(path: Path) -> dict | None:
    """`{"writer": <name>, "key": <chunk key>}` or None. One stat a call; read
    again when the file changes."""
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return None
    key = str(path)
    with _lock:
        hit = _records.get(key)
    if hit is not None and hit[0] == mtime:
        return dict(hit[1]) if hit[1] is not None else None
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = None
    got = got if isinstance(got, dict) and isinstance(got.get("writer"), str) and got["writer"] else None
    with _lock:
        if len(_records) > 4096:
            _records.clear()
        _records[key] = (mtime, got)
    return dict(got) if got is not None else None


def invalidate() -> None:
    with _lock:
        _records.clear()


def mark(tbl, rows) -> None:
    """After a write of `rows` to the LanceDB table `tbl`: where one row's
    text is NULL and the table does not yet say so, its schema metadata says
    `MARK` (one commit, the first time; Lance keeps it through appends,
    column changes and compaction)."""
    if not any(r.get("text") is None for r in (rows.to_pylist() if hasattr(rows, "to_pylist") else rows)):
        return
    meta = tbl.schema.metadata or {}
    if MARK.encode() not in meta:
        tbl.to_lance().update_schema_metadata({MARK: "1"})


def _table_path(table_dir: Path) -> Path:
    from . import embeddings
    return Path(table_dir) / f"{embeddings.TABLE}.lance"


def marked(table_dir: Path) -> bool:
    """Does the table under `table_dir` say it holds texts read elsewhere?
    One read of its manifest; False where there is no table."""
    path = _table_path(table_dir)
    if not path.exists():
        return False
    try:
        import lance
        return MARK.encode() in (lance.dataset(str(path)).schema.metadata or {})
    except Exception:   # noqa: BLE001 — an unreadable table says nothing
        return False


def set_mark(table_dir: Path, on: bool) -> None:
    """`MARK` set or removed on the table under `table_dir` (the migration
    and the restore, which write the column outside the embed stage)."""
    import lance
    path = _table_path(table_dir)
    if not path.exists():
        return
    ds = lance.dataset(str(path))
    meta = {k.decode(): v.decode() for k, v in (ds.schema.metadata or {}).items()}
    if on and MARK not in meta:
        ds.update_schema_metadata({MARK: "1"})
    elif not on and MARK in meta:
        meta.pop(MARK)
        ds.update_schema_metadata(meta, replace=True)


def record(collection) -> dict | None:
    if getattr(collection, "lance_dir", None) is None:
        return None
    return read_record(record_file(collection))


def writer_of(collection):
    """Her writer as a collection whose table is read (the reader's own
    collection with the writer's name and paths, never split by her: the
    writer's own layout decides); None when she reads no one's text."""
    rec = record(collection)
    if rec is None:
        return None
    whole = _whole_lance(collection)
    root = whole.parent.parent
    w = rec["writer"]
    from ..store import vector_place
    changes = dict(name=w, lance_dir=vector_place.table_dir(root, w),
                   manifest_path=cf.at(root / w, "state/manifest.sqlite"), fts_dir=cf.at(root / w, "index"))
    if dataclasses.is_dataclass(collection) and not isinstance(collection, type):
        fields = {f.name for f in dataclasses.fields(collection)}
        if "vector_part" in fields:
            changes["vector_part"] = None
        return dataclasses.replace(collection, **{k: v for k, v in changes.items() if k in fields})
    out = type("Writer", (), {})()
    out.__dict__.update(vars(collection))
    out.__dict__.update(changes, vector_part=None)
    return out


def _book_of(chunk_id: str) -> int | None:
    parts = str(chunk_id).rsplit(":", 2)
    if len(parts) != 3:
        return None
    try:
        return int(parts[0].rsplit(":", 1)[-1])
    except ValueError:
        return None


def writer_rows(writer, book_ids: Iterable[int], columns: tuple[str, ...] = ("id", "text")) -> list[dict]:
    """The writer's rows of these documents (`columns`, plus `source_hash`
    where her table has it), by the indexed `book_id`; [] where she holds no
    table. A split writer is routed by her own layout."""
    from . import embeddings
    from ..store import vector_parts
    books = sorted({int(b) for b in book_ids})
    if not books:
        return []
    if vector_parts.is_split(writer):
        out: list[dict] = []
        for value, part in vector_parts.route(writer, books, probe=embeddings._holds).items():
            out += writer_rows(vector_parts.view(writer, value), part, columns)
        return out
    if not Path(writer.lance_dir).exists():
        return []
    tbl = embeddings._committed_table(embeddings._conn(writer))
    if tbl is None:
        return []
    cols = list(dict.fromkeys(columns)) + embeddings._source_select(tbl)
    out = []
    for i in range(0, len(books), 500):
        part = ",".join(str(b) for b in books[i:i + 500])
        at = (tbl.search().where(f"{embeddings.BOOK_COLUMN_NAME} IN ({part})", prefilter=True)
              .select(cols).limit(embeddings._RESUME_SCAN_MAX).to_arrow())
        sources = embeddings._sources_of(at)
        for r, src in zip(at.select([c for c in cols if c != embeddings.SOURCE_COLUMN]).to_pylist(), sources):
            r[embeddings.SOURCE_COLUMN] = src
            out.append(r)
    return out


def resolve(collection, wanted: dict[str, Any], *, strict: bool = True) -> dict[str, str]:
    """THE ONE READ OF A READER'S NULL TEXT. `wanted`: chunk id -> the
    reader row's `source_hash` (16 bytes, or None). Returns chunk id -> text
    for the ids resolved, as the module's docstring says (strict, or lenient
    for what is shown). {} for a collection that reads no one's text."""
    texts, _differs = resolve_marked(collection, wanted, strict=strict)
    return texts


def resolve_marked(collection, wanted: dict[str, Any], *,
                   strict: bool = True) -> tuple[dict[str, str], set[str]]:
    """`resolve`, and the ids whose text is ANOTHER version than the one the
    row's vector was made for (lenient only: strict never answers one)."""
    if not wanted:
        return {}, set()
    from . import embeddings
    out: dict[str, str] = {}
    later: dict[str, str] = {}
    w = writer_of(collection)
    if w is not None:
        books = {b for b in (_book_of(c) for c in wanted) if b is not None}
        try:
            rows = writer_rows(w, books)
        except Exception:   # noqa: BLE001 — an unreadable writer resolves nothing
            rows = []
        for r in rows:
            cid = r["id"]
            if cid not in wanted or r.get("text") is None:
                continue
            mine = wanted[cid]
            mine = None if mine == embeddings.NO_SOURCE else mine
            if mine is not None and r.get(embeddings.SOURCE_COLUMN) == mine:
                out[cid] = r["text"]
            elif not strict:
                later[cid] = r["text"]
    if strict:
        return out, set()
    # the record cut again for every id not yet the vector's own text: where
    # her record is still the version her vector was made for, it is
    left = {c: s for c, s in wanted.items() if c not in out}
    if left and RECUT is not None:
        by_book: dict[int, dict[str, Any]] = {}
        for c, s in left.items():
            b = _book_of(c)
            if b is not None:
                by_book.setdefault(b, {})[c] = s
        try:
            cut = RECUT(collection, by_book)
        except Exception:   # noqa: BLE001 — a record that cannot be cut resolves nothing
            cut = {}
        for c, mine in left.items():
            if c not in cut:
                continue
            mine = None if mine == embeddings.NO_SOURCE else mine
            if mine is not None and cut[c][1] == mine:
                out[c] = cut[c][0]          # the record as the vector was made: the same text
            else:
                later.setdefault(c, cut[c][0])
    return {**later, **out}, set(later) - set(out)


def fill_rows(collection, rows: list[dict], *, strict: bool = True,
              id_key: str = "id", text_key: str = "text") -> set[str]:
    """`resolve` for a list of row dicts (each with its id, text and, where
    read, `source_hash`), in place; lenient, a row given another version's
    text carries `DIFFERS` = True. Returns the ids left without a text."""
    from . import embeddings
    need = {r[id_key]: r.get(embeddings.SOURCE_COLUMN) for r in rows if r.get(text_key) is None}
    if not need:
        return set()
    got, differs = resolve_marked(collection, need, strict=strict)
    for r in rows:
        if r.get(text_key) is None and r[id_key] in got:
            r[text_key] = got[r[id_key]]
            if r[id_key] in differs:
                r[DIFFERS] = True
    return set(need) - set(got)


def fill_batch(collection, batch, *, strict: bool = True):
    """`resolve` for an Arrow record batch or table holding `id` and `text`
    (and `source_hash` where read): the same columns, its NULL texts filled
    where they resolve."""
    import pyarrow as pa
    from . import embeddings
    if "text" not in batch.schema.names or batch.column("text").null_count == 0:
        return batch
    ids = batch.column("id").to_pylist()
    texts = batch.column("text").to_pylist()
    srcs = (batch.column(embeddings.SOURCE_COLUMN).to_pylist()
            if embeddings.SOURCE_COLUMN in batch.schema.names else [None] * len(ids))
    need = {i: s for i, t, s in zip(ids, texts, srcs) if t is None}
    got = resolve(collection, need, strict=strict)
    if not got:
        return batch
    filled = pa.array([got.get(i, t) if t is None else t for i, t in zip(ids, texts)], pa.string())
    at = batch.schema.get_field_index("text")
    if isinstance(batch, pa.RecordBatch):
        cols = list(batch.columns)
        cols[at] = filled
        return pa.RecordBatch.from_arrays(cols, schema=batch.schema)
    return batch.set_column(at, batch.schema.field(at), filled)
