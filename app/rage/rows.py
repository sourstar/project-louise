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


def by_key(con, table: str, key: str, cols: Iterable[str], keys: Iterable[Any]) -> dict[Any, Any]:
    """Every key's row of `table` (the `key` column first, then `cols`), None
    where it has none, read in sorted windows of AT_ONCE. A key named twice
    is read once. The connection's row factory decides what a row is."""
    cols = [_ident(c) for c in cols]
    table, key = _ident(table), _ident(key)
    keys = list(keys)
    out: dict[Any, Any] = dict.fromkeys(keys)
    todo = sorted(set(keys))
    sql = f"SELECT {key},{','.join(cols)} FROM {table} WHERE {key} IN "
    for i in range(0, len(todo), AT_ONCE):
        window = todo[i:i + AT_ONCE]
        for r in con.execute(sql + f"({','.join('?' * len(window))})", window):
            out[r[0]] = r
    return out
