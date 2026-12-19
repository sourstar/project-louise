"""A COLLECTION'S FOLDER IS MADE BY ITS MAKER, NEVER BY A CONNECTION
(07 §7.7; app/store/db.py `FolderGone`). `db.connect` makes a missing manifest,
and `state/` and `index/`, inside a collection's folder. Where the folder
itself is gone — forgotten, renamed — whoever connects is a unit that outran
the collection, and before this it made `<root>/<name>/state/` again with an
empty manifest in it: a folder by a name no file holds."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.engines import collections as collections_mod
from app.store import db


def _collection(folder: Path):
    return replace(collections_mod.default_collection(), name=folder.name,
                   manifest_path=folder / "state" / "manifest.sqlite", fts_dir=folder / "index",
                   lance_dir=folder / "lance" / "chunks.lance")


def test_a_connection_makes_the_manifest_inside_a_collection_s_folder(tmp_path):
    folder = tmp_path / "collections" / "toy"
    folder.mkdir(parents=True)                      # its maker made it: a Codex lies there
    con = db.connect(_collection(folder))
    try:
        con.execute("SELECT COUNT(*) FROM documents").fetchone()
    finally:
        con.close()
    assert (folder / "state" / "manifest.sqlite").is_file() and (folder / "index").is_dir()


def test_a_connection_does_not_make_a_collection_s_folder(tmp_path):
    """Forgotten or renamed since the caller read the list: nothing is made,
    and the refusal is a deferral — the manifest that is not there, not an
    error of the collection."""
    root = tmp_path / "collections"
    root.mkdir()
    with pytest.raises(db.FolderGone) as e:
        db.connect(_collection(root / "toy"))
    assert isinstance(e.value, db.NoManifest) and "toy" in str(e.value)
    assert list(root.iterdir()) == [], "no folder by the name, no state/, no empty manifest"


def test_a_folder_that_goes_while_it_is_being_filled_is_not_made_again(tmp_path):
    """Between the look and the first `mkdir` a forget may end: each level
    is made by one system call with no `parents`, so the folder is found
    gone by the call itself."""
    root = tmp_path / "collections"
    root.mkdir()
    with pytest.raises(db.FolderGone):
        db._make_under(root / "toy", root / "toy" / "index" / "fts", "toy")
    assert list(root.iterdir()) == []


def test_a_manifest_laid_out_elsewhere_is_made_with_its_folders_as_before(tmp_path):
    """Not 07 §7.8's layout (a manifest file of its own somewhere): the
    folders above it are made as they always were."""
    c = replace(collections_mod.default_collection(), name="flat",
                manifest_path=tmp_path / "a" / "b" / "manifest.db", fts_dir=tmp_path / "a" / "fts",
                lance_dir=tmp_path / "a" / "lance" / "chunks.lance")
    assert db.collection_folder(c) is None
    db.connect(c).close()
    assert (tmp_path / "a" / "b" / "manifest.db").is_file()


def test_what_is_kept_outside_the_folder_is_made_where_it_is(tmp_path):
    """A text index kept on the fast drive is not under the collection's
    folder: made with its parents, as before."""
    folder = tmp_path / "collections" / "toy"
    folder.mkdir(parents=True)
    c = replace(_collection(folder), fts_dir=tmp_path / "fast" / "toy" / "index")
    db.connect(c).close()
    assert (tmp_path / "fast" / "toy" / "index").is_dir()


# ---- the same rule for what the update keeper writes (2026-12-19) -----------

def test_an_update_marker_is_written_into_the_folder_and_never_makes_it(tmp_path):
    """The marker's writer makes its parents: a note written after a forget —
    the keeper's, of a pass that ended — left `<name>/state/update.json`
    under a name no longer held, for the next collection of that name."""
    from app.hold import update_state
    root = tmp_path / "collections"
    (root / "held").mkdir(parents=True)
    update_state.write(root, "held", {"step": "fetch"})
    assert update_state.read(root, "held")["step"] == "fetch"
    with pytest.raises(FileNotFoundError, match="its folder .* is not there"):
        update_state.write(root, "gone", {"step": "fetch"})
    assert not (root / "gone").exists()


def test_the_keeper_s_memory_record_never_makes_a_forgotten_collection_s_folder(tmp_path):
    from types import SimpleNamespace
    from app.node import worker_maintain
    root = tmp_path / "collections"
    (root / "held").mkdir(parents=True)
    tracked = SimpleNamespace(expected=2 ** 30)
    worker_maintain._ChildMemory(root, "held", tracked, lambda m: None)
    assert (root / "held" / "state" / worker_maintain.CHILD_MEM_LOG).is_file()
    worker_maintain._ChildMemory(root, "gone", tracked, lambda m: None)
    assert not (root / "gone").exists()


# ---- a connection kept across the beats of a thread (2026-12-19) ------------

def test_the_intake_s_kept_connection_follows_the_manifest_file_and_a_folder_not_there_is_skipped(
        tmp_path, monkeypatch):
    """The peer intake kept a connection per collection NAME for the life of
    the process: a collection forgotten and made again under the name, or a
    manifest a carry replaced, was read and written through the file that
    left. And one collection whose folder is not there must not end the
    beat of the others (a connection makes no folder)."""
    import shutil
    from types import SimpleNamespace
    from app.store import node_state
    from app.share import transport
    root = tmp_path / "collections"
    for name in ("a", "c", "notes"):
        (root / name).mkdir(parents=True)
    a = replace(_collection(root / "a"), codex=object())
    db.connect(a).close()                                           # the main loop made its manifest
    b = replace(_collection(root / "b"), codex=object())           # held by its file, its folder not made
    c = replace(_collection(root / "c"), codex=object())           # its folder made, no manifest yet
    notes = _collection(root / "notes")                             # an annotations collection, no manifest yet
    monkeypatch.setattr(collections_mod, "load_all", lambda: [a, b, c])
    monkeypatch.setattr(collections_mod, "load_annotations", lambda: [notes])
    monkeypatch.setattr(node_state, "connect", lambda: SimpleNamespace())
    monkeypatch.setattr(node_state, "worker_state", lambda con=None: "running")
    beats: list[tuple[list[str], object]] = []

    def beat(collections, cons, node_con, **k):
        beats.append(([c.name for c in collections], cons["a"]))
        if len(beats) == 2:
            # forgotten and made again under the name, between two beats
            shutil.rmtree(root / "a")
            (root / "a").mkdir()
            db.connect(a).close()
    monkeypatch.setattr(transport, "beat", beat)

    class Stop:
        n = 0

        def wait(self, s):
            Stop.n += 1
            return Stop.n > 3
    transport.loop(Stop(), log=lambda m: None)
    assert [names for names, _ in beats] == [["a", "notes"]] * 3, "the folder not there ended no beat"
    assert db.manifest_id(c) is None, "the intake makes no manifest of a collection the main loop runs"
    assert db.manifest_id(notes) is not None, "an annotations collection's is made here, as it always was"
    first, second, third = (con for _, con in beats)
    assert first is second, "kept while the file is the same"
    assert third is not second, "a connection to the manifest that left"
    with pytest.raises(Exception):
        second.execute("SELECT 1")                                  # closed
    assert not (root / "b").exists()
    assert db.manifest_id(b) is None and db.manifest_id(a) is not None


def test_a_connection_knows_the_file_it_opened(tmp_path):
    """`db.stale`: a connection kept across the cycles of a thread is to the
    FILE it opened. The same file: not stale. The manifest replaced (a carry,
    a swap) or made again (a forget and a make under the name), or gone:
    stale. A connection of unknown origin is never called stale."""
    import sqlite3
    folder = tmp_path / "collections" / "toy"
    folder.mkdir(parents=True)
    toy = _collection(folder)
    con = db.connect(toy)
    try:
        assert con.manifest_file == db.manifest_id(toy) and not db.stale(con, toy)
        # replaced under the open connection, as a carry puts its copy in place
        carried = folder / "state" / "carried.sqlite"
        sqlite3.connect(carried).close()
        carried.replace(toy.manifest_path)
        assert db.stale(con, toy), "another file at the path"
        Path(toy.manifest_path).unlink()
        assert db.stale(con, toy), "no file at the path"
    finally:
        con.close()
    plain = sqlite3.connect(":memory:")
    try:
        assert not db.stale(plain, toy)
    finally:
        plain.close()


def test_a_caller_that_makes_no_manifest_is_refused_where_there_is_none(tmp_path):
    folder = tmp_path / "collections" / "toy"
    folder.mkdir(parents=True)
    toy = _collection(folder)
    with pytest.raises(db.NoManifest):
        db.connect(toy, make=False)
    assert not (folder / "state").exists(), "nothing made, not even state/"
    db.connect(toy).close()
    db.connect(toy, make=False).close()                             # there now: opened


def test_the_connections_a_thread_keeps_follow_the_files(tmp_path):
    """`db.keep_open`: closed where the collection left the list or its
    manifest file is another; opened where a manifest is there; NEVER MADE —
    an empty manifest made by a thread beside the main loop stood where a
    maker was about to put the carried one (2026-10-13, 2026-12-04). One
    collection with no folder or no manifest never ends the cycle."""
    import shutil
    root = tmp_path / "collections"
    for name in ("a", "b", "unborn"):
        (root / name).mkdir(parents=True)
    a, b, unborn, gone = (_collection(root / n) for n in ("a", "b", "unborn", "gone"))
    db.connect(a).close()
    db.connect(b).close()
    cons: dict = {}
    assert [c.name for c in db.keep_open(cons, [a, b, unborn, gone])] == ["a", "b"]
    assert sorted(cons) == ["a", "b"]
    assert not (root / "unborn" / "state").exists() and not (root / "gone").exists()
    first_a, first_b = cons["a"], cons["b"]
    # the same files: the same connections
    db.keep_open(cons, [a, b, unborn, gone])
    assert cons["a"] is first_a and cons["b"] is first_b
    # `a` forgotten and made again under the name; `b` left the list; `unborn` was carried in
    shutil.rmtree(root / "a")
    (root / "a").mkdir()
    db.connect(a).close()
    db.connect(unborn).close()
    assert [c.name for c in db.keep_open(cons, [a, unborn, gone])] == ["a", "unborn"]
    assert sorted(cons) == ["a", "unborn"] and cons["a"] is not first_a
    for closed in (first_a, first_b):
        with pytest.raises(Exception):
            closed.execute("SELECT 1")
    # its manifest removed by a maker about to put another in place: closed, and none made
    Path(a.manifest_path).unlink()
    assert [c.name for c in db.keep_open(cons, [a, unborn])] == ["unborn"]
    assert "a" not in cons and db.manifest_id(a) is None
    # ...but for the keys this thread makes as it always did
    assert [c.name for c in db.keep_open(cons, [a, unborn], makes={"a"})] == ["a", "unborn"]
    for con in cons.values():
        con.close()
