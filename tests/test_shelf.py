"""A SHELVED collection (07 §7.8 `state = "shelved"`; operator, 2026-11-29;
docs/notes/collection-states.md): its whole folder on the archive root
(LOUISE_ARCHIVE_ROOT), behind a link that takes its name, and back. The
vector table's rows and nearest neighbours, the manifest's rows and the
folder's links are the same after each way; a kill at any step leaves one
valid folder and a run again finishes (app/hold/shelf.py)."""
from __future__ import annotations

import os
import sqlite3

import pytest

from app.store import config, vector_place
from app.hold import shelf
from tests.test_vector_place import (  # noqa: F401
    Killed,
    _kill_at,
    _one_valid_table,
    node,
    rooted,
)


@pytest.fixture
def shelvable(node, tmp_path, monkeypatch):  # noqa: F811
    """`node`'s collection `c`, with a manifest, a SHARD link like
    `link_shared_roots` writes, and an archive root."""
    tank = tmp_path / "tank1"
    tank.mkdir()
    monkeypatch.setattr(config, "ARCHIVE_ROOT", tank)
    state = node.base / "state"
    state.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(state / "manifest.sqlite")
    con.execute("CREATE TABLE documents(id INTEGER PRIMARY KEY, path TEXT)")
    con.execute("INSERT INTO documents(path) VALUES (?)", (str(node.base / "origin" / "a.txt"),))
    con.commit()
    con.close()
    shards = tmp_path / "shards" / "c"
    shards.mkdir(parents=True)
    (shards / "codex.json").write_text("{}", encoding="utf-8")
    (node.base / "shard").symlink_to(shards, target_is_directory=True)
    node.tank, node.shards = tank, shards
    return node


def _same_folder(n) -> None:
    _one_valid_table(n)
    con = sqlite3.connect(n.base / "state" / "manifest.sqlite")
    try:
        assert con.execute("SELECT path FROM documents").fetchall() == [(str(n.base / "origin" / "a.txt"),)]
    finally:
        con.close()
    assert os.readlink(n.base / "shard") == str(n.shards), "the absolute link kept as it was"
    assert (n.base / "shard" / "codex.json").is_file()


def test_shelve_and_back_keeps_the_folder_and_its_answers(shelvable):
    n = shelvable
    plan = shelf.plan(n.root, "c", shelf.ARCHIVE)
    assert plan["to"]["path"] == str(n.tank / "c") and plan["room"]["enough"]
    out = shelf.move(n.root, "c", shelf.ARCHIVE)
    assert out["moved"] and out["where"] == shelf.ARCHIVE
    assert n.base.is_symlink() and vector_place.physical(n.base) == n.tank / "c"
    assert shelf.where(n.root, "c") == shelf.ARCHIVE
    assert not (n.root / ("c" + shelf.SIDE)).exists(), "the data pool's folder removed: the move frees it"
    assert shelf.begun(n.root, "c") is None
    _same_folder(n)
    assert shelf.move(n.root, "c", shelf.ARCHIVE)["nothing"], "there already"
    back = shelf.move(n.root, "c", shelf.DATA)
    assert back["moved"] and not n.base.is_symlink() and n.base.is_dir()
    assert not (n.tank / "c").exists(), "the archive's copy removed"
    assert shelf.where(n.root, "c") == shelf.DATA
    _same_folder(n)


def test_a_table_in_the_lance_root_goes_into_the_folder_first(shelvable, tmp_path, monkeypatch):
    n = shelvable
    lr = tmp_path / "ssd4-lance"
    lr.mkdir()
    monkeypatch.setattr(config, "LANCE_ROOT", lr)
    vector_place.move(n.root, "c", vector_place.HOT, collection=n.coll)       # adopted: ready
    assert n.link.is_symlink()
    assert shelf.plan(n.root, "c", shelf.ARCHIVE)["vector_table_first"]
    shelf.move(n.root, "c", shelf.ARCHIVE)
    assert not (n.tank / "c" / "lance").is_symlink() and (n.tank / "c" / "lance").is_dir()
    assert not (lr / "c").exists(), "the Lance root's folder freed"
    _same_folder(n)


TO_ARCHIVE = [("copying", 3), ("copied", 2), ("shelf-verified", 1), ("shelf-linked", 1),
              ("shelf-exchanged", 1), ("shelf-recorded", 1), ("shelf-removed", 1)]
TO_DATA = [("copying", 3), ("copied", 2), ("shelf-verified", 1), ("shelf-exchanged", 1),
           ("shelf-recorded", 1), ("shelf-removed", 1)]


@pytest.mark.parametrize("step,nth", TO_ARCHIVE)
def test_a_kill_at_each_step_to_the_archive_leaves_one_folder_and_resumes(shelvable, monkeypatch, step, nth):
    n = shelvable
    _kill_at(monkeypatch, step, nth)
    with pytest.raises(Killed):
        shelf.move(n.root, "c", shelf.ARCHIVE)
    monkeypatch.setattr(vector_place, "_hook", None)
    _same_folder(n)
    out = shelf.move(n.root, "c", shelf.ARCHIVE)
    assert out.get("moved") or out.get("nothing"), out
    assert shelf.where(n.root, "c") == shelf.ARCHIVE and shelf.begun(n.root, "c") is None
    assert not (n.root / ("c" + shelf.SIDE)).exists() and not (n.root / ("c" + shelf.SIDE)).is_symlink()
    _same_folder(n)


@pytest.mark.parametrize("step,nth", TO_DATA)
def test_a_kill_at_each_step_back_leaves_one_folder_and_resumes(shelvable, monkeypatch, step, nth):
    n = shelvable
    shelf.move(n.root, "c", shelf.ARCHIVE)
    _kill_at(monkeypatch, step, nth)
    with pytest.raises(Killed):
        shelf.move(n.root, "c", shelf.DATA)
    monkeypatch.setattr(vector_place, "_hook", None)
    _same_folder(n)
    out = shelf.move(n.root, "c", shelf.DATA)
    assert out.get("moved") or out.get("nothing"), out
    assert shelf.where(n.root, "c") == shelf.DATA and not n.base.is_symlink()
    assert not (n.tank / "c").exists()
    _same_folder(n)


def test_no_archive_root_shelves_nothing(node, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ARCHIVE_ROOT", None)
    with pytest.raises(shelf.ShelfError, match="LOUISE_ARCHIVE_ROOT is not set"):
        shelf.move(node.root, "c", shelf.ARCHIVE)


def test_forget_takes_the_archive_folder(shelvable):
    from app.hold import forget
    n = shelvable
    shelf.move(n.root, "c", shelf.ARCHIVE)
    removed, _kept = forget.shared_folders(n.root, "c")
    assert n.tank / "c" in removed


def _begun(n, monkeypatch) -> None:
    """A move of `c`'s folder to the archive root, killed after its copy."""
    _kill_at(monkeypatch, "copied", 2)
    with pytest.raises(Killed):
        shelf.move(n.root, "c", shelf.ARCHIVE)
    monkeypatch.setattr(vector_place, "_hook", None)
    assert shelf.begun(n.root, "c") and shelf._record(n.root, "c").is_file()


def test_a_rename_refuses_while_a_move_of_the_folder_is_begun(shelvable, monkeypatch):
    """The record of a begun move is kept by the collection's NAME
    (`state/shelf/<name>.json`, its journal beside it): a rename under it
    would leave the move nobody's to finish."""
    from app.hold import rename
    from app.hold.codex import CodexError
    n = shelvable
    _begun(n, monkeypatch)
    with pytest.raises(CodexError, match=r"a move of c's folder \(shelving\) is begun: finish it first"):
        rename.plan(n.root, "c", "d")
    assert shelf._record(n.root, "c").is_file() and n.base.exists()


def test_a_forget_takes_a_begun_move_s_record_with_the_collection(shelvable, monkeypatch):
    """… and a forget ends it: left behind, a collection made later under
    the name read as one whose folder is being moved."""
    from app.hold import forget
    n = shelvable
    _begun(n, monkeypatch)
    forget.forget(n.root, "c")
    assert shelf.begun(n.root, "c") is None
    assert not list(shelf._state_dir(n.root).glob("c.*")), "its record and its journal went with it"
    assert not n.base.exists() and not (n.root / ("c" + shelf.SIDE)).exists() and not (n.tank / "c").exists()


def test_rename_moves_the_archive_folder_and_relinks(shelvable):
    from app.hold import rename
    n = shelvable
    shelf.move(n.root, "c", shelf.ARCHIVE)
    moves = rename.plan(n.root, "c", "d")
    assert moves["archive"] == [str(n.tank / "c"), str(n.tank / "d")]


def test_the_state_command_refuses_shelving_while_the_worker_runs(monkeypatch, capsys, isolated_config,
                                                                 tmp_path):
    from app.hold import collection_lock
    from app.surfaces import louise
    from app.hold import lock as lock_mod
    tank = tmp_path / "tank1"
    tank.mkdir()
    monkeypatch.setattr(config, "ARCHIVE_ROOT", tank)
    (config.louise_root() / "collections" / "c").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(louise.col, "name_of", lambda root, ref, **_kw: ref)

    def held(root, what):
        raise lock_mod.Held("the node", {"what": "the node (worker)", "pid": 1})
    monkeypatch.setattr(lock_mod, "take_worker", held)
    wrote = []
    monkeypatch.setattr(collection_lock, "set_state", lambda name, s: wrote.append(s) or {})
    assert louise.main(["hold", "collection", "state", "c", "shelved", "--apply"]) == 3
    assert "louise node stop" in capsys.readouterr().err
    assert wrote == [], "nothing written"


def test_a_shelved_collection_renamed_keeps_its_folder_reachable(shelvable):
    from app.hold import rename
    n = shelvable
    shelf.move(n.root, "c", shelf.ARCHIVE)
    out = rename.rename(n.root, "c", "d")
    assert out["done"]["archive"] == "moved" and out["done"]["directory"] == "moved"
    new_base = n.root / "d"
    assert new_base.is_symlink() and vector_place.physical(new_base) == n.tank / "d"
    assert not (n.tank / "c").exists() and not (n.root / "c").exists()
    assert (new_base / "state" / "manifest.sqlite").is_file()
    con = sqlite3.connect(new_base / "state" / "manifest.sqlite")
    try:
        assert con.execute("SELECT path FROM documents").fetchone()[0] == str(new_base / "origin" / "a.txt")
    finally:
        con.close()


# ---- boxed: every derived index pruned (step 4) ---------------------------------

def _indexed(n):
    """`n`'s collection with a text index, a catalogue, index marks and a
    Lance index on its table."""
    idx = n.base / "index"
    (idx / "en").mkdir(parents=True)
    (idx / "en" / "meta.json").write_text("{}", encoding="utf-8")
    (idx / "_catalog").mkdir()
    (idx / "_catalog" / "louise-catalog.json").write_text("{}", encoding="utf-8")
    con = sqlite3.connect(n.base / "state" / "manifest.sqlite")
    con.execute("ALTER TABLE documents ADD COLUMN fts_done INTEGER DEFAULT 1")
    con.execute("UPDATE documents SET fts_done=1")
    con.commit()
    con.close()
    import lancedb
    tbl = lancedb.connect(str(n.link)).open_table("chunks")
    tbl.create_scalar_index("book_id", index_type="BTREE", replace=True)
    assert [ix.name for ix in tbl.list_indices()]


def test_boxed_prunes_every_derived_index_and_keeps_the_rest(shelvable):
    import lancedb
    n = shelvable
    _indexed(n)
    out = shelf.prune(n.root, "c")
    assert out["text"]["reset"] == 1 and out["text"]["freed"] > 0
    assert list((n.base / "index").iterdir()) == [], "its groups, catalogue and facets"
    assert sum(len(t["dropped"]) for t in out["lance"]) == 1
    assert list(lancedb.connect(str(n.link)).open_table("chunks").list_indices()) == []
    con = sqlite3.connect(n.base / "state" / "manifest.sqlite")
    try:
        assert con.execute("SELECT fts_done FROM documents").fetchone()[0] == 0, "indexed again online"
    finally:
        con.close()
    _same_folder(n)          # the rows, the nearest neighbours, the manifest's rows, the links
    again = shelf.prune(n.root, "c")
    assert again["text"]["freed"] == 0 and sum(len(t["dropped"]) for t in again["lance"]) == 0


def test_a_reader_of_a_sister_s_index_keeps_her_marks(shelvable, monkeypatch):
    from app.hold import text_index
    n = shelvable
    _indexed(n)
    monkeypatch.setattr(text_index, "placement", lambda root, name: {"dir": "sister/index", "writer": "sister"})
    out = shelf.prune(n.root, "c")
    assert out["text"]["reads_a_sister"] and out["text"]["reset"] == 0


def test_boxed_apply_prunes_before_it_shelves(monkeypatch, capsys, isolated_config, tmp_path):
    from app.hold import collection_lock
    from app.surfaces import louise
    from app.hold import lock as lock_mod
    tank = tmp_path / "tank1"
    tank.mkdir()
    monkeypatch.setattr(config, "ARCHIVE_ROOT", tank)
    (config.louise_root() / "collections" / "c").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(louise.col, "name_of", lambda root, ref, **_kw: ref)
    monkeypatch.setattr(lock_mod, "take_worker", lambda root, what: type("L", (), {"release": lambda s: None})())
    monkeypatch.setattr(collection_lock, "set_state", lambda name, s: {"collection": name, "state": s})
    order = []
    monkeypatch.setattr(shelf, "plan", lambda root, name, to: {"room": {"enough": True}})
    monkeypatch.setattr(shelf, "prune", lambda root, name, **kw: order.append("prune") or {"says": "pruned"})
    monkeypatch.setattr(shelf, "move", lambda root, name, to, **kw: order.append(("move", to)) or {"moved": True})
    assert louise.main(["hold", "collection", "state", "c", "boxed", "--apply"]) == 0
    assert order == ["prune", ("move", shelf.ARCHIVE)], "what is pruned is never copied"
