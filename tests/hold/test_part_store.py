"""B1: SHARD parts and figures containers held ONCE per filesystem (operator,
2026-12-20, choice A; app/hold/part_store.py, docs/notes/sisters-share-the-
work.md). A store named by each part's pieces root; each tree names it by a
symbolic link, never a hard link; a forget removes its links only; a stored
part no tree names is reported with its size and deleted only on a yes.
And W5: the record caches keyed on the part's physical file, so two
sisters linking one stored part read it once."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.hold import part_store as ps, shard as shard_mod
from app.pack import records as pack_records

REC = "records/lang=en/00001.jsonl.zst"
FIG = "figures/lang=en/00001.fig.zst"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv("SHARDS_ROOT", raising=False)
    r = tmp_path / "collections"
    r.mkdir()
    return r


def _put(root: Path, name: str, rel: str, data: bytes) -> Path:
    p = root / name / "shard" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _tree(root: Path, name: str) -> Path:
    return root / name / "shard"


def test_a_part_stored_is_renamed_into_the_store_and_named_by_a_relative_link(root):
    p = _put(root, "a", REC, b"x" * 40_000)
    want = shard_mod.pieces_root_of(p)
    ino = os.stat(p).st_ino
    stored = ps.store(p, _tree(root, "a"), want)
    assert stored == root / ".parts" / f"{want.split(':')[1]}.jsonl.zst"
    assert os.stat(stored).st_ino == ino, "renamed on its filesystem: no byte copied"
    assert p.is_symlink() and not os.path.isabs(os.readlink(p)), "a relative symbolic link"
    assert os.stat(p).st_nlink == 1, "never a hard link"
    # everything that reads a part reads it through the link
    assert p.is_file() and p.read_bytes() == b"x" * 40_000
    assert shard_mod.file_root(p) == (want, 40_000)
    assert shard_mod.member_files(_tree(root, "a"), [REC])[0].root == want
    assert ps.store(p, _tree(root, "a"), want) == stored, "a second store changes nothing"


def test_a_part_whose_bytes_are_not_the_root_is_never_stored(root):
    p = _put(root, "a", REC, b"real bytes")
    with pytest.raises(ps.StoreError, match="its pieces root is"):
        ps.store(p, _tree(root, "a"), shard_mod.pieces_root(b"other bytes"))
    assert not p.is_symlink() and p.read_bytes() == b"real bytes"
    assert not any((root / ".parts").glob("*.zst"))


def test_two_trees_one_stored_part_a_re_issue_and_a_forget_touch_their_own_links_only(root):
    a = _put(root, "a", FIG, b"plates" * 5000)
    r = shard_mod.pieces_root_of(a)
    stored = ps.store(a, _tree(root, "a"), r)
    b = _tree(root, "b") / FIG
    ps.link(b, stored)
    assert ps.shares_store(_tree(root, "a"), _tree(root, "b"))
    assert ps.stored_target(a) == ps.stored_target(b) == stored
    # her re-issue REPLACES her path: the sister's bytes stay what they were
    staged = root / "staging.fig.zst"
    staged.write_bytes(b"new plates")
    shard_mod.promote(staged, b)
    assert not b.is_symlink() and b.read_bytes() == b"new plates"
    assert a.read_bytes() == stored.read_bytes() == b"plates" * 5000
    assert ps.unreferenced(root) == []
    # a's forget: its tree goes as rmtree removes it, links and all
    import shutil
    shutil.rmtree(root / "a")
    assert stored.is_file(), "a forget removes its links, never the stored part"
    left = ps.unreferenced(root)
    assert left == [{"path": str(stored), "root": r, "bytes": 30_000}]
    said = ps.delete_unreferenced(root)
    assert said["yes"] is False and said["bytes"] == 30_000 and stored.is_file(), "nothing without a yes"
    done = ps.delete_unreferenced(root, yes=True)
    assert done["bytes"] == 30_000 and not stored.exists()


def test_the_forget_dry_run_says_what_its_links_alone_keep(root):
    a = _put(root, "a", REC, b"r" * 100)
    stored = ps.store(a, _tree(root, "a"))
    assert ps.unreferenced(root, excluding=[_tree(root, "a")]) == [
        {"path": str(stored), "root": ps.root_of_stored(stored), "bytes": 100}]
    from app.hold import forget
    left = forget._parts_left(root, excluding=[_tree(root, "a")])
    assert left["parts"] == 1 and left["bytes"] == 100 and "operator" in left["says"]
    assert forget._parts_left(root) is None


def test_a_store_cut_short_is_finished_by_heal(root, monkeypatch):
    p = _put(root, "a", REC, b"z" * 1000)
    r = shard_mod.pieces_root_of(p)
    real = os.replace

    def stop(src, dst, *a, **k):
        if str(src).endswith(ps.HIDDEN):
            raise KeyboardInterrupt                       # a stop between the rename and the link
        return real(src, dst, *a, **k)
    monkeypatch.setattr(ps.os, "replace", stop)
    with pytest.raises(KeyboardInterrupt):
        ps.store(p, _tree(root, "a"), r)
    monkeypatch.setattr(ps.os, "replace", real)
    assert not p.exists() and (root / ".parts" / f"{r.split(':')[1]}.jsonl.zst").is_file()
    assert ps.heal(p) == "linked"
    assert p.is_symlink() and p.read_bytes() == b"z" * 1000
    assert ps.heal(p) is None


def test_a_fetched_part_the_store_holds_is_linked_not_kept_twice(root):
    a = _put(root, "a", REC, b"q" * 3000)
    r = shard_mod.pieces_root_of(a)
    stored = ps.store(a, _tree(root, "a"), r)
    _tree(root, "b").mkdir(parents=True)
    staged = root / "b" / "staged.jsonl.zst"
    staged.write_bytes(b"q" * 3000)
    target = _tree(root, "b") / REC
    target.parent.mkdir(parents=True)
    shard_mod.promote(staged, target, shard_dir=_tree(root, "b"), new_root=r, root_verified=True)
    assert ps.stored_target(target) == stored and not staged.exists()
    # a root the caller did not compute from these bytes is never trusted:
    # the part is hashed in place, then stored under what it IS
    staged.write_bytes(b"other")
    other = _tree(root, "b") / "records/lang=en/00002.jsonl.zst"
    shard_mod.promote(staged, other, shard_dir=_tree(root, "b"), new_root=shard_mod.pieces_root(b"claimed"))
    assert ps.root_of_stored(ps.stored_target(other)) == shard_mod.pieces_root(b"other")
    assert other.read_bytes() == b"other"


def test_migrate_holds_identical_parts_once_and_never_by_name_or_size_alone(root):
    same = b"s" * 50_000
    for n in ("a", "b"):
        _put(root, n, REC, same)
        _put(root, n, FIG, same[:-1] + n.encode())       # same name, same size, other bytes
        _put(root, n, "records/lang=en/00002.jsonl.zst", n.encode() * (7 if n == "a" else 9))
    dry = ps.migrate(root, ["a", "b"], dry_run=True, every_part=False, log=lambda *_: None)
    assert dry["dry_run"] and dry["freed"] == 100_000, "at most: a same size is not proof"
    assert dry["collections"]["b"] == {"parts": 2, "bytes": 100_000}
    assert not any(_tree(root, n).joinpath(REC).is_symlink() for n in "ab"), "the dry run moves nothing"
    out = ps.migrate(root, ["a", "b"], dry_run=False, every_part=False, log=lambda *_: None)
    assert out["freed"] == 50_000 and out["stored"] == 1 and out["linked"] == 1
    assert out["collections"] == {"a": {"parts": 0, "bytes": 0}, "b": {"parts": 1, "bytes": 50_000}}
    ra, rb = (_tree(root, n) / REC for n in "ab")
    assert ps.stored_target(ra) == ps.stored_target(rb) and ra.read_bytes() == rb.read_bytes() == same
    for n in "ab":
        f = _tree(root, n) / FIG
        assert not f.is_symlink() and f.read_bytes() == same[:-1] + n.encode(), "other bytes: kept apart"
    journal = (root / ".parts" / ps.JOURNAL).read_text().splitlines()
    assert len(journal) == 4 and '"op": "done"' in journal[-1]
    again = ps.migrate(root, ["a", "b"], dry_run=False, every_part=False, log=lambda *_: None)
    assert again["freed"] == 0 and again["stored"] == again["linked"] == 0, "resumable: nothing twice"


def test_migrate_stores_every_part_so_every_part_is_named_by_its_content(root):
    _put(root, "a", REC, b"shared" * 100)
    _put(root, "b", REC, b"shared" * 100)
    alone = _put(root, "a", FIG, b"only a holds this")
    dry = ps.migrate(root, ["a", "b"], dry_run=True, log=lambda *_: None)
    assert dry["to_store"] == {"parts": 1, "bytes": len(b"only a holds this")} and dry["freed"] == 600
    out = ps.migrate(root, ["a", "b"], dry_run=False, log=lambda *_: None)
    assert out["stored"] == 2 and out["linked"] == 1 and out["freed"] == 600
    assert ps.stored_target(alone) is not None and alone.read_bytes() == b"only a holds this"
    assert pack_records.content_key(alone)[0] == "root"


def test_migrate_stores_each_size_group_as_it_is_hashed_and_says_how_far_it_is(root, monkeypatch):
    """The node, 2026-12-21: ~1 TB hashed with no line and nothing stored until
    the end, so a stop would have hashed it all again. Each (size, suffix)
    group is stored once its own members are hashed; a stop part-way keeps
    what was stored, and the run after it hashes only what is still plain."""
    from app.engines import parallel
    monkeypatch.setattr(parallel, "processes", lambda: 1)       # the pool's order is the groups' order
    for n in ("a", "b"):
        for k in range(1, 5):
            _put(root, n, f"records/lang=en/0000{k}.jsonl.zst", bytes([k]) * (1000 * k))
    real = shard_mod.pieces_root_of
    seen: list[Path] = []

    def cut(p):
        seen.append(Path(p))
        if Path(p).name == "00003.jsonl.zst" and Path(p).parts[-5] == "b":
            raise OSError("the stop")
        return real(p)
    monkeypatch.setattr(shard_mod, "pieces_root_of", cut)
    lines: list[str] = []
    with pytest.raises(OSError):
        ps.migrate(root, ["a", "b"], dry_run=False, log=lines.append)
    stored = {k for k in range(1, 5) if ps.stored_target(_tree(root, "a") / f"records/lang=en/0000{k}.jsonl.zst")}
    assert stored == {1, 2, 4}, "every group hashed is stored; the one cut short stays plain"
    assert any("hashed" in m and "%" in m and "MiB/s" in m for m in lines), "the pass says how far it is"
    seen.clear()
    monkeypatch.setattr(shard_mod, "pieces_root_of", real)
    hashed: list[Path] = []
    monkeypatch.setattr(shard_mod, "pieces_root_of", lambda p: (hashed.append(Path(p)), real(p))[1])
    lines.clear()
    out = ps.migrate(root, ["a", "b"], dry_run=False, log=lines.append)
    assert not {p.name for p in hashed} & {f"0000{k}.jsonl.zst" for k in stored}, "a stored part is not hashed again"
    for k in range(1, 5):
        ra, rb = (_tree(root, n) / f"records/lang=en/0000{k}.jsonl.zst" for n in "ab")
        assert ps.stored_target(ra) == ps.stored_target(rb) is not None and ra.read_bytes() == bytes([k]) * (1000 * k)
    assert out["freed"] == sum(1000 * k for k in range(1, 5) if k not in stored)
    assert lines[-2].startswith("[part store]") and "(100 %)" in lines[-2]


def test_a_tree_on_another_filesystem_is_left_apart(root, monkeypatch):
    _put(root, "a", REC, b"1" * 10)
    _put(root, "b", REC, b"1" * 10)
    monkeypatch.setattr(ps, "reachable", lambda t: Path(t).parent.name != "b")
    out = ps.migrate(root, ["a", "b"], dry_run=True, log=lambda *_: None)
    assert out["apart"] == ["b"] and out["freed"] == 0
    assert not ps.shares_store(_tree(root, "a"), _tree(root, "b"))


def test_the_store_is_beside_every_tree_under_shards_root(tmp_path, monkeypatch):
    shards = tmp_path / "shards"
    (shards / "wikipedia").mkdir(parents=True)
    coll = tmp_path / "collections" / "wikipedia"
    coll.mkdir(parents=True)
    (coll / "shard").symlink_to(shards / "wikipedia", target_is_directory=True)
    monkeypatch.setenv("SHARDS_ROOT", str(shards))
    assert ps.store_of(coll / "shard") == shards.resolve() / ".parts"
    assert shards / "wikipedia" in ps.trees(tmp_path / "collections") or \
        coll / "shard" in ps.trees(tmp_path / "collections")


def test_seeding_a_sister_links_her_parts_and_copies_nothing(tmp_path, monkeypatch):
    """`seed._copy` with the two trees: the source's part renamed into the
    store after its bytes hashed to the snapshot's root, hers a link."""
    from app.hold import seed
    monkeypatch.delenv("SHARDS_ROOT", raising=False)
    root = tmp_path / "collections"
    src = _put(root, "old", REC, b"p" * 20_000)
    r = shard_mod.pieces_root_of(src)
    dst = _tree(root, "new") / REC
    _tree(root, "new").mkdir(parents=True)
    trees = (_tree(root, "old"), _tree(root, "new"))
    assert seed._copy(src, dst, r, trees=trees) == "copied"
    assert ps.stored_target(src) == ps.stored_target(dst) is not None
    assert seed._copy(src, dst, r, trees=trees) == "present"
    from app.hold.codex import CodexError
    other = _put(root, "old", "records/lang=en/00002.jsonl.zst", b"not it")
    with pytest.raises(CodexError, match="no longer holds that snapshot's part"):
        seed._copy(other, _tree(root, "new") / "records/lang=en/00002.jsonl.zst", r, trees=trees)
    assert not other.is_symlink(), "a refused part is not stored"


# ---- W5: one cache entry for a part two sisters link -----------------------------------

SECTIONS = {"g:1": [["Chapter 1", "Call me Ishmael."]], "g:2": [["", "It was the best of times."]]}


def _records(root: Path) -> tuple[Path, Path]:
    part = _tree(root, "a") / REC
    part.parent.mkdir(parents=True)
    pack_records.write_shard(part, [
        {"uid": uid, "native_id": int(uid[2:]), "lang": "en", "title": uid, "sections": secs,
         "origin_hash": f"o{uid[2:]}", "content_hash": f"c{uid[2:]}"} for uid, secs in SECTIONS.items()])
    stored = ps.store(part, _tree(root, "a"))
    ps.link(_tree(root, "b") / REC, stored)
    return part, _tree(root, "b") / REC


def test_two_sisters_linking_one_part_read_its_index_and_frame_once(root, monkeypatch):
    a, b = _records(root)
    pack_records.reset_caches()
    reads = {"index": 0, "frame": 0}
    real_index, real_frame = pack_records.read_index, pack_records.read_frame
    monkeypatch.setattr(pack_records, "read_index",
                        lambda p: reads.__setitem__("index", reads["index"] + 1) or real_index(p))
    monkeypatch.setattr(pack_records, "read_frame",
                        lambda p, i, k: reads.__setitem__("frame", reads["frame"] + 1) or real_frame(p, i, k))
    assert pack_records.read_record(a, "g:1")["sections"] == SECTIONS["g:1"]
    assert pack_records.read_record(b, "g:2")["sections"] == SECTIONS["g:2"]
    assert pack_records.cached_index(b).uids.keys() == {"g:1", "g:2"}
    assert reads == {"index": 1, "frame": 1}
    pack_records.reset_caches()


def test_two_sisters_linking_one_part_build_one_part_cache_file(root, monkeypatch, tmp_path):
    from app.ask.part_cache import PartCache
    from app.store import config
    _records(root)
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "fast")
    cache = PartCache("edition-facts", 99)
    entry = SimpleNamespace(slice="lang=en", n=1, root=shard_mod.pieces_root_of(_tree(root, "a") / REC),
                            path=REC)
    made = []

    def make(records):
        made.append(1)
        return {r["uid"]: r["title"] for r in records}
    ta, tb = _tree(root, "a"), _tree(root, "b")
    assert cache.store(ta) == cache.store(tb), "one directory for the sisters of one store"
    assert cache.build(ta, cache.store(ta), entry, make) is not None
    assert cache.build(tb, cache.store(tb), entry, make) is not None
    assert made == [1], "one build for the part both name"
    assert cache.get(tb, cache.store(tb), entry, make) == {"g:1": "g:1", "g:2": "g:2"}


def test_a_part_cache_built_before_it_was_shared_is_carried_not_rebuilt(root, monkeypatch, tmp_path):
    from app.ask.part_cache import PartCache
    from app.store import config, derived
    _records(root)
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "fast")
    cache = PartCache("edition-facts", 99)
    entry = SimpleNamespace(slice="lang=en", n=1, root="sha256:" + "ab" * 32, path=REC)
    own = derived.place("edition-facts", _tree(root, "a"))
    own.mkdir(parents=True)
    (own / cache.file(own, entry).name).write_text('{"g:1": "kept"}')
    assert cache.get(_tree(root, "a"), cache.store(_tree(root, "a")), entry, lambda r: {}) == {"g:1": "kept"}
    assert cache.file(cache.store(_tree(root, "a")), entry).is_file()


def test_a_sampled_record_a_sister_verified_is_not_parsed_again(tmp_path, monkeypatch):
    """The one-in-SAMPLE_EVERY re-parse: one record of the same uid, origin,
    content and parser gives one answer, so the second sister takes it."""
    from app.hold import record_source as rs
    monkeypatch.setattr(rs, "SAMPLE_EVERY", 1)
    rs._verified.clear()
    rec = {"uid": "g:1", "origin_hash": "o1", "content_hash": "c1",
           "sections": [["Chapter 1", "Call me Ishmael."]]}
    codex = SimpleNamespace(parser=SimpleNamespace(id="gutenberg", version=3), cleaning_version=2,
                            plugin="gutenberg")
    sisters = [SimpleNamespace(name=n, codex=codex, manifest_path=tmp_path / n / "m.db") for n in ("g", "g-nemo")]
    for s in sisters:
        (tmp_path / s.name).mkdir()
    monkeypatch.setattr(rs, "record_for", lambda c, row: rec)
    parsed = []
    for s in sisters:
        got = rs.sections_and_source(s, {"uid": "g:1"},
                                     lambda: parsed.append(1) or ([("Chapter 1", "Call me Ishmael.")], None))
        assert got == ([("Chapter 1", "Call me Ishmael.")], "c1")
    assert parsed == [1], "parsed once for both sisters"
    other = SimpleNamespace(parser=SimpleNamespace(id="gutenberg", version=4), cleaning_version=2, plugin="gutenberg")
    rs.sections_and_source(SimpleNamespace(name="x", codex=other, manifest_path=tmp_path / "g" / "m.db"),
                           {"uid": "g:1"}, lambda: parsed.append(1) or ([("Chapter 1", "Call me Ishmael.")], None))
    assert parsed == [1, 1], "another parser is parsed"


def test_a_part_replaced_at_its_path_is_read_afresh_without_a_reset(tmp_path):
    """The content-identity rule's case (found by W6): frames are keyed on
    the very file they were read from, so a part re-issued at the same path
    in one process is never served the frames of the file it replaced."""
    part = tmp_path / "records" / "lang=en" / "00001.jsonl.zst"
    part.parent.mkdir(parents=True)

    def write(text: str) -> None:
        staged = tmp_path / f"staged-{text}.jsonl.zst"
        pack_records.write_shard(staged, [{"uid": "g:1", "native_id": 1, "lang": "en", "title": text,
                                           "sections": [["", text]], "origin_hash": "o1"}])
        os.replace(staged, part)                    # a re-issue: the path replaced whole
    write("first version")
    assert pack_records.read_record(part, "g:1")["title"] == "first version"
    write("second version, longer")
    assert pack_records.read_record(part, "g:1")["title"] == "second version, longer"
    assert pack_records.cached_frame(part, 0)[0].find(b"second version") > 0



def test_a_part_rewritten_in_place_same_size_same_mtime_same_inode_is_read_afresh(tmp_path):
    """The content-identity rule's worst case: the same file (same device and
    inode), the same size, its mtime set back (os.utime), and the same index
    bytes — only a frame's bytes differ. A plain part's frames are keyed on
    the digest of their own bytes, so the new text is read."""
    part = tmp_path / "records" / "lang=en" / "00001.jsonl.zst"
    part.parent.mkdir(parents=True)

    def build(ch: str) -> bytes:
        staged = tmp_path / f"staged-{ch}.jsonl.zst"
        pack_records.write_shard(staged, [{"uid": f"g:{i}", "native_id": i, "lang": "en", "title": ch * 40,
                                           "sections": [["", ch * 400]], "origin_hash": f"o{i}"}
                                          for i in range(3)])
        return staged.read_bytes()
    a, b = build("a"), build("b")
    assert len(a) == len(b) and a != b, "two parts of one size"
    part.write_bytes(a)
    st = os.stat(part)
    assert pack_records.read_record(part, "g:1")["title"] == "a" * 40
    with open(part, "r+b") as f:                         # the same inode, rewritten
        f.write(b)
    os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns))
    now = os.stat(part)
    assert (now.st_ino, now.st_size, now.st_mtime_ns) == (st.st_ino, st.st_size, st.st_mtime_ns)
    assert pack_records.read_record(part, "g:1")["title"] == "b" * 40
    assert pack_records.content_key(part)[0] == "file"


def test_a_part_cache_is_built_only_from_the_bytes_its_name_says(root, monkeypatch, tmp_path):
    """A part cache file is named by the snapshot's root; a part re-issued at
    the path since is another part, and no file is made from it."""
    from app.ask.part_cache import PartCache
    from app.store import config
    _records(root)
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "fast")
    cache = PartCache("edition-facts", 98)
    stale = SimpleNamespace(slice="lang=en", n=1, root="sha256:" + "cd" * 32, path=REC)
    assert cache.build(_tree(root, "a"), cache.store(_tree(root, "a")), stale, lambda r: {"x": 1}) is None
    assert not cache.file(cache.store(_tree(root, "a")), stale).exists()


def test_a_snapshot_file_that_is_not_a_part_stays_a_plain_file(root):
    """The full suite of e8815a64: a fetched SHARD's `validation.json` was
    promoted into the store and named by a link out of the collection's
    folder. The store holds parts and figures containers (`SUFFIXES`) only."""
    _tree(root, "b").mkdir(parents=True)
    staged = root / "b" / "staged.json"
    staged.write_bytes(b'{"ok": true}')
    target = _tree(root, "b") / "validation.json"
    shard_mod.promote(staged, target, shard_dir=_tree(root, "b"))
    assert target.is_file() and not target.is_symlink() and target.read_bytes() == b'{"ok": true}'
    assert not (root / ".parts").exists() or not any((root / ".parts").iterdir())
    assert ps.is_part_name(REC) and ps.is_part_name(FIG) and not ps.is_part_name("validation.json")
