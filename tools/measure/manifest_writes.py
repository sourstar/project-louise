"""DIAGNOSTIC: what a discovery batch's writes cost on a live manifest, and
which of two knobs would cut it (München's whole-worker py-spy, 2026-12-18:
the wikidata rescan's thread spends ~66 % in discovery.py's write loop, about
0.75 ms an UPDATE, after the batched read stopped being the top cost).

  python tools/measure/manifest_writes.py MANIFEST [-n 2000] [--offset ROWID]
      [--cache-mib 0,256] [--order uid,rowid] [--kind relocated,changed]
      [--warm self,other,none] [--repeat 3]

Takes `-n` consecutive rows of `documents` from rowid `--offset` (a scan
batch walks the dump in order, and the rows were inserted in that order),
and runs discovery's UPDATE on each — `relocated` (the locator rewritten to a
value of the same length) or `changed` (every stage mark reset, a new
txt_hash) — inside `BEGIN IMMEDIATE`, then ROLLS
BACK. Nothing is changed; the write lock is held for the length of one
variant, as a scan batch holds it. Variants: the connection's `cache_size`
(0 = SQLite's default) and the order the statements are sent in (`uid`: the
order given, as the scan does; `rowid`: sorted by rowid, keyed `WHERE
rowid=?`). Each variant reads the rows first (as the batched read would),
`--warm`: the rows read first on the WRITER's own connection (`self`),
on a SEPARATE connection as the live scan's reader threads do since
8696eeb4 (`other`: the writer's page cache stays cold, the OS cache warm),
or not at all (`none`).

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


def run_variant(path: str, rows: list, *, cache_mib: int, order: str, kind: str = "relocated", warm: str = "self") -> float:
    con = sqlite3.connect(path, isolation_level=None)
    try:
        con.execute("PRAGMA busy_timeout=60000")
        if cache_mib:
            con.execute(f"PRAGMA cache_size=-{cache_mib * 1024}")
        uids = [r[1] for r in rows]
        reader = con if warm == "self" else sqlite3.connect(f"file:{path}?mode=ro", uri=True) if warm == "other" else None
        if reader is not None:
            for i in range(0, len(uids), 500):           # warm, as the batched read leaves it
                w = uids[i:i + 500]
                reader.execute(f"SELECT uid, path FROM documents WHERE uid IN ({','.join('?' * len(w))})", w).fetchall()
            if reader is not con:
                reader.close()
        # `relocated`: the locator rewritten (to a value of the same length,
        # as 20261012 -> 20261123); `changed`: the changed branch's columns —
        # every stage mark reset (idx_documents_scope moves) and a new txt_hash
        sets = {"relocated": "path=?, updated_at=updated_at+1",
                "changed": "path=?, txt_hash='x'||coalesce(txt_hash,''), rdf_done=0, fts_done=0, "
                           "embed_done=0, summary_done=0, error=NULL, retries=0, updated_at=updated_at+1"}[kind]
        def moved(p):
            return None if p is None else p[:-1] + ("#" if p[-1:] != "#" else "@")
        key = sorted(rows) if order == "rowid" else rows
        col = "rowid" if order == "rowid" else "uid"
        stmts = [(f"UPDATE documents SET {sets} WHERE {col}=?", (moved(p), rid if order == "rowid" else uid))
                 for rid, uid, p, _ in key]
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
    ap.add_argument("--kind", default="relocated,changed")
    ap.add_argument("--warm", default="self,other,none")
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
          for kind in a.kind.split(","):
           for warm in a.warm.split(","):
            secs = [run_variant(a.manifest, rows, cache_mib=cache, order=order, kind=kind, warm=warm)
                    for _ in range(a.repeat)]
            out["variants"].append({"cache_mib": cache, "order": order, "kind": kind, "warm": warm, "seconds": [round(s, 3) for s in secs],
                                    "ms_per_update": [round(1000 * s / max(1, len(rows)), 3) for s in secs]})
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
