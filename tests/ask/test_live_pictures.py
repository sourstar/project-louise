"""A hit whose record is newer than the published snapshot (app/ask/live.py;
the operator, 2026-12-17: "Louvre and the met show no fucking image in the
result and the result has no link to show the original source"): its record
is the one this node holds, parsed from the collection's own corpus through
its manifest row — pictures, the link to the origin's page, the figure route
serving its plates by hash — and a record the manifest does not hold shows
nothing, as before."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import collections as collections_mod, licensing
from app.ask import figures as F, live, pictures as pc
from app.hold import collection as col
from app.plugins.met import SOURCE as MET
from app.share import seeder

CORPUS = Path(__file__).parents[1] / "fixtures" / "met" / "corpus"
OID = 436535
UNIT = CORPUS / f"objects/0436/{OID}"


@pytest.fixture
def met_held(tmp_path, monkeypatch):
    """The Met held with one object indexed and NO snapshot holding it."""
    manifest = tmp_path / "met" / "state" / "manifest.sqlite"
    manifest.parent.mkdir(parents=True)
    con = sqlite3.connect(manifest)
    con.execute("CREATE TABLE documents (uid TEXT PRIMARY KEY, source TEXT, native_id TEXT, path TEXT, "
                "error TEXT)")
    con.execute("INSERT INTO documents VALUES (?, 'met', ?, ?, NULL)",
                (f"met:{OID}", str(OID), str(UNIT / "object.json")))
    con.execute("INSERT INTO documents VALUES ('met:1', 'met', '1', ?, 'unindexable')",
                (str(CORPUS / "objects/0000/1/object.json"),))
    con.commit()
    con.close()
    codex = SimpleNamespace(collection_id="sha256:" + "a" * 64, license=SimpleNamespace(cls="green"),
                            step_of=None, plugin="met", slicing=None)
    c = SimpleNamespace(name="met", plugin="met", codex=codex, manifest_path=manifest)
    tree = tmp_path / "met" / "shard"
    monkeypatch.setattr(collections_mod, "by_name", lambda name: c if name == "met" else None)
    monkeypatch.setattr(collections_mod, "resolve_seen", lambda root, ref: ("met", codex))
    monkeypatch.setattr(col, "shard_dir_of", lambda root, name: tree)

    def no_snapshot(t):
        raise FileNotFoundError("no snapshot")
    monkeypatch.setattr(seeder, "cached_snapshot", no_snapshot)
    monkeypatch.setattr(licensing, "state_for", lambda c: "acknowledged")
    live._cache.clear()
    return SimpleNamespace(root=tmp_path, codex=codex, c=c, tree=tree)


def test_a_hit_newer_than_the_snapshot_gets_its_pictures_and_the_link(met_held):
    rec = pc._record(met_held.root, "met", met_held.codex, f"met:{OID}")
    assert rec is not None, "the record this node holds, though no snapshot holds it"
    pics = pc.of_record("met", MET, rec)
    assert pics["link"] == rec["extra"]["objectURL"] and pics["link"].startswith("https://www.metmuseum.org/")
    assert pics["preview"] is not None and pics["preview"]["by"] == "source", "the Met's own small image"
    assert len(pics["downloads"]) == 5
    doc = MET.parse(MET.fetch(SimpleNamespace(source_id="met", native_id=str(OID),
                                              locator=str(UNIT / "object.json"))))
    assert rec["figures"] == [f.as_record() for f in doc.figures], "the figures the next snapshot will publish"
    assert pc._record(met_held.root, "met", met_held.codex, "met:1") is None, "a row in error: nothing"
    assert pc._record(met_held.root, "met", met_held.codex, "met:999") is None, "not indexed: nothing"


def test_the_attach_puts_pictures_and_the_link_on_a_hit_newer_than_the_snapshot(met_held, monkeypatch):
    monkeypatch.setattr(collections_mod, "load_all", lambda **k: [met_held.c])
    result = {"hits": [{"chunk_id": f"met:{OID}:0:1", "uid": f"met:{OID}", "source_collection": "met"}]}
    pc.attach(result, root=met_held.root, visible={"met"})
    [h] = result["hits"]
    assert "withheld" not in result
    assert h["pictures"]["link"].startswith("https://www.metmuseum.org/")
    assert h["pictures"]["preview"]["url"].startswith(pc.FIGURE_ROUTE)


def test_the_figure_route_serves_a_plate_of_a_record_newer_than_the_snapshot(met_held, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.ask import api
    monkeypatch.setattr(collections_mod, "louise_root", lambda: met_held.root)
    rec = live.record(met_held.c, f"met:{OID}")
    first = rec["figures"][0]
    data, media = F.figure_bytes("met", f"met:{OID}", first["hash"])
    on_disk = {hashlib.sha256(p.read_bytes()).hexdigest(): p for p in UNIT.iterdir() if p.is_file()}
    assert data == on_disk[first["hash"]].read_bytes(), "the origin's file, checked by its hash"
    assert media == first["media_type"]
    kept = list((met_held.tree.parent / "state").rglob("*.figures"))
    assert len(kept) == 1, "kept as a one-plate container under the preview store (derived data)"
    with pytest.raises(F.FigureNotServed, match="names no figure") as e:
        F.figure_bytes("met", f"met:{OID}", "sha256:" + "ee" * 32)
    assert e.value.status == 404
    with pytest.raises(F.FigureNotServed, match="no record held"):
        F.figure_bytes("met", "met:999", first["hash"])
    app = FastAPI()
    app.include_router(api.router)
    r = TestClient(app).get("/api/ask/figure", params={"collection": "met", "uid": f"met:{OID}",
                                                       "hash": first["hash"], "download": "1"})
    assert r.status_code == 200 and r.content == data


def test_a_plate_the_origin_no_longer_gives_is_not_served(met_held, monkeypatch, tmp_path):
    rec = live.record(met_held.c, f"met:{OID}")
    first = rec["figures"][0]

    def changed(self, path, native_id, hrefs):
        raise ValueError("not the image the record names")
    monkeypatch.setattr(type(MET), "read_figures", changed)
    with pytest.raises(F.FigureNotServed, match="not held here yet"):
        F.figure_bytes("met", f"met:{OID}", first["hash"])


def test_her_hit_with_no_snapshot_is_described_from_her_reading_and_the_source_held(met_held, monkeypatch):
    """louvre-described had no snapshot at all: every hit of hers showed nothing."""
    import json
    from app.plugins.step import source as step_source
    src = live.record(met_held.c, f"met:{OID}")
    sha = src["figures"][0]["hash"]
    n = step_source.native_id(f"met:{OID}", sha)
    text = "A bronze figure on a square base."
    reading = met_held.root / "her" / "corpus" / step_source.reading_path(n)
    reading.parent.mkdir(parents=True)
    reading.write_text(json.dumps({
        "source": {"uid": f"met:{OID}", "content_hash": src["content_hash"], "snapshot": "2026-11"},
        "figure_sha256": sha, "figure_origin_hash": "0" * 32, "text": text,
        "consistency": {"input_sha256": "1" * 64, "output_sha256": hashlib.sha256(text.encode()).hexdigest()},
        "unread": None}))
    manifest = met_held.root / "her" / "state" / "manifest.sqlite"
    manifest.parent.mkdir(parents=True)
    con = sqlite3.connect(manifest)
    con.execute("CREATE TABLE documents (uid TEXT PRIMARY KEY, source TEXT, native_id TEXT, path TEXT, "
                "error TEXT)")
    con.execute("INSERT INTO documents VALUES (?, 'step', ?, ?, NULL)", (f"step:{n}", str(n), str(reading)))
    con.commit()
    con.close()
    her_codex = SimpleNamespace(collection_id="sha256:" + "b" * 64, license=SimpleNamespace(cls="green"),
                                plugin="step", step_of={"collection_id": met_held.codex.collection_id,
                                                        "method": {"model": {"label": "Q"}}})
    her = SimpleNamespace(name="met-described", plugin="step", codex=her_codex, manifest_path=manifest)
    by = {"met": met_held.c, "met-described": her}
    monkeypatch.setattr(collections_mod, "by_name", lambda name: by.get(name))
    monkeypatch.setattr(collections_mod, "load_all", lambda **k: list(by.values()))
    monkeypatch.setattr(col, "step_source", lambda root, codex: "met")
    result = {"hits": [{"chunk_id": f"step:{n}:0:1", "uid": f"step:{n}", "source_collection": "met-described"}]}
    pc.attach(result, root=met_held.root, visible={"met", "met-described"})
    [h] = result["hits"]
    d = h["described"]
    assert d["source_uid"] == f"met:{OID}" and d["source_collection"] == "met" and not d["stale"]
    assert d["pictures"]["link"].startswith("https://www.metmuseum.org/") and d["pictures"]["preview"]
