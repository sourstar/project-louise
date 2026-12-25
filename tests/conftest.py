"""Shared pytest fixtures — isolated DATA_DIR/CORPUS_DIR/CONFIG_DIR per test.

Nothing here touches the real /data or /corpus; every test gets its own
tmp_path-backed copy so tests never interfere with each other or with a real
deployment.
"""
import os
import shutil
import sys
from pathlib import Path

import pytest

# the web's background warm of the question path's models (app/ask/warmup.py)
# is off in tests: a test that starts the app talks to no model server
os.environ["LOUISE_WARMUP"] = "0"
# nor does the worker's resident keeper run in a test's worker
# (app/engines/resident.py): the tests of it call its beat themselves
os.environ["LOUISE_RESIDENT"] = "0"
# nor is the dead-man's switch armed in the test process by a worker or a web
# started inside it (app/format/deadman.py): its own tests arm it in a child
os.environ["LOUISE_DEADMAN_S"] = "0"

FIXTURE_CORPUS = Path(__file__).parent / "fixtures" / "gutenberg-mini" / "corpus"

#: the signals a command or a tool takes over for its stop (07 §7.7)
_STOP_SIGNALS = tuple(getattr(__import__("signal"), n) for n in ("SIGTERM", "SIGINT", "SIGHUP", "SIGALRM")
                      if hasattr(__import__("signal"), n))


@pytest.fixture(autouse=True)
def the_process_default_viewer_is_restored():
    """The web's lifespan (`with TestClient(api.app)`) makes this process one
    that answers readers (app/ask/viewing.py `serve_readers`: outside a request,
    nobody is looking). Each test ends with the default it began with, so a
    test after it is not shown less by the order the suite runs in."""
    from app.ask import viewing
    saved = viewing._default
    yield
    viewing._default = saved


#: what a test waits for a run check's look it started (`run_check.GATE_WAIT_S`,
#: 20 s on the node): a look over a test's fake encoder takes 4-7 s here, and
#: a node staging run beside its own work took longer than 20 s for seven of
#: them (München, 2026-12-24, ae3ba3d: the query side's gate still running at
#: the assert). The wait ends when the look does, so a quick look costs no more
GATE_WAIT_IN_TESTS_S = 180.0


@pytest.fixture(autouse=True)
def a_test_waits_for_the_look_it_started(monkeypatch):
    """A test that asks `embed_allowed` for a verdict gets the look's verdict,
    not the answer given beside a look still running because the machine was
    busy. A test of that answer sets GATE_WAIT_S itself (tests/test_gate_pass.py)."""
    from app.engines import run_check
    monkeypatch.setattr(run_check, "GATE_WAIT_S", GATE_WAIT_IN_TESTS_S)
    yield


@pytest.fixture(autouse=True)
def the_room_reads_no_measured_costs(monkeypatch, tmp_path_factory):
    """`app/model_costs.json` is the node's measurement (München, 2026-12-23),
    shipped with the code. The room's rules are tested on the costs a test
    states, never on what the node measured: the shipped file named
    vega-bge-m3 9.8 s back parked, where three tests' estimates read 0.4 s.
    A test that wants costs points COSTS_FILE at its own file."""
    from app.engines import room_order
    monkeypatch.setattr(room_order, "COSTS_FILE", tmp_path_factory.getbasetemp() / "no-model-costs.json")
    room_order._costs[0] = None
    yield
    room_order._costs[0] = None


@pytest.fixture(autouse=True)
def the_process_makes_manifests_again():
    """The web's entry point (app/surfaces/web_main.py) makes this process one that
    never makes a manifest (`db.never_make_manifests`). A test that runs it
    in the suite (tests/test_log_file.py) left every later test unable to
    open a fresh collection (2026-12-16: tests/test_catalog_index.py, 12
    errors, only after it). Each test ends with the setting it began with."""
    from app.store import db
    saved = db._MAKES_MANIFESTS
    yield
    db._MAKES_MANIFESTS = saved


@pytest.fixture(autouse=True)
def signal_handlers_are_restored():
    """A test that runs a command or a tool IN THIS PROCESS (louise.main,
    tools/measure/*.main) lets it install its own SIGTERM/SIGINT handler —
    and most never put the previous one back, harmless in the process of
    their own they run in in production. In the suite it LEAKED into every
    later test (2026-11-18, the full ordered run: tests/test_stop_orphans
    "DID NOT RAISE Stopped" and test_process_signals failed there and only
    there, and the run's own SIGTERM surfaced as wikitext_identity's
    KeyboardInterrupt 400 files later). Each test now ends with the handlers
    it began with."""
    import signal
    saved = {s: signal.getsignal(s) for s in _STOP_SIGNALS}
    yield
    for s, h in saved.items():
        if signal.getsignal(s) is not h and h is not None:
            signal.signal(s, h)


@pytest.fixture(autouse=True)
def nothing_only_a_child_does_is_done_here():
    """A pool's stand-in on threads runs the pool's initializer in THIS
    process; what only a CHILD does must not run here, since nothing undoes
    it for the rest of the session (2026-11-18, the full ordered run): the
    parent watch (`parallel.watch_parent`, a thread that polls for ever) —
    eight of them spun without pause in every later test that made
    `time.sleep` a no-op, and the vega gate's 2.7 s took 30 min a test — and
    the children's nice, +10 on pytest itself for every pool."""
    import threading
    before = {t.ident for t in threading.enumerate() if t.name == "parent-watch"}
    nice = os.nice(0) if hasattr(os, "nice") else None
    yield
    started = [t for t in threading.enumerate()
               if t.name == "parent-watch" and t.ident not in before]
    now = os.nice(0) if hasattr(os, "nice") else None
    if started or now != nice:
        pytest.fail(f"this test did in the test process what only a pool's child does: "
                    f"{len(started)} parent-watch thread(s) started, nice {nice} -> {now} "
                    f"(run the pool's own initializer, not parallel.child_start's)",
                    pytrace=False)


@pytest.fixture(autouse=True)
def fresh_worker_state():
    """Module-level cursors and memos are per PROCESS, so one test's
    completed walk must not decide the next test's selection (that leak
    is exactly the bug the re-index cursor's key had in production)."""
    from app.store import cpu_limit
    from app.engines import encoder_gate, encoder_timeouts, parallel, sched, translate
    from app.ask import language_plan
    from app.node import sizing, worker
    from app.node import worker_publish
    from app.node import worker_maintain
    from app.node import worker_models
    from app.node import worker_embed
    from app.node import worker_fts
    from app.node import worker_shared
    from app.bundles import genesis
    from app.rage import dispatch
    dispatch.reset()
    encoder_timeouts.reset()
    encoder_gate.reset()
    language_plan.reset()
    translate.reset()
    sched.scheduler().reset()
    sizing.sizer().reset()
    worker_embed.reset_reindex_cursors()
    worker.reset_query_priority_memo()
    worker_embed.reset_phase_memo()
    worker_shared._prefetch_last.clear()
    # a text-index batch parsed ahead belongs to the test that started it
    worker_fts.drop_fts_ahead()
    worker_maintain._vindex_last.clear()
    worker_maintain._vlight_last.clear()
    genesis.reset_revisit_state()
    parallel.forget_prefetched()
    parallel.forget_users()
    parallel.reset_failures()
    # the rows the lane deferred are asked, never waited for, again: one
    # test's deferral must not decide the next test's wait
    parallel.forget_deferred()
    # nor the rows that did not come back alone from a process of their own
    parallel.forget_gone_alone()
    # nor what a part's rows were seen to need (pool-learns-memory.md), nor
    # a test's in-process `_child_init`, which turns the measuring of rows on:
    # a later test's own VmHWM reading must stay this process's own
    parallel.forget_learned()
    parallel._measures = False
    parallel._life_peak = 0
    # nor a journal of what this process parses, nor a suspect of one before it
    from app.engines import parse_journal
    parse_journal.reset()
    # the give-back threshold is raised by a part whose heap is held: in a
    # whole-suite process an earlier in-process part left it past the heap a
    # later test states (2026-11-24, the Tensor session's full run)
    parallel._trim_floor = parallel.TRIM_ABOVE_BYTES
    # the node profile's cached limit and each collection's watch of it
    cpu_limit.reset()
    worker._cpu_watches.clear()
    # nor the node's mode as a stream last read it (`_embedding_stands_down`)
    worker._stands_down_read = None
    # the beat reaches `_log_shares` now; its 600 s throttle must not carry
    # one test's log into the next
    worker_publish._last_shares_log = 0.0
    worker_publish._last_keeps_read = 0.0
    # the node's mode of use as the worker last acted on it, and what a
    # reader of it remembers for a second (app/store/node_mode.py)
    worker_models._node_mode_seen[:] = [None, None]
    from app.store import node_mode
    node_mode.forget()
    # nor when the voices were last looked at, nor a ping that failed (app/ask/voice_ping.py)
    from app.ask import voice_ping
    voice_ping.reset()
    # nor the phrases that cover the wait: their worker, its queue, its failures (app/ask/fillers.py)
    from app.ask import fillers
    fillers.reset()
    # nor a collection yielding to the worker's memory (app/engines/memory_yield.py)
    from app.engines import memory_yield
    memory_yield.reset()
    # nor what the pool's progress watcher has said (app/engines/pool_progress.py)
    from app.engines import pool_progress
    pool_progress.reset()
    # nor what a stage noted of its steps (app/node/stage_progress.py)
    from app.node import stage_progress
    stage_progress.reset()
    # nor the worker's start: a test's embedding never waits for the keeper's
    # preload (app/engines/resident.py `holds_embedding`) unless the test says when
    # the worker started
    from app.node import worker_publish
    from app.node import worker_maintain
    from app.node import worker_models
    from app.node import worker_embed
    from app.node import worker_fts
    from app.node import worker_shared
    worker_publish._BORN = -1e9
    worker_publish._preload_said.clear()
    # the annotations cascade's memos: its graph, its listings, its decisions
    from app.hold import cascade, cascade_keeper
    cascade.reset()
    cascade_keeper.reset()
    # nor a voice pin's idle timer (app/ask/speech.py `pinned`): armed by one test, a
    # later test's question released it and logged it in that test's events
    # (test_translate_model's page log, 2026-12-10, after 71c55f81)
    from app.ask import speech
    with speech._lock:
        for t in speech._timers.values():
            t.cancel()
        speech._timers.clear()
        speech._in_flight.clear()
    # nor a person's question's chain (app/ask/question_chain.py): one test's relay answer
    # left live would narrow the next test's question protection to its stages
    from app.ask import question_chain
    question_chain.reset()
    yield


@pytest.fixture(autouse=True)
def query_traces_stay_in_tmp(monkeypatch, tmp_path_factory):
    """An admin's question is traced into `<LOUISE_ROOT>/state/query-traces`
    (app/ask/query_trace.py), and a test that asks as the admin without
    isolated_config resolved that root to the machine's real /data
    (architecture's test machine, 2026-11-26: a /v1/chat/completions test's
    line landed in /data/state/query-traces and tripped other branches' /data
    guard). Every test's traces go to a temporary directory of its own; a
    test that reads them patches `trace_dir` itself."""
    from app.ask import query_trace
    d = tmp_path_factory.mktemp("query-traces")
    monkeypatch.setattr(query_trace, "trace_dir", lambda: d)
    yield d


@pytest.fixture(autouse=True)
def no_runner_says_what_it_holds(monkeypatch):
    """app/engines/model_load.py asks a model's runner (`GET <server>/system`) whether
    the model is loaded before a request. No test's fake encoder, reranker or
    chat server has that route, and the hosts they name do not exist: every
    test runs as against a runner that cannot say — exactly the behaviour
    before the warm existed — unless it fakes a runner itself
    (tests/test_model_load.py)."""
    from app.engines import model_load, resident
    model_load.reset()
    # what the keeper noted of a model at rest comes from those readings, and
    # is per process too: one test's must not be the next one's weights
    resident._rested.clear()
    monkeypatch.setattr(model_load, "_fetch_system", lambda server: None)
    yield
    model_load.reset()
    resident._rested.clear()


@pytest.fixture(autouse=True)
def no_park_is_remembered_from_another_test():
    """How long a model's last park took is kept per process
    (`model_evict._park_took`), and is a test's own: tests/hold/
    test_park_cycles.py's "None before the first park" failed whenever
    tests/test_parking.py had parked the same model on the same address
    before it in the run (found 2026-11-26, the day Tensor's ordered suite
    found two of the same kind)."""
    from app.engines import model_evict
    model_evict._park_took.clear()
    yield
    model_evict._park_took.clear()


@pytest.fixture(autouse=True)
def no_served_weights_are_remembered():
    """app/engines/encoder_resolve.py caches, per process, the weights each model on
    a server states. A test's fake server must not answer for the next."""
    from app.engines import encoder_resolve
    encoder_resolve.reset_cache()
    yield
    encoder_resolve.reset_cache()


@pytest.fixture(autouse=True)
def no_origin_is_asked_for_a_run(monkeypatch):
    """A create that names no run asks the origin for its latest complete
    one (app/hold/origin_run.py `determine`, (c)) — never the real origin in
    a test: it lists no run here, unless a test gives its own fetchers
    (tests/hold/test_run_determined.py)."""
    from app.hold import origin_run
    monkeypatch.setattr(origin_run, "_ask_origin", lambda: (
        lambda spec, recs, **k: {r.rel_path: None for r in recs}, lambda spec: ()))


@pytest.fixture(autouse=True)
def no_model_is_pinned(monkeypatch):
    """app/engines/model_pins.py pins a LocalAI model while it processes. No test's
    runner has LocalAI's pin API and its hosts do not exist, so nothing is
    pinned unless a test fakes the runner itself (tests/test_model_pins.py)."""
    from app.engines import model_pins
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: False)
    model_pins._retry_after.clear()
    yield


@pytest.fixture(autouse=True)
def no_disk_floor(monkeypatch):
    """The vector store's free-space floor (app/store/disk_guard.py, 32 GiB) is the
    HOST's business: a runner with less free disk deferred every vector
    import in three unrelated tests (test_accept's survivor 2026-10-19,
    test_deprecate and test_bundle_worker 2026-10-23, at 19.5 GiB free). The
    tests of the floor set their own values (tests/test_disk_guard.py)."""
    from app.store import config
    monkeypatch.setattr(config, "VECTORS_MIN_FREE_GB", 0.0)
    monkeypatch.setattr(config, "VECTORS_MIN_FREE_FRACTION", 0.0)


@pytest.fixture(autouse=True)
def a_fresh_torrent_session():
    """The process-wide libtorrent session (app/acquire/transport_torrent.py)
    is shut down after any test that started one, so the next starts clean.
    The single-survivor test meshes it into a private DHT with changed
    settings and others leave torrents in it; a later test inheriting that
    failed only in the full suite (2026-10-08)."""
    yield
    from app.acquire import transport_torrent as tt
    if tt._session is not None:
        tt.shutdown_session()


@pytest.fixture(autouse=True)
def no_checkout_config(tmp_path_factory, monkeypatch):
    """No test reads the checkout's own config: CONFIG_DIR is an empty
    directory unless the test (or `isolated_config`) points it elsewhere.
    It used to fall back to `.`, and with the repo's pre-Codex
    `collections/gutenberg.toml` gone (2026-10-08) a test that never chose
    a config would otherwise have read whatever the working tree held."""
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path_factory.mktemp("no-config")))


#: The real data directory and node root, read ONCE at import, before any
#: fixture repoints the environment — what the guard below must watch.
_REAL_DATA = Path(os.getenv("DATA_DIR", "/data"))
_REAL_ROOT = Path(os.getenv("LOUISE_ROOT") or _REAL_DATA)


@pytest.fixture(scope="session", autouse=True)
def no_real_root_between_tests(tmp_path_factory):
    """BETWEEN two tests too, the environment names no real root. Each test
    gets its own stand-in (`no_real_data_dir`, below), but its monkeypatch is
    undone at teardown, and a daemon thread that outlives its test — a cold
    start's publisher (app/engines/model_load.py), a load behind its caller, a beat —
    reads LOUISE_ROOT at CALL time: in that window it resolved the CONTAINER's
    root. Staging of f616b5e, 2026-11-29: /data/state/node.sqlite went from
    4,096 to 45,056 bytes during two tests of tests/test_model_load.py that
    touch no store. For the whole session the environment, and config's
    import-time DATA_DIR, point at an empty stand-in; the guard below still
    stamps the real paths (`_REAL_ROOT`, read at import)."""
    from app.store import config
    empty = tmp_path_factory.mktemp("session-root")
    mp = pytest.MonkeyPatch()
    mp.setenv("LOUISE_ROOT", str(empty))
    mp.setenv("DATA_DIR", str(empty))
    mp.setattr(config, "DATA_DIR", empty)
    yield empty
    mp.undo()


@pytest.fixture(autouse=True)
def no_real_data_dir(tmp_path_factory, monkeypatch):
    """No test resolves the real data directory: `config.DATA_DIR` is an
    empty directory unless the test (or `isolated_config`) points it
    elsewhere. Tests that build a collection from `tmp_path` alone ran fts,
    whose reference store sits beside DATA_DIR, and created the real
    /data/refs.db (2026-10-08)."""
    from app.store import config
    empty = tmp_path_factory.mktemp("no-data")
    monkeypatch.setattr(config, "DATA_DIR", empty)
    # AND the environment, which `config.louise_root()` reads at call time: a
    # node's container sets LOUISE_ROOT to the real /data, so every test
    # without `isolated_config` resolved the node's own state — the suite
    # run on the node wrote /data/state/.model-pins.lock (2026-10-27), and
    # with LOUISE_ROOT pointed at a stand-in, node.sqlite and trust.json too
    monkeypatch.setenv("LOUISE_ROOT", str(empty))
    monkeypatch.setenv("DATA_DIR", str(empty))


@pytest.fixture(autouse=True)
def no_real_memory_counter(tmp_path_factory, monkeypatch):
    """No test reads the cgroup the suite runs in (app/engines/oom_hold.py): a pool
    test whose child dies would otherwise ask the real `memory.events`, and a
    kill the kernel made elsewhere in the container would read as its own.
    The baseline, the handler and the kill seen are per test. Nor the
    pool's admission (`scheduled_checks.cgroup_memory`): since every part
    reserves (2026-12-03, `parallel.UNDECLARED_PART_PEAK_BYTES`), a suite run
    in a full container would defer a test's parts; a test of the room sets
    its own reading."""
    from app.engines import oom_hold
    from app.node import scheduled_checks
    absent = str(tmp_path_factory.mktemp("no-cgroup") / "absent")
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", absent)
    monkeypatch.setattr(scheduled_checks, "CGROUP_DIR", absent)
    oom_hold._reset()
    yield
    oom_hold._reset()


@pytest.fixture(autouse=True)
def the_real_node_store_is_never_touched():
    """app/store/node_state.py resolves `<LOUISE_ROOT or DATA_DIR>/state/node.sqlite`
    — on a node's volume, that node's LIVE mode. Two tests without
    `isolated_config` once wrote `worker_state=running` there (review,
    2026-09-13): run with a node's /data mounted, the suite would resume a
    paused node. Any test that creates or changes the real store fails.

    Nor anything else under the real data directory: three tests created
    `/data/refs.db` through a path frozen at import (2026-10-08). Absent
    before, it must be absent after; present (a node's volume mounted), its
    top level and the entries in it must be unchanged — one listing and a
    stat per entry, never a walk of a node's tree."""
    data = _REAL_DATA
    real = _REAL_ROOT / "state" / "node.sqlite"

    def _stamp():
        out = []
        for p in (real, real.with_name(real.name + "-wal"),
                  real.with_name("rechecked.json"), real.with_name("trust.json"),
                  real.with_name("model-pins.json"), real.with_name(".model-pins.lock")):
            try:
                st = p.stat()
                out.append((st.st_size, st.st_mtime_ns))
            except OSError:
                out.append(None)
        return out

    def _data_stamp():
        try:
            entries = sorted(data.iterdir())
        except OSError:
            return None
        out = []
        for p in [data, *entries]:
            try:
                out.append((p.name, p.stat().st_mtime_ns))
            except OSError:
                out.append((p.name, None))
        return out

    before, data_before = _stamp(), _data_stamp()
    yield
    assert _stamp() == before, \
        f"this test touched the real node store {real} — give it isolated_config"
    data_after = _data_stamp()
    assert data_after == data_before, \
        f"this test created or changed something under the real {data} " \
        f"({sorted(n for n, _ in data_after or []) if data_before is None else 'changed entries'}) " \
        f"— give it isolated_config, or resolve the path at call time"


@pytest.fixture(autouse=True)
def serial_parse_pool(monkeypatch):
    """Every test runs the in-process parse path (app/engines/parallel.py): a
    monkeypatch cannot reach a spawned child, and the pool's own tests opt
    back in explicitly (PARSE_PROCESSES=2)."""
    from app.store import config
    monkeypatch.setattr(config, "PARSE_PROCESSES", 1)
    monkeypatch.setattr(config, "BUILD_WHOLE_QUOTA", False)
    # Lance's leaking calls in-process (app/store/lance_child.py): a monkeypatch or
    # a stand-in dataset cannot reach a spawned child; its own tests opt in
    monkeypatch.setattr(config, "LANCE_CHILD", False)
    # the gate on its own load (app/engines/gate_twin.py) asks the model server's
    # config API, which no stand-in serves; its own tests opt in
    monkeypatch.setattr(config, "GATE_TWIN", False)
    # the web's idle trim (app/engines/idle_trim.py) starts no timer thread per
    # TestClient; its own tests drive it. And the process's Lance role is the
    # test's: a web started by one test does not share its Session with the next
    from app.engines import embeddings, idle_trim
    monkeypatch.setattr(idle_trim, "_started", True)
    monkeypatch.setattr(embeddings, "_shared", None)
    monkeypatch.setattr(embeddings, "_session", None)
    monkeypatch.setattr(embeddings, "_session_budget", 0)


@pytest.fixture(autouse=True)
def compiled_textify_answers_as_its_source(monkeypatch):
    """Where the wikidata textifier is COMPILED (mypyc; docs/notes/
    python-hot-spots.md "E"), every text a test asks of it is asked of its
    source too, and a test whose two answers differ fails: the plugin's
    tests, the pack's records builds — every entity of the suite — become
    an identity check of the compiled module, at no extra test. Where it
    is not compiled (a tree without the build), nothing is wrapped."""
    import sys
    live = sys.modules.get("app.plugins.wikidata.textify")
    if live is None:
        return
    from app.plugins.wikidata import pure
    if not pure.is_compiled(live):
        return
    source = pure.textify()

    def checked(name):
        compiled_fn, source_fn = getattr(live, name), getattr(source, name)

        def call(*args, **kw):
            try:
                got = ("text", compiled_fn(*args, **kw))
            except Exception as e:  # noqa: BLE001 — the same failure is the same answer
                got = ("raised", type(e).__name__, str(e), e)
            try:
                want = ("text", source_fn(*args, **kw))
            except Exception as e:  # noqa: BLE001
                want = ("raised", type(e).__name__, str(e), e)
            assert got[:3] == want[:3], f"compiled textify.{name} differs from its source: {got[:3]!r} != {want[:3]!r}"
            if got[0] == "raised":
                raise got[3]
            return got[1]
        call.__wrapped__ = compiled_fn          # the compiled function itself, unchecked
        return call

    for name in ("entity_text", "history_text"):
        monkeypatch.setattr(live, name, checked(name))


@pytest.fixture
def corpus_dir(tmp_path) -> Path:
    dest = tmp_path / "corpus"
    shutil.copytree(FIXTURE_CORPUS, dest)
    return dest


def gutenberg_books(dest: Path, n: int, first: int = 20000) -> Path:
    """A gutenberg corpus of `n` books at `dest`, cycled from the mini
    fixture's three under new ids (~2.5 KB each): enough rows for a build of
    several pages (a page is at least 50 records, app/pack/build.py)."""
    templates = sorted(p for p in FIXTURE_CORPUS.iterdir() if p.is_dir())
    for k in range(n):
        src = templates[k % len(templates)]
        old, new = src.name, str(first + k)
        (dest / new).mkdir(parents=True)
        for f in src.iterdir():
            (dest / new / f.name.replace(old, new)).write_bytes(
                f.read_bytes().replace(old.encode(), new.encode()))
    return dest


@pytest.fixture
def data_dir(tmp_path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def config_dir(tmp_path) -> Path:
    d = tmp_path / "config"
    d.mkdir()
    return d


@pytest.fixture
def isolated_config(request, monkeypatch, corpus_dir, data_dir, config_dir):
    """Point app.store.config at temp dirs for the duration of one test."""
    from app.store import config

    monkeypatch.setattr(config, "CORPUS_DIR", corpus_dir)
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_PATH", data_dir / "manifest.db")
    monkeypatch.setattr(config, "FTS_DIR", data_dir / "fts")
    monkeypatch.setattr(config, "LANCE_DIR", data_dir / "lancedb")
    # pubmed's derived packs go beside the corpus by default — tests that
    # read the committed fixture in place must not leave a .pack/ in it
    monkeypatch.setattr(config, "PUBMED_PACK_DIR", data_dir / "pubmed-pack")
    # an EXPORT_DIR in the environment running the suite must not send the
    # tests' exports to it; the tests that want one set their own
    monkeypatch.setattr(config, "EXPORT_DIR", None)
    # a build area in the environment running the suite must not place the
    # tests' vector tables there; the tests that want one set their own
    monkeypatch.setattr(config, "BUILD_DIR", None)
    # the parse pool (app/engines/parallel.py) is exercised by its own tests; every
    # other test runs the in-process serial path — same results, no children
    monkeypatch.setattr(config, "PARSE_PROCESSES", 1)
    monkeypatch.setenv("CONFIG_DIR", str(config_dir))
    # THE DEFAULT COLLECTION IS A CODEX COLLECTION (2026-10-08: the pre-Codex
    # shape and its synthesized default are gone): gutenberg from the test
    # recipe over this test's corpus, its encoder the Codex's own.
    _codex_default(request, monkeypatch, corpus_dir, data_dir, config_dir)
    config.ensure_dirs()
    return config


_CODEX_TEMPLATE: dict = {}


def _codex_template():
    """gutenberg from the test recipe, created ONCE per session (a Codex,
    its calibration member, its SHARD) and copied wherever a test wants a
    Codex collection: the tree is content-addressed, so every copy is the
    same collection."""
    import atexit
    import tempfile

    from app.hold import collection as col
    from tests.hold.conftest import KEY, NOW, PLATFORM, fake_embed, fake_query_embed
    from tests.hold.test_template import recipe
    if "root" not in _CODEX_TEMPLATE:
        tmpl = Path(tempfile.mkdtemp(prefix="codex-default-"))
        # removed when the session ends: 507 runs left 1.5 GB of these in /tmp
        atexit.register(shutil.rmtree, tmpl, ignore_errors=True)
        (tmpl / "collections").mkdir()
        codex = col.create_from_recipe(tmpl / "collections", "gutenberg", recipe(), platform_image=PLATFORM,
                                       embed=fake_embed, embed_query=fake_query_embed, name="gutenberg",
                                       key=KEY, now=NOW)
        _template_built(tmpl, col)
        _CODEX_TEMPLATE.update(root=tmpl, id=codex.collection_id)
    return _CODEX_TEMPLATE


def _template_built(tmpl: Path, col) -> None:
    """The template is cached for the whole session, so a broken one fails
    every later test at setup (staging 2026-12-15: 57 errors, one cause — a
    fixture had patched `app.hold.collection.shard_dir_of` before
    isolated_config built it, and the tree went to that test's tmp). Checked
    on disk, never through `col`, which may be the patched thing: on a miss
    nothing is cached, the next test builds again, and this one names why."""
    if (tmpl / "collections" / "gutenberg" / "shard" / "codex.json").is_file():
        return
    shutil.rmtree(tmpl, ignore_errors=True)
    here = Path(__file__).resolve().parent

    def from_a_test(f) -> bool:
        m = sys.modules.get(str(getattr(f, "__module__", "")))
        return m is not None and Path(getattr(m, "__file__", None) or "/").resolve().is_relative_to(here)
    patched = sorted(f"{n} (from {f.__module__})" for n, f in vars(col).items() if callable(f) and from_a_test(f))
    raise RuntimeError(
        "the session's Codex template was not built: no collections/gutenberg/shard/codex.json under "
        f"{tmpl}. app.hold.collection is patched here: {', '.join(patched) or 'nothing found'} — a fixture "
        "that patches it must come AFTER isolated_config in the test's arguments")


def codex_collection(name: str = "gutenberg", *, louise_root: Path, config_dir: Path, corpus_dir: Path | None = None,
                     toml_extra: str = "") -> str:
    """A Codex collection named `name` (gutenberg's test Codex) on this
    test's node: its tree under `<louise_root>/collections/<name>/`, its
    file `<config_dir>/collections/<name>.toml` naming the Codex, the
    corpus when given, and `toml_extra` (more file keys, as TOML text).
    Returns the collection_id. THE way a test makes a collection since the
    pre-Codex shape left (2026-10-08)."""
    t = _codex_template()
    shutil.copytree(t["root"] / "collections" / "gutenberg", Path(louise_root) / "collections" / name,
                    dirs_exist_ok=True)
    (Path(config_dir) / "collections").mkdir(parents=True, exist_ok=True)
    body = f'codex = "{t["id"]}"\n'
    if corpus_dir is not None:
        body += f'corpus_dir = "{Path(corpus_dir).as_posix()}"\n'
    (Path(config_dir) / "collections" / f"{name}.toml").write_text(body + toml_extra, encoding="utf-8")
    return t["id"]


def _codex_default(request, monkeypatch, corpus_dir, data_dir, config_dir):
    """The default collection: `codex_collection("gutenberg")` over this
    test's corpus, LOUISE_ROOT pointed at the test's data dir."""
    codex_collection("gutenberg", louise_root=data_dir, config_dir=config_dir, corpus_dir=corpus_dir)
    monkeypatch.setenv("LOUISE_ROOT", str(data_dir))

def pytest_configure(config):
    config.addinivalue_line(
        "markers", "strict_encoder: load collection files as the node does — a file "
                   "naming no [encoder] is refused, never given the test encoder")
    config.addinivalue_line(
        "markers", "own_files(*patterns): files this test writes into a collection's folder itself, "
                   "which no row of app/collection_files.toml claims (fnmatch, from the folder)")
    config.addinivalue_line(
        "markers", "own_refs(*patterns): what this test leaves naming a collection from outside its "
                   "folder itself, which no row of app/collection_refs.toml claims (fnmatch, from the "
                   "test's folder; `<file>#control:<key>` for a value of a SQLite file)")


@pytest.fixture(autouse=True)
def test_collection_files_name_an_encoder(request, monkeypatch):
    """The suite's collection files predate "a collection names its own
    encoder, there is no default" (operator, 2026-09-18) and most name
    none: they were served the env default. Here each such file is given
    the TEST encoder, explicitly — what the removed default was — so the
    hundreds of tests about other things keep testing those things. A test
    about the rule itself is marked `strict_encoder` and loads files as the
    node does (tests/test_no_default_encoder.py)."""
    if request.node.get_closest_marker("strict_encoder"):
        return
    import dataclasses

    from app.engines import collections as collections_mod
    real = collections_mod._load_one

    def load(path, **at):
        c = real(path, **at)
        if c.embed is not None:
            return c
        if c.codex is not None:
            # a Codex file's encoder carries the Codex's space, as the real one
            embed = collections_mod._codex_encoder(
                {"url": TEST_ENCODER.url, "api": TEST_ENCODER.api,
                 "embed_model": TEST_ENCODER.model, "query_model": TEST_ENCODER.model},
                c.codex, str(path))
        else:
            embed = TEST_ENCODER
        return dataclasses.replace(c, embed=embed)
    monkeypatch.setattr(collections_mod, "_load_one", load)

    # and a Collection a test builds by hand, with no encoder, is resolved
    # to the same test encoder rather than refused
    real_recipe_for = collections_mod.recipe_for

    def recipe_for(collection):
        try:
            return real_recipe_for(collection)
        except collections_mod.NoEncoder:
            return TEST_ENCODER
    monkeypatch.setattr(collections_mod, "recipe_for", recipe_for)
    # the file's own recipe, before the text load (app/engines/text_load.py), the same way
    real_file_recipe_for = collections_mod.file_recipe_for

    def file_recipe_for(collection):
        try:
            return real_file_recipe_for(collection)
        except collections_mod.NoEncoder:
            return TEST_ENCODER
    monkeypatch.setattr(collections_mod, "file_recipe_for", file_recipe_for)


def _test_encoder():
    from app.engines.collections import EmbedRecipe
    return EmbedRecipe(url="http://host.docker.internal:11434", api="ollama",
                       model="qwen3-embedding-8k:latest", dtype="f32", ctx=8192)


TEST_ENCODER = _test_encoder()


@pytest.fixture(autouse=True)
def _catalog_writers_closed():
    """app/store/catalog.py keeps one writer per collection for the worker's life;
    a test's collection lives for one test."""
    yield
    from app.store import catalog, fts
    catalog.close_all()
    fts.close_all()       # the same: one writer per index, kept for the worker's life


@pytest.fixture(autouse=True)
def _legal_tokenizer():
    """The shared legal layer's pinned tokenizer (Nemotron-3-Embed-1B's, by
    sha256; app/format/chunking_legal.py) stood in for by one token per word, so a
    test that cuts a legi / neuris / eurlex record runs without the 17 MB
    file — the window is then a count of words."""
    from tokenizers import Tokenizer, models, pre_tokenizers

    from app.format import chunking_legal
    from app.plugins.wikidata import chunker as wd
    had = wd._tokenizers.get(chunking_legal.NEMOTRON_TOKENIZER)
    if had is None:
        tok = Tokenizer(models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
        tok.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
        wd.register(chunking_legal.NEMOTRON_TOKENIZER, tok)
    yield


# ---- a collection's folder holds what the table says (app/collection_files.toml) ------------

def _collection_folders(base: Path, depth: int = 6):
    """Every `collections/<name>/` under a test's folder that holds one of a
    collection's five folders. Found from the top, never by walking into
    one: a corpus is not read to find it."""
    FIVE = ("state", "shard", "index", "lance", "origin")
    todo = [(Path(base), 0)]
    while todo:
        d, at = todo.pop()
        try:
            kids = [e for e in os.scandir(d) if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        if d.name == "collections":
            for e in sorted(kids, key=lambda e: e.name):
                if any(os.path.lexists(os.path.join(e.path, f)) for f in FIVE):
                    yield Path(e.path)
            continue
        if at < depth:
            todo.extend((Path(e.path), at + 1) for e in kids)


def _ids_of(folder: Path) -> dict[str, str]:
    """The collection's id and its space's, from the Codex it holds; nothing
    where it holds none that reads."""
    try:
        from app.hold import codex as cx
        c = cx.loads((folder / "shard" / "codex.json").read_bytes())
        return {"id": c.collection_id, "space": c.space_id}
    except (Exception, pytest.fail.Exception):  # noqa: BLE001 — a test's broken Codex, or a reader it
        return {}                                # patched to fail (the walks run before a patch is undone)


@pytest.fixture(autouse=True)
def a_collection_s_folder_holds_what_the_table_says(request):
    """EVERY TEST THAT LEAVES A COLLECTION'S FOLDER BEHIND HAS IT WALKED
    (docs/notes/architecture-layout.md §5.1). A path no row of
    app/collection_files.toml claims, a file holding the collection's id or
    its space's in a row that does not say so, and a link or a small file
    naming a place outside the collection's own folder in a row that does not
    say so (`elsewhere`) fail the test at its end:
    the table is what the whole-collection verbs will read, so a file it
    does not know is a file a verb forgets.

    A test that writes a file of its own into a collection's folder says so:
        @pytest.mark.own_files("state/mystery.json", "shard/p*")
    (`fnmatch` patterns, from the collection's folder).

    Only what lies under the test's `tmp_path` is seen; tests/test_collection_files.py
    holds the table itself."""
    yield
    base = getattr(request.node, "funcargs", {}).get("tmp_path")
    if base is None:
        return
    from fnmatch import fnmatch

    from app.store import collection_files as cf
    own = [pat for m in request.node.iter_markers("own_files") for pat in m.args]
    said: list[str] = []
    for folder in _collection_folders(Path(base)):
        at = folder.relative_to(base).as_posix()
        for rel in cf.unclaimed(folder):
            if not any(fnmatch(rel, pat) or fnmatch(rel.rstrip("/"), pat) for pat in own):
                said.append(f"{at}/{rel}: no row claims it")
        ids = _ids_of(folder)
        for rel, which in (cf.misnamed(folder, ids) if ids else ()):
            said.append(f"{at}/{rel}: holds the collection's {'id' if which == 'id' else 'space id'}, "
                        f"and its row's `names` does not say so")
        for rel, place in cf.pointing(folder):
            row = cf.row_for(rel)
            if not row.elsewhere and not any(fnmatch(rel, pat) or fnmatch(rel.rstrip("/"), pat) for pat in own):
                said.append(f"{at}/{rel}: names {place}, a place outside the collection's own folder, and "
                            f"its row does not say so (`elsewhere`: a remake that forgets it leaves the "
                            f"collection reading nothing)")
    if said:
        pytest.fail("app/collection_files.toml does not describe what this test left in a collection's "
                    "folder (a new file needs a row; a test's own file needs "
                    "@pytest.mark.own_files):\n  " + "\n  ".join(said[:20])
                    + (f"\n  … and {len(said) - 20} more" if len(said) > 20 else ""), pytrace=False)


# ---- what names a collection from OUTSIDE its folder is in the table (app/collection_refs.toml) ----

#: a file larger than this is not read for an id; no more files than this are read for one test
_REFS_READ_UP_TO, _REFS_FILES = 1 << 20, 4000


def _refs_placed(folder: Path) -> list[str]:
    """Where a collection's own folders lie when a link puts them under another
    root (07 §7.8): theirs, and app/collection_files.toml's to describe."""
    out = []
    for rel in ("shard", "origin", "lance", "index", "state/bundles", "state"):
        link = folder / rel
        if link.is_symlink():
            out.append(os.path.realpath(link))
    return out


def _refs_sqlite(path: Path, names: set[str], hexes: set[str], folders: list[str]):
    """`(kind, where)` for every value of a node-level SQLite file that names a
    held collection: its id anywhere in a text value; its name as a `control`
    key's `:<name>` tail or as a string of the key's JSON value; its folder's
    path in a `control` key."""
    import json
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)
    except sqlite3.Error:
        return
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            try:
                cur = con.execute(f'SELECT * FROM "{table}" LIMIT 5000')
            except sqlite3.Error:
                continue
            cols = [d[0] for d in cur.description]
            for row in cur:
                key = row[cols.index("key")] if table == "control" and "key" in cols else None
                where = f"{table}:{key}" if key is not None else table
                for col, v in zip(cols, row):
                    if not isinstance(v, str):
                        continue
                    if any(h in v for h in hexes):
                        yield "id", f"{where}.{col}" if key is None else where
                    if key is None:
                        continue
                    if col == "key":
                        if any(v.endswith(f":{n}") for n in names):
                            yield "name", where
                        if any(f in v for f in folders):
                            yield "path", where
                    else:
                        try:
                            body = json.loads(v)
                        except ValueError:
                            body = v
                        seen: list[str] = []
                        todo = [body]
                        while todo:
                            x = todo.pop()
                            if isinstance(x, dict):
                                seen += [k for k in x if isinstance(k, str)]
                                todo += list(x.values())
                            elif isinstance(x, list):
                                todo += x
                            elif isinstance(x, str):
                                seen.append(x)
                        if any(t == n or t.startswith(f"{n} ") for t in seen for n in names):
                            yield "name", where
    except sqlite3.Error:
        return
    finally:
        con.close()


def _refs_found(base: Path):
    """`(kind, where, names)` for everything under a test's folder, outside
    its collections' own folders, that names one of them."""
    folders = list(_collection_folders(base))
    if not folders:
        return
    names = {f.name for f in folders}
    hexes = {i.split(":", 1)[-1] for f in folders for i in [_ids_of(f).get("id")] if i}
    own = {os.path.realpath(f) for f in folders} | {p for f in folders for p in _refs_placed(f)}
    paths = sorted(str(f) for f in folders)
    read = 0
    for d, dirs, files in os.walk(base):
        # a collection's folder wherever a test put it (a second root built to
        # compare with) is that collection's: app/collection_files.toml's
        dirs[:] = sorted(x for x in dirs if os.path.realpath(os.path.join(d, x)) not in own
                         and not os.path.islink(os.path.join(d, x))
                         and not os.path.lexists(os.path.join(d, x, "shard", "codex.json")))
        for f in sorted(files):
            full = Path(d) / f
            if f.endswith(("-wal", "-shm", "-journal")):
                continue                            # a SQLite file's own log: read through the file
            if f.endswith(".toml") and os.path.lexists(os.path.join(d, f[:-5], "shard", "codex.json")):
                continue                            # a root that is not the node's keeps `<name>.toml` BESIDE
                                                    # the folder (app/hold/deposit.py `held_file`): the row
                                                    # `collection file`
            rel = full.relative_to(base).as_posix()
            stem = f.split(".", 1)[0]
            if stem in names or f in names:
                yield "name", rel, names
            if full.is_symlink() or read >= _REFS_FILES:
                continue
            try:
                if full.stat().st_size > _REFS_READ_UP_TO:
                    continue
                head = full.read_bytes()
            except OSError:
                continue
            read += 1
            if head[:15] == b"SQLite format 3":
                for kind, where in _refs_sqlite(full, names, hexes, paths):
                    yield kind, f"{rel}#{where}", names
            elif any(h.encode() in head for h in hexes):
                yield "id", rel, names


def _refs_claimed(where: str, names: set[str]) -> bool:
    """Does a row of app/collection_refs.toml claim `where` — a file's path
    from the test's folder, or `<file>#control:<key>` / `<file>#<table>`?"""
    from fnmatch import fnmatch

    from app.store import collection_refs as refs
    path, _, inner = where.partition("#")
    for r in refs.rows():
        if not inner:
            for pat in r.files:
                q = pat.replace("<name>", "*")      # a held collection's, or one's that is gone
                if fnmatch(path, q) or fnmatch(path, "*/" + q):
                    return True
        elif inner.startswith("control:"):
            key = inner[len("control:"):]
            for pat in r.keys:
                for n in names if "<name>" in pat else {""}:
                    if fnmatch(key, pat.replace("<name>", n)):
                        return True
        elif any(fnmatch(inner, pat) or fnmatch(inner.split(".")[0], pat) for pat in r.tables):
            return True
    return False


@pytest.fixture(autouse=True)
def what_names_a_collection_from_outside_is_in_the_table(request):
    """EVERY TEST THAT LEAVES A COLLECTION BEHIND HAS WHAT NAMES IT FROM
    OUTSIDE ITS FOLDER LOOKED UP (docs/notes/architecture-layout.md §5.2): a
    file under the test's folder holding its id or called by its name, and a
    value of a node-level SQLite file naming it, must be claimed by a row of
    app/collection_refs.toml — the table a rename, a change of id, a
    re-creation and a forget are held to. What no row claims is what a verb
    forgets (the users tab's hide lists, 2026-12-19).

    A test's own file says so: `@pytest.mark.own_refs("notes.txt", "x.sqlite#*")`.

    `LOUISE_REFS_COLLECT=<file>`: nothing fails; every finding no row claims
    is appended to the file, one JSON line each (how the table was filled)."""
    yield
    base = getattr(request.node, "funcargs", {}).get("tmp_path")
    if base is None:
        return
    from fnmatch import fnmatch
    own = [pat for m in request.node.iter_markers("own_refs") for pat in m.args]
    said: list[tuple[str, str]] = []
    try:
        for kind, where, names in _refs_found(Path(base)):
            if (kind, where) in said or any(fnmatch(where, pat) for pat in own):
                continue
            if not _refs_claimed(where, names):
                said.append((kind, where))
    except OSError:
        return
    if not said:
        return
    collect = os.environ.get("LOUISE_REFS_COLLECT")
    if collect:
        import json
        with open(collect, "a", encoding="utf-8") as f:
            for kind, where in said:
                f.write(json.dumps({"test": request.node.nodeid, "kind": kind, "where": where}) + "\n")
        return
    if os.environ.get("LOUISE_REFS_NET", "1") == "0":
        return
    pytest.fail("app/collection_refs.toml has no row for what this test left naming a collection from "
                "outside its folder (a new thing needs a row with its four words; a test's own file needs "
                "@pytest.mark.own_refs):\n  " + "\n  ".join(f"{where}: by {kind}" for kind, where in said[:20])
                + (f"\n  … and {len(said) - 20} more" if len(said) > 20 else ""), pytrace=False)



# ---- nothing is left under a name taken away (stage 6a; 07 §7.7) ----------------
#
# The other half of the column `clear` of app/stages.toml. That column is a
# reading of the code, and a reading follows only the calls it can see; this
# looks at the disk. A forget or a rename takes a name away; whatever writes
# the collection's folder afterwards — a maintainer in its unit, the seeder's
# served tree, a marker, a lock taken a moment late — leaves `<root>/<name>/`
# there again with a `state/` and no Codex: a husk the next collection made
# under the name inherits. Every test that forgets or renames is asked, at
# its end, whether one is there. A folder a MAKER made again (a Codex in it)
# is not one.

def husks_left(taken) -> dict[str, list[str]]:
    """Of the folders a forget or a rename took away, the ones that are there
    again with no Codex, each with the first files found in it."""
    out: dict[str, list[str]] = {}
    for folder in dict.fromkeys(Path(p) for p in taken):
        if folder.is_dir() and not (folder / "shard" / "codex.json").is_file():
            out[str(folder)] = sorted(str(f.relative_to(folder)) for f in folder.rglob("*") if f.is_file())[:12]
    return out


@pytest.fixture(autouse=True)
def nothing_is_left_under_a_name_taken_away(monkeypatch):
    """`LOUISE_HUSK_NET=0` switches it off; `LOUISE_HUSK_COLLECT=<file>`
    writes what it finds there instead of failing (a measuring run)."""
    if os.environ.get("LOUISE_HUSK_NET", "1") == "0":
        yield
        return
    from app.hold import forget as forget_mod, rename as rename_mod
    taken: list[Path] = []
    real_forget, real_rename = forget_mod.forget, rename_mod.rename

    def root_of(root) -> Path:
        if root:
            return Path(root)
        from app.engines import collections as collections_mod
        return collections_mod.louise_root() / "collections"

    def forget(root, name, *a, **k):
        out = real_forget(root, name, *a, **k)
        folder = root_of(root) / name
        if isinstance(out, dict) and str(folder) in {str(r) for r in out.get("removed") or ()}:
            taken.append(folder)
        return out

    def rename(root, old, new, *a, **k):
        out = real_rename(root, old, new, *a, **k)
        if not k.get("dry_run"):
            taken.append(root_of(root) / old)
        return out

    monkeypatch.setattr(forget_mod, "forget", forget)
    monkeypatch.setattr(rename_mod, "rename", rename)
    yield
    left = husks_left(taken)
    if not left:
        return
    collect = os.environ.get("LOUISE_HUSK_COLLECT")
    if collect:
        import json
        with open(collect, "a", encoding="utf-8") as f:
            f.write(json.dumps({"test": os.environ.get("PYTEST_CURRENT_TEST", ""), "left": left}) + "\n")
        return
    pytest.fail("a folder is there again under a name this test forgot or renamed away, with no Codex in it "
                "— something wrote the collection's folder behind the verb (app/stages.toml `clear`; "
                "07 §7.7):\n  " + "\n  ".join(f"{folder}: {', '.join(files) or 'empty'}"
                                               for folder, files in left.items()), pytrace=False)
