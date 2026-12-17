"""A collection's FIGURE vectors: the `figures` table beside `chunks`
(docs/notes/figure-embeddings.md D3; 09 §9.6, amended 2026-12-13).

One row per carried figure a record names, embedded by the space's figure
load (09 §9.3 `space.figures`) into the space its text is in:

    id         "<uid>:f<seq>"        the record's uid and the figure's own `seq`
    book_id    int64                 the record's native id, as its chunks carry it
    seq        int64                 the figure's `seq` (09 §9.5)
    figure     string                the figure's sha256, bare hex: what was embedded
    chunk      string                the record's chunk that places the figure (its
                                     `[Illustration…]` marker, app/ask/figures.py), else
                                     the record's first: what a hit reads (D6)
    vector     fixed list f16|f32    the space's dtype and dim
    source_hash binary(16)           the record's `content_hash` (as `chunks`)

A table of its own, so the figure leg is its own ranked list (invariant 4)
and the text table's schema and rows stay byte-identical. In the space's own
LanceDB (the collection's `lance_dir`), never split: the four collections that
carry figures hold under a million each.

WRITES ARE DELETE-THEN-INSERT ON THE ID (invariant 2): a row whose figure
changed, or one the record no longer names, goes before its replacement is
added, in one writer's turn (`embeddings._write_lock`). The stage knows which
ids are held from ONE read of the table's ids at the start of its pass
(`held`), so a fresh build never filters the table per batch: the per-batch
cost is the batch's (CLAUDE.md, a per-round cost scales with the work).

STANDARDISED ALTERNATIVE, not taken: Lance's `merge_insert` on `id` (an
upsert) does the delete and the insert as one commit; it needs a scalar index
on `id` to avoid a full join per batch, and the stage's own record of what it
holds makes the plain delete-then-add enough. Worth it once figures are
updated in place at volume (a collection's monthly run).
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np
import pyarrow as pa

from . import embeddings

TABLE = "figures"
#: "<uid>:f<seq>" — a uid is "<source>:<native id>" (09 §9.5)
FIGURE_ID = re.compile(r"^[^:\s]+:[^\s]+:f\d+$")
#: ids per delete predicate
_IN = 500


class FigureVectorsError(ValueError):
    """A row that is not a figure row (its id, its vector)."""


def figure_id(uid: str, seq: int) -> str:
    """D2's id: the record's uid and the figure's own seq."""
    return f"{uid}:f{int(seq)}"


def _table(collection):
    db = embeddings._conn(collection)
    if TABLE not in db.table_names():
        return None
    try:
        return db.open_table(TABLE)
    except ValueError as e:                    # created by another writer, not committed yet
        if "was not found" not in str(e):
            raise
        return None


def _quoted(ids: Iterable[str]) -> str:
    out = []
    for i in ids:
        if not FIGURE_ID.match(i) or "'" in i:
            raise FigureVectorsError(f"{i!r} is not `<uid>:f<seq>`; no filter is built from it")
        out.append(f"'{i}'")
    return ",".join(out)


class Held(tuple):
    """What the table holds for one id: (figure sha256, the record's
    `source_hash` as hex or None) — a figure is up to date when both are
    the record's now."""
    __slots__ = ()

    def __new__(cls, figure: str, source: str | None = None):
        return super().__new__(cls, (figure, source))

    @property
    def figure(self) -> str:
        return self[0]

    @property
    def source(self) -> str | None:
        return self[1]


def held(collection) -> dict[str, Held]:
    """{id: Held} of every row the table holds: one read of three narrow
    columns, at the start of a pass (empty where there is no table)."""
    tbl = _table(collection)
    if tbl is None:
        return {}
    n = int(tbl.count_rows())
    if n == 0:
        return {}
    # a scan of narrow columns, never the vectors (lancedb's query without a vector)
    at = tbl.search().select(["id", "figure", embeddings.SOURCE_COLUMN]).limit(n).to_arrow()
    return {i: Held(f, s.hex() if s else None)
            for i, f, s in zip(at.column("id").to_pylist(), at.column("figure").to_pylist(),
                               at.column(embeddings.SOURCE_COLUMN).to_pylist())}


class Kept(dict):
    """{id: vector}, with `runs` {id: run}: the run each kept vector was
    computed by (09 §9.6 `run`), which a moved row keeps."""

    def __init__(self) -> None:
        super().__init__()
        self.runs: dict[str, str | None] = {}


def vectors_of(collection, ids: Sequence[str]) -> "Kept":
    """{id: vector} of the rows `ids` names: a row KEPT whose record moved
    (its text re-cut, its figure the same bytes) is rewritten with the
    vector it has (RULE 1), never embedded again — and the run that
    computed it (`Kept.runs`). One filtered read per `_IN` ids."""
    tbl = _table(collection)
    ids = sorted(set(ids))
    out = Kept()
    if tbl is None or not ids:
        return out
    cols = ["id", "vector"] + ([embeddings.RUN_COLUMN]
                               if embeddings.RUN_COLUMN in tbl.schema.names else [])
    for i in range(0, len(ids), _IN):
        part = ids[i:i + _IN]
        at = (tbl.search().where(f"id IN ({_quoted(part)})").select(cols)
              .limit(len(part)).to_arrow())
        got = at.column("id").to_pylist()
        out.update(zip(got, at.column("vector").to_pylist()))
        out.runs.update(zip(got, embeddings._runs_of(at)))
    return out


def count(collection) -> int:
    tbl = _table(collection)
    return 0 if tbl is None else int(tbl.count_rows())


def _schema(dim: int, dtype: str) -> pa.Schema:
    vt = pa.float16() if dtype == "f16" else pa.float32()
    return pa.schema([pa.field("id", pa.string()), pa.field("book_id", pa.int64()),
                      pa.field("seq", pa.int64()), pa.field("figure", pa.string()),
                      pa.field("chunk", pa.string()),
                      pa.field("vector", pa.list_(vt, dim)),
                      pa.field(embeddings.SOURCE_COLUMN, embeddings.SOURCE_TYPE),
                      # the run that computed it (09 §9.6, amended 2026-12-17)
                      pa.field(embeddings.RUN_COLUMN, embeddings.RUN_TYPE)])


def _delete(tbl, ids: Sequence[str]) -> None:
    for i in range(0, len(ids), _IN):
        tbl.delete(f"id IN ({_quoted(ids[i:i + _IN])})")


def write(collection, rows: list[dict[str, Any]], *, dim: int, dtype: str,
          replace: Sequence[str] = (), lock_con=None) -> int:
    """`rows` written, after the rows `replace` names are deleted (those the
    table holds for these ids with another figure, and those no record names
    any more). `dim` and `dtype` are the SPACE's (invariant 1): a row of
    another width is refused, never written."""
    for r in rows:
        if not FIGURE_ID.match(str(r.get("id", ""))):
            raise FigureVectorsError(f"{r.get('id')!r} is not `<uid>:f<seq>` (09 §9.6)")
        if len(r["vector"]) != dim:
            raise FigureVectorsError(f"{r['id']}: a vector of {len(r['vector'])} in a space of {dim}")
    np_dtype = np.float16 if dtype == "f16" else np.float32
    out = [{"id": r["id"], "book_id": int(r["book_id"]), "seq": int(r["seq"]),
            "figure": str(r["figure"]), "chunk": str(r["chunk"]),
            "vector": np.asarray(r["vector"], dtype=np_dtype),
            embeddings.SOURCE_COLUMN: r.get(embeddings.SOURCE_COLUMN),
            embeddings.RUN_COLUMN: r.get(embeddings.RUN_COLUMN)} for r in rows]
    gone = sorted(set(replace) | {r["id"] for r in out}) if replace else []
    with embeddings._write_lock(lock_con, collection):
        tbl = _table(collection)
        if tbl is not None:
            # a table written before `run` gains it (`embeddings._writable`)
            tbl = embeddings._writable(embeddings._conn(collection), tbl, TABLE)
        if tbl is None:
            if not out:
                return 0
            db = embeddings._conn(collection)
            db.create_table(TABLE, data=pa.Table.from_pylist(out, schema=_schema(dim, dtype)),
                            schema=_schema(dim, dtype), storage_options=embeddings.NEW_TABLE_STORAGE)
            return len(out)
        if gone:
            _delete(tbl, gone)
        if out:
            tbl.add(pa.Table.from_pylist(out, schema=tbl.schema))
    return len(out)


def drop(collection, ids: Sequence[str], *, lock_con=None) -> int:
    """The rows `ids` names deleted (a record that no longer names them)."""
    ids = sorted(set(ids))
    if not ids:
        return 0
    with embeddings._write_lock(lock_con, collection):
        tbl = _table(collection)
        if tbl is None:
            return 0
        _delete(tbl, ids)
    return len(ids)


def compact(collection, *, lock_con=None) -> dict[str, Any]:
    """The pass's many small commits compacted, the `book_id` index rebuilt
    and, from `config.VECTOR_INDEX_MIN_ROWS` rows, the vector index trained
    again — by vector_index, the one maintenance regime of every vector
    table (tests/test_invariant_guards.py), in a child (app/lance_child.py).
    The chunks' index is refreshed by deltas (`vector_index.ensure`); this
    table changes once per pass, so a pass's end retrains it whole."""
    from . import vector_index
    with embeddings._write_lock(lock_con, collection):
        tbl = _table(collection)
        if tbl is None:
            return {"compacted": False, "reason": "no figures table"}
        return vector_index.compact_table(tbl, vectors=True)


def search(collection, vector: Sequence[float], *, limit: int,
           book_ids: Sequence[int] | None = None) -> list[dict[str, Any]]:
    """The `limit` figures nearest `vector`, each with its record's
    `book_id`, `seq`, `figure`, `chunk` and `_distance` — l2 over the
    space's unit vectors, as the chunks' (`embeddings._search_table`), so
    one index regime serves both; through the IVF index where the table has
    one (`vector_index.query_table`). `book_ids`: a prefilter (05 §5.2)."""
    from . import vector_index
    tbl = _table(collection)
    if tbl is None:
        return []
    q = tbl.search(np.asarray(vector, dtype=embeddings._np_dtype_of_table(tbl)))
    q = vector_index.query_table(q, tbl).select(["id", "book_id", "seq", "figure", "chunk"]).limit(int(limit))
    if book_ids:
        q = q.where(f"book_id IN ({','.join(str(int(b)) for b in book_ids)})", prefilter=True)
    return q.to_list()
