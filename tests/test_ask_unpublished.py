"""A hit whose record is newer than the published snapshot still shows its
pictures and its link (app/ask/unpublished.py; operator, 2026-12-17)."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ask import unpublished
from app.hold import figures as fig
from app.plugins.base import Figure

IMG = b"\xff\xd8\xff\xe0" + b"jpeg-bytes" * 50
SHA = hashlib.sha256(IMG).hexdigest()


class _Plugin:
    def __init__(self, unit: Path):
        self.unit = unit

    def read_figures(self, path, native_id, hrefs):
        out = {}
        for digest, href in hrefs.items():
            data = (self.unit / href).read_bytes()
            assert hashlib.sha256(data).hexdigest() == digest
            out[digest] = data
        return out


def _collection(unit: Path, name: str = "met"):
    return SimpleNamespace(name=name, plugin_instance=lambda: _Plugin(unit))


@pytest.fixture(autouse=True)
def _clear():
    unpublished._cache.clear()
    yield
    unpublished._cache.clear()


def _doc(uid: str):
    return SimpleNamespace(
        uid=uid, title="A bowl", creators=[], extra={"objectURL": "https://www.metmuseum.org/art/collection/search/1"},
        figures=[Figure(href="img.jpg", media_type="image/jpeg", sha256=SHA, bytes=len(IMG), caption="", seq=0)],
        origin_gaps=None)


def test_record_is_parsed_from_the_origin_unit(tmp_path, monkeypatch):
    (tmp_path / "img.jpg").write_bytes(IMG)
    row = {"uid": "met:1", "native_id": "1", "path": str(tmp_path / "1.json"), "txt_hash": "h"}
    monkeypatch.setattr(unpublished, "_row", lambda c, uid: row)
    from app import plugin_io
    monkeypatch.setattr(plugin_io, "stale_unit", lambda p, r, c=None: None)
    calls = []
    monkeypatch.setattr(plugin_io, "canonical_doc", lambda p, r: calls.append(r) or _doc(r["uid"]))
    rec = unpublished.record(_collection(tmp_path), "met:1")
    assert rec["uid"] == "met:1"
    assert rec["extra"]["objectURL"].endswith("/1")
    assert [f["hash"] for f in rec["figures"]] == [SHA]
    assert rec["_hrefs"] == {SHA: "img.jpg"}
    # kept per process: a second ask parses nothing
    assert unpublished.record(_collection(tmp_path), "met:1") is rec
    assert len(calls) == 1


def test_no_row_no_record(tmp_path, monkeypatch):
    monkeypatch.setattr(unpublished, "_row", lambda c, uid: None)
    assert unpublished.record(_collection(tmp_path), "met:2") is None


def test_its_plate_is_served_from_a_container_written_on_a_miss(tmp_path, monkeypatch):
    (tmp_path / "img.jpg").write_bytes(IMG)
    tree = tmp_path / "shard"
    monkeypatch.setattr(unpublished, "store", lambda shard_tree: tmp_path / "store")
    rec = {"uid": "met:1", "native_id": "1", "_locator": str(tmp_path / "1.json"), "_hrefs": {SHA: "img.jpg"}}
    path = unpublished.container(_collection(tmp_path), tree, rec, SHA)
    assert path is not None and path.is_file()
    assert fig.read_figure(path, SHA) == IMG
    assert fig.read_index(path)[SHA].bytes == len(IMG)
    # a hash the record does not name: none
    assert unpublished.container(_collection(tmp_path), tree, rec, "0" * 64) is None


def test_the_hit_reads_the_unpublished_record_when_the_snapshot_lacks_it(tmp_path, monkeypatch):
    from app.ask import figures as figures_mod, pictures
    from app.share import seeder
    from app import collections as collections_mod
    monkeypatch.setattr(seeder, "cached_snapshot", lambda tree: object())
    monkeypatch.setattr(figures_mod, "record_of", lambda *a, **k: None)
    monkeypatch.setattr(collections_mod, "by_name", lambda n: SimpleNamespace(name=n))
    want = {"uid": "met:1", "figures": [], "extra": {"objectURL": "u"}}
    monkeypatch.setattr(unpublished, "record", lambda c, uid: want if uid == "met:1" else None)
    codex = SimpleNamespace(step_of=None, slicing=None)
    from app.hold import codex as cx
    monkeypatch.setattr(cx, "is_step", lambda c: False)
    assert pictures._record(tmp_path, "met", codex, "met:1") is want
    monkeypatch.setattr(cx, "is_step", lambda c: True)
    assert pictures._record(tmp_path, "met", codex, "met:1") is None
