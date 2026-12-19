"""discovery._Pipeline: batch N+1 decided while N is written, never against
rows N is still writing, and nothing written after a batch that failed."""
from __future__ import annotations

import threading
import time

import pytest

from app.engines import discovery


class _State:
    def __init__(self):
        self.committed = 0
        self.on_commit = []


@pytest.fixture
def traced(monkeypatch):
    log: list[tuple[str, int]] = []
    writing = threading.Event()
    results: dict[int, bool] = {}

    def decide(con, plugin, batch, counts, **k):
        log.append(("decide", batch[0], writing.is_set()))
        return batch[0]

    def commit(con, plan, counts, stop, **k):
        writing.set()
        time.sleep(0.05)
        log.append(("commit", plan))
        writing.clear()
        return results.get(plan, True)

    monkeypatch.setattr(discovery, "_decide", decide)
    monkeypatch.setattr(discovery, "_commit", commit)
    monkeypatch.setattr(discovery.db, "connect", lambda *a, **k: type("C", (), {"close": lambda s: None})())
    return log, results


def _pipe(state, plugin=None):
    return discovery._Pipeline(None, plugin or object(), None, {}, None, state, withdraw=None,
                               adopt=False, superseded=True, timing={})


def test_disjoint_batches_overlap_and_commit_in_order(traced):
    log, _ = traced
    state = _State()
    with _pipe(state) as p:
        assert p.submit([1], {"a"}, wait=True)
        assert p.submit([2], {"b"}, wait=True)
        assert p.submit([3], {"c"}, wait=True)
        assert p.finish()
    assert [e for e in log if e[0] == "commit"] == [("commit", 1), ("commit", 2), ("commit", 3)]
    assert any(e[0] == "decide" and e[2] for e in log), "a batch decided while the one before was written"
    assert state.committed == 3 and p.taken == 3


def test_a_batch_sharing_a_uid_waits_for_the_one_before(traced):
    log, _ = traced
    with _pipe(_State()) as p:
        p.submit([1], {"a", "x"}, wait=True)
        p.submit([2], {"x"}, wait=True)
        p.finish()
    i_commit1 = log.index(("commit", 1))
    i_decide2 = next(i for i, e in enumerate(log) if e[:2] == ("decide", 2))
    assert i_commit1 < i_decide2 and log[i_decide2][2] is False


def test_a_source_with_alternative_ids_never_overlaps(traced):
    log, _ = traced
    plugin = type("P", (), {"superseded_ids": lambda self, ref: []})()
    with _pipe(_State(), plugin) as p:
        p.submit([1], {"a"}, wait=True)
        p.submit([2], {"b"}, wait=True)
        p.finish()
    assert not any(e[0] == "decide" and e[2] for e in log)
    assert log.index(("commit", 1)) < next(i for i, e in enumerate(log) if e[:2] == ("decide", 2))


def test_nothing_is_written_after_a_batch_that_failed(traced):
    log, results = traced
    results[1] = False
    state = _State()
    with _pipe(state) as p:
        assert p.submit([1], {"a"}, wait=True)
        assert p.submit([2], {"b"}, wait=True) is False      # learns of batch 1 before handing 2 over
        assert p.submit([3], {"c"}, wait=True) is False
        assert p.finish() is False
    assert [e for e in log if e[0] == "commit"] == [("commit", 1)]
    assert state.committed == 0
