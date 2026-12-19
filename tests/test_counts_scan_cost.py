"""THE INSTRUMENT MUST NOT COST WHAT IT MEASURES (München, 2026-11-29: the
web at 96.5 % CPU an hour after its start, three full scans of wikipedia,
wikidata and pubmed in flight on ssd3, none landed in 80 minutes).

- A restart counts a manifest again only when its stored counts are older
  than their own interval (the scan's time over `_COUNTS_MAX_DUTY`).
- A scan that is still stepping keeps its guard (SQLite's progress
  handler), so no view starts a second one beside it; a hung one is still
  given up on after `_COUNTS_REFRESH_ABANDON_S`.
- Big scans (over `_BIG_SCAN_S`) run one at a time.
- The fetch ledger and the languages' GROUP BY follow the same duty bound."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from app.engines import collections as collections_mod
from app.store import db
from app.surfaces import web
from app.node import collection_card
from tests.test_library_counts_survive_restart import (  # noqa: F401 — the fixture
    _cold,
    _settle,
)


@pytest.fixture(autouse=True)
def _no_action_since(monkeypatch):
    """A restarted process: no `invalidate_counts` has run in it, so stored
    counts are not older than an action (an earlier test's would be)."""
    monkeypatch.setattr(collection_card, "_counts_all_invalidated_at", 0.0)
    monkeypatch.setattr(collection_card, "_counts_invalidated_at", {})


def _store(collection, *, age_s: float, scan_s: float) -> None:
    db.set_control(db.connect(collection), collection_card._COUNTS_CONTROL_KEY,
                   json.dumps({"at": time.time() - age_s, "counts": {"total": 7}, "scan_s": scan_s}))


def test_stored_counts_fresh_by_their_own_interval_are_not_counted_again(isolated_config, monkeypatch):
    collection = collections_mod.default_collection()
    scans = []
    monkeypatch.setattr(collection_card, "_document_counts_query", lambda c: scans.append(1) or {"total": 8})
    _store(collection, age_s=600, scan_s=1200)          # interval 12,000 s: fresh
    counts, age = collection_card._document_counts(collection)
    _settle()
    assert counts["total"] == 7 and 500 < age < 700
    assert scans == [], "a restart does not rescan a manifest counted 10 minutes ago in a 20-minute scan"


def test_stored_counts_past_their_interval_are_counted_again(isolated_config, monkeypatch):
    collection = collections_mod.default_collection()
    scans = []
    monkeypatch.setattr(collection_card, "_document_counts_query", lambda c: scans.append(1) or {"total": 8})
    _store(collection, age_s=600, scan_s=10)             # interval 120 s: stale
    collection_card._document_counts(collection)
    _settle()
    assert scans == [1]


def test_a_scan_that_still_steps_is_never_doubled(isolated_config, monkeypatch):
    collection = collections_mod.default_collection()
    monkeypatch.setattr(collection_card, "_COUNTS_REFRESH_ABANDON_S", 0.2)
    release, calls = threading.Event(), []

    def scan(c):
        calls.append(1)
        cb = collection_card._counts_progress.get(collection_card._counts_key(c))
        while not release.is_set():            # a long scan, its VM stepping
            cb()
            time.sleep(0.02)
        return {"total": 1}
    monkeypatch.setattr(collection_card, "_document_counts_query", scan)
    collection_card._refresh_counts_async(collection)
    time.sleep(0.6)                            # well past the abandon
    collection_card._refresh_counts_async(collection)
    collection_card._refresh_counts_async(collection)
    release.set()
    _settle()
    assert calls == [1], "a stepping scan keeps its guard: no second scan beside it"


def test_a_hung_scan_is_still_given_up_on(isolated_config, monkeypatch):
    collection = collections_mod.default_collection()
    monkeypatch.setattr(collection_card, "_COUNTS_REFRESH_ABANDON_S", 0.2)
    release, calls = threading.Event(), []

    def scan(c):
        calls.append(1)
        release.wait(5)                        # no step: hung
        return {"total": 1}
    monkeypatch.setattr(collection_card, "_document_counts_query", scan)
    collection_card._refresh_counts_async(collection)
    time.sleep(0.4)
    collection_card._refresh_counts_async(collection)
    release.set()
    _settle()
    assert calls == [1, 1], "a hung refresh must not freeze the counters for good"


def test_big_scans_run_one_at_a_time(isolated_config, monkeypatch, tmp_path):
    import dataclasses
    a = collections_mod.default_collection()
    b = dataclasses.replace(a, manifest_path=tmp_path / "b.sqlite")
    for c in (a, b):
        collection_card._counts_scan_secs[collection_card._counts_key(c)] = 900.0     # each a 15-minute scan
    monkeypatch.setattr(collection_card, "_persist_counts", lambda c, counts: True)
    lock, live, peak = threading.Lock(), [0], [0]

    def scan(c):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.2)
        with lock:
            live[0] -= 1
        return {"total": 1}
    monkeypatch.setattr(collection_card, "_document_counts_query", scan)
    collection_card._refresh_counts_async(a)
    collection_card._refresh_counts_async(b)
    _settle()
    assert peak[0] == 1, "two big scans read the same pool one after the other"


def test_the_fetch_ledger_is_counted_at_most_a_tenth_of_the_time(monkeypatch, tmp_path):
    monkeypatch.setattr(collection_card, "_fetch_cache", {})
    monkeypatch.setattr(collection_card, "_fetch_refreshing", {})
    monkeypatch.setattr(collection_card, "_fetch_took", {})
    calls = []

    def slow(c, s):
        calls.append(1)
        time.sleep(0.05)
        return {"fc_total": 1, "fc_done": 1, "xc_total": 0, "xc_done": 0}
    monkeypatch.setattr(collection_card, "_fetch_ledger_query", slow)
    c = SimpleNamespace(name="x", manifest_path=tmp_path / "m.sqlite")
    spec = SimpleNamespace(source_id="s", layout="one-file-per-doc", docs_by_leaf_dir=False)
    collection_card._fetch_ledger(c, spec)
    key = f"{c.manifest_path}|s"
    collection_card._fetch_took[key] = 30.0                                  # a 30-second count
    collection_card._fetch_cache[key] = (time.time() - 100, collection_card._fetch_cache[key][1])   # past the 60 s floor
    collection_card._fetch_ledger(c, spec)
    assert calls == [1], "a 30-second count is fresh for 300 s"


def test_the_languages_are_counted_at_most_a_tenth_of_the_time(monkeypatch, tmp_path):
    from app.surfaces import api
    monkeypatch.setattr(api, "_stats_langs", {})
    monkeypatch.setattr(api, "_stats_langs_took", {})
    calls = []

    class Con:
        def execute(self, sql):
            calls.append(1)
            return []

        def close(self):
            pass
    monkeypatch.setattr(api.db, "connect", lambda c: Con())
    c = SimpleNamespace(name="x", manifest_path=tmp_path / "m.sqlite")
    api._langs_of(c)
    key = str(c.manifest_path)
    api._stats_langs_took[key] = 120.0                           # a 2-minute GROUP BY
    api._stats_langs[key] = (time.time() - 400, [])              # past the 300 s floor
    api._langs_of(c)
    time.sleep(0.1)
    assert calls == [1], "a 2-minute count is fresh for 20 minutes"
