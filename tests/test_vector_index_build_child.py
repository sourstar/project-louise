"""A vector index built in a single-use child (app/store/lance_child.py
`create_index`; München, 2026-12-01: gutenberg's retrain in the worker left
its cgroup at a 19.8 GB peak of a 24 GiB cap, the file cache and the build's
own memory not to be told apart). The child names the build's own peak, and
a build killed for memory is not tried again by the worker (the OOM rule)."""
from __future__ import annotations

import json

import pytest

from app.store import config, lance_child, vector_index
from tests.test_vector_index import _fill, collection  # noqa: F401 — the fixture


def test_the_build_runs_in_a_child_and_says_its_own_peak(collection, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "LANCE_CHILD", True)
    _fill(collection, 600)
    said = []
    out = vector_index.build(collection, index_type="ivf_flat", partitions=4, log=said.append)
    assert out["built"] and out["peak_rss_bytes"] and out["peak_rss_bytes"] > 10 * 2**20
    assert "peak memory" in said[0] and "in its own process" in said[0]
    assert vector_index.stats(collection)["indexed"], "the child's commit is the table's"


def test_without_a_child_it_builds_here_as_before(collection):  # noqa: F811 — LANCE_CHILD off in tests
    _fill(collection, 600)
    out = vector_index.build(collection, index_type="ivf_flat", partitions=4)
    assert out["built"] and out["peak_rss_bytes"] is None


def _killed(*a, **kw):
    raise lance_child.ChildLost("the process building the vector index died before it answered")


def test_a_build_killed_for_memory_is_marked_and_the_worker_does_not_try_again(collection, monkeypatch):  # noqa: F811
    from app.node import worker_acquire
    monkeypatch.setattr(config, "VECTOR_INDEX_MIN_ROWS", 200)
    monkeypatch.setattr(vector_index, "partitions_for", lambda rows: 4)
    monkeypatch.setattr(config, "VECTOR_INDEX_TYPE", "ivf_flat")
    _fill(collection, 600)
    vector_index.build_scalar(collection)
    monkeypatch.setattr(lance_child, "create_index", _killed)
    with pytest.raises(lance_child.ChildLost):
        for _ in range(4):                                    # the cheap steps of a pass first
            vector_index.ensure(collection)
    mark = vector_index.killed_mark(collection)
    assert json.loads(mark.read_text())["rows"] == 600
    assert worker_acquire._vector_writes_allowed(collection), "the writers stood down for the build go on after it"
    said = []
    monkeypatch.setattr(lance_child, "create_index", lambda *a, **kw: pytest.fail("tried again"))
    for _ in range(3):
        assert not (vector_index.ensure(collection, log=said.append) or {}).get("built")
    assert len([s for s in said if "NOT tried again" in s]) == 1, "said once a process"


def test_the_operators_build_once_the_cause_is_known_clears_the_mark(collection, monkeypatch):  # noqa: F811
    _fill(collection, 600)
    monkeypatch.setattr(lance_child, "create_index", _killed)
    with pytest.raises(lance_child.ChildLost):
        vector_index.build(collection, index_type="ivf_flat", partitions=4)
    assert vector_index.killed_mark(collection).is_file()
    monkeypatch.undo()
    assert vector_index.build(collection, index_type="ivf_flat", partitions=4)["built"]
    assert not vector_index.killed_mark(collection).exists()
