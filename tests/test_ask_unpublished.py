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
        origin_gaps=None, sections=[("", "A bowl of bronze.")])


def test_record_is_parsed_from_the_origin_unit(tmp_path, monkeypatch):
    (tmp_path / "img.jpg").write_bytes(IMG)
    row = {"uid": "met:1", "native_id": "1", "path": str(tmp_path / "1.json"), "txt_hash": "h"}
    monkeypatch.setattr(unpublished, "_row", lambda c, uid: row)
    from app.engines import plugin_io
    monkeypatch.setattr(plugin_io, "stale_unit", lambda p, r, c=None: None)
    calls = []
    monkeypatch.setattr(plugin_io, "canonical_doc", lambda p, r: calls.append(r) or _doc(r["uid"]))
    rec = unpublished.record(_collection(tmp_path), "met:1")
    assert rec["uid"] == "met:1"
    assert rec["extra"]["objectURL"].endswith("/1")
    assert [f["hash"] for f in rec["figures"]] == [SHA]
    assert rec["_hrefs"] == {SHA: "img.jpg"}
    from app.pack import records
    assert rec["content_hash"] == records.content_hash("A bowl", [["", "A bowl of bronze."]]), \
        "the records build's: a step-sister's reading of it is not stale"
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
    from app.engines import collections as collections_mod
    monkeypatch.setattr(seeder, "cached_snapshot", lambda tree: object())
    monkeypatch.setattr(figures_mod, "record_of", lambda *a, **k: None)
    monkeypatch.setattr(collections_mod, "by_name", lambda n: SimpleNamespace(name=n))
    want = {"uid": "met:1", "figures": [], "extra": {"objectURL": "u"}}
    monkeypatch.setattr(unpublished, "record", lambda c, uid: want if uid == "met:1" else None)
    codex = SimpleNamespace(step_of=None, slicing=None)
    assert pictures._record(tmp_path, "met", codex, "met:1") is want
    assert pictures._record(tmp_path, "met", codex, "met:2") is None


def test_her_hit_with_no_snapshot_is_described_from_her_reading_and_its_unpublished_source(tmp_path, monkeypatch):
    """louvre-described has no snapshot: every hit of hers showed nothing.
    Her reading, parsed by her own plugin from her corpus, names the source
    record; the source's unpublished record gives its pictures and its link,
    and a reading of the content it has now is not stale."""
    import json
    from app.engines import collections as collections_mod
    from app.ask import pictures
    from app.hold import collection as col
    from app.plugins.met import SOURCE as MET
    from app.plugins.step import SOURCE as STEP, source as step_source
    from app.share import seeder
    corpus = Path(__file__).parent / "fixtures" / "met" / "corpus"
    oid = 436535
    unit = corpus / f"objects/0436/{oid}"
    rows = {f"met:{oid}": {"uid": f"met:{oid}", "native_id": str(oid), "path": str(unit / "object.json"),
                           "txt_hash": "m"}}
    met = SimpleNamespace(name="met", plugin="met", plugin_instance=lambda: MET,
                          codex=SimpleNamespace(license=SimpleNamespace(cls="green"), step_of=None, slicing=None))
    monkeypatch.setattr(unpublished, "_row", lambda c, uid: rows.get(uid))
    src = unpublished.record(met, f"met:{oid}")
    sha = src["figures"][0]["hash"]
    n = step_source.native_id(f"met:{oid}", sha)
    text = "A bronze figure on a square base."
    reading = tmp_path / step_source.reading_path(n)
    reading.parent.mkdir(parents=True)
    reading.write_text(json.dumps({
        "source": {"uid": f"met:{oid}", "content_hash": src["content_hash"], "snapshot": "2026-11"},
        "figure_sha256": sha, "figure_origin_hash": "0" * 32, "text": text,
        "consistency": {"input_sha256": "1" * 64, "output_sha256": hashlib.sha256(text.encode()).hexdigest()},
        "unread": None}))
    rows[f"step:{n}"] = {"uid": f"step:{n}", "native_id": str(n), "path": str(reading), "txt_hash": "s"}
    her = SimpleNamespace(name="met-described", plugin="step", plugin_instance=lambda: STEP,
                          codex=SimpleNamespace(license=SimpleNamespace(cls="green"), plugin="step", slicing=None,
                                                step_of={"collection_id": "sha256:" + "a" * 64,
                                                         "method": {"model": {"label": "Q"}}}))
    by = {"met": met, "met-described": her}
    monkeypatch.setattr(collections_mod, "by_name", lambda name: by.get(name))
    monkeypatch.setattr(collections_mod, "load_all", lambda **k: list(by.values()))
    monkeypatch.setattr(col, "step_source", lambda root, codex: "met")
    monkeypatch.setattr(col, "shard_dir_of", lambda root, name: tmp_path / name)

    def no_snapshot(tree):
        raise FileNotFoundError("no snapshot")
    monkeypatch.setattr(seeder, "cached_snapshot", no_snapshot)
    result = {"hits": [{"chunk_id": f"step:{n}:0:1", "uid": f"step:{n}", "source_collection": "met-described"}]}
    pictures.attach(result, root=tmp_path, visible={"met", "met-described"})
    assert "withheld" not in result, result
    [h] = result["hits"]
    d = h["described"]
    assert d["source_uid"] == f"met:{oid}" and d["source_collection"] == "met"
    assert d["stale"] is False, "her reading names the content the source has now"
    assert d["pictures"]["link"].startswith("https://www.metmuseum.org/") and d["pictures"]["preview"]


def test_a_published_record_whose_pictures_its_rule_withheld_shows_those_held_since(tmp_path, monkeypatch):
    """Operator, 2026-12-17 ("this fucking show them!!!"): a snapshot record
    naming a "not-admitted" picture reads the record this node holds when
    that one has pictures; any other snapshot record is read as published."""
    from app.ask import figures as figures_mod, pictures
    from app.share import seeder
    from app.engines import collections as collections_mod
    snap_rec = {"uid": "louvre:1", "figures": [], "origin_gaps": [{"part": "a.jpg", "why": "not-admitted"}]}
    plain = {"uid": "louvre:2", "figures": [], "origin_gaps": [{"part": "b.jpg", "why": "absent"}]}
    monkeypatch.setattr(seeder, "cached_snapshot", lambda tree: object())
    monkeypatch.setattr(figures_mod, "record_of",
                        lambda tree, snap, uid, order: ({"louvre:1": snap_rec, "louvre:2": plain}[uid], None))
    monkeypatch.setattr(collections_mod, "by_name", lambda n: SimpleNamespace(name=n))
    held = {"uid": "louvre:1", "figures": [{"hash": SHA}]}
    monkeypatch.setattr(unpublished, "record", lambda c, uid: held)
    codex = SimpleNamespace(step_of=None, slicing=None)
    assert pictures._record(tmp_path, "louvre", codex, "louvre:1") is held
    assert pictures._record(tmp_path, "louvre", codex, "louvre:2") is plain
    monkeypatch.setattr(unpublished, "record", lambda c, uid: {"uid": uid, "figures": []})
    assert pictures._record(tmp_path, "louvre", codex, "louvre:1") is snap_rec, "nothing held since: as published"


def test_pictures_landed_later_are_parsed_again(tmp_path, monkeypatch):
    """The cache keys on the unit's mark too: a re-land changes the parse,
    not the notice's bytes (its txt_hash)."""
    from app.engines import plugin_io
    from app.rage import degraded
    unit = tmp_path / "1.json"
    unit.write_bytes(b"{}")
    row = {"uid": "louvre:1", "native_id": "1", "path": str(unit), "txt_hash": "h"}
    monkeypatch.setattr(unpublished, "_row", lambda c, uid: row)
    monkeypatch.setattr(plugin_io, "stale_unit", lambda p, r, c=None: None)
    calls = []
    monkeypatch.setattr(plugin_io, "canonical_doc", lambda p, r: calls.append(r) or _doc(r["uid"]))
    degraded.mark(unit, why="w", lacks=[], withheld=[{"part": "a.jpg", "url": "u", "why": "x"}])
    unpublished.record(_collection(tmp_path), "louvre:1")
    unpublished.record(_collection(tmp_path), "louvre:1")
    assert len(calls) == 1
    degraded.clear(unit)
    unpublished.record(_collection(tmp_path), "louvre:1")
    assert len(calls) == 2
