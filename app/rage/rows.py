"""THE BATCHED ROW READ, made once for every collection (operator, 2026-12-09:
"Add batched read to RAG"; RAGE's ingestion rule, app/rage/scan.py: what more
than one collection does is built once, and a second copy is a defect).

A pass that decides per item from that item's row reads the rows of a whole
batch at once: SORTED windows of `AT_ONCE` keys by `key IN (...)`, the key's
index walked in order, never one point read per item. The rows are the same,
so every decision taken from them is.

Paid for: wikidata's scan at 26k refs/min (München, 2026-12-09 07:57Z), its
top stack the per-ref `SELECT ... WHERE uid=?` in discovery's `_apply_batch`,
the uid index cold on the HDD pool after a restart, every read a seek.
Measured warm: 4.7 → 2.4 ms per 2000 refs (6d4ffd21, tests/test_discovery_rows_at_once.py).

STANDARD, named: the SQL `IN` list over a B-tree index, read in key order —
what SQLite's planner does with `col IN (...)` (one index probe per value,
in sorted order, the next leaf usually the page just read). Not adopted: a
temporary table joined to the manifest (`carray`/a temp table of keys) — it
would pay when a batch's keys exceed SQLite's bound-parameter limit (32,766
since 3.32), which a window of 500 never nears.
"""
from __future__ import annotations

import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable

#: keys asked for at once — a page of the index per few hundred is what is
#: gained, far under SQLite's bound-parameter limit
AT_ONCE = 500

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _ident(name: str) -> str:
    """Table and column names are the code's constants, never data: refuse
    anything that is not a bare identifier rather than quote it."""
    if not _NAME.match(name):
        raise ValueError(f"not an identifier: {name!r}")
    return name


def by_key(con, table: str, key: str, cols: Iterable[str], keys: Iterable[Any], *,
           readers: "Readers | None" = None) -> dict[Any, Any]:
    """Every key's row of `table` (the `key` column first, then `cols`), None
    where it has none, read in sorted windows of AT_ONCE. A key named twice
    is read once. The connection's row factory decides what a row is.
    `readers`: the windows read at once on its threads, each on its own
    read-only connection (`Readers`) — the same rows."""
    cols = [_ident(c) for c in cols]
    table, key = _ident(table), _ident(key)
    keys = list(keys)
    out: dict[Any, Any] = dict.fromkeys(keys)
    todo = sorted(set(keys))
    sql = f"SELECT {key},{','.join(cols)} FROM {table} WHERE {key} IN "
    # with readers, smaller windows: a batch of 2,000 refs is 16 reads in
    # flight on READERS threads, not 4
    size = AT_ONCE if readers is None else READER_WINDOW
    windows = [todo[i:i + size] for i in range(0, len(todo), size)]

    def read(c, window):
        return c.execute(sql + f"({','.join('?' * len(window))})", window).fetchall()
    if readers is not None and len(windows) > 1:
        got = readers.map(read, windows)
    else:
        got = (read(con, w) for w in windows)
    for rows_ in got:
        for r in rows_:
            out[r[0]] = r
    return out


#: windows read at once (`Readers`): a manifest far larger than the page
#: cache answers each row with a read from the drive, one at a time on one
#: thread — latency, not bandwidth
READERS = 8
#: keys a window asks for when the windows are read at once
READER_WINDOW = 125


class Readers:
    """THE WINDOWS OF A BATCH READ AT ONCE (2026-12-18, München's py-spy of
    wikidata's rescan: 72 % of the scan thread in `by_key`, the 35.7 GB
    manifest read ~2,800 times a second at 1-6 ms each on one thread, ~330
    refs/s). `READERS` threads, each with its own read-only connection to
    the database file (WAL: readers never block the writer nor each other;
    sqlite3 lets the GIL go while it reads), so the drive sees a queue of
    reads instead of one. Each window is one statement, as on one connection.
    STANDARD: a thread pool over independent SQLite read connections, what
    SQLite's own docs give for concurrent readers under WAL."""

    def __init__(self, path: str, row_factory=None, threads: int = READERS):
        self.path, self.row_factory = path, row_factory
        self._local = threading.local()
        self._pool = ThreadPoolExecutor(max_workers=threads, thread_name_prefix="rows-read")

    def _con(self):
        c = getattr(self._local, "con", None)
        if c is None:
            c = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
            c.execute("PRAGMA busy_timeout=30000")
            if self.row_factory is not None:
                c.row_factory = self.row_factory
            self._local.con = c
        return c

    def map(self, fn, windows):
        return self._pool.map(lambda w: fn(self._con(), w), windows)

    def close(self) -> None:
        self._pool.shutdown(wait=True)


_readers: dict[str, Readers] = {}
_readers_lock = threading.Lock()


def readers_for(con) -> "Readers | None":
    """The process's `Readers` for `con`'s database file, made once; None
    for a database with no file (in memory)."""
    try:
        path = next((r[2] for r in con.execute("PRAGMA database_list").fetchall() if r[1] == "main"), "")
    except sqlite3.Error:
        return None
    if not path:
        return None
    with _readers_lock:
        got = _readers.get(path)
        if got is None:
            got = _readers[path] = Readers(path, getattr(con, "row_factory", None))
        return got
