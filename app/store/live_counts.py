"""LIVE COUNTS (operator, 2026-12-07: "Can't the parsing update a fucking
counter???", then "B, do it now"): a collection's total, in-scope, parsed,
indexed and embedded documents, current at every write, without a scan.

THE STANDARD: SQL triggers maintaining an aggregate — the materialised count
every database textbook gives — in the same transaction as the write that
changes it (app/store/db.py SCHEMA, `live_counts` and its three triggers). Nothing
that writes `documents` needs to know: the parser, the indexer, the encoder,
bundle imports and resets are all counted.

THE BASE. The triggers count DELTAS from the moment the row exists; a full
scan (web.py's, every interval) sets the BASE: in ONE read snapshot it reads
the deltas d0 and counts S, and the base becomes S − d0, so `base + delta`
is exact at every later moment — no write lock held for the scan, the
worker never waits for it. Each later scan rebases, which also corrects any
drift (there should be none). Until the first scan lands, `read` gives None
and the card shows the scan's stored counts, as before.
"""
from __future__ import annotations

import time

#: the count keys, as the full scan names them (app/hold/status.py full_scan_sql)
KEYS = (("total", "total"), ("in_scope", "in_scope"), ("rdf_done", "rdf"),
        ("fts_done", "fts"), ("embed_done", "embed"))


def ensure(con) -> None:
    """The row the triggers write, created where it is not (a short write)."""
    if con.execute("SELECT 1 FROM live_counts WHERE id=1").fetchone() is None:
        con.execute("BEGIN IMMEDIATE")
        try:
            con.execute("INSERT OR IGNORE INTO live_counts(id) VALUES(1)")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise


def deltas(con) -> dict[str, int] | None:
    row = con.execute("SELECT * FROM live_counts WHERE id=1").fetchone()
    if row is None:
        return None
    return {key: int(row[f"d_{col}"]) for key, col in KEYS}


def rebase(con, scanned: dict, at_scan: dict[str, int]) -> None:
    """The base from a scan: `scanned` counted in the same read snapshot as
    `at_scan`, the deltas then. A short BEGIN IMMEDIATE write."""
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("UPDATE live_counts SET " + ", ".join(f"b_{col}=?" for _k, col in KEYS)
                    + ", based_at=? WHERE id=1",
                    [int(scanned.get(key) or 0) - at_scan[key] for key, _c in KEYS] + [time.time()])
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def read(con) -> dict[str, int] | None:
    """{total, in_scope, rdf_done, fts_done, embed_done} as of now, or None
    before a scan has set the base. One row."""
    try:
        row = con.execute("SELECT * FROM live_counts WHERE id=1").fetchone()
    except Exception:   # noqa: BLE001 — no table (an older manifest read-only): none
        return None
    if row is None or row["b_total"] is None:
        return None
    return {key: int(row[f"b_{col}"]) + int(row[f"d_{col}"]) for key, col in KEYS}
