"""tests/hold/test_carry.py — a new collection with the same records takes the
old one's parts (G3), local state (G1) and, by provenance, its vectors (G2).

docs/notes/v5-migration.md; amendment A1 (02 §2.4/§2.7, 03 §3.5). The fixture
is the migration in small: two gutenberg collections from one recipe, the old
at Codex version 4 (its layers carry no `input`) and the new at version 5 —
identical records, different spaces.
"""
import json
import os
import shutil
import sqlite3
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from app.store import db
from app.engines import embeddings, spaces
from app.hold import carry, collection as col, records as rec, seed, snapshot as sn
from app.hold.codex import CodexError, Parser
from app.pack import build as pack_build
from tests.hold.conftest import KEY, NOW, PLATFORM, fake_embed, fake_query_embed
from tests.hold.test_template import SPACE, recipe

ARCHIVE = "genesis:medcpt-pubmed"
quiet = lambda *_a, **_k: None                       # noqa: E731


class Stopped(Exception):
    """A stop between two steps of a window."""


def _create(root, name, **kw):
    return col.create_from_recipe(root, "gutenberg", recipe(**kw.pop("over", {})),
                                  platform_image=PLATFORM, embed=fake_embed,
                                  embed_query=fake_query_embed, name=name, key=KEY, now=NOW,
                                  **kw)


def _old(tmp_path, corpus_dir):
    """`old`, built and frozen: version 4, the live collections' shape."""
    root = tmp_path / "collections"
    old = _create(root, "old", space_version=4)
    rec.build(root, "old", corpus_dir=corpus_dir, records_per_shard=2, log=quiet)
    rec.write_validation(root, "old")
    sn.create(root, "old", snapshot_id="2026-08", log=quiet)
    return root, old


@pytest.fixture
def pair(isolated_config, tmp_path, corpus_dir):
    root, old = _old(tmp_path, corpus_dir)
    new = _create(root, "new")
    rec.write_validation(root, "new")
    assert old.version == 4 and new.version == 5
    assert old.space_id != new.space_id and old.collection_id != new.collection_id
    return root, old, new


def _seeded(root):
    out = seed.seed_shards(root, "new", "old", log=quiet)
    snap = sn.create(root, "new", snapshot_id=out["snapshot_id"], log=quiet)
    return out, snap


# ---- G3: the SHARD seeded from identical parts ------------------------------

def test_the_parts_are_the_sources_copied_and_the_snapshot_names_the_same_parts(pair):
    """Never hard-linked (operator, 2026-11-27, app/format/file_copy.py), and
    held ONCE (operator, 2026-12-20, choice A; app/hold/part_store.py): both
    SHARDs name the one stored file by a symbolic link."""
    root, old, new = pair
    out, snap = _seeded(root)
    src = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    assert out["snapshot_id"] == snap.snapshot_id == "2026-08"
    assert [s.to_dict() for s in snap.shards] == [s.to_dict() for s in src.shards]
    assert snap.collection_id == new.collection_id and snap.previous is None
    assert out["parts"] == {"copied": len(src.shards), "present": 0}
    for s in snap.shards:
        a, b = root / "old" / "shard" / s.path, root / "new" / "shard" / s.path
        assert a.read_bytes() == b.read_bytes()
        assert a.is_symlink() and b.is_symlink() and os.path.samefile(a, b)
        assert os.stat(a).st_nlink == os.stat(b).st_nlink == 1
    claim = json.loads((root / "new" / "state" / "build" / rec.STAGING_CLAIM).read_text())
    assert claim["collection_id"] == new.collection_id


def test_a_seed_that_does_not_fit_copies_nothing(pair, monkeypatch):
    from app.format import file_copy
    from app.hold import part_store
    monkeypatch.setattr(part_store, "shares_store", lambda a, b: False)   # two filesystems: a copy
    root, _old, _new = pair
    monkeypatch.setattr(file_copy, "free_bytes", lambda where: 1)
    with pytest.raises(file_copy.NoRoom, match="nothing was copied"):
        seed.seed_shards(root, "new", "old", log=quiet)
    src = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    assert src.shards and not any((root / "new" / "shard" / s.path).exists() for s in src.shards)


def test_a_seeded_snapshot_is_byte_for_byte_a_built_one(pair, tmp_path, corpus_dir):
    """RULE 1's test: indistinguishable from the by-the-book artefact. The
    same Codex built from the origin in another root gives the same file."""
    root, _old_codex, _new = pair
    _out, seeded = _seeded(root)
    other = tmp_path / "by-the-book" / "collections"
    _create(other, "new")
    rec.build(other, "new", corpus_dir=corpus_dir, records_per_shard=2, log=quiet)
    rec.write_validation(other, "new")
    built = sn.create(other, "new", snapshot_id="2026-08", log=quiet)
    assert seeded.canonical() == built.canonical() and seeded.hash == built.hash

    def rows(r):
        con = sqlite3.connect(r / "new" / "state" / "build" / pack_build.BUILD_DIR
                              / pack_build.BUILD_DB)
        try:
            return con.execute("SELECT slice, n, path, records, chunks, bytes, root, "
                               "records_root, chunks_root, first_native_id, last_native_id, "
                               "first_uid, last_uid, last_ord FROM shards ORDER BY slice, n"
                               ).fetchall()
        finally:
            con.close()
    assert rows(root) == rows(other), "the build database a build of it would leave"


def test_seeding_again_is_nothing_to_do(pair):
    root, _old_codex, _new = pair
    first, a = _seeded(root)
    again, b = _seeded(root)
    assert again["parts"]["present"] == sum(first["parts"].values())
    assert again["build_db"] == "present" and a.hash == b.hash


def test_a_part_already_in_the_target_with_other_bytes_is_never_overwritten(pair):
    root, _old_codex, _new = pair
    src = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    stray = root / "new" / "shard" / src.shards[0].path
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"not the part")
    with pytest.raises(CodexError, match="never overwritten"):
        seed.seed_shards(root, "new", "old", log=quiet)
    assert stray.read_bytes() == b"not the part"


def test_a_source_part_re_issued_since_its_snapshot_is_refused(pair):
    root, _old_codex, _new = pair
    src = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    p = root / "old" / "shard" / src.shards[0].path
    # re-issued: the PATH replaced, as every writer of a SHARD does (a part
    # is a link into the node's store, never written through: B1)
    data = p.read_bytes() + b"\0"
    p.unlink()
    p.write_bytes(data)
    with pytest.raises(CodexError, match="no longer holds"):
        seed.seed_shards(root, "new", "old", log=quiet)
    assert not (root / "new" / "shard" / src.shards[0].path).exists()


def test_a_record_deciding_difference_is_refused_before_anything_moves(pair):
    root, old, new = pair
    other = col.create(root, replace(new, parser=Parser("gutenberg", 99)), name="other")
    assert seed.record_differences(old, other) == ["parser"]
    assert seed.record_differences(old, new) == [], "a new space decides no record"
    with pytest.raises(CodexError, match="parser"):
        seed.seed_shards(root, "other", "old", log=quiet)
    assert not (root / "other" / "state").exists()


def test_the_source_and_its_snapshot_split_from_the_reference():
    cid = "sha256:" + "ab" * 32
    assert seed.split_ref("old") == ("old", None)
    assert seed.split_ref("old:2026-08") == ("old", "2026-08")
    assert seed.split_ref(f"{cid}:2026-W36") == (cid, "2026-W36")
    assert seed.split_ref(cid) == (cid, None)


def test_the_command_seeds_then_freezes(pair, monkeypatch):
    from app.surfaces import louise
    root, _old_codex, new = pair
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", PLATFORM)
    assert louise.main(["hold", "snapshot", "create", "new", "--root", str(root),
                        "--shards-from", "old:2026-08"]) == 0
    snap = sn.load(root / "new" / "shard" / "snapshots" / "2026-08.json")
    assert snap.collection_id == new.collection_id and snap.records == 3


def test_a_holder_copies_the_parts_it_has_and_keeps_the_snapshot_it_holds(pair, monkeypatch, capsys):
    """Perugia, 2026-10-21: adopting the node's twin, `snapshot create
    --shards-from` refused at the first figures container its gutenberg
    never held (101 GB; its file takes records and vectors). A peer that
    already holds the snapshot (fetched, signed by its creator) is a
    HOLDER: the parts its source has are copied, a part neither holds is
    absent, and nothing is computed or signed; the creator still needs every
    part."""
    from app.surfaces import louise
    from app.hold import seed as seed_mod
    root, _old_codex, new = pair
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", PLATFORM)
    _out, snap = _seeded(root)                      # the creator's run: new holds the snapshot
    raw = (root / "new" / "shard" / "snapshots" / f"{snap.snapshot_id}.json").read_bytes()
    paths = [p for p, _b, _r in seed_mod.parts_of(snap)]
    assert len(paths) >= 2
    gone_everywhere, relinked = paths[0], paths[1]
    for name in ("old", "new"):
        (root / name / "shard" / gone_everywhere).unlink()
    (root / "new" / "shard" / relinked).unlink()
    assert seed_mod.holds_the_snapshot(root, "new", seed_mod.latest_snapshot(root, "old", snap.snapshot_id))
    assert louise.main(["hold", "snapshot", "create", "new", "--root", str(root),
                        "--shards-from", f"old:{snap.snapshot_id}"]) == 0
    err = capsys.readouterr().err
    assert "holds 2026-08 already" in err and "1 not held by old" in err
    assert (root / "new" / "shard" / relinked).is_file() and not (root / "new" / "shard" / gone_everywhere).exists()
    assert (root / "new" / "shard" / "snapshots" / f"{snap.snapshot_id}.json").read_bytes() == raw, "kept as fetched"
    # the creator's rule is unchanged: a target without the snapshot needs every part
    with pytest.raises(CodexError, match="the source SHARD does not hold it"):
        seed_mod._copy(root / "old" / "shard" / gone_everywhere, root / "elsewhere" / "x", snap.shards[0].root)


# ---- G1: carry ----------------------------------------------------------------

def _local(root, name):
    return rec._local_collection(root, name, col.read(root, name))


def _vectors(root, old):
    """Three vectors per document in `old`'s table, its space pinned, one
    coverage row of its own."""
    from app.share import coverage as cov
    coll = _local(root, "old")
    con = db.connect(coll)
    try:
        docs = con.execute("SELECT uid, native_id, lang FROM documents ORDER BY rowid").fetchall()
        con.execute("INSERT INTO space(id, space_id, dim, pinned_at) VALUES(1, ?, ?, 0)",
                    (old.space_id, old.space.dim))
        cov.record(con, bundle_id="b-old", shard=cov.shard_id(old, "lang=en/00001"),
                   producer="k", uids=[docs[0]["uid"]], chunks=1, tiers={}, source="local",
                   accepted_at=None)
    finally:
        con.close()
    rng = np.random.default_rng(7)
    rows = [{"id": f"{d['uid']}:{seq}:1", "book_id": int(d["native_id"]), "lang": d["lang"] or "en",
             "seq": seq, "chapter": "", "text": f"t{seq}",
             "vector": rng.standard_normal(old.space.dim).astype("float32")}
            for d in docs for seq in range(3)]
    embeddings.upsert_chunks(rows, collection=coll, dtype=old.space.dtype)
    return [d["uid"] for d in docs], [r["id"] for r in rows]


def test_carry_moves_the_local_state_and_re_pins_the_space(pair):
    root, old, new = pair
    _seeded(root)
    uids, ids = _vectors(root, old)

    plan = carry.carry(root, "old", "new", log=quiet)
    assert plan["apply"] is False and (root / "old" / "state" / "manifest.sqlite").is_file()
    assert not (root / "new" / "state" / carry.MARKER).exists(), "a dry run writes nothing"

    out = carry.carry(root, "old", "new", apply=True, log=quiet)
    assert out["done"] == {"lance": "moved", "index": "moved", "manifest": "moved"}
    assert out["coverage_rows_cleared"] == 1 and out["documents"] == len(uids)
    assert not (root / "old" / "state" / "manifest.sqlite").exists()
    assert not (root / "old" / "lance").exists()

    coll = _local(root, "new")
    assert sorted(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids],
                                                collection=coll)) == sorted(ids)
    con = db.connect(coll)
    try:
        assert con.execute("SELECT space_id, dim FROM space").fetchone()[:] == \
            (new.space_id, new.space.dim)
        spaces._validate_codex(con, coll)            # the boot check passes: not refused
        assert con.execute("SELECT COUNT(*) FROM coverage").fetchone()[0] == 0
    finally:
        con.close()

    again = carry.carry(root, "old", "new", apply=True, log=quiet)
    assert again["done"] == {"lance": "present", "index": "present", "manifest": "present"}


def test_carry_with_copy_leaves_the_source_whole(pair):
    root, old, new = pair
    _seeded(root)
    _uids, ids = _vectors(root, old)
    out = carry.carry(root, "old", "new", copy=True, apply=True, log=quiet)
    assert out["done"]["manifest"] == out["done"]["lance"] == "copied"
    old_coll, new_coll = _local(root, "old"), _local(root, "new")
    assert embeddings.stats(old_coll)["vectors"] == embeddings.stats(new_coll)["vectors"] == len(ids)
    con = db.connect(old_coll)
    try:
        assert con.execute("SELECT space_id FROM space").fetchone()[0] == old.space_id
        assert con.execute("SELECT COUNT(*) FROM coverage").fetchone()[0] == 1
    finally:
        con.close()


def test_carry_refuses_a_target_whose_parts_are_not_the_sources(pair):
    root, old, _new = pair
    _vectors(root, old)
    with pytest.raises(CodexError, match="no snapshot"):
        carry.carry(root, "old", "new", apply=True, log=quiet)
    assert (root / "old" / "state" / "manifest.sqlite").is_file()


def test_carry_refuses_a_non_empty_target(pair):
    root, old, _new = pair
    _seeded(root)
    _vectors(root, old)
    (root / "new" / "lance").mkdir(parents=True, exist_ok=True)
    (root / "new" / "lance" / "something").write_text("x")
    with pytest.raises(CodexError, match="not empty"):
        carry.carry(root, "old", "new", apply=True, log=quiet)
    assert (root / "old" / "lance").is_dir()


def test_carry_refuses_another_function(pair):
    """A1: the engine and the input form may differ; the weights may not."""
    root, old, new = pair
    other = _create(root, "other", over={"space": {**SPACE, "encoder": {
        **SPACE["encoder"], "weights": "sha256:" + "5e" * 32}}})
    assert carry.space_differences(old, new) == []
    assert carry.space_differences(old, other) == ["encoder.weights"]
    with pytest.raises(CodexError, match="encoder.weights"):
        carry.carry(root, "old", "other", apply=True, log=quiet)


def _with_figures(codex, projector: str | None):
    """`codex` with a figures side of that projector, or with none."""
    from app.hold.codex import Figures
    from tests.hold.conftest import ENGINE
    side = None if projector is None else Figures(
        projector="sha256:" + projector * 32, engine=ENGINE,
        input={"max_side": 1120, "format": "png", "resizer": "pillow-11.3.0/lanczos"},
        calibration={"set": "sha256:" + "c1" * 32, "vectors": "sha256:" + "c2" * 32})
    return replace(codex, space=replace(codex.space, figures=side))


@pytest.mark.parametrize("was, now, said", [
    ("a1", "b2", "with another projector or input rule"),
    ("a1", None, "not at all"),
])
def test_carry_refuses_a_figures_side_changed_or_removed(pair, monkeypatch, was, now, said):
    """2026-12-18, found by moving every field of the Codex in turn
    (docs/notes/architecture-layout.md, stage 2): the vector table crosses
    with its `figures` rows, and `space_differences` does not name the side
    that made them. Refused before anything moves."""
    root, old, new = pair
    _seeded(root)
    _vectors(root, old)
    held = {"old": _with_figures(old, was), "new": _with_figures(new, now)}
    monkeypatch.setattr(col, "resolve", lambda _root, ref, **_k: (ref, held[ref]))
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    con.execute("UPDATE space SET space_id=?", (held["old"].space_id,))     # its table is its space's
    con.commit()
    con.close()
    assert carry.space_differences(held["old"], held["new"]) == []
    for kw in ({}, {"copy": True}, {"keep": "producer:" + ARCHIVE}):
        with pytest.raises(CodexError, match=f"embeds them {said}"):
            carry.carry(root, "old", "new", apply=True, log=quiet, **kw)
    assert (root / "old" / "lance").is_dir() and not (root / "new" / "state" / carry.MARKER).exists()


def test_carry_admits_a_figures_side_added(pair, monkeypatch):
    """A1m: the source holds no figure row, the target embeds its own. The
    guard is silent and the carry goes on (the side kept, or kept with
    another engine, is tests/hold/test_codex_figures.py's)."""
    root, old, new = pair
    _seeded(root)
    _vectors(root, old)
    held = {"old": old, "new": _with_figures(new, "b2")}
    monkeypatch.setattr(col, "resolve", lambda _root, ref, **_k: (ref, held[ref]))
    plan = carry.carry(root, "old", "new", log=quiet)
    assert plan["apply"] is False, "the dry run passes every refusal"


def test_carry_refuses_a_table_pinned_to_another_space(pair):
    root, old, _new = pair
    _seeded(root)
    _vectors(root, old)
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    con.execute("UPDATE space SET space_id='sha256:' || hex(randomblob(32))")
    con.commit()
    con.close()
    with pytest.raises(CodexError, match="pinned to"):
        carry.carry(root, "old", "new", apply=True, log=quiet)


def test_the_command_takes_both_locks_and_carries(pair, capsys):
    from app.surfaces import louise
    root, old, new = pair
    _seeded(root)
    _vectors(root, old)
    assert louise.main(["dev", "carry", "old", "new", "--root", str(root)]) == 0
    assert (root / "old" / "state" / "manifest.sqlite").is_file(), "no --yes: a dry run"
    capsys.readouterr()
    assert louise.main(["dev", "carry", "old", "new", "--root", str(root), "--yes"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["carry"]["space_id"] == new.space_id
    assert (root / "new" / "state" / "manifest.sqlite").is_file()
    for name in ("old", "new"):
        assert (root / name / "state" / "lock").is_file()


# ---- G2: keep by provenance ---------------------------------------------------

def _provenance(root, uids, ids):
    """doc 0: every chunk the archive's (imported); doc 1: one verified, one
    failed, one local; doc 2: another producer's."""
    coll = _local(root, "new")
    con = db.connect(coll)
    try:
        con.execute("UPDATE documents SET embed_done=1")
        rows = [(ids[0], uids[0], "imported", ARCHIVE), (ids[1], uids[0], "imported", ARCHIVE),
                (ids[2], uids[0], "verified", ARCHIVE),
                (ids[3], uids[1], "verified", ARCHIVE), (ids[4], uids[1], "failed", ARCHIVE),
                (ids[6], uids[2], "imported", "ed25519:" + "cd" * 32)]
        con.executemany("INSERT INTO chunk_verification(chunk_id, uid, state, producer) "
                        "VALUES(?,?,?,?)", rows)
    finally:
        con.close()
    return coll, set(ids[:4])


def _carried(pair):
    root, old, _new = pair
    _seeded(root)
    uids, ids = _vectors(root, old)
    carry.carry(root, "old", "new", apply=True, log=quiet)
    return root, uids, ids


def test_keep_drops_every_vector_the_archive_did_not_produce(pair):
    root, uids, ids = _carried(pair)
    coll, kept = _provenance(root, uids, ids)
    out = carry.keep_producer(root, "new", ARCHIVE, window=1, log=quiet)
    assert out == {"collection": "new", "producer": ARCHIVE, "kept": 4, "dropped": 5,
                   "documents_reset": 2, "vectors": 4, "verified": True}
    books = [int(u.split(":")[1]) for u in uids]
    assert set(embeddings.chunk_ids_of_books(books, collection=coll)) == kept
    con = db.connect(coll)
    try:
        done = dict(con.execute("SELECT uid, embed_done FROM documents").fetchall())
        assert done == {uids[0]: 1, uids[1]: 0, uids[2]: 0}
        left = {r[0] for r in con.execute("SELECT chunk_id FROM chunk_verification")}
        assert left == kept, "a dropped chunk's provenance goes with it"
    finally:
        con.close()
    assert carry.keep_producer(root, "new", ARCHIVE, log=quiet) == out, "done: nothing to do"


def test_keep_by_one_scan_drops_what_the_walk_drops(pair):
    """keep_producer_scan (wikipedia's 146 M rows, 2026-10-21): the same rows
    kept and dropped, the same documents reset and provenance cleared, from
    one pass over the table — a book of no kept row goes whole, a mixed one by
    id."""
    root, uids, ids = _carried(pair)
    coll, kept = _provenance(root, uids, ids)
    out = carry.keep_producer_scan(root, "new", ARCHIVE, log=quiet)
    assert out == {"collection": "new", "producer": ARCHIVE, "kept": 4, "dropped": 5,
                   "documents_reset": 2, "vectors": 4, "verified": True}
    books = [int(u.split(":")[1]) for u in uids]
    assert set(embeddings.chunk_ids_of_books(books, collection=coll)) == kept
    con = db.connect(coll)
    try:
        assert dict(con.execute("SELECT uid, embed_done FROM documents").fetchall()) ==             {uids[0]: 1, uids[1]: 0, uids[2]: 0}
        assert {r[0] for r in con.execute("SELECT chunk_id FROM chunk_verification")} == kept
    finally:
        con.close()
    again = carry.keep_producer_scan(root, "new", ARCHIVE, log=quiet)
    assert (again["dropped"], again["kept"], again["verified"]) == (0, 4, True), "run again: nothing left"


def test_keep_by_scan_merges_many_sorted_runs_and_leaves_none(pair):
    """Runs of two ids force several run files per side and a real merge
    (the table's order is not its ids' order); the run files go at the end."""
    root, uids, ids = _carried(pair)
    coll, kept = _provenance(root, uids, ids)
    out = carry.keep_producer_scan(root, "new", ARCHIVE, run=2, log=quiet)
    assert (out["kept"], out["dropped"], out["verified"]) == (4, 5, True)
    books = [int(u.split(":")[1]) for u in uids]
    assert set(embeddings.chunk_ids_of_books(books, collection=coll)) == kept
    assert not (Path(coll.manifest_path).parent / "carry-keep-runs").exists()


def test_a_delete_batch_is_sized_from_the_fragment_count():
    """2026-10-22: the keep's first 50,000-value delete on wikipedia-v8 (3,247
    fragments) was OOM-killed at 33.8 GB; a filter costs ~0.22 kB a value a
    fragment, so the batch is sized to DELETE_MEM_KB from the fragments."""
    assert carry._delete_batch(3247) == 1231, "wikipedia-v8: ~1 GB a delete"
    assert carry._delete_batch(1) == carry.DELETE_BATCH, "a small table: the old cap"
    assert carry._delete_batch(10 ** 6) == 100, "never fewer than 100 a delete"


def test_keep_by_scan_in_one_value_deletes_drops_the_same(pair, monkeypatch):
    """Many small deletes leave exactly what one large one did."""
    monkeypatch.setattr(carry, "_delete_batch", lambda fragments: 1)
    root, uids, ids = _carried(pair)
    coll, kept = _provenance(root, uids, ids)
    assert embeddings.fragment_count(coll) >= 1, "the count the batch is sized from"
    out = carry.keep_producer_scan(root, "new", ARCHIVE, log=quiet)
    assert (out["kept"], out["dropped"], out["verified"]) == (4, 5, True)
    books = [int(u.split(":")[1]) for u in uids]
    assert set(embeddings.chunk_ids_of_books(books, collection=coll)) == kept


def test_keep_by_scan_refuses_a_producer_with_no_marks(pair):
    """A producer named wrong matches nothing: keeping "its" rows would drop
    the whole table."""
    root, uids, ids = _carried(pair)
    coll, _kept = _provenance(root, uids, ids)
    books = [int(u.split(":")[1]) for u in uids]
    before = set(embeddings.chunk_ids_of_books(books, collection=coll))
    with pytest.raises(carry.CarryMismatch, match="no chunk of genesis:nobody is marked"):
        carry.keep_producer_scan(root, "new", "genesis:nobody", log=quiet)
    assert set(embeddings.chunk_ids_of_books(books, collection=coll)) == before, "nothing dropped"


def test_the_command_keeps_by_scan(pair, capsys):
    from app.surfaces import louise
    root, uids, ids = _carried(pair)
    _provenance(root, uids, ids)
    assert louise.main(["dev", "carry", "old", "new", "--root", str(root), "--yes",
                        "--keep", "producer:medcpt-pubmed", "--scan"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["keep"]["kept"] == 4 and printed["keep"]["verified"] is True


def test_keep_resumes_after_a_stop_with_exact_counts(pair, monkeypatch):
    root, uids, ids = _carried(pair)
    coll, kept = _provenance(root, uids, ids)
    real, calls = embeddings.delete_chunks, []

    def dies_on_the_second(chunk_ids, **kw):
        calls.append(list(chunk_ids))
        if len(calls) == 2:
            raise Stopped
        return real(chunk_ids, **kw)
    monkeypatch.setattr(embeddings, "delete_chunks", dies_on_the_second)
    with pytest.raises(Stopped):
        carry.keep_producer(root, "new", ARCHIVE, window=1, log=quiet)
    con = db.connect(coll)
    try:
        # the second document was marked BEFORE its rows were to go: never lost
        assert con.execute("SELECT embed_done FROM documents WHERE uid=?",
                           (uids[1],)).fetchone()[0] == 0
    finally:
        con.close()
    monkeypatch.setattr(embeddings, "delete_chunks", real)
    out = carry.keep_producer(root, "new", ARCHIVE, window=1, log=quiet)
    assert (out["kept"], out["dropped"], out["documents_reset"]) == (4, 5, 2)
    assert set(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids],
                                             collection=coll)) == kept


def test_keep_says_so_when_the_table_holds_rows_no_document_names(pair):
    root, uids, ids = _carried(pair)
    coll, _kept = _provenance(root, uids, ids)
    embeddings.upsert_chunks([{"id": "gutenberg:99999:0:1", "book_id": 99999, "lang": "en",
                               "seq": 0, "chapter": "", "text": "x",
                               "vector": np.zeros(768, dtype="float32")}],
                             collection=coll, dtype="f16")
    with pytest.raises(carry.CarryMismatch) as e:
        carry.keep_producer(root, "new", ARCHIVE, log=quiet)
    assert e.value.exit_code == 1


def test_the_keep_names_an_archive():
    assert carry.producer_of("producer:medcpt-pubmed") == "genesis:medcpt-pubmed"
    assert carry.producer_of("producer:ed25519:" + "ab" * 32) == "ed25519:" + "ab" * 32
    with pytest.raises(CodexError, match="producer:<archive>"):
        carry.producer_of("medcpt-pubmed")


def test_the_command_carries_then_keeps(pair, capsys):
    from app.surfaces import louise
    root, old, _new = pair
    _seeded(root)
    uids, ids = _vectors(root, old)
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    con.executemany("INSERT INTO chunk_verification(chunk_id, uid, state, producer) "
                    "VALUES(?,?,'imported',?)", [(ids[0], uids[0], ARCHIVE)])
    con.commit()
    con.close()
    assert louise.main(["dev", "carry", "old", "new", "--root", str(root), "--yes",
                        "--keep", "producer:medcpt-pubmed"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["keep"]["kept"] == 1 and printed["keep"]["verified"] is True


# ---- 03 §3.4 amended 2026-10-09: seeding builds no record --------------------

def test_seeding_needs_no_equivalence_proof_of_this_image(pair, monkeypatch):
    """Live, gutenberg6: the equivalence proof needs a snapshot, and the
    snapshot needed the proof. A seeded snapshot is the reference's parts,
    so an image that is neither the reference nor proven equivalent may
    freeze it — and what it computes must equal the source's parts."""
    from app.surfaces import louise
    root, _old_codex, new = pair
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", "sha256:" + "e" * 64)   # another image
    assert louise.main(["hold", "snapshot", "create", "new", "--root", str(root),
                        "--shards-from", "old:2026-08"]) == 0
    snap = sn.load(root / "new" / "shard" / "snapshots" / "2026-08.json")
    old_snap = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    assert [(s.slice, s.n, s.root, s.chunks_root) for s in snap.shards] == \
        [(s.slice, s.n, s.root, s.chunks_root) for s in old_snap.shards]


def test_without_seeding_the_image_must_still_be_the_reference(pair, monkeypatch):
    from app.surfaces import louise
    from app.hold import equivalence
    root, _old_codex, _new = pair
    # an image whose versions differ (one with the Codex's versions is equivalent)
    monkeypatch.setattr(equivalence, "equivalent_by_versions", lambda c: False)
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", "sha256:" + "e" * 64)
    assert louise.main(["hold", "snapshot", "create", "old", "--root", str(root),
                        "--snapshot", "2026-09"]) != 0
    assert not (root / "old" / "shard" / "snapshots" / "2026-09.json").exists()


def test_a_seeded_snapshot_whose_chunks_differ_is_withdrawn(pair, monkeypatch, capsys):
    """An image that cuts the chunks otherwise computes another chunks_root:
    the snapshot it froze is removed and the command fails."""
    from dataclasses import replace
    from app.surfaces import louise
    root, _old_codex, _new = pair
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", "sha256:" + "e" * 64)
    real = sn.create

    def other_cut(*a, **k):
        s = real(*a, **k)
        return replace(s, shards=tuple(replace(x, chunks_root="sha256:" + "0" * 64) for x in s.shards))
    monkeypatch.setattr(sn, "create", other_cut)
    assert louise.main(["hold", "snapshot", "create", "new", "--root", str(root),
                        "--shards-from", "old:2026-08"]) == 1
    assert "withdrawn" in capsys.readouterr().err
    assert not (root / "new" / "shard" / "snapshots" / "2026-08.json").exists()


# ---- image-equivalence across record twins (RULE 1, 2026-10-09) --------------

def test_a_reference_made_for_a_record_twin_is_this_collections(pair):
    """The reference image cannot read a newer Codex (gutenberg6, version 6),
    but reads its twin's; the twin's lines are this collection's when the
    record fields agree and the snapshots hold the same parts."""
    from types import SimpleNamespace
    from app.hold import check
    root, old, new = pair
    _out, new_snap = _seeded(root)
    old_snap = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    ctx = SimpleNamespace(root=root, codex=new, snapshot=new_snap)
    assert check._record_twin(ctx, {"collection_id": old.collection_id,
                                    "snapshot_hash": old_snap.hash}) is None
    # another snapshot hash than the twin holds: not accepted
    why = check._record_twin(ctx, {"collection_id": old.collection_id, "snapshot_hash": "sha256:" + "0" * 64})
    assert why and "holds no snapshot" in why
    # an unknown collection: not accepted
    assert check._record_twin(ctx, {"collection_id": "sha256:" + "1" * 64, "snapshot_hash": old_snap.hash})


def test_a_collection_that_is_not_a_record_twin_is_refused(pair):
    from types import SimpleNamespace
    from app.hold import check
    root, old, _new = pair
    old_snap = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    # a codex differing in a record field (record_line) is not a twin
    from dataclasses import replace
    ctx = SimpleNamespace(root=root, codex=replace(old, record_line=(old.record_line or 1) + 1),
                          snapshot=old_snap)
    why = check._record_twin(ctx, {"collection_id": old.collection_id, "snapshot_hash": old_snap.hash})
    assert why and "not a record twin" in why and "record_line" in why


def test_a_query_instruction_alone_is_crossed_and_every_row_kept(pair):
    """A1f (2026-10-20, gutenberg's Qwen3 queries): the instruction is prepended
    to queries only, so the table's rows are the target's by the book; any
    other difference beside it is still refused."""
    root, old, _new = pair
    instructed = _create(root, "instructed", over={"space": {**SPACE, "query": {
        **SPACE["query"], "instruction": "Instruct: find the book\nQuery:"}}})
    assert carry.space_differences(old, instructed) == ["query.instruction"]
    assert old.space_id != instructed.space_id
    rec.write_validation(root, "instructed")
    out = seed.seed_shards(root, "instructed", "old", log=quiet)
    sn.create(root, "instructed", snapshot_id=out["snapshot_id"], log=quiet)
    _uids, ids = _vectors(root, old)
    said: list[str] = []
    out = carry.carry(root, "old", "instructed", apply=True, log=said.append)
    assert any("A1f" in s for s in said) and out["done"]["lance"] == "moved"
    assert embeddings.stats(_local(root, "instructed"))["vectors"] == len(ids)
    both = _create(root, "both", over={"space": {**SPACE, "encoder": {
        **SPACE["encoder"], "weights": "sha256:" + "5e" * 32}, "query": {
        **SPACE["query"], "instruction": "Instruct: find another book\nQuery:"}}})
    with pytest.raises(CodexError, match="encoder.weights") as e:
        carry.carry(root, "instructed", "both", log=quiet)
    assert "query.instruction" not in str(e.value), "named as crossed, not as refused"


def test_create_reuses_a_held_twins_document_reference_and_embeds_only_the_query_side(pair):
    """RULE 1 (A1f's twin, 2026-10-20): `calibration_from` reuses the document
    side's reference vectors and envelope of a held Codex whose space is the
    recipe's but for its query side; the Codex written is byte for byte the
    one a by-the-book create computes, and another document side is refused."""
    from tools import recipe_from_codex as rfc
    root, _old, new = pair
    twin_recipe = rfc.recipe_of(new)
    twin_recipe["space"]["query"]["instruction"] = "Instruct: find the book\nQuery:"

    def no_document_embedding(texts):
        raise AssertionError("the document side is reused, never embedded")
    asked: list[str] = []

    def query_embed(texts):
        asked.extend(texts)
        return fake_query_embed(texts)
    twin = col.create_from_recipe(root, "gutenberg", twin_recipe, platform_image=PLATFORM,
                                  embed=no_document_embedding, embed_query=query_embed,
                                  name="twin", key=KEY, now=NOW,
                                  calibration_from=col.shard_dir_of(root, "new"))
    assert asked and all(t.startswith("Instruct: find the book\nQuery:") for t in asked)
    assert twin.space.calibration.vectors == new.space.calibration.vectors
    assert twin.space.envelope == new.space.envelope
    assert twin.space.calibration.query_vectors != new.space.calibration.query_vectors
    book = col.create_from_recipe(root.parent / "by-the-book", "gutenberg", json.loads(json.dumps(twin_recipe)),
                                  platform_image=PLATFORM, embed=fake_embed,
                                  embed_query=fake_query_embed, name="twin", key=KEY, now=NOW)
    assert book.canonical() == twin.canonical(), "indistinguishable from a by-the-book create"

    other = rfc.recipe_of(new)
    other["space"]["encoder"]["weights"] = "sha256:" + "5e" * 32
    with pytest.raises(CodexError, match="document side differs in encoder"):
        col.create_from_recipe(root, "gutenberg", other, platform_image=PLATFORM,
                               embed=no_document_embedding, embed_query=fake_query_embed,
                               name="other", key=KEY, now=NOW,
                               calibration_from=col.shard_dir_of(root, "new"))


def test_keeping_only_an_archives_vectors_lets_the_weights_differ(pair):
    """A1b (2026-10-10, pubmed): the kept rows are the archive producer's, made
    by neither Codex's encoder file, so the weights check does not apply when
    `--keep producer:<archive>` is given; the dim/dtype/... checks still do,
    and vectors-sample at the target's tolerance proves the rows before use."""
    root, old, _new = pair
    other = _create(root, "other", over={"space": {**SPACE, "encoder": {
        **SPACE["encoder"], "weights": "sha256:" + "5e" * 32}}})
    with pytest.raises(CodexError) as e:            # past the weights, stopped by the parts
        carry.carry(root, "old", "other", apply=False, keep="genesis:medcpt-pubmed", log=quiet)
    assert "encoder.weights" not in str(e.value) and "snapshot" in str(e.value)
    with pytest.raises(CodexError, match="encoder.weights"):
        carry.carry(root, "old", "other", apply=False, log=quiet)


def test_skip_marked_reads_only_short_documents_and_its_net_holds(pair):
    """skip_marked (2026-10-10, pubmed): a document whose every chunk carries
    the archive's mark is not read from the vector table. Where the table holds
    more rows than the manifest's chunk count says (this fixture: 3 rows a
    document), the end's count check refuses — the net the shortcut relies on."""
    root, old, _new = pair
    _seeded(root)
    _vectors(root, old)
    carry.carry(root, "old", "new", apply=True, log=quiet)
    with pytest.raises(carry.CarryMismatch):
        carry.keep_producer(root, "new", "genesis:medcpt-pubmed", skip_marked=True, log=quiet)


# ---- A1c: a parser that moved without moving chunks -------------------------

def _rebuilt_pair(pair):
    """`re`: `old`'s Codex with another parser (gutenberg's 9, 2026-10-11), and
    `old`'s vectors in place."""
    root, old, _new = pair
    import shutil
    re_ = col.create(root, replace(old, parser=Parser("gutenberg", 99)), name="re")
    # the same space, so the same calibration member a snapshot names
    shutil.copytree(root / "old" / "shard" / "calibration", root / "re" / "shard" / "calibration",
                    dirs_exist_ok=True)
    rec.write_validation(root, "re")
    uids, ids = _vectors(root, old)
    return root, old, re_, uids, ids


def _build_and_freeze(root, name, corpus_dir):
    rec.build(root, name, corpus_dir=corpus_dir, records_per_shard=2, log=quiet)
    sn.create(root, name, snapshot_id="2026-09", log=quiet)


def test_rebuilt_carries_across_the_parser_and_refuses_anything_else(pair):
    root, old, re_, _uids, _ids = _rebuilt_pair(pair)
    with pytest.raises(CodexError, match="parser"):
        carry.carry(root, "old", "re", apply=True, log=quiet)
    other = col.create(root, replace(old, parser=Parser("gutenberg", 99), cleaning_version=9),
                       name="other")
    with pytest.raises(CodexError, match="cleaning_version"):
        carry.carry(root, "old", "other", rebuilt=True, apply=True, log=quiet)
    out = carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    assert out["done"]["manifest"] == "copied" and out["rebuilt"] is True
    assert json.loads((root / "re" / "state" / carry.MARKER).read_text())["rebuilt"] is True


def test_reconcile_keeps_the_vectors_of_every_unchanged_document_and_resets_the_rest(
        pair, corpus_dir):
    """A book revised at the origin between the two builds: its content_hash
    moved, its vectors go and it is embedded again; every other book keeps
    its vectors, and every txt_hash becomes its record's origin_hash."""
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    with pytest.raises(CodexError, match="carry --rebuilt"):
        carry.reconcile(root, "old", "re", log=quiet)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    victim = uids[0]
    book = corpus_dir / victim.split(":")[1]
    txt = next(book.glob("*.txt*"))
    data = txt.read_bytes()
    i = data.index(b"*** END OF")
    txt.write_bytes(data[:i] + b"A paragraph revised upstream.\n\n" + data[i:])
    coll = _local(root, "re")
    con = db.connect(coll)
    try:      # the scan that would have seen it: the build reads the manifest
        con.execute("UPDATE documents SET mtime=mtime+1 WHERE uid=?", (victim,))
        con.commit()
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)

    out = carry.reconcile(root, "old", "re", window=1, log=quiet)
    assert out["reset"] == 1 and out["kept"] == len(uids) - 1, out
    left = set(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids], collection=coll))
    assert left == {c for c in ids if not c.startswith(victim + ":")}
    con = db.connect(coll)
    try:
        assert con.execute("SELECT embed_done FROM documents WHERE uid=?", (victim,)).fetchone()[0] == 0
        hashes = dict(con.execute("SELECT uid, txt_hash FROM documents").fetchall())
    finally:
        con.close()
    after = carry._content_of(root, "re")
    assert all(hashes[u] == after[u][1] for u in after), "txt_hash is the record's origin_hash"
    again = carry.reconcile(root, "old", "re", log=quiet)
    assert (again["kept"], again["reset"]) == (out["kept"], out["reset"]), "resumed, not redone"


def _revise(corpus_dir, uid):
    book = corpus_dir / uid.split(":")[1]
    txt = next(book.glob("*.txt*"))
    data = txt.read_bytes()
    i = data.index(b"*** END OF")
    txt.write_bytes(data[:i] + b"A paragraph revised upstream.\n\n" + data[i:])


def test_the_declined_mark_is_the_selections_own():
    from app.engines import embed_select, slice_scope
    assert carry.DECLINED == slice_scope.DECLINED == embed_select.DECLINED == -1


def test_a_revised_declined_document_loses_its_vectors_and_is_not_embedded_again(pair, corpus_dir):
    """Operator, 2026-12-15, on Wikipedia's rebuild: "drop any embedding not
    fitting the smart embedding profile if it requires rebuild effort, it
    will belong anyway to an outdated entry". A declined document whose
    content moved loses its vectors with every stale one, and keeps its
    DECLINED mark — before, the reset wrote 0 over it and the encoder would
    embed it unless the selection's pass ran again first. A declined one
    whose content did not move keeps its vectors: that costs nothing. The
    dry run counts the two kinds of reset apart."""
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    revised_declined, revised_embedded, unchanged_declined = uids[0], uids[1], uids[2]
    for uid in (revised_declined, revised_embedded):
        _revise(corpus_dir, uid)
    coll = _local(root, "re")
    con = db.connect(coll)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("UPDATE documents SET mtime=mtime+1 WHERE uid IN (?, ?)", (revised_declined, revised_embedded))
        con.execute("UPDATE documents SET embed_done=-1 WHERE uid IN (?, ?)", (revised_declined, unchanged_declined))
        con.execute("UPDATE documents SET embed_done=1 WHERE uid=?", (revised_embedded,))
        con.execute("COMMIT")
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)

    said: list[str] = []
    dry = carry.reconcile(root, "old", "re", apply=False, log=said.append)
    assert (dry["reset"], dry["reset_embedded"], dry["reset_declined"]) == (2, 1, 1), dry
    assert any("1 declined by the embed selection would lose any vectors" in m for m in said), said
    out = carry.reconcile(root, "old", "re", window=1, log=quiet)
    assert (out["reset"], out["reset_declined"], out["kept"]) == (2, 1, len(uids) - 2), out
    con = db.connect(coll)
    try:
        marks = dict(con.execute("SELECT uid, embed_done FROM documents").fetchall())
    finally:
        con.close()
    assert (marks[revised_declined], marks[revised_embedded], marks[unchanged_declined]) == (-1, 0, -1)
    left = set(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids], collection=coll))
    assert left == {c for c in ids if not c.startswith((revised_declined + ":", revised_embedded + ":"))}
    assert any(c.startswith(unchanged_declined + ":") for c in left), "unchanged: its vectors stay"


def _two_revised(pair, corpus_dir):
    """`re` rebuilt with two books revised upstream, carried and frozen:
    two documents to reset (and derive again), the rest kept."""
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    for uid in uids[:2]:
        _revise(corpus_dir, uid)
    con = db.connect(_local(root, "re"))
    try:
        con.execute("UPDATE documents SET mtime=mtime+1 WHERE uid IN (?, ?)", tuple(uids[:2]))
        con.commit()
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)
    return root, uids, ids


def _end_state(root, uids):
    coll = _local(root, "re")
    con = db.connect(coll)
    try:
        rows = sorted(tuple(r) for r in con.execute(
            "SELECT uid, txt_hash, embed_done, embed_version FROM documents"))
    finally:
        con.close()
    held = set(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids], collection=coll))
    return rows, held


COUNTS = ("kept", "reset", "reset_declined", "rehashed", "rederived", "degraded")


def test_a_window_closes_at_its_changed_documents_and_the_pass_is_the_same(pair, corpus_dir, monkeypatch):
    """2026-12-15, wikipedia.next: two tantivy commits per 500-rowid window
    were 92 % of the pass. A window now runs to RECONCILE_ROWS rowids or
    RECONCILE_CHANGED documents to reset or derive again, read a page at a
    time — and the pass is the one a window of one row makes: the same
    counts, marks, txt_hashes and vectors."""
    root, uids, ids = _two_revised(pair, corpus_dir)
    side = sqlite3.connect(carry._content_table(root, "old", "re", quiet))
    con = db.connect(_local(root, "re"))
    try:
        monkeypatch.setattr(carry, "RECONCILE_PAGE", 1)
        last, j = carry._reconcile_window(con, side, 0, rows=100, changed=1)
        moved = {r["uid"] for r in j.stale} | set(j.rederive)
        assert len(moved) == 1, "closed at its first changed document"
        n = con.execute("SELECT COUNT(*) FROM documents WHERE rowid <= ?", (last,)).fetchone()[0]
        whole_last, whole = carry._reconcile_window(con, side, 0, rows=100, changed=100)
        assert whole_last == con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0]
        assert {r["uid"] for r in whole.stale} == set(uids[:2]) and set(whole.rederive) == set(uids[:2])
        assert len(whole.same) == len(uids) - 2 and n <= len(uids)
        rest_last, rest = carry._reconcile_window(con, side, last, rows=100, changed=100)
        assert rest_last == whole_last
        assert j.same | rest.same == whole.same and len(j.rehash) + len(rest.rehash) == len(whole.rehash)
        assert carry._reconcile_window(con, side, whole_last, rows=100, changed=100)[0] is None
    finally:
        con.close()
        side.close()
    out = carry.reconcile(root, "old", "re", changed=1, log=quiet)
    assert (out["reset"], out["kept"], out["rederived"]) == (2, len(uids) - 2, 2), out
    assert all(not c.startswith((uids[0] + ":", uids[1] + ":")) for c in _end_state(root, uids)[1])


def test_one_window_and_windows_of_one_row_end_alike(pair, corpus_dir):
    root, uids, ids = _two_revised(pair, corpus_dir)
    import shutil
    base = root.parent / "base"
    shutil.copytree(root, base, symlinks=True)
    big = carry.reconcile(root, "old", "re", log=quiet)
    small = carry.reconcile(base, "old", "re", window=1, log=quiet)
    assert {k: big[k] for k in COUNTS} == {k: small[k] for k in COUNTS}
    assert big["reset"] == 2 and big["rehashed"] > 0, big
    a, b = _end_state(root, uids), _end_state(base, uids)
    assert a[0] == b[0] and {c.split(":", 1)[1] for c in a[1]} == {c.split(":", 1)[1] for c in b[1]}


def test_a_window_stopped_after_its_marks_is_replayed_as_it_was_cut(pair, corpus_dir, monkeypatch):
    """A stop between step 1 (marks and txt_hash committed) and step 3 (the
    cursor): the run again replays THAT window — its rows — even with another
    window size, so the counts are those the marks were made with. Read
    again as a smaller window, the rows already rehashed would not count."""
    root, uids, ids = _two_revised(pair, corpus_dir)
    import shutil
    base = root.parent / "base"
    shutil.copytree(root, base, symlinks=True)
    clean = carry.reconcile(base, "old", "re", log=quiet)
    from app.engines import unindexable
    real = unindexable.withdraw_many

    def stop(*a, **kw):
        raise KeyboardInterrupt("SIGTERM between the marks and the cursor")
    monkeypatch.setattr(unindexable, "withdraw_many", stop)
    with pytest.raises(KeyboardInterrupt):
        carry.reconcile(root, "old", "re", log=quiet)
    con = db.connect(_local(root, "re"))
    try:
        state = json.loads(db.get_control(con, carry.RECONCILE_KEY))
    finally:
        con.close()
    assert state["rowid"] == 0 and state["pending"]["rehashed"] == clean["rehashed"], state
    monkeypatch.setattr(unindexable, "withdraw_many", real)
    out = carry.reconcile(root, "old", "re", window=1, log=quiet)
    assert {k: out[k] for k in COUNTS} == {k: clean[k] for k in COUNTS}, (out, clean)
    assert _end_state(root, uids)[0] == _end_state(base, uids)[0]


def test_delete_chunks_deletes_every_id_across_its_batches(pair, monkeypatch):
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    coll = _local(root, "old")
    monkeypatch.setattr(embeddings, "DELETE_IDS", 2)
    victims = [c for c in ids if c.startswith(uids[0] + ":")]
    assert len(victims) > 2
    assert embeddings.delete_chunks(victims, collection=coll) == len(victims)
    left = set(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids], collection=coll))
    assert left == set(ids) - set(victims)


def test_reconcile_drops_the_vectors_of_a_book_the_rebuild_refused(pair, corpus_dir):
    """pg673 on gutenberg's parser-10 re-mint: refused at the rebuild (its
    encoding declared broken), so the target holds no record of it, and the
    vectors the carry brought must go with it — an unchanged book beside it
    keeps its own."""
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    refused = uids[1]
    coll = _local(root, "re")
    con = db.connect(coll)
    try:      # what the scan writes for an UnindexableDocument
        con.execute("UPDATE documents SET error=? WHERE uid=?", ("UnindexableDocument: broken", refused))
        con.commit()
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)
    assert refused not in carry._content_of(root, "re"), "the fixture: no record of it"

    out = carry.reconcile(root, "old", "re", log=quiet)
    assert out["reset"] == 1 and out["kept"] == len(uids) - 1, out
    left = set(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids], collection=coll))
    assert left == {c for c in ids if not c.startswith(refused + ":")}


def test_reconcile_leaves_a_degraded_document_and_its_vectors_as_they_are(pair, corpus_dir):
    """Wikipedia's parser-7 re-creation (operator, 2026-12-13: "Keep the old
    embeddings as long as the updated articles are not re-embedded"): an
    archive page degraded for its dump twin is out of the target's records,
    not gone — its vectors answer for the twin until it is embedded
    (app/ask/superseded.py), so reconcile neither resets nor deletes them."""
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    served = uids[1]
    coll = _local(root, "re")
    con = db.connect(coll)
    try:
        con.execute("BEGIN IMMEDIATE")
        db.degrade(con, served, uids[0], "an earlier form")
        con.execute("COMMIT")
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)
    assert served not in carry._content_of(root, "re"), "the fixture: no record of it"

    out = carry.reconcile(root, "old", "re", window=1, log=quiet)
    assert (out["reset"], out["kept"], out["degraded"]) == (0, len(uids) - 1, 1), out
    left = set(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids], collection=coll))
    assert left == set(ids)
    con = db.connect(coll)
    try:
        assert con.execute("SELECT in_scope FROM documents WHERE uid=?", (served,)).fetchone()[0] \
            == db.SCOPE_DEGRADED
    finally:
        con.close()


def test_a_finished_cursor_the_copy_brought_along_is_not_this_pairs(pair, corpus_dir):
    """2026-10-22, gutenberg's parser-10 reconcile: the manifest copied by
    the carry held the parser-9 reconcile's finished cursor, and the new
    reconcile read it, did nothing and reported the old counts. A cursor
    written for another pair starts over; one written for this pair resumes."""
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    coll = _local(root, "re")
    con = db.connect(coll)
    try:      # what the copy brought: another pair's pass, done, with its counts
        con.execute("BEGIN IMMEDIATE")
        db.set_control(con, carry.RECONCILE_KEY, json.dumps(
            {"done": True, "kept": 79326, "rehashed": 79387, "reset": 290, "rowid": 79616}))
        con.execute("COMMIT")
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)
    out = carry.reconcile(root, "old", "re", window=1, log=quiet)
    assert out["kept"] == len(uids) and out["reset"] == 0, out
    assert carry.reconcile(root, "old", "re", log=quiet)["kept"] == len(uids), "this pair's cursor resumes"


def _state(root, name):
    coll = _local(root, name)
    con = db.connect(coll)
    try:
        rows = [tuple(r) for r in con.execute(
            "SELECT uid, embed_done, txt_hash, in_scope, rdf_done, fts_done FROM documents ORDER BY rowid")]
        cursor = db.get_control(con, carry.RECONCILE_KEY)
    finally:
        con.close()
    uids = [r[0] for r in rows]
    vectors = sorted(embeddings.chunk_ids_of_books([int(u.split(":")[1]) for u in uids], collection=coll))
    return rows, cursor, vectors


def test_the_reconcile_dry_run_counts_what_the_run_does_and_moves_nothing(pair, corpus_dir, monkeypatch):
    """München, 2026-12-14: `dev carry --reconcile` without --yes said only
    "would reconcile", so wikipedia.next's step 7 — which deletes the vectors
    of every document it resets — had no count to review. The dry run is the
    pass's own judgment, counted: a revised book, a refused one and a degraded
    one give the run's very counts; nothing in the manifest or the vectors
    moves; the side table it filled stays, and the run reads no part again."""
    from app.engines import parallel
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    revised, served, unchanged = uids[0], uids[1], uids[2]
    book = corpus_dir / revised.split(":")[1]
    txt = next(book.glob("*.txt*"))
    data = txt.read_bytes()
    i = data.index(b"*** END OF")
    txt.write_bytes(data[:i] + b"A paragraph revised upstream.\n\n" + data[i:])
    coll = _local(root, "re")
    con = db.connect(coll)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("UPDATE documents SET mtime=mtime+1 WHERE uid=?", (revised,))
        db.degrade(con, served, unchanged, "an earlier form")
        # the worker had embedded both: only the revised one's vectors go
        con.execute("UPDATE documents SET embed_done=1 WHERE uid IN (?, ?)", (revised, unchanged))
        con.execute("COMMIT")
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)
    before = _state(root, "re")

    with pytest.raises(CodexError, match="carry --rebuilt"):
        carry.reconcile(root, "old", "new", apply=False, log=quiet)
    said: list[str] = []
    dry = carry.reconcile(root, "old", "re", apply=False, span=2, processes=2, log=said.append)
    assert dry["would"] is True
    assert (dry["kept"], dry["reset"], dry["reset_embedded"], dry["degraded"]) == (1, 1, 1, 1), dry
    assert _state(root, "re") == before, "a dry run moves no mark, hash, cursor or vector"
    side = root / "re" / "state" / carry.CONTENT_DB
    assert side.is_file(), "the side table stays for the run with --yes"
    assert any("would be embedded again (1 of them embedded now" in m for m in said), said

    asked: list[int] = []
    real = parallel.each_part
    monkeypatch.setattr(parallel, "each_part", lambda fn, tasks: (asked.append(len(tasks)), real(fn, tasks))[1])
    out = carry.reconcile(root, "old", "re", window=1, log=quiet)
    assert sum(asked) == 0, "the run reads no part the dry run read"
    for key in ("kept", "reset", "rehashed", "rederived", "degraded", "records_before", "records_after"):
        assert out[key] == dry[key], (key, out, dry)


def test_the_reconcile_dry_run_is_the_same_whatever_the_span_and_processes(pair, corpus_dir):
    """A book the rebuild refused (no record in the target) is counted reset,
    as the run resets it; the counts do not depend on how the read is cut."""
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    coll = _local(root, "re")
    con = db.connect(coll)
    try:
        con.execute("UPDATE documents SET error=? WHERE uid=?", ("UnindexableDocument: broken", uids[1]))
        con.commit()
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)
    one = carry.reconcile(root, "old", "re", apply=False, span=1, processes=1, log=quiet)
    many = carry.reconcile(root, "old", "re", apply=False, span=10_000, processes=4, log=quiet)
    assert one == many and (one["kept"], one["reset"]) == (len(uids) - 1, 1), (one, many)
    out = carry.reconcile(root, "old", "re", log=quiet)
    assert (out["kept"], out["reset"]) == (one["kept"], one["reset"]), (out, one)


def test_the_cli_without_yes_prints_the_reconcile_counts(pair, corpus_dir, capsys):
    from app.surfaces import louise
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    _build_and_freeze(root, "re", corpus_dir)
    before = _state(root, "re")
    assert louise.main(["dev", "carry", "old", "re", "--root", str(root), "--reconcile"]) == 0
    printed = json.loads(capsys.readouterr().out)["reconcile"]
    assert printed["would"] is True and printed["kept"] == len(uids), printed
    assert _state(root, "re") == before


def test_a_keep_cursor_the_copy_brought_along_is_not_trusted(pair):
    """The windowed keep's cursor is keyed by producer alone; one copied
    from another collection's manifest must not end the walk before it
    starts."""
    root, uids, ids = _carried(pair)
    coll, kept = _provenance(root, uids, ids)
    con = db.connect(coll)
    try:
        con.execute("BEGIN IMMEDIATE")
        db.set_control(con, carry.KEEP_KEY + ARCHIVE, json.dumps(
            {"done": True, "kept": 1, "dropped": 0, "documents_reset": 0, "rowid": 10**9}))
        con.execute("COMMIT")
    finally:
        con.close()
    out = carry.keep_producer(root, "new", ARCHIVE, log=quiet)
    assert (out["kept"], out["dropped"], out["verified"]) == (4, 5, True), out


@pytest.mark.parametrize("copy", [True, False])
def test_an_empty_manifest_another_writer_made_meanwhile_is_replaced_not_taken(pair, monkeypatch, copy):
    """2026-10-13, normattiva-1861: the worker opened the target two seconds
    after the carry removed its empty manifest, `db.connect` made a fresh
    one, and the carry took it for its own earlier copy — the copy never
    happened (and, moving, the source's manifest would have been deleted as
    an interrupted move). A target manifest with fewer documents than the
    source's is replaced; the source's documents arrive."""
    root, old, new = pair
    _seeded(root)
    uids, _ids = _vectors(root, old)
    real = carry._transfer

    def racing(src, dst, *, copy):
        if dst.name == "lance":                       # the first transfer: the worker strikes
            db.connect(_local(root, "new")).close()   # an empty manifest at the target
        return real(src, dst, copy=copy)
    monkeypatch.setattr(carry, "_transfer", racing)
    out = carry.carry(root, "old", "new", copy=copy, apply=True, log=quiet)
    assert out["done"]["manifest"] == ("copied" if copy else "moved")
    assert out["documents"] == len(uids) and len(uids) > 0
    con = db.connect(_local(root, "new"))
    try:
        assert {r[0] for r in con.execute("SELECT uid FROM documents")} == set(uids)
    finally:
        con.close()



def test_a_target_manifest_another_connection_holds_open_is_never_removed(pair, monkeypatch):
    """München, 2026-12-04 (neuris-nemo-1024): the worker held the target's
    manifest open; the carry removed it and copied the source's into place,
    and the copy read 0 documents through that connection's -wal and -shm
    (sqlite.org/howtocorrupt.html §2.4) — while the connection would write on
    into the deleted file. Held open at the start, or made and held meanwhile
    (2026-10-13's stray), the carry refuses and removes nothing; once nobody
    holds it, it is replaced as before."""
    root, old, _new = pair
    _seeded(root)
    uids, _ids = _vectors(root, old)
    target = root / "new" / "state" / "manifest.sqlite"
    held = db.connect(_local(root, "new"))                 # the worker's, kept open
    try:
        with pytest.raises(CodexError, match="held open by another process.*louise node stop"):
            carry.carry(root, "old", "new", copy=True, apply=True, log=quiet)
        assert held.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
        assert target.is_file() and not (root / "new" / "state" / carry.MARKER).exists(), "nothing begun"
    finally:
        held.close()
    target.unlink()
    opened: list = []
    real = carry._transfer

    def racing(src, dst, *, copy):
        if dst.name == "lance":                            # the first transfer: the worker strikes
            opened.append(db.connect(_local(root, "new")))
        return real(src, dst, copy=copy)
    monkeypatch.setattr(carry, "_transfer", racing)
    try:
        with pytest.raises(CodexError, match="held open by another process"):
            carry.carry(root, "old", "new", copy=True, apply=True, log=quiet)
        assert opened[0].execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0, "its file, untouched"
    finally:
        for c in opened:
            c.close()
    monkeypatch.setattr(carry, "_transfer", real)
    out = carry.carry(root, "old", "new", copy=True, apply=True, log=quiet)
    assert out["done"]["manifest"] == "copied" and out["documents"] == len(uids) > 0
    assert carry._documents(target) == len(uids)


def test_the_open_check_is_sqlite_s_own_lock(tmp_path):
    """`_open_elsewhere` asks SQLite: another connection open, in this process
    or another, refuses the switch out of WAL; alone, it is taken and the
    file left as found, in WAL (invariant 6)."""
    import subprocess
    import sys
    m = tmp_path / "m.sqlite"
    con = sqlite3.connect(m, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE documents(uid)")
    assert carry._open_elsewhere(m), "open in this process"
    holder = ("import sqlite3,sys,time; c=sqlite3.connect(sys.argv[1]);"
              "c.execute('SELECT 1 FROM documents').fetchall(); print('open', flush=True); time.sleep(30)")
    child = subprocess.Popen([sys.executable, "-c", holder, str(m)], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "open"
        con.close()
        assert carry._open_elsewhere(m), "open in another process"
    finally:
        child.kill()
        child.wait()
    assert not carry._open_elsewhere(m), "nobody holds it"
    with sqlite3.connect(m) as after:
        assert after.execute("PRAGMA journal_mode").fetchone()[0] == "wal", "left as found"
        assert after.execute("SELECT count(*) FROM documents").fetchone()[0] == 0
    assert not carry._open_elsewhere(tmp_path / "absent.sqlite")


def test_a_moved_sources_empty_manifest_does_not_undo_the_move(pair):
    """2026-10-19, pubmed → pubmed-v8: after the move a restart opened the
    source, whose file still names it, and `db.connect` made it an empty
    manifest; the resumed carry compared 0 with the target's 39,994,988 and
    refused. Resumed, a move whose target holds the documents stands: the
    stray is removed and the carry finishes."""
    root, old, new = pair
    _seeded(root)
    uids, _ids = _vectors(root, old)
    carry.carry(root, "old", "new", apply=True, log=quiet)
    db.connect(_local(root, "old")).close()              # the stray, after the move
    assert (root / "old" / "state" / "manifest.sqlite").is_file()
    again = carry.carry(root, "old", "new", apply=True, log=quiet)
    assert again["done"]["manifest"] == "present" and again["documents"] == len(uids)
    assert not (root / "old" / "state" / "manifest.sqlite").exists(), "the stray goes"



def test_drop_rows_drops_and_marks_the_documents_to_embed_again(pair):
    """02 §2.4's remedy as `dev drop-rows`: unlike `vectors check --drop`, which
    leaves an empty row, the documents are embedded again; an id the table
    does not hold is no work."""
    root, uids, ids = _carried(pair)
    coll, _kept = _provenance(root, uids, ids)
    out = carry.drop_rows(root, "new", [ids[0], ids[3], "gutenberg:99999:0:1"], window=1,
                          log=quiet)
    assert (out["asked"], out["dropped"], out["documents_reset"], out["verified"]) ==         (3, 2, 2, True)
    books = [int(u.split(":")[1]) for u in uids]
    left = set(embeddings.chunk_ids_of_books(books, collection=coll))
    assert ids[0] not in left and ids[3] not in left and len(left) == len(ids) - 2
    con = db.connect(coll)
    try:
        done = dict(con.execute("SELECT uid, embed_done FROM documents").fetchall())
        assert (done[uids[0]], done[uids[1]], done[uids[2]]) == (0, 0, 1)
        prov = {r[0] for r in con.execute("SELECT chunk_id FROM chunk_verification")}
        assert ids[0] not in prov and ids[3] not in prov, "their provenance goes with them"
    finally:
        con.close()


# ---- A1d: an origin that only adds files; a source with no records ----------

def _with_file(c, rel="added/page_props.sql.gz"):
    spec = dict(c.origin.spec)
    spec["files"] = [*(spec.get("files") or []), {"rel_path": rel, "size": None, "checksum": None}]
    spec["filters"] = [*(spec.get("filters") or []), "*.sql.gz"]
    return replace(c, parser=Parser("gutenberg", 99),
                   origin=replace(c.origin, spec=spec, form=c.origin.form + "; and a table beside it"))


def test_an_origin_that_only_adds_files_is_the_one_difference_a1d_admits(pair):
    _root, old, _new = pair
    added = _with_file(old)
    assert carry.origin_only_adds(old, added)
    assert not carry.origin_only_adds(added, old), "a file the records were read from removed"
    moved = replace(added, origin=replace(added.origin, spec={**added.origin.spec, "url": "https://x"}))
    assert not carry.origin_only_adds(old, moved)
    assert not carry.origin_only_adds(old, replace(old, origin=replace(old.origin, form="other")))


def _unrecorded_source(pair, corpus_dir):
    """`src`: discovered and embedded with its real chunks, never built — no
    record, no snapshot (wikipedia's state, 2026-10-18)."""
    from app.engines import discovery, plugin_io
    from app.format import layers
    root, old, _new = pair
    src = col.create(root, replace(old, parser=Parser("gutenberg", 98)), name="src")
    coll = rec._local_collection(root, "src", src, corpus_dir=corpus_dir)
    con = db.connect(coll)
    try:
        discovery.sync_collection(con, coll)
        con.execute("UPDATE documents SET rdf_done=1, fts_done=1, embed_done=1")
        con.execute("INSERT INTO space(id, space_id, dim, pinned_at) VALUES(1, ?, ?, 0)",
                    (src.space_id, src.space.dim))
        con.commit()
        docs = [dict(r) for r in con.execute("SELECT uid, native_id, path, lang FROM documents")]
    finally:
        con.close()
    plugin = coll.plugin_instance()
    rng = np.random.default_rng(3)
    rows = [{"id": c["id"], "book_id": int(d["native_id"]), "lang": d["lang"] or "en",
             "seq": c["seq"], "chapter": c.get("chapter") or "", "text": c["text"],
             "vector": rng.standard_normal(src.space.dim).astype("float32")}
            for d in docs for c in layers.chunks_for_document(coll, d, plugin_io.sections(plugin, d))]
    embeddings.upsert_chunks(rows, collection=coll, dtype=src.space.dtype)
    target = col.create(root, _with_file(src), name="tgt")
    return root, src, target, docs, rows


def test_resign_keeps_every_mark_and_vector_and_takes_the_new_signatures(pair, corpus_dir):
    root, src, tgt, docs, rows = _unrecorded_source(pair, corpus_dir)
    with pytest.raises(CodexError, match="carry --rebuilt"):
        carry.resign(root, "src", "tgt", log=quiet)
    carry.carry(root, "src", "tgt", rebuilt=True, copy=True, apply=True, log=quiet)
    coll = rec._local_collection(root, "tgt", tgt, corpus_dir=corpus_dir)
    con = db.connect(coll)
    try:   # the signatures and hashes the OLD parser left, which the new one does not give
        before = {r["uid"]: (r["mtime"], r["size"]) for r in con.execute("SELECT uid, mtime, size FROM documents")}
        con.execute("UPDATE documents SET mtime=mtime-7, txt_hash='parser-98'")
        con.commit()
    finally:
        con.close()
    out = carry.resign(root, "src", "tgt", sample=50, corpus_dir=corpus_dir, log=quiet)
    assert out["scan"]["resigned"] == len(docs) and not out["scan"].get("changed")
    assert out["compared"] == len(docs) and out["mismatched"] == []
    con = db.connect(coll)
    try:
        got = con.execute("SELECT uid, mtime, size, txt_hash, rdf_done, fts_done, embed_done "
                          "FROM documents").fetchall()
    finally:
        con.close()
    assert {r["uid"]: (r["mtime"], r["size"]) for r in got} == before
    assert all(r["txt_hash"] is None and (r["rdf_done"], r["fts_done"], r["embed_done"]) == (1, 1, 1)
               for r in got), "as a fresh scan writes it; every mark kept"
    left = embeddings.chunk_ids_of_books([int(d["native_id"]) for d in docs], collection=coll)
    assert sorted(left) == sorted(r["id"] for r in rows), "every vector kept"
    again = carry.resign(root, "src", "tgt", sample=50, corpus_dir=corpus_dir, log=quiet)
    assert not again["scan"].get("resigned"), "a second run rewrites nothing"


def test_resign_refuses_when_a_sampled_document_cuts_to_other_chunks(pair, corpus_dir):
    root, src, tgt, docs, rows = _unrecorded_source(pair, corpus_dir)
    carry.carry(root, "src", "tgt", rebuilt=True, copy=True, apply=True, log=quiet)
    coll = rec._local_collection(root, "tgt", tgt, corpus_dir=corpus_dir)
    victim = rows[0]
    embeddings.upsert_chunks([{**victim, "text": victim["text"] + " (another text)"}],
                             collection=coll, dtype=tgt.space.dtype)
    with pytest.raises(carry.CarryMismatch, match="the text moved"):
        carry.resign(root, "src", "tgt", sample=50, corpus_dir=corpus_dir, log=quiet)


def test_resign_is_for_a_source_without_records(pair):
    """A source with a snapshot has every document's content_hash to compare:
    `--reconcile` is the stronger proof and the one to use."""
    root, old, re_, _uids, _ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    with pytest.raises(CodexError, match="--reconcile"):
        carry.resign(root, "old", "re", log=quiet)


def test_an_instruction_twin_admits_its_predecessors_bundles_and_carries_the_share(pair):
    """A1f extended to the share (RULE 1; München, 2026-10-20): gutenberg's
    43 GB of bundles are for the space without the instruction, and by the
    book the twin would re-export, re-seed and re-fetch every one for the
    same bytes. The twin ADMITS the predecessor's space (T0, the statements);
    its bundles stay filed under their own segment, found by `bundle_dir`,
    served and listed under every admitted segment; the carry moves
    state/bundles and state/share and re-keys the coverage rows and the
    union cache instead of clearing them."""
    from app.hold import admit as adm
    from app.share import contribute, counting, coverage as cov, members as mem
    root, old, _new = pair
    plain = old                                      # the live Codex, version 4 as the node's
    instructed = _create(root, "instructed", space_version=4, over={"space": {**SPACE, "query": {
        **SPACE["query"], "instruction": "Instruct: find the book\nQuery:"}}})
    assert instructed.admitted_spaces == (instructed.space_id, plain.space_id)
    assert instructed.admitted_segments == (instructed.space_segment, plain.space_segment)
    assert plain.admitted_spaces == (plain.space_id,), "no instruction: its own space only"
    # T0 admits the predecessor's bundle, and nothing else
    header = {"space_id": plain.space_id, "dim": instructed.space.dim, "dtype": instructed.space.dtype,
              "producer_pubkey": "ed25519:" + "aa" * 32}
    adm.check_admissible(instructed, header)
    with pytest.raises(adm.AdmitError, match="another space"):
        adm.check_admissible(plain, {**header, "space_id": instructed.space_id})
    with pytest.raises(adm.AdmitError):
        adm.check_admissible(instructed, {**header, "space_id": "sha256:" + "5e" * 32})
    rec.write_validation(root, "instructed")
    out = seed.seed_shards(root, "instructed", "old", log=quiet)
    sn.create(root, "instructed", snapshot_id=out["snapshot_id"], log=quiet)
    _vectors(root, old)                              # old's table and one coverage row of its own
    # one bundle of old's space, its coverage row and the seeder's union cache
    bid = "sha256:" + "b0" * 32
    held = contribute.bundle_dir(root, "old", plain, "lang=en/00001", bid)
    held.mkdir(parents=True)
    for f in mem.BUNDLE_FILES:
        (held / f).write_bytes(f.encode())
    con = db.connect(_local(root, "old"))
    cov.record(con, bundle_id=bid, shard=cov.shard_id(plain, "lang=en/00001"), producer="k", uids=[], chunks=3,
               tiers={"T0": "pass"}, source="fetched", accepted_at="2026-10-20T10:00:00Z")
    con.close()
    share = root / "old" / "state" / "share"
    share.mkdir(parents=True, exist_ok=True)
    (share / counting.CACHE).write_text(json.dumps({cov.shard_id(plain, "lang=en/00001"): {"bundles": [bid],
                                                                                           "covered": 3}}))
    said: list[str] = []
    dry = carry.carry(root, "old", "instructed", apply=False, log=said.append)
    assert any("state/bundles and state/share" in s for s in said) and dry["apply"] is False
    out = carry.carry(root, "old", "instructed", apply=True, log=said.append)
    assert out["done"]["bundles"] == "moved" and out["done"]["share"] == "moved"
    assert not (root / "old" / "state" / "bundles").exists()
    found = contribute.bundle_dir(root, "instructed", instructed, "lang=en/00001", bid)
    assert found.is_dir() and found.parent.parent.parent.name == plain.space_segment, "filed under its own segment"
    state = root / "instructed" / "state"
    assert [d for s in contribute.segments_of(instructed) for d in mem.bundle_dirs(state, s)] == [found]
    assert contribute.bundle_dir(root, "instructed", instructed, "lang=en/00002", "sha256:" + "c1" * 32).parent \
        .parent.parent.name == instructed.space_segment, "a new export goes under the twin's own segment"
    con = sqlite3.connect(state / "manifest.sqlite")
    shards = {r[0] for r in con.execute("SELECT shard FROM coverage")}
    con.close()
    assert shards == {cov.shard_id(instructed, "lang=en/00001")}, "re-keyed, not cleared"
    assert out["coverage_rows_cleared"] == 2 and any("re-keyed to it (A1f)" in s for s in said)
    union = json.loads((state / "share" / counting.CACHE).read_text())
    assert list(union) == [cov.shard_id(instructed, "lang=en/00001")]


def _foreign_row_and_bundle(root, codex, name="old"):
    """Another producer's accepted bundle in `name`: its row and its files."""
    from app.share import contribute, coverage as cov
    coll = _local(root, name)
    con = db.connect(coll)
    try:
        cov.record(con, bundle_id="sha256:" + "ab" * 32, shard=cov.shard_id(codex, "lang=en/00003"),
                   producer="ed25519:" + "9a" * 32, uids=["gutenberg:10001"], chunks=3, tiers={},
                   source="fetched", accepted_at="2026-10-20T00:00:00Z")
    finally:
        con.close()
    d = contribute.bundle_dir(root, name, codex, "lang=en/00003", "sha256:" + "ab" * 32)
    d.mkdir(parents=True, exist_ok=True)
    (d / "possession.json").write_text('{"gutenberg:10001": "h"}', encoding="utf-8")
    return d


def _coverage(root, name):
    con = db.connect(_local(root, name))
    try:
        return {r[0]: r[1] for r in con.execute("SELECT bundle_id, shard FROM coverage")}
    finally:
        con.close()


def test_a_same_space_rebuilt_carry_keeps_the_source_s_rows_unkeyed_and_copies_its_bundles(pair):
    """2026-10-22, gutenberg p9 → p10 (the same space, records rebuilt): the
    carry cleared the source's coverage rows — the only record of what had
    been landed from another producer — and the held path then signed it all.
    The rows now stay under the SOURCE's shard ids (provenance; the parts
    were re-cut, so they are never the target's coverage) and the bundle
    tree is COPIED (never hard-linked: operator, 2026-11-27), so their
    possession files are read in the target."""
    root, old, re_, _uids, _ids = _rebuilt_pair(pair)
    src_dir = _foreign_row_and_bundle(root, old)
    out = carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    rows = _coverage(root, "re")
    assert rows["sha256:" + "ab" * 32].startswith(old.collection_id), "unkeyed: still the source's shard id"
    assert out["coverage_rows_cleared"] >= 1 and all(not s.startswith(re_.collection_id) for s in rows.values())
    from app.share import contribute
    copied = contribute.bundle_dir(root, "re", re_, "lang=en/00003", "sha256:" + "ab" * 32) / "possession.json"
    assert copied.read_text() == '{"gutenberg:10001": "h"}'
    assert os.stat(copied).st_ino != os.stat(src_dir / "possession.json").st_ino, "copied, never linked"
    assert os.stat(copied).st_nlink == os.stat(src_dir / "possession.json").st_nlink == 1
    marker = json.loads((root / "re" / "state" / carry.MARKER).read_text())
    assert marker["same_space"] is True and marker["predecessors"] == [old.collection_id]
    assert contribute.predecessors(root, "re") == [old.collection_id]


def test_predecessor_rows_restores_a_carry_that_cleared_them(pair):
    """The remedy for a same-space carry made before provenance was kept:
    the source's rows copied unkeyed, its bundle tree copied, the marker
    naming the predecessor. Run again: nothing more."""
    root, old, re_, _uids, _ids = _rebuilt_pair(pair)
    _foreign_row_and_bundle(root, old)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    # as the carry of 2026-10-22 left gutenberg: the rows gone, the tree not carried, an old marker
    con = db.connect(_local(root, "re"))
    try:
        con.execute("DELETE FROM coverage")
        con.commit()
    finally:
        con.close()
    import shutil
    shutil.rmtree(root / "re" / "state" / "bundles", ignore_errors=True)
    m = root / "re" / "state" / carry.MARKER
    m.write_text(json.dumps({k: v for k, v in json.loads(m.read_text()).items()
                             if k not in ("same_space", "predecessors")}))
    from app.share import contribute
    assert contribute.predecessors(root, "re") == []
    dry = carry.keep_predecessor_rows(root, "old", "re", log=quiet)
    assert dry["apply"] is False and _coverage(root, "re") == {}
    out = carry.keep_predecessor_rows(root, "old", "re", apply=True, log=quiet)
    assert out["rows_written"] == out["rows"] >= 2 and out["bundles"]["copied"] >= 1
    assert "sha256:" + "ab" * 32 in _coverage(root, "re")
    assert contribute.predecessors(root, "re") == [old.collection_id]
    again = carry.keep_predecessor_rows(root, "old", "re", apply=True, log=quiet)
    assert again["rows_written"] == 0 and again["bundles"]["copied"] == 0


# ---- A1h: a collection holding no vector, into ANY space --------------------

def _bge_space(root, name="bge"):
    """The same records in another FUNCTION: other weights, other width, another
    query encoder (wikidata from jina-v3 to bge-m3, 2026-10-31)."""
    from functools import partial
    space = {**SPACE, "encoder": {**SPACE["encoder"], "weights": "sha256:" + "be" * 32},
             "dim": 1024, "query": {"encoder": {"weights": "sha256:" + "bf" * 32}, "instruction": None}}
    return col.create_from_recipe(root, "gutenberg", recipe(space=space), platform_image=PLATFORM,
                                  embed=partial(fake_embed, dim=1024),
                                  embed_query=partial(fake_query_embed, dim=1024),
                                  name=name, key=KEY, now=NOW)


def test_unembedded_carries_the_manifest_and_index_into_another_space(pair):
    root, old, _new = pair
    bge = _bge_space(root)
    assert {"encoder.weights", "dim", "query.encoder.weights"} <= set(carry.space_differences(old, bge))
    with pytest.raises(CodexError, match="spaces differ"):
        carry.carry(root, "old", "bge", apply=True, log=quiet)
    (root / "old" / "index").mkdir(parents=True, exist_ok=True)
    (root / "old" / "index" / "words").write_text("the text index")
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    declined = con.execute("SELECT uid FROM documents ORDER BY rowid LIMIT 1").fetchone()[0]
    con.execute("UPDATE documents SET embed_done=-1 WHERE uid=?", (declined,))
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    con.close()

    plan = carry.carry(root, "old", "bge", unembedded=True, log=quiet)
    assert plan["apply"] is False and (root / "old" / "state" / "manifest.sqlite").is_file()
    out = carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)
    assert out["done"] == {"index": "moved", "manifest": "moved"}, "no vector table crosses"
    assert out["documents"] == n
    assert (root / "bge" / "index" / "words").read_text() == "the text index"
    assert json.loads((root / "bge" / "state" / carry.MARKER).read_text())["unembedded"] is True
    coll = _local(root, "bge")
    con = db.connect(coll)
    try:
        assert con.execute("SELECT space_id, dim FROM space").fetchone()[:] == (bge.space_id, 1024)
        spaces._validate_codex(con, coll)            # the boot check passes: not refused
        assert con.execute("SELECT embed_done FROM documents WHERE uid=?", (declined,)).fetchone()[0] == -1
    finally:
        con.close()
    assert carry.records_twin_of(root / "bge" / "state") == old.collection_id
    again = carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)
    assert again["done"] == {"index": "present", "manifest": "present"}


def test_a_declared_jsonl_container_holds_the_records_of_an_undeclared_one(pair):
    """09 §9.5: below version 9 an absent `slicing.container` reads as JSONL, so a
    version-11 Codex declaring "jsonl" holds its version-8 source's parts
    (wikidata into Nemotron's space, 2026-11-03); "parquet" is other parts."""
    _root, old, _new = pair
    base = old.slicing if isinstance(old.slicing, dict) else {}
    assert seed.record_differences(old, replace(old, slicing={**base, "container": "jsonl"})) == []
    assert seed.record_differences(old, replace(old, slicing={**base, "container": "parquet"})) == ["slicing"]
    seed.refuse_unless_same_records(old, replace(old, slicing={**base, "container": "jsonl"}), "carry")


def test_unembedded_refuses_a_source_that_holds_a_vector(pair):
    root, old, _new = pair
    _bge_space(root)
    _vectors(root, old)
    with pytest.raises(CodexError, match="holds vectors .*row"):
        carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)
    assert (root / "old" / "state" / "manifest.sqlite").is_file()


def test_unembedded_refuses_a_document_marked_embedded(pair):
    root, _old, _new = pair
    _bge_space(root)
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    con.execute("UPDATE documents SET embed_done=1 WHERE rowid=(SELECT MIN(rowid) FROM documents)")
    con.commit()
    con.close()
    with pytest.raises(CodexError, match="marked embedded"):
        carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)


def test_unembedded_refuses_other_records_and_any_other_mode(pair):
    root, _old, new = pair
    col.create(root, replace(new, parser=Parser("gutenberg", 99)), name="other")
    with pytest.raises(CodexError, match="parser"):
        carry.carry(root, "old", "other", unembedded=True, apply=True, log=quiet)
    _bge_space(root)
    for mode in ({"rebuilt": True}, {"resliced": True}, {"recut": True}, {"keep": ARCHIVE}):
        with pytest.raises(CodexError, match="carries no vector"):
            carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet, **mode)
    assert (root / "old" / "state" / "manifest.sqlite").is_file()


def test_the_command_carries_unembedded(pair, capsys):
    from app.surfaces import louise
    root, _old, _new = pair
    bge = _bge_space(root)
    assert louise.main(["dev", "carry", "old", "bge", "--root", str(root), "--unembedded", "--yes"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["carry"]["space_id"] == bge.space_id and printed["carry"]["unembedded"] is True


def test_unembedded_refuses_what_cuts_the_chunks(pair, monkeypatch):
    """The text index is keyed on chunk ids and the manifest counts chunks: the
    layers (chunker, rule, input form) and the cleaning may not differ (A1h)."""
    from app.hold.codex import INPUT_PAIR
    root, _old, _new = pair
    bge = _bge_space(root)
    chunker = replace(bge.layers[0].chunker, version=bge.layers[0].chunker.version + 1)
    col.create(root, replace(bge, layers=(replace(bge.layers[0], chunker=chunker),)), name="rechunked")
    col.create(root, replace(bge, cleaning_version=bge.cleaning_version + 1), name="recleaned")
    for name, what in (("rechunked", "layers"), ("recleaned", "cleaning_version")):
        with pytest.raises(CodexError, match=what):
            carry.carry(root, "old", name, unembedded=True, apply=True, log=quiet)
    # the input form alone (no record decides it): a pair layer is refused on
    # this chunker at create, so the twin is read as one in memory
    real = col.resolve

    def resolve(r, ref, *, exact=False):
        name, c = real(r, ref)
        if ref != "bge":
            return name, c
        return name, replace(c, layers=(replace(c.layers[0], input=INPUT_PAIR),))
    monkeypatch.setattr(col, "resolve", resolve)
    with pytest.raises(CodexError, match="differ in layers"):
        carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)
    assert (root / "old" / "state" / "manifest.sqlite").is_file()


def test_unembedded_resumes_a_move_stopped_between_the_index_and_the_manifest(pair, monkeypatch):
    """invariant 2: index/ first, the manifest last — its arrival is the commit;
    a run that finds the index moved and no manifest finishes, never restarts."""
    root, _old, _new = pair
    _bge_space(root)
    (root / "old" / "index").mkdir(parents=True, exist_ok=True)
    (root / "old" / "index" / "words").write_text("the text index")
    real = carry._transfer

    def stopped_at_the_manifest(src, dst, *, copy):
        if src.name == "manifest.sqlite":
            raise Stopped
        return real(src, dst, copy=copy)
    monkeypatch.setattr(carry, "_transfer", stopped_at_the_manifest)
    with pytest.raises(Stopped):
        carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)
    monkeypatch.undo()
    assert (root / "bge" / "index" / "words").is_file() and not (root / "bge" / "state" / "manifest.sqlite").exists()
    out = carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)
    assert out["done"] == {"index": "present", "manifest": "moved"}
    assert not (root / "old" / "state" / "manifest.sqlite").exists()


# ---- NOT HELD: a document left with no row holds no earlier version ----------
#
# München, 2026-11-07: wikidata's 458,636 "superseded" documents (grey on the
# card: "an earlier version, searched until re-embedded") held no vector — the
# re-creation wiped the table and cleared the marks, kept embed_version 2, and
# `carry --unembedded` carried the manifest. Every carry path that deletes a
# document's last row now zeroes its version, after the delete
# (app/store/embed_marks.py, "NOT HELD"); status.SUPERSEDED reads what they leave.

E = 7                                                  # an EMBED_VERSION that is not 0


def _versions(coll) -> dict[str, int]:
    con = db.connect(coll)
    try:
        return {r[0]: int(r[1] or 0) for r in con.execute("SELECT uid, embed_version FROM documents")}
    finally:
        con.close()


def _superseded(coll) -> int:
    from app.hold import status
    con = db.connect(coll)
    try:
        return status.bounded(con, stored=None)["embed"].superseded
    finally:
        con.close()


def _embedded_at(coll, version=E) -> None:
    """Every document parsed, indexed, chunked and embedded at `version`."""
    con = db.connect(coll)
    try:
        con.execute("UPDATE documents SET in_scope=1, rdf_done=1, fts_done=1, chunks=3, error=NULL, "
                    "retries=0, embed_done=1, embed_version=?", (version,))
    finally:
        con.close()


def test_a_recreation_wipe_carried_unembedded_counts_nothing_superseded(pair):
    """The wikidata case whole: embedded, the vectors wiped and the marks
    cleared with the versions kept, then `carry --unembedded`: the source reads
    superseded (the defect), the target reads 0, its declined keep theirs."""
    import shutil
    root, old, _new = pair
    _bge_space(root)
    uids, _ids = _vectors(root, old)
    src = _local(root, "old")
    _embedded_at(src)
    # the wipe (operator, 2026-11-03: "Wipe wikidata vectors … rule 1")
    embeddings._dbs.pop(str(src.lance_dir), None)
    shutil.rmtree(src.lance_dir)
    con = db.connect(src)
    con.execute("UPDATE documents SET embed_done=0")
    con.execute("UPDATE documents SET embed_done=-1 WHERE uid=?", (uids[0],))   # declined, version kept
    con.close()
    assert _superseded(src) == len(uids) - 1, "the defect: plain waiting work counted as held"

    out = carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)
    assert out["versions_cleared"] == len(uids) - 1
    tgt = _local(root, "bge")
    assert _superseded(tgt) == 0
    assert _versions(tgt) == {uids[0]: E, **{u: 0 for u in uids[1:]}}, "the declined keep theirs"
    again = carry.carry(root, "old", "bge", unembedded=True, apply=True, log=quiet)
    assert again["versions_cleared"] == 0, "a second run finds nothing"


def test_keep_zeroes_the_version_of_a_document_left_with_no_row(pair):
    """doc 0 keeps every row, doc 1 keeps one (the archive's verified), doc 2
    keeps none: only doc 2 holds no earlier version afterwards."""
    root, uids, ids = _carried(pair)
    coll, _kept = _provenance(root, uids, ids)
    _embedded_at(coll)
    carry.keep_producer(root, "new", ARCHIVE, window=1, log=quiet)
    assert _versions(coll) == {uids[0]: E, uids[1]: E, uids[2]: 0}
    assert _superseded(coll) == 1, "doc 1 still holds a row: an earlier version, searched"


def test_keep_by_scan_zeroes_the_version_of_a_document_dropped_whole(pair):
    root, uids, ids = _carried(pair)
    coll, _kept = _provenance(root, uids, ids)
    _embedded_at(coll)
    carry.keep_producer_scan(root, "new", ARCHIVE, log=quiet)
    assert _versions(coll) == {uids[0]: E, uids[1]: E, uids[2]: 0}


def test_keep_zeroes_a_version_only_after_the_rows_are_gone_and_resumes_it(pair, monkeypatch):
    """invariant 2's order: marked first, rows deleted, version zeroed last. A
    stop at the delete leaves the version (the harmless overstatement); the
    resumed window zeroes it from what it recorded."""
    root, uids, ids = _carried(pair)
    coll, _kept = _provenance(root, uids, ids)
    _embedded_at(coll)
    real, calls = embeddings.delete_chunks, []

    def dies_on_the_third(chunk_ids, **kw):
        calls.append(list(chunk_ids))
        if len(calls) == 3:                            # doc 2's window, the one that goes whole
            raise Stopped
        return real(chunk_ids, **kw)
    monkeypatch.setattr(embeddings, "delete_chunks", dies_on_the_third)
    with pytest.raises(Stopped):
        carry.keep_producer(root, "new", ARCHIVE, window=1, log=quiet)
    con = db.connect(coll)
    try:
        assert con.execute("SELECT embed_done, embed_version FROM documents WHERE uid=?",
                           (uids[2],)).fetchone()[:] == (0, E), "marked, its rows still held: version kept"
    finally:
        con.close()
    monkeypatch.setattr(embeddings, "delete_chunks", real)
    carry.keep_producer(root, "new", ARCHIVE, window=1, log=quiet)
    assert _versions(coll)[uids[2]] == 0


def test_reconcile_zeroes_the_version_of_a_document_whose_vectors_go(pair, corpus_dir):
    root, _old, _re, uids, _ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    refused = uids[1]
    coll = _local(root, "re")
    _embedded_at(coll)
    con = db.connect(coll)
    try:      # what the scan writes for an UnindexableDocument: refused at the rebuild
        con.execute("UPDATE documents SET error=? WHERE uid=?", ("UnindexableDocument: broken", refused))
    finally:
        con.close()
    _build_and_freeze(root, "re", corpus_dir)
    carry.reconcile(root, "old", "re", log=quiet)
    got = _versions(coll)
    assert got[refused] == 0 and all(got[u] == E for u in uids if u != refused), got


def test_drop_rows_zeroes_the_version_of_a_document_left_with_no_row(pair, monkeypatch):
    """A row list names chunks: doc 0 loses all three rows, one window each, and
    is zeroed by the window that took its last; doc 1 loses one of three and
    keeps its version — it still holds rows."""
    root, uids, ids = _carried(pair)
    coll, _kept = _provenance(root, uids, ids)
    _embedded_at(coll)
    real, seen = embeddings.books_with_vectors, []

    def asked(books, collection=None, **kw):
        seen.append(sorted(books))
        assert kw.get("strict") is True, "a write follows: an unreadable store must raise"
        return real(books, collection, **kw)
    monkeypatch.setattr(embeddings, "books_with_vectors", asked)
    out = carry.drop_rows(root, "new", [ids[0], ids[1], ids[2], ids[3]], window=1, log=quiet)
    assert out["verified"] and out["dropped"] == 4
    assert _versions(coll) == {uids[0]: 0, uids[1]: E, uids[2]: E}
    assert len(seen) == 4, "the table asked once a window, after its delete"


def test_drop_rows_keeps_the_versions_when_the_table_cannot_say(pair, monkeypatch):
    """Not proven gone, never zeroed: the drop stands, the versions stay (the
    overstatement `dev superseded-repair` repairs), and the log says so."""
    root, uids, ids = _carried(pair)
    coll, _kept = _provenance(root, uids, ids)
    _embedded_at(coll)

    def broken(*_a, **_k):
        raise OSError("the store cannot be read")
    monkeypatch.setattr(embeddings, "books_with_vectors", broken)
    said: list[str] = []
    out = carry.drop_rows(root, "new", ids[:3], log=said.append)
    assert out["verified"] and out["dropped"] == 3
    assert _versions(coll)[uids[0]] == E
    assert any("superseded-repair" in m for m in said), said


# ---- A1i: a SISTER in another space — the source keeps its vectors ----------

def _sister_ready(root, old):
    """`old` holding vectors and every mark, queue and table that speaks of
    them; `bge` (another function) made, its parts seeded from `old`'s."""
    _vectors(root, old)
    bge = _bge_space(root)
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    first = con.execute("SELECT uid FROM documents ORDER BY rowid LIMIT 1").fetchone()[0]
    last = con.execute("SELECT uid FROM documents ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    con.execute("UPDATE documents SET embed_done=1, embed_version=7 WHERE uid<>?", (last,))
    con.execute("UPDATE documents SET embed_done=-1, embed_version=7 WHERE uid=?", (last,))
    con.execute("INSERT INTO embed_queue(uid, priority, ts) VALUES(?, 1, 0)", (first,))
    con.execute("INSERT INTO chunk_hashes(text_hash, chunk_id, native_id) VALUES(x'00ff', ?, 1)",
                (first + "#0",))
    con.execute("INSERT INTO chunk_verification(chunk_id, uid, state) VALUES(?, ?, 'imported')",
                (first + "#0", first))
    con.execute("INSERT INTO control(key, value) VALUES('embed_gate', '{}'), ('publish:x', '1'), "
                "('slice_scope', 'kept'), ('document_counts', '{\"counts\": {\"embed_done\": 9}, \"at\": 1}'), "
                "('stage_rate', '{}')")
    con.commit()
    con.close()
    (root / "old" / "index").mkdir(parents=True, exist_ok=True)
    (root / "old" / "index" / "words").write_text("the text index")
    out = seed.seed_shards(root, "bge", "old", log=quiet)
    rec.write_validation(root, "bge")
    sn.create(root, "bge", snapshot_id=out["snapshot_id"], log=quiet)
    return bge, last


def test_a_sister_copies_the_manifest_and_index_and_says_none_of_its_vectors_held(pair):
    root, old, _new = pair
    bge, declined = _sister_ready(root, old)
    rows = spaces.known_lance_rows(_local(root, "old").lance_dir)
    assert rows, "the source holds vectors: what A1h refuses and A1i keeps with it"
    with pytest.raises(CodexError, match="holds vectors"):
        carry.carry(root, "old", "bge", unembedded=True, copy=True, apply=True, log=quiet)
    plan = carry.carry(root, "old", "bge", sister=True, copy=True, log=quiet)
    assert plan["apply"] is False and not (root / "bge" / "state" / "manifest.sqlite").exists()
    out = carry.carry(root, "old", "bge", sister=True, copy=True, apply=True, log=quiet)
    assert set(out["done"]) == {"index", "manifest"}, "no vector table crosses"
    assert (root / "bge" / "index" / "words").read_text() == "the text index"
    assert spaces.known_lance_rows(_local(root, "old").lance_dir) == rows, "the source keeps its vectors"
    assert not spaces.known_lance_rows(_local(root, "bge").lance_dir)
    con = sqlite3.connect(root / "bge" / "state" / "manifest.sqlite")
    try:
        marks = dict(con.execute("SELECT uid, embed_done FROM documents").fetchall())
        assert marks[declined] == -1 and set(marks.values()) <= {0, -1}, "nothing marked embedded"
        assert {v for (v,) in con.execute("SELECT DISTINCT COALESCE(embed_version,0) FROM documents")} == {0}
        for t in ("embed_queue", "chunk_hashes", "chunk_verification", "coverage"):
            assert con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0, t
        keys = {k for (k,) in con.execute("SELECT key FROM control")}
        assert "embed_gate" not in keys and "publish:x" not in keys and "slice_scope" in keys
        # the source's progress is not hers: her card recounts, her ETA is measured afresh
        assert "document_counts" not in keys and "stage_rate" not in keys
        assert con.execute("SELECT space_id, dim FROM space").fetchone() == (bge.space_id, 1024)
    finally:
        con.close()
    src = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    try:
        assert src.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0] > 0
        assert src.execute("SELECT COUNT(*) FROM chunk_hashes").fetchone()[0] == 1, "the source is untouched"
    finally:
        src.close()
    coll = _local(root, "bge")
    con = db.connect(coll)
    try:
        spaces._validate_codex(con, coll)            # the boot check passes: not refused
    finally:
        con.close()
    assert json.loads((root / "bge" / "state" / carry.MARKER).read_text())["sister"] is True
    again = carry.carry(root, "old", "bge", sister=True, copy=True, apply=True, log=quiet)
    assert again["done"] == {"index": "present", "manifest": "present"}


def test_a_sister_refuses_a_move_one_space_other_records_and_other_modes(pair):
    root, old, new = pair
    _sister_ready(root, old)
    with pytest.raises(CodexError, match="copies"):
        carry.carry(root, "old", "bge", sister=True, apply=True, log=quiet)
    for mode in ({"unembedded": True}, {"rebuilt": True}, {"resliced": True}, {"keep": ARCHIVE}):
        with pytest.raises(CodexError, match="carries no vector"):
            carry.carry(root, "old", "bge", sister=True, copy=True, apply=True, log=quiet, **mode)
    col.create(root, replace(old, parser=Parser("gutenberg", 99)), name="other")
    with pytest.raises(CodexError, match="parser"):
        carry.carry(root, "old", "other", sister=True, copy=True, apply=True, log=quiet)
    col.create(root, replace(old, work=replace(old.work, tokens=old.work.tokens + 1)), name="twin")
    with pytest.raises(CodexError, match="one space"):
        carry.carry(root, "old", "twin", sister=True, copy=True, apply=True, log=quiet)
    assert not (root / "bge" / "state" / "manifest.sqlite").exists()


def test_a_relayered_sister_carries_the_manifest_without_its_index_marks(pair):
    """A1i relayered (2026-11-08, normattiva-nemo): her layers differ, so
    nothing they cut crosses — no text index, every document's index marks
    and counts emptied for the worker — and everything a record decides does."""
    root, old, _new = pair
    _vectors(root, old)
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    con.execute("UPDATE documents SET fts_done=1, fts_version=3, entity_version=2, chunks=5, tokens=900, "
                "rdf_done=1")
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    con.close()
    (root / "old" / "index").mkdir(parents=True, exist_ok=True)
    (root / "old" / "index" / "words").write_text("the text index")
    from tests.hold.test_template import SPACE, recipe
    from functools import partial
    space = {**SPACE, "encoder": {**SPACE["encoder"], "weights": "sha256:" + "be" * 32},
             "dim": 1024, "query": {"encoder": None, "instruction": "query: "}}
    layers = [{"rule": "default", "chunker": {"id": "fixed", "version": 1, "params": {"tokens": 3, "overlap": 0}},
               "input": {"form": "text"}}]
    col.create_from_recipe(root, "gutenberg", recipe(space=space, layers=layers, work={"tokens": 7_000_000}),
                           platform_image=PLATFORM, embed=partial(fake_embed, dim=1024),
                           name="cut", key=KEY, now=NOW)
    with pytest.raises(CodexError, match="layers"):
        carry.carry(root, "old", "cut", sister=True, copy=True, apply=True, log=quiet)
    with pytest.raises(CodexError, match="with --sister only"):
        carry.carry(root, "old", "cut", relayered=True, copy=True, apply=True, log=quiet)
    out = carry.carry(root, "old", "cut", sister=True, relayered=True, copy=True, apply=True, log=quiet)
    assert not (root / "cut" / "index" / "words").exists(), "her layers cut other chunks"
    assert out["reset"]["unindexed"] == n
    con = sqlite3.connect(root / "cut" / "state" / "manifest.sqlite")
    try:
        assert con.execute("SELECT COUNT(*), SUM(rdf_done) FROM documents").fetchone() == (n, n), \
            "what a record decides is carried"
        assert con.execute("SELECT COUNT(*) FROM documents WHERE fts_done<>0 OR fts_version<>0 OR "
                           "entity_version<>0 OR chunks<>0 OR tokens<>0").fetchone()[0] == 0
    finally:
        con.close()
    assert json.loads((root / "cut" / "state" / carry.MARKER).read_text())["relayered"] is True
    again = carry.carry(root, "old", "cut", sister=True, relayered=True, copy=True, apply=True, log=quiet)
    assert again["done"]["manifest"] == "present"


def test_a_relayered_sister_may_differ_by_her_facets_too(pair):
    """02 §2.7 amended 2026-11-12: the facets write no record byte and cut
    no chunk, and nothing derived from them crosses — a sister declaring
    other facets is carried as one declaring the same; a facets difference
    beside another record-deciding one is still refused by that one."""
    root, old, _new = pair
    _vectors(root, old)
    from tests.hold.test_template import SPACE, recipe
    from functools import partial
    space = {**SPACE, "encoder": {**SPACE["encoder"], "weights": "sha256:" + "be" * 32},
             "dim": 1024, "query": {"encoder": None, "instruction": "query: "}}
    layers = [{"rule": "default", "chunker": {"id": "fixed", "version": 1, "params": {"tokens": 3, "overlap": 0}},
               "input": {"form": "text"}}]
    assert [f.field for f in old.facets] == ["lang", "subjects"]
    col.create_from_recipe(root, "gutenberg", recipe(space=space, layers=layers, work={"tokens": 7_000_000},
                                                     facets=[{"field": "lang", "kind": "flat"}]),
                           platform_image=PLATFORM, embed=partial(fake_embed, dim=1024),
                           name="cutf", key=KEY, now=NOW)
    out = carry.carry(root, "old", "cutf", sister=True, relayered=True, copy=True, apply=True, log=quiet)
    assert out["done"]["manifest"] != "present" and not (root / "cutf" / "index" / "words").exists()
    col.create_from_recipe(root, "gutenberg", recipe(space=space, layers=layers, work={"tokens": 7_000_001},
                                                     facets=[{"field": "lang", "kind": "flat"}],
                                                     erasure="append-only"),
                           platform_image=PLATFORM, embed=partial(fake_embed, dim=1024),
                           name="cutg", key=KEY, now=NOW)
    with pytest.raises(CodexError, match=r"differ in erasure, which decide.*only the layers and the facets"):
        carry.carry(root, "old", "cutg", sister=True, relayered=True, copy=True, apply=True, log=quiet)


def test_a_relayered_sister_that_cuts_alike_is_refused(pair):
    root, old, _new = pair
    _sister_ready(root, old)
    with pytest.raises(CodexError, match="cut alike"):
        carry.carry(root, "old", "bge", sister=True, relayered=True, copy=True, apply=True, log=quiet)


def test_reconcile_holds_a_window_not_the_snapshots_and_reads_each_part_once(pair, corpus_dir, monkeypatch):
    """München, 2026-11-09: pubmed → pubmed9's reconcile held both
    snapshots' 41 M records in dicts and was OOM-killed twice at a 20 GB cap.
    The maps are a side table on disk, filled one part at a time by the pool,
    resumable at a part, read a window at a time, removed once done."""
    from app.engines import parallel
    root, old, re_, uids, ids = _rebuilt_pair(pair)
    carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    _build_and_freeze(root, "re", corpus_dir)
    monkeypatch.setattr(carry, "_content_of", lambda *a: pytest.fail("a whole snapshot in memory"))
    asked: list[int] = []
    real = parallel.each_part
    monkeypatch.setattr(parallel, "each_part", lambda fn, tasks: (asked.append(len(tasks)), real(fn, tasks))[1])
    side = carry._content_table(root, "old", "re", quiet)          # a run stopped after its fill
    assert side.is_file() and sum(asked) > 0
    asked.clear()
    out = carry.reconcile(root, "old", "re", window=1, log=quiet)
    assert sum(asked) == 0, "resumed: no part read twice"
    assert out["kept"] == len(uids) and out["reset"] == 0, out
    assert out["records_before"] == out["records_after"] == len(uids)
    assert not side.exists(), "derived: gone once the reconcile is done"


def test_facets_decide_no_record_and_a_carried_index_counts_its_own_facets(pair, tmp_path):
    """Architecture session, 2026-11-11: `facets` left `seed.record_differences`
    (they decide no record byte), and the facet marker is keyed on the
    Codex's declared facets too, so an index directory carried from a
    collection whose facets differ is counted again, never taken as its own."""
    from dataclasses import replace as _replace
    from app.ask import facets as ask_facets
    from app.hold.codex import Facet
    root, old, _new = pair
    other = _replace(old, facets=(*old.facets, Facet(field="lang", kind="flat")))
    assert seed.record_differences(old, other) == [], "facets decide no record byte"
    index_dir = tmp_path / "idx"
    ask_facets.write_marker(index_dir, "2026-08", "sha256:aa", facets=ask_facets.facets_digest(old))
    assert ask_facets.marker_facets(index_dir) == ask_facets.facets_digest(old)
    assert ask_facets.marker_facets(index_dir) != ask_facets.facets_digest(other), \
        "the same snapshot under other facets is not this collection's count"
    legacy = tmp_path / "legacy"
    ask_facets.write_marker(legacy, "2026-08", "sha256:aa")
    assert ask_facets.marker_facets(legacy) is None, "a marker from before names no facets and stays valid"


# ---- the target reads the source's corpus through its own link (2026-11-15) --
def _origins(root, tmp_path):
    """`old`'s origin a folder of files, `re`'s the EMPTY folder `create`
    made (`link_shared_roots` with ORIGINS_ROOT set), and one of `old`'s
    documents located under `old/origin`, as every live manifest's are."""
    corpora = tmp_path / "corpora"
    (corpora / "old" / "akn").mkdir(parents=True)
    (corpora / "old" / "akn" / "codici.zip").write_bytes(b"the corpus")
    (corpora / "re").mkdir()
    for name in ("old", "re"):
        (root / name / "origin").symlink_to(corpora / name, target_is_directory=True)
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    uid = con.execute("SELECT uid FROM documents ORDER BY rowid LIMIT 1").fetchone()[0]
    con.execute("UPDATE documents SET path = ? WHERE uid = ?",
                (f"{root}/old/origin/akn/codici.zip::x.xml", uid))
    con.commit(); con.close()
    return corpora, uid


def _path(root, name, uid):
    con = sqlite3.connect(root / name / "state" / "manifest.sqlite")
    try:
        return con.execute("SELECT path FROM documents WHERE uid = ?", (uid,)).fetchone()[0]
    finally:
        con.close()


def test_a_carried_collection_reads_the_sources_corpus_through_its_own_link(pair, tmp_path):
    """München, 2026-11-15: Normattiva re-created on parser 10 had an origin
    linked to a new EMPTY folder; its copied paths read the source's corpus
    until the source was forgotten and the copy renamed onto its name — then
    "embed: origin missing". The carry links the target's origin to the
    source's corpus, removes the empty folder, and re-roots the paths."""
    from app.hold import rename
    root, _old, _re, _uids, _ids = _rebuilt_pair(pair)
    corpora, uid = _origins(root, tmp_path)
    plan = carry.carry(root, "old", "re", rebuilt=True, copy=True, log=quiet)
    assert plan["origin"].startswith(f"would link to {corpora / 'old'}")
    assert (corpora / "re").is_dir(), "a dry run writes nothing"
    out = carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    assert (root / "re" / "origin").resolve() == (corpora / "old").resolve()
    assert not (corpora / "re").exists(), "create's empty folder is gone"
    assert out["origin"]["paths"]["documents.path"] >= 1
    path = _path(root, "re", uid)
    assert path == f"{root}/re/origin/akn/codici.zip::x.xml"
    assert Path(path.split("::")[0]).read_bytes() == b"the corpus"
    assert _path(root, "old", uid).startswith(f"{root}/old/"), "the source's own paths untouched"
    # the source's forget keeps the folder its sister reads (forget/rename's rule)
    assert rename._origin_shared(root, "old", corpora / "old") == ["re"]
    # run again (a resumed carry): the link is shared, nothing more to re-root
    again = carry.share_origin(root, "old", "re")
    assert again["origin"] == "shared" and sum(again["paths"].values()) == 0


def test_a_target_whose_origin_holds_another_corpus_is_refused_before_anything_moves(pair, tmp_path):
    root, _old, _re, _uids, _ids = _rebuilt_pair(pair)
    corpora, _uid = _origins(root, tmp_path)
    (corpora / "re" / "other.zip").write_bytes(b"another corpus")
    with pytest.raises(CodexError, match="holds another corpus"):
        carry.carry(root, "old", "re", rebuilt=True, copy=True, log=quiet)
    assert not (root / "re" / "state" / carry.MARKER).exists()
    assert (root / "re" / "origin").resolve() == (corpora / "re").resolve()


def test_a_source_with_no_origin_folder_shares_nothing(pair):
    """The fixtures' corpus outside the root (the live collections all have
    one): nothing is linked, nothing re-rooted, the carry as before."""
    root, _old, _re, _uids, _ids = _rebuilt_pair(pair)
    out = carry.carry(root, "old", "re", rebuilt=True, copy=True, apply=True, log=quiet)
    assert "nothing shared" in out["origin"]["origin"] and not (root / "re" / "origin").exists()


def test_the_command_repairs_a_carry_finished_before_the_origin_was_shared(pair, tmp_path, capsys):
    """NeuRIS5 (2026-11-15): carried, its origin still the empty folder."""
    from app.surfaces import louise
    root, _old, _re, _uids, _ids = _rebuilt_pair(pair)
    corpora, uid = _origins(root, tmp_path)
    import shutil
    (root / "re" / "state").mkdir(parents=True, exist_ok=True)
    shutil.copy(root / "old" / "state" / "manifest.sqlite", root / "re" / "state" / "manifest.sqlite")
    args = ["dev", "carry", "--root", str(root), "old", "re", "--share-origin"]
    assert louise.main(args) == 0 and (corpora / "re").is_dir(), "without --yes, the plan"
    assert louise.main([*args, "--yes"]) == 0
    assert (root / "re" / "origin").resolve() == (corpora / "old").resolve()
    assert _path(root, "re", uid) == f"{root}/re/origin/akn/codici.zip::x.xml"


def test_a_forget_that_would_cut_a_sister_off_its_corpus_is_refused(pair, tmp_path, monkeypatch):
    """NeuRIS5 before its repair: its paths read through NeuRIS's link, and
    nothing else links /corpora/NeuRIS, so NeuRIS's forget would remove the
    corpus itself. Refused, naming the repair; after it, the forget keeps the
    corpus the sister now links."""
    import shutil
    from app.hold import forget
    monkeypatch.setenv("ORIGINS_ROOT", str(tmp_path / "corpora"))
    root, _old, _re, _uids, _ids = _rebuilt_pair(pair)
    corpora, uid = _origins(root, tmp_path)
    (root / "re" / "state").mkdir(parents=True, exist_ok=True)
    shutil.copy(root / "old" / "state" / "manifest.sqlite", root / "re" / "state" / "manifest.sqlite")
    assert forget.read_through(root, "old") == {"re": 1}
    for dry in (True, False):
        with pytest.raises(CodexError, match=r"re still read their corpus.*--share-origin"):
            forget.forget(root, "old", dry_run=dry)
    assert (root / "old").is_dir() and (corpora / "old" / "akn" / "codici.zip").is_file()
    carry.share_origin(root, "old", "re")
    assert forget.read_through(root, "old") == {}
    out = forget.forget(root, "old")
    assert not (root / "old").exists() and str(corpora / "old") not in out["removed"]
    assert Path(_path(root, "re", uid).split("::")[0]).read_bytes() == b"the corpus"


def test_a_seeded_part_s_tokens_follow_her_own_space_s_ctx():
    """München, 2026-11-28: gutenberg-nemo (an encoder sister, Nemotron ctx
    8191) was withdrawn for "lang=ar/1: tokens 32764 != 32768" against
    gutenberg (ctx 8192). `tokens` is chunks × the space's ctx: held to HER
    ctx, never to her sister's; every other field still to the source's."""
    from types import SimpleNamespace as P
    want = {("lang=ar", 1): P(root="r", records_root="rr", first_id="a", last_id="b", records=2,
                             chunks=4, chunks_root="c", tokens=4 * 8192, bytes=10)}
    mine = {("lang=ar", 1): P(root="r", records_root="rr", first_id="a", last_id="b", records=2,
                             chunks=4, chunks_root="c", tokens=4 * 8191, bytes=10)}
    assert seed.part_differences(mine, want, 8191) == []
    # the same chunks stated at the wrong ctx, or other chunks: refused
    assert seed.part_differences(mine, want, 8192) == ["lang=ar/1: tokens 32764 != chunks × ctx 32768"]
    other = {k: P(**{**vars(v), "chunks": 5, "tokens": 5 * 8191}) for k, v in mine.items()}
    assert seed.part_differences(other, want, 8191) == ["lang=ar/1: chunks 5 != 4"]


def test_stores_under_answers_as_one_scan_over_every_window(tmp_path):
    """München, 2026-12-17: wikipedia's forget waited 80+ min on one thread
    reading wikipedia.next's ~53 M paths. The windows read them N at a time
    and answer as the one `instr` query did: a hit in the last window, the
    first, a middle one, none; a gap in the rowids; an empty table; a path
    that holds the prefix past its start; a table that is not there."""
    import sqlite3
    from app.hold import forget
    m = tmp_path / "manifest.sqlite"
    con = sqlite3.connect(m)
    con.execute("CREATE TABLE documents (path TEXT NOT NULL)")
    con.execute("CREATE TABLE fetch_files (local_path TEXT)")
    con.executemany("INSERT INTO documents(rowid, path) VALUES(?, ?)",
                    [(i, f"/r/self/origin/{i}") for i in [*range(1, 40), *range(1000, 1010)]])
    con.commit()
    prefix = "/r/old/"

    def ask(**kw):
        return forget.stores_under(m, "documents", "path", prefix, threads=4, window=3, **kw)
    assert ask() is False
    for rowid in (1, 20, 1009):
        con.execute("UPDATE documents SET path=? WHERE rowid=?", (f"/r/old/origin/{rowid}", rowid))
        con.commit()
        assert ask() is True, rowid
        assert forget.stores_under(m, "documents", "path", prefix) is True, "the default window"
        con.execute("UPDATE documents SET path=? WHERE rowid=?", (f"/r/self/origin/{rowid}", rowid))
        con.commit()
    con.execute("UPDATE documents SET path='zip::/r/old/x' WHERE rowid=5")
    con.commit()
    assert ask() is True, "instr, as before: anywhere in the path"
    assert forget.stores_under(m, "fetch_files", "local_path", prefix, threads=4, window=3) is False
    con.execute("INSERT INTO fetch_files(local_path) VALUES(NULL), ('/r/old/f')")
    con.commit()
    assert forget.stores_under(m, "fetch_files", "local_path", prefix, threads=4, window=1) is True
    assert forget.stores_under(m, "no_such_table", "path", prefix) is False
    plan = " ".join(str(r[-1]) for r in con.execute(
        "EXPLAIN QUERY PLAN " + forget.BOUNDS_SQL.format(table="documents")))
    assert "SCAN documents" not in plan and "SEARCH documents" in plan, \
        f"the window bounds read the b-tree's two ends, never the table: {plan}"
    con.close()



def _documents_rows(path):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT rowid, * FROM documents ORDER BY rowid")]
    finally:
        con.close()


def _old_origin(root, tmp_path):
    """`old`'s origin a folder, its documents located under it (as live ones are)."""
    corpus = tmp_path / "corpora" / "old"
    corpus.mkdir(parents=True)
    (root / "old" / "origin").symlink_to(corpus, target_is_directory=True)
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    con.execute("UPDATE documents SET path = ? || uid", (f"{root}/old/origin/",))
    con.commit()
    con.close()


@pytest.mark.parametrize("fold", [True, False])
def test_a_sisters_reset_rides_the_re_root_walk_and_leaves_what_its_own_walk_left(pair, monkeypatch, tmp_path, fold):
    """ONE WALK (München, 2026-12-16: wikipedia-nemo, 75 M rows / 88 GB, the
    reset's own walk ~50 min at 31 MiB/s after the re-root's): the marks are
    written by share_origin's walk and the reset walks no document; folded or
    not, the target's documents are the same."""
    from app.hold import rename
    root, old, _new = pair
    _sister_ready(root, old)
    _old_origin(root, tmp_path)
    before = _documents_rows(root / "old" / "state" / "manifest.sqlite")
    if not fold:
        monkeypatch.setattr(carry, "sister_walk", lambda *, relayered: ())
    real, walks, resets = rename._rewrite_paths, [], []
    monkeypatch.setattr(rename, "_rewrite_paths", lambda *a, **k: walks.append(k.get("also")) or real(*a, **k))
    real_reset = carry._sister_reset
    monkeypatch.setattr(carry, "_sister_reset", lambda *a, **k: resets.append(k.get("walked")) or real_reset(*a, **k))
    out = carry.carry(root, "old", "bge", sister=True, copy=True, apply=True, log=quiet)
    n = len(before)
    assert walks == [carry.sister_walk(relayered=False) if fold else ()]
    assert resets == [{"marks": n} if fold else None], "folded: the reset walks no document"
    assert out["reset"]["marks"] == n and "also" not in out["origin"] and "paths" in out["origin"]
    old_root, new_root = str(root / "old") + "/", str(root / "bge") + "/"
    want = [{**r, "path": (r["path"] or "").replace(old_root, new_root) if r["path"] else r["path"],
             "embed_done": 0 if r["embed_done"] > 0 else r["embed_done"], "embed_version": 0} for r in before]
    assert _documents_rows(root / "bge" / "state" / "manifest.sqlite") == want


def test_a_sisters_reset_walks_itself_where_the_source_has_no_origin(pair, monkeypatch):
    """No origin, no re-root walk: the reset's own walk writes the marks."""
    import shutil
    root, old, _new = pair
    _sister_ready(root, old)
    origin = root / "old" / "origin"
    if origin.is_symlink():
        origin.unlink()
    elif origin.exists():
        shutil.rmtree(origin)
    n = len(_documents_rows(root / "old" / "state" / "manifest.sqlite"))
    out = carry.carry(root, "old", "bge", sister=True, copy=True, apply=True, log=quiet)
    assert "has no origin" in out["origin"]["origin"] and out["reset"]["marks"] == n


def test_a_relayered_sisters_index_marks_ride_the_same_walk(pair, tmp_path):
    """The relayered marks (RELAYERED_SQL) on the re-root's walk: counted,
    written, and nothing left to write on a second walk."""
    import shutil
    root, old, _new = pair
    _vectors(root, old)
    _old_origin(root, tmp_path)
    src = root / "old" / "state" / "manifest.sqlite"
    con = sqlite3.connect(src)
    con.execute("UPDATE documents SET embed_done=1, embed_version=7, fts_done=1, fts_version=3, "
                "entity_version=2, chunks=5, tokens=900")
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    con.close()
    (root / "bge" / "state").mkdir(parents=True, exist_ok=True)
    shutil.copy(src, root / "bge" / "state" / "manifest.sqlite")
    also = carry.sister_walk(relayered=True)
    out = carry.share_origin(root, "old", "bge", also=also)
    assert out["also"] == {"marks": n, "unindexed": n} and out["paths"]["documents.path"] == n
    rows = _documents_rows(root / "bge" / "state" / "manifest.sqlite")
    assert {(r["embed_done"], r["embed_version"], r["fts_done"], r["fts_version"], r["entity_version"],
             r["chunks"], r["tokens"]) for r in rows} == {(0, 0, 0, 0, 0, 0, 0)}
    assert all(r["path"].startswith(f"{root}/bge/origin/") for r in rows)
    again = carry.share_origin(root, "old", "bge", also=also)
    assert again["also"] == {"marks": 0, "unindexed": 0}


# ---- held figures no snapshot lists (München, 2026-12-17: louvre) -------------------
# The Louvre's figures are origin-only: built and held beside each shard, never listed in a
# snapshot. The seed copied the snapshot's parts alone, and the re-created louvre held no
# figures/ — 36,635 FileNotFoundError in its figures embed, the 5.4 GB gone with the forget.

def test_a_held_figures_container_no_snapshot_lists_is_carried_byte_for_byte(pair):
    from app.hold import shard as shard_mod
    root, _old, _new = pair
    src = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    assert not src.figures
    first = src.shards[0]
    path = shard_mod.figures_path(first.slice, first.n)
    held = root / "old" / "shard" / path
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_bytes(b"plates held on this node, published by no snapshot" * 1000)
    assert seed.unlisted_figures(root / "old" / "shard", src) == [(path, held.stat().st_size)]
    out, _snap = _seeded(root)
    got = root / "new" / "shard" / path
    assert got.read_bytes() == held.read_bytes() and os.path.samefile(got, held) and got.is_symlink(), \
        "held once (app/hold/part_store.py)"
    assert out["parts"]["copied"] == len(seed.parts_of(src)) + 1
    again = seed.seed_shards(root, "new", "old", log=quiet)        # a rerun finds it in place
    assert again["parts"]["copied"] == 0


def test_no_held_container_carries_nothing_more(pair):
    root, _old, _new = pair
    src = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    assert seed.unlisted_figures(root / "old" / "shard", src) == []
    out, _snap = _seeded(root)
    assert out["parts"]["copied"] == len(seed.parts_of(src))
    assert not (root / "new" / "shard" / "figures").exists()


def test_a_holder_also_takes_the_held_containers_its_snapshot_does_not_list(pair, monkeypatch, capsys):
    """eurlex5-nemo-1024, 2026-12-17: seeded from EUR-Lex5 before eb6fd088,
    it held none of EUR-Lex5's 12,600 containers (A 12,600, B 0). A second
    `--shards-from` takes the HOLDER's path — its snapshot names the same
    parts as EUR-Lex5's, neither listing a container — which copied listed
    parts only: the remedy would have printed the old hash and carried
    nothing. The holder now carries the held containers too; a source that
    holds none gives none (Perugia's gutenberg)."""
    from app.surfaces import louise
    from app.hold import shard as shard_mod
    root, _old, _new = pair
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", PLATFORM)
    _out, snap = _seeded(root)                          # seeded before any container was held
    assert not snap.figures and not (root / "new" / "shard" / "figures").exists()
    first = snap.shards[0]
    path = shard_mod.figures_path(first.slice, first.n)
    held = root / "old" / "shard" / path
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_bytes(b"plates the source holds and its snapshot does not list" * 1000)
    assert seed.holds_the_snapshot(root, "new", seed.latest_snapshot(root, "old", snap.snapshot_id))
    assert louise.main(["hold", "snapshot", "create", "new", "--root", str(root),
                        "--shards-from", f"old:{snap.snapshot_id}"]) == 0
    err = capsys.readouterr().err
    assert "holds 2026-08 already" in err and "1 held figures container(s)" in err, err
    got = root / "new" / "shard" / path
    assert got.read_bytes() == held.read_bytes() and os.path.samefile(got, held) and got.is_symlink(), \
        "held once (app/hold/part_store.py)"
    assert louise.main(["hold", "snapshot", "create", "new", "--root", str(root),
                        "--shards-from", f"old:{snap.snapshot_id}"]) == 0
    assert "held figures container" in capsys.readouterr().err, "a rerun finds it in place, and says so"


def test_the_successor_of_a_reader_reads_the_sister_index_it_read(pair, monkeypatch):
    """gutenberg-nemo, 2026-12-17: remade through gutenberg-nemo.next, the
    carry copied its own `index/` (a catalogue, no language group) and not
    its placement — its text leg read an empty index while its marks said
    "indexed". The successor of a reader reads what it read, where the
    identities agree; where they do not, it holds a copy of the groups."""
    from app.hold import text_index
    root, old, _new = pair
    _seeded(root)
    _vectors(root, old)
    # `w` writes the shared index; `old` reads it (its own index: a catalogue)
    (root / "w" / "state").mkdir(parents=True)
    shutil.copy2(root / "old" / "state" / "manifest.sqlite", root / "w" / "state" / "manifest.sqlite")
    group = root / "w" / "index" / "en"
    group.mkdir(parents=True)
    (group / "seg.store").write_bytes(b"the words")
    (group / "meta.json").write_text("{}")
    (root / "old" / "index" / "_catalog").mkdir(parents=True, exist_ok=True)
    (root / "old" / "index" / "_catalog" / "c.store").write_bytes(b"cat")
    text_index.write_placement(root, "old", "w/index", "id1", writer="w")
    text_index.invalidate()
    monkeypatch.setattr(carry, "_identities", lambda r, a, b: ("id1", "id1"))
    out = carry.carry(root, "old", "new", copy=True, apply=True, log=quiet)
    assert "reads w/index" in out["done"]["index"]
    assert text_index.placement(root, "new") == {"dir": "w/index", "identity": "id1", "writer": "w"}
    assert not (root / "new" / "index" / "en").exists(), "read where it lies, never copied"
    assert (root / "new" / "index" / "_catalog" / "c.store").read_bytes() == b"cat"
    assert text_index.base(root / "new" / "index") == root / "w" / "index"


def test_the_successor_of_a_reader_whose_identity_differs_holds_a_copy_of_the_groups(pair, monkeypatch):
    from app.hold import text_index
    root, old, _new = pair
    _seeded(root)
    _vectors(root, old)
    group = root / "w" / "index" / "en"
    group.mkdir(parents=True)
    (group / "seg.store").write_bytes(b"the words")
    (group / "meta.json").write_text("{}")
    (root / "old" / "index" / "_catalog").mkdir(parents=True, exist_ok=True)
    text_index.write_placement(root, "old", "w/index", "id1", writer="w")
    text_index.invalidate()
    monkeypatch.setattr(carry, "_identities", lambda r, a, b: ("id1", "id2"))
    carry.carry(root, "old", "new", copy=True, apply=True, log=quiet)
    assert text_index.placement(root, "new") is None
    assert (root / "new" / "index" / "en" / "seg.store").read_bytes() == b"the words", \
        "never an index without its groups under marks that say indexed"
    assert os.stat(group / "seg.store").st_ino != os.stat(root / "new" / "index" / "en" / "seg.store").st_ino
