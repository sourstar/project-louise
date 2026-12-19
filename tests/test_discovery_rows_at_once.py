"""`_apply_batch` reads a batch's rows in sorted `uid IN (...)` windows, not
one point read per ref (München, 2026-12-09 07:57Z: wikidata's scan at 26k
refs/min, its top stack the per-ref SELECT, the index cold on HDD)."""
from __future__ import annotations

from app.engines import collections as collections_mod, discovery
from app.store import db


def _con(tmp_path):
    c = collections_mod.Collection(
        name="fk", plugin="fake", profile=None, embed_mode_default=None,
        corpus_dir=tmp_path, manifest_path=tmp_path / "fk" / "manifest.db",
        fts_dir=tmp_path / "fk" / "fts", lance_dir=tmp_path / "fk" / "lancedb")
    con = db.connect(c)
    with con:
        for i in range(1200):
            con.execute("INSERT INTO documents (uid, source, native_id, path, mtime, size) "
                        "VALUES (?,?,?,?,?,?)", (f"fake:{i}", "fake", str(i), f"/x/{i}", i, i))
    return con


def test_the_rows_are_the_point_reads_rows(tmp_path):
    con = _con(tmp_path)
    uids = [f"fake:{i}" for i in (5, 1199, 77, 600)] + ["fake:absent"]
    got = discovery._rows_of(con, uids)
    for u in uids:
        one = con.execute(f"SELECT {discovery._ROW_COLS} FROM documents WHERE uid=?", (u,)).fetchone()
        assert (None if one is None else tuple(one)) == (None if got[u] is None else tuple(got[u])[1:])


def test_a_batch_costs_a_read_per_window_not_per_ref(tmp_path, monkeypatch):
    con = _con(tmp_path)
    reads = []
    con.set_trace_callback(lambda q: reads.append(q) if q.lstrip().upper().startswith("SELECT") else None)
    # on the one connection (the windows' count; `Readers` spread them)
    monkeypatch.setattr(discovery._rows, "readers_for", lambda c: None)
    discovery._rows_of(con, [f"fake:{i}" for i in range(1200)])
    assert len(reads) == -(-1200 // discovery.ROWS_AT_ONCE)


def test_a_batch_of_several_windows_reads_them_at_once(tmp_path, monkeypatch):
    con = _con(tmp_path)
    used = []
    real = discovery._rows.by_key
    monkeypatch.setattr(discovery._rows, "by_key", lambda *a, **kw: used.append(kw.get("readers")) or real(*a, **kw))
    discovery._rows_of(con, [f"fake:{i}" for i in range(1200)])
    discovery._rows_of(con, [f"fake:{i}" for i in range(10)])
    assert used[0] is not None and used[1] is None, "one window: on the connection itself"


def test_the_window_read_walks_the_uid_index(tmp_path):
    con = _con(tmp_path)
    plan = " ".join(r[3] for r in con.execute(
        f"EXPLAIN QUERY PLAN SELECT uid,{discovery._ROW_COLS} FROM documents WHERE uid IN (?,?,?)",
        ("fake:1", "fake:2", "fake:3")))
    assert "SEARCH" in plan and "TEMP B-TREE" not in plan and "LIST SUBQUERY" not in plan, plan
