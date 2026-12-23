"""A TRUNCATED sister's vectors, derived from her sister's (02 §2.7: "a sister
may DERIVE her vectors instead of embedding them"; 09 §9.3 `derivation`, kind
"truncate"; Normattiva at 1,024, Legal 2026-12-03).

Her space is her sister's at `keep` dimensions, her chunks are her sister's
(the same layers: her manifest is her sister's, carried by case J with every
vector mark emptied, hold/carry.py A1i). So every vector of hers is a pure
function of her sister's row with the same chunk id: its first `keep`
dimensions, re-normalised where the space normalises — no encoder, no text,
no corpus (02 §2.7, "the test a derivation must pass").

THE PASS, a window of her sister's manifest rowids at a time:
  1. her sister's documents in the window whose rows may stand for their
     chunks (`embeddings.may_reuse`, the embed stage's own rule), and their
     rows — every column — read from her sister's table by `book_id` (the
     index every write already depends on), on THREADS: a few windows read
     ahead while one is written (CLAUDE.md, multi-threading; the work is I/O,
     the cut is a slice);
  2. each row's vector cut and re-normalised in float32, stored at her
     dtype, every other column as it was, her validity columns beside;
  3. the rows written by the embed stage's batch writer
     (`embeddings.write_pending`, Lance's append under the vector write lock),
     then, in one BEGIN IMMEDIATE, each document her sister holds embedded
     marked embedded (`embed_marks.mark_embedded`) — a versioned collection's
     chunk hashes recorded — with the cursor and the counts.
A document her sister had begun and not finished keeps its rows here and its
mark at 0: the embed stage keeps them by (id, text) and embeds the rest with
HER recipe, which cuts every answer to her width (`EmbedRecipe.keep`).

INVARIANT 2, as `rechunk.rekey`: a window's range is committed as `pending`
before its first write and cleared with its marks after its last; a stop or
a kill in between is undone by the next run (`delete_books` on the window's
documents) before it reads the window again. SIGTERM is honoured at a window
boundary (`stop`). The end requires her table to hold exactly the rows
written (`CarryMismatch` otherwise). Nothing moves over the network.

THE STANDARD, and what is not taken. The arithmetic is 02 §2.7's; the write is
the embed stage's writer, so the table, its lock and its version bookkeeping
are the ones every writer uses. Written down, not taken: a Lance-level copy
of the whole table with the vector column replaced (one sequential scan,
`lance.write_dataset` of a mapped reader) would read her sister's table once
in order instead of by `book_id` windows; it bypasses the embed writer's
lock and version log and marks nothing, so it pays only for a collection
whose window reads measure slower than its writes.
"""
from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .codex import CodexError

#: the pass's cursor in her manifest's `control` table
KEY = "carry_truncated"
#: documents (her sister's manifest rowids) a window
WINDOW = 200
#: windows read ahead of the one written, at most
AHEAD = 4


def cut(vectors, keep: int, *, normalise: bool, dtype):
    """02 §2.7's truncation: the first `keep` dimensions, re-normalised where
    the space normalises, in float32, stored at `dtype`."""
    import numpy as np
    v = np.asarray(vectors, dtype=np.float32)[:, :keep]
    if normalise:
        n = np.linalg.norm(v, axis=1, keepdims=True)
        n[n == 0] = 1.0
        v = v / n
    return np.ascontiguousarray(v, dtype=dtype)


def _rows(coll, books: list[int]) -> dict[int, list[dict]]:
    """Her sister's rows for `books`, every column, the vectors as one numpy
    array per read (`embeddings._held_columns`' reason: no float is boxed),
    halved where one read cannot return them all."""
    from app.engines import embeddings
    from app.store import vector_parts
    if not books:
        return {}
    if vector_parts.is_split(coll):
        out: dict[int, list[dict]] = {}
        for value, part in vector_parts.route(coll, books).items():
            out.update(_rows(vector_parts.view(coll, value), [int(b) for b in part]))
        return out
    tbl = embeddings._committed_table(embeddings._conn(coll))
    if tbl is None:
        return {}
    cols = ["id", "book_id", "lang", "seq", "chapter", "text", "vector"] + embeddings._source_select(tbl)
    at = (tbl.search().where(f"{embeddings.BOOK_COLUMN_NAME} IN ({','.join(str(int(b)) for b in books)})",
                             prefilter=True)
          .select(cols).limit(embeddings._RESUME_SCAN_MAX).to_arrow())
    if at.num_rows >= embeddings._RESUME_SCAN_MAX:
        if len(books) <= 1:
            raise RuntimeError(f"{at.num_rows} stored rows for one document: more than one read returns")
        half = len(books) // 2
        return {**_rows(coll, books[:half]), **_rows(coll, books[half:])}
    out = {}
    if not at.num_rows:
        return out
    col = at.column("vector").combine_chunks()
    vectors = col.flatten().to_numpy(zero_copy_only=False).reshape(at.num_rows, col.type.list_size)
    # her sister's NULL texts, her sister's writer's (B2), strict: a copied row
    # carries the text its vector was made for
    from app.engines import chunk_text
    at = chunk_text.fill_batch(coll, at, strict=True)
    sources = embeddings._sources_of(at)
    for i, (cid, book, lang, seq, chapter, text) in enumerate(zip(
            *(at.column(c).to_pylist() for c in ("id", "book_id", "lang", "seq", "chapter", "text")))):
        out.setdefault(int(book), []).append({"id": cid, "book_id": int(book), "lang": lang, "seq": seq,
                                              "chapter": chapter, "text": text, "vector": vectors[i],
                                              embeddings.SOURCE_COLUMN: sources[i]})
    return out


def _window(manifest: Path, coll, lo: int, hi: int) -> dict[str, Any]:
    """One window of her sister's: its documents (rowid, uid, native_id,
    embedded) whose rows may stand, and their rows."""
    from app.engines import embeddings
    con = sqlite3.connect(f"file:{manifest.as_posix()}?mode=ro", uri=True, timeout=60)
    try:
        docs = [{"uid": u, "native_id": int(n), "embedded": int(d) == 1}
                for u, n, d, v in con.execute(
                    "SELECT uid, native_id, embed_done, embed_version FROM documents "
                    "WHERE rowid > ? AND rowid <= ? AND embed_done IN (0, 1)", (int(lo), int(hi)))
                if embeddings.may_reuse({"embed_version": v})]
    finally:
        con.close()
    return {"docs": docs, "rows": _rows(coll, sorted(d["native_id"] for d in docs))}


def _commit(con, fn) -> None:
    con.execute("BEGIN IMMEDIATE")
    try:
        fn()
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise


def derive_vectors(root, from_ref: str, to_ref: str, *, window: int = WINDOW, ahead: int = AHEAD,
                   stop=None, log: Callable[[str], None] = print) -> dict[str, Any]:
    """The pass (module docstring), after case J's carry of `to_ref` from
    `from_ref`, with both write locks held by this process; resumable from
    its cursor."""
    import numpy as np

    from app.store import db, embed_marks
    from app.engines import embeddings, validity

    from . import carry as carry_mod, codex as cx, collection as col, records as rec
    root = Path(root)
    from_name, src = col.resolve(root, from_ref)
    to_name, to = col.resolve(root, to_ref)
    d = getattr(to, "derivation", None)
    if d is None or d.kind != cx.TRUNCATE or d.from_ != src.space_id:
        raise CodexError(f"truncate: {to_name}'s space is no truncation of {from_name}'s ({src.space_id[:23]}…); "
                         f"nothing was written")
    keep = int(d.params["keep"])
    if to.derived_from != src.collection_id or [(l.chunker, l.rule) for l in to.layers] != \
            [(l.chunker, l.rule) for l in src.layers]:
        raise CodexError(f"truncate: {to_name} is not {from_name}'s sister with her layers: her chunk ids "
                         f"are not her sister's; nothing was written")
    sp, tp = carry_mod._paths(root, from_name), carry_mod._paths(root, to_name)
    carry_mod.refuse_without_locks(root, (from_name, to_name), "truncate")
    marker = tp["state"] / carry_mod.MARKER
    held = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else {}
    if not (held.get("done") and held.get("from") == src.collection_id and held.get("to") == to.collection_id):
        raise CodexError(f"truncate: {to_name} records no finished carry from {from_name} ({marker}); "
                         f"nothing was written")
    carry_mod.refuse_unless_pinned(sp["lance"], sp["manifest"], src, from_name)
    s_coll = rec.local_collection(root, from_name, src)            # its data is used: gated (invariant 9)
    t_coll = rec.local_collection(root, to_name, to)
    sc = sqlite3.connect(f"file:{sp['manifest'].as_posix()}?mode=ro", uri=True)
    try:
        top = int(sc.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0)
    finally:
        sc.close()
    dtype = np.float16 if to.space.dtype == "f16" else np.float32
    pair = [src.collection_id, to.collection_id]
    fresh = {"rowid": 0, "rows": 0, "documents": 0, "marked": 0, "pending": None, "done": False}
    con = db.connect(t_coll)
    seconds: Counter = Counter()
    stopped = False
    try:
        state = carry_mod._cursor(con, KEY, pair, fresh)
        if state.get("pending"):
            lo, hi = state["pending"]
            books = [int(r[0]) for r in con.execute(
                "SELECT native_id FROM documents WHERE rowid > ? AND rowid <= ?", (int(lo), int(hi)))]
            embeddings.delete_books(books, t_coll, lock_con=con)
            state = {**state, "pending": None}
            _commit(con, lambda: db.set_control(con, KEY, json.dumps(state, sort_keys=True)))
            log(f"[truncate] {to_name}: the window ({lo}, {hi}] stopped before its cursor: its "
                f"{len(books)} document(s)' rows deleted, it goes again")
        bounds = [(lo, min(lo + int(window), top)) for lo in range(int(state["rowid"]), top, max(1, int(window)))]
        if not state.get("done"):
            log(f"[truncate] {from_name} → {to_name}: {len(bounds)} window(s) of {window} rowid(s) from "
                f"{state['rowid']} of {top}, cut to {keep} of {src.space.dim} dimensions, "
                f"{ahead} read(s) ahead")
        with ThreadPoolExecutor(max_workers=max(1, int(ahead)), thread_name_prefix="truncate-read") as pool:
            reads: deque = deque()
            todo = iter(bounds) if not state.get("done") else iter(())
            for b in todo:
                reads.append((b, pool.submit(_window, sp["manifest"], s_coll, *b)))
                if len(reads) >= max(1, int(ahead)):
                    break
            k = 0
            while reads:
                (lo, hi), fut = reads.popleft()
                t0 = time.monotonic()
                got = fut.result()
                seconds["read"] += time.monotonic() - t0
                nxt = next(todo, None)
                if nxt is not None:
                    reads.append((nxt, pool.submit(_window, sp["manifest"], s_coll, *nxt)))
                k += 1
                t0 = time.monotonic()
                docs = [x for x in got["docs"] if got["rows"].get(x["native_id"])]
                columns = validity.columns_for(con, t_coll, [x["native_id"] for x in docs]) if docs else {}
                pending, complete = [], []
                for x in docs:
                    rows = got["rows"][x["native_id"]]
                    vecs = cut(np.stack([r["vector"] for r in rows]), keep, normalise=to.space.normalise,
                               dtype=dtype)
                    cols = columns.get(x["native_id"]) or {}
                    out = [{**r, "lang": r["lang"] or "und", "chapter": r["chapter"] or "", "vector": vecs[i],
                            **{c: int(v) for c, v in cols.items()}} for i, r in enumerate(rows)]
                    pending.append((x, out))
                    if x["embedded"]:
                        complete.append((x, out, cols))
                seconds["cut"] += time.monotonic() - t0
                written = sum(len(rows) for _x, rows in pending)
                if pending:
                    t0 = time.monotonic()
                    # the window's range FIRST: a stop after a write and before
                    # its cursor is undone by the next run
                    state = {**state, "pending": [lo, hi]}
                    _commit(con, lambda: db.set_control(con, KEY, json.dumps(state, sort_keys=True)))
                    seen = rechunk_seen(t_coll, [x["native_id"] for x, _r in pending])
                    embeddings.write_pending([embeddings.PendingDoc(x["native_id"], rows, purge=False,
                                                                    seen=seen[x["native_id"]])
                                              for x, rows in pending], t_coll, lock_con=con)
                    seconds["write"] += time.monotonic() - t0
                state = {**state, "rowid": hi, "pending": None, "rows": int(state["rows"]) + written,
                         "documents": int(state["documents"]) + len(pending),
                         "marked": int(state["marked"]) + len(complete)}

                def mark(complete=complete, state=state):
                    if complete:
                        embed_marks.mark_embedded(con, t_coll, [x["uid"] for x, _r, _c in complete],
                                                  columns={x["uid"]: c for x, _r, c in complete if c})
                        if validity.declared(t_coll) is not None:
                            for x, rows, _c in complete:
                                embeddings.record_chunk_hashes(con, x["native_id"], rows)
                    db.set_control(con, KEY, json.dumps(state, sort_keys=True))
                _commit(con, mark)
                if k % 50 == 0 or not reads:
                    log(f"[truncate] {to_name}: {k}/{len(bounds)} window(s), {state['documents']} document(s), "
                        f"{state['rows']} vector(s) derived, {state['marked']} marked embedded")
                if stop is not None and stop.is_set() and reads:
                    stopped = True
                    for _b, f in reads:
                        f.cancel()
                    log(f"[truncate] {to_name}: stopped at rowid {hi} (a window boundary); run it again "
                        f"to resume")
                    break
        if not stopped and not state.get("done"):
            state = {**state, "done": True}
            _commit(con, lambda: db.set_control(con, KEY, json.dumps(state, sort_keys=True)))
    finally:
        con.close()
    out = {"from": from_name, "to": to_name, "keep": keep, "done": bool(state.get("done")), "stopped": stopped,
           "documents": int(state["documents"]), "rows": int(state["rows"]), "marked": int(state["marked"]),
           "seconds": {k: round(v, 1) for k, v in seconds.items()}}
    if out["done"]:
        now = embeddings.stats(t_coll)["vectors"]
        out["vectors"] = now
        if now != out["rows"]:
            raise carry_mod.CarryMismatch(
                f"truncate: {to_name}'s table holds {now} rows and {out['rows']} were derived — rows "
                f"another writer put there, or a resume that did not undo its window")
        log(f"[truncate] {from_name} → {to_name}: {out['rows']} vector(s) of {out['documents']} document(s) "
            f"derived at {keep} dimensions, {out['marked']} document(s) marked embedded")
    return out


def rechunk_seen(coll, books) -> dict[int, int]:
    """Her table's version per document, read just before a write (both
    write locks are this process's: `rechunk._seen_of`'s reason)."""
    from . import rechunk
    return rechunk._seen_of(coll, books)
