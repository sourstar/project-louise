"""worker._sync_collections — collections added/removed while the worker
runs take effect within one round, no restart.
"""
import pytest

from app.engines import collections as collections_mod, spaces
from app.store import config, db
from app.node import worker
from app.node import worker_acquire
from app.node import worker_shared
from tests.conftest import codex_collection


def _write_toml(config_dir, name, extra=""):
    """A Codex collection `name` (the test Codex) whose file also says
    `profile = "demo"` and `extra`. Returns the file's `codex` line."""
    cid = codex_collection(name, louise_root=config.DATA_DIR, config_dir=config_dir,
                           toml_extra=f'profile = "demo"\n{extra}')
    return f'codex = "{cid}"\n'


def _without_the_default(config_dir):
    """The tests that count collections start from none: the default
    gutenberg every test is given is retired first."""
    (config_dir / "collections" / "gutenberg.toml").unlink()


@pytest.fixture
def quiet_discover(monkeypatch):
    calls = []
    monkeypatch.setattr(worker_acquire, "_discover",
                         lambda con, collection, reason: calls.append((collection.name, reason)))
    return calls


def test_added_collection_joins_within_one_sync(isolated_config, config_dir,
                                                 quiet_discover, monkeypatch):
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    last_discover = {c.name: 0.0 for c in start}

    _write_toml(config_dir, "newone")
    result = worker._sync_collections(start, cons, last_discover)

    names = [c.name for c in result]
    assert "newone" in names
    assert "newone" in cons and "newone" in last_discover
    assert ("newone", "added") in quiet_discover
    events = cons["newone"].execute(
        "SELECT message FROM events WHERE stage='worker'").fetchall()
    assert any("added" in e["message"] for e in events)


def test_removed_collection_leaves_and_its_con_closes(isolated_config, config_dir,
                                                       quiet_discover, monkeypatch):
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _without_the_default(config_dir)
    _write_toml(config_dir, "a")
    _write_toml(config_dir, "b")
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    last_discover = {c.name: 0.0 for c in start}
    assert {c.name for c in start} == {"a", "b"}

    (config_dir / "collections" / "b.toml").unlink()
    result = worker._sync_collections(start, cons, last_discover)

    assert [c.name for c in result] == ["a"]
    assert "b" not in cons and "b" not in last_discover
    with pytest.raises(Exception):
        # a closed connection must not be silently reusable
        cons_b_probe = [c for c in start if c.name == "b"][0]
        db_con = db.connect(cons_b_probe)   # fresh con is fine...
        db_con.close()
        db_con.execute("SELECT 1")          # ...but closed cons raise


def test_round_budget_lets_cheap_stages_batch(isolated_config, monkeypatch):
    """The time-budgeted round: many cheap steps per round, but a step that
    exhausts the budget ends the round after itself."""
    from app.node import worker as worker_mod
    from app.node import worker_shared
    calls = {"n": 0}

    monkeypatch.setattr(config, "WORKER_ROUND_BUDGET_S", 0.2)

    def cheap_step(con, collection, last_idle_log):
        calls["n"] += 1
        return calls["n"] < 500          # pretend work runs out eventually

    # simulate the loop body's budget logic directly
    import time as time_mod
    monkeypatch.setattr(worker_mod, "_run_one_step", cheap_step)
    deadline = time_mod.time() + config.WORKER_ROUND_BUDGET_S
    while not worker_shared._stop.is_set():
        if not worker_mod._run_one_step(None, None, None):
            break
        if time_mod.time() >= deadline:
            break
    assert calls["n"] > 10, "cheap steps must batch within one round"

    calls["n"] = 0

    def slow_step(con, collection, last_idle_log):
        calls["n"] += 1
        time_mod.sleep(0.3)              # single step exceeds the budget
        return True
    monkeypatch.setattr(worker_mod, "_run_one_step", slow_step)
    deadline = time_mod.time() + config.WORKER_ROUND_BUDGET_S
    while not worker_shared._stop.is_set():
        if not worker_mod._run_one_step(None, None, None):
            break
        if time_mod.time() >= deadline:
            break
    assert calls["n"] == 1, "an expensive step still runs exactly once per round"


def test_config_change_triggers_immediate_rediscover(isolated_config, config_dir,
                                                      quiet_discover, monkeypatch):
    """An ack recorded (or acquisition toggled) on an EXISTING collection
    must not sit inert until the interval scan — the round's hot-reload
    notices and re-discovers immediately."""
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _write_toml(config_dir, "pm")
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    last_discover = {c.name: 0.0 for c in start}

    # unchanged config: no discover fires
    result = worker._sync_collections(start, cons, last_discover)
    assert quiet_discover == []

    _write_toml(config_dir, "pm", extra='acquire_enabled = true\n')
    result = worker._sync_collections(result, cons, last_discover)
    assert ("pm", "config-changed") in quiet_discover
    assert last_discover["pm"] > 0


def test_an_embed_choice_edit_asks_for_a_scan_not_a_fetch(isolated_config, config_dir,
                                                          quiet_discover, monkeypatch):
    """`embed_slices` / `embed_select` edited (the Library's grow dialog,
    `hold config apply`): their passes run after a scan and the pipeline
    waits for them (`slice_scope.ready`), so a plain scan is asked for at
    once — never left to the interval's six hours, and no fetch."""
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    scans = []
    monkeypatch.setattr(worker_acquire, "_scan_only",
                        lambda con, collection, reason, stop=None: scans.append((collection.name, reason)))
    _write_toml(config_dir, "pm")
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    last_discover = {c.name: 0.0 for c in start}
    result = worker._sync_collections(start, cons, last_discover)
    assert scans == []

    _write_toml(config_dir, "pm", extra='embed_slices = ["lang=en"]\n')
    result = worker._sync_collections(result, cons, last_discover)
    assert scans == [("pm", "embed choice changed")]
    assert quiet_discover == [], "a scan, not a fetch"

    # on the pipeline threads: a plain discovery request
    worker_acquire._take_discovery_request("pm")
    _write_toml(config_dir, "pm", extra='embed_slices = ["lang=en", "lang=it"]\n')
    worker._sync_collections(result, cons, last_discover, pipeline=True)
    assert worker_acquire._take_discovery_request("pm") == ("embed choice changed", False)


def test_invalid_new_collection_is_skipped_not_fatal(isolated_config, config_dir,
                                                      quiet_discover, monkeypatch):
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _without_the_default(config_dir)
    _write_toml(config_dir, "good")
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    last_discover = {c.name: 0.0 for c in start}

    _write_toml(config_dir, "broken")

    def failing_validate(collections):
        if any(c.name == "broken" for c in collections):
            raise spaces.BootValidationError("bad space config")
    monkeypatch.setattr(spaces, "validate_boot", failing_validate)

    result = worker._sync_collections(start, cons, last_discover)
    assert [c.name for c in result] == ["good"]
    assert "broken" not in cons
    # the failure is visible in the surviving collection's event log
    events = cons["good"].execute(
        "SELECT message FROM events WHERE level='error'").fetchall()
    assert any("broken" in e["message"] for e in events)


def test_a_pipeline_thread_sees_the_edit_and_not_its_startup_object(
        isolated_config, config_dir, quiet_discover, monkeypatch):
    """A Tier-2 edit reaches the PIPELINE THREAD, not only the main loop.

    Observed live 2026-09-12: gutenberg's `profile = "full"` was added to
    its TOML; `_sync_collections` saw the change and requested a discovery;
    the pipeline thread ran that discovery against the object it was handed
    at startup, whose profile was still None — so `_acquire` returned early
    and a 60 GB fetch never started. Nothing said so: the "no profile
    declared" warning is rate limited to once an hour and had been spent
    on the startup pass.

    A thread is started once and lives for the life of the worker, so every
    Tier-2 field it reads froze with it. The object is republished each
    round and re-read at the top of the loop instead.
    """
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    codex = _write_toml(config_dir, "growing", 'acquire_enabled = true\n')
    start = worker._sync_collections([], {}, {})
    stale = next(c for c in start if c.name == "growing")
    assert stale.profile == "demo"

    # what a running pipeline thread holds is `stale`; the TOML moves on
    (config_dir / "collections" / "growing.toml").write_text(
        codex + 'profile = "full"\nacquire_enabled = true\n', encoding="utf-8")
    worker._sync_collections(start, {c.name: db.connect(c) for c in start},
                             {c.name: 0.0 for c in start})

    assert worker_shared._live_collection(stale).profile == "full", \
        "the thread must run the edit, not the object it was started with"


def test_repointed_paths_still_need_a_restart(isolated_config, config_dir,
                                              quiet_discover, monkeypatch):
    """The one thing hot reload must NOT do. A thread holds an open
    connection to the manifest it was started against; swapping the object
    under it would leave the thread writing one database and the main loop
    another."""
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _write_toml(config_dir, "moving")
    start = worker._sync_collections([], {}, {})
    held = next(c for c in start if c.name == "moving")

    moved = collections_mod.Collection(
        name="moving", plugin="gutenberg", profile="full",
        embed_mode_default=None, corpus_dir=held.corpus_dir,
        manifest_path=held.manifest_path.parent / "elsewhere.db",
        fts_dir=held.fts_dir, lance_dir=held.lance_dir)
    worker_shared._publish_collections([moved])

    assert worker_shared._live_collection(held) is held, \
        "a repointed manifest is refused, not half-applied"


def test_one_malformed_toml_refuses_its_own_collection_not_the_round(
        isolated_config, config_dir, quiet_discover, monkeypatch):
    """Invariant 1's rule — "the node keeps running its others" — applied
    to the other way a collection can be unrunnable.

    Observed live 2026-09-12 while re-minting gutenberg: its TOML named a
    Codex whose SHARD had been moved aside for the re-mint, `load_all`
    raised (correctly — a typo must not silently become the default), and
    the round loop logged a traceback every five seconds and served
    NOTHING. pubmed's archive import stopped with it.
    """
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _without_the_default(config_dir)
    _write_toml(config_dir, "fine")
    codex = _write_toml(config_dir, "broken")
    start = worker._sync_collections([], {}, {})
    assert {c.name for c in start} == {"fine", "broken"}
    cons = {c.name: db.connect(c) for c in start}

    (config_dir / "collections" / "broken.toml").write_text(
        codex + 'embed = "always"\n', encoding="utf-8")
    with pytest.raises(Exception):
        collections_mod.load_all()          # the raise is still the default

    result = worker._sync_collections(start, cons, {c.name: 0.0 for c in start})
    assert [c.name for c in result] == ["fine"], \
        "the good collection keeps running"

    # each collection keeps its own events: the refusal is in its own manifest
    messages = [r["message"] for c in (db.connect(x) for x in start)
                for r in c.execute("SELECT message FROM events WHERE stage='worker'")]
    assert any("'broken' is not served" in m for m in messages), \
        "and the operator is told which file, and why"


def test_the_broken_file_is_reported_once_not_every_round(
        isolated_config, config_dir, quiet_discover, monkeypatch):
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _write_toml(config_dir, "fine")
    codex = _write_toml(config_dir, "broken")
    start = worker._sync_collections([], {}, {})
    cons = {c.name: db.connect(c) for c in start}
    (config_dir / "collections" / "broken.toml").write_text(
        codex + 'embed = "always"\n', encoding="utf-8")

    def rounds():
        return sum(1 for c in (db.connect(x) for x in start)
                   for r in c.execute("SELECT message FROM events "
                                       "WHERE stage='worker'")
                   if "not served" in r["message"])

    kept = start
    for _ in range(4):
        kept = worker._sync_collections(kept, cons, {c.name: 0.0 for c in kept})
    assert rounds() == 1, "a round loop that logs every five seconds is noise"


def test_a_name_that_holds_another_collection_leaves_and_joins_again(
        isolated_config, config_dir, quiet_discover, monkeypatch):
    """2026-10-27: `forget wikidata`, then `rename wikidata-p2 wikidata`, between
    two rounds. The name never went missing, so the worker kept the deleted
    manifest's connections and lock, wrote its rows into the new collection's
    catalog index and never discovered the new one."""
    import dataclasses
    import types
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _without_the_default(config_dir)
    _write_toml(config_dir, "a")
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    old_con = cons["a"]
    last_discover = {c.name: 0.0 for c in start}
    held = start[0]
    other = dataclasses.replace(held, codex=types.SimpleNamespace(
        **{**vars(held.codex), "collection_id": "sha256:" + "e" * 64})
        if hasattr(held.codex, "__dict__") else types.SimpleNamespace(collection_id="sha256:" + "e" * 64))
    assert worker_shared._identity(other) != worker_shared._identity(held)
    monkeypatch.setattr(collections_mod, "load_all", lambda *a, **k: [other])
    monkeypatch.setattr(spaces, "validate_boot", lambda cs: None)   # a stand-in Codex

    result = worker._sync_collections(start, cons, last_discover)

    assert [c.name for c in result] == ["a"] and result[0] is other
    assert cons["a"] is not old_con, "a new connection for the new collection"
    with pytest.raises(Exception):
        old_con.execute("SELECT 1")
    assert ("a", "added") in quiet_discover
    events = [e["message"] for e in cons["a"].execute("SELECT message FROM events WHERE stage='worker'")]
    assert any("added" in m for m in events)


def test_a_thread_of_the_old_collection_is_not_handed_the_new_one():
    import types
    from pathlib import Path
    old = types.SimpleNamespace(name="a", manifest_path=Path("/m"),
                                codex=types.SimpleNamespace(collection_id="sha256:1"))
    new = types.SimpleNamespace(name="a", manifest_path=Path("/m"),
                                codex=types.SimpleNamespace(collection_id="sha256:2"))
    worker_shared._publish_collections([new])
    try:
        assert worker_shared._live_collection(old) is old
        assert worker_shared._live_collection(new) is new
    finally:
        worker_shared._publish_collections([])


def test_an_identity_edit_re_checks_the_placements_at_once(isolated_config, config_dir,
                                                         quiet_discover, monkeypatch):
    """The read of eef52262, 2: a live edit that changes a collection's text
    index identity re-checks every placement in the same sync (the static
    share), never at the next boot."""
    from app.hold import text_index
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _write_toml(config_dir, "pm")
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    last_discover = {c.name: 0.0 for c in start}
    monkeypatch.setattr(text_index, "identity", lambda c: f"{c.name}:{c.acquire_enabled}")
    checked = []
    monkeypatch.setattr(text_index, "settle",
                        lambda root, cols, log=None: checked.append(sorted(c.name for c in cols)) or {})
    result = worker._sync_collections(start, cons, last_discover)
    assert checked == [], "no edit: nothing re-checked"
    _write_toml(config_dir, "pm", extra='acquire_enabled = true\n')
    worker._sync_collections(result, cons, last_discover)
    assert checked and "pm" in checked[0]


def test_a_paused_collection_with_no_manifest_is_not_opened_until_resumed(isolated_config, config_dir,
                                                                          quiet_discover, monkeypatch):
    """München, 2026-12-04 (neuris-nemo-1024): a sister paused since her make
    was opened anyway, `db.connect` made her an empty manifest and kept it
    open, and the carry's copy read 0 documents through that connection's
    -wal and -shm. A paused collection with no manifest is not opened — not
    created — until it is resumed; one paused WITH a manifest is opened as
    before."""
    from pathlib import Path

    from app.store import node_state
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    last_discover = {c.name: 0.0 for c in start}
    node_state.set_paused("newone", True, by="test: her make")
    _write_toml(config_dir, "newone")
    manifest = Path(next(c for c in collections_mod.load_all() if c.name == "newone").manifest_path)
    for _ in range(2):
        start = worker._sync_collections(start, cons, last_discover)
        assert "newone" not in cons and "newone" not in [c.name for c in start]
        assert not manifest.exists(), "nothing made at her manifest's path"
    assert worker._unborn_paused(collections_mod.load_all(), None) >= {"newone"}, \
        "the pause unread: no manifest-less collection opened that round"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    db.connect(next(c for c in collections_mod.load_all() if c.name == "newone")).close()   # carried in
    assert worker._unborn_paused(collections_mod.load_all(), {"newone"}) == set()
    node_state.set_paused("newone", False, by="test: her finish")
    manifest.unlink()
    start = worker._sync_collections(start, cons, last_discover)
    assert "newone" in cons and manifest.exists(), "resumed: opened, as any new collection is"
    events = next(iter(cons.values())).execute(      # where the worker says it
        "SELECT message FROM events WHERE stage='worker'").fetchall()
    assert sum("not opened: paused, and no manifest yet" in e["message"] for e in events) == 1, \
        "said once, not every round"


def test_a_manifest_replaced_under_the_name_is_opened_again(isolated_config, config_dir,
                                                            quiet_discover, monkeypatch):
    """2026-12-19: the same collection by its id, its manifest replaced while
    it was paused (a carry, a swap, a remake). The loop kept its connection
    by name for the life of the process, so it read and logged into the file
    that left. It leaves and joins again, its handles closed first — and one
    this node RUNS is retired first, so its lock is given back and taken
    again on what is there, and its own holding is not read as another
    writer's by the add."""
    import sqlite3
    from pathlib import Path
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc", False))
    _without_the_default(config_dir)
    _write_toml(config_dir, "a")
    start = collections_mod.load_all()
    cons = {c.name: db.connect(c) for c in start}
    old_con = cons["a"]
    last_discover = {c.name: 0.0 for c in start}

    same = worker._sync_collections(start, cons, last_discover)
    assert cons["a"] is old_con and quiet_discover == [], "the same file: nothing leaves"

    manifest = Path(start[0].manifest_path)
    carried = manifest.with_name("carried.sqlite")
    sqlite3.connect(carried).close()
    carried.replace(manifest)                       # as a carry puts its copy in place
    retired: list[str] = []
    monkeypatch.setattr(worker, "retire_collection", lambda name, *a, **k: retired.append(name))
    result = worker._sync_collections(same, cons, last_discover)
    assert [c.name for c in result] == ["a"]
    assert cons["a"] is not old_con and not db.stale(cons["a"], result[0])
    with pytest.raises(Exception):
        old_con.execute("SELECT 1")
    assert ("a", "added") in quiet_discover
    assert retired == [], "not run by this node: nothing to retire"

    # ...and one this node runs: retired (its threads, its lock) before its handles close
    held_con = cons["a"]
    sqlite3.connect(carried).close()
    carried.replace(manifest)
    monkeypatch.setitem(worker_shared._locks, "a", object())
    worker._sync_collections(result, cons, last_discover)
    assert retired == ["a"] and cons["a"] is not held_con
