"""The language plan never makes a question wait for the main-language counts
(München, 2026-12-10, "Chi era Giulio Cesare?": a fresh web process counted
every collection's text index groups one after the other, 22.25 s, and only
then sent the language reading — 15.3 s after the chat model was ready).

Three things are held here: the reading is asked BEFORE the counts (it needs
the query alone); where a question must count, the collections are counted
AT ONCE; a stale count is served as it is and counted again OFF THE
QUESTION'S PATH, once no question runs (RFC 5861's stale-while-revalidate).
And the web counts every collection at its start (app/ask/warmup.py)."""
from __future__ import annotations

import dataclasses
import os
import threading
import time

import pytest

from app.store import fts
from app.ask import language_plan, warmup
from app.engines import llm


class _C:
    """A collection as the plan sees it: a path and its groups."""

    def __init__(self, root, name: str) -> None:
        self.name = name
        self.fts_dir = root / name
        for g in ("en", "fr"):
            (self.fts_dir / g).mkdir(parents=True, exist_ok=True)
            (self.fts_dir / g / "meta.json").write_text("{}", encoding="utf-8")


@pytest.fixture
def cols(isolated_config, tmp_path, monkeypatch):
    monkeypatch.setattr(fts, "existing_groups", lambda c=None: ["en", "fr"])
    monkeypatch.setattr(fts, "base_of", lambda c=None: c.fts_dir)
    monkeypatch.setattr(language_plan, "_quiet_s", lambda: float("inf"))
    language_plan.reset()
    yield [_C(tmp_path, f"c{i}") for i in range(3)]
    language_plan.reset()


def _touch(c) -> None:
    """The worker committed to `c`'s index: a new meta.json time."""
    p = c.fts_dir / "en" / "meta.json"
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000_000))


def test_the_reading_is_asked_before_the_counts(cols, monkeypatch):
    asked = threading.Event()
    seen: list[bool] = []

    def reading(q):
        asked.set()
        return llm.Reading([], q, "it")

    def counts(c=None):
        seen.append(asked.wait(5.0))          # the counts see the reading already out
        return {"en": 9, "fr": 1}

    monkeypatch.setattr(llm, "language_restriction", reading)
    monkeypatch.setattr(fts, "group_documents", counts)
    monkeypatch.setattr(language_plan, "_translations", lambda core, ask: ({t: core for t in ask}, "test"))
    p = language_plan.plan("Chi era Giulio Cesare?", cols, translate=True)
    assert seen == [True] * len(cols), "the reading went out first, the counts ran beside it"
    assert p.status == "ok" and p.query_lang == "it" and p.main == ("en",)


def test_a_plan_its_cache_answers_asks_no_reading(cols, monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(fts, "group_documents", lambda c=None: {"en": 9, "fr": 1})
    monkeypatch.setattr(llm, "language_restriction", lambda q: asked.append(q) or llm.Reading([], q, "it"))
    monkeypatch.setattr(language_plan, "_translations", lambda core, ask: ({t: core for t in ask}, "test"))
    first = language_plan.plan("Chi era Giulio Cesare?", cols, translate=True)
    assert language_plan.plan("Chi era Giulio Cesare?", cols, translate=True) == \
        dataclasses.replace(first, reading_ms=0.0, translate_ms=0.0)
    time.sleep(language_plan.SKIP_WAIT_S + 0.3)
    assert asked == ["Chi era Giulio Cesare?"], "the second, cached, never reached the model"


def test_a_reading_that_fails_or_never_answers_leaves_the_search_unchecked(cols, monkeypatch):
    monkeypatch.setattr(fts, "group_documents", lambda c=None: {"en": 9, "fr": 1})
    monkeypatch.setattr(language_plan, "_translations", lambda core, ask: ({}, ""))
    monkeypatch.setattr(llm, "language_restriction", lambda q: (_ for _ in ()).throw(OSError("gone")))
    assert language_plan.plan("whale", cols, translate=True).status in ("unchecked", "unavailable")
    language_plan.reset()
    hold = threading.Event()
    monkeypatch.setattr(llm, "language_restriction", lambda q: hold.wait(5.0) and None)
    monkeypatch.setattr(language_plan, "READING_WAIT_S", 0.2)
    t0 = time.monotonic()
    p = language_plan.plan("whale", cols, translate=True)
    hold.set()
    assert time.monotonic() - t0 < 2.0, "the wait is bounded"
    assert p.status in ("unchecked", "unavailable") and p.only == ()


def test_the_counts_a_question_must_make_run_at_once(cols, monkeypatch):
    barrier = threading.Barrier(len(cols), timeout=5.0)

    def counts(c=None):
        barrier.wait()                          # broken unless all three count together
        return {"en": 9, "fr": 1}

    monkeypatch.setattr(fts, "group_documents", counts)
    monkeypatch.setattr(llm, "language_restriction", lambda q: llm.Reading([], q, "en"))
    monkeypatch.setattr(language_plan, "_translations", lambda core, ask: ({t: core for t in ask}, "test"))
    p = language_plan.plan("whale hunt", cols, translate=True)
    assert not barrier.broken and p.main_by == {str(c.fts_dir): ("en",) for c in cols}


def test_a_stale_count_is_served_at_once_and_counted_again_off_the_path(cols, monkeypatch):
    c = cols[0]
    now = {"en": 9, "fr": 1}
    gate = threading.Event()
    gate.set()
    counted: list[str] = []

    def counts(col=None):
        gate.wait(5.0)
        counted.append(threading.current_thread().name)
        return dict(now)

    monkeypatch.setattr(fts, "group_documents", counts)
    monkeypatch.setattr(language_plan, "_MAIN_TTL_S", 0.0)
    assert language_plan.main_languages(c, 0.9) == ("en",)
    assert language_plan.main_languages(c, 0.9) == ("en",) and len(counted) == 1, \
        "an index that has not changed is never counted again"
    now = {"fr": 9, "en": 1}
    _touch(c)
    gate.clear()                                # a count that takes its time
    t0 = time.monotonic()
    assert language_plan.main_languages(c, 0.9) == ("en",), "the stale count, served as it is"
    assert time.monotonic() - t0 < 1.0, "the question did not wait for the count"
    gate.set()
    assert language_plan.drain(5.0)
    assert counted[-1] == "main-languages-recount"
    assert language_plan.main_languages(c, 0.9) == ("fr",)


def test_the_recount_waits_while_a_question_runs_and_no_longer_than_its_bound(cols, monkeypatch):
    c = cols[0]
    counted: list[int] = []
    monkeypatch.setattr(fts, "group_documents", lambda col=None: counted.append(1) or {"en": 9, "fr": 1})
    monkeypatch.setattr(language_plan, "_MAIN_TTL_S", 0.0)
    language_plan.main_languages(c, 0.9)
    quiet = {"s": 0.0}                          # a question running in this process
    monkeypatch.setattr(language_plan, "_quiet_s", lambda: quiet["s"])
    _touch(c)
    language_plan.main_languages(c, 0.9)
    assert not language_plan.drain(0.6) and counted == [1], "not while the question runs"
    quiet["s"] = float("inf")
    assert language_plan.drain(5.0) and counted == [1, 1]
    monkeypatch.setattr(language_plan, "RECOUNT_WAIT_S", 0.3)
    quiet["s"] = 0.0
    _touch(c)
    language_plan.main_languages(c, 0.9)
    assert language_plan.drain(5.0) and counted == [1, 1, 1], "questions without end do not stop it"


def test_the_web_counts_every_collection_at_its_start_and_a_question_counts_none(cols, monkeypatch, capsys):
    counted: list[int] = []
    monkeypatch.setattr(fts, "group_documents", lambda col=None: counted.append(1) or {"en": 9, "fr": 1})
    n, seconds = language_plan.warm(cols)
    assert n == len(cols) and len(counted) == len(cols) and seconds >= 0
    monkeypatch.setattr(llm, "language_restriction", lambda q: llm.Reading([], q, "en"))
    monkeypatch.setattr(language_plan, "_translations", lambda core, ask: ({t: core for t in ask}, "test"))
    language_plan.plan("whale hunt", cols, translate=True)
    assert len(counted) == len(cols), "the question counted nothing"
    monkeypatch.setattr(language_plan, "warm", lambda collections=None: (3, 1.25))
    assert warmup.count_main_languages("test") == (3, 1.25)
    said = capsys.readouterr().out
    assert "main languages: 3 collection(s) counted in 1.2 s (test)" in said


def test_a_count_that_fails_at_the_start_fails_nothing(monkeypatch):
    from app.engines import collections as collections_mod
    monkeypatch.setattr(collections_mod, "load_all", lambda *a, **k: (_ for _ in ()).throw(OSError("no file")))
    assert language_plan.warm()[0] == 0


def test_a_cached_plan_says_its_model_calls_took_nothing(cols, monkeypatch):
    """München, 2026-12-15: four gutenberg runs minutes apart each said
    languages_reading 42,948.5 and languages_translation 69,979.8 — the first
    run's waits, carried by the cached plan into every later search's
    timings. A plan its cache answers asked nothing: 0, and no split."""
    from app.ask import retrieval
    monkeypatch.setattr(fts, "group_documents", lambda c=None: {"en": 9, "fr": 1})

    def slow_reading(q):
        time.sleep(0.15)
        return llm.Reading([], q, "it")

    monkeypatch.setattr(llm, "language_restriction", slow_reading)
    monkeypatch.setattr(language_plan, "_translations", lambda core, ask: ({t: core for t in ask}, "test"))
    first = language_plan.plan("Chi era Giulio Cesare?", cols, translate=True)
    assert first.reading_ms >= 100 and retrieval._plan_split(first)
    again = language_plan.plan("Chi era Giulio Cesare?", cols, translate=True)
    assert (again.reading_ms, again.translate_ms) == (0.0, 0.0)
    assert retrieval._plan_split(again) == {}, "a cached plan asked nothing"
    assert again.translations == first.translations and first.reading_ms >= 100, \
        "the plan itself is the cached one; the first keeps its own times"
