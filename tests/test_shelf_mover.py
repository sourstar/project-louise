"""THE SHELF MOVER (operator, 2026-12-07, "C": the running worker moves an
offline collection's folder in the background, no node stop;
app/hold/shelf_mover.py). On a real folder — a Lance table, a manifest, a SHARD
link — moved by the worker's beat to the archive root and back, the same
rows and nearest neighbours after each way; never while a command holds the
collection's lock, the seeder its manifest, or this process a SQLite file of
it; a shelf undone while it moves given up, not finished."""
from __future__ import annotations

import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from app.engines import collections as collections_mod
from app.store import config, vector_place
from app.hold import shelf, shelf_mover
from app.hold import lock as lock_mod
from tests.test_shelf import _indexed, _same_folder, shelvable  # noqa: F401
from tests.test_vector_place import Killed, _kill_at, node, rooted  # noqa: F401


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for d in (shelf_mover._moving, shelf_mover._pruned, shelf_mover._errors, shelf_mover._last):
        d.clear()
    monkeypatch.setattr(shelf_mover, "LET_GO_S", 0.5)
    yield


def _state(name: str, state: str | None) -> None:
    p = collections_mod.config_toml_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f'state = "{state}"\n' if state else "\n", encoding="utf-8")


def _beat(n, log=None):
    return shelf_mover.beat(n.root, stop=threading.Event(), log=(log if log is not None else (lambda m: None)))


def test_the_worker_moves_a_shelved_folder_to_the_archive_and_back(shelvable):  # noqa: F811
    n = shelvable
    _state("c", "shelved")
    assert shelf_mover.needs(n.root, "c", "shelved")
    said: list[str] = []
    out = _beat(n, said.append)
    assert out and out[0]["folder"]["moved"], out
    assert shelf.where(n.root, "c") == shelf.ARCHIVE and vector_place.physical(n.base) == n.tank / "c"
    _same_folder(n)
    assert not shelf_mover.needs(n.root, "c", "shelved"), "nothing more owed"
    assert _beat(n) == [], "a beat with nothing to move moves nothing"
    # unshelved: KEPT while it comes back, then served from the data pool
    _state("c", "ready")
    assert collections_mod.coming_back("c") and collections_mod.kept(SimpleNamespace(name="c"))
    out = _beat(n, said.append)
    assert out[0]["folder"]["moved"] and shelf.where(n.root, "c") == shelf.DATA
    assert not n.base.is_symlink() and not (n.tank / "c").exists()
    assert not collections_mod.coming_back("c"), "served from the worker's next round"
    assert not shelf_mover._back(n.root, "c").exists()
    _same_folder(n)
    assert any("back online" in m for m in said)


def test_a_box_prunes_its_indexes_before_its_folder_moves(shelvable, monkeypatch):  # noqa: F811
    import lancedb
    n = shelvable
    _indexed(n)
    _state("c", "boxed")
    order = []
    prune, move = shelf.prune, shelf.move
    monkeypatch.setattr(shelf, "prune", lambda *a, **k: order.append("prune") or prune(*a, **k))
    monkeypatch.setattr(shelf, "move", lambda *a, **k: order.append(("move", a[2])) or move(*a, **k))
    out = _beat(n)
    assert order[:2] == ["prune", ("move", shelf.ARCHIVE)], "what is pruned is never copied"
    assert out[0]["pruned"]["text"]["freed"] > 0
    assert list((n.base / "index").iterdir()) == [] and shelf.where(n.root, "c") == shelf.ARCHIVE
    assert list(lancedb.connect(str(n.link)).open_table("chunks").list_indices()) == []
    _same_folder(n)
    assert not shelf_mover.needs(n.root, "c", "boxed")


def test_with_no_archive_root_a_shelf_moves_nothing_and_a_box_prunes_in_place(shelvable, monkeypatch):  # noqa: F811
    n = shelvable
    monkeypatch.setattr(config, "ARCHIVE_ROOT", None)
    _state("c", "shelved")
    assert not shelf_mover.needs(n.root, "c", "shelved") and _beat(n) == []
    _indexed(n)
    _state("c", "boxed")
    out = _beat(n)
    assert out[0]["pruned"] and "folder" not in out[0]
    assert not n.base.is_symlink() and list((n.base / "index").iterdir()) == []
    assert not shelf_mover.needs(n.root, "c", "boxed")


def test_a_command_holding_its_lock_defers_the_move_and_says_so(shelvable):  # noqa: F811
    n = shelvable
    _state("c", "shelved")
    lk = lock_mod.take(lock_mod.state_dir(n.root, "c"), "c", "hold collection export")
    try:
        out = _beat(n)
        assert out[0]["deferred"] and not n.base.is_symlink(), "nothing moved"
        word = shelf_mover.said(n.root, "c")
        assert word and "hold collection export" in word["says"]
    finally:
        lk.release()
    assert _beat(n)[0]["folder"]["moved"]
    assert shelf_mover.said(n.root, "c") is None, "the word goes once it is done"


def test_a_folder_forgotten_between_the_look_and_the_take_is_not_made_again_nor_spoken_of(shelvable, monkeypatch):  # noqa: F811
    """The mover looked for the folder, then took its lock — and the take
    made `<root>/<name>/state/` again where a forget ended in between
    (2026-12-19). A lock makes no folder now (`lock.Gone`), and no word is
    left under a name no longer held."""
    import shutil
    n = shelvable
    _state("c", "shelved")
    real = lock_mod.take

    def forgotten_first(state, name, what, **k):
        shutil.rmtree(n.base)                       # the forget ends here
        return real(state, name, what, **k)
    monkeypatch.setattr(lock_mod, "take", forgotten_first)
    out = shelf_mover.converge(n.root, "c", "shelved", stop=threading.Event(), log=lambda m: None)
    assert out == {"collection": "c", "nothing": "forgotten meanwhile"}
    assert not n.base.exists() and shelf_mover.said(n.root, "c") is None


def test_no_room_on_the_archive_root_is_asked_before_anything_is_taken(shelvable, monkeypatch):  # noqa: F811
    n = shelvable
    _state("c", "shelved")
    monkeypatch.setattr(lock_mod, "take", lambda *a, **k: pytest.fail("the lock taken for a move that cannot happen"))
    monkeypatch.setattr(vector_place, "_free", lambda p: (10, 1 << 40))
    out = _beat(n)
    assert out[0]["deferred"] and "waits" in shelf_mover.said(n.root, "c")["says"]
    assert not n.base.is_symlink()


def test_a_sqlite_file_open_in_this_process_defers_the_move(shelvable):  # noqa: F811
    n = shelvable
    _state("c", "shelved")
    con = sqlite3.connect(n.base / "state" / "manifest.sqlite")
    con.execute("SELECT 1").fetchall()
    try:
        out = _beat(n)
        assert out[0]["deferred"] == "open here" and any("manifest.sqlite" in p for p in out[0]["open"])
        assert not n.base.is_symlink()
    finally:
        con.close()
    assert _beat(n)[0]["folder"]["moved"]


def test_the_seeder_lets_go_of_the_manifest_before_a_byte_moves(shelvable, monkeypatch):  # noqa: F811
    """The real interplay: the seeder's thread holds the offline collection's
    manifest; once the mover marks it, the seeder's next listing keeps it
    (its torrents go on) without a connection, closing the one it held, and
    only then does the copy start."""
    from app.store import db
    from app.share import seeder
    n = shelvable
    _state("c", "shelved")
    manifest = n.base / "state" / "manifest.sqlite"
    c = SimpleNamespace(name="c", manifest_path=manifest, locked=False)
    monkeypatch.setattr(collections_mod, "load_annotations", lambda: [])
    monkeypatch.setattr(collections_mod, "load_offline", lambda: [c])
    monkeypatch.setattr(db, "connect", lambda a: sqlite3.connect(a.manifest_path, check_same_thread=False))
    listed, cons = seeder.with_annotations([], {})
    assert [x.name for x in listed] == ["c"] and "c" in cons and seeder.holds(manifest)
    monkeypatch.setattr(shelf_mover, "LET_GO_S", 30.0)
    got: dict = {}
    t = threading.Thread(target=lambda: got.update(r=_beat(n)))
    t.start()
    deadline = time.monotonic() + 10
    while not shelf_mover.moving("c") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert shelf_mover.moving("c") and not n.base.is_symlink(), "it waits for the seeder"
    listed, cons = seeder.with_annotations([], {})        # the seeder's next beat
    assert [x.name for x in listed] == ["c"], "still listed: its torrents go on"
    assert "c" not in cons and not seeder.holds(manifest), "no manifest connection while it moves"
    t.join(timeout=30)
    assert got["r"][0]["folder"]["moved"] and shelf.where(n.root, "c") == shelf.ARCHIVE
    _same_folder(n)
    listed, cons = seeder.with_annotations([], {})
    assert "c" in cons, "connected again once it is moved"
    cons["c"].close()
    seeder._annotation_cons.clear()


def test_the_seeder_holding_on_defers_after_its_bounded_wait(shelvable, monkeypatch):  # noqa: F811
    from app.share import seeder
    n = shelvable
    _state("c", "shelved")
    manifest = n.base / "state" / "manifest.sqlite"
    monkeypatch.setitem(seeder._annotation_cons, (0, str(manifest)), object())
    out = _beat(n)
    assert out[0]["deferred"] == "the seeder holds its manifest" and not n.base.is_symlink()


def test_a_shelf_undone_while_its_folder_moves_is_given_up_not_finished(shelvable, monkeypatch):  # noqa: F811
    n = shelvable
    _state("c", "shelved")
    _kill_at(monkeypatch, "copied", 1)
    with pytest.raises(Killed):
        shelf.move(n.root, "c", shelf.ARCHIVE)
    monkeypatch.setattr(vector_place, "_hook", None)
    assert shelf.begun(n.root, "c")["to"] == shelf.ARCHIVE and (n.tank / "c").is_dir()
    _state("c", "ready")
    assert collections_mod.coming_back("c"), "kept while a move of it is begun"
    out = _beat(n)
    assert out[0]["aborted"]["aborted"] == shelf.ARCHIVE
    assert not (n.tank / "c").exists() and shelf.begun(n.root, "c") is None
    assert not n.base.is_symlink() and not collections_mod.coming_back("c")
    _same_folder(n)


def test_an_unshelf_undone_while_its_folder_comes_back_is_given_up(shelvable, monkeypatch):  # noqa: F811
    n = shelvable
    _state("c", "shelved")
    assert _beat(n)[0]["folder"]["moved"]
    _kill_at(monkeypatch, "copied", 1)
    with pytest.raises(Killed):
        shelf.move(n.root, "c", shelf.DATA)
    monkeypatch.setattr(vector_place, "_hook", None)
    assert shelf.begun(n.root, "c")["to"] == shelf.DATA
    out = _beat(n)               # still shelved in its file
    assert out[0]["aborted"]["aborted"] == shelf.DATA
    assert not (n.root / ("c" + shelf.SIDE)).exists() and shelf.where(n.root, "c") == shelf.ARCHIVE
    _same_folder(n)


def test_the_file_turning_while_it_copies_stops_the_copy_within_a_block(shelvable, monkeypatch):  # noqa: F811
    """The stop of a move reads the collection's file: a shelf undone mid-copy
    ends the copy, and the same beat gives the move up."""
    n = shelvable
    _state("c", "shelved")
    monkeypatch.setattr(shelf_mover, "TURN_CHECK_S", 0.0)
    real = vector_place._copy_one

    def turn_then_copy(src, dst, stop=None):
        _state("c", "ready")
        return real(src, dst, stop)
    monkeypatch.setattr(vector_place, "_copy_one", turn_then_copy)
    out = _beat(n)
    assert out[0].get("aborted"), out
    assert not (n.tank / "c").exists() and not n.base.is_symlink() and shelf.begun(n.root, "c") is None
    _same_folder(n)


def test_a_stop_ends_a_file_s_copy_and_its_hash_within_a_block(tmp_path):
    src = tmp_path / "big"
    src.write_bytes(b"x" * (3 * vector_place.BLOCK))
    stop = threading.Event()
    stop.set()
    assert vector_place._copy_one(src, tmp_path / "copy", stop) is None
    assert not (tmp_path / "copy").exists() and not list(tmp_path.glob("*" + vector_place.PART))
    assert vector_place._sha(src, stop) is None
    assert vector_place._copy_one(src, tmp_path / "copy")[0] == 3 * vector_place.BLOCK


def test_coming_back_ready_puts_its_table_in_the_lance_root(shelvable, monkeypatch):  # noqa: F811
    n = shelvable
    _state("c", "shelved")
    assert _beat(n)[0]["folder"]["moved"]
    _state("c", "ready")
    calls = []
    monkeypatch.setattr(vector_place, "hot_applies", lambda root: True)
    monkeypatch.setattr(vector_place, "tier", lambda p: vector_place.LAZY)
    from app.hold import collection as col, records as rec
    monkeypatch.setattr(col, "resolve", lambda root, name: (name, None))
    monkeypatch.setattr(rec, "_local_collection", lambda root, name, codex: "coll")
    monkeypatch.setattr(vector_place, "move", lambda root, name, to, **kw: calls.append((name, to)) or {"moved": True})
    out = _beat(n)
    assert calls == [("c", vector_place.HOT)] and out[0]["table"]["moved"]
    assert shelf.where(n.root, "c") == shelf.DATA and not collections_mod.coming_back("c")


def test_an_error_is_said_and_not_asked_again_within_the_hour(shelvable, monkeypatch):  # noqa: F811
    n = shelvable
    _state("c", "shelved")
    tries = []
    monkeypatch.setattr(shelf_mover, "converge", lambda *a, **k: tries.append(1) or (_ for _ in ()).throw(
        vector_place.MoveMismatch("the copy still differs")))
    out = _beat(n)
    assert out[0]["error"] and "still differs" in shelf_mover.said(n.root, "c")["says"]
    assert _beat(n) == [] and len(tries) == 1, "not in a loop"


def test_the_back_off_ends_with_the_word_a_forget_took(shelvable, monkeypatch):  # noqa: F811
    """The back-off is this process's, by name; a forget run from the
    command line takes the word (`shelf_mover.forget`) and cannot reach it:
    a collection made later under the name waited the old one's hour."""
    n = shelvable
    _state("c", "shelved")
    tries = []
    monkeypatch.setattr(shelf_mover, "converge", lambda *a, **k: tries.append(1) or (_ for _ in ()).throw(
        vector_place.MoveMismatch("the copy still differs")))
    assert _beat(n)[0]["error"] and _beat(n) == [] and len(tries) == 1
    shelf_mover._said_path(n.root, "c").unlink()      # as the other process's forget leaves it
    assert _beat(n)[0]["error"] and len(tries) == 2, "asked again: the hour was the old one's"
    assert _beat(n) == [] and len(tries) == 2, "and its own error backs off as before"


def test_the_worker_starts_and_joins_the_mover():
    import inspect
    from app.node import worker
    src = inspect.getsource(worker)
    assert 'target=shelf_mover.loop' in src and "shelf_thread.join(timeout=SHELF_STOP_WAIT_S)" in src


def _run_loop(monkeypatch, tmp_path, beats: int, beat_fn) -> list[str]:
    """The worker's thread run for `beats` beats on `tmp_path`, its lines."""
    lines: list[str] = []
    stop = threading.Event()
    seen = []

    def one(*a, **k):
        seen.append(1)
        if len(seen) >= beats:
            stop.set()
        return beat_fn()
    monkeypatch.setattr(shelf_mover, "BEAT_S", 0.01)
    monkeypatch.setattr(shelf_mover, "beat", one)
    t = threading.Thread(target=shelf_mover.loop, args=(stop, lines.append, tmp_path))
    t.start()
    t.join(5)
    assert not t.is_alive()
    return lines


def test_the_mover_says_it_runs_on_which_root_and_where_folders_go(monkeypatch, tmp_path):
    """2026-12-07, the first deploy: no line at all, and an idle mover read
    the same as a dead one — DAR's indexes were read on the host to know."""
    monkeypatch.setattr(shelf, "archive_root", lambda: None)
    lines = _run_loop(monkeypatch, tmp_path, 1, lambda: [])
    assert len(lines) == 1 and str(tmp_path) in lines[0] and "no archive root" in lines[0]
    monkeypatch.setattr(shelf, "archive_root", lambda: tmp_path / "tank")
    lines = _run_loop(monkeypatch, tmp_path, 1, lambda: [])
    assert f"goes to {tmp_path / 'tank'}" in lines[0]


def test_a_failed_beat_is_said_once_per_cause_and_the_thread_lives(monkeypatch, tmp_path):
    monkeypatch.setattr(shelf, "archive_root", lambda: None)
    causes = iter([OSError("the root is gone"), OSError("the root is gone"), None, OSError("the root is gone")])

    def beat_fn():
        e = next(causes)
        if e is not None:
            raise e
        return []
    lines = _run_loop(monkeypatch, tmp_path, 4, beat_fn)
    failed = [m for m in lines if "a beat failed" in m]
    assert len(failed) == 2 and all("OSError: the root is gone" in m for m in failed), lines
