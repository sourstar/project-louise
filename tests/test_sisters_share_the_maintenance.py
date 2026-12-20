"""Sisters share the maintainer's passes (W4 of docs/notes/sisters-share-the-work.md;
operator, 2026-12-20; 02 §2.7; app/hold/maintain_share.py): what a sister of
one parse already computed is copied for the same key — a version's
amendment rows for the same record version, a part's edges, facet postings
and (uid, hash) list for the same pieces root, the anchor for the same URL —
and the copying sister never computes it."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from app.engines import collections as collections_mod, validity
from app.hold import maintain_share, parse_share, text_index
from app.node import worker_maintain
from app.store import db


@pytest.fixture(autouse=True)
def _fresh():
    text_index.invalidate()
    yield
    text_index.close_writer_connections()
    text_index.invalidate()


def _collection(root: Path, name: str):
    return collections_mod.Collection(
        name=name, plugin="normattiva", profile=None, embed_mode_default=None,
        corpus_dir=root / "corpus", manifest_path=root / name / "state" / "manifest.sqlite",
        fts_dir=root / name / "index", lance_dir=root / name / "lance",
        embed=collections_mod.EmbedRecipe(url="http://cpu-encoder:1", api="openai", model="m",
                                          dtype="f16", ctx=512, dim=8, concurrency=2))


def _old_manifest(path: Path, stale: bool) -> None:
    """A manifest from before AMENDMENTS_VERSION: the table's rows in the old
    labelled form (`codicecivile-art2043`) where `stale`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE validity_amendments (stated_by TEXT NOT NULL, target TEXT NOT NULL,
          article TEXT NOT NULL DEFAULT '', amending TEXT NOT NULL DEFAULT '', day INTEGER,
          kind TEXT NOT NULL, PRIMARY KEY (stated_by, target, article, amending, kind));
        CREATE INDEX idx_validity_amendments_target ON validity_amendments(target, article);
    """)
    if stale:
        old.executescript("""
            INSERT INTO validity_amendments VALUES ('normattiva:1', 'urn:x', 'codicecivile-art2043', '', NULL, 'm');
            INSERT INTO validity_amendments VALUES ('normattiva:2', 'urn:x', 'norme-art227', '', NULL, 'm');
            INSERT INTO validity_amendments VALUES ('normattiva:3', 'urn:x', '5', '', NULL, 'm');
        """)
    old.commit()
    old.close()


def _versions(con, txt: dict[int, str]) -> None:
    for nid in (1, 2, 3):
        con.execute("INSERT INTO documents(uid, source, native_id, path, txt_hash, rdf_done) VALUES(?,?,?,?,?,1)",
                    (f"normattiva:{nid}", "normattiva", str(nid), f"/x/{nid}", txt[nid]))
        con.execute("INSERT INTO validity(uid, native_id, work, valid_from) VALUES(?,?,?,20200101)",
                    (f"normattiva:{nid}", nid, "cc-work"))


@pytest.fixture
def pair(tmp_path, isolated_config, monkeypatch):
    """`alpha` writes the group's parse and has re-derived (her table at this
    version, the rows of the new form); `beta` copies the parse and holds an
    old table. Version 2 is a different record in beta (another origin
    unit's bytes)."""
    monkeypatch.setattr(worker_maintain, "_maintenance_allowed", lambda: True)
    root = tmp_path / "collections"
    a, b = _collection(root, "alpha"), _collection(root, "beta")
    _old_manifest(Path(b.manifest_path), stale=True)
    Path(a.manifest_path).parent.mkdir(parents=True)
    acon, bcon = db.connect(a), db.connect(b)
    _versions(acon, {1: "t1", 2: "t2", 3: "t3"})
    _versions(bcon, {1: "t1", 2: "other", 3: "t3"})
    acon.executemany("INSERT INTO validity_amendments(stated_by, target, article, amending, day, kind) "
                     "VALUES(?,?,?,?,?,?)",
                     [("normattiva:1", "urn:x", "CODICE CIVILE|2043", "", None, "m"),
                      ("normattiva:1", "urn:x", "CODICE CIVILE|12", "", None, "m"),
                      ("normattiva:2", "urn:x", "Norme|227", "", None, "m"),
                      ("normattiva:3", "urn:x", "5", "", None, "m")])
    validity.mark_amendments_current(acon)
    acon.commit()
    bcon.commit()
    assert validity.amendments_current(acon) and not validity.amendments_current(bcon)
    group = parse_share.Group(writer="alpha", sources=(Path(a.manifest_path),), names=("alpha",))
    monkeypatch.setattr(parse_share, "group", lambda c: group if c.name == "beta" else parse_share.ALONE)
    monkeypatch.setattr(validity, "declared", lambda c: object())
    monkeypatch.setattr(validity, "amendments_of_part",
                        lambda *a, **k: pytest.fail("a copying sister reads no part"))
    from app.pack import records as pack_records
    monkeypatch.setattr(pack_records, "iter_fields", lambda *a, **k: pytest.fail("no part is read"))
    return NS(a=a, b=b, acon=acon, bcon=bcon, group=group)


def _amends(con, uid):
    return sorted(tuple(r) for r in con.execute(
        "SELECT target, article, amending, day, kind FROM validity_amendments WHERE stated_by=?", (uid,)))


def test_a_copying_sister_takes_her_writer_s_re_derived_amendments_and_reads_no_part(pair):
    assert worker_maintain._rederive_amendments(pair.bcon, pair.b) is True
    assert validity.amendments_current(pair.bcon)
    for uid in ("normattiva:1", "normattiva:3"):
        assert _amends(pair.bcon, uid) == _amends(pair.acon, uid), "the same record: the writer's rows"
    # version 2 is another record here: never copied; it still held a row of
    # the old form, so its rdf stage is reset and the parse copy brings it
    assert _amends(pair.bcon, "normattiva:2") == [("urn:x", "norme-art227", "", None, "m")]
    rdf = dict(pair.bcon.execute("SELECT uid, rdf_done FROM documents"))
    assert rdf == {"normattiva:1": 1, "normattiva:2": 0, "normattiva:3": 1}
    assert db.get_control(pair.bcon, maintain_share.AMENDMENTS_COPY_KEY) is None
    assert worker_maintain._rederive_amendments(pair.bcon, pair.b) is False, "once"


def test_a_copying_sister_waits_for_her_writer_and_never_re_derives(pair):
    validity_key = validity.AMENDMENTS_VERSION_KEY
    pair.acon.execute("UPDATE control SET value='1' WHERE key=?", (validity_key,))
    pair.acon.commit()
    assert worker_maintain._rederive_amendments(pair.bcon, pair.b) is False, "deferred, nothing read"
    assert not validity.amendments_current(pair.bcon)
    assert _amends(pair.bcon, "normattiva:1") == [("urn:x", "codicecivile-art2043", "", None, "m")]


def test_a_copy_stopped_between_windows_resumes_after_them(pair, monkeypatch):
    monkeypatch.setattr(maintain_share, "COPY_WINDOW", 1)
    calls = []
    out = maintain_share.copy_amendments(pair.bcon, pair.b, Path(pair.a.manifest_path),
                                         should_stop=lambda: calls.append(1) or len(calls) > 1)
    assert out == {"copied": 1, "reset": 0, "windows": 1, "done": False}
    assert db.get_control(pair.bcon, maintain_share.AMENDMENTS_COPY_KEY) == "normattiva:1"
    assert not validity.amendments_current(pair.bcon), "unmarked until the walk ends"
    out = maintain_share.copy_amendments(pair.bcon, pair.b, Path(pair.a.manifest_path))
    assert out["done"] and out["copied"] == 1 and validity.amendments_current(pair.bcon)
    assert _amends(pair.bcon, "normattiva:1") == _amends(pair.acon, "normattiva:1")


# ---- edges, by the relation shard's root ----------------------------------------------

def test_a_relation_shard_a_sister_indexed_at_the_same_root_is_copied_not_read(tmp_path, monkeypatch):
    from app.ask import traverse
    from app.pack import records as pack_records
    sister = tmp_path / "sister.sqlite"
    scon = sqlite3.connect(sister, isolation_level=None)
    traverse.ensure_schema(scon)
    scon.executemany("INSERT INTO relations VALUES(?,?,?,?,?)",
                     [("u:1", "u:2", "cites", "2026-08", "relations/a.jsonl.zst"),
                      ("u:2", "u:3", "cites", "2026-08", "relations/a.jsonl.zst")])
    scon.execute("INSERT INTO relations_indexed VALUES('relations/a.jsonl.zst', 'sha256:rr')")
    scon.close()
    tree = tmp_path / "shard"
    (tree / "relations").mkdir(parents=True)
    (tree / "relations" / "b.jsonl.zst").write_bytes(b"")
    snap = NS(relations=[NS(path="relations/b.jsonl.zst", root="sha256:rr")])
    monkeypatch.setattr(pack_records, "iter_records", lambda p: pytest.fail("the shard is not read again"))
    con = sqlite3.connect(":memory:", isolation_level=None)       # autocommit, as the manifests are
    con.row_factory = sqlite3.Row
    out = traverse.index_edges(con, tree, snap, sisters=[sister])
    assert out == {"shards": 1, "edges": 2, "skipped": 0, "copied": 1}
    assert sorted(tuple(r) for r in con.execute("SELECT * FROM relations")) == [
        ("u:1", "u:2", "cites", "2026-08", "relations/b.jsonl.zst"),
        ("u:2", "u:3", "cites", "2026-08", "relations/b.jsonl.zst")], "her own shard path"
    assert traverse.index_edges(con, tree, snap, sisters=[sister])["skipped"] == 1


# ---- facet postings read out of the parts, by the part's root -------------------------

def test_facet_postings_of_a_part_a_sister_read_at_the_same_root_are_copied(tmp_path, monkeypatch):
    from app.ask import fieldvalues, filters, ranges
    snap = NS(shards=[NS(path="p1", root="sha256:p1", records=2)])
    for d in ("a", "b"):
        (tmp_path / d / "shard").mkdir(parents=True)
        (tmp_path / d / "shard" / "p1").write_bytes(b"")
    monkeypatch.setattr(ranges, "_read_part", lambda p, f: {
        "rows": [(1990, 1990, 1), (2001, 2001, 2)], "records": 2, "unparsed": 0, "type": "number",
        "lo_min": 1990, "lo_text": "1990", "hi_max": 2001, "hi_text": "2001"})
    monkeypatch.setattr(fieldvalues, "_read_part", lambda p, fs: {
        f: {"rows": [("x", 1), ("y", 2)], "records": 2, "unparsed": 0} for f in fs})
    facets_ = [{"field": "extra.k", "kind": "flat"}]
    acon = filters.connect(tmp_path / "a" / "index")
    ra = ranges.index(acon, "extra.year", shard_dir=tmp_path / "a" / "shard", snapshot=snap, snapshot_id="A",
                      rows_bound=10)
    fa = fieldvalues.index(acon, facets_, shard_dir=tmp_path / "a" / "shard", snapshot=snap, snapshot_id="A",
                           rows_bound=10, max_distinct=10)
    acon.close()
    monkeypatch.setattr(ranges, "_read_part", lambda *a: pytest.fail("the part is not read again"))
    monkeypatch.setattr(fieldvalues, "_read_part", lambda *a: pytest.fail("the part is not read again"))
    bcon = filters.connect(tmp_path / "b" / "index")
    rb = ranges.index(bcon, "extra.year", shard_dir=tmp_path / "b" / "shard", snapshot=snap, snapshot_id="B",
                      rows_bound=10, sisters=[tmp_path / "a" / "index"])
    fb = fieldvalues.index(bcon, facets_, shard_dir=tmp_path / "b" / "shard", snapshot=snap, snapshot_id="B",
                           rows_bound=10, max_distinct=10, sisters=[tmp_path / "a" / "index"])
    assert rb == ra
    assert {k: {**v, "snapshot_id": None} for k, v in fb.items()} == \
        {k: {**v, "snapshot_id": None} for k, v in fa.items()}
    acon = filters.connect(tmp_path / "a" / "index")
    for q in ("SELECT field, lo, hi, native_id FROM range_postings ORDER BY 1, 2, 4",
              "SELECT field, value, native_id FROM value_postings ORDER BY 1, 2, 3"):
        assert [tuple(r) for r in bcon.execute(q)] == [tuple(r) for r in acon.execute(q)]
    assert [tuple(r) for r in bcon.execute("SELECT field, snapshot_id FROM built ORDER BY 1")] == [
        ("extra.k", "B"), ("extra.year", "B")], "built for her own snapshot"


# ---- a part's (uid, hash) list, by its root -------------------------------------------

def test_a_part_s_hashes_a_sister_read_at_the_same_root_are_taken_from_her(tmp_path, monkeypatch):
    from app.hold import land
    from app.share import possession
    leaf = tmp_path / "beta" / "state" / "share" / possession.PARTS / "abc.json"
    leaf.parent.mkdir(parents=True)
    leaf.write_text(json.dumps([["u1", "h1"], ["u2", "h2"]]))
    monkeypatch.setattr(land, "records_for", lambda *a, **k: pytest.fail("the part is not read"))
    shard = NS(root="sha256:abc", slice="s", n=1)
    got = possession.part_records(tmp_path, "alpha", None, shard, also=("beta",))
    assert got == [("u1", "h1"), ("u2", "h2")]
    assert (tmp_path / "alpha" / "state" / "share" / possession.PARTS / "abc.json").is_file(), "hers now"


# ---- the anchor, by its URL ------------------------------------------------------------

def test_the_anchor_is_fetched_once_a_day_per_url_and_taken_by_her_sister(tmp_path, monkeypatch):
    from app.hold import anchor
    from app.node import worker_maintain as wm
    root = tmp_path / "collections"
    cert = NS(anchor="https://example.org/anchor.json", key="ed25519:" + "aa" * 32)
    mk = lambda n, cid: NS(name=n, manifest_path=root / n / "state" / "manifest.sqlite",   # noqa: E731
                           codex=NS(publication="certified", certifier=cert, collection_id=cid))
    a, b = mk("alpha", "sha256:" + "01" * 32), mk("beta", "sha256:" + "02" * 32)
    doc = {"kind": anchor.KIND, "version": anchor.VERSION, "keys": [{"key": cert.key, "valid_from": "x"}],
           "collections": [a.codex.collection_id, b.codex.collection_id]}
    anchor.record(root, "alpha", a.codex, document=doc, now=1000.0)
    monkeypatch.setattr(parse_share, "sisters", lambda c: [a] if c.name == "beta" else [b])
    monkeypatch.setattr(anchor, "fetch", lambda *a, **k: pytest.fail("the same URL is not fetched twice"))
    monkeypatch.setattr(collections_mod, "louise_root", lambda: tmp_path)
    monkeypatch.setattr(wm.fetch_switches, "mode_fetches", lambda s: True)
    monkeypatch.setattr(wm.db, "log_event", lambda *a, **k: None)
    monkeypatch.setattr(wm.time, "time", lambda: 2000.0)
    assert wm._refresh_anchor(None, b) is True
    st = anchor.read_state(root, "beta", b.codex)
    assert st["document"] == doc and st["fetched_at"] == 1000.0, "at the time it was fetched"
    assert anchor.status(root, "beta", b.codex, now=2000.0)["state"] == anchor.ANCHORED
    # her sister's is not newer than hers: nothing taken, she fetches herself
    assert maintain_share.adopt_anchor(root, b, now=2000.0) is None
    # a day later her sister's document is too old to take
    anchor.record(root, "beta", b.codex, document=None, now=1500.0, error="x")
    assert maintain_share.adopt_anchor(root, b, now=1000.0 + anchor.REFRESH_S) is None
