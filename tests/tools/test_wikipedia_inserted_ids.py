"""tools/wikipedia_inserted_ids.py: the records build's refusal (02 §2.2,
"sorts between closed parts") counted over the manifest, read-only —
München's 2026-12-09 failure, page 80371867 before part 00044's first id."""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

from app.engines import collections as collections_mod
from app.hold import snapshot as sn
from app.plugins.wikipedia.ids import native_id_of
from app.share import seeder
from tools import wikipedia_inserted_ids as tool


def test_it_counts_the_ids_the_build_refuses(tmp_path, monkeypatch, capsys):
    root = tmp_path / "louise"
    state = root / "collections" / "wikipedia" / "state"
    state.mkdir(parents=True)
    en = lambda page: str(native_id_of("en", page))              # noqa: E731
    con = sqlite3.connect(state / "manifest.sqlite")
    con.execute("CREATE TABLE documents (uid TEXT, native_id TEXT, title TEXT, in_scope INT, error TEXT)")
    rows = [(80371867, 1, None, "Promoted draft"),   # between 00043 and 00044: refused
            (80371900, 1, None, "Inside"),           # inside 00044: placed
            (80379999, 1, None, "New page"),         # past the last closed part: appended
            (80371866, 0, None, "Out of scope"),     # not kept by the plan
            (80371865, 1, "gone", "Errored")]        # not kept by the plan
    con.executemany("INSERT INTO documents VALUES (?,?,?,?,?)",
                    [(f"wikipedia:{en(p)}", en(p), t, s, e) for p, s, e, t in rows])
    con.commit()
    con.close()
    monkeypatch.setattr(collections_mod, "louise_root", lambda: root)
    monkeypatch.setattr(seeder, "current_snapshot", lambda d: SimpleNamespace(snapshot_id="2026-10"))
    closed = {"lang=en/pages=80M": {43: (en(80371000), en(80371800)), 44: (en(80371872), en(80371990))}}
    monkeypatch.setattr(sn, "closed_parts", lambda snap, rps: closed)
    before = (state / "manifest.sqlite").read_bytes()
    assert tool.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("snapshot 2026-10:"), out
    assert "manifest rows the plan keeps in lang=en/*: 3" in out, out
    assert "in a GAP between closed parts (refused until 2026-12-09; now re-issue the part below): 1" in out and "inside a closed part's range (placed in it): 1" in out
    assert "(appended): 1" in out and "Promoted draft" in out and "00044" in out and "after 00043" in out
    assert (state / "manifest.sqlite").read_bytes() == before, "nothing written"
