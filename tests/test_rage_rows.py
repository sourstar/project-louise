"""RAGE's batched row read (app/rage/rows.py; operator, 2026-12-09: "Add
batched read to RAG"): a pass deciding per item from its row reads a batch's
rows in sorted windows, and no ingestion pass reads one row per item."""
from __future__ import annotations

import ast
import sqlite3
from pathlib import Path

import pytest

from app.rage import rows

ROOT = Path(__file__).resolve().parents[1]


def _con():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE t (k TEXT PRIMARY KEY, a INT, b TEXT)")
    con.executemany("INSERT INTO t VALUES (?,?,?)", [(f"k{i:04d}", i, str(i)) for i in range(1200)])
    return con


def test_the_rows_are_the_point_reads_rows():
    con = _con()
    keys = ["k0007", "nope", "k1199", "k0007", "k0500"]
    got = rows.by_key(con, "t", "k", ["a", "b"], keys)
    assert set(got) == set(keys)
    for k in keys:
        one = con.execute("SELECT k,a,b FROM t WHERE k=?", (k,)).fetchone()
        assert (None if one is None else tuple(one)) == (None if got[k] is None else tuple(got[k]))


def test_sorted_windows_of_at_once():
    con, seen = _con(), []
    con.set_trace_callback(lambda q: seen.append(q) if q.startswith("SELECT") else None)
    keys = [f"k{i:04d}" for i in reversed(range(1200))]
    rows.by_key(con, "t", "k", ["a"], keys)
    assert len(seen) == -(-1200 // rows.AT_ONCE)
    assert "'k0000'" in seen[0], "the first window starts at the smallest key"


def test_names_are_identifiers_never_data():
    with pytest.raises(ValueError):
        rows.by_key(_con(), "t; DROP TABLE t", "k", ["a"], ["k0001"])


#: the ingestion passes: what reads the manifest per ref
PASSES = [ROOT / "app" / "discovery.py", ROOT / "app" / "rage" / "scan.py",
          *sorted((ROOT / "app" / "plugins").rglob("source.py"))]


def _point_selects_in_loops(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for loop in ast.walk(tree):
        if not isinstance(loop, (ast.For, ast.AsyncFor, ast.While)):
            continue
        for call in ast.walk(loop):
            # a POINT read: `.execute("SELECT ... WHERE k=?", ...).fetchone()`
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "fetchone"):
                continue
            node = call.func.value
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "execute" and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                sql = " ".join(node.args[0].value.upper().split())
                if sql.startswith("SELECT") and "=?" in sql.replace(" =", "=").replace("= ", "="):
                    yield node.lineno, node.args[0].value


def test_no_ingestion_pass_reads_one_row_per_item_in_a_loop():
    found = [f"{p.relative_to(ROOT)}:{n}: {sql.strip()[:80]}"
             for p in PASSES for n, sql in _point_selects_in_loops(p)]
    assert not found, ("a point SELECT inside a loop — read the batch's rows once with "
                       "app/rage/rows.py `by_key`:\n" + "\n".join(found))
