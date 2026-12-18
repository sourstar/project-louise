"""tools/measure/manifest_writes.py: measures every variant and changes nothing."""
from __future__ import annotations

import json
import sqlite3

from tools.measure import manifest_writes


def test_variants_measured_and_manifest_unchanged(tmp_path, capsys):
    p = tmp_path / "m.sqlite"
    con = sqlite3.connect(p)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE documents (uid TEXT PRIMARY KEY, path TEXT, updated_at INTEGER, txt_hash TEXT, "
                "rdf_done INT, fts_done INT, embed_done INT, summary_done INT, error TEXT, retries INT, in_scope INT)")
    con.execute("CREATE INDEX s ON documents(in_scope, rdf_done, fts_done, embed_done)")
    con.executemany("INSERT INTO documents VALUES (?,?,?,?,1,1,1,0,NULL,0,1)", [(f"w:Q{i}", f"/d/{i}", i, "h") for i in range(300)])
    con.commit()
    before = con.execute("SELECT * FROM documents ORDER BY rowid").fetchall()
    con.close()
    assert manifest_writes.main([str(p), "-n", "100", "--offset", "50", "--repeat", "2"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rows"] == 100
    assert {(v["cache_mib"], v["order"], v["kind"], v["warm"]) for v in out["variants"]} == {
        (c, o, k, w) for c in (0, 256) for o in ("uid", "rowid") for k in ("relocated", "changed")
        for w in ("self", "other", "none")}
    assert all(len(v["seconds"]) == 2 for v in out["variants"])
    con = sqlite3.connect(p)
    assert con.execute("SELECT * FROM documents ORDER BY rowid").fetchall() == before
