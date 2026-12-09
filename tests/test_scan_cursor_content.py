"""The scan cursor judges a container's change by its CONTENT (CLAUDE.md, "A
FILE'S CHANGE IS JUDGED BY ITS CONTENT, NEVER BY ITS SIZE AND TICK";
operator 2026-12-09, choice A): the stat says when to look, the SHA-256
whether it changed (app/plugins/cursor.py, "THE CONTENT RULE")."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from app.plugins import cursor
from app.plugins.base import DiscoverState


def _state(root: Path, state_dir: Path) -> DiscoverState:
    return DiscoverState(corpus_root=root, state_dir=state_dir)


def _scan_once(root: Path, state_dir: Path, *paths: Path) -> None:
    """A scan that read `paths` whole and committed them."""
    st = _state(root, state_dir)
    p = cursor.Progress(st, "fake")
    p.started_ns = time.time_ns() + 10**12          # every file settled
    for path in paths:
        p.stage(path, complete_at=0)
    p.flush()


def _old(path: Path, seconds: int = 3600) -> None:
    t = time.time_ns() - seconds * 10**9
    os.utime(path, ns=(t, t))


def _age_digests(state_dir: Path, seconds: int) -> None:
    d = cursor.load_digests(state_dir, "fake")
    for v in d.values():
        v["verified"] -= seconds * 10**9
    cursor.save_digests(state_dir, "fake", d)


def test_a_container_is_recorded_with_the_digest_of_its_bytes(tmp_path):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    assert cursor.load_digests(sd, "fake")["a.bin"]["sha256"] == hashlib.sha256(b"x" * 100).hexdigest()


def test_an_unchanged_verified_container_is_skipped_without_a_read(tmp_path, monkeypatch):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    reads = []
    monkeypatch.setattr(cursor, "content_digest", lambda *a, **k: reads.append(a) or "")
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is True
    assert reads == [], "a settled stat inside its period decides when: no read"


def test_bytes_changed_under_the_same_stat_are_seen_when_due(tmp_path):
    """Two files of one size within one tick (München, 7bae1059): the stat
    stays, the content moved. The period's hash sees it."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    st = f.stat()
    f.write_bytes(b"y" * 100)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))         # the same (mtime, size)
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is True, "not due yet"
    _age_digests(sd, cursor.VERIFY_S)
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is False


def test_a_racy_entry_is_hashed_again(tmp_path):
    """Hashed within RACY_NS of its last write: a second write in the same
    tick keeps the stat, so the stat is not trusted."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100)               # mtime: now
    _scan_once(root, sd, f)
    st = f.stat()
    f.write_bytes(b"y" * 100)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is False


def test_the_same_bytes_under_a_new_stat_are_refreshed_not_walked(tmp_path):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    _old(f, 60)                                               # a touch: new mtime, same bytes
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is True
    p.flush()
    assert cursor.load(sd, "fake")["a.bin"][0] == f.stat().st_mtime_ns, "the stat refreshed"


def test_a_cursor_written_before_digests_takes_its_baseline_without_a_walk(tmp_path):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    cursor.save(sd, "fake", {"a.bin": cursor.signature(f)})   # the old shape, no digests
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is True
    p.flush()
    assert cursor.load_digests(sd, "fake")["a.bin"]["sha256"] == hashlib.sha256(b"x" * 100).hexdigest()


def test_due_entries_are_hashed_on_threads_ahead_of_the_walk(tmp_path):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    files = []
    for i in range(6):
        f = root / f"{i}.bin"; f.write_bytes(bytes([i]) * 1000); _old(f); files.append(f)
    _scan_once(root, sd, *files)
    _age_digests(sd, cursor.VERIFY_S)
    p = cursor.Progress(_state(root, sd), "fake")
    assert p._pool is not None and set(p._ahead) == {f.name for f in files}
    assert all(p.unchanged(f) for f in files)


def test_a_member_rewritten_in_place_under_its_old_stat_is_seen_when_due(tmp_path):
    root, sd = tmp_path / "c", tmp_path / "s"
    book = root / "10"; book.mkdir(parents=True); sd.mkdir()
    m = book / "pg10.rdf"; m.write_bytes(b"<a/>"); _old(m); _old(book)
    st = _state(root, sd)
    p = cursor.Progress(st, "fake", members=True)
    p.started_ns = time.time_ns() + 10**12
    p.stage(book, members=["pg10.rdf"], complete_at=0); p.flush()
    s = m.stat()
    m.write_bytes(b"<b/>"); os.utime(m, ns=(s.st_atime_ns, s.st_mtime_ns))
    _age_digests(sd, cursor.VERIFY_S)
    assert cursor.Progress(_state(root, sd), "fake", members=True).unchanged(book) is False


def test_rescan_forgets_the_digests_too(tmp_path):
    cursor.save(tmp_path, "fake", {"a": [1, 1]})
    cursor.save_digests(tmp_path, "fake", {"a": {"sha256": "0", "verified": 1}})
    cursor.save_digests(tmp_path, "fake-route", {"b": {"sha256": "0", "verified": 1}})
    assert cursor.clear(tmp_path, "fake") is True
    assert cursor.load_digests(tmp_path, "fake") == {} and cursor.load_digests(tmp_path, "fake-route") == {}


def test_a_container_changed_while_hashed_is_not_staged(tmp_path, monkeypatch):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    real = cursor.content_digest

    def rewrite_while_hashing(path, members=None, stop=None):
        out = real(path, members, stop)
        f.write_bytes(b"x" * 101)
        return out
    monkeypatch.setattr(cursor, "content_digest", rewrite_while_hashing)
    _scan_once(root, sd, f)
    assert cursor.load(sd, "fake") == {}


def test_a_big_container_is_hashed_only_when_the_walk_asks(tmp_path, monkeypatch):
    """A superseded dump left in the corpus costs no read."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    big, small = root / "big.bz2", root / "small.bin"
    for f in (big, small):
        f.write_bytes(b"z" * 64); _old(f)
    _scan_once(root, sd, big, small)
    _age_digests(sd, cursor.VERIFY_S)
    monkeypatch.setattr(cursor, "AHEAD_MAX", 63)
    small.write_bytes(b"z" * 10); _old(small)          # below the bound
    cursor.save(sd, "fake", {**cursor.load(sd, "fake"), "small.bin": cursor.signature(small)})
    p = cursor.Progress(_state(root, sd), "fake")
    assert set(p._ahead) == {"small.bin"}
    assert p.unchanged(big) is True, "hashed in place when asked"


def _counting(monkeypatch):
    reads = []
    real = cursor.content_digest
    monkeypatch.setattr(cursor, "content_digest",
                        lambda path, members=None, stop=None: reads.append(path) or real(path, members, stop))
    return reads


def test_a_changed_container_is_hashed_once_not_again_at_staging(tmp_path, monkeypatch):
    """architecture's review (2026-12-09): `unchanged` hashed a changed
    container, the walk read it, and `stage` hashed it again."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    f.write_bytes(b"y" * 120); _old(f, 60)
    monkeypatch.setattr(cursor, "RACY_NS", 0)
    reads = _counting(monkeypatch)
    p = cursor.Progress(_state(root, sd), "fake")
    p.started_ns = time.time_ns() + 10**12
    assert p.unchanged(f) is False
    p.stage(f, complete_at=0); p.flush()
    assert reads == [f], "one read of the changed container"
    assert cursor.load_digests(sd, "fake")["a.bin"]["sha256"] == hashlib.sha256(b"y" * 120).hexdigest()


def test_a_container_written_after_its_hash_is_hashed_again_at_staging(tmp_path, monkeypatch):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    f.write_bytes(b"y" * 120); _old(f, 60)
    monkeypatch.setattr(cursor, "RACY_NS", 0)
    p = cursor.Progress(_state(root, sd), "fake")
    p.started_ns = time.time_ns() + 10**12
    assert p.unchanged(f) is False
    st = f.stat()
    f.write_bytes(b"z" * 120)                          # same size; ctime moves
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    p.stage(f, complete_at=0); p.flush()
    assert cursor.load_digests(sd, "fake")["a.bin"]["sha256"] == hashlib.sha256(b"z" * 120).hexdigest()
