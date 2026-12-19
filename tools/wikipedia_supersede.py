"""Wikipedia parser 7's re-creation: the archive-layer documents whose page
the collection's dump run holds answer for their dump twin until it is
embedded, then go.

WHY THIS EXISTS. Parser 7 (operator, 2026-12-13; docs/notes/wikipedia-
archive-refresh.md) reads every page the dump run holds from that dump, with
its tables and every extra, cut by cdc (layer 2); layer 1 keeps only the
archive articles the run no longer holds. A re-creation carries the
predecessor's manifest (`dev carry --rebuilt`), whose layer 1 still lists
every archive article: discovery at 7 never yields them again, and nothing
else touches their rows.

THE OPERATOR'S RULE (the same day): "Keep the old embeddings as long as the
updated articles are not re-embedded with cdc chunker. The articles remain
searchable until then; the updated version is returned." So, two actions:

  DEGRADE (the default): each superseded archive document is DEGRADED by its
  twin, `wikipedia:<the page's dump id>` (app/store/db.py `degrade`, reason
  `superseded.SERVED_WHY`): out of the records and every stage, its vectors,
  text-index and catalogue entries KEPT. A search that reaches it answers
  with the twin (app/ask/superseded.py); `carry --reconcile` leaves it as it is.
  Writes the manifest only; deletes nothing.

  RETIRE (`--retire`): a degraded archive document whose twin is embedded
  (`embed_done = 1`) goes with every trace — its text-index entries, its
  catalogue entry, its vectors, then its manifest row and its rows in the
  per-document tables in one BEGIN IMMEDIATE transaction (the steps of
  tools/wikipedia_drop_twins.py). One whose twin is not embedded yet stays
  and keeps answering for it. Repeatable as the twins embed; it is a
  deletion, so `--apply` is the operator's yes with the dry run's sizes.

  A DECLINED TWIN RETIRES ITS ARCHIVE PAGE TOO (operator, 2026-12-15:
  "Wikipedia rebuild: drop any embedding not fitting the smart embedding
  profile if it requires rebuild effort, it will belong anyway to an
  outdated entry"; it replaces "a declined twin keeps its archive page
  answering"). No twin the embed selection declines is ever embedded, so its
  archive page would answer for it for good, with the vectors of an
  outdated entry. It goes as one whose twin is embedded goes, once:
    - the decline is final (`embed_select.declines_final`): the pass that
      owns the marks has caught up and nothing waits for a length — a
      WAITING article carries the same mark and may be given back;
    - the twin is text-indexed (`fts_done = 1`), so the page stays
      word-searchable through the twin.
  Until then it waits, counted apart (`waiting_declined`), with the reason.

WHAT A SUPERSEDED DOCUMENT IS. A layer-1 row (native id < 10^12,
app/plugins/wikipedia/ids.py) whose page the language's dump run lists AS AN
ARTICLE (the dump pass's own rule, `source.is_article`) — the plugin's own rule (`WikipediaSource._superseded`, the run's multistream
index through its lookup table). No dump chunk repeats an archive chunk's
text ("<title>\\n<paragraph>"), so none of its vectors carries to the twin.

REVIVE (part of the default action, 2026-12-14). A degraded archive document
whose twin the manifest does not hold, and whose page the rule no longer
supersedes, goes back to layer 1 (`db.revive`, as discovery revives a
degraded unit it lists again): the rule of 2026-12-13 asked only whether the
run's index listed the page, and 586 archive articles the run had moved into
`Wikipedia:` or `Portal:` were degraded for a twin no scan lists — in neither
layer, out of the records. A records build staged before the scope changed
is planned afresh (`replan`).

A stop (SIGTERM, SIGINT) finishes the batch and exits 130; a re-run finds
what is left. ONLY A COLLECTION AT PARSER 7, and only a paused one (the
write lock): at parser 6 layer 1 IS its reading of these pages.

Usage:
  python -m tools.wikipedia_supersede --collection wikipedia.next [--apply] [--scan]
  python -m tools.wikipedia_supersede --collection wikipedia.next --retire [--apply]
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from itertools import islice

import numpy as np

from app.store import catalog, db, fts
from app.engines import collections as collections_mod, embed_select, embeddings
from app.plugins.wikipedia.ids import DUMP_BASE, decode_native_id, native_id_of
from app.ask.superseded import SERVED_WHY
from tools.wikipedia_drop_twins import WritersBusy, _busy, _held

BATCH = 50_000
#: the embed selection's DECLINED mark (app/engines/embed_select.py, app/engines/slice_scope.py)
DECLINED = embed_select.DECLINED
WINDOW = 200_000
#: a walk's readers at most (`readers`): the node profile's cores bound them further
READERS = 8
#: layer-1 rows in scope of a window of rowids: the rowid range answers it
#: (`+in_scope`: the scope index would filter the rest of the corpus)
_LAYER1 = ("SELECT rowid, uid, native_id, lang FROM documents "
           "WHERE rowid > ? AND rowid <= ? AND CAST(native_id AS INTEGER) < ? AND +in_scope = 1")
#: layer-1 rows degraded for their twin, with the twin's embed mark: a rowid
#: range, then primary-key reads
_SERVING = ("SELECT d.rowid, d.uid, d.native_id, d.lang, t.embed_done AS twin, t.fts_done AS twin_fts "
            "FROM documents d "
            "JOIN degraded g ON g.uid = d.uid JOIN documents t ON t.uid = g.by "
            "WHERE d.rowid > ? AND d.rowid <= ? AND CAST(d.native_id AS INTEGER) < ? "
            "AND +d.in_scope = ? AND g.why = ?")
#: degraded layer-1 rows whose twin the manifest does not hold: a rowid
#: range, then primary-key reads (the twin's absence by its unique uid)
_ORPHANED = ("SELECT d.rowid, d.uid, d.native_id, d.lang FROM documents d "
             "JOIN degraded g ON g.uid = d.uid LEFT JOIN documents t ON t.uid = g.by "
             "WHERE d.rowid > ? AND d.rowid <= ? AND CAST(d.native_id AS INTEGER) < ? "
             "AND +d.in_scope = ? AND g.why = ? AND t.uid IS NULL")
_BY_UID = ("embed_queue", "summaries", "doc_keys", "chunk_verification", "issues", "degraded")

__all__ = ["WritersBusy", "degrade", "retire", "main"]


@dataclass(frozen=True)
class Superseded:
    rowid: int
    uid: str
    book_id: int
    lang: str
    #: retired because its twin is declined, not embedded (counted apart)
    for_declined: bool = False


def twin_of(book_id: int) -> str:
    """The uid the dump layer gives an archive document's page."""
    lang, page, _ = decode_native_id(book_id)
    return f"wikipedia:{native_id_of(lang, page)}"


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


def _top(con) -> int:
    return con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0


def readers() -> int:
    """How many threads read a walk's windows: `READERS`, the machine's
    cores and the node profile's (app/store/cpu_limit.py), whichever is fewest;
    one at least — the pass runs on a stopped node, so a profile's pause
    slows it to one reader, never to none."""
    from app.store import cpu_limit
    return cpu_limit.cap(min(READERS, os.cpu_count() or 1), cpu_limit.current(), floor=1)


def _walk(col, top: int, read, *, window: int, workers: int, stop: threading.Event | None = None):
    """`read(con, lo, hi)` for each window of rowids up to `top`, yielded in
    rowid order, read by `workers` threads, each on its own read-only
    connection to the manifest. WAL: readers block neither each other nor
    the caller, who applies the windows already yielded (a window's writes
    touch only its own rows, so a window read ahead is never stale). At most
    two windows a reader are read ahead; once `stop` is set none is started,
    and those read ahead are dropped unyielded — a re-run reads them again.

    WHY (2026-12-14, the multi-threading rule): on wikipedia.next, 44 M rows,
    one thread read the revive walk in 11.0 min and the supersede walk in
    6.9 min. SQLite steps without the GIL (CPython's `sqlite3`), so the
    readers run side by side; the judging (the run's index, a lock per
    language) is small beside the read."""
    local = threading.local()
    opened: list = []
    guard = threading.Lock()

    def one(lo: int):
        con = getattr(local, "con", None)
        if con is None:
            con = db.read_only_connect(col)
            local.con = con
            with guard:
                opened.append(con)
        return read(con, lo, lo + window)

    los = iter(range(0, top, window))
    ahead: deque = deque()
    pool = ThreadPoolExecutor(max(1, workers), thread_name_prefix=f"supersede[{col.name}]")
    try:
        for lo in islice(los, max(1, workers) * 2):
            ahead.append(pool.submit(one, lo))
        while ahead:
            got = ahead.popleft().result()
            if stop is None or not stop.is_set():
                lo = next(los, None)
                if lo is not None:
                    ahead.append(pool.submit(one, lo))
            yield got
    finally:
        for f in ahead:
            f.cancel()
        pool.shutdown(wait=True)        # a started read ends with its window: seconds
        for con in opened:
            con.close()


def _row(r, lang: str | None = None) -> Superseded:
    nid = int(r["native_id"])
    return Superseded(int(r["rowid"]), r["uid"], nid, r["lang"] or lang or decode_native_id(nid)[0])


def judged(col, top: int, rule, *, window: int = WINDOW, workers: int = 1,
           stop: threading.Event | None = None):
    """`(revive, awaiting, superseded, kept)` per window of rowids, both
    questions of `degrade` asked of one window by one reader, so its pages
    are read from disk once:
      - among the degraded archive documents whose twin the manifest does
        not hold, `revive` are those the rule no longer supersedes — their
        page is not an article of the run, so no scan lists a twin (the 586
        of 2026-12-14, degraded under the rule that asked only whether the
        index listed the page) — and `awaiting` counts those it still
        supersedes, whose twin the next scan lists;
      - among the layer-1 rows in scope, `superseded` are those whose page
        the run holds as an article; `kept` counts the layer-1 documents in
        scope once the window is applied: the rest, and the revived."""
    def read(con, lo: int, hi: int):
        revive, awaiting = [], 0
        for r in con.execute(_ORPHANED, (lo, hi, DUMP_BASE, db.SCOPE_DEGRADED, SERVED_WHY)).fetchall():
            lang, page, _ = decode_native_id(int(r["native_id"]))
            if rule(lang, page):
                awaiting += 1
            else:
                revive.append(_row(r, lang))
        gone, kept = [], 0
        for r in con.execute(_LAYER1, (lo, hi, DUMP_BASE)).fetchall():
            lang, page, _ = decode_native_id(int(r["native_id"]))
            if rule(lang, page):
                gone.append(_row(r, lang))
            else:
                kept += 1
        return revive, awaiting, gone, kept + len(revive)
    yield from _walk(col, top, read, window=window, workers=workers, stop=stop)


def serving(col, top: int, *, declined_final: bool = False, window: int = WINDOW, workers: int = 1,
            stop: threading.Event | None = None):
    """`(retired, waiting, waiting_declined)` per window of rowids: the
    degraded archive documents whose twin is embedded — or declined, where
    `declined_final` says the selection's declines are its last word and the
    twin is text-indexed — how many still answer for theirs, and how many of
    those wait on a declined twin."""
    def read(con, lo: int, hi: int):
        got, waiting, on_declined = [], 0, 0
        for r in con.execute(_SERVING, (lo, hi, DUMP_BASE, db.SCOPE_DEGRADED, SERVED_WHY)).fetchall():
            if r["twin"] == 1:
                got.append(_row(r))
            elif r["twin"] == DECLINED and declined_final and r["twin_fts"] == 1:
                got.append(replace(_row(r), for_declined=True))
            else:
                waiting += 1
                on_declined += r["twin"] == DECLINED
        return got, waiting, on_declined
    yield from _walk(col, top, read, window=window, workers=workers, stop=stop)


def _refuse_below_7(col, plugin) -> None:
    if not getattr(plugin, "ARCHIVE_SUPERSEDED", False):
        raise SystemExit(f"{col.name} parses at wikipedia parser {plugin.PARSER_VERSION}: its layer 1 is "
                         f"its reading of these pages, and nothing is superseded (parser 7 only)")


def degrade(con, col, plugin, *, apply: bool = False, window: int = WINDOW,
            workers: int | None = None, stop: threading.Event | None = None, log=print) -> dict:
    """Counts: `revived` — degraded archive documents the rule no longer
    supersedes, put back in layer 1 (`db.revive`) — and `awaiting` (degraded,
    twin not listed yet, still superseded); `superseded` found (and, applied,
    degraded for their twin) and `kept` (layer 1 at parser 7 once applied,
    the revived included, dry or not); `interrupted` when `stop` ended it at
    a window boundary. One walk asks both questions of each window
    (`judged`), `workers` threads reading (`readers()` when None); each
    window is applied in one transaction. Deletes nothing."""
    _refuse_below_7(col, plugin)
    t0 = time.monotonic()
    workers = readers() if workers is None else workers
    rule = plugin._superseded(dumps_of(col))
    total: Counter = Counter()
    log(f"{col.name}: archive-layer documents whose page the dump run holds as an article, degraded "
        f"for their twin (vectors kept); degraded ones with no twin whose page it does not, put back "
        f"in layer 1 — {workers} reader(s){'' if apply else '  [DRY RUN]'}")
    walk = judged(col, _top(con), rule, window=window, workers=workers, stop=stop)
    try:
        interrupted = _apply_judged(con, walk, total, apply=apply, stop=stop, t0=t0, log=log)
    finally:
        walk.close()
    out = {k: total[k] for k in ("revived", "awaiting", "superseded", "kept")} | {"interrupted": interrupted}
    log(f"{'interrupted at a window boundary; a re-run takes the rest' if interrupted else 'done'}: "
        f"{out}  [{(time.monotonic() - t0) / 60:.1f} min]")
    return out


#: a walk that changes nothing still says where it is, this often
SAY_EVERY_S = 60.0


def _apply_judged(con, walk, total: Counter, *, apply: bool, stop, t0: float, log) -> bool:
    """Each judged window counted and, applied, written in one transaction;
    True when `stop` ended the walk."""
    said = t0
    for revive, awaiting, gone, kept in walk:
        total["revived"] += len(revive)
        total["awaiting"] += awaiting
        total["superseded"] += len(gone)
        total["kept"] += kept
        if apply and (revive or gone):
            now = int(time.time())
            con.execute("BEGIN IMMEDIATE")
            try:
                for t in revive:
                    db.revive(con, t.uid, at=now)
                for t in gone:
                    db.degrade(con, t.uid, twin_of(t.book_id), SERVED_WHY, at=now)
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
        if revive or gone or time.monotonic() - said >= SAY_EVERY_S:
            said = time.monotonic()
            log(f"  {total['revived']:,} {'revived' if apply else 'would be revived'}, "
                f"{total['awaiting']:,} awaiting their twin, {total['superseded']:,} superseded"
                f"{'' if apply else ' (would be degraded)'}, {total['kept']:,} kept in layer 1  "
                f"[{(said - t0) / 60:.1f} min]")
        if stop is not None and stop.is_set():
            return True
    return False


def replan(root, name: str, *, log=print) -> bool:
    """A records build staged before the scope changed is planned afresh:
    its plan (app/pack/build.py, pass 1) lists the documents in scope when it
    was walked, and a resumed build never walks it again — a revived document
    would be left out of the records, a newly degraded one built beside its
    twin. Its parts were never promoted; the next `hold records build` cuts
    them again, an unchanged part byte-identical (app/hold/records.py does
    the same for a build started to another cutoff). True when one was."""
    from app.hold import records as hold_records
    from app.pack import build as pack_build
    staging = hold_records._paths(root, name)[2]
    if not (staging / pack_build.BUILD_DIR).is_dir():
        return False
    pack_build.clean_build_state(staging)
    log(f"{name}: the records build staged before this change is planned afresh on its next run")
    return True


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


def retire(con, col, plugin, *, apply: bool = False, batch: int = BATCH, window: int = WINDOW,
           workers: int | None = None, stop: threading.Event | None = None, log=print) -> dict:
    """Counts: `removed` (or, dry, that would be) — the degraded archive
    documents whose twin is embedded or finally declined — and of them
    `declined_removed`; `waiting` (still answering for a twin), of them
    `waiting_declined` (on a declined twin, and `declined_not_final` says
    why); the entries each index held for the removed, all and `declined_*`;
    `interrupted` when `stop` ended it at a batch boundary."""
    _refuse_below_7(col, plugin)
    t0 = time.monotonic()
    workers = readers() if workers is None else workers
    not_final = embed_select.declines_final(con, col)
    log(f"{col.name}: degraded archive documents whose dump twin is embedded or declined — {workers} "
        f"reader(s){'' if apply else '  [DRY RUN]'}")
    log("  declined twins: " + (f"NOT retired yet — {not_final}" if not_final else
                                "final (the selection has caught up, nothing waits for a length)"))
    vectors = layer1_vectors(col)
    log(f"  vector table: {vectors.size:,} layer-1 document(s) with vectors  [{time.monotonic() - t0:.0f} s]")
    total: Counter = Counter()
    pending: list[Superseded] = []
    interrupted = False

    def take(part: list[Superseded]) -> None:
        total.update(_remove(con, col, [t for t in part if not t.for_declined], vectors, apply=apply))
        declined = _remove(con, col, [t for t in part if t.for_declined], vectors, apply=apply)
        total.update(declined)
        total.update({f"declined_{k}": v for k, v in declined.items()})
        log(f"  {total['removed']:,} {'removed' if apply else 'would be removed'} "
            f"({total['declined_removed']:,} for a declined twin), {total['waiting']:,} waiting for their "
            f"twin ({total['waiting_declined']:,} on a declined one); entries: text {total['text_entries']:,}, "
            f"catalogue {total['catalogue_entries']:,}, vectors {total['with_vectors']:,} "
            f"({total['declined_with_vectors']:,} of a declined twin's page)  "
            f"[{(time.monotonic() - t0) / 60:.1f} min]")

    walk = serving(col, _top(con), declined_final=not_final is None, window=window, workers=workers,
                   stop=stop)
    try:
        for got, waiting, on_declined in walk:
            total["waiting"] += waiting
            total["waiting_declined"] += on_declined
            pending.extend(got)
            while len(pending) >= batch and not interrupted:
                take(pending[:batch])
                pending = pending[batch:]
                interrupted = stop is not None and stop.is_set()
            # the walk starts no window once stopped: what it read ahead is
            # not taken either, and the pass says it was interrupted
            if interrupted or (stop is not None and stop.is_set()):
                interrupted = True
                break
    finally:
        walk.close()
    if not interrupted and pending:
        take(pending)
    if apply:
        fts.close_all()
        catalog.close_all()
    out = dict(total) | {"interrupted": interrupted, "declined_not_final": not_final}
    for k in ("removed", "waiting", "waiting_declined", "text_entries", "catalogue_entries", "with_vectors"):
        out.setdefault(k, 0)
    for k in ("removed", "text_entries", "catalogue_entries", "with_vectors"):
        out.setdefault(f"declined_{k}", 0)
    log(f"{'interrupted at a batch boundary; a re-run takes the rest' if interrupted else 'done'}: "
        f"{out['removed']:,} {'removed' if apply else 'would be removed'} ({out['declined_removed']:,} for a "
        f"declined twin, vectors {out['declined_with_vectors']:,}), {out['waiting']:,} waiting "
        f"({out['waiting_declined']:,} on a declined twin)")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collection", required=True)
    ap.add_argument("--batch", type=int, default=BATCH)
    ap.add_argument("--retire", action="store_true",
                    help="remove the degraded archive documents whose twin is embedded or finally declined "
                         "(a deletion)")
    ap.add_argument("--apply", action="store_true", help="write; without it, count and write nothing")
    ap.add_argument("--scan", action="store_true",
                    help="after degrading, scan once at parser 7 (the pages now read from the dump)")
    args = ap.parse_args(argv)
    loaded = collections_mod.load_all(skip_unreadable=True)
    cols = loaded[0] if isinstance(loaded, tuple) else loaded
    col = next((c for c in cols if c.name == args.collection), None)
    if col is None:
        raise SystemExit(f"no such collection: {args.collection!r}")
    if col.plugin != "wikipedia":
        raise SystemExit(f"{col.name} is a {col.plugin!r} collection, not wikipedia")
    from app.engines import licensing        # invariant 9: the collection's data is used
    licensing.require_ack_or_exit(col, use="its manifest and indexes are rewritten")
    plugin = col.plugin_instance()
    lock = None
    if args.apply:
        from app.surfaces import louise
        from app.node import node_create
        from app.hold import lock as lock_mod
        try:
            lock = lock_mod.take(lock_mod.state_dir(node_create._default_root(), col.name), col.name,
                                 "tools.wikipedia_supersede")
        except lock_mod.Held as e:
            print(f"wikipedia_supersede: {e}", file=sys.stderr)
            return e.exit_code
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        con = db.connect(collection=col)
        if args.retire:
            out = retire(con, col, plugin, apply=args.apply, batch=args.batch, stop=stop)
        else:
            out = degrade(con, col, plugin, apply=args.apply, stop=stop)
            if args.apply and (out["revived"] or out["superseded"]):
                from app.surfaces import louise
                from app.node import node_create
                replan(node_create._default_root(), col.name)
            if args.apply and args.scan and not out["interrupted"]:
                from app.engines import discovery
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
