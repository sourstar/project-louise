"""The held index as sorted files (app/pack/held_index.py, 2026-12-09).

It was a uid-keyed SQLite table, then the same table filled a bucket at a
time; the operator: "Fuck the sqlite cache, the gap is too wide" (11.4 M
rows: 215 s and 88 GB written, then 78 s and 4.3 GB; sorted files 15 s and
0.2 GB). What a reader finds must still be what the inserts in part order
gave — the last part's line — and a key two uids share must never hand one
uid's line to the other."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.pack import build as pack_build, held_index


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


def _taken(parts, index_dir: str, uids: list[str]) -> dict[str, tuple[str, int, int]]:
    """What `held_or_parsed` takes: the first entry whose line is the uid's."""
    held_index._open_maps.clear()
    lines = {(path, fl[0], fl[1]): uid for path, us in parts.items() for uid, fl in us.items()}
    out = {}
    for uid, entries in held_index.lookup(index_dir, uids).items():
        hit = next((e for e in entries if lines.get(e) == uid), None)
        if hit is not None:
            out[uid] = hit
    return out


@pytest.fixture
def held_case(tmp_path, monkeypatch):
    parts = _parts(n_parts=12, per=40, overlap=5)
    monkeypatch.setattr(pack_build.records, "read_index",
                        lambda path: SimpleNamespace(uids=parts[f"p/{Path(path).name}"]))
    monkeypatch.setattr(held_index, "BUCKET_ROWS", 50)    # several buckets
    monkeypatch.setattr(held_index, "COMMIT_S", 0.0)      # a commit after every part
    con = pack_build._build_db(tmp_path / "pack")
    con.executemany("INSERT INTO plan(uid, slice, ord) VALUES(?,?,?)",
                    [(u, "s", i) for i, u in enumerate(_expected(parts))])
    held = pack_build.HeldRecords(tmp_path / "held", tuple(parts))
    index_dir = tmp_path / "pack" / pack_build.BUILD_DIR / pack_build.HELD_INDEX_DIR
    yield con, held, parts, index_dir
    con.close()
    held_index._open_maps.clear()


class _StopAfter:
    """A stop that is set after `n` looks."""
    def __init__(self, n: int):
        self.n = n

    def is_set(self) -> bool:
        self.n -= 1
        return self.n < 0


def _progress(index_dir: Path) -> dict:
    return json.loads((index_dir / "progress.json").read_text(encoding="utf-8"))


def test_readers_find_the_last_parts_line_for_every_uid(held_case, tmp_path):
    con, held, parts, index_dir = held_case
    assert pack_build._held_index(con, tmp_path / "pack", held, lambda *_: None) is True
    want = _expected(parts)
    assert _progress(index_dir)["buckets"] > 1, "the case spans several buckets"
    assert _taken(parts, str(index_dir), list(want)) == want
    keys = np.fromfile(index_dir / "index.key", dtype=held_index.KEY)
    assert len(keys) == sum(len(u) for u in parts.values()), "every part's entry is kept"
    assert np.all(keys[:-1] <= keys[1:]), "sorted by key"
    assert not (index_dir / "in").exists(), "the bucket files are gone once built"
    assert held_index.lookup(str(index_dir), ["wikidata:Q999999"]) == {}, "a uid no part holds is absent"


def test_a_stop_between_parts_or_buckets_resumes_to_the_same_index(held_case, tmp_path):
    con, held, parts, index_dir = held_case
    pack = tmp_path / "pack"
    assert pack_build._held_index(con, pack, held, lambda *_: None, stop=_StopAfter(3)) is False
    p = _progress(index_dir)
    assert 0 < p["parts"] < len(parts)
    # bytes appended after the last commit (a kill mid-part) are dropped on resume
    with open(index_dir / "in" / "0000.bin", "ab") as f:
        f.write(b"\xff" * 40)
    assert pack_build._held_index(con, pack, held, lambda *_: None, stop=_StopAfter(len(parts) + 2)) is False
    p = _progress(index_dir)
    assert p["parts"] == len(parts) and 0 < p["copied"] < p["buckets"], "stopped in the buckets"
    with open(index_dir / "index.key", "ab") as f:    # a kill mid-bucket
        f.write(b"\xff" * 8)
    assert pack_build._held_index(con, pack, held, lambda *_: None, stop=threading.Event()) is True
    assert _taken(parts, str(index_dir), list(_expected(parts))) == _expected(parts)
    assert len(np.fromfile(index_dir / "index.key", dtype=held_index.KEY)) == sum(len(u) for u in parts.values())


def test_a_key_two_uids_share_never_gives_one_the_others_line(held_case, tmp_path, monkeypatch):
    con, held, parts, index_dir = held_case
    real = held_index.keys_of
    monkeypatch.setattr(held_index, "keys_of", lambda uids: real(uids) % np.uint64(7))   # 7 keys for all
    assert pack_build._held_index(con, tmp_path / "pack", held, lambda *_: None) is True
    want = _expected(parts)
    found = held_index.lookup(str(index_dir), ["wikidata:Q0"])["wikidata:Q0"]
    assert len(found) > 1, "the shared key returns every entry"
    assert _taken(parts, str(index_dir), list(want)) == want


def test_held_or_parsed_takes_the_line_of_its_own_uid_or_parses(monkeypatch):
    lines = {("a", 0, 0): {"uid": "x:2", "origin_hash": "h"}, ("b", 1, 3): {"uid": "x:1", "origin_hash": "h"}}
    monkeypatch.setattr(pack_build.records, "read_record_at",
                        lambda path, frame, line: lines[(Path(path).name, frame, line)])
    monkeypatch.setattr(pack_build, "_record_from_line", lambda coll, line: ("taken", line["uid"]))
    monkeypatch.setattr(pack_build, "_record_of", lambda coll, plugin, row: ("parsed", row["uid"]))
    monkeypatch.setattr(pack_build, "_moved_origin", lambda *a: None)
    plugin = SimpleNamespace(PARSER_VERSION=1)

    def row(uid, at):
        return {"uid": uid, pack_build.HELD_DIR: "/held", pack_build.HELD_AT: at,
                pack_build.HELD_SRC: {"uid": uid, "native_id": uid, "path": "p", "lang": "en", "txt_hash": ""}}
    assert pack_build.held_or_parsed(None, plugin, row("x:1", [("a", 0, 0), ("b", 1, 3)])) == ("taken", "x:1")
    assert pack_build.held_or_parsed(None, plugin, row("x:3", [("a", 0, 0)])) == ("parsed", "x:3"), \
        "only another uid's line under the key: parsed, never taken"
    assert pack_build.held_or_parsed(None, plugin, row("x:4", None)) == ("parsed", "x:4")


def test_another_parts_list_or_layout_is_built_again(held_case, tmp_path):
    con, held, parts, index_dir = held_case
    pack = tmp_path / "pack"
    assert pack_build._held_index(con, pack, held, lambda *_: None) is True
    fewer = pack_build.HeldRecords(held.shard_dir, tuple(parts)[:3])
    assert pack_build._held_index(con, pack, fewer, lambda *_: None) is True
    assert held_index.lookup(str(index_dir), ["wikidata:Q400"]) == {}, "a part no longer listed is not found"
    assert _taken(parts, str(index_dir), ["wikidata:Q0"]) == {"wikidata:Q0": ("p/000.jsonl.zst", 0, 0)}
    p = _progress(index_dir)
    (index_dir / "progress.json").write_text(json.dumps({**p, "layout": 2}), encoding="utf-8")
    assert pack_build._held_index(con, pack, held, lambda *_: None) is True
    assert _taken(parts, str(index_dir), list(_expected(parts))) == _expected(parts)


def test_the_sqlite_index_of_earlier_builds_is_dropped(held_case, tmp_path):
    con, held, *_ = held_case
    con.execute("CREATE TABLE held(uid TEXT PRIMARY KEY, path TEXT, frame INTEGER, line INTEGER) WITHOUT ROWID")
    con.execute("CREATE TABLE held_in(b INTEGER, k INTEGER, uid TEXT, PRIMARY KEY(b, k, uid)) WITHOUT ROWID")
    assert pack_build._held_index(con, tmp_path / "pack", held, lambda *_: None) is True
    assert not con.execute("SELECT name FROM sqlite_master WHERE name IN ('held', 'held_in')").fetchall()


def test_a_reader_refuses_an_index_not_yet_built(held_case, tmp_path):
    con, held, _p, index_dir = held_case
    assert pack_build._held_index(con, tmp_path / "pack", held, lambda *_: None, stop=_StopAfter(2)) is False
    (index_dir / "index.key").touch()
    with pytest.raises(FileNotFoundError):
        held_index.lookup(str(index_dir), ["wikidata:Q0"])


def _fnv1a64(data: bytes) -> int:
    h = 0xCBF29CE484222325
    for byte in data:
        h = ((h ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def test_the_key_is_fnv1a_64_of_the_utf8_bytes_in_any_process():
    uids = ["", "a", "wikidata:Q42", "wikipedia:it:Città_di_Castello", "x" * 300, "wikidata:Q4"]
    assert held_index.keys_of(uids).tolist() == [_fnv1a64(u.encode("utf-8")) for u in uids]
    assert _fnv1a64(b"a") == 0xAF63DC4C8601EC8C, "the published FNV-1a 64 test vector"
    code = "from app.pack.held_index import keys_of; print(int(keys_of(['wikidata:Q42'])[0]))"
    got = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert int(got) == _fnv1a64(b"wikidata:Q42")
