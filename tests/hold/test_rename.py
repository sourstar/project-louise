"""`hold collection rename` (app/hold/rename.py; 07 §7.3; operator,
2026-10-13: the complete Normattiva, created as `normattiva-1861`, becomes
`normattiva`). A name is this peer's own: the directory, the shared folders,
the manifest's stored paths, the pause and the held file move; nothing is
recomputed; an origin folder another collection links stays."""
import os
import sqlite3

import pytest

from app.store import node_state
from app.hold import collection as col, rename as rn
from app.hold.codex import CodexError


@pytest.fixture
def node(tmp_path, codex, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("LOUISE_ROOT", str(data))
    monkeypatch.setenv("SHARDS_ROOT", str(tmp_path / "shards"))
    monkeypatch.setenv("ORIGINS_ROOT", str(tmp_path / "corpora"))
    cfg = tmp_path / "config"
    (cfg / "collections").mkdir(parents=True)
    monkeypatch.setenv("CONFIG_DIR", str(cfg))
    root = data / "collections"
    col.create(root, codex, name="old")
    (cfg / "collections" / "old.toml").write_text(f'codex = "{codex.collection_id}"\n', encoding="utf-8")
    state = root / "old" / "state"
    state.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(state / "manifest.sqlite")
    con.execute("CREATE TABLE documents (uid TEXT, path TEXT)")
    con.execute("CREATE TABLE fetch_files (rel_path TEXT, local_path TEXT)")
    origin = f"{root}/old/origin/akn/M/codici.zip"
    con.executemany("INSERT INTO documents VALUES (?, ?)",
                    [("a:1", origin + "::x.xml"), ("a:2", "/elsewhere/old/y.xml"),
                     # a locator naming two files, wikipedia's dump + page_props
                     ("a:3", f"{root}/old/origin/d.xml.bz2::1::9|{root}/old/origin/p.sql.gz::4::5"),
                     ("a:4", f"{root}/older/origin/z.xml")])
    con.execute("INSERT INTO fetch_files VALUES ('akn/M/codici.zip', ?)", (origin,))
    con.commit(); con.close()
    (tmp_path / "corpora" / "old" / "akn").mkdir(parents=True)
    return tmp_path, root, cfg, codex


def test_a_rename_moves_everything_that_carries_the_name(node):
    tmp, root, cfg, codex = node
    node_state.set_paused("old", True)
    out = rn.rename(root, "old", "new")
    assert not (root / "old").exists() and (root / "new" / "state" / "manifest.sqlite").is_file()
    assert (cfg / "collections" / "new.toml").is_file() and not (cfg / "collections" / "old.toml").exists()
    assert os.readlink(root / "new" / "shard") == str(tmp / "shards" / "new")
    assert (tmp / "shards" / "new" / "codex.json").is_file() and not (tmp / "shards" / "old").exists()
    assert os.readlink(root / "new" / "origin") == str(tmp / "corpora" / "new")
    assert (tmp / "corpora" / "new" / "akn").is_dir()
    con = sqlite3.connect(root / "new" / "state" / "manifest.sqlite")
    paths = dict(con.execute("SELECT uid, path FROM documents"))
    assert paths["a:1"] == f"{root}/new/origin/akn/M/codici.zip::x.xml"
    assert paths["a:2"] == "/elsewhere/old/y.xml", "only paths under the collection's own directory"
    assert paths["a:3"] == f"{root}/new/origin/d.xml.bz2::1::9|{root}/new/origin/p.sql.gz::4::5", \
        "every file a locator names, not only the first (wikipedia's page_props, 2026-10-30)"
    assert paths["a:4"] == f"{root}/older/origin/z.xml", "a sibling whose name starts with the old one"
    assert con.execute("SELECT local_path FROM fetch_files").fetchone()[0] == f"{root}/new/origin/akn/M/codici.zip"
    assert out["done"]["paths"] == {"documents.path": 2, "fetch_files.local_path": 1}
    assert node_state.paused_collections() >= {"new"} and "old" not in node_state.paused_collections()
    assert col.resolve(root, "new")[1].collection_id == codex.collection_id, "the same Codex"
    assert not (root / "new" / "state" / rn.MARKER).exists()


def test_a_rename_carries_the_freeze_as_it_carries_the_pause(node):
    """07 §7.3 `node freeze`: runtime state keyed on the name. A renamed
    frozen collection must not come back following its origin."""
    tmp, root, cfg, codex = node
    node_state.set_frozen("old", True, by="louise node freeze old")
    out = rn.rename(root, "old", "new")
    assert out["done"]["frozen"] is True
    assert "new" in node_state.frozen_collections() and "old" not in node_state.frozen_collections()
    assert node_state.frozen_since("new")["by"] == "rename old -> new"


def test_an_origin_another_collection_links_stays_where_it_is(node):
    tmp, root, cfg, codex = node
    (root / "sister").mkdir()
    (root / "sister" / "origin").symlink_to(tmp / "corpora" / "old", target_is_directory=True)
    out = rn.rename(root, "old", "new")
    assert out["origin_kept"] == {"folder": str(tmp / "corpora" / "old"), "also_linked_by": ["sister"]}
    assert os.readlink(root / "new" / "origin") == str(tmp / "corpora" / "old")
    assert (tmp / "corpora" / "old" / "akn").is_dir() and not (tmp / "corpora" / "new").exists()


def test_a_rename_from_under_a_collection_reading_its_corpus_through_it_is_refused(node):
    """A carry's or a re-creation's successor stores, in its own manifest,
    paths under its predecessor's directory (it reads the corpus through the
    predecessor's link). The rename rewrites the renamed collection's stored
    paths and nobody else's: the reader's would name nothing. Refused as the
    forget refuses, with the same repair; once the reader's paths are its
    own, the rename goes."""
    import dataclasses
    tmp, root, cfg, codex = node
    re = dataclasses.replace(codex, cleaning_version=codex.cleaning_version + 1)    # another id, the same plugin
    col.create(root, re, name="re")
    (cfg / "collections" / "re.toml").write_text(f'codex = "{re.collection_id}"\n', encoding="utf-8")
    state = root / "re" / "state"
    state.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(state / "manifest.sqlite")
    con.execute("CREATE TABLE documents (uid TEXT, path TEXT)")
    con.execute("INSERT INTO documents VALUES ('a:1', ?)", (f"{root}/old/origin/akn/M/codici.zip::x.xml",))
    con.commit()
    for dry in (True, False):
        with pytest.raises(CodexError, match=r"re still read their corpus through.*Nothing was changed.*"
                                             r"dev carry old re --share-origin --yes"):
            rn.rename(root, "old", "new", dry_run=dry)
    assert (root / "old").is_dir() and not (root / "new").exists()
    assert (cfg / "collections" / "old.toml").is_file() and not (root / "old" / "state" / rn.MARKER).exists()
    con.execute("UPDATE documents SET path=?", (f"{root}/re/origin/akn/M/codici.zip::x.xml",))
    con.commit(); con.close()
    rn.rename(root, "old", "new")
    assert (root / "new").is_dir() and not (root / "old").exists()


def test_a_taken_name_or_a_bad_one_moves_nothing(node):
    tmp, root, cfg, codex = node
    (cfg / "collections" / "taken.toml").write_text("x", encoding="utf-8")
    with pytest.raises(CodexError, match="taken"):
        rn.rename(root, "old", "taken")
    with pytest.raises(CodexError, match="not a collection name"):
        rn.rename(root, "old", "no spaces")
    assert (root / "old").is_dir() and (cfg / "collections" / "old.toml").is_file()
    dry = rn.rename(root, "old", "new", dry_run=True)
    assert dry["dry_run"] and (root / "old").is_dir() and not (root / "new").exists()


def test_a_destination_taken_anywhere_is_refused_before_anything_moves(node):
    """München, 2026-12-16: wikipedia-articles.next -> wikipedia-articles
    moved its SHARD folder, THEN found /corpora/wikipedia-articles (the old
    annotations' corpus, kept by their forget) and stopped half renamed.
    Every destination is checked before the first move, the dry run too."""
    tmp, root, cfg, codex = node
    kept = tmp / "corpora" / "new"
    kept.mkdir(parents=True)
    (kept / "claims.jsonl").write_text("{}\n", encoding="utf-8")
    shard_link = os.readlink(root / "old" / "shard")
    for dry in (True, False):
        with pytest.raises(CodexError, match=f"both {tmp / 'corpora' / 'old'} and {kept} exist.*"
                                             f"nothing was changed"):
            rn.rename(root, "old", "new", dry_run=dry)
    assert (tmp / "shards" / "old" / "codex.json").is_file() and not (tmp / "shards" / "new").exists(), \
        "the SHARD folder, the move made first, did not move"
    assert os.readlink(root / "old" / "shard") == shard_link
    assert (root / "old").is_dir() and not (root / "new").exists()
    assert not (root / "old" / "state" / rn.MARKER).exists(), "no plan written for a refused rename"
    assert (cfg / "collections" / "old.toml").is_file() and (kept / "claims.jsonl").is_file()
    os.rename(kept, tmp / "corpora" / "new.aside")          # what München did
    out = rn.rename(root, "old", "new")
    assert out["done"]["shard"] == "moved" and out["done"]["origin"] == "moved"


def test_every_clash_is_named_at_once(node):
    tmp, root, cfg, codex = node
    (tmp / "corpora" / "new").mkdir(parents=True)
    (tmp / "shards" / "new").mkdir(parents=True)
    with pytest.raises(CodexError) as e:
        rn.rename(root, "old", "new")
    assert str(tmp / "shards" / "new") in str(e.value) and str(tmp / "corpora" / "new") in str(e.value)
    assert (tmp / "shards" / "old" / "codex.json").is_file()


def test_an_interrupted_rename_is_finished_by_running_it_again(node, monkeypatch):
    tmp, root, cfg, codex = node
    real = rn._rewrite_paths

    def boom(*a, **k):
        raise OSError("power cut")
    monkeypatch.setattr(rn, "_rewrite_paths", boom)
    with pytest.raises(OSError):
        rn.rename(root, "old", "new")
    assert (root / "new" / "state" / rn.MARKER).is_file(), "the plan survives the directory's move"
    monkeypatch.setattr(rn, "_rewrite_paths", real)
    out = rn.rename(root, "old", "new")
    assert out["done"]["directory"] == "already" and (cfg / "collections" / "new.toml").is_file()
    con = sqlite3.connect(root / "new" / "state" / "manifest.sqlite")
    assert con.execute("SELECT path FROM documents WHERE uid='a:1'").fetchone()[0].startswith(f"{root}/new/")


def test_a_cache_keyed_on_a_moved_folder_follows_it(node, monkeypatch):
    """2026-10-27: a cache is keyed on its origin's resolved path, so the
    origin's move orphaned wikidata's pack (~60 GB, hours from the bz2). Every
    cache keyed on a folder under what moves goes to the new path's key."""
    from app.store import config, derived
    tmp, root, cfg, codex = node
    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    dump = tmp / "corpora" / "old" / "akn"
    pack = tmp / "cache" / "wikidata-pack" / derived.tag(dump)
    pack.mkdir(parents=True)
    (pack / "meta.json").write_text("{}", encoding="utf-8")
    other = tmp / "cache" / "wikidata-pack" / derived.tag(tmp / "corpora" / "elsewhere")
    other.mkdir()
    planned = rn.rename(root, "old", "new", dry_run=True)
    moved_to = tmp / "cache" / "wikidata-pack" / derived.tag(tmp / "corpora" / "new" / "akn")
    assert planned["caches"] == [[str(pack), str(moved_to)]] and pack.is_dir()
    out = rn.rename(root, "old", "new")
    assert (moved_to / "meta.json").is_file() and not pack.exists()
    assert other.is_dir(), "a cache of another origin stays"
    assert out["done"]["caches"] == {str(moved_to): "moved"}
    assert derived.place("wikidata-pack", tmp / "corpora" / "new" / "akn") == moved_to


def test_forget_takes_its_shard_folder_and_leaves_a_shared_origin(node):
    """With the shared roots, `forget` removed the directory and its links but
    left `<SHARDS_ROOT>/<name>` behind under the name; a collection renamed to
    that name then found it taken (2026-10-14: normattiva-1861 → normattiva
    after forgetting the parser-7 normattiva). Its SHARD folder goes; an
    origin folder another held collection links stays — the zips both read."""
    from app.hold import forget as forget_mod
    tmp, root, cfg, codex = node
    (root / "sister").mkdir()
    (root / "sister" / "origin").symlink_to(tmp / "corpora" / "old", target_is_directory=True)
    out = forget_mod.forget(root, "old")
    assert not (root / "old").exists() and not (tmp / "shards" / "old").exists()
    assert (tmp / "corpora" / "old" / "akn").is_dir(), "the shared origin stays"
    assert str(tmp / "shards" / "old") in out["removed"]
    alone = forget_mod.forget(root, "old")
    assert alone["gone"] is True


def test_forget_takes_its_own_origin_folder_when_nobody_else_links_it_only_with_its_flag(node):
    """A corpus is deleted only with --with-corpus (the operator, 2026-12-02);
    the SHARD folder, the collection's copy, goes either way."""
    from app.hold import forget as forget_mod
    tmp, root, cfg, codex = node
    forget_mod.forget(root, "old")
    assert (tmp / "corpora" / "old").exists() and not (tmp / "shards" / "old").exists()
    forget_mod.forget(root, "old", with_corpus=True)
    assert (tmp / "corpora" / "old").exists(), "the collection is gone already: its corpus is kept, for good"


def test_the_bundles_folder_under_bundles_root_follows_a_rename_and_a_forget(tmp_path, codex, monkeypatch):
    """07 §7.8, 2026-10-19: `<name>/state/bundles` -> `<BUNDLES_ROOT>/<name>`
    moves with the name as the SHARD folder does, and goes with `forget`."""
    from app.hold import forget as forget_mod
    data = tmp_path / "data"
    monkeypatch.setenv("LOUISE_ROOT", str(data))
    monkeypatch.setenv("SHARDS_ROOT", str(tmp_path / "shards"))
    monkeypatch.setenv("BUNDLES_ROOT", str(tmp_path / "bundles"))
    cfg = tmp_path / "config"
    (cfg / "collections").mkdir(parents=True)
    monkeypatch.setenv("CONFIG_DIR", str(cfg))
    root = data / "collections"
    col.create(root, codex, name="old")
    (cfg / "collections" / "old.toml").write_text(f'codex = "{codex.collection_id}"\n', encoding="utf-8")
    bundle = root / "old" / "state" / "bundles" / codex.space_segment / "lang=af" / "00001" / ("c" * 64)
    bundle.mkdir(parents=True)
    (bundle / "header.json").write_bytes(b"{}")
    assert (tmp_path / "bundles" / "old" / codex.space_segment).is_dir(), "written through the link"
    out = rn.rename(root, "old", "new")
    assert out["done"]["bundles"] == "moved"
    assert os.readlink(root / "new" / "state" / "bundles") == str(tmp_path / "bundles" / "new")
    assert (tmp_path / "bundles" / "new" / codex.space_segment / "lang=af" / "00001" / ("c" * 64) / "header.json").is_file()
    assert not (tmp_path / "bundles" / "old").exists()
    gone = forget_mod.forget(root, "new")
    assert str(tmp_path / "bundles" / "new") in gone["removed"] and not (tmp_path / "bundles" / "new").exists()


def test_a_rename_carries_the_fast_drives_caches_with_what_it_moves(node, monkeypatch):
    """A cache is keyed on its origin's resolved path (app/store/derived.py): a
    moved origin found none and rebuilt it from the dump — wikidata's pack,
    hours (München, 2026-10-27). The rename carries every cache keyed on a
    folder or file under what it moves."""
    from app.store import config, derived
    tmp, root, cfg, codex = node
    cache = tmp / "cache"
    monkeypatch.setattr(config, "CACHE_DIR", cache)
    dump = tmp / "corpora" / "old" / "latest-all.json.bz2"
    dump.write_bytes(b"dump")
    pack = derived.place("wikidata-pack", dump)
    pack.mkdir(parents=True)
    (pack / "labels.sqlite").write_bytes(b"labels")
    other = derived.place("wikidata-pack", tmp / "elsewhere.bz2")
    other.mkdir(parents=True)
    moved = derived.place("wikidata-pack", tmp / "corpora" / "new" / "latest-all.json.bz2")
    planned = rn.rename(root, "old", "new", dry_run=True)
    assert planned["caches"] == [[str(pack), str(moved)]], "the dump FILE is a key, not only folders"
    out = rn.rename(root, "old", "new")
    assert (moved / "labels.sqlite").read_bytes() == b"labels" and not pack.exists()
    assert other.is_dir(), "a cache of another origin stays"
    assert out["done"]["caches"] == {str(moved): "moved"}
    assert rn.rename(root, "new", "new2", dry_run=True)["caches"], "and the next rename finds it again"


def test_no_fast_drive_no_cache_work(node, monkeypatch):
    from app.store import config
    tmp, root, cfg, codex = node
    monkeypatch.setattr(config, "CACHE_DIR", None)
    assert rn.rename(root, "old", "new", dry_run=True)["caches"] == []


def test_a_forget_ends_the_pause_and_the_freeze_kept_by_its_name(node):
    """2026-11-28: the old EUR-Lex5's per-collection pause of 11-21, kept by
    name, held the new EUR-Lex5 made under the same name after the forget. A
    rename carries them; a forget ends them."""
    from app.hold import forget as forget_mod
    _tmp, root, _cfg, _codex = node
    node_state.set_paused("old", True, by="louise node pause old")
    node_state.set_frozen("old", True, by="louise node freeze old")
    out = forget_mod.forget(root, "old")
    assert out["released"] == ["pause", "freeze"]
    assert "old" not in node_state.paused_collections() and "old" not in node_state.frozen_collections()


def _owed_its_way_back(root, name: str) -> None:
    """What the worker's mover keeps by a collection's name, as it writes it
    (app/hold/shelf_mover.py): owed its way back online, and its last word."""
    from app.hold import shelf_mover
    bp = shelf_mover._back(root, name)
    bp.parent.mkdir(parents=True, exist_ok=True)
    bp.write_text('{"began": "2026-12-19T06:00:00Z", "state": "ready"}', encoding="utf-8")
    shelf_mover._say(root, name, "its vector table waits for room on the fast drive", lambda _line: None)
    shelf_mover._errors[name] = 1.0


def test_a_forget_ends_what_the_shelf_s_mover_keeps_by_its_name(node):
    """`state/shelf/<name>.back` says a collection is owed its way back
    online: while it stands the collection is kept — not searched, nothing
    fetched or processed for it (`collections.kept`). A forget left it and
    the mover's last word, and a collection made later under the name read
    "coming back online" and showed the old one's word until the mover's
    next beat; the old one's error held its move back for an hour."""
    from app.engines import collections
    from app.hold import shelf_mover
    from app.hold import forget as forget_mod
    _tmp, root, _cfg, codex = node
    _owed_its_way_back(root, "old")
    assert collections.coming_back("old") and shelf_mover.said(root, "old")
    out = forget_mod.forget(root, "old")
    col.create(root, codex, name="old")
    assert not collections.coming_back("old"), "the one made later under the name was never coming back"
    assert shelf_mover.said(root, "old") is None, "nor was anything said of it"
    assert "old" not in shelf_mover._errors and "old" not in shelf_mover._last
    assert not list((root.parent / "state" / "shelf").glob("old.*"))
    assert out["released"] == ["shelf"]


def test_a_forget_run_again_ends_what_a_cut_one_left_by_the_name(node):
    """A forget cut once the folder went finds nothing to remove on its
    rerun; the pause, the freeze and the mover's word kept by the name were
    still to end, and the rerun said "gone" and left them."""
    from app.engines import collections
    from app.hold import forget as forget_mod
    _tmp, root, cfg, _codex = node
    node_state.set_paused("old", True, by="louise node pause old")
    _owed_its_way_back(root, "old")
    import shutil
    shutil.rmtree(root / "old")                       # the cut: the folder and the file gone,
    (cfg / "collections" / "old.toml").unlink()       # the by-name rows not ended
    out = forget_mod.forget(root, "old")
    assert "old" not in node_state.paused_collections() and not collections.coming_back("old")
    assert out["gone"] is True and out["released"] == ["pause", "shelf"]
    assert forget_mod.forget(root, "old") == {"collection": "old", "gone": True, "removed": []}


def test_a_forget_of_the_name_a_cut_rename_moved_away_is_refused(node, monkeypatch):
    """A rename cut after its folder moved has the collection half under
    each name: the folder under the new one, its file (moved last), its
    pause and the mover's word under the old. A forget of the OLD name
    removed the file the rename had still to move — the rename run again
    moved none, and the folder under the new name was held by nothing — and
    ended the pause it had still to carry (measured 2026-12-19). It
    refuses, and the rename run again is whole."""
    from app.engines import collections
    from app.hold import forget as forget_mod

    class Cut(Exception):
        pass

    def cut(*_a, **_k):
        raise Cut()
    _tmp, root, cfg, _codex = node
    node_state.set_paused("old", True, by="louise node pause old")
    _owed_its_way_back(root, "old")
    with monkeypatch.context() as m:
        m.setattr(node_state, "set_paused", cut)        # cut where the pause would move
        with pytest.raises(Cut):
            rn.rename(root, "old", "new")
    assert (root / "new").is_dir() and not (root / "old").exists() and rn.moved_away(root, "old") == "new"
    assert (cfg / "collections" / "old.toml").is_file(), "the file is moved last"
    for dry in (True, False):
        with pytest.raises(CodexError, match="forget old: .*a rename to new is under way.*finish it"):
            forget_mod.forget(root, "old", dry_run=dry)
    assert (cfg / "collections" / "old.toml").is_file() and "old" in node_state.paused_collections()
    rn.rename(root, "old", "new")
    assert (cfg / "collections" / "new.toml").is_file() and rn.moved_away(root, "old") is None
    assert "new" in node_state.paused_collections() and collections.coming_back("new")
    from app.hold import shelf_mover
    shelf_mover.forget(root, "new")


def test_what_the_shelf_s_mover_keeps_follows_the_rename(node):
    """A rename refuses over a BEGUN move of the folder; with the folder
    back and the vector table still owed its place it runs — and left the
    mover's record under the old name: the renamed collection read online
    with its table not in place, and the old name's record waited for a
    collection made later under it."""
    from app.engines import collections
    from app.hold import shelf_mover
    _tmp, root, _cfg, _codex = node
    _owed_its_way_back(root, "old")
    out = rn.rename(root, "old", "new")
    shelf = root.parent / "state" / "shelf"
    assert collections.coming_back("new") and not collections.coming_back("old")
    assert sorted(out["done"]["shelf"]) == [str(shelf / "new.back"), str(shelf / "new.said")]
    assert shelf_mover.said(root, "new")["says"] == "its vector table waits for room on the fast drive"
    assert shelf_mover.said(root, "old") is None and not list(shelf.glob("old.*"))
    assert shelf_mover._errors.pop("new") == 1.0 and "old" not in shelf_mover._errors
    assert shelf_mover._last.pop("new") and "old" not in shelf_mover._last
    assert rn.rename(root, "new", "newer")["done"]["shelf"] == [str(shelf / "newer.back"), str(shelf / "newer.said")]
    shelf_mover.forget(root, "newer")


def test_a_rename_of_a_collection_the_mover_keeps_nothing_of_moves_none(node):
    _tmp, root, _cfg, _codex = node
    assert rn.rename(root, "old", "new")["done"]["shelf"] == []


def _published(name: str, value: str = '{"snapshot": "2026-08", "bundled": 3}') -> None:
    """The publisher's record of a pass, as the worker writes it (`publish:<name>`)."""
    from contextlib import closing

    from app.store import db
    with closing(node_state.connect()) as c:
        db.set_control(c, f"{node_state.PUBLISHED_KEY}{name}", value)


def test_the_publisher_s_record_follows_the_rename(node):
    """`publish:<name>` in node.sqlite is the publisher's last pass of the
    collection, kept BY NAME; `dev pin-run` asks it by name to refuse a
    collection this node published, and `node show` lists them. Left under
    the old name, the renamed collection read as never published."""
    from app.node import node_show
    from app.hold import pin_run
    _tmp, root, _cfg, _codex = node
    _published("old")
    out = rn.rename(root, "old", "new")
    assert out["done"]["publisher"] is True
    assert pin_run._publisher_ran("new") == '{"snapshot": "2026-08", "bundled": 3}'
    assert pin_run._publisher_ran("old") is None
    assert node_state.publisher_record("old") is None
    assert rn.rename(root, "new", "newer")["done"]["publisher"] is True
    assert pin_run._publisher_ran("newer") and pin_run._publisher_ran("new") is None
    from contextlib import closing
    with closing(node_state.connect()) as c:
        assert set(node_show._publish(c)) == {"newer"}


def test_a_rename_of_a_collection_never_published_moves_no_record(node):
    _tmp, root, _cfg, _codex = node
    assert rn.rename(root, "old", "new")["done"]["publisher"] is False
    assert node_state.publisher_record("new") is None


def test_a_forget_ends_the_publisher_s_record_kept_by_its_name(node):
    """A collection made later under the name was never published: until
    now `dev pin-run` refused it on its predecessor's record, and `node
    show` listed the pass of a collection that was gone."""
    from app.hold import forget as forget_mod, pin_run
    _tmp, root, _cfg, _codex = node
    _published("old")
    out = forget_mod.forget(root, "old")
    assert out["released"] == ["publisher"]
    assert pin_run._publisher_ran("old") is None


def test_a_rename_that_leaves_something_naming_the_old_name_ends_in_words(node, monkeypatch):
    """THE POST-CONDITION OUTSIDE THE FOLDER (app/collection_refs.toml,
    `change.outside_named`): the rename as it was until 2026-12-19 — the
    publisher's record left under the old name — no longer returns done."""
    _tmp, root, _cfg, _codex = node
    _published("old")
    node_state.set_paused("old", True)
    monkeypatch.setattr(node_state, "move_publisher_record", lambda old, new: False)
    with pytest.raises(CodexError, match=r"rename old → new: done, and outside the collection's folder something "
                                         r"still names what it was called — old: publisher's record \(publish:old\)"):
        rn.rename(root, "old", "new")
    assert "new" in node_state.paused_collections(), "what it did carry is carried"


def test_a_forget_that_leaves_something_naming_the_name_ends_in_words(node, monkeypatch):
    from app.hold import forget as forget_mod
    _tmp, root, _cfg, _codex = node
    _published("old")
    node_state.set_frozen("old", True)
    monkeypatch.setattr(node_state, "drop_publisher_record", lambda name: False)
    with pytest.raises(CodexError, match=r"forget old: done, and outside the collection's folder something still "
                                         r"names what it was called — old: publisher's record \(publish:old\)"):
        forget_mod.forget(root, "old")
    assert "old" not in node_state.frozen_collections()
    assert not (root / "old").exists()


def _trial_of(root, name):
    """The collection as the fetch engine sees it: its manifest's path is
    its key in the node store (`fetch_settings.trial_key`)."""
    from types import SimpleNamespace

    from app.acquire import fetch_settings as fs
    return SimpleNamespace(name=name, manifest_path=root / name / "state" / "manifest.sqlite",
                           fetch=fs.FetchSettings(connections=3, requests_per_second=12.5, trial=True))


def test_a_fetch_trial_a_refusal_ended_stays_ended_under_the_new_name(node):
    """The trial's outcome is kept in node.sqlite by the manifest's PATH,
    which a rename changes: under its new name the collection knew no
    outcome, so the tried rate was applied again and the origin refused it
    once more (operator, 2026-12-04: "After the first refusal report and
    revert to the working logic")."""
    from app.acquire import fetch_settings as fs
    _tmp, root, _cfg, _codex = node
    assert fs.TRIAL_KEY == node_state.FETCH_TRIAL_KEY
    old = _trial_of(root, "old")
    fs.trial_started(old, old.fetch, now=1000)
    assert fs.end_trial(old, "origin.example", 403, now=1600)["ran_s"] == 600
    assert fs.applied(old).requests_per_second is None, "ended: the working logic"
    out = rn.rename(root, "old", "new")
    assert out["done"]["fetch_trial"] is True
    new = _trial_of(root, "new")
    assert fs.trial_state(new)["ended"] == 1600 and fs.trial_state(new)["status"] == 403
    after = fs.applied(new)
    assert after.requests_per_second is None and after.connections is None and not after.trial, (
        "the rate the origin refused is not tried again under the new name")
    assert fs.trial_state(old) is None, "nothing is left for a collection made later under the old name"
    assert rn.rename(root, "new", "newer")["done"]["fetch_trial"] is True
    assert fs.trial_state(_trial_of(root, "newer"))["ended"] == 1600


def test_a_rename_of_a_collection_that_ran_no_trial_moves_none(node):
    _tmp, root, _cfg, _codex = node
    assert rn.rename(root, "old", "new")["done"]["fetch_trial"] is False


def test_a_re_creation_s_successor_renamed_onto_the_name_keeps_the_outcome_kept_there(node):
    """Case F's swap: the predecessor is forgotten, its successor renamed
    onto its name, carrying its `[fetch]`. The forget keeps the outcome
    under the name (the node's record that the origin refused that rate),
    and the rename does not write a successor's own over it nor leave one
    behind: the rate the origin refused is not tried again."""
    from app.acquire import fetch_settings as fs
    from app.hold import forget as forget_mod
    import shutil
    tmp, root, cfg, codex = node
    old = _trial_of(root, "old")
    fs.trial_started(old, old.fetch, now=1000)
    fs.end_trial(old, "origin.example", 429, now=1100)
    forget_mod.forget(root, "old")
    assert fs.trial_state(old)["ended"] == 1100, "the forget keeps it: the name's `[fetch]` outlives the swap"
    shutil.rmtree(tmp / "corpora" / "old")          # the corpus the forget kept: the successor has its own here
    col.create(root, codex, name="old.next")
    (cfg / "collections" / "old.next.toml").write_text(f'codex = "{codex.collection_id}"\n', encoding="utf-8")
    nxt = _trial_of(root, "old.next")
    fs.trial_started(nxt, nxt.fetch, now=2000)                    # a pass of its own, not refused
    rn.rename(root, "old.next", "old")
    assert fs.trial_state(old)["ended"] == 1100 and fs.applied(old).requests_per_second is None
    assert fs.trial_state(nxt) is None


def _paths(db):
    con = sqlite3.connect(db)
    try:
        return (sorted(con.execute("SELECT uid, path FROM documents")),
                sorted(con.execute("SELECT local_path FROM fetch_files")))
    finally:
        con.close()


def test_the_path_rewrite_in_windows_writes_what_one_pass_writes(node, tmp_path):
    """wikipedia's 53 M rows in ONE transaction: 44 min and a 32 GB WAL on
    ssd3 (München, 2026-12-16). Windows of rowids, a transaction each: the
    same rows, the same counts."""
    import shutil
    tmp, root, cfg, codex = node
    db = root / "old" / "state" / "manifest.sqlite"
    one, win = tmp_path / "one.sqlite", tmp_path / "win.sqlite"
    shutil.copy(db, one); shutil.copy(db, win)
    old, new = f"{root}/old/", f"{root}/new/"
    a = rn._rewrite_paths(one, old, new, window=10**9)
    b = rn._rewrite_paths(win, old, new, window=1)
    assert a == b == {"documents.path": 2, "fetch_files.local_path": 1}
    assert _paths(one) == _paths(win)
    assert rn._rewrite_paths(win, old, new, window=1) == {"documents.path": 0, "fetch_files.local_path": 0}, \
        "run again, nothing left to rewrite"


def test_a_path_rewrite_cut_between_windows_is_finished_by_running_it_again(node, tmp_path):
    import shutil
    tmp, root, cfg, codex = node
    db = tmp_path / "cut.sqlite"
    shutil.copy(root / "old" / "state" / "manifest.sqlite", db)
    old, new = f"{root}/old/", f"{root}/new/"
    real = sqlite3.connect
    windows = []

    class Cut(sqlite3.Connection):
        def execute(self, sql, *a):
            if sql == "COMMIT":
                windows.append(1)
                if len(windows) == 2:
                    raise OSError("power cut")
            return super().execute(sql, *a)
    rn_sqlite = rn.sqlite3

    class Shim:
        def __getattr__(self, k):
            return getattr(rn_sqlite, k)

        @staticmethod
        def connect(*a, **k):
            return real(*a, factory=Cut, **k)
    rn.sqlite3 = Shim()
    try:
        with pytest.raises(OSError):
            rn._rewrite_paths(db, old, new, window=1)
    finally:
        rn.sqlite3 = rn_sqlite
    mid = [p for _, p in _paths(db)[0]]
    assert any(p.startswith(old) for p in mid) and any(p.startswith(new) for p in mid), "cut half way"
    rn._rewrite_paths(db, old, new, window=1)
    assert not any(p.startswith(old) for p in [p for _, p in _paths(db)[0]] + [p for (p,) in _paths(db)[1]])


def test_a_window_seeks_by_rowid_never_scans(node):
    tmp, root, cfg, codex = node
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    plan = " ".join(r[-1] for r in con.execute(
        "EXPLAIN QUERY PLAN UPDATE documents SET path = replace(path, ?, ?) "
        "WHERE instr(path, ?) > 0 AND rowid BETWEEN ? AND ?", ("a", "b", "a", 1, 2)))
    bounds = " ".join(r[-1] for r in con.execute(
        "EXPLAIN QUERY PLAN SELECT (SELECT min(rowid) FROM documents), (SELECT max(rowid) FROM documents)"))
    con.close()
    assert "SEARCH documents USING INTEGER PRIMARY KEY" in plan, plan
    assert "SCAN documents" not in bounds, bounds


def _marks(db):
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT rowid, path, embed_done, embed_version FROM documents ORDER BY rowid").fetchall()
    finally:
        con.close()


def test_a_path_rewrite_carries_other_document_writes_in_its_one_walk(node, tmp_path):
    """ONE WALK (München, 2026-12-16: wikipedia-nemo's carry read its 88 GB
    manifest twice, the second ~50 min): `also` runs on each documents
    window, in its transaction, and leaves what two walks leave."""
    import shutil
    from app.hold import carry
    tmp, root, cfg, codex = node
    src = root / "old" / "state" / "manifest.sqlite"
    old, new = f"{root}/old/", f"{root}/new/"
    two, one, win = (tmp_path / f"{n}.sqlite" for n in ("two", "one", "win"))
    for p in (two, one, win):
        shutil.copy(src, p)
        con = sqlite3.connect(p)
        con.execute("ALTER TABLE documents ADD COLUMN embed_done INTEGER DEFAULT 0")
        con.execute("ALTER TABLE documents ADD COLUMN embed_version INTEGER")
        con.execute("UPDATE documents SET embed_done=1, embed_version=7")
        con.commit()
        con.close()
    rn._rewrite_paths(two, old, new)                    # two walks: the paths, then the marks
    con = sqlite3.connect(two)
    con.execute(carry.SISTER_MARKS_SQL)
    con.commit()
    con.close()
    also = carry.sister_walk(relayered=False)
    a = rn._rewrite_paths(one, old, new, window=10**9, also=also)
    b = rn._rewrite_paths(win, old, new, window=1, also=also)
    n = len(_marks(one))
    assert a == b == {"documents.path": 2, "marks": n, "fetch_files.local_path": 1}
    assert _marks(one) == _marks(win) == _marks(two)
    assert {(d, v) for _, _, d, v in _marks(win)} == {(0, 0)}
    assert rn._rewrite_paths(win, old, new, window=1, also=also) == \
        {"documents.path": 0, "marks": 0, "fetch_files.local_path": 0}, "run again, nothing left"


def test_a_rename_moves_the_last_question_s_name_and_a_forget_drops_it(node):
    """docs/notes/room-order.md §4.5: query mode's keeper preloads the last
    question's collections' models, read by name."""
    from app.hold import forget as forget_mod
    _tmp, root, _cfg, _codex = node
    node_state.set_last_question_scope(["old", "pubmed"])
    out = rn.rename(root, "old", "new")
    assert out["done"]["last_question"] is True
    assert node_state.last_question_scope() == {"new", "pubmed"}
    got = forget_mod.forget(root, "new")
    assert "last question" in got["released"]
    assert node_state.last_question_scope() == {"pubmed"}
