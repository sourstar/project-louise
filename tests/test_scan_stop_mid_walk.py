"""A scan hears the stop INSIDE its source's walk, not only at a ref.

München, 2026-12-12: the worker was SIGKILLed (137) at both of two stops.
gutenberg's, gutenberg-nemo's and eurlex5-nemo-1024's scans walked on for 90 s
and more after SIGTERM — "0 units taken so far … 4 min in" — because the
orchestrator (discovery.sync_collection) asked the stop only between two refs,
and these walks go a long way between two: EUR-Lex sorts every unit before its
first ref, and a corpus whose containers are all unchanged yields none at all.

`DiscoverState.stopped()` (and `cursor.Progress`, per container) raises
`ScanStopped`; sync_collection ends the scan `interrupted`, as at a ref. It is
a BaseException so a source's `except Exception` around a container cannot
turn the stop into an error ref (an error removes a document from every
selection until a human intervenes).
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from app.engines import collections as collections_mod
from app.store import db
from app.engines import discovery
from app.plugins.base import DiscoverState, DocRef, ScanStopped


class _StopAfter:
    """A stop that trips once is_set() has been asked `n` times."""

    def __init__(self, n: int) -> None:
        self.n = n
        self.asked = 0

    def is_set(self) -> bool:
        self.asked += 1
        return self.asked > self.n

    def wait(self, timeout: float | None = None) -> bool:
        return self.is_set()


class _LongWalk:
    """EUR-Lex's shape: every unit walked before the first ref; each unit
    inside the source's own `except Exception`, as the real sources do."""
    source_id = "longwalk"
    chunking_profile = "book"

    def __init__(self, units: int) -> None:
        self.units = units
        self.walked = 0

    def discover(self, state):
        found = []
        for i in range(self.units):
            try:
                state.stopped()
                self.walked += 1
                found.append(i)
            except Exception as e:  # noqa: BLE001 — the source's container handler
                yield DocRef(source_id=self.source_id, native_id=str(i), locator=f"/u/{i}",
                             scope="container", error=f"unreadable unit: {e}")
        for i in found:
            yield DocRef(source_id=self.source_id, native_id=str(i), locator=f"/u/{i}", mtime=1, size=1)

    def fetch(self, ref):
        raise AssertionError("not fetched")


def _collection(tmp_path, plugin="longwalk"):
    return collections_mod.Collection(
        name="lw", plugin=plugin, profile=None, embed_mode_default=None,
        corpus_dir=tmp_path, manifest_path=tmp_path / "lw" / "manifest.db",
        fts_dir=tmp_path / "lw" / "fts", lance_dir=tmp_path / "lw" / "lancedb")


def test_a_stop_heard_inside_the_walk_ends_the_scan_interrupted(tmp_path, monkeypatch):
    src = _LongWalk(10_000)
    monkeypatch.setitem(collections_mod.PLUGIN_REGISTRY, "longwalk", src)
    c = _collection(tmp_path)
    con = db.connect(c)
    stop = _StopAfter(50)

    stats = discovery.sync_collection(con, c, stop=stop)

    assert stats.get("interrupted") is True
    assert src.walked == 50, "the walk stops at the unit the stop was heard at"
    # no ref was reached, so nothing is written: least of all an error
    assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    events = [r[0] for r in con.execute("SELECT message FROM events")]
    assert any("discovery interrupted" in m for m in events), events
    assert not any("discovery done" in m for m in events), events


def test_the_stop_passes_a_sources_except_exception(tmp_path):
    """ScanStopped is a BaseException: the source's container handler above
    would otherwise yield an error ref for the unit the stop was heard at."""
    assert not issubclass(ScanStopped, Exception)
    src = _LongWalk(3)
    ev = threading.Event()
    ev.set()
    with pytest.raises(ScanStopped):
        list(src.discover(DiscoverState(corpus_root=tmp_path, state_dir=None, stop=ev)))


def test_a_state_with_no_stop_never_stops():
    DiscoverState(corpus_root=Path("."), state_dir=None).stopped()      # no raise
    ev = threading.Event()
    DiscoverState(corpus_root=Path("."), state_dir=None, stop=ev).stopped()


# --- the real sources ------------------------------------------------------

def _settle(root: Path) -> None:
    past = time.time() - 60
    for dirpath, dirnames, filenames in os.walk(root):
        for n in (*dirnames, *filenames):
            os.utime(Path(dirpath) / n, (past, past))
    os.utime(root, (past, past))


def _stopped_state(root: Path, state_dir: Path | None) -> DiscoverState:
    ev = threading.Event()
    ev.set()
    return DiscoverState(corpus_root=root, state_dir=state_dir, stop=ev)


def test_gutenberg_unchanged_books_hear_the_stop(tmp_path):
    """gutenberg's second scan, every book unchanged, yields no ref: the
    stop is heard per book (`cursor.Progress.unchanged`)."""
    from app.plugins.gutenberg.source import GutenbergSource
    root = tmp_path / "corpus"
    for i in (1, 2, 3):
        (root / str(i)).mkdir(parents=True)
        (root / str(i) / f"pg{i}.txt").write_text(f"book {i}", encoding="utf-8")
    _settle(root)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    assert len(list(GutenbergSource().discover(DiscoverState(corpus_root=root, state_dir=state_dir)))) == 3
    assert list(GutenbergSource().discover(DiscoverState(corpus_root=root, state_dir=state_dir))) == []

    with pytest.raises(ScanStopped):
        list(GutenbergSource().discover(_stopped_state(root, state_dir)))
    # and the cursor is intact: the next scan is the same stat pass
    assert list(GutenbergSource().discover(DiscoverState(corpus_root=root, state_dir=state_dir))) == []


def test_eurlex_hears_the_stop_per_unit_walked(tmp_path):
    from app.plugins.eurlex.source import EurlexSource
    root = tmp_path / "corpus"
    for celex in ("32020R0001", "32020R0002"):
        (root / "lang=it" / "2020" / celex).mkdir(parents=True)
    # not landed units: walked, no ref
    assert list(EurlexSource().discover(DiscoverState(corpus_root=root, state_dir=None))) == []
    with pytest.raises(ScanStopped):
        list(EurlexSource().discover(_stopped_state(root, None)))


@pytest.mark.parametrize("plugin, sub", [("met", "objects"), ("louvre", "objects"), ("step", "readings")])
def test_bucketed_sources_hear_the_stop_per_bucket(tmp_path, plugin, sub):
    import importlib
    mod = importlib.import_module(f"app.plugins.{plugin}.source")
    cls = {"met": "MetSource", "louvre": "LouvreSource", "step": "StepSource"}[plugin]
    root = tmp_path / "corpus"
    (root / sub / "0").mkdir(parents=True)
    src = getattr(mod, cls)()
    assert list(src.discover(DiscoverState(corpus_root=root, state_dir=None))) == []
    with pytest.raises(ScanStopped):
        list(src.discover(_stopped_state(root, None)))
