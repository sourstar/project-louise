"""The embed producers (docs/notes/scheduling.md §12).

Measured live before them (2026-09-19): the main loop served the encoder
endpoints serially, so pubmed's fruitless turns — 250 s in ten minutes, zero
documents — left gutenberg's GPU idle in 233 of 300 seconds with 78,178
documents waiting. Now one producer per collection feeds its encoder, and
the operator's rule holds within it: two documents submitted, a third
prepared, so a returned document is replaced at once.
"""
import os
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest

from app.engines import collections as collections_mod, discovery, embeddings
from app.store import config, db
from app.node import worker
from app.node import worker_acquire
from app.node import worker_deferrals
from app.node import worker_embed
from app.node import worker_publish
from app.node import worker_shared

FIXTURE_CORPUS = Path(__file__).parent / "fixtures" / "gutenberg-mini" / "corpus"
RECIPE = collections_mod.EmbedRecipe(url="http://gpu-enc", api="openai", model="m",
                                     dtype="f16", ctx=512)


def _collection(tmp_path, name="alpha"):
    corpus = tmp_path / f"corpus_{name}"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    c = collections_mod.Collection(
        name=name, plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir=corpus, manifest_path=tmp_path / name / "manifest.db",
        fts_dir=tmp_path / name / "fts", lance_dir=tmp_path / name / "lancedb")
    con = db.connect(c)
    discovery.sync_collection(con, c)
    con.execute("UPDATE documents SET rdf_done=1, fts_done=1")
    con.commit()
    return c, con


def _feed_once(monkeypatch, con):
    rows = con.execute("SELECT rowid AS rid, * FROM documents").fetchall()
    served = {"done": False}

    def candidates(_con, _scope, _limit, _collection):
        if served["done"]:
            return []
        served["done"] = True
        return rows
    monkeypatch.setattr(worker_embed, "_embed_candidates", candidates)
    monkeypatch.setattr(embeddings, "held_chunks", lambda *a, **k: None)
    return rows


def test_two_documents_are_submitted_and_a_third_is_prepared(tmp_path, monkeypatch):
    """The operator's rule, measured on the timeline: at most two documents
    inside the encoder at once; the third's chunks are cut while the first
    two are there; and the moment one returns, the prepared one goes in."""
    c, con = _collection(tmp_path)
    rows = _feed_once(monkeypatch, con)
    assert len(rows) == 3
    events: list[tuple[str, str, float]] = []
    lock = threading.Lock()
    inside = {"n": 0, "max": 0}

    def load(row, collection):
        with lock:
            events.append(("prepared", row["uid"], time.monotonic()))
        return [{"text": "x"}]

    def upsert(book_id, lang, chunks, collection, lock_con=None, stop=None, *,
               held=None, sink=None, reuse=True, counts=None, columns=None):
        with lock:
            inside["n"] += 1
            inside["max"] = max(inside["max"], inside["n"])
            events.append(("in", str(book_id), time.monotonic()))
        time.sleep(0.3)
        with lock:
            inside["n"] -= 1
            events.append(("out", str(book_id), time.monotonic()))
        return 1
    monkeypatch.setattr(worker_embed, "_load_chunks", load)
    monkeypatch.setattr(embeddings, "upsert_book", upsert)

    assert worker_embed._embed_parallel(con, c, RECIPE, slots=2)
    assert inside["max"] == 2, "never more than two submitted"
    prepared = sorted(t for kind, _, t in events if kind == "prepared")
    first_out = min(t for kind, _, t in events if kind == "out")
    assert prepared[2] < first_out, "the third was prepared while two were inside"
    ins = sorted(t for kind, _, t in events if kind == "in")
    assert ins[2] - first_out < 0.1, "the prepared one went in as soon as a slot freed"
    assert con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0] == 3


def test_a_long_document_stopped_between_slices_is_deferred_not_errored(tmp_path, monkeypatch):
    """SIGTERM between two slices of a long document raises EmbedInterrupted
    (stage_embed's contract, now the producers'). Written slices stay; the
    document is NOT done; and it must never carry an error, which would take
    it out of every selection until a human cleared it."""
    c, con = _collection(tmp_path)
    _feed_once(monkeypatch, con)
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: [{"text": "x"}])

    def interrupted(*a, **k):
        raise embeddings.EmbedInterrupted("stopped after 64 of 785 chunks")
    monkeypatch.setattr(embeddings, "upsert_book", interrupted)
    worker_embed._embed_parallel(con, c, RECIPE, slots=2)
    assert con.execute("SELECT COUNT(*) FROM documents WHERE error IS NOT NULL").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0] == 0


@pytest.fixture
def running(monkeypatch):
    """The node running: a fresh node's state is paused, and a producer reads
    it itself (`_embedding_stands_down`)."""
    from app.store import node_state
    monkeypatch.setattr(node_state, "worker_state", lambda con=None: "running")


def test_one_collections_slow_stream_never_holds_anothers_encoder(tmp_path, monkeypatch, running):
    """The defect the producers exist for: one collection's fruitless work
    held the loop that fed every other encoder. Now each is its own thread."""
    slow, _ = _collection(tmp_path, "slow")
    fast, _ = _collection(tmp_path, "fast")
    monkeypatch.setattr(config, "WORKER_IDLE_SLEEP", 0.01)
    release = threading.Event()
    calls = {"fast": 0, "slow": 0}

    def step(con, collection):
        calls[collection.name] += 1
        if collection.name == "slow":
            release.wait(10)
        return False
    monkeypatch.setattr(worker, "_producer_step", step)
    worker._sync_embed_producers([slow, fast])
    try:
        # FROM THE MOMENT the slow stream is held, the fast one goes on. Not
        # a fixed window from the start: on the node's deploy run (8c56161,
        # 2026-11-20, a busy host) the slow thread could take its first step
        # after the fast one had taken five, and `slow == 1` failed although
        # nothing waited on anything. Bounded generously, never timed.
        deadline = time.monotonic() + 30
        while calls["slow"] < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert calls["slow"] == 1, calls
        held_at = calls["fast"]
        while calls["fast"] < held_at + 5 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert calls["slow"] == 1 and calls["fast"] >= held_at + 5, (held_at, calls)
    finally:
        release.set()
        threads = [t for t, _ in worker._embed_producers.values()]
        worker._sync_embed_producers([])
        for t in threads:
            t.join(5)
    assert not worker._embed_producers


def test_a_producer_stands_down_while_the_node_is_paused(tmp_path, monkeypatch):
    c, _ = _collection(tmp_path)
    monkeypatch.setattr(config, "WORKER_IDLE_SLEEP", 0.01)
    calls = []
    monkeypatch.setattr(worker, "_producer_step", lambda con, col: calls.append(1) or False)
    worker_shared._paused.set()
    try:
        worker._sync_embed_producers([c])
        time.sleep(0.3)
        assert calls == [], "paused: nothing selected, nothing sent"
    finally:
        worker_shared._paused.clear()
        threads = [t for t, _ in worker._embed_producers.values()]
        worker._sync_embed_producers([])
        for t in threads:
            t.join(5)


linux_only = pytest.mark.skipif(not hasattr(os, "setpriority") or sys.platform != "linux",
                                reason="per-thread nice is a Linux property")


@linux_only
def test_indexing_and_fetching_yield_the_cpu_and_the_feeders_do_not(monkeypatch):
    """Operator, 2026-09-19: the threads feeding the GPU outrank indexing
    and parsing. Background threads lower themselves; a producer does not;
    and the process's main thread is never touched (a nice cannot be raised
    back)."""
    monkeypatch.setattr(config, "WORKER_PIPELINE_THREADS", 1)
    monkeypatch.setattr(config, "WORKER_EMBED_PRODUCERS", 1)
    main_before = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())
    seen = {}

    def background():
        worker_acquire._background_priority()
        seen["background"] = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())

    def producer():
        seen["producer"] = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())
    for fn in (background, producer):
        t = threading.Thread(target=fn)
        t.start()
        t.join(5)
    worker_acquire._background_priority()        # on the main thread: a no-op
    assert seen["background"] == min(19, main_before + config.BACKGROUND_NICE)
    assert seen["producer"] == main_before
    assert os.getpriority(os.PRIO_PROCESS, threading.get_native_id()) == main_before


@linux_only
def test_a_background_thread_started_by_one_does_not_compound(monkeypatch):
    """Live 2026-09-20, the first deploy: nice is INHERITED, and the fetch
    started from a discovery started from a pipeline thread lowered itself
    by another step each time — acquisition at 15, below the parse pool,
    which §10 A1 forbids. The level is a target over the process's base."""
    monkeypatch.setattr(config, "WORKER_PIPELINE_THREADS", 1)
    monkeypatch.setattr(config, "WORKER_EMBED_PRODUCERS", 1)
    base = os.getpriority(os.PRIO_PROCESS, os.getpid())
    seen = {}

    def inner():
        worker_acquire._background_priority()
        seen["inner"] = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())

    def outer():
        worker_acquire._background_priority()
        t = threading.Thread(target=inner)
        t.start()
        t.join(5)
    t = threading.Thread(target=outer)
    t.start()
    t.join(5)
    assert seen["inner"] == min(19, base + config.BACKGROUND_NICE)


@linux_only
def test_a_parse_child_sits_at_the_workers_base_plus_ten_whoever_started_it(monkeypatch):
    """A child process inherits its starter's nice; started from a lowered
    pipeline thread, a relative nice(10) put it at 15, below the index
    maintainer — whose rule is that it yields to parsing."""
    from app.engines import parallel
    # the child's parent watch is a thread for the life of the process: not
    # in the test's (tests/conftest.py, nothing_only_a_child_does_is_done_here)
    monkeypatch.setattr(parallel, "watch_parent", lambda: None)
    base = os.getpriority(os.PRIO_PROCESS, os.getpid())
    seen = {}

    def starter():
        worker_shared._lower_own_priority(config.BACKGROUND_NICE)   # a pipeline thread
        parallel._child_init({}, base)                        # what the child runs first
        seen["child"] = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())
    t = threading.Thread(target=starter)
    t.start()
    t.join(5)
    assert seen["child"] == min(19, base + 10)


def test_a_document_cut_to_nothing_is_marked_without_a_slot(tmp_path, monkeypatch):
    """wikipedia's dump layer, 2026-10-30 (München): 15.76 M of the 18.8 M
    documents left to embed are redirects the current chunker cuts to
    nothing — ~85 % of every stream from rowid 35 M on, each taking a slot
    and 12 ms of cutting to end in `mark_done`. They are marked done with
    their group, in one transaction, never cut and never sent; a document
    that still holds vectors, one cut by an older chunker, and one with
    chunks take the normal path."""
    c, con = _collection(tmp_path)
    rows = con.execute("SELECT rowid AS rid, native_id, uid FROM documents ORDER BY rowid").fetchall()
    assert len(rows) == 3
    empty, holding, stale = rows
    con.execute("UPDATE documents SET chunks=0, tokens=0, fts_version=?", (config.FTS_VERSION,))
    con.execute("UPDATE documents SET fts_version=? WHERE uid=?", (config.FTS_VERSION - 1, stale["uid"]))
    con.commit()
    _feed_once(monkeypatch, con)
    held = embeddings.HeldRead({int(holding["native_id"]): {"c0": {"text": "x", "vector": None}}}, 0, None)
    monkeypatch.setattr(embeddings, "held_chunks", lambda *a, **k: held)
    loaded, sent = [], []
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: loaded.append(row["uid"]) or [])
    monkeypatch.setattr(embeddings, "upsert_book",
                        lambda book_id, *a, **k: sent.append(str(book_id)) or 0)
    assert worker_embed._embed_parallel(con, c, RECIPE, slots=2)
    assert empty["uid"] not in loaded, "never cut"
    assert sorted(loaded) == sorted([holding["uid"], stale["uid"]]), "the others: the normal path"
    done = {u for (u,) in con.execute("SELECT uid FROM documents WHERE embed_done=1")}
    assert done == {r["uid"] for r in rows}, "all three end done"


def test_a_refill_whose_group_was_all_cut_to_nothing_takes_the_next(tmp_path, monkeypatch):
    """The node, 2026-11-01: wikipedia's embed producer raised `pop from empty
    list` every few seconds. A refill fetched a group whose every document the
    current chunker cut to nothing (its redirects); `settle_empty` marked them
    all done and left nothing to queue, and the refill popped anyway. It takes
    the next group instead, and every document ends done."""
    c, con = _collection(tmp_path)
    first = con.execute("SELECT uid FROM documents ORDER BY rowid LIMIT 1").fetchone()["uid"]
    con.execute("UPDATE documents SET chunks=0, tokens=0, fts_version=? WHERE uid != ?",
                (config.FTS_VERSION, first))
    con.commit()
    rows = con.execute("SELECT rowid AS rid, * FROM documents ORDER BY rowid").fetchall()
    assert len(rows) == 3
    groups = [[rows[0]], rows[1:]]                 # one to embed; then a group all cut to nothing
    monkeypatch.setattr(worker_embed, "_embed_candidates", lambda *a: groups.pop(0) if groups else [])
    monkeypatch.setattr(embeddings, "held_chunks", lambda *a, **k: embeddings.HeldRead({}, 0, None))
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: [])
    monkeypatch.setattr(embeddings, "upsert_book", lambda book_id, *a, **k: 0)
    assert worker_embed._embed_parallel(con, c, RECIPE, slots=2)
    done = {u for (u,) in con.execute("SELECT uid FROM documents WHERE embed_done=1")}
    assert done == {r["uid"] for r in rows}, "the one embedded and the two cut to nothing"


def test_a_stream_ends_at_its_refill_when_another_collections_gate_starts_on_its_model(
        tmp_path, monkeypatch, running):
    """München, 2026-11-11: the stream's `keep_going` also asks whether another
    collection's gate runs on its model (app/engines/run_check.py `gating_elsewhere`),
    so what it has in flight finishes and nothing more is sent meanwhile."""
    from types import SimpleNamespace
    from app.engines import run_check
    collection, con = _collection(tmp_path)
    monkeypatch.setattr(db, "get_scope", lambda c: {"embed_mode": "all"})
    # each gate where the worker's parts have it (app/node/worker_*.py)
    for part, name in ((worker_shared, "_license_allows"), (worker_acquire, "_vector_writes_allowed"),
                       (worker, "_embedding_allowed")):
        monkeypatch.setattr(part, name, lambda *a, **k: True)
    monkeypatch.setattr(collections_mod, "recipe_for", lambda c: SimpleNamespace(concurrency=1))
    asked: list = []
    monkeypatch.setattr(worker_embed, "_embed_parallel",
                        lambda con, col, recipe, *, slots, keep_going, may_go_on=None: asked.append(keep_going) or True)
    gating = {"other": None}
    monkeypatch.setattr(run_check, "gating_elsewhere", lambda c: gating["other"])
    assert worker._producer_step(con, collection) is True
    keep_going, = asked
    assert keep_going() is True
    gating["other"] = "normattiva-nemo"
    assert keep_going() is False


def test_a_producer_reads_the_nodes_mode_itself_not_only_the_main_loops_flag(tmp_path, monkeypatch):
    """München, 2026-12-02: the node paused, wikidata's producer selected 130
    documents and deferred 65 every 6 s, 73+ times — `_paused` is set by the
    main loop's round, which a long round holds back. The producer asks the
    one table every gate asks (node_state.runs)."""
    from app.store import node_state
    c, _ = _collection(tmp_path)
    monkeypatch.setattr(config, "WORKER_IDLE_SLEEP", 0.01)
    calls = []
    monkeypatch.setattr(worker, "_producer_step", lambda con, col: calls.append(1) or False)
    monkeypatch.setattr(node_state, "worker_state", lambda con=None: "paused")
    assert not worker_shared._paused.is_set(), "the main loop has not said it"
    try:
        worker._sync_embed_producers([c])
        time.sleep(0.3)
        assert calls == [], "paused by the node's state: nothing selected, nothing sent"
        assert worker._embedding_stands_down()
        monkeypatch.setattr(node_state, "worker_state", lambda con=None: "running")
        monkeypatch.setattr(node_state, "runs", lambda state, activity: state == "running")
        worker._stands_down_read = None         # the read's second has passed
        assert not worker._embedding_stands_down()
    finally:
        threads = [t for t, _ in worker._embed_producers.values()]
        worker._sync_embed_producers([])
        for t in threads:
            t.join(5)


def test_the_deferral_warning_names_its_reasons_with_their_counts(tmp_path, monkeypatch):
    """München, 2026-12-02: "65 document(s) deferred — encoder unreachable,
    busy, timed out or …" named six causes and not which."""
    c, con = _collection(tmp_path)
    _feed_once(monkeypatch, con)
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: [{"text": "x"}])

    def busy(*a, **k):
        raise embeddings.EndpointBusy("the encoder answered 503 no_room_on_device")
    monkeypatch.setattr(embeddings, "upsert_book", busy)
    worker_embed._embed_parallel(con, c, RECIPE, slots=2)
    (msg,) = [r[0] for r in con.execute("SELECT message FROM events WHERE stage='embed' AND level='warn'")]
    assert msg.startswith("3 document(s) deferred: 3 × EndpointBusy: the encoder answered 503 no_room_on_device"), msg
    assert "or the node's mode no longer running" not in msg


def _idle_lines(con) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT message FROM events WHERE stage='embed' AND message LIKE 'embedding idle:%' ORDER BY id")]


def test_an_idle_producer_says_why_once_per_change(tmp_path, monkeypatch):
    """2026-12-04, live: after a restart every producer slept at "no work"
    nine minutes, the card at 6 W, work ready, and not one line said which
    refusal held them. The producer names it: once per change, again every
    IDLE_SAY_EVERY_S while it holds — but "nothing to embed" only once."""
    from app.engines import run_check
    c, con = _collection(tmp_path)
    monkeypatch.setattr(db, "get_scope", lambda c: {"embed_mode": "all"})
    # each gate and each hold where the worker's parts have it (app/node/worker_*.py)
    for part, name in ((worker_shared, "_license_allows"), (worker_acquire, "_vector_writes_allowed")):
        monkeypatch.setattr(part, name, lambda *a, **k: True)
    for part, name in ((worker, "_integrity_halts"), (worker_deferrals, "_endpoint_pause_holds"),
                       (worker_publish, "_endpoint_busy_holds"), (worker_publish, "_preload_holds")):
        monkeypatch.setattr(part, name, lambda *a, **k: False)
    held = {"why": "model http://gpu-enc m is being looked at by the look of beta (since 20:29:40Z)"}

    def gate(con, collection, *, stop=None):
        run_check._why_local.why = held["why"]
        return held["why"] is None
    monkeypatch.setattr(worker.backend_gate, "embed_allowed", gate)
    monkeypatch.setattr(worker_acquire, "_quarantine_allows", lambda *a, **k: True)
    worker_embed._idle_said.pop(c.name, None)

    def step():
        worker_shared._idle_local.why = None
        if not worker._producer_step(con, c):
            worker_embed._say_idle(con, c)

    step(); step(); step()
    assert _idle_lines(con) == [f"embedding idle: {held['why']}"], "said once while it holds"
    clock = {"t": time.monotonic() + worker_embed.IDLE_SAY_EVERY_S + 1}
    monkeypatch.setattr(worker.time, "monotonic", lambda: clock["t"])
    step()
    assert len(_idle_lines(con)) == 2, "said again after IDLE_SAY_EVERY_S"
    # the gate lets it through; nothing waits: the resting state, said once
    held["why"] = None
    monkeypatch.setattr(worker_embed, "_embed_candidates", lambda *a, **k: [])
    step()
    clock["t"] += worker_embed.IDLE_SAY_EVERY_S + 1
    step()
    assert _idle_lines(con)[2:] == [f"embedding idle: {worker_embed.NO_CANDIDATES}"]
    # embedding switched off names its mode
    monkeypatch.setattr(db, "get_scope", lambda c: {"embed_mode": "none"})
    step()
    assert _idle_lines(con)[-1] == "embedding idle: embedding is off for it (embed_mode 'none')"


def test_every_refusal_on_the_producers_path_names_itself(tmp_path, monkeypatch):
    """No `return False` on the producer's path is silent: each sets the
    reason `_say_idle` reads, so "no reason given" is a defect."""
    import ast
    import inspect
    for fn in (worker._producer_step, worker._embedding_allowed):
        tree = ast.parse(inspect.cleandoc("\n" + inspect.getsource(fn)))
        bare = [n.lineno for n in ast.walk(tree)
                if isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) and n.value.value is False]
        allowed = 1 if fn is worker._producer_step else 0      # the one after `_embedding_allowed`, which names its own
        assert len(bare) == allowed, f"{fn.__name__}: a bare `return False` at line(s) {bare}"


def test_a_producer_held_by_its_tables_first_index_build_says_so(tmp_path, monkeypatch):
    """München, 2026-12-04: pubmed allowed, 1,014 candidates, nothing embedded
    and nothing said — its first vector index build stood writers down (by
    design). The idle line names it."""
    from app.store import vector_index
    c, con = _collection(tmp_path)
    monkeypatch.setattr(db, "get_scope", lambda c: {"embed_mode": "all"})
    monkeypatch.setattr(worker_shared, "_license_allows", lambda *a, **k: True)
    worker_embed._idle_said.pop(c.name, None)
    vector_index._rewriting.add(str(c.lance_dir))
    try:
        worker_shared._idle_local.why = None
        assert worker._producer_step(con, c) is False
        worker_embed._say_idle(con, c)
    finally:
        vector_index._rewriting.discard(str(c.lance_dir))
    assert _idle_lines(con) == [("embedding idle: its vector table is being rewritten (a compaction, "
                                 "or its first index build): writers stand down until it ends")]


def test_a_stream_reads_the_nodes_mode_at_most_once_a_second(monkeypatch):
    """wikidata's stream opened node.sqlite and ran its schema before every
    document it submitted: 4 of 10 py-spy samples (München, 2026-12-24). The
    mode is read at most every STANDS_DOWN_READ_S; a pause is seen within it,
    the main loop's own flags at once."""
    from app.store import node_state
    reads = []
    state = ["running"]
    monkeypatch.setattr(node_state, "worker_state", lambda con=None: reads.append(1) or state[0])
    monkeypatch.setattr(config, "STANDS_DOWN_READ_S", 1.0)
    for i in range(1000):
        assert not worker._embedding_stands_down(now=100.0 + i * 0.0005)
    assert len(reads) == 1, "one read for a thousand documents within the second"
    state[0] = "paused"
    assert not worker._embedding_stands_down(now=100.9), "within the second: the last read"
    assert worker._embedding_stands_down(now=101.0), "the next second: read again, paused"
    assert len(reads) == 2
    worker_shared._paused.set()
    try:
        state[0] = "running"
        assert worker._embedding_stands_down(now=101.1), "the main loop's flag, at once"
    finally:
        worker_shared._paused.clear()



def _stretch(con, spec):
    """Rows after the fixture's: `spec` a list of (count, empty?)."""
    n = con.execute("SELECT max(rowid) FROM documents").fetchone()[0]
    con.execute("BEGIN")
    for count, empty in spec:
        for _ in range(count):
            n += 1
            con.execute("INSERT INTO documents(uid, native_id, source, path, in_scope, rdf_done, fts_done, "
                        "embed_done, chunks, tokens, fts_version) VALUES (?,?,?,?,1,1,1,0,?,?,?)",
                        (f"s:{n}", str(10_000 + n), "s", f"/s/{n}", 0 if empty else 1, 0 if empty else 5,
                         config.FTS_VERSION))
    con.execute("COMMIT")


def _counted_stream(con, c, monkeypatch):
    from app.engines import parallel
    from app.hold import chunk_text
    reads, held_reads, loaded = [], [], []

    def candidates(_con, _scope, limit, _collection):
        reads.append(limit)
        return con.execute("SELECT rowid AS rid, * FROM documents WHERE embed_done=0 "
                           "ORDER BY rowid LIMIT ?", (limit,)).fetchall()
    monkeypatch.setattr(worker_embed, "_embed_candidates", candidates)
    monkeypatch.setattr(embeddings, "held_chunks",
                        lambda c, ids: held_reads.append(len(ids)) or embeddings.HeldRead({}, 0, None))
    monkeypatch.setattr(chunk_text, "take", lambda *a, **k: {})
    monkeypatch.setattr(parallel, "chunks_for_rows", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no pool")))
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: loaded.append(row["uid"]) or [])
    monkeypatch.setattr(embeddings, "upsert_book", lambda book_id, *a, **k: 0)
    assert worker_embed._embed_parallel(con, c, RECIPE, slots=2)
    return reads, held_reads, loaded


def test_a_stretch_of_empty_documents_is_settled_in_wide_reads(tmp_path, monkeypatch):
    """wikipedia-nemo, 2026-12-24 (München): 14,530 redirects waiting in a
    window of 20,000 rowids, settled 130 a group: a candidate read, a held
    read and a transaction each, on the stream's own thread
    (docs/notes/settle-empty-ahead.md). A read three quarters empty doubles
    the next, up to EMBED_SETTLE_READ_MAX."""
    c, con = _collection(tmp_path)
    _stretch(con, [(6000, True)])
    reads, held_reads, loaded = _counted_stream(con, c, monkeypatch)
    assert con.execute("SELECT count(*) FROM documents WHERE embed_done=0").fetchone()[0] == 0
    group = reads[0]
    assert max(reads) <= config.EMBED_SETTLE_READ_MAX + group
    assert len(held_reads) <= 8, held_reads                # 6,003 / 128 = 47 before
    # the candidate reads are the held ones and a tail: the read that ends the stream, and the reads made
    # while the fixture's three real documents are still being written (unmarked, so read again and
    # dropped as seen). How many depends on when the writer's commit lands: 8 to 10 reads under load
    # (2026-12-26, a deploy's run: [128, 130, 258, 514, 1026, 2050, ...], 10), held reads 7 every time
    assert len(reads) <= len(held_reads) + 3, (len(reads), reads, held_reads)
    assert not any(u.startswith("s:") for u in loaded), "an empty one is never cut"


def test_a_wide_read_gives_back_the_real_documents_beyond_a_group(tmp_path, monkeypatch):
    """Real documents after a stretch of empty ones: a wide read keeps a group
    of them in its queue, and the rest go back to the selection. Each is
    embedded once, and the read narrows to a group again."""
    c, con = _collection(tmp_path)
    _stretch(con, [(1500, True), (400, False), (300, True)])
    reads, _, loaded = _counted_stream(con, c, monkeypatch)
    assert con.execute("SELECT count(*) FROM documents WHERE embed_done=0").fetchone()[0] == 0
    real = [u for u in loaded if u.startswith("s:")]
    assert len(real) == 400 == len(set(real)), "each real document once"
    widest = reads.index(max(reads))
    assert max(reads) > 4 * reads[0], "it widened over the empty stretch"
    assert any(r < 2 * reads[0] for r in reads[widest + 1:]), "a group again at the real ones"


def test_a_collection_without_empty_documents_reads_a_group_at_a_time(tmp_path, monkeypatch):
    c, con = _collection(tmp_path)
    _stretch(con, [(600, False)])
    reads, _, loaded = _counted_stream(con, c, monkeypatch)
    assert max(reads) < 2 * reads[0], reads           # a group, plus what is in flight
    assert len([u for u in loaded if u.startswith("s:")]) == 600
