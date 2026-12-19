"""tests/hold/test_figures_lease.py — the figures pass's own lease
(app/hold/lock.py `FIGURES_LOCK`; München, 2026-12-17: met's ~10 h of
figures would otherwise stop its fetch for as long).

`hold figures embed` writes only the `figures` table, which the worker never
touches, so it takes `state/figures.lock` and runs beside the worker; each
side takes its own lock and then looks at the other's, so a whole-collection
writer (forget, rename, a snapshot, the shelf mover, the update pass) and a
figures pass still exclude each other."""
import inspect
import io

import pytest

from app.engines import collections as collections_mod
from app.surfaces import louise
from app.hold import shelf_mover
from app.node import worker
from app.node import worker_shared
from app.hold import deposit, lock as lock_mod
from tests.deposit.test_deposit_identity import ENCODER_URL, make, node  # noqa: F401

FIGURES = "hold figures embed"


def _lease(state, name="c"):
    return lock_mod.take(state, name, FIGURES, file=lock_mod.FIGURES_LOCK)


def test_the_worker_and_a_figures_pass_hold_one_collection_side_by_side(tmp_path):
    state = tmp_path / "c" / "state"
    state.parent.mkdir()            # held: a lock makes no collection's folder
    with lock_mod.take(state, "c", lock_mod.WORKER):
        with _lease(state) as lease:
            assert lease.held
            assert lock_mod.holder(state)["what"] == lock_mod.WORKER
            assert lock_mod.holder(state, file=lock_mod.FIGURES_LOCK)["what"] == FIGURES
    # the other order too: a running pass never refuses the worker's next round
    with _lease(state):
        with lock_mod.take(state, "c", lock_mod.WORKER) as node_lock:
            assert node_lock.held


@pytest.mark.parametrize("what", ["hold records build", "hold snapshot create", "hold collection rename",
                                  shelf_mover.MOVER, "hold collection update"])
def test_every_other_writer_is_refused_while_a_figures_pass_runs_and_holds_nothing(tmp_path, what):
    state = tmp_path / "c" / "state"
    state.parent.mkdir()            # held: a lock makes no collection's folder
    with _lease(state):
        with pytest.raises(lock_mod.Held) as e:
            lock_mod.take(state, "c", what)
        assert e.value.holder["what"] == FIGURES and "retry when it is done" in str(e.value)
        # refused whole: the collection's lock it took first is given back
        assert lock_mod.holder(state) is None
    with lock_mod.take(state, "c", what) as lk:
        assert lk.held
        # and while it holds state/lock, a figures pass is refused in its turn
        with pytest.raises(lock_mod.Held) as e:
            _lease(state)
        assert e.value.holder["what"] == what
    assert lock_mod.holder(state, file=lock_mod.FIGURES_LOCK) is None, "the refused pass let go"


def test_a_figures_pass_is_refused_by_a_writer_and_by_another_pass(tmp_path):
    state = tmp_path / "c" / "state"
    state.parent.mkdir()            # held: a lock makes no collection's folder
    with lock_mod.take(state, "c", "hold collection forget", exit_code=2):
        with pytest.raises(lock_mod.Held) as e:
            _lease(state)
        assert e.value.holder["what"] == "hold collection forget"
    with _lease(state):
        with pytest.raises(lock_mod.Held) as e:
            _lease(state)
        assert e.value.exit_code == 3 and e.value.holder["what"] == FIGURES


def test_a_running_pass_is_a_retry_even_for_the_four_that_exit_2(tmp_path):
    """07 §7.7's four exit 2 because the node's hold is not the retry's to
    end; a figures pass ends by itself, so it is 3 — and the message never
    tells the operator to pause the collection, which would not end it."""
    state = tmp_path / "c" / "state"
    state.parent.mkdir()            # held: a lock makes no collection's folder
    with _lease(state):
        with pytest.raises(lock_mod.Held) as e:
            lock_mod.take(state, "c", "hold collection forget", exit_code=2)
    assert e.value.exit_code == 3 and "node pause" not in str(e.value)


def test_a_writer_creates_no_lease_file_and_a_pass_leaves_only_its_own(tmp_path):
    """Looking at the other's lock creates nothing: a collection no figures
    pass ever ran has no `figures.lock` (a refit's or a carry's file lists
    stay as they were)."""
    state = tmp_path / "c" / "state"
    state.parent.mkdir()            # held: a lock makes no collection's folder
    with lock_mod.take(state, "c", "hold records build"):
        pass
    assert sorted(p.name for p in state.iterdir()) == [lock_mod.LOCK]
    with _lease(state):
        pass
    assert sorted(p.name for p in state.iterdir()) == [lock_mod.FIGURES_LOCK, lock_mod.LOCK]
    assert lock_mod.holder(state, file=lock_mod.FIGURES_LOCK) is None


def test_a_hand_over_on_either_side_is_waited_for_never_another_writer(tmp_path, monkeypatch):
    """A writer's look holds `figures.lock` for a moment, and a hand-over of
    `state/lock` has no name for one: the pass waits through either."""
    state = tmp_path / "c" / "state"
    state.parent.mkdir()            # held: a lock makes no collection's folder
    real_holder = lock_mod.holder
    nameless = {"n": 2}

    def holder(st, *, file=lock_mod.LOCK):
        if file == lock_mod.LOCK and nameless["n"] > 0:
            nameless["n"] -= 1
            return {}
        return real_holder(st, file=file)
    monkeypatch.setattr(lock_mod, "holder", holder)
    with _lease(state) as lease:
        assert lease.held and nameless["n"] == 0
    monkeypatch.setattr(lock_mod, "holder", real_holder)
    real_take = lock_mod._take
    busy = {"n": 2}

    def take(st, name, what, *, exit_code, file):
        if file == lock_mod.FIGURES_LOCK and busy["n"] > 0:
            busy["n"] -= 1
            raise lock_mod.Held(name, {}, exit_code=3)
        return real_take(st, name, what, exit_code=exit_code, file=file)
    monkeypatch.setattr(lock_mod, "_take", take)
    with _lease(state) as lease:
        assert lease.held and busy["n"] == 0


def test_a_wait_for_a_paused_collections_worker_does_not_wait_for_a_figures_pass(tmp_path):
    state = tmp_path / "c" / "state"
    state.parent.mkdir()            # held: a lock makes no collection's folder
    with _lease(state):
        with pytest.raises(lock_mod.Held) as e:
            lock_mod.take_waiting(state, "c", "hold records build", wait_s=30.0, still=lambda: True)
    assert e.value.waited is None and e.value.holder["what"] == FIGURES


def test_the_worker_runs_a_collection_whose_figures_are_being_embedded(node, monkeypatch):  # noqa: F811
    make(node, "alice")
    c = collections_mod.by_name("alice")
    monkeypatch.setattr(worker_shared, "_locks", {})
    monkeypatch.setattr(worker, "_lock_nagged", {})
    with _lease(lock_mod.state_dir(node, "alice"), "alice"):
        assert [x.name for x in worker._hold_locks([c], set())] == ["alice"]
        worker._release_locks()


def test_the_command_line_beside_a_figures_pass(node, monkeypatch, capsys):  # noqa: F811
    make(node, "alice")
    state = lock_mod.state_dir(node, "alice")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    # the worker holds alice: the figures pass's lease is still taken
    with lock_mod.take(state, "alice", lock_mod.WORKER):
        lease = louise._take_figures_lease(node, "alice")
        try:
            assert lease.held and louise._cli_locks[-1] is lease
        finally:
            louise._release_cli_locks()
    with _lease(state, "alice"):
        assert louise.main(["hold", "records", "build", "alice", "--root", str(node)]) == 3
        assert "held by hold figures embed" in capsys.readouterr().err
        assert louise.main(["hold", "collection", "forget", "alice", "--root", str(node),
                            "--here", "--yes"]) == 3
        assert "held by hold figures embed" in capsys.readouterr().err
        assert deposit.held_file(node, "alice").exists(), "nothing was removed"
        assert lock_mod.holder(state) is None, "the refused command let go of state/lock"
    assert louise._cli_locks == []


def test_the_figures_command_takes_its_lease_and_never_the_write_lock():
    src = inspect.getsource(louise.cmd_figures_embed)
    assert "_take_figures_lease(" in src and "_take_write_lock(" not in src
