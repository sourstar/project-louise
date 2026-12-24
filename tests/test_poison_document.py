"""A document that kills its encoder's backend is found by asking it ALONE
(docs/notes/backend-recovery.md R5, app/engines/encoder_gate.py).

The node, 2026-12-23 18:19-18:22Z: one wikipedia text killed Nemotron's
backend eight times, and each death failed every request in flight, wikidata's
too. LocalAI answers such a request 5xx with gRPC's "Stream removed
(recvmsg:Connection reset by peer"; a request that reaches the dead backend
gets "Error while dialing ... connect:" (München's reading of the logs). The
first marks its documents and the second says nothing of them; a mark sends
the document's next request alone, and only lone deaths, each after the
endpoint answered someone else, blame it.
"""
import threading
import time

import httpx
import pytest

from app.engines import collections as collections_mod, embeddings, encoder_gate, encoder_timeouts
from app.store import config, db
from app.node import worker, worker_embed, worker_deferrals
from app.verify import backend_gate

from tests.test_encoder_timeouts import FakePlugin, _add, _row, _errors   # noqa: F401

DIED = ('{"error":{"code":500,"message":"rpc error: code = Unavailable desc = Stream removed '
        '(recvmsg:Connection reset by peer (104))","type":""}}')
DIALING = ('{"error":{"code":500,"message":"rpc error: code = Unavailable desc = connection error: '
           'desc = \\"transport: Error while dialing: dial tcp 127.0.0.1:46077: connect: connection '
           'refused\\"","type":""}}')


class Server:
    """An encoder whose backend dies under any request holding a poison text;
    `dead` answers every request as a backend down for everyone."""

    def __init__(self, poison="abstract of 2"):
        self.poison = poison
        self.dead = False
        self.sent: list[list[str]] = []
        self.in_flight = 0
        self.most_in_flight = 0
        self._lock = threading.Lock()

    def post(self, url, json=None, timeout=None, headers=None):
        texts = list(json["input"])
        with self._lock:
            self.sent.append(texts)
            self.in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            time.sleep(0.01)
            request = httpx.Request("POST", url)
            if self.dead:
                return httpx.Response(500, request=request, text=DIALING)
            if any(self.poison in t for t in texts):
                return httpx.Response(500, request=request, text=DIED)
            return httpx.Response(200, request=request, json={"data": [
                {"index": i, "embedding": [1.0] + [0.0] * 7} for i in range(len(texts))]})
        finally:
            with self._lock:
                self.in_flight -= 1


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(worker_deferrals, "_endpoint_paused", {})
    monkeypatch.setattr(config, "BACKEND_GATE", "off")
    backend_gate.reset_cache()
    encoder_timeouts.reset()
    encoder_gate.reset()
    yield
    backend_gate.reset_cache()
    encoder_timeouts.reset()
    encoder_gate.reset()


@pytest.fixture
def server(monkeypatch):
    s = Server()
    monkeypatch.setattr(embeddings.httpc, "post", s.post)
    return s


def _collection(tmp_path, monkeypatch, concurrency, docs=4):
    monkeypatch.setitem(collections_mod.PLUGIN_REGISTRY, "fake", FakePlugin())
    c = collections_mod.Collection(
        name="fake", plugin="fake", profile=None, embed_mode_default=None,
        corpus_dir=tmp_path / "corpus", manifest_path=tmp_path / "manifest.db",
        fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lancedb",
        embed=collections_mod.EmbedRecipe(
            url="http://localai:8080", api="openai", model="nemotron",
            dtype="f16", ctx=512, dim=8, concurrency=concurrency))
    con = db.connect(c)
    for i in range(1, docs + 1):
        _add(con, i)
    scope = db.get_scope(con)
    scope["embed_mode"] = "all"
    db.set_scope(con, scope)
    return c


@pytest.fixture
def serial(isolated_config, tmp_path, monkeypatch):
    return _collection(tmp_path, monkeypatch, concurrency=1)


@pytest.fixture
def stream(isolated_config, tmp_path, monkeypatch):
    return _collection(tmp_path, monkeypatch, concurrency=3)


def _place(c):
    return str(c.manifest_path)


def _endpoint(c):
    return encoder_timeouts.endpoint_of(c.embed)


def _cool(c):
    """COOL_S has passed: a marked document is asked again."""
    for k, m in list(encoder_timeouts._marks.items()):
        encoder_timeouts._marks[k] = encoder_timeouts._Mark(m.endpoint, m.count, m.answered, -1e9, m.kind)
    encoder_timeouts._holds.clear()


# ---- the client's verdict: the two texts the node logged ------------------------

def _recipe():
    return collections_mod.EmbedRecipe(url="http://enc:1", api="openai", model="m",
                                       dtype="f16", ctx=512)


def test_a_backend_dead_under_the_request_is_endpoint_died(monkeypatch):
    monkeypatch.setattr(embeddings.httpc, "post", lambda url, **k: httpx.Response(
        500, request=httpx.Request("POST", url), text=DIED))
    with pytest.raises(embeddings.EndpointDied) as e:
        embeddings.embed_calibration(_recipe(), ["a text"])
    assert isinstance(e.value, embeddings.EndpointBusy), "a deferral, as before"
    assert worker_deferrals.transient_failure(e.value)
    assert worker_deferrals.endpoint_died(e.value) is e.value


def test_a_request_that_reaches_a_dead_backend_says_nothing_of_its_documents(monkeypatch):
    monkeypatch.setattr(embeddings.httpc, "post", lambda url, **k: httpx.Response(
        500, request=httpx.Request("POST", url), text=DIALING))
    with pytest.raises(embeddings.EndpointBusy) as e:
        embeddings.embed_calibration(_recipe(), ["a text"])
    assert not isinstance(e.value, embeddings.EndpointDied)
    assert worker_deferrals.endpoint_died(e.value) is None


# ---- the evidence ----------------------------------------------------------------

def test_a_shared_death_marks_and_counts_nothing():
    ep = ("u", "m")
    assert encoder_timeouts.died(ep, "p", "a", alone=False) == 0
    assert encoder_timeouts.lone_needed("p", "a")
    assert encoder_timeouts.passed_over("p", "a"), "until the endpoint answers someone"
    assert encoder_timeouts.died(ep, "p", "a", alone=False) == 0, "still nothing against it"


def test_lone_deaths_count_only_after_an_answer_to_another():
    ep = ("u", "m")
    encoder_timeouts.died(ep, "p", "a", alone=False)
    assert encoder_timeouts.died(ep, "p", "a", alone=True) == 0, "dead for everyone: no evidence"
    encoder_timeouts.answered(ep, "p", "b")
    assert encoder_timeouts.died(ep, "p", "a", alone=True) == 1
    assert encoder_timeouts.died(ep, "p", "a", alone=True) == 1, "no answer between"
    encoder_timeouts.answered(ep, "p", "b")
    assert encoder_timeouts.died(ep, "p", "a", alone=True) == encoder_timeouts.KILLS_TO_BLAME


def test_an_answer_clears_the_mark():
    ep = ("u", "m")
    encoder_timeouts.died(ep, "p", "a", alone=False)
    encoder_timeouts.answered(ep, "p", "a")
    assert not encoder_timeouts.lone_needed("p", "a")


def test_a_timeout_after_a_death_keeps_the_document_alone():
    ep = ("u", "m")
    encoder_timeouts.died(ep, "p", "a", alone=False)
    encoder_timeouts.timed_out(ep, "p", "a")
    assert encoder_timeouts.lone_needed("p", "a")


# ---- the gate --------------------------------------------------------------------

def test_a_lone_request_has_nothing_else_in_flight():
    ep = ("u", "m")
    in_flight, most_beside_lone, lock = [0], [0], threading.Lock()
    lone_on = threading.Event()

    def ordinary():
        for _ in range(20):
            with encoder_gate.request(ep):
                with lock:
                    in_flight[0] += 1
                    if lone_on.is_set():
                        most_beside_lone[0] = max(most_beside_lone[0], in_flight[0])
                time.sleep(0.002)
                with lock:
                    in_flight[0] -= 1

    def lone():
        time.sleep(0.01)
        with encoder_gate.alone(), encoder_gate.request(ep):
            lone_on.set()
            with lock:
                beside = in_flight[0]
            time.sleep(0.02)
            with lock:
                beside = max(beside, in_flight[0])
            lone_on.clear()
            most_beside_lone[0] = max(most_beside_lone[0], beside)

    threads = [threading.Thread(target=ordinary) for _ in range(4)] + [threading.Thread(target=lone)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert most_beside_lone[0] == 0


def test_another_encoder_is_not_held_by_a_lone_request():
    with encoder_gate.alone(), encoder_gate.request(("u", "a")):
        with encoder_gate.request(("u", "b"), wait_s=0.05):
            pass


def test_the_gate_waits_are_bounded_and_defer():
    ep = ("u", "m")
    held, release = threading.Event(), threading.Event()

    def reader():
        with encoder_gate.request(ep):
            held.set()
            release.wait(5)

    t = threading.Thread(target=reader)
    t.start()
    held.wait(5)
    with pytest.raises(encoder_gate.GateBusy) as e:
        with encoder_gate.alone(), encoder_gate.request(ep, wait_s=0.05):
            pass
    assert isinstance(e.value, ConnectionError)
    assert worker_deferrals.endpoint_unavailable(e.value), "a deferral, never a document's error"
    with encoder_gate.request(ep, wait_s=0.05):
        pass                                     # the waiting writer left: readers pass again
    release.set()
    t.join(5)


# ---- the worker: the serial path ----------------------------------------------------

def test_a_lone_killer_is_blamed_and_no_one_else_on_the_serial_path(serial, server):
    con = db.connect(serial)
    assert worker._execute_step(con, serial, "embed", _row(con, "fake:2")) is False
    assert encoder_timeouts.lone_needed(_place(serial), "fake:2")
    assert _errors(con) == {}, "one death says nothing yet"
    for k in range(encoder_timeouts.KILLS_TO_BLAME):
        other = f"fake:{10 + k}"                 # the encoder answers someone else between
        _add(con, 10 + k)
        assert worker._execute_step(con, serial, "embed", _row(con, other)) is True
        _cool(serial)
        worker._execute_step(con, serial, "embed", _row(con, "fake:2"))
    errors = _errors(con)
    assert set(errors) == {"fake:2"}, errors
    assert "EndpointDied" in errors["fake:2"] and "sent alone" in errors["fake:2"]


def test_a_backend_dead_for_everyone_blames_no_one_on_the_serial_path(serial, server):
    con = db.connect(serial)
    worker._execute_step(con, serial, "embed", _row(con, "fake:2"))
    server.dead = True
    for _ in range(6):
        _cool(serial)
        for i in range(1, 5):
            worker._execute_step(con, serial, "embed", _row(con, f"fake:{i}"))
    assert _errors(con) == {}


# ---- the worker: the stream ------------------------------------------------------------

def test_the_stream_finds_the_killer_among_its_batch_and_blames_only_it(stream, server):
    con = db.connect(stream)
    recipe = collections_mod.recipe_for(stream)
    for k in range(8):
        worker_embed._embed_parallel(con, stream, recipe)
        _cool(stream)
        if _errors(con):
            break
        _add(con, 10 + k)                        # new work: the encoder answers someone else
    errors = _errors(con)
    assert set(errors) == {"fake:2"}, errors
    # a shared death, then at least two lone ones: a lone request sent before the
    # round's other answers came back counts nothing, so it can take a round more
    assert encoder_timeouts.KILLS_TO_BLAME <= k < 8
    lone = [s for s in server.sent if any("abstract of 2" in t for t in s)]
    assert len(lone[-1]) == 1 or all("abstract of 2" in t for t in lone[-1]), \
        "its last request carried its own chunks alone"
    done = {r["uid"] for r in con.execute("SELECT uid FROM documents WHERE embed_done=1")}
    assert {"fake:1", "fake:3", "fake:4"} <= done and "fake:2" not in done


def test_a_dead_backend_blames_no_one_in_the_stream(stream, server):
    con = db.connect(stream)
    recipe = collections_mod.recipe_for(stream)
    worker_embed._embed_parallel(con, stream, recipe)
    server.dead = True
    for _ in range(6):
        _cool(stream)
        worker_embed._embed_parallel(con, stream, recipe)
    assert _errors(con) == {}
