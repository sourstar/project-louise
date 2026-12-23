"""A snapshot nothing published names is DISCARDED, not superseded, and the
collection's records are built again from its own record lines, cut afresh:
the result is the snapshot a build by the book makes (RULE 1; wikipedia-v8's
2026-09, which listed 21.9 M twins of archive pages, 2026-10-30)."""
from __future__ import annotations

import json

import pytest

from app.store import db
from app.hold import collection as col, discard as discard_mod, part_store, records as rec, snapshot as sn
from app.hold.codex import CodexError
from app.pack import build as pack_build
from app.share import seeder
from tests.hold.test_build_and_snapshot import _build, _collection


def _manifest(root, corpus_dir):
    coll = rec._local_collection(root, "gutenberg", col.read(root, "gutenberg"), corpus_dir=corpus_dir)
    from app.engines import discovery
    con = db.connect(coll)
    if not con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]:
        discovery.sync_collection(con, coll)
    return con


def _parts(root) -> dict[str, bytes]:
    d = col.shard_dir_of(root, "gutenberg") / "records"
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*.jsonl.zst"))}


def _by_the_book(tmp_path, corpus_dir, without: str | None) -> tuple[dict, str]:
    root = _collection(tmp_path / "book")
    con = _manifest(root, corpus_dir)
    if without:
        con.execute("DELETE FROM documents WHERE uid=?", (without,))
    con.close()
    _build(root, corpus_dir, records_per_shard=1)
    return _parts(root), sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None).hash


def _discard(root, snapshot_id="2026-08", **kw):
    con = _manifest(root, None)
    try:
        return discard_mod.discard(root, "gutenberg", snapshot_id, con=con, **kw)
    finally:
        con.close()


def test_a_document_removed_after_the_snapshot_leaves_no_trace_in_the_one_made_again(
        isolated_config, tmp_path, corpus_dir, monkeypatch):
    root = _collection(tmp_path / "a")
    con = _manifest(root, corpus_dir)
    con.close()
    _build(root, corpus_dir, records_per_shard=1)
    first = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    index = root / "gutenberg" / "index"
    (index / "facets").mkdir(parents=True)
    (index / "facets" / "snapshot.json").write_text("{}")
    # the collection's text index and catalogue live in index/ too (its
    # fts_dir): they are the documents', not the snapshot's, and stay
    for kept in ("en/meta.json", "_catalog/meta.json"):
        (index / kept).parent.mkdir(parents=True, exist_ok=True)
        (index / kept).write_text("kept")
    con = _manifest(root, corpus_dir)
    gone = con.execute("SELECT uid FROM documents ORDER BY uid LIMIT 1").fetchone()[0]
    con.execute("DELETE FROM documents WHERE uid=?", (gone,))     # a twin, removed
    con.close()

    said = _discard(root, dry_run=True)
    assert said["discarded"] is False and seeder.current_snapshot(col.shard_dir_of(root, "gutenberg"))
    out = _discard(root)
    assert (out["hash"], out["parts"]) == (first.hash, len(first.shards))
    assert seeder.current_snapshot(col.shard_dir_of(root, "gutenberg")) is None
    assert _parts(root) == {}, "its parts moved aside with it"
    assert not (index / "facets").exists(), "what was derived from it goes"
    assert (index / "en" / "meta.json").read_text() == "kept" == (index / "_catalog" / "meta.json").read_text(), \
        "the text index and the catalogue are not the snapshot's"

    def never(*a, **k):
        raise AssertionError("a record the discarded snapshot lists was parsed")
    monkeypatch.setattr(pack_build, "_record_of", never)
    rec.build(root, "gutenberg", corpus_dir=corpus_dir, log=lambda *_: None, records_per_shard=1,
              records_from_discarded="2026-08")
    rec.write_validation(root, "gutenberg")
    monkeypatch.undo()
    again = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    parts, book_hash = _by_the_book(tmp_path, corpus_dir, without=gone)
    assert _parts(root) == parts, "the parts a build by the book cuts, byte for byte"
    assert again.hash == book_hash != first.hash
    assert again.previous is None and gone not in {u for u in again.delta.added}


def test_a_document_the_discarded_snapshot_lacks_is_parsed_not_skipped(
        isolated_config, tmp_path, corpus_dir):
    root = _collection(tmp_path / "a")
    con = _manifest(root, corpus_dir)
    late = dict(con.execute("SELECT * FROM documents ORDER BY uid DESC LIMIT 1").fetchone())
    con.execute("DELETE FROM documents WHERE uid=?", (late["uid"],))
    con.close()
    _build(root, corpus_dir, records_per_shard=1)
    sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    con = _manifest(root, corpus_dir)
    con.execute(f"INSERT INTO documents({','.join(late)}) VALUES({','.join('?' * len(late))})",
                list(late.values()))                               # admitted after the snapshot
    con.close()
    _discard(root)
    rec.build(root, "gutenberg", corpus_dir=corpus_dir, log=lambda *_: None, records_per_shard=1,
              records_from_discarded="2026-08")
    rec.write_validation(root, "gutenberg")
    again = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    parts, book_hash = _by_the_book(tmp_path, corpus_dir, without=None)
    assert _parts(root) == parts and again.hash == book_hash


def test_a_served_snapshot_or_one_a_later_names_is_not_discarded(isolated_config, tmp_path, corpus_dir):
    root = _collection(tmp_path / "a")
    _build(root, corpus_dir, records_per_shard=1)
    sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    con = _manifest(root, corpus_dir)
    db.set_control(con, seeder.CONTROL_KEY, json.dumps({"snapshot_id": "2026-08"}))
    with pytest.raises(CodexError, match="served it"):
        discard_mod.discard(root, "gutenberg", "2026-08", con=con)
    db.set_control(con, seeder.CONTROL_KEY, "")
    con.close()
    sn.create(root, "gutenberg", snapshot_id="2026-09", log=lambda *_: None)
    with pytest.raises(CodexError, match="not the latest"):
        _discard(root)
    assert seeder.current_snapshot(col.shard_dir_of(root, "gutenberg")).snapshot_id == "2026-09"
    assert _parts(root), "nothing moved"


def test_a_rebuild_from_a_snapshot_never_discarded_is_refused(isolated_config, tmp_path, corpus_dir):
    root = _collection(tmp_path / "a")
    with pytest.raises(CodexError, match="no discarded snapshot"):
        rec.build(root, "gutenberg", corpus_dir=corpus_dir, log=lambda *_: None,
                  records_from_discarded="2026-08")


def test_the_parts_stay_on_the_shard_s_own_filesystem_through_its_link(
        isolated_config, tmp_path, corpus_dir):
    """On the node a SHARD is a link to another mount (/shards/<name>, while
    state/ is on the SSD): a rename into state/ failed with EXDEV (München,
    2026-10-30). The discarded parts stay inside the SHARD, through its link."""
    import os
    root = _collection(tmp_path / "a")
    shard = col.shard_dir_of(root, "gutenberg")
    elsewhere = tmp_path / "shards" / "gutenberg"
    elsewhere.parent.mkdir()
    os.replace(shard, elsewhere)
    shard.symlink_to(elsewhere, target_is_directory=True)
    _build(root, corpus_dir, records_per_shard=1)
    first = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    _discard(root)
    held = elsewhere / discard_mod.DISCARDED / "2026-08"
    assert sorted(p.relative_to(held).as_posix() for p in held.rglob("*.jsonl.zst")) == \
        sorted(s.path for s in first.shards)
    assert (held / "snapshots" / "2026-08.json").is_file()
    assert not (root / "gutenberg" / "state" / "discarded").exists()
    assert discard_mod.held_records(root, "gutenberg", "2026-08").shard_dir == shard / ".discarded" / "2026-08"


def test_a_destination_on_another_filesystem_is_refused_before_anything_moves(
        isolated_config, tmp_path, corpus_dir, monkeypatch):
    root = _collection(tmp_path / "a")
    _build(root, corpus_dir, records_per_shard=1)
    sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    before = _parts(root)
    real = discard_mod._device
    monkeypatch.setattr(discard_mod, "_device", lambda p: real(p) + (".discarded" in str(p)))
    with pytest.raises(CodexError, match="EXDEV"):
        _discard(root)
    assert _parts(root) == before and seeder.current_snapshot(col.shard_dir_of(root, "gutenberg"))


def test_a_held_line_whose_unit_the_manifest_proves_changed_is_parsed_again(
        isolated_config, tmp_path, corpus_dir, monkeypatch):
    """2026-10-31: wikipedia's archive-layer lines were cut from locators
    without the page_props segment; the rows now name the whole unit, whose
    hash (txt_hash) is not the line's origin_hash. Such a line is parsed
    again (invariant 11); a row with no txt_hash is no evidence and its line
    is taken (RULE 1)."""
    root = _collection(tmp_path / "a")
    con = _manifest(root, corpus_dir)
    con.close()
    _build(root, corpus_dir, records_per_shard=1)
    sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    con = _manifest(root, corpus_dir)
    uids = [r["uid"] for r in con.execute("SELECT uid FROM documents ORDER BY uid")]
    changed, unknown = uids[0], uids[1]
    con.execute("UPDATE documents SET txt_hash='another-unit' WHERE uid=?", (changed,))
    con.execute("UPDATE documents SET txt_hash=NULL WHERE uid=?", (unknown,))
    con.commit()
    con.close()
    _discard(root)
    parsed: list[str] = []
    real = pack_build._record_of
    monkeypatch.setattr(pack_build, "_record_of",
                        lambda c, p, row: parsed.append(row["uid"]) or real(c, p, row))
    rec.build(root, "gutenberg", corpus_dir=corpus_dir, log=lambda *_: None, records_per_shard=1,
              records_from_discarded="2026-08")
    assert changed in parsed, "its unit changed: parsed again"
    assert unknown not in parsed, "no txt_hash is no evidence: its held line is taken"


# ---- a build between the snapshot and its discard (NeuRIS5, 2026-11-16) -------

def _rebuilt_after(tmp_path, corpus_dir):
    """Snapshot 2026-08, then a document removed and the records built again
    — no snapshot yet — as NeuRIS5 was rebuilt over its 11-15 snapshot: the
    build keeps 2026-08's versions under their superseded names and puts its
    own at the paths (shard.keep_superseded)."""
    root = _collection(tmp_path / "a")
    con = _manifest(root, corpus_dir)
    con.close()
    _build(root, corpus_dir, records_per_shard=2)
    first = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    con = _manifest(root, corpus_dir)
    # two books a part: the first English one gone, lang=en/00001 holds the
    # other alone — new bytes at the same path
    gone = con.execute("SELECT uid FROM documents WHERE lang='en' ORDER BY CAST(native_id AS INTEGER) "
                       "LIMIT 1").fetchone()[0]
    con.execute("DELETE FROM documents WHERE uid=?", (gone,))
    con.close()
    _build(root, corpus_dir, records_per_shard=2)
    shard = col.shard_dir_of(root, "gutenberg")
    kept = sorted(p.name for p in (shard / "records").rglob("*.2026-08.jsonl.zst"))
    assert kept, "the build kept 2026-08's versions under their superseded names"
    return root, first, shard, _parts(root)


def test_a_discard_after_a_build_moves_its_own_versions_never_the_build_s(isolated_config, tmp_path, corpus_dir):
    root, first, shard, before = _rebuilt_after(tmp_path, corpus_dir)
    new = {k: v for k, v in before.items() if ".2026-08." not in k}
    said = _discard(root, dry_run=True)
    assert said["superseded_name"] >= 1 and said["not_held"] == 0
    _discard(root)
    assert _parts(root) == new, "the build's parts stay at their paths; no superseded name is left"
    away = discard_mod.discarded_dir(root, "gutenberg", "2026-08")
    for e in first.shards:
        assert (away / e.path).stat().st_size == e.bytes, "each of 2026-08's own versions, at its path"
    again = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    assert all((shard / e.path).stat().st_size == e.bytes for e in again.shards)


def test_a_part_the_build_since_shares_stays_in_place_and_is_read_where_it_lies(
        isolated_config, tmp_path, corpus_dir):
    """Never a hard link (operator, 2026-11-27): a part the build since left
    as it was stays at its path in the SHARD, one name; the discarded folder
    names it (kept-in-place.json) beside a symbolic link, and the rebuild
    reads it there. Replaced since, it is refused, never read as 2026-08's."""
    import os
    root, first, shard, _before = _rebuilt_after(tmp_path, corpus_dir)
    said = _discard(root)
    away = discard_mod.discarded_dir(root, "gutenberg", "2026-08")
    kept = discard_mod.kept_in_place(away)
    assert kept and said["kept_for_the_build_since"] == len(kept)
    for rel, e in kept.items():
        here = shard / rel
        # one name: a plain file, or (B1) its link into the node's part store
        assert here.is_file() and here.stat().st_nlink == 1 and \
            (not here.is_symlink() or part_store.stored_target(here) is not None)
        assert (away / rel).is_symlink() and (away / rel).resolve() == here.resolve()
        assert e["bytes"] == here.stat().st_size and e["shared_with"].startswith("the records build since")
    assert not [p for p in away.rglob("*") if p.is_file() and not p.is_symlink() and p.stat().st_nlink > 1]
    held = discard_mod.held_records(root, "gutenberg", "2026-08")
    assert set(kept) <= set(held.paths)
    rel = sorted(kept)[0]
    tmp = (shard / rel).with_name("other")
    tmp.write_bytes(b"other bytes")
    os.replace(tmp, shard / rel)                    # a later build replaced it in place
    with pytest.raises(CodexError, match="holds other bytes now"):
        discard_mod.held_records(root, "gutenberg", "2026-08")


def test_a_discard_made_the_old_way_is_repaired(isolated_config, tmp_path, corpus_dir):
    """The discard before the fix moved the parts at their PATHS: the build's.
    The snapshot made after it lists parts the SHARD no longer has; `repair`
    brings them back and puts 2026-08's own versions aside."""
    root, first, shard, before = _rebuilt_after(tmp_path, corpus_dir)
    away = discard_mod.discarded_dir(root, "gutenberg", "2026-08")
    import os
    for rel, _root, size in discard_mod._entries(first):            # the old discard, by path
        if (shard / rel).is_file():
            (away / rel).parent.mkdir(parents=True, exist_ok=True)
            discard_mod._move(shard / rel, away / rel)     # a rename; a stored part's link re-made (B1)
    (away / "snapshots").mkdir(parents=True, exist_ok=True)
    os.replace(shard / "snapshots" / "2026-08.json", away / "snapshots" / "2026-08.json")
    sig = shard / "snapshots" / "2026-08.sig.json"
    if sig.is_file():
        os.replace(sig, away / "snapshots" / "2026-08.sig.json")
    # snapshot create now refuses parts it does not hold (the node's 3c froze
    # them): the build's are missing at their paths
    with pytest.raises(CodexError, match="not in the SHARD at their path and size"):
        sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    # the snapshot the node made then lists the build's parts (made here with
    # them in place, then they go where the old discard had put them)
    moved = [rel for rel, _r, _s in discard_mod._entries(first) if (away / rel).is_file()]
    for rel in moved:
        discard_mod._move(away / rel, shard / rel)
    again = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    for rel in moved:
        discard_mod._move(shard / rel, away / rel)
    lost = [e.path for e in again.shards if not (shard / e.path).is_file()]
    assert lost, "the reconcile's refusal: the latest snapshot's parts are not at their paths"
    plan = discard_mod.repair(root, "gutenberg", "2026-08")
    assert plan["applied"] is False and plan["back"] + plan["kept_in_place"] == len(lost) \
        and plan["not_found"] == 0
    discard_mod.repair(root, "gutenberg", "2026-08", dry_run=False)
    assert all((shard / e.path).stat().st_size == e.bytes for e in again.shards)
    assert not list(shard.rglob("*.2026-08.jsonl.zst")), "no superseded name left in the SHARD"
    for e in first.shards:
        assert (away / e.path).stat().st_size == e.bytes
    again2 = discard_mod.repair(root, "gutenberg", "2026-08")
    assert again2["back"] == again2["kept_in_place"] == again2["aside"] == 0, "idempotent"
    assert not [p for p in shard.rglob("*") if p.is_file() and not p.is_symlink() and p.stat().st_nlink > 1], \
        "no hard link anywhere in the SHARD"
