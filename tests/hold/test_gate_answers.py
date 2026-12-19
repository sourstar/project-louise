"""The run's kept answers (app/hold/gate_answers.py): THE GATE IS PER EMBEDDER
(operator, 2026-12-05/06). What an exact run answered to a request is served
to another space's gate of that run; what is never served stays asked."""
from __future__ import annotations

import threading

from app.hold import gate_answers as ga

RUN = "sha256:" + "ab" * 32
OTHER = "sha256:" + "cd" * 32
V = [[0.25, -0.5, 1.0]]


def _session(tmp_path, **k):
    return ga.session(tmp_path, RUN, **{"serve": True, **k})


def test_an_answer_recorded_by_one_gate_is_served_to_the_next(tmp_path):
    with _session(tmp_path, serve=False) as first:
        assert first.lookup(["a text"], api="openai", window=None, model="m") is None
        first.record(["a text"], V, {RUN}, api="openai", window=None, model="m")
    with _session(tmp_path) as second:
        assert second.lookup(["a text"], api="openai", window=None, model="m") == V
        assert second.served == 1
    with ga.session(tmp_path, OTHER, serve=True) as other_run:
        assert other_run.lookup(["a text"], api="openai", window=None, model="m") is None


def test_the_request_is_the_key_its_model_window_and_api_included(tmp_path):
    with _session(tmp_path) as s:
        s.record(["t"], V, {RUN}, api="vega", window=1024, model="doc")
        assert s.lookup(["t"], api="vega", window=1024, model="doc") == V
        assert s.lookup(["t"], api="vega", window=8192, model="doc") is None
        assert s.lookup(["t"], api="vega", window=1024, model="query") is None, \
            "a query side is never answered with the document side's vectors"
        assert s.lookup(["t"], api="openai", window=1024, model="doc") is None
        assert s.lookup(["t2"], api="vega", window=1024, model="doc") is None


def test_nothing_is_served_unless_the_run_was_found_exact(tmp_path):
    with _session(tmp_path) as s:
        s.record(["t"], V, {RUN}, api="openai", window=None)
    with _session(tmp_path, serve=False) as s:
        assert s.lookup(["t"], api="openai", window=None) is None


def test_a_batch_is_served_only_where_the_run_is_batch_invariant(tmp_path):
    two = [[1.0, 0.0], [0.0, 1.0]]
    with _session(tmp_path) as s:
        s.record(["a", "b"], two, {RUN}, api="openai", window=None)
        assert s.lookup(["a", "b"], api="openai", window=None) is None
    with _session(tmp_path, batches=True) as s:
        assert s.lookup(["a", "b"], api="openai", window=None) == two


def test_the_park_cycles_ask_the_model_now(tmp_path):
    with _session(tmp_path) as s:
        s.record(["t"], V, {RUN}, api="openai", window=None)
        with ga.live():
            assert s.lookup(["t"], api="openai", window=None) is None
        assert s.lookup(["t"], api="openai", window=None) == V


def test_another_thread_is_never_served(tmp_path):
    """The batching's lanes: concurrency is measured as it is contributed."""
    got = []
    with _session(tmp_path) as s:
        s.record(["t"], V, {RUN}, api="openai", window=None)
        t = threading.Thread(target=lambda: got.append(s.lookup(["t"], api="openai", window=None)))
        t.start()
        t.join()
    assert got == [None]


def test_only_the_session_s_run_whole_and_finite_is_kept(tmp_path):
    with _session(tmp_path) as s:
        s.record(["x"], V, {OTHER}, api="openai", window=None)
        s.record(["y"], V, {RUN, OTHER}, api="openai", window=None)
        s.record(["z"], [[float("nan"), 1.0, 0.0]], {RUN}, api="openai", window=None)
        s.record(["w"], [], {RUN}, api="openai", window=None)
        for t in ("x", "y", "z", "w"):
            assert s.lookup([t], api="openai", window=None) is None, t
        assert s.asked == 4


def test_the_first_answer_kept_wins(tmp_path):
    with _session(tmp_path) as s:
        s.record(["t"], V, {RUN}, api="openai", window=None)
        s.record(["t"], [[9.0, 9.0, 9.0]], {RUN}, api="openai", window=None)
        assert s.lookup(["t"], api="openai", window=None) == V


def test_pairs_and_texts_are_other_requests(tmp_path):
    with _session(tmp_path, batches=True) as s:
        s.record([("a", "b")], V, {RUN}, api="openai", window=None)
        assert s.lookup([("a", "b")], api="openai", window=None) == V
        assert s.lookup(["a", "b"], api="openai", window=None) is None


def test_the_answers_are_derived_data_beside_the_collections(tmp_path, monkeypatch):
    from app.store import derived
    monkeypatch.delenv("LOUISE_CACHE_DIR", raising=False)
    assert ga.where(tmp_path) == tmp_path / derived.BESIDE / ga.KIND
    assert ga.current() is None
    with _session(tmp_path) as s:
        assert ga.current() is s
    assert ga.current() is None
