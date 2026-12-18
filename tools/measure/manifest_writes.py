"""DIAGNOSTIC: what a discovery batch's writes cost on a live manifest, and
which of two knobs would cut it (München's whole-worker py-spy, 2026-12-18:
the wikidata rescan's thread spends ~66 % in discovery.py's write loop, about
0.75 ms an UPDATE, after the batched read stopped being the top cost).

  python tools/measure/manifest_writes.py MANIFEST [-n 2000] [--offset ROWID]
      [--cache-mib 0,256] [--order uid,rowid] [--repeat 3]

Takes `-n` consecutive rows of `documents` from rowid `--offset` (a scan
batch walks the dump in order, and the rows were inserted in that order),
and runs the relocated branch's UPDATE on each — `path` set to the value it
already has, `updated_at` likewise — inside `BEGIN IMMEDIATE`, then ROLLS
BACK. Nothing is changed; the write lock is held for the length of one
variant, as a scan batch holds it. Variants: the connection's `cache_size`
(0 = SQLite's default) and the order the statements are sent in (`uid`: the
order given, as the scan does; `rowid`: sorted by rowid, keyed `WHERE
rowid=?`). Each variant reads the rows first (as the batched read would),
so the cost measured is the writes', warm.

One JSON object on stdout: per variant, the seconds and ms per UPDATE of
each repeat."""
from __future__ import annotations

import argparse
import json
import sqlite3
import time


def sample(con: sqlite3.Connection, n: int, offset: int) -> list[tuple[int, str, str | None, int | None]]:
    return con.execute("SELECT rowid, uid, path, updated_at FROM documents WHERE rowid >= ? "
                       "ORDER BY rowid LIMIT ?", (offset, n)).fetchall()


def run_variant(path: str, rows: list, *, cache_mib: int, order: str) -> float:
    con = sqlite3.connect(path, isolation_level=None)
    try:
        con.execute("PRAGMA busy_timeout=60000")
        if cache_mib:
            con.execute(f"PRAGMA cache_size=-{cache_mib * 1024}")
        uids = [r[1] for r in rows]
        for i in range(0, len(uids), 500):           # warm, as the batched read leaves it
            w = uids[i:i + 500]
            con.execute(f"SELECT uid, path FROM documents WHERE uid IN ({','.join('?' * len(w))})", w).fetchall()
        if order == "rowid":
            stmts = [("UPDATE documents SET path=?, updated_at=? WHERE rowid=?", (p, u, rid))
                     for rid, _, p, u in sorted(rows)]
        else:
            stmts = [("UPDATE documents SET path=?, updated_at=? WHERE uid=?", (p, u, uid))
                     for _, uid, p, u in rows]
        con.execute("BEGIN IMMEDIATE")
        try:
            t = time.perf_counter()
            for sql, params in stmts:
                con.execute(sql, params)
            return time.perf_counter() - t
        finally:
            con.execute("ROLLBACK")
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("manifest")
    ap.add_argument("-n", type=int, default=2000)
    ap.add_argument("--offset", type=int, default=1)
    ap.add_argument("--cache-mib", default="0,256")
    ap.add_argument("--order", default="uid,rowid")
    ap.add_argument("--repeat", type=int, default=3)
    a = ap.parse_args(argv)
    ro = sqlite3.connect(f"file:{a.manifest}?mode=ro", uri=True)
    try:
        rows = sample(ro, a.n, a.offset)
    finally:
        ro.close()
    out: dict = {"manifest": a.manifest, "rows": len(rows), "offset": a.offset, "variants": []}
    for cache in (int(x) for x in a.cache_mib.split(",")):
        for order in a.order.split(","):
            secs = [run_variant(a.manifest, rows, cache_mib=cache, order=order) for _ in range(a.repeat)]
            out["variants"].append({"cache_mib": cache, "order": order, "seconds": [round(s, 3) for s in secs],
                                    "ms_per_update": [round(1000 * s / max(1, len(rows)), 3) for s in secs]})
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
