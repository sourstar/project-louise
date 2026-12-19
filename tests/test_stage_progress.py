"""A STAGE THAT MAKES NO PROGRESS SAYS SO BY ITSELF (the lessons of
EUR-Lex5.next, row G3; app/node/stage_progress.py): the operator's monitor knew a
"hang" and a "done not rising"; the worker says both — one step that has
not ended, or steps tried and none committing, for STALL_S — once, again
every SAY_EVERY_S, and once more when the stage commits again. It reports
and pauses nothing."""
from __future__ import annotations

import threading

import pytest

from tests.test_worker_memory_deferral import DEFER, _patch, _setup

from app.node import stage_progress as sp, worker
from app.node import worker_embed

M = 60.0


def _step(collection, stage, uid, did, *, start, end):
    s = sp.step(collection, stage, uid, now=start)
    s.__enter__()
    s.did = did
    s.end(now=end)


def _look(now):
    said: list[str] = []
    assert sp.look(said.append, now=now) == said
    return said


def test_a_stage_that_commits_is_never_said():
    for i in range(40):
        _step("alpha", "fts", f"u{i}", True, start=i * M, end=i * M + 30)
        assert _look(i * M + 45) == []


def test_one_step_that_has_not_ended_is_said_with_its_document_and_again_later():
    _step("alpha", "fts", "u0", True, start=0, end=10)
    s = sp.step("alpha", "fts", "32018R0688-bg", now=100)
    s.__enter__()
    assert _look(100 + sp.STALL_S - 1) == [], "under the bound: nothing"
    (line,) = _look(100 + sp.STALL_S + 1)
    assert line.startswith("alpha: fts has been in ONE step for 30 min") and "32018R0688-bg" in line
    assert "nothing is paused" in line
    assert _look(100 + sp.STALL_S + 120) == [], "said once per SAY_EVERY_S"
    (again,) = _look(100 + sp.STALL_S + sp.SAY_EVERY_S + 2)
    assert "ONE step for 1 h 00 min" in again
    s.did = True
    s.end(now=100 + 2 * sp.STALL_S + 60)
    (back,) = _look(100 + 2 * sp.STALL_S + 61)
    assert back.startswith("alpha: fts commits again") and _look(100 + 2 * sp.STALL_S + 200) == []


def test_steps_tried_and_none_committing_are_said_with_their_count_and_the_last_document():
    # "did work" is not "made progress": a deferral is a try, never progress
    _step("alpha", "rdf", "ok", True, start=0, end=5)
    for i in range(31):
        _step("alpha", "rdf", f"big-{i}", False, start=10 + i * M, end=12 + i * M)
    (line,) = _look(10 + 31 * M)
    assert line.startswith("alpha: rdf has made NO PROGRESS for 31 min: 31 step(s) ended without a commit")
    assert "the last on big-30" in line
    _step("alpha", "rdf", "big-30", True, start=32 * M, end=32 * M + 5)
    (back,) = _look(32 * M + 6)
    assert "rdf commits again" in back


def test_a_stage_nobody_tries_any_more_is_not_a_stall(monkeypatch):
    # paused, held by a mode, nothing selected: the steps stopped coming
    _step("alpha", "fts", "big", False, start=0, end=5)
    assert _look(5 + sp.STALL_S + 10) == [], "its last try is older than the bound: nobody is trying"
    # ...and when it is tried again after the gap, the clock starts with that step
    _step("alpha", "fts", "big", False, start=3 * sp.STALL_S, end=3 * sp.STALL_S + 5)
    assert _look(3 * sp.STALL_S + 60) == [], "one deferral a minute ago is not thirty minutes without progress"


def test_each_collection_and_stage_is_its_own():
    s = sp.step("alpha", "fts", "stuck", now=0)
    s.__enter__()
    for i in range(40):
        _step("beta", "fts", f"b{i}", True, start=i * M, end=i * M + 1)
        _step("alpha", "rdf", f"r{i}", True, start=i * M, end=i * M + 1)
    (line,) = _look(sp.STALL_S + 1)
    assert line.startswith("alpha: fts has been in ONE step")


def test_the_workers_step_is_noted_as_progress_or_as_a_try(tmp_path, monkeypatch, isolated_config):
    c, con, row = _setup(tmp_path, "fts")
    _patch(monkeypatch, "fts", lambda r: DEFER)
    assert worker._execute_step(con, c, "fts", row) is False
    flow = sp._flows[(c.name, "fts")]
    assert flow["tries"] == 1 and flow["last_uid"] == row["uid"] and flow["in_step"] is None
    assert flow["idle_since"] is not None, "a deferral is a try: the clock runs"


def test_a_step_of_the_worker_that_commits_stops_the_clock(tmp_path, isolated_config):
    c, con, row = _setup(tmp_path, "fts")
    assert worker._execute_step(con, c, "fts", row) is True
    flow = sp._flows[(c.name, "fts")]
    assert flow["tries"] == 0 and flow["idle_since"] is None and flow["in_step"] is None


def test_a_step_left_by_an_exception_is_a_try_that_committed_nothing():
    with pytest.raises(RuntimeError):
        with sp.step("alpha", "embed", "u1"):
            raise RuntimeError("the encoder went away")
    flow = sp._flows[("alpha", "embed")]
    assert flow["in_step"] is None and flow["tries"] == 1 and flow["last_uid"] == "u1"


def test_the_watcher_looks_until_it_is_stopped_and_never_raises(monkeypatch):
    stop, seen = threading.Event(), []

    def look(say):
        seen.append(1)
        if len(seen) == 1:
            raise RuntimeError("a reading that fails is the next look's")
        stop.set()
    monkeypatch.setattr(sp, "look", look)
    t = threading.Thread(target=sp.watch, args=(stop, print), kwargs={"every_s": 0.01})
    t.start()
    t.join(5)
    assert not t.is_alive() and len(seen) == 2


# ---- a long step commits as it goes: the embed stream (2026-12-18) ----------
#
# With the producers on, every document is embedded inside ONE call that
# selects, embeds and commits for as long as it may go on
# (`worker_embed._embed_parallel`). Only `_execute_step` was noted: rdf and fts. An
# embed stage that stood for hours was said by nobody.

def _stream(collection, stage, *, at):
    s = sp.step(collection, stage, None, now=at, begun=False)
    s.__enter__()
    return s


def test_a_step_that_selects_nothing_is_not_noted_at_all():
    with sp.step("alpha", "embed", None, begun=False) as s:
        s.did = False
    assert ("alpha", "embed") not in sp._flows and _look(10 * sp.STALL_S) == []
    sp.committed("alpha", "embed")
    assert ("alpha", "embed") not in sp._flows, "a commit outside a step notes nothing"


def test_a_stream_that_commits_is_never_said_however_long_it_runs():
    s = _stream("alpha", "embed", at=0)
    sp.begin("alpha", "embed", "u0", now=0)
    for i in range(1, 13):
        sp.committed("alpha", "embed", now=i * 10 * M)
        assert _look(i * 10 * M + 1) == [], "two hours in one step, a commit every ten minutes"
    s.did = True
    s.end(now=121 * M)
    assert _look(200 * M) == []


def test_a_stream_that_stops_committing_is_said_from_its_last_commit_and_when_it_moves_again():
    _stream("alpha", "embed", at=0)
    sp.begin("alpha", "embed", "u0", now=0)
    sp.committed("alpha", "embed", now=20 * M)
    sp.committed("alpha", "embed", now=40 * M)
    assert _look(40 * M + sp.STALL_S - 1) == [], "counted from its last commit, not from its start"
    (line,) = _look(40 * M + sp.STALL_S + 1)
    assert line.startswith("alpha: embed has committed NOTHING for 30 min in a step that is still running")
    assert "it committed 2 time(s) before that" in line and "nothing is paused" in line
    sp.committed("alpha", "embed", now=75 * M)
    (back,) = _look(75 * M + 1)
    assert back.startswith("alpha: embed commits again")
    assert _look(75 * M + 2) == []


def test_a_stream_does_not_commit_again_by_ending():
    # it committed, stood, was said, and ended: nothing moved at its end
    s = _stream("alpha", "embed", at=0)
    sp.begin("alpha", "embed", "u0", now=0)
    sp.committed("alpha", "embed", now=M)
    (said,) = _look(M + sp.STALL_S + 1)
    assert "committed NOTHING" in said
    s.did = True
    s.end(now=M + sp.STALL_S + 60)
    assert _look(M + sp.STALL_S + 61) == [], "an end is not a commit"
    # the next stream's first commit is
    _stream("alpha", "embed", at=M + sp.STALL_S + 70)
    sp.begin("alpha", "embed", "u9", now=M + sp.STALL_S + 70)
    sp.committed("alpha", "embed", now=M + sp.STALL_S + 80)
    (back,) = _look(M + sp.STALL_S + 81)
    assert "embed commits again" in back


def test_a_stream_whose_every_document_defers_is_a_try():
    for i in range(31):
        s = _stream("alpha", "embed", at=i * M)
        sp.begin("alpha", "embed", f"u{i}", now=i * M)
        s.did = False
        s.end(now=i * M + 6)
    (line,) = _look(31 * M)
    assert line.startswith("alpha: embed has made NO PROGRESS for 31 min: 31 step(s) ended without a commit")
    assert "the last on u30" in line


# the worker's own stream, through the fixtures of its tests

from tests.test_worker_parallel_embed import FakePlugin, collection  # noqa: E402,F401

from app.engines import collections as collections_mod, embeddings
from app.store import db  # noqa: E402


def test_the_workers_embed_stream_is_noted_with_its_commits(collection, monkeypatch):
    con = db.connect(collection)
    monkeypatch.setattr(embeddings, "_embed_texts",
                        lambda texts, timeout=300, recipe=None, query=False: [[1.0] + [0.0] * 7 for _ in texts])
    notes: list[tuple] = []
    real = sp.committed
    monkeypatch.setattr(sp, "committed", lambda *key, **kw: (notes.append(
        (key, sp._flows[key]["in_step"][0])), real(*key, **kw))[1])
    recipe = collections_mod.recipe_for(collection)
    assert worker_embed._execute_stream(con, collection, recipe) is True
    assert notes and set(notes) == {((collection.name, "embed"), "fake:1")}, \
        "each batch committed is noted, inside the step that began on the first candidate"
    flow = sp._flows[(collection.name, "embed")]
    assert flow["in_step"] is None and flow["tries"] == 0 and flow["idle_since"] is None
    # nothing left: a call that selects nothing is neither a try nor progress
    before = dict(flow)
    assert worker_embed._execute_stream(con, collection, recipe) is False
    assert sp._flows[(collection.name, "embed")] == before


def test_the_workers_embed_stream_that_defers_everything_is_a_try(collection, monkeypatch):
    con = db.connect(collection)

    def down(texts, timeout=300, recipe=None, query=False):
        import httpx
        raise httpx.ConnectError("connection refused")
    monkeypatch.setattr(embeddings, "_embed_texts", down)
    assert worker_embed._execute_stream(con, collection, collections_mod.recipe_for(collection)) is False
    flow = sp._flows[(collection.name, "embed")]
    assert flow["tries"] == 1 and flow["last_uid"] and flow["idle_since"] is not None
    assert con.execute("SELECT COUNT(*) FROM documents WHERE error IS NOT NULL").fetchone()[0] == 0


def test_both_callers_of_the_stream_go_through_the_noted_one():
    # nobody calls `_embed_parallel` but `_execute_stream`: a caller of the
    # stream itself would embed unseen by the watcher
    import ast
    import inspect
    from tools import stages
    trees = [stages.tree_of(m) for m in stages.worker_modules()]     # the worker's own module and its parts

    def callers(name):
        # `name(…)` in the module that defines it, `worker_embed.name(…)` from another of the worker's
        return {f.name for tree in trees for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
                for n in ast.walk(f) if isinstance(n, ast.Call)
                and name in (getattr(n.func, "id", ""), getattr(n.func, "attr", ""))}
    assert callers("_embed_parallel") == {"_execute_stream"}
    assert callers("_execute_stream") == {"_producer_step", "_run_one_step"}
