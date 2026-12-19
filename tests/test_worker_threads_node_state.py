"""The worker's own threads read the node state from state/node.sqlite —
driven, not assumed.

The review of 2026-09-13 reverted four lines — the stats beat's seeding
gate, its pause read, the `_log_shares` fix and the index maintainer's read
— and the WHOLE suite stayed green: every beat test called
`_control_state_for_beat` by hand, and nothing drove `_index_maintainer` at
all. Each revert silently pauses the seeder or the index maintainer on
every node, because the boot move deletes the manifest copies they would
read. These run the real threads, against a first collection whose
manifest holds no worker_state — the state after the move.
"""
import threading
import time

import pytest

from app.store import at_work, db, node_state
from app.engines import collections as collections_mod, sched
from app.node import worker
from app.node import worker_publish
from app.node import worker_maintain
from app.node import worker_shared
from app.acquire import seeding


@pytest.fixture
def node_runs(monkeypatch):
    """The node runs these collections: their write locks are held by this
    process as the node (`worker._hold_locks` says so to app/store/at_work.py when
    it takes one). A thread that serves every collection asks it before each
    unit; these tests start such a thread without the main loop."""
    monkeypatch.setattr(worker_shared, "_locks", {})
    monkeypatch.setattr(at_work, "_taken", {})

    def runs(*names: str) -> None:
        for n in names:
            worker_shared._locks[n] = _Held()
            at_work.took(n)
    return runs


class _Held:
    def release(self) -> None:
        pass


def _wait(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _halt(thread) -> None:
    worker_shared._stop.set()
    thread.join(timeout=10)
    worker_shared._stop.clear()


def test_the_beat_gates_seeding_and_sees_pauses_from_the_node_state(isolated_config,
                                                                   monkeypatch):
    monkeypatch.setattr(worker_publish, "STATS_PUBLISH_INTERVAL_S", 0.05)
    gate: list[str] = []
    monkeypatch.setattr(seeding, "tick",
                        lambda collections, cons, control_con, state: gate.append(state))
    assert db.get_control(db.connect(), db.WORKER_STATE_KEY) is None, \
        "the first manifest holds no state, as after the boot move"
    node_state.set_worker_state("running")
    worker_shared._main_loop_live.set()
    beat = threading.Thread(target=worker_publish._stats_publisher, daemon=True)
    beat.start()
    try:
        assert _wait(lambda: len(gate) >= 3), gate
        assert set(gate) == {"running"}, \
            "the seeding gate reads the node, never a manifest (which reads 'paused')"
        assert not worker_shared._paused.is_set(), "the beat never pauses a running node"

        node_state.set_worker_state("seed-only")
        assert _wait(worker_shared._paused.is_set), "a pause reaches the beat within beats"
        assert _wait(lambda: gate[-1] == "seed-only"), gate[-3:]
    finally:
        _halt(beat)
        worker_shared._paused.clear()
        worker_shared._main_loop_live.clear()


def test_the_beat_makes_no_manifest_and_its_connections_follow_the_files(isolated_config, config_dir,
                                                                        monkeypatch):
    """2026-12-19. The beat kept a connection per collection NAME and made
    the manifest of any collection it found without one: an empty manifest
    where a maker was about to put the carried one, and after a remake under
    the name the seeder's served state written into the file that left. It
    opens what is there, never makes it, and follows the file."""
    import shutil
    from pathlib import Path

    from app.store import config
    from tests.conftest import codex_collection
    monkeypatch.setattr(worker_publish, "STATS_PUBLISH_INTERVAL_S", 0.05)
    seen: list[dict] = []
    monkeypatch.setattr(seeding, "tick",
                        lambda collections, cons, control_con, state: seen.append(dict(cons)))
    db.connect().close()                                    # the first collection's manifest is there
    codex_collection("newone", louise_root=config.DATA_DIR, config_dir=config_dir)
    newone = next(c for c in collections_mod.load_all() if c.name == "newone")
    manifest = Path(newone.manifest_path)
    assert not manifest.exists()
    node_state.set_worker_state("running")
    worker_shared._main_loop_live.set()
    beat = threading.Thread(target=worker_publish._stats_publisher, daemon=True)
    beat.start()
    try:
        assert _wait(lambda: len(seen) >= 3), seen
        assert not manifest.exists(), "the beat made no manifest"
        assert all("newone" not in cons for cons in seen) and all(len(cons) >= 1 for cons in seen), \
            "not seeded yet, and the others' beat went on"
        db.connect(newone).close()                          # the main loop made it
        assert _wait(lambda: "newone" in seen[-1]), "opened once it is there"
        kept = seen[-1]["newone"]
        n = len(seen)
        assert _wait(lambda: len(seen) >= n + 2) and seen[-1]["newone"] is kept, "kept while the file is the same"
        # forgotten and made again under the name
        shutil.rmtree(manifest.parent)
        manifest.parent.mkdir()
        db.connect(newone).close()
        assert _wait(lambda: seen[-1].get("newone") not in (None, kept)), "a connection to the file that is there"
        assert not db.stale(seen[-1]["newone"], newone)
    finally:
        _halt(beat)
        worker_shared._paused.clear()
        worker_shared._main_loop_live.clear()


def test_the_beat_logs_the_fair_shares(isolated_config, monkeypatch):
    """`_stats_publisher` passed an unbound `all_collections` to
    `_log_shares`: a NameError every beat, swallowed, so the fair-share
    lines — the first benchmark scheduling.md reads — never reached the log."""
    monkeypatch.setattr(worker_publish, "STATS_PUBLISH_INTERVAL_S", 0.05)
    monkeypatch.setattr(seeding, "tick", lambda *a: None)
    name = collections_mod.load_all()[0].name
    # Its own scheduler, and a flow that HAS work. `declare` alone waits for
    # the stale-readmission interval, so on the process-wide scheduler this
    # test depended on what earlier tests had left in it: `acquire` gave no
    # turn once in a run of 28 (2026-09-15), passed on the next two.
    s = sched.Scheduler()
    monkeypatch.setattr(sched, "_scheduler", s)
    s.demand(sched.RES_INDEX, name)
    turn = s.acquire(sched.RES_INDEX)
    turn.spent(3.0, units=1)
    turn.release(idle=False)

    beat = threading.Thread(target=worker_publish._stats_publisher, daemon=True)
    beat.start()
    try:
        con = db.control()          # the node's own log: state/node.sqlite (2026-11-28, A)
        assert _wait(lambda: con.execute(
            "SELECT 1 FROM events WHERE stage='sched' LIMIT 1").fetchone() is not None), \
            "no fair-share line reached the log"
    finally:
        _halt(beat)


def test_the_index_maintainer_works_while_running_and_idles_when_paused(isolated_config,
                                                                         monkeypatch, node_runs):
    monkeypatch.setattr(worker_maintain, "INDEX_MAINTAINER_INTERVAL_S", 0.05)
    calls: list[str] = []
    monkeypatch.setattr(worker_maintain, "_maintain_vector_index",
                        lambda con, c: calls.append(c.name) or False)
    assert db.get_control(db.connect(), db.WORKER_STATE_KEY) is None
    name = collections_mod.load_all()[0].name
    node_state.set_worker_state("running")
    # the index has work: announced the way real work is (a declared flow
    # alone waits for the scheduler's stale-readmission interval)
    sched.scheduler().demand(sched.RES_INDEX, name)
    node_runs(name)
    maintainer = threading.Thread(target=worker_maintain._index_maintainer, daemon=True)
    maintainer.start()
    try:
        assert _wait(lambda: len(calls) >= 1), \
            "a running node maintains its index (a manifest read would say 'paused')"
        node_state.set_worker_state("seed-only")
        time.sleep(0.3)             # a turn already in flight finishes
        seen = len(calls)
        sched.scheduler().demand(sched.RES_INDEX, name)     # more work, while paused
        time.sleep(0.5)
        assert len(calls) == seen, "a seed-only node leaves its index alone"
    finally:
        _halt(maintainer)


def test_a_pause_mid_cycle_stops_the_maintainer_before_the_next_collection(
        isolated_config, monkeypatch, tmp_path, node_runs):
    """Live 2026-09-15: the pause was read once per cycle, so a cycle under
    way when the operator paused went on to every collection's optimize —
    pubmed's for 485 s, then the next — about nine cores on a paused node.
    It is asked before each collection now: the one in flight finishes,
    nothing after it starts."""
    monkeypatch.setattr(worker_maintain, "INDEX_MAINTAINER_INTERVAL_S", 0.05)
    cols = []
    for n in ("a", "b"):
        (tmp_path / n).mkdir()
        cols.append(collections_mod.Collection(
            name=n, plugin="gutenberg", profile=None, embed_mode_default=None,
            corpus_dir=tmp_path / n / "corpus", manifest_path=tmp_path / n / "manifest.db",
            fts_dir=tmp_path / n / "fts", lance_dir=tmp_path / n / "lancedb"))
    monkeypatch.setattr(collections_mod, "load_all", lambda **kw: cols)
    s = sched.Scheduler(base_quantum_s=1.0)
    monkeypatch.setattr(sched, "_scheduler", s)
    for c in cols:
        s.demand(sched.RES_INDEX, c.name)
    calls: list[str] = []

    def maintain(con, c):
        calls.append(c.name)
        node_state.set_worker_state("paused")      # the operator pauses mid-cycle
        return True
    monkeypatch.setattr(worker_maintain, "_maintain_vector_index", maintain)
    node_state.set_worker_state("running")
    node_runs("a", "b")
    maintainer = threading.Thread(target=worker_maintain._index_maintainer, daemon=True)
    maintainer.start()
    try:
        assert _wait(lambda: len(calls) >= 1)
        time.sleep(0.5)                  # many cycles, all of them paused
        assert len(calls) == 1, f"maintained after the pause: {calls}"
    finally:
        _halt(maintainer)


def test_the_index_maintainer_leaves_a_paused_collection_alone(isolated_config, monkeypatch, node_runs):
    """07 §7.7: `node pause <collection>` — the node is not running it, and its
    derived indexes wait with it. 2026-10-18: pubmed-v8, paused for its carry,
    got facets written into its index/, and the carry refused a target that
    was not empty."""
    monkeypatch.setattr(worker_maintain, "INDEX_MAINTAINER_INTERVAL_S", 0.05)
    calls: list[str] = []
    monkeypatch.setattr(worker_maintain, "_maintain_vector_index",
                        lambda con, c: calls.append(c.name) or False)
    name = collections_mod.load_all()[0].name
    node_state.set_worker_state("running")
    node_state.set_paused(name, True)
    sched.scheduler().demand(sched.RES_INDEX, name)
    node_runs(name)
    maintainer = threading.Thread(target=worker_maintain._index_maintainer, daemon=True)
    maintainer.start()
    try:
        time.sleep(0.5)
        assert calls == [], "a paused collection's indexes are not maintained"
        node_state.set_paused(name, False)
        sched.scheduler().demand(sched.RES_INDEX, name)
        assert _wait(lambda: name in calls), "resumed, it is maintained again"
    finally:
        _halt(maintainer)
        node_state.set_paused(name, False)


# ---- a unit into a collection the node runs (app/store/at_work.py, 2026-12-19) -------------------------

def _maintainer_on(monkeypatch, tmp_path, names=("a",)):
    monkeypatch.setattr(worker_maintain, "INDEX_MAINTAINER_INTERVAL_S", 0.05)
    cols = []
    for n in names:
        (tmp_path / n).mkdir()
        cols.append(collections_mod.Collection(
            name=n, plugin="gutenberg", profile=None, embed_mode_default=None,
            corpus_dir=tmp_path / n / "corpus", manifest_path=tmp_path / n / "manifest.db",
            fts_dir=tmp_path / n / "fts", lance_dir=tmp_path / n / "lancedb"))
    monkeypatch.setattr(collections_mod, "load_all", lambda **kw: cols)
    s = sched.Scheduler(base_quantum_s=1.0)
    monkeypatch.setattr(sched, "_scheduler", s)
    node_state.set_worker_state("running")
    return cols, s


def test_a_collection_a_command_holds_is_not_maintained_though_it_is_not_paused(
        isolated_config, monkeypatch, tmp_path, node_runs):
    """The worker stands aside for a `hold` command that holds a collection's
    write lock (`_hold_locks`: "left to it, not run this round") — and the
    collection is NOT paused. The maintainer asked only "paused?", so it
    maintained it under the command's lock, and its connection made the
    manifest of a collection being made. It asks whether the node runs it."""
    cols, s = _maintainer_on(monkeypatch, tmp_path, ("a", "b"))
    calls: list[str] = []
    monkeypatch.setattr(worker_maintain, "_maintain_vector_index", lambda con, c: calls.append(c.name) or True)
    node_runs("b")                                   # `a`: a command has its lock
    for c in cols:
        s.demand(sched.RES_INDEX, c.name)
    maintainer = threading.Thread(target=worker_maintain._index_maintainer, daemon=True)
    maintainer.start()
    try:
        assert _wait(lambda: "b" in calls)
        time.sleep(0.4)
        assert "a" not in calls, "maintained under a command's lock"
        assert not (tmp_path / "a" / "manifest.db").exists(), "and nothing of it was opened"
    finally:
        _halt(maintainer)


def test_the_retirement_waits_for_the_maintainer_s_unit_and_no_other_begins(
        isolated_config, monkeypatch, tmp_path, node_runs):
    """`retire_collection` joined the collection's own threads and waited
    for nothing of the maintainer's: the lock went while it wrote. Its turn
    is a unit (registered, THEN asked): the retirement says the node no
    longer runs the collection, waits the unit out, and none begins after."""
    cols, s = _maintainer_on(monkeypatch, tmp_path)
    inside, leave, calls = threading.Event(), threading.Event(), []

    def maintain(con, c):
        calls.append(c.name)
        inside.set()
        leave.wait(10)
        return True
    monkeypatch.setattr(worker_maintain, "_maintain_vector_index", maintain)
    node_runs("a")
    s.demand(sched.RES_INDEX, "a")
    maintainer = threading.Thread(target=worker_maintain._index_maintainer, daemon=True)
    maintainer.start()
    try:
        assert inside.wait(10)
        assert at_work.at("a") == ["its index maintenance"]
        done = threading.Event()
        retiring = threading.Thread(target=lambda: (worker.retire_collection("a", timeout=10), done.set()),
                                    daemon=True)
        retiring.start()
        time.sleep(0.3)
        assert not done.is_set(), "the lock would have gone while the maintainer wrote"
        leave.set()
        assert done.wait(10) and at_work.at("a") == []
        s.demand(sched.RES_INDEX, "a")
        time.sleep(0.4)
        assert calls == ["a"], "no unit begins once the node let the collection go"
    finally:
        leave.set()
        _halt(maintainer)


def test_a_connection_the_maintainer_kept_is_good_for_one_holding(
        isolated_config, monkeypatch, tmp_path, node_runs):
    """The maintainer keeps a connection per collection across its cycles.
    While the node did not hold the collection a command may have replaced
    its manifest (a carry, a swap): the connection kept was to the file that
    left, and the maintenance read one collection's rows and wrote the
    other's indexes. Held anew, it is opened anew."""
    cols, s = _maintainer_on(monkeypatch, tmp_path)
    seen: list = []                              # the connections themselves: an id is reused
    monkeypatch.setattr(worker_maintain, "_maintain_vector_index", lambda con, c: seen.append(con) or True)
    node_runs("a")
    s.demand(sched.RES_INDEX, "a")
    maintainer = threading.Thread(target=worker_maintain._index_maintainer, daemon=True)
    maintainer.start()
    try:
        assert _wait(lambda: len(seen) >= 1)
        s.demand(sched.RES_INDEX, "a")
        assert _wait(lambda: len(seen) >= 2)
        assert seen[0] is seen[1], "one holding: one connection, the schema script run once"
        held = worker_shared._locks.pop("a")            # a command takes it, replaces its manifest...
        time.sleep(0.2)
        n = len(seen)
        node_runs("a")                           # ...and the node holds it again
        del held
        s.demand(sched.RES_INDEX, "a")
        assert _wait(lambda: len(seen) > n)
        assert seen[-1] is not seen[0], "the connection of the earlier holding was used again"
        import sqlite3
        with pytest.raises(sqlite3.ProgrammingError):
            seen[0].execute("SELECT 1")          # and that one was closed
    finally:
        _halt(maintainer)
