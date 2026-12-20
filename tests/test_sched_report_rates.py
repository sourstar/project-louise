"""`louise dev schedule-report --rates` (tools/sched_report.py `rates`): each
collection's live counts read twice, a rate divided by the time between the
two readings of THAT collection (CLAUDE.md, "a count travels with the time
it was true").

Until 2026-12-20 it summed four columns over `documents`, every manifest
whole and twice, said its first line after the first pass, and divided by
the seconds asked for while its counts stood minutes apart. The night the
layout landed it printed nothing for München."""
from __future__ import annotations

import time

import pytest

from app.engines import collections as collections_mod
from app.hold import status
from app.store import db, live_counts
from tools import sched_report as sr


def _collection(root, name):
    return collections_mod.Collection(
        name=name, plugin="gutenberg", profile=None, embed_mode_default=None, corpus_dir=root / name / "corpus",
        manifest_path=root / name / "manifest.sqlite", fts_dir=root / name / "fts", lance_dir=root / name / "lancedb")


def _held(col, documents, *, based=True):
    con = db.connect(col)
    for i in range(documents):
        con.execute("INSERT INTO documents(uid,source,native_id,path,updated_at) VALUES(?,?,?,?,?)",
                    (f"g:{i}", "g", str(i), f"/x/{i}", int(time.time())))
    if based:                                   # what the card's scan does, once
        live_counts.ensure(con)
        con.execute("BEGIN")
        at = live_counts.deltas(con)
        sql, params = status.full_scan_sql([])
        row = con.execute(sql, params).fetchone()
        con.execute("COMMIT")
        live_counts.rebase(con, {k: row[k] or 0 for k, _c in live_counts.KEYS}, at)
    con.close()


@pytest.fixture
def node(tmp_path, monkeypatch):
    cols = {name: _collection(tmp_path, name) for name in ("a", "b", "fresh")}
    _held(cols["a"], 100)
    _held(cols["b"], 40)
    _held(cols["fresh"], 5, based=False)
    monkeypatch.setattr(sr.c_mod, "by_name", cols.get)
    monkeypatch.setattr(sr.c_mod, "load_all", lambda: list(cols.values()))
    return cols


def _work(cols):
    """What the worker does while the report sleeps."""
    def sleep(_seconds):
        con = db.connect(cols["a"])
        con.execute("UPDATE documents SET rdf_done=1, fts_done=1 WHERE CAST(native_id AS INTEGER) < 60")
        con.execute("UPDATE documents SET embed_done=1 WHERE CAST(native_id AS INTEGER) < 24")
        con.close()
        con = db.connect(cols["b"])
        con.execute("UPDATE documents SET rdf_done=1 WHERE CAST(native_id AS INTEGER) < 10")
        con.close()
    return sleep


def _lines(capsys) -> list[str]:
    return capsys.readouterr().out.splitlines()


def test_a_rate_divides_by_the_time_between_that_collections_two_readings(node, capsys):
    """`a` is read at 100 s and 220 s, `b` at 103 s and 290 s (a reading of
    the one before it took long): 24 documents embedded over 120 s are 0.2/s,
    10 parsed over 187 s are 0.05/s — neither is "over the 120 s asked"."""
    times = iter([100.0, 103.0, 220.0, 290.0])
    sr.rates(["a", "b"], 120, sleep=_work(node), clock=lambda: next(times))
    out = _lines(capsys)
    assert out[0] == "sampling 120s ..."
    row = {line.split()[0]: line.split() for line in out[2:]}
    assert row["a"][1:4] == ["0.5", "0.5", "0.2"], out
    assert row["a"][4] == "76" and "0.1 h" in " ".join(row["a"]), "100 in scope, 24 embedded, at 0.2/s"
    assert row["b"][1:4] == ["0.1", "0.0", "0.0"] and row["b"][4] == "40", out


def test_the_first_line_is_said_before_anything_is_read(node, capsys):
    said: list[str] = []

    def clock():
        said.append(capsys.readouterr().out)
        return float(len(said))
    sr.rates(["a"], 5, sleep=lambda _s: None, clock=clock)
    assert said[0] == "sampling 5s ...\n", "nothing shown until the first pass ended, minutes on the node"


def test_no_reading_scans_the_documents(node, monkeypatch, capsys):
    """One row a manifest: the cost of a reading does not follow the corpus."""
    seen: list[str] = []
    connect = db.connect

    def traced(col, *a, **k):
        con = connect(col, *a, **k)
        con.set_trace_callback(seen.append)
        return con
    monkeypatch.setattr(sr.db, "connect", traced)
    sr.rates([], 1, sleep=lambda _s: None)
    selects = [s for s in seen if s.lstrip().upper().startswith("SELECT")]
    assert selects and not [s for s in selects if "documents" in s.lower()], selects
    assert {s for s in selects if "live_counts" in s}, selects
    assert len(_lines(capsys)) == 2 + 3, "every collection of the node, when none is named"


def test_a_collection_no_scan_has_based_is_said_not_scanned(node, capsys):
    sr.rates(["fresh"], 1, sleep=lambda _s: None)
    out = _lines(capsys)
    assert out[2].startswith("fresh") and "no live counts yet" in out[2]


def test_the_command_reaches_it_with_the_names_given(node, monkeypatch, capsys):
    monkeypatch.setattr(sr.time, "sleep", lambda _s: None)
    assert sr.main(["--rates", "--seconds", "1", "b"]) == 0
    out = _lines(capsys)
    assert out[0] == "sampling 1s ..." and [line.split()[0] for line in out[2:]] == ["b"]
