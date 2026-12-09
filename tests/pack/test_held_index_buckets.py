"""The held index in buckets (app/pack/build.py `_held_index`, 2026-12-09).

Each part's uids used to go straight into one uid-keyed table, landing all
over its B-tree: wikidata's 2026-11 update kept ssd3 at 2.3 K reads/s and
2.6 K writes/s for ~27 min, and 11.4 M rows wrote 88 GB here. Now the rows
are appended by (bucket, part) and copied a bucket at a time. What a reader
finds must be what the inserts in part order gave: the last part's line."""
from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.pack import build as pack_build


def _parts(n_parts: int, per: int, overlap: int) -> dict[str, dict[str, tuple[int, int]]]:
    """Part path → {uid: (frame, line)}; consecutive parts share `overlap`
    uids, so a uid held twice must come from the later part."""
    out: dict[str, dict[str, tuple[int, int]]] = {}
    start = 0
    for k in range(n_parts):
        out[f"p/{k:03d}.jsonl.zst"] = {f"wikidata:Q{start + i}": (k, i) for i in range(per)}
        start += per - overlap
    return out


def _expected(parts: dict[str, dict[str, tuple[int, int]]]) -> dict[str, tuple[str, int, int]]:
    want: dict[str, tuple[str, int, int]] = {}
    for path, uids in parts.items():                 # in part order: the last wins
        for uid, (frame, line) in uids.items():
            want[uid] = (path, frame, line)
    return want


@pytest.fixture
def held_case(tmp_path, monkeypatch):
    parts = _parts(n_parts=12, per=40, overlap=5)
    monkeypatch.setattr(pack_build.records, "read_index",
                        lambda path: SimpleNamespace(uids=parts[f"p/{Path(path).name}"]))
    monkeypatch.setattr(pack_build, "HELD_BUCKET_ROWS", 50)   # several buckets
    con = pack_build._build_db(tmp_path / "pack")
    con.executemany("INSERT INTO plan(uid, slice, ord) VALUES(?,?,?)",
                    [(u, "s", i) for i, u in enumerate(_expected(parts))])
    held = pack_build.HeldRecords(tmp_path / "held", tuple(parts))
    db_path = str(tmp_path / "pack" / pack_build.BUILD_DIR / pack_build.BUILD_DB)
    yield con, held, parts, db_path
    con.close()
    pack_build._ro_cons.clear()


def _found(db_path: str, uids: list[str]) -> dict[str, tuple[str, int, int]]:
    pack_build._ro_cons.pop(db_path, None)
    return {r["uid"]: (r["path"], r["frame"], r["line"]) for r in pack_build._held_rows(db_path, uids)}


class _StopAfter:
    """A stop that is set after `n` looks."""
    def __init__(self, n: int):
        self.n = n

    def is_set(self) -> bool:
        self.n -= 1
        return self.n < 0


def test_readers_find_the_last_parts_line_for_every_uid(held_case):
    con, held, parts, db_path = held_case
    assert pack_build._held_index(con, held, lambda *_: None) is True
    want = _expected(parts)
    buckets = int(pack_build._meta(con, "held_buckets"))
    assert buckets > 1, "the case spans several buckets"
    assert _found(db_path, list(want)) == want
    assert con.execute("SELECT COUNT(*) FROM held").fetchone()[0] == len(want)
    assert con.execute("SELECT COUNT(*) FROM held_in").fetchone()[0] == 0, "each bucket's rows moved"
    assert _found(db_path, ["wikidata:Q999999"]) == {}, "a uid no part holds is absent"


def test_a_stop_between_parts_or_buckets_resumes_to_the_same_index(held_case, tmp_path):
    con, held, parts, db_path = held_case
    for n in (3, 15):                 # in the parts, then in the buckets
        assert pack_build._held_index(con, held, lambda *_: None, stop=_StopAfter(n)) is False
    assert int(pack_build._meta(con, "held_parts")) == len(parts), "the parts were all taken"
    assert int(pack_build._meta(con, "held_copied")) < int(pack_build._meta(con, "held_buckets"))
    assert pack_build._held_index(con, held, lambda *_: None, stop=threading.Event()) is True
    assert _found(db_path, list(_expected(parts))) == _expected(parts)


def test_an_index_in_the_layout_before_buckets_is_indexed_again(held_case):
    con, held, parts, db_path = held_case
    con.execute("CREATE TABLE held(uid TEXT PRIMARY KEY, path TEXT NOT NULL, frame INTEGER NOT NULL, "
                "line INTEGER NOT NULL) WITHOUT ROWID")
    con.execute("INSERT INTO held VALUES('wikidata:Q0', 'p/old.jsonl.zst', 9, 9)")
    pack_build._set_meta(con, "held_parts", len(parts))
    assert _found(db_path, ["wikidata:Q0"]) == {"wikidata:Q0": ("p/old.jsonl.zst", 9, 9)}, \
        "a reader still finds a line in the layout before buckets"
    assert pack_build._held_index(con, held, lambda *_: None) is True
    assert _found(db_path, list(_expected(parts))) == _expected(parts)


def test_the_queries_read_their_bucket_by_the_key(held_case):
    con, held = held_case[:2]
    pack_build._held_index(con, held, lambda *_: None)

    def plan(sql: str, args: tuple) -> str:
        return " | ".join(r[3] for r in con.execute("EXPLAIN QUERY PLAN " + sql, args))
    reader = plan("SELECT uid, path, frame, line FROM held WHERE b=? AND uid IN (?,?)", (1, "a", "b"))
    assert "USING PRIMARY KEY (b=? AND uid=?)" in reader and "TEMP B-TREE" not in reader, reader
    copy = plan("SELECT b, uid FROM held_in WHERE b=?", (1,))
    assert "SEARCH held_in USING PRIMARY KEY (b=?)" in copy, copy


def test_a_bucket_is_stable_across_processes():
    import subprocess
    import sys
    code = "from app.pack.build import held_bucket; print(held_bucket('wikidata:Q42', 255))"
    got = subprocess.run([sys.executable, "-c", code],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert int(got) == pack_build.held_bucket("wikidata:Q42", 255)

