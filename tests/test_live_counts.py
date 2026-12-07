"""LIVE COUNTS (app/live_counts.py; operator, 2026-12-07: "Can't the parsing
update a counter?", "B, do it now"): the triggers keep total, in scope,
parsed, indexed and embedded exact at every write, whatever writes them;
a scan in one snapshot with the deltas sets the base."""
from __future__ import annotations

import time

from app import collections as collections_mod, db, live_counts, status


def _collection(tmp_path):
    return collections_mod.Collection(
        name="c", plugin="gutenberg", profile=None, embed_mode_default=None, corpus_dir=tmp_path / "corpus",
        manifest_path=tmp_path / "m" / "manifest.sqlite", fts_dir=tmp_path / "m" / "fts",
        lance_dir=tmp_path / "m" / "lancedb")


def _scan(con) -> dict:
    sql, params = status.full_scan_sql([])
    row = con.execute(sql, params).fetchone()
    return {k: row[k] or 0 for k, _c in live_counts.KEYS}


def _add(con, n, start=0):
    for i in range(start, start + n):
        con.execute("INSERT INTO documents(uid,source,native_id,path,updated_at) VALUES(?,?,?,?,?)",
                    (f"g:{i}", "g", str(i), f"/x/{i}", int(time.time())))


def test_the_counts_follow_every_write_after_one_scan_sets_the_base(tmp_path):
    con = db.connect(_collection(tmp_path))
    _add(con, 10)
    assert live_counts.read(con) is None, "no row, no base: the scan's counts, as before"
    live_counts.ensure(con)
    con.execute("UPDATE documents SET rdf_done=1 WHERE CAST(native_id AS INTEGER) < 4")
    con.execute("BEGIN")
    at = live_counts.deltas(con)
    scanned = _scan(con)
    con.execute("COMMIT")
    live_counts.rebase(con, scanned, at)
    assert live_counts.read(con) == scanned
    # the writes every stage makes, and resets, and new and removed documents
    con.execute("UPDATE documents SET rdf_done=1 WHERE native_id IN ('5','6')")
    con.execute("UPDATE documents SET fts_done=1, chunks=3 WHERE rdf_done=1")
    con.execute("UPDATE documents SET embed_done=1 WHERE native_id='0'")
    con.execute("UPDATE documents SET in_scope=0 WHERE native_id='1'")
    con.execute("UPDATE documents SET fts_done=0 WHERE native_id='2'")
    con.execute("UPDATE documents SET updated_at=1")              # no counted column: no change
    _add(con, 3, start=100)
    con.execute("DELETE FROM documents WHERE native_id='3'")
    con.execute("INSERT INTO documents(uid,source,native_id,path,updated_at) VALUES('g:0','g','0','/x/0',1) "
                "ON CONFLICT(uid) DO UPDATE SET rdf_done=0,fts_done=0,embed_done=0")   # discovery's re-add
    assert live_counts.read(con) == _scan(con), "exact, with no scan since the base"


def test_a_write_during_the_scan_is_counted_once(tmp_path):
    """The base is the scan minus the deltas of the SAME snapshot: a write
    committed while the scan runs is in the deltas, never in both."""
    c = _collection(tmp_path)
    con = db.connect(c)
    _add(con, 5)
    live_counts.ensure(con)
    other = db.connect(c)
    con.execute("BEGIN")
    at = live_counts.deltas(con)
    other.execute("UPDATE documents SET rdf_done=1 WHERE native_id='4'")    # committed mid-scan
    scanned = _scan(con)
    con.execute("COMMIT")
    live_counts.rebase(con, scanned, at)
    assert live_counts.read(con)["rdf_done"] == 1 == _scan(con)["rdf_done"]


def test_the_card_reads_the_live_counts_over_the_scans(tmp_path, monkeypatch):
    from app import web
    c = _collection(tmp_path)
    con = db.connect(c)
    _add(con, 3)
    live_counts.ensure(con)
    con.execute("BEGIN")
    at = live_counts.deltas(con)
    scanned = _scan(con)
    con.execute("COMMIT")
    live_counts.rebase(con, scanned, at)
    con.execute("UPDATE documents SET rdf_done=1")
    monkeypatch.setattr(web, "_scanned_counts", lambda collection: ({"total": 3, "rdf_done": 0, "blocked": 7}, 900.0))
    counts, age = web._document_counts(c)
    assert counts["rdf_done"] == 3 and counts["blocked"] == 7 and age == 900.0


def test_the_card_reads_them_read_only_without_the_schema_script(tmp_path, monkeypatch):
    """One row on every card of every Library render: `read_only_connect`,
    never `connect` (its schema script and migrations on each call)."""
    from app import web
    c = _collection(tmp_path)
    con = db.connect(c)
    _add(con, 2)
    live_counts.ensure(con)
    con.execute("BEGIN")
    at = live_counts.deltas(con)
    scanned = _scan(con)
    con.execute("COMMIT")
    live_counts.rebase(con, scanned, at)
    con.execute("UPDATE documents SET rdf_done=1")
    con.close()

    def no_connect(*a, **k):
        raise AssertionError("a card's live read ran db.connect")
    monkeypatch.setattr(db, "connect", no_connect)
    monkeypatch.setattr(web, "_scanned_counts", lambda collection: ({"total": 2, "rdf_done": 0}, 5.0))
    counts, _age = web._document_counts(c)
    assert counts["rdf_done"] == 2
