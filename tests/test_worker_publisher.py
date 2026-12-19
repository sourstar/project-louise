"""The worker's publisher (app/node/worker.py `_publisher`; 07 §7.8, 2026-10-19):
where the mode embeds, every SHARED collection this worker runs gets a
publish-only contribute pass — the open parts whose vectors the node
holds, bundled and announced, whatever its embed mode says — one
collection at a time, bounded by a budget and resumable. Until then publishing was the
`share contribute` command's alone, which cannot run while the worker
holds the collection's lock, so a node published only paused."""
import time
from dataclasses import replace

from app.engines import collections as collections_mod, encoder_use
from app.store import db, identity, node_state
from app.node import worker
from app.node import worker_publish
from app.node import worker_shared
from app.bundles import keys as node_keys
from app.hold import land as landing, records as rec, vectors_build as vb
from app.share import peers
from tests.share.test_contribute import OURS, OUR_KEY, PEER, attested, ready  # noqa: F401


def _set_mode(local, mode: str) -> None:
    """The file's mode as the worker applies it to the runtime scope at boot
    (invariant 10, `_apply_tier2_embed_mode`): the beat reads the scope."""
    con = db.connect(local)
    scope = db.get_scope(con)
    scope["embed_mode"] = mode
    db.set_scope(con, scope)
    con.close()


def _running(ready, monkeypatch, *, mode="p2p", share=True, node_mode="running"):
    root, snapshot, codex, kw = ready
    for check, key in (("roots", OURS), ("chunks", OURS), ("records-vs-origin", PEER)):
        attested(root, codex, snapshot, check=check, key=key)
    local = replace(rec.local_collection(root, "gutenberg", codex), embed_mode_default=mode, share=share)
    _set_mode(local, mode)
    monkeypatch.setenv("LOUISE_ROOT", str(root.parent))
    monkeypatch.setattr(collections_mod, "load_all", lambda *a, **k: [local])
    monkeypatch.setattr(collections_mod, "recipe_for", lambda c: object())
    monkeypatch.setattr(encoder_use, "callables", lambda codex_, recipe, **k: (kw["embed"], None))
    monkeypatch.setattr(node_keys, "load_signing_key", lambda *a, **k: OURS)
    monkeypatch.setattr(identity, "own", lambda: OUR_KEY)
    # this peer with a benchmark for the space and no neighbour: it leads every open part
    from app.share import coverage as cov, rendezvous
    monkeypatch.setattr(cov, "live_peers", lambda codex_, node_con, **k: [rendezvous.Peer(OUR_KEY, 1000.0)])
    node_state.set_worker_state(node_mode)
    worker_shared._locks.clear()
    worker_shared._locks["gutenberg"] = object()
    worker_publish._publish_state.clear()
    worker_publish._publish_said.clear()
    return root, snapshot, codex, kw, local


def test_the_beat_publishes_what_the_embed_stage_finished_and_only_under_p2p(ready, monkeypatch):
    root, snapshot, codex, kw, local = _running(ready, monkeypatch)
    shards = [f"{s.slice}/{s.n:05d}" for s in snapshot.shards]
    vb.build(codex, shards=[snapshot.shards[0]],
             records_for=lambda s: landing.records_for(root, "gutenberg", snapshot, f"{s.slice}/{s.n:05d}", None),
             vectors_for=kw["vectors_for"], embed=kw["embed"], write=kw["write"], batch=2)
    try:
        done = worker_publish._publisher_beat()
        assert list(done) == ["gutenberg"]
        out = done["gutenberg"]
        assert out["built"] == 0 and out["held"] == [shards[0]] and out["awaiting"] == shards[1:]
        assert out["events"] == 1, "share = true and the mode seeds: announced"
        with peers.connect() as node_con:      # the node's store under LOUISE_ROOT, as the worker opens it
            assert len(peers.to_forward(node_con)) == 1
        state = worker_publish._publish_state["gutenberg"]
        assert (state["bundled"], state["awaiting"], state["announced"], state["interrupted"]) == (1, len(shards) - 1, 1, False)
        # the same summary in the node's store, where `node show` reads it from another process
        from app.node import node_show
        shown = node_show.show()["publish"]
        assert shown["gutenberg"]["bundled"] == 1 and shown["gutenberg"]["announced"] == 1
        events = [r["message"] for r in db.connect(local).execute(
            "SELECT message FROM events WHERE message LIKE '%publish:%' ORDER BY id")]
        assert any("1 part(s) bundled from vectors held here" in m for m in events), events
        # whatever `embed` says, a shared collection's held vectors are published (07 §7.8:
        # share = every embedding it holds, as bundles): under all local or on-demand the
        # pass finds the first part closed by its bundle and nothing new to bundle
        for mode in ("all", "lazy", "off"):
            _set_mode(local, mode)
            again = worker_publish._publisher_beat()
            assert list(again) == ["gutenberg"] and again["gutenberg"]["bundles"] == [], mode
        _set_mode(local, "p2p")
        # not shared: nothing leaves (04 §4.2)
        monkeypatch.setattr(collections_mod, "load_all", lambda *a, **k: [replace(local, share=False)])
        assert worker_publish._publisher_beat() == {}
        monkeypatch.setattr(collections_mod, "load_all", lambda *a, **k: [local])
        # a mode that does not embed publishes nothing
        node_state.set_worker_state("seed-only")
        assert worker_publish._publisher_beat() == {}
        # a collection this worker does not run (another writer holds it) is left alone
        node_state.set_worker_state("running")
        worker_shared._locks.clear()
        assert worker_publish._publisher_beat() == {}
    finally:
        worker_shared._locks.clear()


def test_a_pass_yields_at_its_budget_and_a_refusal_is_said_once(ready, monkeypatch):
    root, snapshot, codex, kw, local = _running(ready, monkeypatch)
    vb.build(codex, shards=list(snapshot.shards),
             records_for=lambda s: landing.records_for(root, "gutenberg", snapshot, f"{s.slice}/{s.n:05d}", None),
             vectors_for=kw["vectors_for"], embed=kw["embed"], write=kw["write"], batch=2)
    try:
        # a budget already spent: the pass stops before its first shard and says so
        done = worker_publish._publisher_beat(budget_s=-1.0)
        assert done["gutenberg"]["interrupted"] is True and done["gutenberg"]["bundles"] == []
        assert worker_publish._publish_state["gutenberg"]["interrupted"] is True
        # the next beat resumes and finishes
        done = worker_publish._publisher_beat()
        assert len(done["gutenberg"]["accepted"]) == len(snapshot.shards)
        # a refusal (no attestation of a check) is one log line, not one a beat
        from app.share import contribute
        monkeypatch.setattr(contribute, "preconditions", lambda *a, **k: ["roots: not attested"])
        worker_publish._publisher_beat()
        worker_publish._publisher_beat()
        rows = [r["message"] for r in db.connect(local).execute(
            "SELECT message FROM events WHERE message LIKE '%not this beat%'")]
        assert len(rows) == 1 and "roots: not attested" in rows[0]
    finally:
        worker_shared._locks.clear()


def test_the_deadline_stop_is_a_stop(monkeypatch):
    import threading
    ev = threading.Event()
    u = worker_publish._Until(time.monotonic() + 60, ev)
    assert not u.is_set()
    ev.set()
    assert u.is_set()
    assert worker_publish._Until(time.monotonic() - 1, threading.Event()).is_set()


def test_a_pass_stops_when_the_mode_stops_embedding(monkeypatch):
    """München, 2026-10-23: the publisher asked the mode once, at its beat's
    start; a pass begun before the operator's seed-only embedded with pubmed's
    encoder 38 minutes into it, into the card the operator had asked for.
    The pass now asks between units whether it may go on."""
    import threading
    monkeypatch.setattr(worker_publish._Until, "STILL_S", 0.0)
    mode = ["running"]
    u = worker_publish._Until(time.monotonic() + 3600, threading.Event(), lambda: mode[0] == "running")
    assert not u.is_set()
    mode[0] = "seed-only"
    assert u.is_set(), "seed-only: the pass yields at its next unit"
    broken = worker_publish._Until(time.monotonic() + 3600, threading.Event(),
                           lambda: (_ for _ in ()).throw(OSError("node.sqlite")))
    assert broken.is_set(), "a mode that cannot be read runs nothing"


def test_the_beat_gives_its_pass_the_mode_and_the_pause(monkeypatch):
    from types import SimpleNamespace
    from app.store import node_state
    seen = {}

    def fake_pass(c, codex, con, *, stop, log):
        seen["still"] = stop.still
        return {}
    monkeypatch.setattr(worker_publish, "_publish_pass", fake_pass)
    c = SimpleNamespace(name="pubmed", codex=SimpleNamespace(privacy="public"), share=True)
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [c])
    monkeypatch.setattr(worker.db, "connect", lambda c: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(worker_shared, "_locks", {"pubmed": object()})
    state = {"mode": "running", "paused": set()}
    monkeypatch.setattr(node_state, "worker_state", lambda *a: state["mode"])
    monkeypatch.setattr(node_state, "paused_collections", lambda *a: state["paused"])
    monkeypatch.setattr(node_state, "connect", lambda: (_ for _ in ()).throw(OSError("telemetry")))
    worker_publish._publisher_beat()
    still = seen["still"]
    assert still()
    state["paused"] = {"pubmed"}
    assert not still()
    state["paused"], state["mode"] = set(), "seed-only"
    assert not still()


def test_a_pass_is_a_unit_the_retirement_waits_for_and_ends_at_its_next_ask(monkeypatch):
    """The beat asked "does the worker hold its lock?" once, before a pass
    that lasts up to its budget, and the retirement — a pause, a forget —
    waited for nothing of the publisher's thread: the lock went while the
    pass bundled into the collection. The pass is a unit (app/store/at_work.py):
    registered, THEN asked; its stop reads that the node let the collection
    go; and the retirement waits it out."""
    import threading
    from types import SimpleNamespace
    from app.store import at_work, node_state
    inside, leave, seen = threading.Event(), threading.Event(), {}

    def a_pass(c, codex, con, *, stop, log):
        seen["at"] = at_work.at(c.name)
        seen["still"] = stop.still
        inside.set()
        leave.wait(10)
        seen["still_after"] = stop.still()
        return {}
    monkeypatch.setattr(worker_publish, "_publish_pass", a_pass)
    c = SimpleNamespace(name="pubmed", codex=SimpleNamespace(privacy="public"), share=True)
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [c])
    monkeypatch.setattr(worker.db, "connect", lambda c: SimpleNamespace(close=lambda: None))

    class Held:
        def release(self) -> None:
            seen["released_while_in"] = not leave.is_set()
    monkeypatch.setattr(worker_shared, "_locks", {"pubmed": Held()})
    monkeypatch.setattr(node_state, "worker_state", lambda *a: "running")
    monkeypatch.setattr(node_state, "paused_collections", lambda *a: set())
    monkeypatch.setattr(node_state, "connect", lambda: (_ for _ in ()).throw(OSError("telemetry")))
    beat = threading.Thread(target=worker_publish._publisher_beat, daemon=True)
    beat.start()
    assert inside.wait(10) and seen["at"] == ["its publish pass"] and seen["still"]()
    retiring = threading.Thread(target=worker.retire_collection, args=("pubmed", 10.0), daemon=True)
    retiring.start()
    time.sleep(0.3)
    assert retiring.is_alive(), "the lock went while the pass was in the collection"
    assert not seen["still"](), "the pass is told at its next ask: the node let the collection go"
    leave.set()
    retiring.join(10)
    beat.join(10)
    assert not retiring.is_alive() and seen["released_while_in"] is False and seen["still_after"] is False
    # and a beat that finds the collection let go opens nothing
    monkeypatch.setattr(worker.db, "connect", lambda c: (_ for _ in ()).throw(AssertionError("opened")))
    assert worker_publish._publisher_beat() == {}
