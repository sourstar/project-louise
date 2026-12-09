"""An interrupted wikipedia scan resumes INSIDE its dump, at the first stream
not committed (operator, 2026-12-09, choice A: a scan's unit is bounded;
cursor.Progress.resume_at), and only over the bytes it walked."""
from __future__ import annotations

import os
import time

import pytest

from app.plugins import cursor
from app.plugins.base import DiscoverState
from app.plugins.wikipedia import SOURCE
from tests.test_plugins_wikipedia_source import corpus, nid, _files_cache_floor_not_this_tests  # noqa: F401


def _commit(state: DiscoverState, wait_for=None) -> None:
    state.committed = state.received
    deadline = time.time() + 5
    while True:
        for hook in state.on_commit:
            hook()
        if wait_for is None or wait_for() or time.time() > deadline:
            return
        time.sleep(0.02)


def _interrupted_after_the_first_stream(corpus, state_dir):
    state = DiscoverState(corpus_root=corpus, state_dir=state_dir)
    walk = SOURCE.discover(state)
    seen = []
    for ref in walk:
        state.received += 1
        if ref.native_id == nid(3):          # the second stream's first page
            break
        seen.append(ref.native_id)
    state.received -= 1                      # nid(3) taken, never committed
    _commit(state, wait_for=lambda: cursor.load_positions(state_dir, "wikipedia"))
    walk.close()
    return seen


@pytest.fixture(autouse=True)
def _every_stream(monkeypatch):
    monkeypatch.setattr(cursor, "POSITION_EVERY", 1)


def test_a_resumed_walk_starts_at_the_first_stream_not_committed(corpus, tmp_path):
    first = _interrupted_after_the_first_stream(corpus, tmp_path)
    assert first and nid(3) not in first
    again = [r.native_id for r in SOURCE.discover(DiscoverState(corpus_root=corpus, state_dir=tmp_path))]
    assert again == [nid(3)], "the first stream's pages are not yielded again"


def test_a_dump_whose_bytes_changed_is_walked_from_its_start(corpus, tmp_path):
    _interrupted_after_the_first_stream(corpus, tmp_path)
    dump = next(corpus.rglob("*multistream.xml.bz2"))
    st = dump.stat()
    with open(dump, "ab") as f:
        f.write(b"\0")                       # other bytes
    os.utime(dump, ns=(st.st_atime_ns, st.st_mtime_ns))
    again = {r.native_id for r in SOURCE.discover(DiscoverState(corpus_root=corpus, state_dir=tmp_path))}
    assert {nid(1), nid(3)} <= again


def test_a_dump_recorded_whole_forgets_its_position(corpus, tmp_path):
    _interrupted_after_the_first_stream(corpus, tmp_path)
    state = DiscoverState(corpus_root=corpus, state_dir=tmp_path)
    for _ in SOURCE.discover(state):
        state.received += 1
    _commit(state)
    assert cursor.load_positions(tmp_path, "wikipedia") == {}
