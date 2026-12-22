"""THE CORPUS WALK, MONTHLY (operator, 2026-12-22: "Run these scans monthly,
not every 6 hours"). EUR-Lex's no-change walk of 933,268 units took 827 s
inside the worker, and its embed stream fell from 7-30 to 1-5 chunks/s while
it ran. The startup and the interval still start every fetch; the whole walk
runs only where it is due (`worker_acquire.walk_due`): never walked, a month
since the last whole walk BEGAN, or a fetch landed files since. A queued
fetch alone and a scan never lose each other (`_request_discovery`)."""
import shutil
import time
from pathlib import Path

import pytest

from app.engines import collections as collections_mod, discovery
from app.node import worker_acquire, worker_scan
from app.store import config, db

FIXTURE_CORPUS = Path(__file__).parent / "fixtures" / "gutenberg-mini" / "corpus"
MONTH_S = 30 * 24 * 3600


@pytest.fixture(autouse=True)
def clean_queue():
    worker_acquire._discover_requests.clear()
    worker_acquire._acquire_done.clear()
    yield
    worker_acquire._discover_requests.clear()
    worker_acquire._acquire_done.clear()
    worker_acquire._paused_aborts.clear()
    worker_scan._take_owed_scans()


@pytest.fixture
def collection(isolated_config, tmp_path):
    corpus = tmp_path / "corpus_a"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    return collections_mod.Collection(
        name="alpha", plugin="gutenberg", profile="demo", embed_mode_default=None,
        corpus_dir=corpus, manifest_path=tmp_path / "m.db",
        fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lance", acquire_enabled=True)


def _walks(monkeypatch) -> list:
    walked: list = []
    real = discovery.sync_collection

    def counted(con, c, **kw):
        walked.append(c.name)
        return real(con, c, **kw)
    monkeypatch.setattr(discovery, "sync_collection", counted)
    return walked


def test_the_default_is_monthly():
    assert config.SCAN_INTERVAL_MIN == 30 * 24 * 60


def test_a_collection_never_walked_is_walked_and_a_whole_walk_starts_its_month(collection, monkeypatch):
    con = db.connect(collection)
    assert worker_acquire.walk_due(con, collection), "never walked: walked"
    assert worker_acquire.discovery_reason(con, collection, "startup") == "startup"
    before = time.time()
    worker_acquire._scan_only(con, collection, "startup")
    began = float(db.get_control(con, worker_acquire.WALK_BEGAN_KEY))
    assert before <= began <= time.time()
    assert not worker_acquire.walk_due(con, collection)
    assert worker_acquire.discovery_reason(con, collection, "startup") == worker_acquire.FETCH_ONLY
    assert worker_acquire.discovery_reason(con, collection, "interval") == worker_acquire.FETCH_ONLY


def test_a_month_after_the_walk_began_it_is_due_again(collection, monkeypatch):
    con = db.connect(collection)
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - MONTH_S + 60))
    assert not worker_acquire.walk_due(con, collection)
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - MONTH_S - 1))
    assert worker_acquire.walk_due(con, collection)


def test_what_a_fetch_landed_after_the_walk_began_is_walked(collection, monkeypatch):
    con = db.connect(collection)
    now = time.time()
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(now - 60))
    db.set_control(con, worker_acquire.LANDED_KEY, repr(now - 120))
    assert not worker_acquire.walk_due(con, collection), "landed before the walk began: walked by it"
    db.set_control(con, worker_acquire.LANDED_KEY, repr(now - 30))
    assert worker_acquire.walk_due(con, collection), "landed while or after it walked: walked again"


def test_a_fetch_that_landed_files_says_so_to_the_clock_and_one_that_landed_nothing_does_not(
        collection, monkeypatch):
    con = db.connect(collection)
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - 60))
    monkeypatch.setattr(worker_acquire.acquire_engine, "run_acquisition",
                        lambda *a, **k: {"fetched": 0})
    worker_acquire._acquire_worker(collection, None, "demo", "interval")
    assert db.get_control(con, worker_acquire.LANDED_KEY) is None
    assert not worker_acquire.walk_due(con, collection)
    monkeypatch.setattr(worker_acquire.acquire_engine, "run_acquisition",
                        lambda *a, **k: {"fetched": ["10004.part"]})
    worker_acquire._acquire_worker(collection, None, "demo", "interval")
    assert db.get_control(con, worker_acquire.LANDED_KEY) is not None
    assert worker_acquire.walk_due(con, collection)


def test_a_walk_cut_short_starts_no_month(collection, monkeypatch):
    con = db.connect(collection)
    for stats in ({"interrupted": True}, {"again": "out of room"}, {"busy": "a sister walks"}):
        monkeypatch.setattr(discovery, "sync_collection", lambda *a, _s=stats, **k: dict(_s))
        worker_acquire._scan_only(con, collection, "interval")
        assert db.get_control(con, worker_acquire.WALK_BEGAN_KEY) is None, stats
        assert worker_acquire.walk_due(con, collection)
        worker_scan._take_owed_scans()
        worker_acquire._discover_requests.clear()


def test_the_fetch_alone_starts_the_fetch_and_walks_nothing(collection, monkeypatch):
    walked = _walks(monkeypatch)
    did: list = []
    monkeypatch.setattr(worker_acquire, "_acquire", lambda con, c, why: did.append(("fetch", why)))
    monkeypatch.setattr(worker_acquire, "_acquire_archive", lambda con, c, why: did.append(("archive", why)))
    con = db.connect(collection)
    worker_acquire._discover(con, collection, worker_acquire.FETCH_ONLY)
    assert did == [("fetch", worker_acquire.FETCH_ONLY), ("archive", worker_acquire.FETCH_ONLY)]
    assert walked == []
    worker_acquire._discover(con, collection, "interval")
    assert walked == ["alpha"], "a due discovery still walks"


def test_scans_every_discovery_with_the_interval_at_zero(collection, monkeypatch):
    monkeypatch.setattr(config, "SCAN_INTERVAL_MIN", 0)
    con = db.connect(collection)
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time()))
    assert worker_acquire.discovery_reason(con, collection, "interval") == "interval"


def test_a_clock_that_cannot_be_read_walks(collection):
    con = db.connect(collection)
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, "not a time")
    assert worker_acquire.walk_due(con, collection)


@pytest.mark.parametrize("first, second, queued", [
    # the fetch alone, then a scan: both run
    ((worker_acquire.FETCH_ONLY, True), ("embed selection", False), ("embed selection", True)),
    ((worker_acquire.FETCH_ONLY, True), (worker_acquire.PASS_ONLY, False), (worker_acquire.PASS_ONLY, True)),
    # a scan, then the fetch alone: the fetch rides it
    (("background fetch finished", False), (worker_acquire.FETCH_ONLY, True),
     ("background fetch finished", True)),
    ((worker_acquire.PASS_ONLY, False), (worker_acquire.FETCH_ONLY, True), (worker_acquire.PASS_ONLY, True)),
    (("startup", True), (worker_acquire.FETCH_ONLY, True), ("startup", True)),
    # a real scan after a pass that carries the fetch keeps the fetch
    ((worker_acquire.PASS_ONLY, True), ("config-changed", False), ("config-changed", True)),
    # as before: first reason wins, a scan takes a pass's place
    (("startup", True), ("interval", True), ("startup", True)),
    ((worker_acquire.PASS_ONLY, False), ("config-changed", False), ("config-changed", False)),
    (("startup", True), (worker_acquire.PASS_ONLY, False), ("startup", True)),
])
def test_a_queued_fetch_alone_and_a_scan_never_lose_each_other(first, second, queued):
    worker_acquire._request_discovery("alpha", first[0], acquire=first[1])
    worker_acquire._request_discovery("alpha", second[0], acquire=second[1])
    assert worker_acquire._take_discovery_request("alpha") == queued


def test_a_slice_scope_wait_behind_a_queued_fetch_alone_asks_the_pass(collection, monkeypatch):
    from app.engines import slice_scope
    monkeypatch.setattr(worker_acquire, "_said", {})
    monkeypatch.setattr(slice_scope, "waits", lambda con, c: "row 0 of 3")
    con = db.connect(collection)
    worker_acquire._request_discovery("alpha", worker_acquire.FETCH_ONLY)
    assert worker_scan._wait_for_slice_scope(con, collection) is True
    assert worker_acquire._take_discovery_request("alpha") == (worker_acquire.PASS_ONLY, True)
