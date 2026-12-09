"""STATAHEAD (cursor.Progress.ahead): a scan's stats asked for ahead of it.

Gutenberg's scan of tank's HDD raidz waited ~60 % of its wall in stat, one
at a time (München, 2026-12-09: newfstatat in D state, ~60 reads/s per
disk). Threads now stat the next containers while the scan judges the
current one. What is tested here is what makes that safe and what makes it
pay: the answers are the scan's own, the scan never waits on the threads,
the threads ask for many stats at once, they ask for the members the cursor
will stat, and closing the walk drops what is queued.
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.plugins import cursor
from app.plugins.base import DiscoverState
from app.plugins.gutenberg.source import GutenbergSource


def _book(root, book_id, files):
    d = root / str(book_id)
    d.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (d / name).write_text(body, encoding="utf-8")
    return d


def _settle(root):
    past = time.time() - 60
    for p in (root, *root.iterdir()):
        os.utime(p, (past, past))


@pytest.fixture
def corpus(tmp_path):
    root = tmp_path / "corpus"
    for i in range(1, 41):
        _book(root, i, {f"pg{i}.txt": f"book {i}", f"pg{i}.rdf": "<rdf/>"})
    _book(root, 99, {})                     # an empty stub
    (root / "README").write_text("not a book", encoding="utf-8")
    _settle(root)
    return root


def _discover(corpus, state_dir):
    return list(GutenbergSource().discover(
        DiscoverState(corpus_root=corpus, state_dir=state_dir)))


class _Gate:
    """A `_warm` that records what it was asked and blocks until opened."""

    def __init__(self) -> None:
        self.open = threading.Event()
        self.lock = threading.Lock()
        self.calls: list[tuple[str, object]] = []
        self.running = 0
        self.most = 0

    def __call__(self, path, members) -> None:
        with self.lock:
            self.calls.append((path, members))
            self.running += 1
            self.most = max(self.most, self.running)
        try:
            self.open.wait(10)
        finally:
            with self.lock:
                self.running -= 1


def _until(cond, s=5.0) -> bool:
    end = time.monotonic() + s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def _statahead_threads():
    return [t for t in threading.enumerate() if t.name.startswith("statahead-")]


@pytest.fixture
def gate(monkeypatch):
    g = _Gate()
    monkeypatch.setattr(cursor, "_warm", g)
    yield g
    g.open.set()
    _until(lambda: not _statahead_threads())


def _progress(tmp_path, root):
    return cursor.Progress(DiscoverState(corpus_root=root, state_dir=tmp_path / "state"),
                           "t", members=True)


def test_the_scan_gives_the_same_answers_with_and_without_it(corpus, tmp_path, monkeypatch):
    """Two scans (the first finds everything, the second judges every book
    by the cursor) give the same refs and leave the same cursor, with the
    threads and without them."""
    with_dir, without_dir = tmp_path / "with", tmp_path / "without"
    with_dir.mkdir()
    without_dir.mkdir()
    got_with = [_discover(corpus, with_dir), _discover(corpus, with_dir)]
    monkeypatch.setattr(cursor.Progress, "ahead", lambda self, paths: iter(paths))
    got_without = [_discover(corpus, without_dir), _discover(corpus, without_dir)]
    assert got_with == got_without
    assert {r.native_id for r in got_with[0] if r.scope == "document"} == {
        str(i) for i in range(1, 41)}
    assert got_with[1] == [], "an unchanged corpus is still a stat pass"
    assert cursor.load(with_dir, "gutenberg") == cursor.load(without_dir, "gutenberg")


def test_every_path_comes_back_in_its_order(tmp_path):
    root = tmp_path / "c"
    root.mkdir()
    paths = [root / f"{i:04d}" for i in range(300)]
    for p in paths[::2]:
        p.mkdir()                           # the odd ones do not exist
    progress = _progress(tmp_path, root)
    assert list(progress.ahead(paths)) == paths
    assert list(progress.ahead([])) == []
    assert _until(lambda: not _statahead_threads())


def test_the_scan_never_waits_on_its_threads(tmp_path, gate):
    """Every stat ahead held on the disk: the scan still walks every path."""
    root = tmp_path / "c"
    root.mkdir()
    paths = [root / str(i) for i in range(500)]
    progress = _progress(tmp_path, root)
    out: list = []
    walker = threading.Thread(target=lambda: out.extend(progress.ahead(paths)))
    walker.start()
    walker.join(5)
    assert not walker.is_alive(), "the scan waited on a stat ahead of it"
    assert out == paths


def test_many_stats_are_asked_for_at_once(tmp_path, gate):
    """The disk sees AHEAD_THREADS stats at once, over the next AHEAD
    paths — not one at a time."""
    root = tmp_path / "c"
    root.mkdir()
    paths = [root / str(i) for i in range(cursor.AHEAD * 3)]
    walk = _progress(tmp_path, root).ahead(paths)
    assert next(walk) == paths[0]
    assert _until(lambda: gate.running == cursor.AHEAD_THREADS)
    assert gate.most == cursor.AHEAD_THREADS
    gate.open.set()
    # the rest of the window is stat-ed, and nothing beyond it (the head's
    # stat is cancelled if no thread had taken it when the scan got there)
    window = {os.fspath(p) for p in paths[:cursor.AHEAD]}
    assert _until(lambda: len(gate.calls) >= cursor.AHEAD - 1)
    time.sleep(0.05)
    asked = {c[0] for c in gate.calls}
    assert window - {os.fspath(paths[0])} <= asked <= window
    walk.close()


def test_the_members_the_cursor_names_are_stat_ed_ahead(corpus, tmp_path, monkeypatch):
    """What `unchanged` will stat — a known book's directory and the members
    its entry names — is what the threads stat ahead of it."""
    state = tmp_path / "state"
    state.mkdir()
    _discover(corpus, state)
    asked: dict[str, object] = {}

    class Recording(ThreadPoolExecutor):
        # what each stat ahead is ASKED for, whether or not a thread takes
        # it before the scan gets there and cancels it
        def submit(self, fn, *args, **kwargs):
            if fn is cursor._warm:
                asked[args[0]] = args[1]
            return super().submit(fn, *args, **kwargs)
    monkeypatch.setattr(cursor, "ThreadPoolExecutor", Recording)
    assert _discover(corpus, state) == []
    recorded = cursor.load(state, "gutenberg")
    books = [p for p in corpus.iterdir() if p.name.isdigit()]
    assert set(asked) == {os.fspath(b) for b in books}, "only book-shaped names"
    for book in books:
        assert asked[os.fspath(book)] == cursor._members_of(recorded[book.name])
    assert asked[os.fspath(corpus / "1")], "a book's members are stat-ed ahead too"


def test_closing_the_walk_drops_what_is_queued(tmp_path, gate):
    """A scan that stops (SIGTERM, an error) leaves no stats queued: only
    those already on the disk finish, and the threads go."""
    root = tmp_path / "c"
    root.mkdir()
    paths = [root / str(i) for i in range(cursor.AHEAD * 4)]
    walk = _progress(tmp_path, root).ahead(paths)
    for _ in range(3):
        next(walk)
    assert _until(lambda: gate.running == cursor.AHEAD_THREADS)
    walk.close()
    gate.open.set()
    assert _until(lambda: not _statahead_threads())
    assert len(gate.calls) == cursor.AHEAD_THREADS
