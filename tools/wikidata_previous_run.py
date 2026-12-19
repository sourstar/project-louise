"""Wikidata's 2026-11 update, repaired: every entity's row points back at
the line its record was parsed from, so the next scan judges it by content.

WHY THIS EXISTS (2026-12-18, the probe of München's on three of the 5,067
records failing their family slice). Wikidata's refs carry no (mtime, size)
and a dump the scan cursor never saw gives no word, so the scan of 12-10
read every entity of the 20261123 dump as RELOCATED (app/engines/discovery.py,
before 91b8479d): its path moved to the new dump, its txt_hash (NULL) and
every stage mark kept, never hashed. The update's records build then took
the 20261012 line (`txt_hash` NULL is no evidence) and placed it by the
20261123 family code. Every entity edited between the two dumps is stale in
the 2026-11 SHARD, its text index and its vectors; those whose family
moved are the ones the records check sees.

WHAT IT DOES. For every manifest row the previous run's pack holds (its
chunk files' index columns; the dump file itself may be gone) and whose path names
another dump: `path` back to the previous run's locator (`<dump>#<index>`),
nothing else. Rows the previous run does not hold (entities new in the next
dump, parsed from it) are left. Then the scan cursor is cleared
(`cursor.clear`, the Library's rescan): the next scan walks the next dump
again and, with 91b8479d, looks at every row whose locator moved — hashes
the next dump's line and the previous one (`_held_hash`, wikidata's
ORIGIN_MOVES_ALONE): the same bytes are relocated with every mark kept
(RULE 1), changed ones are reset and parsed again. That is the scan of 12-10
as the book makes it, and nothing more is recomputed.

Writes the manifest's `path` only; deletes nothing. Resumable: a row
already at the previous run is skipped, a stop finishes the group in hand
(one pack chunk file, one BEGIN IMMEDIATE) and
exits 130. The cursor is cleared only once every group is done.

Usage:
  python -m tools.wikidata_previous_run --collection wikidata --previous 20261012 [--apply]
"""
from __future__ import annotations

import argparse
import signal
import sqlite3
import sys
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path

from app.engines import collections as collections_mod
from app.store import db
from app.plugins import cursor
from app.plugins.wikidata import pack
from app.plugins.wikidata.source import _LOCATOR_SEP, split_locator

#: primary-key reads per statement
IN_BATCH = 500


def previous_dump(col, run: str) -> Path:
    """The previous run's dump PATH, by name — the file itself may be gone
    (München, 2026-12-18: the update's old-run unlinked
    wikidata-20261012-all.json.bz2 and left its pack): what is read is its
    pack (`pack.line`, `pack.chunk_files`), which never opens the dump. The
    path the pack's meta says is complete, bz2 first."""
    d = Path(col.corpus_dir) / "wikidatawiki" / "entities" / run
    for z in ("bz2", "gz"):
        dump = d / f"wikidata-{run}-all.json.{z}"
        if (pack.read_meta(dump) or {}).get("complete"):
            return dump
    raise SystemExit(f"{col.name}: no complete pack of run {run} under {d} (looked for its .bz2 and .gz)")


def chunk_moves(manifest: str, source: str, dump: Path, path: Path) -> tuple[list, Counter]:
    """One chunk file of the previous pack, READ: its index columns (no line,
    no entity table: that one is keyed on the dump file's stat, gone with
    it), each entity's row by its uid on this thread's own read-only
    connection, and the moves — (new path, uid, old path) — for the rows
    whose path names another dump. Counts `already` (at `dump`), `absent`,
    `no_path`."""
    n: Counter = Counter()
    t = pack.index_columns(path)
    want = {f"{source}:{k}": f"{dump}{_LOCATOR_SEP}{int(i)}"
            for k, i in zip(t.column("native_id").to_pylist(), t.column("index").to_pylist())}
    uids = list(want)
    moves: list[tuple[str, str, str]] = []
    con = sqlite3.connect(f"file:{manifest}?mode=ro", uri=True)
    try:
        for i in range(0, len(uids), IN_BATCH):
            part = uids[i:i + IN_BATCH]
            held = dict(con.execute(
                f"SELECT uid, path FROM documents WHERE uid IN ({','.join('?' * len(part))})", part))
            n["absent"] += len(part) - len(held)
            for uid, at_path in held.items():
                try:
                    at, _index = split_locator(at_path or "")
                except ValueError:
                    n["no_path"] += 1
                    continue
                if at == dump:
                    n["already"] += 1
                else:
                    moves.append((want[uid], uid, at_path))
    finally:
        con.close()
    return moves, n


def write_moves(con, moves: list) -> None:
    """The writer: one chunk file's moves, one BEGIN IMMEDIATE. The path read
    is the guard: a row the worker moved meanwhile is left."""
    if not moves:
        return
    con.execute("BEGIN IMMEDIATE")
    try:
        con.executemany("UPDATE documents SET path=? WHERE uid=? AND path=?", moves)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def readers() -> int:
    """READ ON THREADS (CLAUDE.md, multi-threading is a must): sqlite3 and
    Arrow let the GIL go in their reads. The dry run of 2026-12-18 on one
    thread: 2,941 s for 121.9 M entities. The node profile's cores, 8 at most."""
    from app.engines import parallel
    return max(1, min(8, parallel.processes()))


def run(col, previous: str, *, apply: bool, stop: threading.Event | None = None, log=print,
        workers: int | None = None) -> dict:
    dump = previous_dump(col, previous)
    source = col.plugin_instance().source_id
    files = pack.chunk_files(dump)
    manifest = str(Path(col.manifest_path))
    workers = workers or readers()
    con = db.connect(collection=col) if apply else None
    total: Counter = Counter()
    t0 = time.monotonic()
    interrupted = False
    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            pending: deque = deque()
            it = iter(files)
            for f in islice(it, 2 * workers):
                pending.append(ex.submit(chunk_moves, manifest, source, dump, f))
            g = 0
            while pending:
                moves, n = pending.popleft().result()
                if apply:
                    write_moves(con, moves)
                total.update(n)
                total["repointed"] += len(moves)
                g += 1
                if g % 10 == 0:
                    log(f"[wikidata_previous_run] {col.name}: {g} of {len(files)} chunk file(s): "
                        f"{dict(total)} ({time.monotonic() - t0:.0f} s, {workers} readers)")
                if stop is not None and stop.is_set():
                    interrupted = True
                    for fut in pending:
                        fut.cancel()
                    break
                nxt = next(it, None)
                if nxt is not None:
                    pending.append(ex.submit(chunk_moves, manifest, source, dump, nxt))
    finally:
        if con is not None:
            con.close()
    cleared = False
    if apply and not interrupted:
        cleared = cursor.clear(Path(col.manifest_path).parent, col.plugin)
    out = {"collection": col.name, "previous": str(dump), "apply": apply, "interrupted": interrupted,
           "cursor_cleared": cleared, "secs": round(time.monotonic() - t0), **dict(total)}
    log(f"[wikidata_previous_run] {out}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collection", required=True)
    ap.add_argument("--previous", required=True, metavar="YYYYMMDD", help="the run the records were parsed from")
    ap.add_argument("--apply", action="store_true", help="write; without it, count and write nothing")
    a = ap.parse_args(argv)
    col = collections_mod.by_name(a.collection)
    if col is None:
        raise SystemExit(f"no such collection: {a.collection!r}")
    if col.plugin != "wikidata":
        raise SystemExit(f"{col.name} is a {col.plugin!r} collection, not wikidata")
    lock = None
    if a.apply:
        from app.node import node_create
        from app.hold import lock as lock_mod
        try:
            lock = lock_mod.take(lock_mod.state_dir(node_create._default_root(), col.name), col.name,
                                 "tools.wikidata_previous_run")
        except lock_mod.Held as e:
            print(f"wikidata_previous_run: {e}", file=sys.stderr)
            return e.exit_code
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        out = run(col, a.previous, apply=a.apply, stop=stop)
    finally:
        if lock is not None:
            lock.release()
    return 130 if out["interrupted"] else 0


if __name__ == "__main__":
    sys.exit(main())
