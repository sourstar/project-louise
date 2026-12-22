"""THE MONTHLY CYCLE (operator, 2026-12-22: "Run these scans monthly, not
every 6 hours"; then "All of this goes in the montly cycle. When a collection
is created the source is fully fetched, the content parsed, indexed and
embedded. Then you have weekly or monthly snapshots"). EUR-Lex's no-change
walk of 933,268 units took 827 s inside the worker, and its embed stream fell
from 7-30 to 1-5 chunks/s while it ran. The whole walk, and the fetch with
it, runs where it is due (`worker_acquire.walk_due`): never walked, a month
since the last whole walk BEGAN, or a fetch landed files since. Between two
cycles a collection still being made is fetched at every interval (the fetch
alone, no walk) until a pass sees its origin whole; a made one is not
contacted at all. A queued fetch alone and a scan never lose each other
(`_request_discovery`)."""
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


@pytest.fixture(autouse=True)
def night(monkeypatch):
    """The node's night, unless a test says otherwise: a cycle due waits
    for it (`worker_acquire._night`)."""
    state = {"night": True}
    monkeypatch.setattr(worker_acquire, "_night", lambda: state["night"])
    return state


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


def test_the_default_is_monthly_and_the_legal_template_weekly(collection):
    """Operator, 2026-12-22: "The default template shall have a monthly
    frequency; the legal template a weekly frequency"."""
    import dataclasses
    from app.acquire import fetch_settings
    assert config.SCAN_INTERVAL_MIN is None, "the override is for a test or a bench"
    assert fetch_settings.refresh_of(collection) == "monthly"
    assert worker_acquire.cycle_period_s(collection) == MONTH_S
    for plugin in ("eurlex", "legi", "neuris", "normattiva"):
        legal = dataclasses.replace(collection, plugin=plugin)
        assert fetch_settings.refresh_of(legal) == "weekly", plugin
        assert worker_acquire.cycle_period_s(legal) == 7 * 24 * 3600
    for plugin in ("gutenberg", "pubmed", "wikipedia", "wikidata", "met", "louvre"):
        assert fetch_settings.refresh_of(dataclasses.replace(collection, plugin=plugin)) == "monthly", plugin


def test_a_peer_sets_its_own_refresh_or_none(collection):
    """"The update frequency from source can be set by each peer, or not be
    set at all relying on the p2p seeding": the file's `[fetch] refresh`
    wins over the template, and "off" never asks the source again."""
    import dataclasses
    from app.acquire import fetch_settings
    weekly = dataclasses.replace(collection, fetch=fetch_settings.parse({"refresh": "weekly"}, "f"))
    assert fetch_settings.refresh_of(weekly) == "weekly"
    legal_monthly = dataclasses.replace(collection, plugin="eurlex",
                                        fetch=fetch_settings.parse({"refresh": "monthly"}, "f"))
    assert fetch_settings.refresh_of(legal_monthly) == "monthly"
    off = dataclasses.replace(collection, fetch=fetch_settings.parse({"refresh": "off"}, "f"))
    assert worker_acquire.cycle_period_s(off) is None
    con = db.connect(off)
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - 10 * MONTH_S))
    db.set_control(con, worker_acquire.FETCHED_WHOLE_KEY, repr(time.time() - 10 * MONTH_S))
    assert worker_acquire.discovery_reason(con, off, "interval") is None, "off: never asked again"
    db.set_control(con, worker_acquire.LANDED_KEY, repr(time.time()))
    assert worker_acquire.discovery_reason(con, off, "interval") == "interval", \
        "what landed is still walked"
    with pytest.raises(ValueError, match="refresh"):
        fetch_settings.parse({"refresh": "daily"}, "f")


def test_a_weekly_cycle_comes_after_a_week(collection):
    import dataclasses
    legal = dataclasses.replace(collection, plugin="eurlex")
    con = db.connect(legal)
    db.set_control(con, worker_acquire.FETCHED_WHOLE_KEY, repr(time.time() - 3600))
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - 6 * 24 * 3600))
    assert worker_acquire.discovery_reason(con, legal, "interval") is None
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - 7 * 24 * 3600 - 1))
    assert worker_acquire.discovery_reason(con, legal, "interval") == "interval"


def test_a_cycle_due_by_day_waits_for_the_night(collection, night):
    con = db.connect(collection)
    db.set_control(con, worker_acquire.FETCHED_WHOLE_KEY, repr(time.time() - 3600))
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - MONTH_S - 1))
    night["night"] = False
    assert worker_acquire.discovery_reason(con, collection, "interval") is None
    night["night"] = True
    assert worker_acquire.discovery_reason(con, collection, "interval") == "interval"
    # a collection never walked, or with files landed since, does not wait
    night["night"] = False
    db.set_control(con, worker_acquire.LANDED_KEY, repr(time.time()))
    assert worker_acquire.discovery_reason(con, collection, "interval") == "interval"


def test_the_settings_show_each_collections_refresh(collection):
    import dataclasses
    from app.surfaces import web
    assert web._refresh_of(collection) == "monthly"
    assert web._refresh_of(dataclasses.replace(collection, plugin="normattiva")) == "weekly"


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


def test_a_made_collection_is_not_contacted_between_two_cycles(collection):
    con = db.connect(collection)
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - 60))
    assert worker_acquire.discovery_reason(con, collection, "interval") == worker_acquire.FETCH_ONLY, \
        "still being made: its fetch at every interval"
    db.set_control(con, worker_acquire.FETCHED_WHOLE_KEY, repr(time.time() - 30))
    assert worker_acquire.discovery_reason(con, collection, "interval") is None
    assert worker_acquire.discovery_reason(con, collection, "startup") is None
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - MONTH_S - 1))
    assert worker_acquire.discovery_reason(con, collection, "interval") == "interval", \
        "the monthly cycle: the fetch and the walk"


def test_a_collection_that_fetches_nothing_is_never_asked_between_cycles(collection):
    import dataclasses
    off = dataclasses.replace(collection, acquire_enabled=False)
    con = db.connect(off)
    db.set_control(con, worker_acquire.WALK_BEGAN_KEY, repr(time.time() - 60))
    assert worker_acquire.discovery_reason(con, off, "interval") is None


@pytest.mark.parametrize("result, whole", [
    ({"fetched": 3, "skipped": 10, "failed": 0, "aborted": 0, "waiting": 0, "total": 13}, True),
    ({"fetched": 0, "skipped": 13, "failed": 0, "aborted": 0, "waiting": 0, "total": 13}, True),
    ({"fetched": 3, "failed": 1}, False),
    ({"fetched": 3, "aborted": 2}, False),
    ({"fetched": 3, "waiting": 1}, False),
    ({"fetched": 3, "refused": 4}, False),
    ({"fetched": 3, "deferred": 5}, False),
    ({"fetched": 3, "stopped": "SIGTERM"}, False),
    ({"fetched": 3, "restart": "the trial's first refusal"}, False),
    (None, False),
])
def test_a_pass_sees_the_origin_whole_only_when_nothing_was_left(result, whole):
    assert worker_acquire.fetched_whole(result) is whole


def test_a_whole_pass_marks_the_collection_made_and_an_incomplete_one_unmarks_it(collection, monkeypatch):
    con = db.connect(collection)
    monkeypatch.setattr(worker_acquire.acquire_engine, "run_acquisition",
                        lambda *a, **k: {"fetched": 0, "failed": 0, "aborted": 0, "waiting": 0})
    worker_acquire._acquire_worker(collection, None, "demo", "startup")
    assert db.get_control(con, worker_acquire.FETCHED_WHOLE_KEY) is not None
    monkeypatch.setattr(worker_acquire.acquire_engine, "run_acquisition",
                        lambda *a, **k: {"fetched": 2, "failed": 1})
    worker_acquire._acquire_worker(collection, None, "demo", "interval")
    assert db.get_control(con, worker_acquire.FETCHED_WHOLE_KEY) is None



def test_a_refresh_change_never_ends_the_fetch_in_flight(collection, monkeypatch):
    """`refresh` says when the source is asked, not how: a file that changes
    only it leaves a running fetch alone (`_apply_fetch_change`)."""
    import dataclasses
    from app.acquire import fetch_settings
    told: list = []
    monkeypatch.setattr(worker_acquire.db, "log_event", lambda *a, **k: told.append(a))
    con = db.connect(collection)
    plain = dataclasses.replace(collection, fetch=None)
    weekly = dataclasses.replace(collection, fetch=fetch_settings.parse({"refresh": "weekly"}, "f"))
    worker_acquire._apply_fetch_change(con, plain, weekly)
    assert told == []
    two = dataclasses.replace(collection, fetch=fetch_settings.parse(
        {"refresh": "weekly", "connections": 2}, "f"))
    worker_acquire._apply_fetch_change(con, weekly, two)
    assert told, "a change of how it fetches is still applied"
