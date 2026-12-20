"""The share tree names the SHARD's files by symbolic link, never by hard
link (operator, 2026-11-27, app/format/file_copy.py): the seed reads each file
where it lies, and removing the tree removes only the links."""
from __future__ import annotations

import shutil

import pytest

from app.hold import shard as shard_mod
from app.share import seeder
from app.share.members import Member


def _shard(tmp_path):
    shard = tmp_path / "shard"
    (shard / "records").mkdir(parents=True)
    f = shard / "records" / "part-0001.jsonl"
    f.write_bytes(b"x" * 70_000)
    return shard, f


def test_a_placed_file_is_a_symbolic_link_to_the_shard_s_own(tmp_path):
    shard, f = _shard(tmp_path)
    share = tmp_path / "state" / "share"
    member_dir = seeder._place(share, "snap1", "records-0001", "records/part-0001.jsonl", f)
    placed = member_dir / "records" / "part-0001.jsonl"
    assert placed.is_symlink() and placed.resolve() == f.resolve()
    assert f.stat().st_nlink == 1, "the SHARD's file has one name: no hard link was made"
    assert placed.read_bytes() == f.read_bytes()
    # placed again (a twin's publish): the link replaced, the file untouched
    seeder._place(share, "snap1", "records-0001", "records/part-0001.jsonl", f)
    assert placed.is_symlink() and f.stat().st_nlink == 1
    # the tree removed: the SHARD keeps its file
    shutil.rmtree(share)
    assert f.read_bytes() == b"x" * 70_000


def test_libtorrent_hashes_the_file_through_the_link(tmp_path):
    """The torrent a seed serves is the snapshot's: the infohash computed
    over the linked path is the one the member's (path, length, root) give."""
    pytest.importorskip("libtorrent")
    shard, f = _shard(tmp_path)
    rel = "records/part-0001.jsonl"
    member = Member("records-0001", (shard_mod.MemberFile(rel, shard_mod.pieces_root_of(f),
                                                          f.stat().st_size),))
    (t,) = member.torrents()
    member_dir = seeder._place(tmp_path / "share", "snap1", member.name, rel, f)
    out = seeder.build_torrent(member_dir, t, tmp_path / "torrents")
    assert out is not None and out.is_file(), "the linked file hashes to the snapshot's infohash"


def test_a_share_tree_of_a_seeded_sister_survives_her_sister_s_forget(tmp_path, isolated_config, corpus_dir):
    """Finding 3 of the read of 534b9d48, checked again with copies (choice
    B), and with the part held once (choice A, 2026-12-20): `_place` links
    to the file it is given, resolved — the stored part, not her sister's
    path — so her share tree reads on after her sister is forgotten."""
    from app.hold import collection as col, forget as forget_mod, seed, snapshot as sn
    from tests.hold.test_carry import _create, _old, quiet
    from app.hold import records as rec
    root, _o = _old(tmp_path, corpus_dir)
    _create(root, "new")
    rec.write_validation(root, "new")
    for n in ("old", "new"):
        (root / f"{n}.toml").write_text('codex = "sha256:00"\n', encoding="utf-8")
    out = seed.seed_shards(root, "new", "old", log=quiet)
    snap = sn.create(root, "new", snapshot_id=out["snapshot_id"], log=quiet)
    mine = col.shard_dir_of(root, "new")
    rel = snap.shards[0].path
    # held once since 2026-12-20 (B1, choice A; app/hold/part_store.py): her
    # own link to the stored part, which her sister's forget leaves in place
    from app.hold import part_store
    assert part_store.stored_target(mine / rel) is not None and (mine / rel).stat().st_nlink == 1
    member_dir = seeder._place(root / "new" / "state" / "share", snap.snapshot_id, "records-x", rel, mine / rel)
    placed = member_dir / rel
    data = placed.read_bytes()
    forget_mod.forget(root, "old")
    assert not (root / "old").exists() and placed.read_bytes() == data
    assert placed.resolve() == (mine / rel).resolve()


def test_a_sliced_member_is_the_snapshots_torrent_and_libtorrent_finds_and_verifies_it(tmp_path):
    """München, 2026-12-02: wikidata's 4,009 sliced members were refused,
    bytes matching. A member named "records-family=astronomy/range=0" holds a
    "/", which no torrent libtorrent builds can carry, so its own torrent's
    infohash was never the snapshot's. Now the torrent written IS the
    snapshot's info dict, and the file is linked where libtorrent looks."""
    import time
    lt = pytest.importorskip("libtorrent")
    from app.share import members as mem
    rel = "records/family=astronomy/range=0/00001.jsonl.zst"
    f = tmp_path / "SHARD" / rel
    f.parent.mkdir(parents=True)
    f.write_bytes(bytes(range(256)) * 900)                  # several pieces: the piece layers matter
    name = "records-family=astronomy/range=0"
    member = Member(name, (shard_mod.MemberFile(rel, shard_mod.pieces_root_of(f), f.stat().st_size),))
    (t,) = member.torrents()
    assert t.infohash == mem.infohash(mem.info_dict(name, rel, t.length, t.root))
    share = tmp_path / "share"
    member_dir = seeder._place(share, "snap1", name, rel, f)
    out = seeder.build_torrent(member_dir, t, tmp_path / "torrents")
    assert out is not None, "the snapshot's infohash, though the name holds a '/'"
    ti = lt.torrent_info(str(out))
    assert str(ti.info_hashes().v2) == t.infohash[7:]
    root = seeder.seed_root(share, "snap1", name, rel, out, f)
    # what libtorrent reads, served from the root's parent: every byte checked
    ses = lt.session({"listen_interfaces": "127.0.0.1:0", "enable_dht": False, "enable_lsd": False,
                      "enable_upnp": False, "enable_natpmp": False})
    params = lt.add_torrent_params()
    params.ti = ti
    params.save_path = str(root.parent)
    h = ses.add_torrent(params)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not h.status().is_seeding:
        time.sleep(0.05)
    assert h.status().is_seeding and h.status().progress == 1.0, "libtorrent found the file and every piece checks"
    # a changed byte: refused
    data = bytearray(f.read_bytes())
    data[1000] ^= 1
    f.write_bytes(bytes(data))
    assert seeder.build_torrent(member_dir, t, tmp_path / "torrents2") is None
