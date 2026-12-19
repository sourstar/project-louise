"""tests/share/test_intake_switches.py — A SWITCH THROWN WHILE A BEAT RUNS.

The intake from peers read the node's mode, the collection's pause and its
freeze once, at the beat's start, and in flight only the process's stop. A
beat is as long as what it fetches, so a collection paused or frozen
meanwhile was filled to the beat's end, and its retirement — one thread for
every collection, nothing of this one's to join — answered the pause while a
bundle was still being written. 07 §7.3: a fetch already running ends at its
unit; a pause waits for it (2026-12-18).
"""
import threading
import time

import pytest

from app.hold import copy_state
from app.store import db
from app.engines import licensing
from app.share import accept, attest, peers, transport
from tests.deposit.test_deposit_identity import node  # noqa: F401
from tests.share.test_accept import C
from tests.share.test_messages import PEER_KEY, a_shard


class Switches:
    """What the worker hands the intake (`worker._intake_stop`): one stop per
    collection, set when one of its switches is thrown."""
    def __init__(self) -> None:
        self.events: dict[str, threading.Event] = {}
        self.asked: list[str] = []

    def __call__(self, name: str) -> threading.Event:
        self.asked.append(name)
        return self.events.setdefault(name, threading.Event())


@pytest.fixture
def quiet(monkeypatch):
    """`accept.beat` with everything but its bundle events stubbed."""
    for fn in ("codexes", "flags", "reproduce_forgeries", "reproduce_claims", "newer_snapshots"):
        monkeypatch.setattr(accept, fn, lambda *a, **k: {})
    from app.share import deprecate, withdraw
    monkeypatch.setattr(withdraw, "drop_withdrawn", lambda *a, **k: {"dropped": [], "not_the_producer": []})
    monkeypatch.setattr(deprecate, "expire", lambda *a, **k: {"expired": []})
    monkeypatch.setattr(copy_state, "of", lambda collection: copy_state.ALWAYS_IN_USE)
    monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: "acknowledged")
    monkeypatch.setattr(transport, "hints_for", lambda *a, **k: [])
    monkeypatch.setattr(accept, "from_digests", lambda *a, **k: {"accepted": 0, "refused": 0, "held": 0,
                                                                 "offered": 0})


def _events(monkeypatch, codex, n: int) -> list[str]:
    evs = [{"id": f"b{i}", "envelope": {"body": {"payload": {"collection": codex.collection_id,
                                                              "bundle_id": "sha256:" + f"{i:x}" * 64}}}}
           for i in range(1, n + 1)]
    monkeypatch.setattr(accept, "pending", lambda con, type_="bundle": evs if type_ == "bundle" else [])
    acted: list[str] = []
    monkeypatch.setattr(attest, "mark_acted", lambda con, ev_id: acted.append(ev_id))
    return acted


# ---- the stop one collection's intake ends at ------------------------------

def test_without_the_worker_s_switches_the_stop_is_the_process_s():
    stop = threading.Event()
    assert transport.stop_of(stop, None, "g") is stop and transport.stop_of(None, None, "g") is None
    assert transport.switched_off(stop, None, "g") is False


def test_a_collection_s_stop_is_its_own_and_the_process_stopping_is_not_a_switch():
    stop, switches = threading.Event(), Switches()
    assert transport.stop_of(stop, switches, "g") is switches.events["g"]
    assert transport.switched_off(stop, switches, "g") is False
    switches.events["g"].set()
    assert transport.switched_off(stop, switches, "g") is True
    assert transport.switched_off(stop, switches, "other") is False, "the others go on"
    stop.set()
    assert transport.switched_off(stop, switches, "g") is False, "the process stops: the beat ends, nothing is skipped"


def test_switches_that_cannot_be_asked_leave_the_process_s_stop():
    stop = threading.Event()

    def broken(name):
        raise RuntimeError("no events yet")
    assert transport.stop_of(stop, broken, "g") is stop


# ---- bundles ----------------------------------------------------------------

def test_a_collection_paused_while_its_bundles_are_taken_takes_no_other_and_they_wait_unacted(node, quiet,  # noqa: F811
                                                                                             monkeypatch):
    codex, name, d, first = a_shard(node)
    c = C(name, codex)
    acted = _events(monkeypatch, codex, 3)
    switches = Switches()
    took: list[tuple[str, object]] = []

    def take(root, name_, codex_, payload, *, stop=None, **kw):
        took.append((payload["bundle_id"][7:8], stop))
        if len(took) == 1:
            switches.events[name_].set()             # the pause, thrown while the first bundle is taken in
        return {"outcome": "accepted"}
    monkeypatch.setattr(accept, "take", take)
    ncon = peers.connect()
    kw = dict(session_factory=lambda: None, root=node, now=time.time(), stop=threading.Event())
    out = accept.beat([c], {name: object()}, ncon, stop_for=switches, **kw)
    assert [b for b, _ in took] == ["1"], "the one in flight is its unit; the two after it are not started"
    assert took[0][1] is switches.events[name], "the bundle's fetch ends at the collection's own stop"
    assert acted == ["b1"] and out["accepted"] == 1 and out["deferred"] == 2, "left unacted, as a freeze leaves them"
    switches.events[name].clear()                    # resumed
    out = accept.beat([c], {name: object()}, ncon, stop_for=switches, **kw)
    assert [b for b, _ in took] == ["1", "1", "2", "3"] and out["accepted"] == 3
    ncon.close()


def test_a_bundle_s_fetch_its_collection_s_switch_ended_leaves_the_other_collections_their_turn(node, quiet,  # noqa: F811
                                                                                                monkeypatch):
    codex, name, d, first = a_shard(node)
    c = C(name, codex)
    acted = _events(monkeypatch, codex, 2)
    switches, process = Switches(), threading.Event()
    calls: list[str] = []

    def take(root, name_, codex_, payload, *, stop=None, **kw):
        calls.append(payload["bundle_id"][7:8])
        if len(calls) == 1:
            switches.events[name_].set()
            raise transport.TransferAborted("stopped with 10/100 bytes of vectors.parquet")
        return {"outcome": "accepted"}
    monkeypatch.setattr(accept, "take", take)
    ncon = peers.connect()
    kw = dict(session_factory=lambda: None, root=node, now=time.time())
    out = accept.beat([c], {name: object()}, ncon, stop=process, stop_for=switches, **kw)
    assert calls == ["1"] and acted == [] and out["deferred"] == 2, "ended at its unit, both left unacted"
    # the PROCESS stopping is the old path: the loop ends, staging kept
    switches.events[name].clear()
    calls.clear()

    def take_then_stop(root, name_, codex_, payload, *, stop=None, **kw):
        calls.append(payload["bundle_id"][7:8])
        process.set()
        raise transport.TransferAborted("stopped")
    monkeypatch.setattr(accept, "take", take_then_stop)
    out = accept.beat([c], {name: object()}, ncon, stop=process, stop_for=switches, **kw)
    assert calls == ["1"] and out["deferred"] == 0
    ncon.close()


def test_the_digests_offers_end_at_the_collection_s_stop_too(node, monkeypatch):  # noqa: F811
    codex, name, d, first = a_shard(node)
    a, b = C(name, codex), C("other", codex)
    offers = [({"bundle_id": "sha256:" + f"{i:x}" * 64}, []) for i in (1, 2)]
    monkeypatch.setattr(accept, "listed_bundles", lambda *args, **k: [(dict(p), list(h)) for p, h in offers])
    monkeypatch.setattr(accept, "_digests_read", None)
    monkeypatch.setattr(accept, "_digest_backoff", {})
    monkeypatch.setattr(transport, "hints_for", lambda *args, **k: [])
    from app.share import deprecate, withdraw
    monkeypatch.setattr(withdraw, "withdrawn", lambda *args, **k: set())
    monkeypatch.setattr(deprecate, "deprecated", lambda *args, **k: {})
    switches = Switches()
    took: list[tuple[str, str]] = []

    def take(root, name_, codex_, payload, *, stop=None, **kw):
        took.append((name_, payload["bundle_id"][7:8]))
        assert stop is switches.events[name_]
        if name_ == name:
            switches.events[name_].set()             # frozen while its first offered bundle is taken in
        return {"outcome": "accepted"}
    monkeypatch.setattr(accept, "take", take)
    ncon = peers.connect()
    got = accept.from_digests([a, b], {name: object(), "other": object()}, ncon, session_factory=lambda: None,
                              root=node, usable=lambda c_: True, now=time.time(), force=True,
                              stop=threading.Event(), stop_for=switches)
    assert took == [(name, "1"), ("other", "1"), ("other", "2")], "its second offer waits; the other is served"
    assert got["accepted"] == 3
    ncon.close()


# ---- the pause waits for the unit -------------------------------------------

def test_a_retirement_waits_for_the_unit_the_intake_is_in():
    """`worker.retire_collection` asks `wait_out` before the lock goes."""
    assert transport.wait_out("g", 0.0) is True, "nothing at work: no wait"
    inside, leave = threading.Event(), threading.Event()

    def unit():
        with transport.working("g"):
            with transport.working("g"):             # a withdrawal inside a beat's step: counted, not a flag
                pass
            inside.set()
            leave.wait(5)
    t = threading.Thread(target=unit, daemon=True)
    t.start()
    assert inside.wait(5)
    assert transport.wait_out("other", 0.0) is True, "another collection's unit holds nobody"
    t0 = time.monotonic()
    assert transport.wait_out("g", 0.2) is False and time.monotonic() - t0 >= 0.2, "bounded"
    threading.Timer(0.1, leave.set).start()
    assert transport.wait_out("g", 5.0) is True
    t.join(5)
    assert transport._at_work == {}


def test_a_unit_that_raises_is_not_left_at_work():
    with pytest.raises(ValueError):
        with transport.working("g"):
            raise ValueError("forged")
    assert transport.wait_out("g", 0.0) is True


def test_the_bundle_being_taken_in_is_at_work_for_its_collection(node, quiet, monkeypatch):  # noqa: F811
    codex, name, d, first = a_shard(node)
    c = C(name, codex)
    _events(monkeypatch, codex, 1)
    seen: list[bool] = []
    monkeypatch.setattr(accept, "take", lambda *a, **k: seen.append(transport.wait_out(name, 0.0)) or
                        {"outcome": "accepted"})
    ncon = peers.connect()
    accept.beat([c], {name: object()}, ncon, session_factory=lambda: None, root=node, now=time.time())
    assert seen == [False] and transport.wait_out(name, 0.0) is True
    ncon.close()


# ---- members ----------------------------------------------------------------

def test_a_collection_frozen_while_its_members_are_fetched_ends_at_its_unit_and_is_not_asked_again(node,  # noqa: F811
                                                                                                    monkeypatch):
    pytest.importorskip("libtorrent")
    from app.engines import collections as collections_mod
    from app.node import node_create
    from tests.share.test_seeder import a_shared_collection
    c, codex, snap, d, files = a_shared_collection(node, monkeypatch)
    node_create._set_held_selection(collections_mod.config_toml_path(c.name), "all", ("records",))
    c = collections_mod.by_name(c.name)
    for name in ("_complete", "_next_try", "_tried_hints"):
        monkeypatch.setattr(transport, name, {})
    for p in (d / "records").rglob("*.jsonl.zst"):
        p.unlink()
    switches = Switches()
    fetched: list[tuple[str, object, bool]] = []
    handed: list[object] = []

    def fetch_members(root, name, codex_, *, stop=None, **kw):
        fetched.append((name, stop, not transport.wait_out(name, 0.0)))
        switches.events[name].set()                  # the freeze, thrown while its members are fetched
        return {"errors": [], "promoted": [], "missing": 1, "stopped": True, "deferred": []}
    monkeypatch.setattr(transport, "fetch_members", fetch_members)
    monkeypatch.setattr("app.share.accept.beat", lambda cols, *a, **k: handed.append(k.get("stop_for")) or {})
    monkeypatch.setattr("app.share.accept.newer_from_digests",
                        lambda root, cols, con, **k: handed.append(k.get("stop_for")) or {})
    con, ncon, said = db.connect(c), peers.connect(), []
    kw = dict(worker_state="running", session_factory=lambda: None, root=node, log=said.append,
              stop=threading.Event(), stop_for=switches)
    transport.beat([c], {c.name: con}, ncon, now=1000.0, **kw)
    assert fetched == [(c.name, switches.events[c.name], True)], \
        "fetched under the collection's own stop, and at work for it meanwhile"
    assert any("the fetch ended at its unit, staging kept" in s for s in said), said
    assert handed == [switches, switches], "the snapshots' pull and the bundles' beat are handed the same switches"
    transport.beat([c], {c.name: con}, ncon, now=2000.0, **kw)
    assert len(fetched) == 1, "still switched off: nothing is asked for it"
    switches.events[c.name].clear()
    transport.beat([c], {c.name: con}, ncon, now=3000.0, **kw)
    assert len(fetched) == 2, "lifted: it resumes"
    con.close()
    ncon.close()


# ---- the worker's side ------------------------------------------------------

def test_the_worker_s_intake_stop_is_the_mode_the_pause_the_retirement_and_the_freeze(monkeypatch):
    from app.node import worker
    from app.node import worker_acquire
    from app.node import worker_shared
    name = "intake-switches"
    for d in (worker_acquire._own_pauses, worker_acquire._gone):
        monkeypatch.setitem(d, name, threading.Event())
    monkeypatch.setattr(worker_shared, "_frozen_events", {name: threading.Event()})
    monkeypatch.setattr(worker_shared, "_paused", threading.Event())
    monkeypatch.setattr(worker_shared, "_stop", threading.Event())
    assert worker._intake_stop(name).is_set() is False
    for ev in (worker_acquire._own_pause_event(name), worker_acquire._gone_event(name), worker_acquire._frozen_event(name),
               worker_shared._paused, worker_shared._stop):
        ev.set()
        assert worker._intake_stop(name).is_set() is True
        assert worker._intake_stop("another").is_set() is (ev in (worker_shared._paused, worker_shared._stop))
        ev.clear()
    assert worker_shared._acquire_off_event(name) not in worker._intake_stop(name)._events, \
        "`acquire_enabled = false` is of the ORIGIN: peers' members and bundles still arrive (07 §7.3)"


def test_a_collection_s_retirement_waits_for_the_intake_s_unit_bounded_and_says_so(isolated_config,
                                                                                    monkeypatch, capsys):
    """One wait for everything that writes into the collection from a thread
    that is not its own (app/store/at_work.py), and what is still at work is named."""
    from app.store import at_work
    from app.node import worker
    asked: list[tuple[str, float]] = []
    real = at_work.wait_out
    monkeypatch.setattr(at_work, "wait_out", lambda name, timeout: asked.append((name, timeout)) or real(name, timeout))
    worker.retire_collection("gutenberg", timeout=0.5)
    assert [n for n, _ in asked] == ["gutenberg"] and 0.0 <= asked[0][1] <= 0.5
    assert "still in a unit" not in capsys.readouterr().out
    release, entered = threading.Event(), threading.Event()

    def a_long_unit() -> None:
        with transport.working("gutenberg"):
            entered.set()
            release.wait(10)
    t = threading.Thread(target=a_long_unit, daemon=True)
    t.start()
    assert entered.wait(5)
    try:
        t0 = time.monotonic()
        worker.retire_collection("gutenberg", timeout=0.3)
        assert 0.25 <= time.monotonic() - t0 < 5.0, "waited for, and bounded"
        assert "gutenberg: its intake from peers is still in a unit after the retirement's bound" \
            in capsys.readouterr().out
    finally:
        release.set()
        t.join(5)
    assert at_work.wait_out("gutenberg", 1.0) is True


# ---- enter, then ask; and the two switches that say a collection LEAVES --------

def test_a_unit_of_the_intake_is_at_work_before_its_collection_s_stop_is_asked():
    """The retirement sets the stop and THEN waits for what is at work
    (app/store/at_work.py). A unit that asked first and went to work after began
    behind the wait's back."""
    from app.store import at_work
    seen = []

    class Asked:
        def is_set(self) -> bool:
            seen.append(at_work.at("g"))
            return True
    with transport.unit(threading.Event(), lambda name: Asked(), "g") as on:
        assert on is False, "switched off: the caller begins nothing"
    assert seen and all(s == [transport.INTAKE] for s in seen)
    with transport.unit(threading.Event(), None, "g") as on:
        assert on is True and transport.wait_out("g", 0.0) is False
    assert transport.wait_out("g", 0.0) is True


def test_leaving_is_the_pause_and_the_retirement_and_never_the_freeze(monkeypatch):
    from app.node import worker
    from app.node import worker_acquire
    from app.node import worker_shared
    name = "intake-leaves"
    for d in (worker_acquire._own_pauses, worker_acquire._gone):
        monkeypatch.setitem(d, name, threading.Event())
    monkeypatch.setattr(worker_shared, "_frozen_events", {name: threading.Event()})
    monkeypatch.setattr(worker_shared, "_paused", threading.Event())
    monkeypatch.setattr(worker_shared, "_stop", threading.Event())
    assert transport.left(worker._intake_stop, name) is False
    assert transport.left(None, name) is False, "without the worker's word nothing has left"
    for ev, leaves in ((worker_acquire._own_pause_event(name), True), (worker_acquire._gone_event(name), True),
                       (worker_acquire._frozen_event(name), False), (worker_shared._paused, False)):
        ev.set()
        assert transport.left(worker._intake_stop, name) is leaves
        assert worker._intake_stop(name).is_set() is True
        ev.clear()

    def broken(name):
        raise RuntimeError("no")
    assert transport.left(broken, name) is False


@pytest.mark.parametrize("switch, applied", [("frozen", True), ("left", False)])
def test_a_withdrawal_is_applied_under_a_freeze_and_not_begun_for_a_collection_that_left(node, quiet,  # noqa: F811
                                                                                        monkeypatch, switch,
                                                                                        applied):
    """A frozen node must not keep serving a bundle its producer disowned
    (docs/notes/collection-freeze.md §1); a collection being paused or
    forgotten begins nothing — its retirement waits only for what is
    already at work."""
    from app.share import deprecate, withdraw
    codex, name, d, first = a_shard(node)
    _events(monkeypatch, codex, 0)
    begun = []
    monkeypatch.setattr(withdraw, "drop_withdrawn", lambda *a, **k: begun.append("withdraw")
                        or {"dropped": [], "not_the_producer": []})
    monkeypatch.setattr(deprecate, "expire", lambda *a, **k: begun.append("expire") or {"expired": []})

    class Stop:
        def __init__(self, on: bool, leaves: bool) -> None:
            self._on = on
            self.leaves = threading.Event()
            if leaves:
                self.leaves.set()

        def is_set(self) -> bool:
            return self._on
    stop_for = lambda n: Stop(True, switch == "left")  # noqa: E731
    ncon = peers.connect()
    accept.beat([C(name, codex)], {name: object()}, ncon, session_factory=lambda: None, root=node,
                now=time.time(), stop=threading.Event(),
                frozen=frozenset({name}) if switch == "frozen" else frozenset(), stop_for=stop_for)
    ncon.close()
    assert begun == (["withdraw", "expire"] if applied else [])
    assert transport.wait_out(name, 0.0) is True
