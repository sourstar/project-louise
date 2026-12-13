"""Wikipedia parser 7's re-creation: remove the archive-layer documents whose
page the collection's dump run holds, so the dump layer reads them.

WHY THIS EXISTS. Parser 7 (operator, 2026-12-13; docs/notes/wikipedia-
archive-refresh.md) reads every page the dump run holds from that dump, with
its tables and every extra, and keeps in layer 1 only the archive articles
the run no longer holds. A re-creation carries the predecessor's manifest
(`dev carry --rebuilt`), whose layer 1 still lists every archive article:
discovery at 7 never yields them again, but nothing removes their rows, and
`carry --reconcile` would mark each one to embed again. This removes them,
then scans once at parser 7, so the manifest lists what parser 7 discovers
before `hold records build` builds from it.

WHAT A SUPERSEDED DOCUMENT IS. A layer-1 row (native id < 10^12,
app/plugins/wikipedia/ids.py) whose page the language's dump run lists — the
plugin's own rule (`WikipediaSource._superseded`, the run's multistream
index through its lookup table). Its vectors are the archive's, of the text
"<title>\\n<paragraph>", which no dump chunk repeats: none can carry.

WHAT GOES, per batch, in this order (as tools/wikipedia_drop_twins.py, whose
steps these are): its text-index entries, its catalogue entry, its vectors,
then its manifest row and its rows in the per-document tables in one BEGIN
IMMEDIATE transaction. A stop leaves nothing that answers for a document
that is gone. SIGTERM or SIGINT finishes the batch and exits 130; a re-run
finds what is left.

ONLY A COLLECTION AT PARSER 7, and only a paused one (the write lock): the
held collection at parser 6 is refused, since there layer 1 IS its reading
of these pages. Never runs automatically; an operator invokes it, and
`--apply` deletes, which is the operator's yes with the dry run's sizes.

Usage:
  python -m tools.wikipedia_supersede --collection wikipedia.next [--batch N] [--apply] [--scan]
"""
from __future__ import annotations

import argparse
import signal
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass

import numpy as np

from app import catalog, collections as collections_mod, db, embeddings, fts
from app.plugins.wikipedia.ids import DUMP_BASE, decode_native_id
from tools.wikipedia_drop_twins import WritersBusy, _busy, _held

BATCH = 50_000
WINDOW = 200_000
#: layer-1 rows of a window of rowids: the rowid range answers it
_LAYER1 = ("SELECT rowid, uid, native_id, lang FROM documents "
           "WHERE rowid > ? AND rowid <= ? AND CAST(native_id AS INTEGER) < ?")
_BY_UID = ("embed_queue", "summaries", "doc_keys", "chunk_verification", "issues")

__all__ = ["WritersBusy", "run", "main"]


@dataclass(frozen=True)
class Superseded:
    rowid: int
    uid: str
    book_id: int
    lang: str


def layer1_vectors(col) -> np.ndarray:
    """The layer-1 book ids the vector table holds, sorted: one read of its
    book_id column."""
    seen: list[np.ndarray] = []
    for batch in embeddings.scan_columns(col, ["book_id"]):
        ids = batch.column(0).to_numpy(zero_copy_only=False)
        ids = ids[ids < DUMP_BASE]
        if ids.size:
            seen.append(np.unique(ids))
    return np.unique(np.concatenate(seen)) if seen else np.empty(0, dtype=np.int64)


def dumps_of(col) -> list:
    """The collection's dump runs, as its discovery reads them: the pinned
    run's only (`snapshot`)."""
    from app.plugins import walk
    from app.plugins.wikipedia import source as wsrc
    root = col.corpus_dir
    found = walk.files(root, f"*{wsrc._DUMP_SUFFIX}") if root.is_dir() else []
    pin = getattr(col, "snapshot", None)
    return [d for d in found if not pin or d.parent.name == pin]


def superseded(con, col, plugin, *, window: int = WINDOW):
    """`(superseded, kept)` per window of rowids: kept are layer-1 rows whose
    page the run does not hold — layer 1 at parser 7."""
    rule = plugin._superseded(dumps_of(col))
    top = con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
    for lo in range(0, top, window):
        got, kept = [], 0
        for r in con.execute(_LAYER1, (lo, lo + window, DUMP_BASE)).fetchall():
            nid = int(r["native_id"])
            lang, page, _ = decode_native_id(nid)
            if rule(lang, page):
                got.append(Superseded(int(r["rowid"]), r["uid"], nid, r["lang"] or lang))
            else:
                kept += 1
        yield got, kept


def _remove(con, col, batch: list[Superseded], vectors: np.ndarray, *, apply: bool) -> Counter:
    out: Counter = Counter()
    if not batch:
        return out
    groups, text, cat, vec = _held(col, batch, vectors)
    out["text_entries"] += text
    out["catalogue_entries"] += cat
    out["with_vectors"] += len(vec)
    if not apply:
        out["removed"] += len(batch)
        return out
    for group, ids in groups.items():
        try:
            fts.delete_books(group, ids, col)
        except Exception as e:                  # noqa: BLE001 — tantivy's LockBusy is a ValueError
            raise _busy(f"the text index {group!r}", e) from None
    if cat:
        try:
            catalog.delete_rows(col, [t.rowid for t in batch])
        except catalog.CatalogUnavailable as e:
            raise _busy("the catalogue", e) from None
    if vec:
        embeddings.delete_books(vec, col, lock_con=con)
    con.execute("BEGIN IMMEDIATE")
    try:
        con.executemany("DELETE FROM documents WHERE uid=?", [(t.uid,) for t in batch])
        for table in _BY_UID:
            con.executemany(f"DELETE FROM {table} WHERE uid=?", [(t.uid,) for t in batch])
        con.executemany("DELETE FROM chunk_hashes WHERE native_id=?", [(t.book_id,) for t in batch])
        con.executemany("DELETE FROM verify_queue WHERE chunk_id >= ? AND chunk_id < ?",
                        [(f"{t.uid}:", f"{t.uid};") for t in batch])
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    out["removed"] += len(batch)
    return out


def run(con, col, plugin, *, apply: bool = False, batch: int = BATCH, window: int = WINDOW,
        stop: threading.Event | None = None, log=print) -> dict:
    """Counts: `superseded` found, `removed` (or, dry, that would be),
    `kept` (layer 1 at parser 7), the entries each index held for the
    removed; `interrupted` when `stop` ended it at a batch boundary."""
    if not getattr(plugin, "ARCHIVE_SUPERSEDED", False):
        raise SystemExit(f"{col.name} parses at wikipedia parser {plugin.PARSER_VERSION}: its layer 1 is "
                         f"its reading of these pages, and nothing is superseded (parser 7 only)")
    t0 = time.monotonic()
    log(f"{col.name}: archive-layer documents whose page the dump run holds{'' if apply else '  [DRY RUN]'}")
    vectors = layer1_vectors(col)
    log(f"  vector table: {vectors.size:,} layer-1 document(s) with vectors  [{time.monotonic() - t0:.0f} s]")
    total: Counter = Counter()
    pending: list[Superseded] = []
    interrupted = False

    def take(part: list[Superseded]) -> None:
        total.update(_remove(con, col, part, vectors, apply=apply))
        log(f"  {total['superseded']:,} superseded, {total['removed']:,} "
            f"{'removed' if apply else 'would be removed'}, {total['kept']:,} kept in layer 1; entries: "
            f"text {total['text_entries']:,}, catalogue {total['catalogue_entries']:,}, vectors "
            f"{total['with_vectors']:,}  [{(time.monotonic() - t0) / 60:.1f} min]")

    for got, kept in superseded(con, col, plugin, window=window):
        total["superseded"] += len(got)
        total["kept"] += kept
        pending.extend(got)
        while len(pending) >= batch and not interrupted:
            take(pending[:batch])
            pending = pending[batch:]
            interrupted = stop is not None and stop.is_set()
        if interrupted:
            break
    if not interrupted and pending:
        take(pending)
    if apply:
        fts.close_all()
        catalog.close_all()
    out = dict(total) | {"interrupted": interrupted}
    for k in ("superseded", "removed", "kept", "text_entries", "catalogue_entries", "with_vectors"):
        out.setdefault(k, 0)
    log(f"{'interrupted at a batch boundary; a re-run takes the rest' if interrupted else 'done'}: "
        f"{out['superseded']:,} superseded, {out['removed']:,} {'removed' if apply else 'would be removed'}, "
        f"{out['kept']:,} kept in layer 1")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collection", required=True)
    ap.add_argument("--batch", type=int, default=BATCH)
    ap.add_argument("--apply", action="store_true", help="delete; without it, count and write nothing")
    ap.add_argument("--scan", action="store_true",
                    help="after the removal, scan once at parser 7 (the pages now read from the dump)")
    args = ap.parse_args(argv)
    loaded = collections_mod.load_all(skip_unreadable=True)
    cols = loaded[0] if isinstance(loaded, tuple) else loaded
    col = next((c for c in cols if c.name == args.collection), None)
    if col is None:
        raise SystemExit(f"no such collection: {args.collection!r}")
    if col.plugin != "wikipedia":
        raise SystemExit(f"{col.name} is a {col.plugin!r} collection, not wikipedia")
    from app import licensing        # invariant 9: the collection's data is used
    licensing.require_ack_or_exit(col, use="its manifest and indexes are rewritten")
    plugin = col.plugin_instance()
    lock = None
    if args.apply:
        from app import louise
        from app.hold import lock as lock_mod
        try:
            lock = lock_mod.take(lock_mod.state_dir(louise._default_root(), col.name), col.name,
                                 "tools.wikipedia_supersede")
        except lock_mod.Held as e:
            print(f"wikipedia_supersede: {e}", file=sys.stderr)
            return e.exit_code
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        con = db.connect(collection=col)
        out = run(con, col, plugin, apply=args.apply, batch=args.batch, stop=stop)
        if args.apply and args.scan and not out["interrupted"]:
            from app import discovery
            scan = discovery.sync_collection(con, col, stop=stop)
            print(f"scan at parser {plugin.PARSER_VERSION}: {scan}")
            if scan.get("interrupted"):
                return 130
    except WritersBusy as e:
        print(f"wikipedia_supersede: {e}", file=sys.stderr)
        return 3
    finally:
        if lock is not None:
            lock.release()
    return 130 if out["interrupted"] else 0


if __name__ == "__main__":
    sys.exit(main())
