"""The scope index without the documents in error (operator, 2026-12-23, A):
`db.LIVE_INDEX`. A selection that asks `error IS NULL` reads no document in
error on its way to the first it may return (wikipedia's rdf probe read
38,349 withdrawn pages at 0.48 s a call)."""
from __future__ import annotations

import ast
import contextlib
import io
import re
import sqlite3
from pathlib import Path

from app.node import worker_shared
from app.store import config, db
from tools import sql_cost

ROOT = Path(__file__).resolve().parents[1]


def _manifest(tmp_path, **kw):
    with contextlib.redirect_stdout(io.StringIO()):
        return sql_cost.manifest(tmp_path, "m", **kw)


def _reads(con, sql, params):
    return sql_cost.steps(con, sql, params)


def test_the_worker_builds_it_once_and_says_so(tmp_path, capsys):
    con = _manifest(tmp_path, done=10, errors=6, work=1)     # the family builds it
    assert con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (db.LIVE_INDEX,)).fetchone()
    con.execute(f"DROP INDEX {db.LIVE_INDEX}")
    assert db.ensure_live_index(con) is True
    assert db.ensure_live_index(con) is False, "built once"
    out = capsys.readouterr().out
    assert "one-time" in out and "index built in" in out


def test_the_worker_builds_it_at_a_collection_s_start_and_add_before_its_threads():
    src = (ROOT / "app" / "node" / "worker.py").read_text()
    assert src.count("db.ensure_live_index(") == 2
    for block in re.findall(r"db\.ensure_browse_index\(cons\[(\w+)\.name\]\)(.{0,400})", src, re.S):
        assert "db.ensure_live_index(" in block[1]


def test_the_rdf_probe_reads_none_of_the_documents_in_error(tmp_path):
    few = _manifest(tmp_path / "a", done=2000, errors=600, work=3)
    many = _manifest(tmp_path / "b", done=2000, errors=6000, work=3)
    sql, params = worker_shared._RDF_PENDING, (config.MAX_RETRIES,)
    assert few.execute(sql, params).fetchone() and many.execute(sql, params).fetchone()
    assert _reads(many, sql, params) == _reads(few, sql, params), "ten times the errors, the same reads"
    old = sql.replace("FROM documents", "FROM documents INDEXED BY idx_documents_scope")
    assert _reads(many, old, params) > 5 * _reads(few, old, params), "the scope index read every one"


def test_a_document_leaves_it_when_its_error_is_written_and_comes_back_when_cleared(tmp_path):
    con = _manifest(tmp_path, done=0, errors=0, work=1)
    live = f"SELECT COUNT(*) FROM documents INDEXED BY {db.LIVE_INDEX} WHERE in_scope=1 AND error IS NULL"
    n = con.execute(live).fetchone()[0]
    uid = con.execute("SELECT uid FROM documents WHERE in_scope=1 LIMIT 1").fetchone()[0]
    con.execute("UPDATE documents SET retries=retries+1, error='x' WHERE uid=?", (uid,))
    assert con.execute(live).fetchone()[0] == n - 1
    con.execute("UPDATE documents SET error=NULL, retries=0 WHERE uid=?", (uid,))
    assert con.execute(live).fetchone()[0] == n


def test_a_manifest_without_it_selects_the_same_rows(tmp_path):
    """Until the worker's first start builds it: slower, never wrong."""
    con = _manifest(tmp_path, done=200, errors=60, work=3)
    sql, params = worker_shared._RDF_PENDING, (config.MAX_RETRIES,)
    with_it = con.execute(sql, params).fetchone()["uid"]
    con.execute(f"DROP INDEX {db.LIVE_INDEX}")
    assert con.execute(sql, params).fetchone()["uid"] == with_it


# ── what lets the index leave `retries` out ────────────────────────────────
def _sql_strings(path: Path):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.JoinedStr, ast.BinOp, ast.Constant)):
            parts = [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            text = "".join(parts)
            if re.search(r"UPDATE\s+documents\b", text, re.I):
                yield text


def _updates():
    seen = set()
    for path in sorted((ROOT / "app").rglob("*.py")):
        for text in _sql_strings(path):
            key = (path, text)
            if key not in seen:
                seen.add(key)
                yield path.relative_to(ROOT), re.sub(r"\s+", "", text)


def test_every_write_that_counts_a_retry_writes_the_error_beside_it():
    """So a document out of retries is a document in error, and is out of
    the index: the selections' `retries<?` costs nothing more."""
    counting = [(p, t) for p, t in _updates() if "retries=retries+1" in t]
    assert counting, "the retry writes are found"
    assert [(str(p), t) for p, t in counting if not re.search(r"error=\?|error=excluded", t)] == []


def test_what_clears_an_error_resets_or_lowers_the_count_or_takes_the_document_out_of_scope():
    clearing = [(p, t) for p, t in _updates() if "error=NULL" in t]
    assert clearing, "the clearing writes are found"
    bad = [(str(p), t) for p, t in clearing
           if not re.search(r"retries=0|retries=max\(retries-1,0\)|in_scope=\?", t)]
    assert bad == []


def test_the_family_makes_no_document_out_of_retries_with_no_error(tmp_path):
    con = _manifest(tmp_path, done=10, errors=60, work=1)
    assert isinstance(con, sqlite3.Connection)
    assert con.execute("SELECT COUNT(*) FROM documents WHERE retries>=? AND error IS NULL",
                       (config.MAX_RETRIES,)).fetchone()[0] == 0
