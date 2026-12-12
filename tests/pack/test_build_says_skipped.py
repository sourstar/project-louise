"""tests/pack/test_build_says_skipped.py — a records build that leaves
documents out SAYS so: how many, of which kind, one uid each (2026-12-12:
the Louvre's build wrote 696 records of 713 and said nothing of the 17)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from app.pack import build as pack_build


def _con(rows):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE skipped(uid TEXT PRIMARY KEY, reason TEXT)")
    con.executemany("INSERT INTO skipped VALUES(?,?)", rows)
    return con


def test_skipped_rows_are_counted_by_kind_the_most_first():
    con = _con([("louvre:3", "pack: UnindexableDocument: 3: picture a.jpg not held (FileNotFoundError)"),
                ("louvre:1", "pack: UnindexableDocument: 1: picture b.jpg not held (FileNotFoundError)"),
                ("louvre:2", "cutoff: no cutoff date"),
                ("louvre:9", "tombstone: retracted")])
    assert pack_build.skipped_kinds(con) == (("pack: UnindexableDocument", 2, "louvre:1"),
                                             ("cutoff: no cutoff date", 1, "louvre:2"),
                                             ("tombstone: retracted", 1, "louvre:9"))


def test_a_build_that_skipped_says_it_and_one_that_did_not_says_nothing():
    kinds = pack_build.skipped_kinds(_con([("louvre:5", "plan: ValueError: bad")]))
    said = pack_build.say_skipped(pack_build.BuildResult(Path("."), 1, 1, 9, 9, 1, False, None, kinds))
    assert said.startswith("1 document(s) SKIPPED, no record made: 1 plan: ValueError (e.g. louvre:5)")
    assert "`skipped` table" in said
    assert pack_build.say_skipped(pack_build.BuildResult(Path("."), 1, 1, 9, 9, 0, False, None)) == ""
