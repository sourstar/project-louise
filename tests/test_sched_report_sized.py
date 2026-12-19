"""tests/test_sched_report_sized.py — schedule-report judges a query whose
rowid window the WORKER sizes (app/node/sizing.py) by what it costs per row, not
by its time at the static width (live node, 2026-12-11: "fts reindex window
(default width)" BAD at 1,337–4,757 ms on every collection timed, while the
worker paid ~0.1 s a round)."""
import sqlite3
import time

import tools.sched_report as sr
from app.node import worker_shared


def _con(delay_s: float):
    con = sqlite3.connect(":memory:")
    con.create_function("slow", 0, lambda: time.sleep(delay_s) or 1)
    return con


def test_a_sized_window_is_judged_per_row(capsys):
    con = _con(0.15)
    assert sr._check(con, "fts reindex window (default width)", "SELECT slow()", (),
                     sized_rows=200_000), "the worker would size it near 133k rows"
    out = capsys.readouterr().out
    assert out.startswith("  ok  ") and "sized: ~" in out and "rows a round" in out


def test_a_window_that_misses_the_target_even_at_its_narrowest_is_slow(capsys):
    con = _con(0.15)
    rows = worker_shared._REINDEX_WINDOW_MIN + worker_shared._REINDEX_WINDOW_MIN // 5     # ~0.125 ms a row
    assert not sr._check(con, "fts reindex peers", "SELECT slow()", (), sized_rows=rows)
    assert "even at" in capsys.readouterr().out


def test_an_unsized_query_keeps_the_plain_time_bound(capsys):
    con = _con(0.15)
    assert not sr._check(con, "rdf selection", "SELECT slow()", ())
    assert f"SLOW>{sr.SLOW_MS:.0f}ms" in capsys.readouterr().out


def test_a_name_that_is_no_collection_is_said_with_the_held_names_that_contain_it(monkeypatch, capsys):
    """2026-12-11: `--queries eurlex5 legi_f` printed nothing for either name."""
    from types import SimpleNamespace
    held = [SimpleNamespace(name=n) for n in ("eurlex5-nemo-1024", "legi_f-nemo-1024", "gutenberg")]
    monkeypatch.setattr(sr.c_mod, "load_all", lambda: held)
    ran = []
    monkeypatch.setattr(sr, "queries", lambda names: ran.append(list(names)) or True)
    assert sr.main(["--queries", "eurlex5", "gutenberg"]) == 2
    err = capsys.readouterr().err
    assert "no collection named 'eurlex5'; held: eurlex5-nemo-1024" in err
    assert "'gutenberg'" not in err and ran == [], "a held name is not reported; nothing measured on a partial list"
    assert sr.main(["--queries", "gutenberg", "legi_f-nemo-1024"]) == 0
    assert ran == [["gutenberg", "legi_f-nemo-1024"]]
