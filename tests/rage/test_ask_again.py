"""ASK THE ORIGIN AGAIN (operator, 2026-12-10: "add to RAGE a manual trigger to
force the check of the entries that it has not been possible to fetch from
source and that have been held back. Add it to the collection's options";
app/rage/ask_again.py).

- The request: recorded in the collection's manifest, one per pass, cleared
  only by the pass that took it and only if no newer one replaced it.
- The pass it names asks once every unit held back — a DEGRADED unit (never
  adopted from disk, its fetcher told), a unit the origin said it DOES NOT
  SERVE, a file WAITING OUT A BACKOFF — and says what it asked and what that
  gave. Without a request nothing of this changes. A pass that is stopped
  keeps the request for the next one.
- The worker starts the fetch at once, or when the running one ends.
- The Library's Options offers it where the node fetches the collection; the
  route refuses in plain words where it does not.
"""
from __future__ import annotations

import json
import threading
import types
from pathlib import Path

import pytest

from app.store import db
from app.acquire import engine
from app.acquire.spec import RemoteFile
from app.rage import ask_again, degraded
from tests.acquire.test_common_engine import FakeInventory, UnservedUnits, _spec
from tests.acquire.test_engine_transfer import _collection, _manager


# ---- the request -------------------------------------------------------------------------

def _con(tmp_path):
    return db.connect(_collection(tmp_path, plugin="fake"))


def test_a_request_is_recorded_replaced_and_settled_only_by_the_pass_that_took_it(tmp_path):
    con = _con(tmp_path)
    assert ask_again.pending(con) is None
    first = ask_again.request(con, by="Library (admin)")
    assert ask_again.pending(con) == first and first["by"] == "Library (admin)" and first["at"]
    second = ask_again.request(con, by="louise hold collection ask-again")
    assert ask_again.pending(con) == second, "two presses ask once: the newer replaces"
    assert ask_again.settle(con, first) is False and ask_again.pending(con) == second, \
        "a pass that took the older one never clears the newer"
    assert ask_again.settle(con, second) is True and ask_again.pending(con) is None


def test_the_degraded_units_are_found_among_the_held_ones_on_threads(tmp_path):
    corpus = tmp_path / "corpus"
    rels = [f"a/{n}/mark.xml" for n in range(40)]
    for r in rels:
        (corpus / r).parent.mkdir(parents=True, exist_ok=True)
        (corpus / r).write_bytes(b"<held/>")
    for r in rels[3::7]:
        degraded.mark(corpus / r, why="not whole", lacks=[{"part": "p.tif"}])
    assert ask_again.degraded_among(corpus, rels, threads=4) == set(rels[3::7])
    assert ask_again.degraded_among(corpus, []) == set()


def test_the_pass_s_set_is_asked_by_the_mark_s_path_and_ends_with_it(tmp_path):
    corpus = tmp_path / "corpus"
    ask_again.begin(corpus, ["a/1/mark.xml"])
    try:
        assert ask_again.asked(corpus / "a/1/mark.xml")
        assert not ask_again.asked(corpus / "a/2/mark.xml")
        assert not ask_again.asked(tmp_path / "other" / "a/1/mark.xml"), "another corpus: another unit"
    finally:
        ask_again.end(corpus)
    assert not ask_again.asked(corpus / "a/1/mark.xml")


# ---- the pass it names -------------------------------------------------------------------

class AskedUnits(UnservedUnits):
    """A Met-like fetcher: held units current, some the origin does not serve;
    each fetch records whether it was told the unit is asked again, and a
    degraded unit asked again lands whole (its mark cleared) unless `still`."""

    def __init__(self, still=(), fail_first=(), **kw):
        super().__init__(**kw)
        self.told: dict[str, bool] = {}
        self.still, self.fail_first = set(still), set(fail_first)

    def fetch(self, endpoint, remote, dest):
        self.told[remote.rel_path] = ask_again.asked(dest)
        if remote.rel_path in self.fail_first:
            self.fail_first.discard(remote.rel_path)
            raise RuntimeError("the origin's answer did not read")
        n = super().fetch(endpoint, remote, dest)
        if remote.rel_path not in self.still:
            degraded.clear(dest)
        return n


FILES = [RemoteFile(rel_path=f"a/{n}/mark.xml", remote=f"unit:{n}") for n in (1, 2, 3)]


def _setup(tmp_path, units):
    spec = _spec(FakeInventory(FILES), units)
    _manager(workers=1)
    collection = _collection(tmp_path, plugin="fake")
    for n in (1, 2):
        p = collection.corpus_dir / f"a/{n}/mark.xml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"<held/>")
    con = db.connect(collection)
    return con, collection, spec


def _said(con, start: str) -> list[str]:
    return [r["message"] for r in con.execute("SELECT message FROM events ORDER BY id")
            if r["message"].startswith(start)]


def test_the_pass_asks_once_what_was_held_back_and_says_what_it_gave(tmp_path):
    units = AskedUnits(unserved=["a/3/mark.xml"])
    con, collection, spec = _setup(tmp_path, units)
    engine.run_acquisition(con, collection, spec, "demo")
    assert units.fetched == [], "1 and 2 held: adopted; 3 not served: left out"
    unit1 = collection.corpus_dir / "a/1/mark.xml"
    degraded.mark(unit1, why="the origin answers 404 for 1 image", lacks=[{"part": "p.jpg"}])

    engine.run_acquisition(con, collection, spec, "demo")
    assert units.fetched == [], "without a request the rules stand: nothing asked again"

    entry = ask_again.request(con, by="Library (admin)")
    engine.run_acquisition(con, collection, spec, "demo")
    assert sorted(units.fetched) == ["a/1/mark.xml", "a/3/mark.xml"], \
        "the degraded unit and the unserved one asked; the whole held one not"
    assert units.told == {"a/1/mark.xml": True, "a/3/mark.xml": False}, \
        "the fetcher told which unit it must not answer from disk"
    assert degraded.get(unit1) is None, "given whole: the mark cleared"
    assert ask_again.pending(con) is None, "the pass ran to its end: the request is settled"
    assert not ask_again.asked(unit1), "the pass's set ended with it"
    planned = _said(con, "asking the origin again")
    assert len(planned) == 1 and f"asked {entry['at']} by Library (admin)" in planned[0]
    assert "1 degraded unit(s), 1 it said it does not serve, 0 waiting out a backoff — 2 in this pass" \
        in planned[0], planned[0]
    ended = _said(con, "asked the origin again")
    assert len(ended) == 1 and "1 degraded unit(s) now whole, 0 still not, 1 other unit(s) fetched, " \
                               "0 failed again" in ended[0], ended

    units.fetched.clear()
    engine.run_acquisition(con, collection, spec, "demo")
    assert units.fetched == [], "one press, one pass: the next one is plain again"


def test_a_degraded_unit_still_not_whole_is_said_so_and_keeps_its_mark(tmp_path):
    units = AskedUnits(still=["a/1/mark.xml"])
    con, collection, spec = _setup(tmp_path, units)
    engine.run_acquisition(con, collection, spec, "demo")
    unit1 = collection.corpus_dir / "a/1/mark.xml"
    degraded.mark(unit1, why="not whole", lacks=[{"part": "p.jpg"}])
    units.fetched.clear()
    ask_again.request(con, by="test")
    engine.run_acquisition(con, collection, spec, "demo")
    assert units.fetched == ["a/1/mark.xml"]
    assert degraded.get(unit1) is not None
    assert "0 degraded unit(s) now whole, 1 still not" in _said(con, "asked the origin again")[0]


def test_a_file_waiting_out_its_backoff_is_tried_at_once(tmp_path):
    units = AskedUnits(fail_first=["a/3/mark.xml"])
    con, collection, spec = _setup(tmp_path, units)
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert out["failed"] == 1
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert out["waiting"] == 1 and "a/3/mark.xml" not in units.fetched, "the backoff holds it"
    ask_again.request(con, by="test")
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert units.fetched == ["a/3/mark.xml"] and out["waiting"] == 0
    assert "0 degraded unit(s), 0 it said it does not serve, 1 waiting out a backoff" \
        in _said(con, "asking the origin again")[0]


def test_a_stopped_pass_keeps_the_request_for_the_next_one(tmp_path):
    from app.acquire.spec import TransferAborted

    class Stopping(AskedUnits):
        def prepare(self, files, pending, collection, endpoint):
            raise TransferAborted("stopped at a unit boundary")

    units = Stopping()
    con, collection, spec = _setup(tmp_path, units)
    entry = ask_again.request(con, by="test")
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert "unit boundary" in out["stopped"]
    assert ask_again.pending(con) == entry, "not taken: the next pass asks"
    assert not ask_again.asked(collection.corpus_dir / "a/1/mark.xml")


def test_a_pass_stopped_mid_pool_keeps_the_request_and_the_next_asks_only_the_rest(tmp_path):
    """Review of 44a0ec9c, B1: the pool returns normally on a stop, having
    only stopped starting units — the request is kept, what the pass asked is
    recorded, and the next pass asks the rest once (nit 3: once per press)."""
    stop = threading.Event()

    class StopsAfterOne(AskedUnits):
        def fetch(self, endpoint, remote, dest):
            n = super().fetch(endpoint, remote, dest)
            stop.set()                          # SIGTERM, node stop, pause: mid-pool
            return n

    units = StopsAfterOne(still=["a/1/mark.xml", "a/2/mark.xml"], unserved=["a/3/mark.xml"])
    con, collection, spec = _setup(tmp_path, units)
    engine.run_acquisition(con, collection, spec, "demo")
    for n in (1, 2):
        degraded.mark(collection.corpus_dir / f"a/{n}/mark.xml", why="not whole", lacks=[{"part": "p.jpg"}])
    entry = ask_again.request(con, by="test")

    engine.run_acquisition(con, collection, spec, "demo", stop=stop)
    assert len(units.fetched) == 1, units.fetched
    first = units.fetched[0]
    assert ask_again.pending(con) == entry, "stopped: the request stands"
    assert ask_again.asked_under(con, entry) == {first}, "what it asked is recorded"
    stopped = _said(con, "asking the origin again (")
    assert len(stopped) == 1 and "stopped before the pass's end" in stopped[0] \
        and "the next pass asks the 2 not asked yet" in stopped[0], stopped
    assert _said(con, "asked the origin again") == [], "no end line: the pass did not end"

    units.fetched.clear()
    engine.run_acquisition(con, collection, spec, "demo")
    assert sorted(units.fetched) == sorted({"a/1/mark.xml", "a/2/mark.xml", "a/3/mark.xml"} - {first}), \
        "the rest asked once; the one asked before the stop keeps its usual rule"
    assert "1 asked under it by a pass that stopped, not asked again" in _said(con, "asking the origin again what")[-1]
    assert ask_again.pending(con) is None and ask_again.asked_under(con, entry) == set(), \
        "ran to its end: the request and its record are cleared"


def test_a_newer_press_asks_everything_again(tmp_path):
    con = _con(tmp_path)
    first = ask_again.request(con, by="test")
    assert ask_again.record_asked(con, first, ["a/1/mark.xml"]) is True
    assert ask_again.asked_under(con, first) == {"a/1/mark.xml"}
    second = ask_again.request(con, by="test")
    assert ask_again.asked_under(con, second) == set(), "the record is the older request's"
    assert ask_again.record_asked(con, first, ["a/2/mark.xml"]) is False, "a pass of the older one writes nothing"
    assert ask_again.asked_under(con, second) == set()


def test_the_degraded_units_reach_prepare_so_the_bulk_is_used_first(tmp_path):
    """Review of 44a0ec9c, B2: Cellar's prepare builds a newer Data Dump only
    for the languages of the units it is handed. The degraded units asked again
    are handed to it — those the fetcher still owed a mark for too
    (`carry_degraded`, written before the look-up)."""

    class Preparing(AskedUnits):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.handed: list[list[str]] = []
            self.carried = 0

        def carry_degraded(self, collection):
            self.carried += 1
            degraded.mark(collection.corpus_dir / "a/2/mark.xml", why="an older record", lacks=[{"part": "x"}])

        def prepare(self, files, pending, collection, endpoint):
            self.handed.append(sorted(f.rel_path for f in pending))
            return []

    units = Preparing()
    con, collection, spec = _setup(tmp_path, units)
    engine.run_acquisition(con, collection, spec, "demo")
    assert units.carried == 0, "a plain pass carries nothing (prepare does, as before)"
    degraded.mark(collection.corpus_dir / "a/1/mark.xml", why="not whole", lacks=[{"part": "p.jpg"}])
    units.fetched.clear()
    ask_again.request(con, by="test")
    engine.run_acquisition(con, collection, spec, "demo")
    assert units.carried == 1
    assert {"a/1/mark.xml", "a/2/mark.xml"} <= set(units.handed[-1]), units.handed
    assert {"a/1/mark.xml", "a/2/mark.xml"} <= set(units.fetched)


# ---- the Met: a held object asked again with the JSON unchanged ---------------------------

def test_the_met_asks_only_the_images_it_did_not_give_when_the_json_is_the_held_one(tmp_path, monkeypatch):
    from app.acquire import met
    oid = 4242
    corpus = tmp_path / "corpus"
    dest = corpus / met.unit_path(oid)
    dest.parent.mkdir(parents=True, exist_ok=True)
    obj = {"objectID": oid, "primaryImage": "https://images.metmuseum.org/a/one.jpg",
           "additionalImages": ["https://images.metmuseum.org/a/two.jpg"], "primaryImageSmall": ""}
    body = json.dumps(obj).encode()
    dest.write_bytes(body)
    (dest.parent / "one.jpg").write_bytes(b"held one")
    degraded.mark(dest, why="the Met answers 404", lacks=[{"part": "two.jpg"}])
    asked: list[str] = []

    class Transport:
        def fetch_one(self, endpoint, remote, into, offset):
            asked.append(remote.rel_path)
            into.write_bytes(body if remote.rel_path.endswith(".json") else b"new " + remote.rel_path.encode())
            return 1

    units = met.MetUnits()
    monkeypatch.setattr(units, "_t", lambda: Transport())
    monkeypatch.setattr(units, "_row_of", lambda oid: None)
    ask_again.begin(corpus, [met.unit_path(oid)])
    try:
        units._unit(types.SimpleNamespace(url="https://collectionapi.metmuseum.org"), oid, dest, corpus=corpus)
    finally:
        ask_again.end(corpus)
    assert asked == [met.unit_path(oid), "two.jpg"], "the JSON, then only the image it lacked"
    assert (dest.parent / "one.jpg").read_bytes() == b"held one", "the held image kept"
    assert (dest.parent / "two.jpg").read_bytes() == b"new two.jpg"
    assert degraded.get(dest) is None

    # not asked again (a revision the origin showed): every image again, as before
    asked.clear()
    units._unit(types.SimpleNamespace(url="https://collectionapi.metmuseum.org"), oid, dest, corpus=corpus)
    assert asked == [met.unit_path(oid), "one.jpg", "two.jpg"]


# ---- Cellar: tests/acquire/test_eurlex_degraded.py (asked when one asks the origin again) -----


# ---- the worker: the fetch starts now, or when the running one ends -----------------------

def test_the_worker_starts_the_fetch_now_or_when_the_running_one_ends(monkeypatch):
    from app.store import node_state
    from app.node import worker_acquire
    names = iter([["alpha", "beta", "gone"], [], []])
    monkeypatch.setattr(node_state, "take_ask_again", lambda con=None: next(names))
    monkeypatch.setattr(worker_acquire, "_ask_again_owed", set())
    monkeypatch.setattr(worker_acquire, "_ask_again_threads", {})
    started: list[str] = []
    done = threading.Event()
    monkeypatch.setattr(worker_acquire, "_ask_again_fetch", lambda c: started.append(c.name) or done.set())
    running = threading.Thread(target=threading.Event().wait, args=(5,), daemon=True)
    running.start()
    monkeypatch.setitem(worker_acquire._acquire_threads, "beta", running)
    active = [types.SimpleNamespace(name="alpha"), types.SimpleNamespace(name="beta")]

    assert worker_acquire._ask_again(active) == ["alpha"]
    assert done.wait(5) and started == ["alpha"]
    assert worker_acquire._ask_again_owed == {"beta"}, "beta's fetch runs: owed; a name not run now: its manifest keeps it"
    assert worker_acquire._ask_again(active) == [], "still running"
    monkeypatch.setitem(worker_acquire._acquire_threads, "beta", threading.Thread(target=lambda: None))
    done.clear()
    assert worker_acquire._ask_again(active) == ["beta"]
    assert done.wait(5) and started == ["alpha", "beta"] and worker_acquire._ask_again_owed == set()


def test_a_second_press_while_the_first_is_starting_starts_nothing_more(monkeypatch):
    """Review of 44a0ec9c, 4: the thread `_ask_again` started counts as the
    collection's fetch until it ends — a second press meanwhile is owed, not
    a second thread."""
    from app.store import node_state
    from app.node import worker_acquire
    names = iter([["alpha"], ["alpha"], []])
    monkeypatch.setattr(node_state, "take_ask_again", lambda con=None: next(names))
    monkeypatch.setattr(worker_acquire, "_ask_again_owed", set())
    monkeypatch.setattr(worker_acquire, "_ask_again_threads", {})
    release, started = threading.Event(), []
    monkeypatch.setattr(worker_acquire, "_ask_again_fetch", lambda c: started.append(c.name) or release.wait(5))
    active = [types.SimpleNamespace(name="alpha")]
    assert worker_acquire._ask_again(active) == ["alpha"]
    assert worker_acquire._ask_again(active) == [], "the first is still starting its fetch"
    assert worker_acquire._ask_again_owed == {"alpha"}
    release.set()
    worker_acquire._ask_again_threads["alpha"].join(5)
    assert worker_acquire._ask_again(active) == ["alpha"], "owed: asked once the first ended"
    worker_acquire._ask_again_threads["alpha"].join(5)
    assert started == ["alpha", "alpha"]


def test_the_worker_asks_nothing_more_when_a_pass_took_the_request_meanwhile(tmp_path, monkeypatch):
    from app.node import worker
    from app.node import worker_acquire
    from app.node import worker_shared
    collection = _collection(tmp_path, plugin="fake")
    called: list[str] = []
    monkeypatch.setattr(worker_acquire, "_acquire_retried", lambda c, why: called.append(why))
    monkeypatch.setitem(worker_shared._locks, collection.name, object())     # the node runs it
    worker_acquire._ask_again_fetch(collection)
    assert called == [], "nothing owed in the manifest: no listing started for nothing"
    con = db.connect(collection)
    ask_again.request(con, by="test")
    con.close()
    # the node let it go since the round that started this thread (a pause, a
    # command holding its lock): nothing is opened, its manifest keeps the
    # request for its next pass (app/store/at_work.py `unit`)
    held = worker_shared._locks.pop(collection.name)
    monkeypatch.setattr(worker.db, "connect", lambda c: (_ for _ in ()).throw(AssertionError("opened")))
    worker_acquire._ask_again_fetch(collection)
    assert called == []
    monkeypatch.undo()
    monkeypatch.setattr(worker_acquire, "_acquire_retried", lambda c, why: called.append(why))
    monkeypatch.setitem(worker_shared._locks, collection.name, held)
    worker_acquire._ask_again_fetch(collection)
    assert called == [worker_acquire.ASK_AGAIN_REASON]


def test_the_main_loop_asks_each_round():
    src = (Path(__file__).resolve().parents[2] / "app/node/worker.py").read_text(encoding="utf-8")
    i = src.index("_catch_up_unfrozen(active, last_discover, pipeline, cons=cons)\n")
    assert "_ask_again(active, node_con)" in src[i:i + 400]


def test_node_state_wakes_the_worker_once_per_request(isolated_config):
    from app.store import node_state
    assert node_state.take_ask_again() == []
    assert node_state.request_ask_again("beta") == ["beta"]
    assert node_state.request_ask_again("alpha") == ["alpha", "beta"]
    assert node_state.request_ask_again("alpha") == ["alpha", "beta"]
    assert node_state.take_ask_again() == ["alpha", "beta"]
    assert node_state.take_ask_again() == [], "read and cleared together"


# ---- the Library's Options and the command ------------------------------------------------

@pytest.fixture
def client(isolated_config, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.store import config
    from app.engines import spaces
    from app.surfaces import web
    from app.surfaces.api import app
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc123", False))
    monkeypatch.setattr(web, "_ping", lambda url: True)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    with TestClient(app) as c:
        c.headers["X-Admin-Token"] = "sekrit"
        yield c


def test_the_options_button_records_the_request_and_wakes_the_worker(client, monkeypatch):
    from app.engines import collections as collections_mod
    from app.store import node_state
    collection = collections_mod.by_name("gutenberg")
    monkeypatch.setattr(ask_again, "refusal", lambda c: None)
    token = client.headers.pop("X-Admin-Token")
    assert client.post("/admin/library/gutenberg/ask-again").status_code == 401
    client.headers["X-Admin-Token"] = token
    r = client.post("/admin/library/gutenberg/ask-again")
    assert r.status_code == 200, r.text
    assert r.json()["asked"]["by"] == "Library (admin)" and "asked again" in r.json()["says"]
    con = db.connect(collection)
    assert ask_again.pending(con)["by"] == "Library (admin)"
    assert any("will be asked again" in row["message"] for row in con.execute("SELECT message FROM events"))
    assert node_state.take_ask_again() == ["gutenberg"]
    assert client.post("/admin/library/nope/ask-again").status_code == 404


def test_the_route_refuses_in_plain_words_where_the_node_does_not_fetch(client, monkeypatch):
    from app.engines import collections as collections_mod
    from app.store import node_state
    monkeypatch.setattr(ask_again, "refusal",
                        lambda c: ("fetch-off", "gutenberg's fetch is off on this node: turn it on"))
    r = client.post("/admin/library/gutenberg/ask-again")
    assert r.status_code == 409 and "fetch is off" in r.json()["detail"]
    monkeypatch.setattr(ask_again, "refusal", lambda c: ("licence", "no acknowledgement recorded"))
    assert client.post("/admin/library/gutenberg/ask-again").status_code == 403
    con = db.connect(collections_mod.by_name("gutenberg"))
    assert ask_again.pending(con) is None and node_state.take_ask_again() == [], "refused: nothing written"


def test_refusal_names_a_collection_this_node_does_not_fetch_or_whose_fetch_is_off(tmp_path):
    from app.acquire.specs import ACQUIRE_REGISTRY
    not_fetched = _collection(tmp_path, plugin="no-such-plugin")
    assert ask_again.refusal(not_fetched)[0] == "not-fetched"
    plugin = next(iter(ACQUIRE_REGISTRY))
    off = _collection(tmp_path, plugin=plugin, acquire_enabled=False)
    kind, why = ask_again.refusal(off)
    assert kind == "fetch-off" and "acquire_enabled" in why


def test_the_card_offers_the_button_where_the_node_fetches_and_says_a_request_waiting():
    html = (Path(__file__).resolve().parents[2] / "app/templates/library.html").read_text(encoding="utf-8")
    i = html.index('<details class="more" data-drawer="options">')
    options = html[i:html.index("</details>", i)]
    assert "{% if c.asks_origin %}" in options and "askOriginAgain('{{ c.name }}')" in options
    assert "ask the origin again" in options
    assert "/admin/library/'+name+'/ask-again'" in html
    assert "data-ask-again-pending" in html and "c.ask_again.by" in html


def test_the_command_records_the_request_or_refuses(isolated_config, monkeypatch, capsys):
    from app.surfaces import louise
    from app.store import node_state
    monkeypatch.setattr(ask_again, "refusal", lambda c: None)
    assert louise.main(["hold", "collection", "ask-again", "gutenberg"]) == 0
    text = capsys.readouterr().out           # the event's own log line comes first
    out = json.loads(text[text.index("{\n"):])
    assert out["collection"] == "gutenberg" and out["asked"]["by"].startswith("louise hold collection ask-again")
    assert node_state.take_ask_again() == ["gutenberg"]
    monkeypatch.setattr(ask_again, "refusal", lambda c: ("fetch-off", "its fetch is off on this node"))
    assert louise.main(["hold", "collection", "ask-again", "gutenberg"]) == 2
    assert "its fetch is off" in capsys.readouterr().err
