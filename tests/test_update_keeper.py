"""The worker's update keeper (app/node/worker.py `_update_beat`; app/hold/update.py):
at night only, one collection at a time, each pass in a process of its own;
the steps that need the collection's writers run with the collection PAUSED
by the keeper (RULE 1: a tool that needs the worker's writers asks for a
stop), and only its own pause is given back; an operator's pause is left
alone; a pass that waits is asked again later, never every beat."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.engines import collections as collections_mod
from app.store import node_state
from app.node import worker_maintain
from app.node import worker_shared
from app.hold import update


@pytest.fixture
def keeper(isolated_config, data_dir, monkeypatch):
    cols = [SimpleNamespace(name=n, codex=object(), source="origin", acquire_enabled=True,
                            manifest_path=data_dir / "collections" / n / "state" / "manifest.sqlite")
            for n in ("wikipedia", "wikidata")]
    monkeypatch.setattr(collections_mod, "load_all", lambda **kw: cols)
    plan = {"wikipedia": update.Next("fetch", "2026-11 may be due"), "wikidata": update.Next(None, "nothing")}
    monkeypatch.setattr(update, "next_step", lambda root, name, codex, **kw: plan[name])
    monkeypatch.setattr(update, "window_open", lambda now=None: (True, "profile night"))
    node_state.set_worker_state("running", by="the test")
    ran: list[tuple[str, dict | None]] = []

    def child(name, *, stop, grace_s, **kw):
        ran.append((name, node_state.pause_of(name)))
        return keeper.code, {"says": f"exit {keeper.code}"}
    keeper = SimpleNamespace(cols=cols, plan=plan, ran=ran, child=child, code=0, rechecked={})
    return keeper


def beat(k):
    return worker_maintain._update_beat(k.rechecked, run_child=k.child)


def test_nothing_runs_outside_the_night(keeper, monkeypatch):
    monkeypatch.setattr(update, "window_open", lambda now=None: (False, "profile day"))
    assert beat(keeper) == [] and keeper.ran == []


def test_one_pass_per_collection_with_work_and_no_pause_for_a_fetch(keeper):
    got = beat(keeper)
    assert [g["collection"] for g in got] == ["wikipedia"]
    assert keeper.ran == [("wikipedia", None)], "a fetch needs no writer: nothing paused"


def test_a_step_that_needs_the_writers_runs_paused_and_the_pause_is_given_back(keeper):
    keeper.plan["wikipedia"] = update.Next("records", "resumes 2026-11 at records")
    beat(keeper)
    (name, pause), = keeper.ran
    assert name == "wikipedia" and worker_maintain.UPDATE_PAUSE_BY in pause["by"]
    assert node_state.pause_of("wikipedia") is None, "given back once the pass ends"


def test_an_operators_pause_is_left_alone(keeper):
    node_state.set_paused("wikipedia", True, by="louise node pause (the operator)")
    keeper.plan["wikipedia"] = update.Next("records", "resumes 2026-11 at records")
    assert beat(keeper) == [] and keeper.ran == []
    assert "the operator" in node_state.pause_of("wikipedia")["by"]


def test_an_operators_pause_taken_while_the_pass_runs_is_kept_when_it_ends(keeper):
    """München, 2026-12-08: wikipedia paused by the operator at 23:39:26Z
    while its pass ran; the pass's end at 23:44:28Z resumed it, "by the
    update pass (worker)". The keeper gives back only a pause still its own."""
    keeper.plan["wikipedia"] = update.Next("records", "resumes 2026-11 at records")
    inner = keeper.child

    def child(name, *, stop, grace_s, **kw):
        node_state.set_paused(name, True, by="louise node pause wikipedia (user root)")
        return inner(name, stop=stop, grace_s=grace_s)
    beat(SimpleNamespace(**{**vars(keeper), "child": child}))
    assert "user root" in node_state.pause_of("wikipedia")["by"], "the operator's pause stays"


def test_a_pause_a_stopped_worker_left_is_given_back(keeper):
    node_state.set_paused("wikipedia", True, by=worker_maintain.UPDATE_PAUSE_BY)
    keeper.plan["wikipedia"] = update.Next(None, "waits for a human")
    beat(keeper)
    assert node_state.pause_of("wikipedia") is None and keeper.ran == []


def test_a_pass_that_waits_is_asked_again_later_not_every_beat(keeper):
    keeper.code = update.EXIT_WAITING
    beat(keeper)
    beat(keeper)
    assert len(keeper.ran) == 1, "UPDATE_RECHECK_S before the origin is asked again"


def test_a_step_the_mode_does_not_run_waits(keeper, monkeypatch):
    keeper.plan["wikipedia"] = update.Next("records", "resumes 2026-11 at records")
    monkeypatch.setattr(node_state, "worker_state", lambda con=None: "acquire-only")
    assert beat(keeper) == [] and keeper.ran == []
    assert node_state.pause_of("wikipedia") is None


def test_by_day_a_pause_the_keeper_left_is_given_back_while_no_pass_runs(keeper, monkeypatch, data_dir):
    """Operator, 2026-12-07: "Check Wikipedia parsing, it looks stuck" — a pass
    SIGKILLed in its records step left its pause, and nothing gave it back
    until the next night."""
    from app.hold import lock as lock_mod
    monkeypatch.setattr(update, "window_open", lambda now=None: (False, "profile day"))
    node_state.set_paused("wikipedia", True, by=worker_maintain.UPDATE_PAUSE_BY)
    node_state.set_paused("wikidata", True, by="louise node pause (the operator)")
    root = data_dir / "collections"
    monkeypatch.setattr(collections_mod, "louise_root", lambda: data_dir)
    # a pass that still runs keeps it
    (root / "wikipedia").mkdir(parents=True, exist_ok=True)     # held: a lock makes no folder
    held = lock_mod.take(lock_mod.state_dir(root, "wikipedia"), "wikipedia", "hold collection update",
                         file=update.UPDATE_LOCK)
    try:
        assert beat(keeper) == [] and node_state.pause_of("wikipedia") is not None
    finally:
        held.release()
    # its holder gone (the file stays: its last words): given back
    assert (lock_mod.state_dir(root, "wikipedia") / update.UPDATE_LOCK).exists()
    assert beat(keeper) == [] and keeper.ran == []
    assert node_state.pause_of("wikipedia") is None
    assert "the operator" in node_state.pause_of("wikidata")["by"], "the operator's pause: left alone"


# ---- 2026-12-10 04:08Z: the update child's memory (architecture's D1, D3, D4) ----------

def _marker(step="snapshot"):
    root = collections_mod.louise_root() / "collections"
    (root / "wikipedia").mkdir(parents=True, exist_ok=True)     # held: a marker never makes the folder
    update.update_state.write(root, "wikipedia", {"step": step, "period": "2026-11", "run": "20261201"})
    return root


def test_a_child_a_memory_kill_ended_is_held_and_never_run_again_until_released(keeper):
    """wikidata's snapshot step: "update exit -9", nothing recorded, and the
    next beat would have run the step again into the same peak."""
    root = _marker()
    keeper.plan["wikipedia"] = update.Next("snapshot", "resumes 2026-11 at snapshot")
    keeper.code = -9
    beat(keeper)
    mk = update.update_state.read(root, "wikipedia")
    assert mk[update.MEMORY_HOLD]["step"] == "snapshot" and mk.get("failure") is None, \
        "held for memory: not one of the three ordinary tries"
    assert "release-oom.sh wikipedia" in mk[update.MEMORY_HOLD]["says"]
    assert mk[update.MEMORY_HOLD]["samples"][0].startswith("== "), "the hold carries the record's last lines"
    ctx = SimpleNamespace(root=root, name="wikipedia")
    assert update._run(ctx, retry=True).exit == update.EXIT_REFUSED, "--retry does not lift it"
    got = update.release_memory_hold(root, "wikipedia", cause="the delta's full outer join, 7.6 GB")
    assert got["cause"].startswith("the delta") and update.MEMORY_HOLD not in update.update_state.read(root, "wikipedia")
    assert "7.6 GB" in (root / "wikipedia" / "state" / "oom-holds.log").read_text()


def test_a_cgroup_oom_kill_during_the_child_holds_it_too(keeper, monkeypatch):
    from app.engines import oom_hold
    root = _marker()
    keeper.plan["wikipedia"] = update.Next("snapshot", "resumes 2026-11 at snapshot")
    kills = iter([3, 4])
    monkeypatch.setattr(oom_hold, "oom_kills", lambda cgroup=None: next(kills))
    keeper.code = 1
    beat(keeper)
    held = update.update_state.read(root, "wikipedia")[update.MEMORY_HOLD]
    assert held["oom_kill"] == [3, 4]


def test_another_signal_counts_one_ordinary_try(keeper):
    root = _marker()
    keeper.plan["wikipedia"] = update.Next("snapshot", "resumes 2026-11 at snapshot")
    keeper.code = -15
    beat(keeper)
    mk = update.update_state.read(root, "wikipedia")
    assert update.MEMORY_HOLD not in mk and mk["failure"]["tries"] == 1


def test_the_child_is_in_the_workers_budget_for_its_whole_life_and_its_peak_kept(keeper, monkeypatch):
    """"the parse budget reserved 0 MiB": the child now is, at what it is
    expected to reach, then as it grows; each step's peak is kept for the next
    run's admission."""
    import os
    from app.engines import parallel
    root = _marker()
    keeper.plan["wikipedia"] = update.Next("snapshot", "resumes 2026-11 at snapshot")
    monkeypatch.setattr(worker_maintain, "CHILD_STEP_READ_S", 0.0)
    monkeypatch.setattr(worker_maintain, "CHILD_SAMPLE_S", 0.0)
    monkeypatch.setattr(parallel, "tree_procs", lambda pid: [(pid, "louise", 3 * 2 ** 30)])
    before = parallel.reserved()
    seen = []

    def child(name, *, stop, grace_s, on_poll=None, **kw):
        seen.append(parallel.reserved() - before)
        on_poll(os.getpid())
        seen.append(parallel.reserved() - before)
        return 0, {"says": "done"}
    beat(SimpleNamespace(**{**vars(keeper), "child": child}))
    assert seen[0] == update.UPDATE_CHILD_GUESS_BYTES, "admitted at what it is expected to reach"
    assert seen[1] == update.UPDATE_CHILD_GUESS_BYTES, "3 GiB held, the rest still to come"
    assert parallel.reserved() == before, "given back when it ends"
    assert update.update_state.read(root, "wikipedia")["child_peaks"] == {"snapshot": 3 * 2 ** 30}
    assert update.child_expected(root, "wikipedia") == 3 * 2 ** 30
    # the child's memory record, as supervise-pass.sh keeps an operator pass's
    lines = (root / "wikipedia" / "state" / worker_maintain.CHILD_MEM_LOG).read_text().splitlines()
    assert lines[0].startswith("== ") and "8.0 GiB reserved" in lines[0]
    assert "child 3.00G: louise" in lines[1] and lines[1].endswith("step: snapshot")


def test_a_step_that_states_its_peak_is_reserved_at_it(keeper, monkeypatch):
    """The snapshot step states its delta's peak before it starts (D3): the
    keeper's next poll reserves it for the child."""
    import os
    from app.engines import parallel
    root = _marker()
    keeper.plan["wikipedia"] = update.Next("snapshot", "resumes 2026-11 at snapshot")
    monkeypatch.setattr(worker_maintain, "CHILD_STEP_READ_S", 0.0)
    monkeypatch.setattr(parallel, "tree_procs", lambda pid: [(pid, "louise", 2 ** 30)])
    before = parallel.reserved()
    seen = []

    def child(name, *, stop, grace_s, on_poll=None, **kw):
        update.state_peak(root, name, "snapshot", 10 * 2 ** 30)
        on_poll(os.getpid())
        seen.append(parallel.reserved() - before)
        return 0, {"says": "done"}
    beat(SimpleNamespace(**{**vars(keeper), "child": child}))
    assert seen == [10 * 2 ** 30], "1 GiB held, 9 GiB still to come"


def test_the_keepers_own_kill_after_the_grace_is_one_ordinary_try_not_a_memory_hold(keeper):
    """Architecture's B1: the snapshot step read no stop, so a window closing
    under it ended in the keeper's own SIGKILL after the grace — recorded as
    a memory kill, held for a human. The keeper says it sent it."""
    import sys
    root = _marker()
    code, out = update.run_child(
        "wikipedia", stop=lambda: True, grace_s=0.1, poll_s=0.05,
        cmd=[sys.executable, "-c",
             "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"])
    assert code == -9 and out == {"killed_by": "keeper"}
    update.note_child(root, "wikipedia", code, {}, keeper_killed=out.get("killed_by") == "keeper")
    mk = update.update_state.read(root, "wikipedia")
    assert update.MEMORY_HOLD not in mk and mk["failure"]["tries"] == 1


def test_a_sigkill_the_keeper_sent_still_holds_where_oom_kill_rose(keeper):
    root = _marker()
    update.note_child(root, "wikipedia", -9, {}, oom_kills=(2, 3), keeper_killed=True)
    assert update.MEMORY_HOLD in update.update_state.read(root, "wikipedia")


# ---- the collection's own switches, where a pass starts AND while it runs ----

def test_a_frozen_collection_is_not_updated_and_says_so_once(keeper, capsys):
    """07 §7.3: a frozen collection keeps the version it holds; "only its
    updates stop". The keeper read the freeze nowhere (2026-12-18)."""
    node_state.set_frozen("wikipedia", True, by="the test")
    assert beat(keeper) == [] and beat(keeper) == [] and keeper.ran == []
    said = [ln for ln in capsys.readouterr().out.splitlines() if "frozen" in ln]
    assert len(said) == 1 and "node unfreeze wikipedia" in said[0]
    node_state.set_frozen("wikipedia", False, by="the test")
    assert [g["collection"] for g in beat(keeper)] == ["wikipedia"], "unfrozen: the pass goes on"


def test_a_pause_a_stopped_worker_left_on_a_frozen_collection_is_given_back(keeper):
    keeper.plan["wikipedia"] = update.Next("records", "resumes 2026-11 at records")
    node_state.set_paused("wikipedia", True, by=worker_maintain.UPDATE_PAUSE_BY)
    node_state.set_frozen("wikipedia", True, by="the test")
    assert beat(keeper) == [] and keeper.ran == []
    assert node_state.pause_of("wikipedia") is None, "frozen is run on the version it holds, not paused"


@pytest.mark.parametrize("switch, says", [
    ("freeze", "frozen"), ("pause", "paused by"), ("off", "turned acquisition off")])
def test_a_switch_thrown_while_the_pass_runs_ends_it_at_its_unit(keeper, capsys, switch, says):
    """The switches a pass read where it STARTS, or nowhere, are asked at
    every poll: the same omission as the corpus fetch's, one fetcher on."""
    seen: list[bool] = []

    def child(name, *, stop, grace_s, **kw):
        seen.append(stop())
        if switch == "freeze":
            node_state.set_frozen(name, True, by="the operator")
        elif switch == "pause":
            node_state.set_paused(name, True, by="the operator")
        else:
            worker_shared._acquire_off_event(name).set()
        seen.extend([stop(), stop()])
        return 130, {"says": "stopped at its unit"}
    try:
        worker_maintain._update_beat(keeper.rechecked, run_child=child)
    finally:
        worker_shared._acquire_off_event("wikipedia").clear()
    assert seen == [False, True, True]
    said = [ln for ln in capsys.readouterr().out.splitlines() if "while its update pass runs" in ln]
    assert len(said) == 1 and says in said[0], "said once, with what ended it"
    if switch == "pause":
        assert node_state.pause_of("wikipedia")["by"] == "the operator", "and the operator's pause is kept"


def test_the_keepers_own_pause_ends_nothing(keeper):
    keeper.plan["wikipedia"] = update.Next("records", "resumes 2026-11 at records")
    seen: list[bool] = []

    def child(name, *, stop, grace_s, **kw):
        assert worker_maintain.UPDATE_PAUSE_BY in node_state.pause_of(name)["by"]
        seen.append(stop())
        return 0, {"says": "exit 0"}
    worker_maintain._update_beat(keeper.rechecked, run_child=child)
    assert seen == [False]
