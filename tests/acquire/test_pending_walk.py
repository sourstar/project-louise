"""The planning's per-file checks as ONE ordered walk (the operator,
2026-12-17: "Stop the restarts from slowing the Met fetch" — 503,975 point
queries, 54.2 s at every restart): the same answers as `_is_pending` and
`_backing_off`, file by file."""
from __future__ import annotations

import random
import sqlite3
import time
from types import SimpleNamespace

import pytest

from app.acquire import engine
from app.acquire.spec import RemoteFile

SCHEMA = ("CREATE TABLE fetch_files (source_id TEXT NOT NULL, rel_path TEXT NOT NULL, remote_size INTEGER, "
          "remote_mtime INTEGER, fetch_done INTEGER DEFAULT 0, retries INTEGER DEFAULT 0, updated_at INTEGER, "
          "PRIMARY KEY (source_id, rel_path))")


def _spec(mode="none"):
    return SimpleNamespace(source_id="met", delta=SimpleNamespace(mode=mode))


@pytest.mark.parametrize("mode", ["none", "zip-directory"])
def test_the_walk_answers_as_the_per_file_checks(mode, monkeypatch):
    rnd = random.Random(7)
    now = 1_800_000_000
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute(SCHEMA)
    files, rows = [], []
    for i in range(3000):
        rel = f"objects/{i % 97:04d}/{i}/object.json" if i % 5 else f"é/{i}"   # non-ASCII orders as SQLite does
        size, mtime = rnd.choice([(None, None), (10, 100), (11, 100)])
        files.append(RemoteFile(rel_path=rel, size=size, mtime=mtime))
        kind = rnd.randrange(6)
        if kind == 0:
            continue                                                    # no row
        rows.append(("met", rel, rnd.choice([size, 12]), rnd.choice([mtime, 99]), int(kind < 3),
                     rnd.choice([0, 1, 4]), now - rnd.choice([10, 10_000_000])))
    rows.append(("met", "zzz/not/listed", 1, 1, 1, 0, now))
    rows.append(("other", files[3].rel_path, None, None, 0, 3, now))
    con.executemany("INSERT INTO fetch_files VALUES (?,?,?,?,?,?,?)", rows)
    spec = _spec(mode)
    monkeypatch.setattr(engine.time, "time", lambda: now)
    want_p = {f.rel_path for f in files if engine._is_pending(con, spec, f)}
    want_w = {f.rel_path for f in files if f.rel_path in want_p and engine._backing_off(con, spec, f, now=now)}
    rnd.shuffle(files)
    got_p, got_w = engine._pending_and_waiting(con, spec, files, now=now)
    assert got_p == want_p and got_w == want_w
    assert want_w, "the sample holds files waiting out a backoff"


def test_the_walk_reads_the_rows_in_the_index_order():
    con = sqlite3.connect(":memory:")
    con.execute(SCHEMA)
    plan = " ".join(r[-1] for r in con.execute(
        "EXPLAIN QUERY PLAN SELECT rel_path,remote_size,remote_mtime,fetch_done,retries,updated_at "
        "FROM fetch_files WHERE source_id=? ORDER BY rel_path", ("met",)))
    assert "TEMP B-TREE" not in plan and "USING INDEX" in plan, plan


def test_a_code_fault_says_where_it_was_raised(capsys):
    """2026-12-17: the Met's 545689 failed "RuntimeError: deque mutated
    during iteration" and nothing said where."""
    from app.acquire.spec import TransportError

    def inner():
        raise RuntimeError("deque mutated during iteration")
    try:
        inner()
    except RuntimeError as e:
        said = engine._where(e)
    assert said.startswith(" (at test_pending_walk.py:") and "in inner" in said, said
    assert "Traceback" in capsys.readouterr().err
    assert engine._where(TransportError("HTTP 404")) == "" and engine._where(OSError("disk")) == ""
