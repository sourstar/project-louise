"""tools/measure/manifest_writes.py: measures every variant and changes nothing."""
from __future__ import annotations

import json
import sqlite3

from tools.measure import manifest_writes


def test_variants_measured_and_manifest_unchanged(tmp_path, capsys):
    p = tmp_path / "m.sqlite"
    con = sqlite3.connect(p)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE documents (uid TEXT PRIMARY KEY, path TEXT, updated_at INTEGER)")
    con.executemany("INSERT INTO documents VALUES (?,?,?)", [(f"w:Q{i}", f"/d/{i}", i) for i in range(300)])
    con.commit()
    before = con.execute("SELECT * FROM documents ORDER BY rowid").fetchall()
    con.close()
    assert manifest_writes.main([str(p), "-n", "100", "--offset", "50", "--repeat", "2"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rows"] == 100
    assert {(v["cache_mib"], v["order"]) for v in out["variants"]} == {
        (0, "uid"), (0, "rowid"), (256, "uid"), (256, "rowid")}
    assert all(len(v["seconds"]) == 2 for v in out["variants"])
    con = sqlite3.connect(p)
    assert con.execute("SELECT * FROM documents ORDER BY rowid").fetchall() == before
