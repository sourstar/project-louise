"""A `[fetch]` edit reaches the corpus fetch IN FLIGHT, and a fetch trial's
end starts the fetch again (München, 2026-12-04: the Met's trial, applied a
minute after the worker's restart, never reached the pass that had begun —
458k units at the old pace; and a trial's end reverted the rate alone, the
pass keeping its 30 connections)."""
import dataclasses
import inspect
import shutil
import threading
from pathlib import Path

import pytest

from app.engines import collections as collections_mod
from app.store import db
from app.node import worker
from app.node import worker_acquire
from app.node import worker_shared
from app.acquire import engine
from app.acquire import fetch_settings as fs

FIXTURE_CORPUS = Path(__file__).parent / "fixtures" / "gutenberg-mini" / "corpus"
TRIAL = fs.FetchSettings(connections=30, requests_per_second=12.5, trial=True)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(worker_acquire, "_fetch_changed_events", {})
    monkeypatch.setattr(worker_shared, "_acquire_off_events", {})
    worker_acquire._acquire_done.clear()
    yield
    worker_acquire._acquire_done.clear()
    worker_acquire._paused_aborts.clear()
    worker_acquire._rearm_reason.clear()
    worker_acquire._acquire_threads.clear()
    worker_shared._paused.clear()


@pytest.fixture
def collection(isolated_config, tmp_path):
    corpus = tmp_path / "corpus_a"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    return collections_mod.Collection(
        name="alpha", plugin="gutenberg", profile="demo", embed_mode_default=None,
        corpus_dir=corpus, manifest_path=tmp_path / "m.db",
        fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lance", acquire_enabled=True)


def events(con) -> list[str]:
    return [r["message"] for r in con.execute("SELECT message FROM events")]


def test_an_edit_ends_the_fetch_in_flight_at_its_unit_and_starts_it_again(collection, monkeypatch):
    con = db.connect(collection)
    edited = dataclasses.replace(collection, fetch=TRIAL)
    seen: dict[str, bool] = {}

    def a_long_fetch(con_, coll, spec, profile, stop=None):
        worker_acquire._acquire_threads["alpha"] = threading.current_thread()
        seen["before"] = stop.is_set()
        worker_acquire._apply_fetch_change(con, collection, edited)      # the worker applies the edited file
        seen["after"] = stop.is_set()
        return {"fetched": 0, "aborted": 4}

    monkeypatch.setattr(worker.acquire_engine, "run_acquisition", a_long_fetch)
    worker_acquire._acquire_worker(collection, None, "demo", "config-changed")
    assert seen == {"before": False, "after": True}
    assert "alpha" in worker_acquire._paused_aborts and worker_acquire._rearm_reason["alpha"] == worker_acquire.FETCH_CHANGED_REASON
    assert not worker_acquire._fetch_changed_event("alpha").is_set(), "the next fetch is not stopped by the old edit"
    said = [m for m in events(con) if "its [fetch] changed" in m]
    assert len(said) == 1 and "ends at its next unit and starts again" in said[0]
    assert "'requests_per_second': 12.5" in said[0] and "nothing is marked failed" in said[0]
    assert con.execute("SELECT COUNT(*) FROM documents WHERE error IS NOT NULL").fetchone()[0] == 0


def test_with_nothing_running_the_next_fetch_reads_it_and_no_edit_says_nothing(collection):
    con = db.connect(collection)
    edited = dataclasses.replace(collection, fetch=TRIAL)
    worker_acquire._apply_fetch_change(con, collection, edited)
    assert not worker_acquire._fetch_changed_event("alpha").is_set() and "alpha" not in worker_acquire._paused_aborts
    said = [m for m in events(con) if "its [fetch] changed" in m]
    assert len(said) == 1 and "the next corpus fetch applies it" in said[0]
    worker_acquire._apply_fetch_change(con, edited, edited)
    assert len([m for m in events(con) if "its [fetch] changed" in m]) == 1


def test_a_trials_end_starts_the_fetch_again(collection, monkeypatch):
    monkeypatch.setattr(worker.acquire_engine, "run_acquisition",
                        lambda *a, **k: {"fetched": 0, "restart": engine.TRIAL_ENDED_RESTART})
    worker_acquire._acquire_worker(collection, None, "demo", "config-changed")
    assert "alpha" in worker_acquire._paused_aborts and worker_acquire._rearm_reason["alpha"] == engine.TRIAL_ENDED_RESTART


def test_a_pause_that_stopped_it_keeps_its_own_restart(collection, monkeypatch):
    con = db.connect(collection)
    edited = dataclasses.replace(collection, fetch=TRIAL)

    def paused_then_edited(con_, coll, spec, profile, stop=None):
        worker_acquire._acquire_threads["alpha"] = threading.current_thread()
        worker_shared._paused.set()
        assert stop.is_set()
        worker_acquire._apply_fetch_change(con, collection, edited)
        return {"fetched": 0}

    monkeypatch.setattr(worker.acquire_engine, "run_acquisition", paused_then_edited)
    worker_acquire._acquire_worker(collection, None, "demo", "config-changed")
    assert "alpha" in worker_acquire._paused_aborts and "alpha" not in worker_acquire._rearm_reason, "the resume restarts it"
    assert not worker_acquire._fetch_changed_event("alpha").is_set()


def test_the_reload_applies_it_and_the_fetch_stop_carries_it():
    assert "_apply_fetch_change(" in inspect.getsource(worker._sync_collections)
    assert "_fetch_changed_event(collection.name)" in inspect.getsource(worker_acquire._acquire_worker)
