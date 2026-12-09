"""The scan cursor judges a container's change by its CONTENT (CLAUDE.md, "A
FILE'S CHANGE IS JUDGED BY ITS CONTENT, NEVER BY ITS SIZE AND TICK";
operator 2026-12-09, choices A then B): the stat and the stamp (inode,
ctime) say when to look, the SHA-256 whether it changed, and a paced weekly
scrub hashes again what the stamp cannot see (app/plugins/cursor.py, "THE
CONTENT RULE")."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import pytest

from app.plugins import cursor
from app.plugins.base import DiscoverState


@pytest.fixture(autouse=True)
def _not_racy(monkeypatch):
    """A fixture's file was written (and utime'd: its ctime moves) a moment
    before it is stamped, which IS racy; the racy test sets the window back."""
    monkeypatch.setattr(cursor, "RACY_NS", 0)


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


def test_a_racy_entry_is_hashed_again(tmp_path, monkeypatch):
    """Hashed within RACY_NS of its last write: a second write in the same
    tick keeps the stat, so the stat is not trusted."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    monkeypatch.setattr(cursor, "RACY_NS", 2_000_000_000)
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

    def rewrite_while_hashing(path, members=None, stop=None, pace=None):
        out = real(path, members, stop, pace)
        f.write_bytes(b"x" * 101)
        return out
    monkeypatch.setattr(cursor, "content_digest", rewrite_while_hashing)
    _scan_once(root, sd, f)
    assert cursor.load(sd, "fake") == {}


def _counting(monkeypatch):
    reads = []
    real = cursor.content_digest
    monkeypatch.setattr(cursor, "content_digest",
                        lambda path, members=None, stop=None, pace=None: reads.append(path) or real(path, members, stop, pace))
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


def test_bytes_rewritten_under_the_same_mtime_and_size_are_seen_at_once(tmp_path):
    """Two files of one size within one tick (München, 7bae1059): mtime and
    size stay, the ctime moves — the stamp sees it without waiting."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    st = f.stat()
    f.write_bytes(b"y" * 100)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))         # the same (mtime, size)
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is False


def test_new_bytes_under_an_identical_stamp_are_found_by_the_scrub(tmp_path, monkeypatch):
    """What no stat can see (a clock set back, a stamp equal by accident) is
    the weekly scrub's: found in the background, walked at the next scan."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    fixed = cursor.stamp(f)
    monkeypatch.setattr(cursor, "stamp", lambda path, members=None: fixed)
    real = cursor.sig_and_stamp
    monkeypatch.setattr(cursor, "sig_and_stamp", lambda path, members=None: (real(path, members)[0], fixed))
    st = f.stat()
    f.write_bytes(b"y" * 100)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is True, "not due yet"
    _age_digests(sd, cursor.VERIFY_S)
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is True, "trusted now, queued"
    cursor.scrub_join()
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is False, "walked at the next scan"


def test_the_scrub_is_paced():
    now = [0.0]
    slept = []
    pace = cursor.Pace(100, clock=lambda: now[0], sleep=lambda t: (slept.append(t), now.__setitem__(0, now[0] + t)))
    for _ in range(5):
        pace.take(100)
    assert abs(sum(slept) - 5.0) < 1e-9, "500 bytes at 100 B/s take 5 s"


def test_the_scrub_does_not_stand_in_the_walks_way(tmp_path, monkeypatch):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    _scan_once(root, sd, f)
    _age_digests(sd, cursor.VERIFY_S)
    reads = []
    real = cursor.content_digest

    def slow(path, members=None, stop=None, pace=None):
        reads.append(path)
        return real(path, members, stop, pace)
    monkeypatch.setattr(cursor, "content_digest", slow)
    t = time.monotonic()
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is True
    assert time.monotonic() - t < 1.0
    cursor.scrub_join()
    assert reads == [f], "hashed once, on the scrub's thread"


def test_a_cursor_written_before_digests_takes_its_stamp_and_no_read(tmp_path, monkeypatch):
    """The deploy reads no corpus: the stamp is taken, the scrub hashes it
    within the week."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    cursor.save(sd, "fake", {"a.bin": cursor.signature(f)})   # the old shape, no digests
    reads = []
    monkeypatch.setattr(cursor, "content_digest", lambda *a, **k: reads.append(a) or "")
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is True
    p.flush()
    d = cursor.load_digests(sd, "fake")["a.bin"]
    assert d["stat"] == cursor.stamp(f) and "sha256" not in d and reads == []


def test_a_stamped_entry_takes_its_baseline_from_the_scrub(tmp_path, monkeypatch):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    cursor.save(sd, "fake", {"a.bin": cursor.signature(f)})
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is True                           # the stamp taken, no digest
    p.flush()
    monkeypatch.setattr(cursor, "_verify_after_ns", lambda k: 0)   # due now
    assert cursor.Progress(_state(root, sd), "fake").unchanged(f) is True
    cursor.scrub_join()
    p = cursor.Progress(_state(root, sd), "fake")
    p.flush()
    assert cursor.load_digests(sd, "fake")["a.bin"]["sha256"] == hashlib.sha256(b"x" * 100).hexdigest()


def test_a_member_rewritten_in_place_under_its_old_stat_is_seen(tmp_path):
    root, sd = tmp_path / "c", tmp_path / "s"
    book = root / "10"; book.mkdir(parents=True); sd.mkdir()
    m = book / "pg10.rdf"; m.write_bytes(b"<a/>"); _old(m); _old(book)
    st = _state(root, sd)
    p = cursor.Progress(st, "fake", members=True)
    p.started_ns = time.time_ns() + 10**12
    p.stage(book, members=["pg10.rdf"], complete_at=0); p.flush()
    s = m.stat()
    m.write_bytes(b"<b/>"); os.utime(m, ns=(s.st_atime_ns, s.st_mtime_ns))
    assert cursor.Progress(_state(root, sd), "fake", members=True).unchanged(book) is False

