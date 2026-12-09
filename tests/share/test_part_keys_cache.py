"""A part's keys are read from the part once and kept by its ROOT (München's
py-spy, 2026-12-09, 005cbb7e: the publisher read every part's keys on every
pass, 14.6 % of the worker's wall under its GIL); and the publish pass does
not load the newest snapshot a second time (5.8 %)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.pack import records as pack_records
from app.share import contribute


def _setup(tmp_path, monkeypatch, root="bt2:aa"):
    shard = SimpleNamespace(slice="all", n=1, root=root, path="parts/all/00001.jsonl.zst")
    monkeypatch.setattr(contribute.exp, "_shard_of", lambda snap, sid: shard)
    monkeypatch.setattr(contribute.col, "shard_dir_of", lambda r, n: tmp_path / "shard")
    reads = []
    keys = [{"uid": "w:1", "native_id": "1", "content_hash": "h1"},
            {"uid": "w:2", "native_id": None, "content_hash": None}]
    monkeypatch.setattr(pack_records, "iter_keys", lambda p: reads.append(p) or iter(keys))
    monkeypatch.setattr(contribute.PART_KEYS, "store", lambda tree: tmp_path / "cache")
    return shard, keys, reads


def test_a_parts_keys_are_read_once(tmp_path, monkeypatch):
    _, keys, reads = _setup(tmp_path, monkeypatch)
    first = contribute.part_keys(tmp_path, "w", None, "all/00001")
    again = contribute.part_keys(tmp_path, "w", None, "all/00001")
    assert first == again == keys
    assert len(reads) == 1, "the second pass reads the kept keys, not the part"


def test_a_new_version_of_the_part_is_read_again(tmp_path, monkeypatch):
    shard, _, reads = _setup(tmp_path, monkeypatch)
    contribute.part_keys(tmp_path, "w", None, "all/00001")
    shard.root = "bt2:bb"                       # the part's bytes changed: another root
    contribute.part_keys(tmp_path, "w", None, "all/00001")
    assert len(reads) == 2


def test_a_damaged_keys_file_is_rebuilt(tmp_path, monkeypatch):
    shard, keys, reads = _setup(tmp_path, monkeypatch)
    contribute.part_keys(tmp_path, "w", None, "all/00001")
    f = contribute.PART_KEYS.file(tmp_path / "cache", shard)
    f.write_text("[[", encoding="utf-8")
    assert contribute.part_keys(tmp_path, "w", None, "all/00001") == keys and len(reads) == 2


def test_the_publish_pass_hands_its_snapshot_to_the_count(tmp_path, monkeypatch):
    from app.hold import seed
    from app.share import counting, possession
    monkeypatch.setattr(contribute, "predecessors", lambda root, name: ["older"])
    monkeypatch.setattr(seed, "latest_snapshot",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("loaded again")))
    held = object()
    seen = []
    monkeypatch.setattr(possession, "covered", lambda root, name, codex, con, snap: seen.append(snap) or {})
    counting.view_kwargs(tmp_path, "w", None, None, rows=[], snapshot=held)
    assert seen == [held]
