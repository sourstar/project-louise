"""A COLLECTION'S FOLDER IS MADE BY ITS MAKER, NEVER BY A CONNECTION
(07 §7.7; app/db.py `FolderGone`). `db.connect` makes a missing manifest,
and `state/` and `index/`, inside a collection's folder. Where the folder
itself is gone — forgotten, renamed — whoever connects is a unit that outran
the collection, and before this it made `<root>/<name>/state/` again with an
empty manifest in it: a folder by a name no file holds."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app import collections as collections_mod
from app import db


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
    from app import worker
    root = tmp_path / "collections"
    (root / "held").mkdir(parents=True)
    tracked = SimpleNamespace(expected=2 ** 30)
    worker._ChildMemory(root, "held", tracked, lambda m: None)
    assert (root / "held" / "state" / worker.CHILD_MEM_LOG).is_file()
    worker._ChildMemory(root, "gone", tracked, lambda m: None)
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
    from app import node_state
    from app.share import transport
    root = tmp_path / "collections"
    (root / "a").mkdir(parents=True)
    a = replace(_collection(root / "a"), codex=object())
    b = replace(_collection(root / "b"), codex=object())           # held by its file, its folder not made
    monkeypatch.setattr(collections_mod, "load_all", lambda: [a, b])
    monkeypatch.setattr(collections_mod, "load_annotations", lambda: [])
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
    assert [names for names, _ in beats] == [["a"], ["a"], ["a"]], "the folder not there ended no beat"
    first, second, third = (con for _, con in beats)
    assert first is second, "kept while the file is the same"
    assert third is not second, "a connection to the manifest that left"
    with pytest.raises(Exception):
        second.execute("SELECT 1")                                  # closed
    assert not (root / "b").exists()
    assert db.manifest_id(b) is None and db.manifest_id(a) is not None
