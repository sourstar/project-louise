"""`snapshot.load` reads a file once per identity and gives each caller its
own view (München and architecture, 2026-12-09: wikipedia's promotion
loaded and hashed its 1.32 GB 2026-10.json once a part, and the
stats-publisher loaded the newest snapshot once a beat)."""
from __future__ import annotations

import threading

from app.hold import snapshot as sn
from tests.hold.test_build_and_snapshot import _build, _collection


def _frozen(tmp_path, corpus_dir):
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=1)
    sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    return root / "gutenberg" / "shard" / "snapshots" / "2026-08.json"


def _counting(monkeypatch):
    reads: list = []
    real = sn._read
    monkeypatch.setattr(sn, "_read", lambda p, c: reads.append(p) or real(p, c))
    sn._LOADED.clear()
    return reads


def test_n_loads_of_one_file_read_and_hash_it_once(isolated_config, tmp_path, corpus_dir, monkeypatch):
    path = _frozen(tmp_path, corpus_dir)
    reads = _counting(monkeypatch)
    first = sn.load(path)
    snaps = [sn.load(path) for _ in range(50)]
    assert len(reads) == 1
    assert all(s.shards is first.shards and s.hash == first.hash for s in snaps)
    threads = [threading.Thread(target=sn.load, args=(path,)) for _ in range(8)]
    sn._LOADED.clear()
    reads.clear()
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(reads) == 1, "one reader at a time per file: the others wait for it"


def test_a_file_replaced_by_rename_is_read_afresh(isolated_config, tmp_path, corpus_dir, monkeypatch):
    path = _frozen(tmp_path, corpus_dir)
    reads = _counting(monkeypatch)
    sn.load(path)
    tmp = path.with_name(".new")
    tmp.write_bytes(path.read_bytes())
    tmp.replace(path)
    sn.load(path)
    assert len(reads) == 2


def test_the_cache_keeps_the_header_never_a_delta_a_caller_read(isolated_config, tmp_path, corpus_dir,
                                                                 monkeypatch):
    path = _frozen(tmp_path, corpus_dir)
    _counting(monkeypatch)
    view = sn.load(path)
    assert view.delta.added                          # this caller reads its delta
    (_ident, held), = sn._LOADED.values()
    assert isinstance(held.delta, sn.LazyDelta) and held.delta._delta is None, "the delta left in the file"
    assert sn.load(path).delta._delta is None, "another caller's view reads its own"
