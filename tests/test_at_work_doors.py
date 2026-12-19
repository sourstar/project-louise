"""THE TWO DOORS a thread of the node that is not one of a collection's own
writes into it through (app/store/at_work.py, 2026-12-19): `unit`, for what the
node does to the collections it runs, and `writing`, for a piece of work
asked of one collection whether the node runs it or not. Before them such a
thread asked at most "paused?" once a cycle, and the retirement — a pause, a
forget — waited for nothing of it: the write lock went while it wrote."""
from __future__ import annotations

import threading
import time

import pytest

from app.store import at_work
from app.node import worker
from app.node import worker_acquire
from app.node import worker_shared
from app.hold import lock as lock_mod


class _Lock:
    def __init__(self) -> None:
        self.released = threading.Event()

    def release(self) -> None:
        self.released.set()


@pytest.fixture
def node(monkeypatch):
    """This process as the node: its table of the locks it holds, empty."""
    locks: dict[str, _Lock] = {}
    monkeypatch.setattr(worker_shared, "_locks", locks)
    monkeypatch.setattr(at_work, "_taken", {})
    monkeypatch.setattr(at_work, "_at_work", {})
    return locks


def test_a_unit_is_registered_then_asked(node):
    node["a"] = _Lock()
    with at_work.unit("a", "its maintenance") as mine:
        assert mine and at_work.at("a") == ["its maintenance"]
    assert at_work.at("a") == []
    with at_work.unit("b", "its maintenance") as mine:
        assert not mine, "the node does not run it: paused, or a command holds it"
        assert at_work.at("b") == ["its maintenance"], "registered all the same, BEFORE it asked"


def test_the_worker_s_own_table_is_what_is_asked(node, monkeypatch):
    """One truth: the locks the worker holds. A table put in its place is the
    one asked, and a process that is not the worker holds nothing."""
    assert not at_work.held("a")
    node["a"] = _Lock()
    assert at_work.held("a")
    monkeypatch.setattr(worker_shared, "_locks", {})
    assert not at_work.held("a")
    monkeypatch.setattr(at_work, "_holder", None)
    assert not at_work.held("a")


def test_the_retirement_takes_the_name_out_first_then_waits_then_lets_the_lock_go(node):
    """The order that matters: a unit that registers while the retirement
    waits must find the collection no longer the node's, and the lock must
    not go while a unit that began before it is still in."""
    lock = node["a"] = _Lock()
    inside, leave = threading.Event(), threading.Event()

    def a_unit() -> None:
        with at_work.unit("a", "a long unit") as mine:
            assert mine
            inside.set()
            leave.wait(10)
    first = threading.Thread(target=a_unit, daemon=True)
    first.start()
    assert inside.wait(10)
    retiring = threading.Thread(target=worker.retire_collection, args=("a", 10.0), daemon=True)
    retiring.start()
    time.sleep(0.3)
    assert retiring.is_alive() and not lock.released.is_set(), "the lock went under a unit"
    with at_work.unit("a", "a later unit") as mine:
        assert not mine, "a unit began behind the retirement's wait"
    leave.set()
    retiring.join(10)
    first.join(10)
    assert lock.released.is_set() and "a" not in node


def test_a_unit_longer_than_the_bound_is_said_by_name_and_the_lock_goes(node, capsys):
    """Bounded in time (invariant 2): the retirement does not hang on a unit
    that cannot end — it says which one is still in."""
    lock = node["a"] = _Lock()
    inside, leave = threading.Event(), threading.Event()

    def a_unit() -> None:
        with at_work.unit("a", "its index maintenance"):
            inside.set()
            leave.wait(10)
    t = threading.Thread(target=a_unit, daemon=True)
    t.start()
    assert inside.wait(10)
    worker.retire_collection("a", timeout=0.2)
    leave.set()
    t.join(10)
    assert lock.released.is_set()
    assert "its index maintenance is still in a unit" in capsys.readouterr().out


def test_the_retirement_waits_for_the_collection_s_archive_fetch(node, monkeypatch):
    """Its archive fetch is told by the same event as its fetch, and was in
    no list the retirement joined: a shard was still landing when the lock
    went (2026-12-19)."""
    lock = node["a"] = _Lock()
    leave = threading.Event()
    landing = threading.Thread(target=lambda: leave.wait(10), daemon=True)
    landing.start()
    monkeypatch.setitem(worker_acquire._archive_threads, "a", landing)
    retiring = threading.Thread(target=worker.retire_collection, args=("a", 10.0), daemon=True)
    retiring.start()
    time.sleep(0.3)
    assert retiring.is_alive() and not lock.released.is_set(), "the lock went under the archive fetch"
    leave.set()
    retiring.join(10)
    assert lock.released.is_set()


def test_a_forget_run_here_keeps_the_lock_until_its_folder_is_gone(node, monkeypatch):
    """A forget the worker's job thread runs retires the collection, THEN
    removes its folder. The lock went at the next round, whenever that came:
    in the middle of the removal, where a maker of a collection under the
    same name could take it. Kept, out of the table a unit asks, until the
    job lets go."""
    lock = node["a"] = _Lock()
    monkeypatch.setattr(worker, "_leaving", {})
    worker.retire_collection("a", timeout=1.0, keep=True)
    assert "a" not in node and not at_work.held("a"), "no unit begins into it"
    assert not lock.released.is_set(), "the lock went before the folder"
    assert worker._hold_locks([], set()) == [] and not lock.released.is_set(), "a round let it go"
    worker.let_go("a")
    assert lock.released.is_set() and worker._leaving == {}
    worker.let_go("a")                                   # nothing kept: nothing to do


def test_the_job_s_forget_lets_go_whatever_its_end(monkeypatch):
    from app.node import jobs
    from app.hold import forget as forget_mod
    said: list[str] = []
    monkeypatch.setattr(worker, "retire_collection", lambda n, **k: said.append(f"retire {n} {k}"))
    monkeypatch.setattr(worker, "let_go", lambda n: said.append(f"let go {n}"))

    def removal(root, name, *, kinds=(), retire=None, with_corpus=False):
        retire(name)
        said.append("removing")
        raise OSError("the disk")
    monkeypatch.setattr(forget_mod, "forget", removal)
    with pytest.raises(OSError):
        jobs._deposit({"op": "forget", "collection": "a"})
    assert said == ["retire a {'keep': True}", "removing", "let go a"]


def test_a_holding_is_counted(node):
    assert at_work.holding("a") == 0
    at_work.took("a")
    at_work.took("a")
    assert at_work.holding("a") == 2 and at_work.holding("b") == 0


# ---- writing: one piece of work, under the node's lock or under its own --------------------------

def test_work_into_a_collection_the_node_runs_goes_under_the_node_s_lock(node, tmp_path):
    (tmp_path / "a" / "state").mkdir(parents=True)
    node["a"] = _Lock()
    with at_work.writing(tmp_path, "a", "an export"):
        assert at_work.at("a") == ["an export"], "registered: the retirement waits for it"
        assert lock_mod.holder(lock_mod.state_dir(tmp_path, "a")) is None, "no second lock taken"
    assert at_work.at("a") == []


def test_work_into_a_collection_the_node_does_not_run_takes_its_write_lock(node, tmp_path):
    (tmp_path / "a").mkdir()
    state = lock_mod.state_dir(tmp_path, "a")
    with at_work.writing(tmp_path, "a", "an export"):
        who = lock_mod.holder(state)
        assert who is not None and who["what"] == "an export"
    assert lock_mod.holder(state) is None, "let go at the end of the work"


def test_work_into_a_collection_a_command_holds_is_refused_naming_the_holder(node, tmp_path):
    (tmp_path / "a").mkdir()
    theirs = lock_mod.take(lock_mod.state_dir(tmp_path, "a"), "a", "hold collection rename")
    try:
        with pytest.raises(lock_mod.Held) as e:
            with at_work.writing(tmp_path, "a", "an export"):
                raise AssertionError("wrote under a command's lock")
        assert "hold collection rename" in str(e.value)
    finally:
        theirs.release()
    assert at_work.at("a") == []


def test_work_into_a_collection_that_left_makes_nothing(node, tmp_path):
    """Forgotten or renamed since the work was asked: taking its lock would
    make `<root>/<name>/state/` again."""
    with pytest.raises(at_work.Left):
        with at_work.writing(tmp_path, "gone", "an export"):
            raise AssertionError("wrote into a collection that is not there")
    assert list(tmp_path.iterdir()) == [] and at_work.at("gone") == []


# ---- the jobs of the worker's job thread (app/node/jobs.py `_door`) ---------------

@pytest.fixture
def held_root(tmp_path, monkeypatch):
    from app.node import node_create
    root = tmp_path / "collections"
    (root / "d").mkdir(parents=True)
    monkeypatch.setattr(node_create, "_default_root", lambda: root)
    return root


def test_a_deposit_job_writes_under_the_node_s_lock_or_its_own(node, held_root, monkeypatch):
    """The commands these jobs are the Library's form of take the write lock
    (07 §7.7); the jobs took none and wrote beside a command that held it."""
    from app.node import jobs
    from app.hold import deposit
    state = lock_mod.state_dir(held_root, "d")
    seen = []
    monkeypatch.setattr(deposit, "erase", lambda name, key: seen.append(
        (at_work.at(name), (lock_mod.holder(state) or {}).get("what"))) or 0)
    node["d"] = _Lock()                                  # the node runs it: registered, its lock the node's
    assert jobs._deposit({"op": "erase", "collection": "d", "key": "k"}) == {"remaining": 0}
    del node["d"]                                        # paused: the job takes the lock for its time
    jobs._deposit({"op": "erase", "collection": "d", "key": "k"})
    assert seen == [(["a deposit's erasure (the Library's)"], None),
                    (["a deposit's erasure (the Library's)"], "a deposit's erasure (the Library's)")]
    assert at_work.at("d") == [] and lock_mod.holder(state) is None, "let go when the job ends"
    with lock_mod.take(state, "d", "hold collection rename"):
        with pytest.raises(lock_mod.Held, match="hold collection rename"):
            jobs._deposit({"op": "erase", "collection": "d", "key": "k"})
    with pytest.raises(at_work.Left, match="its folder is not there"):
        jobs._deposit({"op": "erase", "collection": "gone", "key": "k"})
    assert len(seen) == 2 and not (held_root / "gone").exists()


def test_an_annotations_update_job_takes_the_collection_s_lock_as_the_command_does(node, held_root, monkeypatch):
    from app.node import jobs
    from app.hold import annotations as ann
    from app.hold import collection as col
    state = lock_mod.state_dir(held_root, "d")
    monkeypatch.setattr(col, "resolve", lambda root, ref: ("d", None))
    seen = []

    class _Got:
        def to_dict(self):
            return {}
    monkeypatch.setattr(ann, "update", lambda root, name, **k: seen.append(
        (lock_mod.holder(state) or {}).get("what")) or _Got())
    jobs._update_annotations({"name": "d"})
    assert seen == ["an annotations update (the Library's)"]
    with lock_mod.take(state, "d", "hold annotations update"):
        with pytest.raises(lock_mod.Held, match="hold annotations update"):
            jobs._update_annotations({"name": "d"})
    assert len(seen) == 1


def test_an_export_job_is_registered_before_it_asks_for_the_collection(node, monkeypatch):
    """A reader, as the command: no lock. Registered, so a pause or a forget
    waits for it within its bound; the collection asked for after."""
    from app.engines import collections as collections_mod
    from app.node import jobs
    asked = []
    monkeypatch.setattr(collections_mod, "by_name", lambda n: asked.append(at_work.at(n)) or None)
    monkeypatch.setattr(collections_mod, "locked_by_name", lambda n: None)
    with pytest.raises(LookupError):
        jobs._export(7, {"collection": "d", "uids": []})
    assert asked == [["a bundle export (the Library's)"]] and at_work.at("d") == []


def test_the_door_that_answers_instead_of_raising(tmp_path):
    """`at_work.may_write`: `writing`, for a thread that serves every
    collection and must not end its cycle on one. False where another writer
    holds the collection or its folder is gone; True under the write lock
    taken for the time of the work, given back whatever the work did."""
    from app.hold import lock as lock_mod
    root = tmp_path / "collections"
    (root / "a").mkdir(parents=True)
    state = lock_mod.state_dir(root, "a")
    with at_work.may_write(root, "a", "its served tree") as mine:
        assert mine and at_work.at("a") == ["its served tree"]
        assert (lock_mod.holder(state) or {}).get("what") == "its served tree"
    assert lock_mod.holder(state) is None and at_work.at("a") == []
    with lock_mod.take(state, "a", "hold collection carry"):
        with at_work.may_write(root, "a", "its served tree") as mine:
            assert mine is False
    with at_work.may_write(root, "gone", "its served tree") as mine:
        assert mine is False
    assert not (root / "gone").exists()
    with pytest.raises(RuntimeError):
        with at_work.may_write(root, "a", "its served tree"):
            raise RuntimeError("the work failed")
    assert lock_mod.holder(state) is None and at_work.at("a") == [], "given back whatever the work did"
