"""The rdf probe goes on from a cursor (2026-12-23, München's py-spy of
wikipedia: 35 % of its pipeline thread in `_RDF_PENDING`, 0.48 s a call,
reading the rows of 38,349 documents in error before the first pending one).
An error removes a document from every selection until a human intervenes:
the probe walks past them once per refresh, never at every call."""
from pathlib import Path

from app.engines import collections as collections_mod
from app.node import worker_acquire, worker_shared
from app.store import db


def _manifest(tmp_path: Path, errored: int, pending: int):
    c = collections_mod.Collection(
        name="wp", plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir=tmp_path / "corpus", manifest_path=tmp_path / "wp" / "state" / "manifest.sqlite",
        fts_dir=tmp_path / "wp" / "index", lance_dir=tmp_path / "wp" / "lance")
    c.manifest_path.parent.mkdir(parents=True)
    con = db.connect(c)
    rows = [(f"e{i}", "s", str(i), f"p{i}", 1, 0, "withdrawn", 0) for i in range(errored)]
    rows += [(f"p{i}", "s", str(10_000 + i), f"q{i}", 1, 0, None, 0) for i in range(pending)]
    con.executemany("INSERT INTO documents(uid, source, native_id, path, in_scope, rdf_done, error, retries) "
                    "VALUES (?,?,?,?,?,?,?,?)", rows)
    con.commit()
    return c, con


def _statements(con):
    seen: list[str] = []
    con.set_trace_callback(seen.append)
    return seen


def test_after_the_first_probe_the_errored_rows_are_not_read_again(tmp_path):
    c, con = _manifest(tmp_path, errored=500, pending=3)
    first = worker_shared.rdf_pending_row(con, c)
    assert first["uid"] == "p0"
    seen = _statements(con)
    for n in range(3):
        r = worker_shared.rdf_pending_row(con, c)
        assert r["uid"] == f"p{n}"
        con.execute("UPDATE documents SET rdf_done=1, fts_done=1 WHERE uid=?", (r["uid"],))
    assert worker_shared.rdf_pending_row(con, c) is None
    assert not [s for s in seen if s.startswith(worker_shared._RDF_PENDING[:40]) and "rowid>=" not in s], \
        "the whole probe ran again before its refresh"
    assert worker_acquire._ingest_pending(con, c) is False


def test_a_new_document_above_the_cursor_is_seen_at_once(tmp_path):
    c, con = _manifest(tmp_path, errored=10, pending=0)
    assert worker_shared.rdf_pending_row(con, c) is None
    con.execute("INSERT INTO documents(uid, source, native_id, path, in_scope, rdf_done) "
                "VALUES ('n1','s','n1','pn',1,0)")
    assert worker_shared.rdf_pending_row(con, c)["uid"] == "n1"
    assert worker_acquire._ingest_pending(con, c) is True


def test_a_document_reopened_below_the_cursor_is_seen_at_the_refresh(tmp_path, monkeypatch):
    c, con = _manifest(tmp_path, errored=10, pending=1)
    con.execute("UPDATE documents SET rdf_done=1 WHERE uid='e3'")
    con.execute("UPDATE documents SET error=NULL WHERE uid='e3'")
    assert worker_shared.rdf_pending_row(con, c)["uid"] == "p0"
    con.execute("UPDATE documents SET rdf_done=1 WHERE uid='p0'")
    con.execute("UPDATE documents SET rdf_done=0 WHERE uid='e3'")      # a revision reopens it
    assert worker_shared.rdf_pending_row(con, c) is None              # below the cursor, until the refresh
    monkeypatch.setattr(worker_shared, "RDF_PROBE_REFRESH_S", 0.0)
    assert worker_shared.rdf_pending_row(con, c)["uid"] == "e3"


def test_windows_that_find_nothing_fall_back_to_the_whole_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_shared, "RDF_PROBE_WINDOW", 2)
    monkeypatch.setattr(worker_shared, "RDF_PROBE_WINDOWS", 1)
    c, con = _manifest(tmp_path, errored=0, pending=1)
    for i in range(20):
        con.execute("INSERT INTO documents(uid, source, native_id, path, in_scope, rdf_done) "
                    "VALUES (?,?,?,?,1,1)", (f"x{i}", "s", f"x{i}", f"px{i}"))
    con.execute("INSERT INTO documents(uid, source, native_id, path, in_scope, rdf_done) "
                "VALUES ('far','s','far','pf',1,0)")
    assert worker_shared.rdf_pending_row(con, c)["uid"] == "p0"
    con.execute("UPDATE documents SET rdf_done=1 WHERE uid='p0'")
    assert worker_shared.rdf_pending_row(con, c)["uid"] == "far"     # 20 rows past one window of 2
