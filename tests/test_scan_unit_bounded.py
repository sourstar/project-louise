"""Every plugin that keeps a scan cursor names its SCAN UNIT and its bound
(operator, 2026-12-09, choice A): the unit is what an interrupted scan walks
again, so an unbounded one — wikidata's dump, ~110 M refs; a wikipedia dump,
millions of pages — costs a whole walk on every restart. A walk longer than
a container stages a position inside it (cursor.Progress.resume_at)."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_cursor_keeping_plugin_names_its_scan_unit():
    users = [p for p in (ROOT / "app" / "plugins").rglob("*.py")
             if p.name != "cursor.py" and "cursor.Progress(" in p.read_text(encoding="utf-8")]
    assert users, "the guard is wrong: no plugin keeps a cursor"
    missing = [p.relative_to(ROOT).as_posix() for p in users
               if "THE SCAN UNIT, and its bound:" not in p.read_text(encoding="utf-8")]
    assert missing == [], f"name the scan unit and its bound beside cursor.Progress: {missing}"
