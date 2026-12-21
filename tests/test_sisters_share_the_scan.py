"""THE DISCOVERY SCAN, ONCE PER ORIGIN FOLDER (W1 of
docs/notes/sisters-share-the-work.md; app/engines/scan_share.py).

A sister takes her sister's hash for a unit of the same physical folder only
under the rule discovery applies to its own stored hash (`discovery._looks`
false: the same SETTLED stamp — git's racily-clean rule —, the same unit, no
word from the cursor). A racy unit is hashed again; a unit rewritten at the
same size within its second is never taken; another folder shares nothing."""
from __future__ import annotations

import hashlib
import os
import shutil
import threading
from pathlib import Path

import pytest

from app.engines import collections as collections_mod, discovery, parallel, scan_share
from app.plugins.base import DocRef, RawDoc
from app.store import db

KEYS = ("seen", "added", "changed", "missing", "container_errors", "relocated", "resigned", "retired",
        "superseded", "withdrawn", "hashes_taken")
T0 = 1_800_000_000          # the stamp the rows were recorded at, settled long ago
NOW = T0 + 10_000           # the scans' clock


class _Plugin:
    """The bytes on disk at the ref's locator; every fetch counted."""
    source_id = "t"

    def __init__(self):
        self.fetched: list[str] = []

    def fetch(self, ref: DocRef) -> RawDoc:
        self.fetched.append(ref.locator)
        with open(ref.locator, "rb") as f:
            return RawDoc(ref=ref, raw_hash=hashlib.sha256(f.read()).hexdigest())


def _h(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _collection(tmp_path, name, root):
    # held as a node holds her: `<root>/collections/<name>/state/manifest.sqlite`
    # (the folder's turn lies in `<root>/collections/.locks`, scan_share.lock_file)
    state = tmp_path / "collections" / name / "state"
    state.mkdir(parents=True, exist_ok=True)
    return collections_mod.Collection(
        name=name, plugin="deposit", profile=None, embed_mode_default=None, corpus_dir=root,
        manifest_path=state / "manifest.sqlite", fts_dir=tmp_path / name / "fts",
        lance_dir=tmp_path / name / "lancedb")


@pytest.fixture
def sisters(tmp_path, isolated_config, monkeypatch):
    """Two sisters whose `origin` links to one folder (recreate.share_origin's
    form), each with her manifest; the files recorded at T0 with their hash."""
    real = tmp_path / "store"
    real.mkdir()
    made = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "origin").symlink_to(real, target_is_directory=True)
        made.append(_collection(tmp_path, name, tmp_path / name / "origin"))
    monkeypatch.setattr(scan_share, "_held", lambda: list(made))
    scan_share.invalidate()
    for n in ("1", "2", "3"):
        _write(real / n, b"old " + n.encode(), T0)
    cons = {}
    for c in made:
        con = cons[c.name] = db.connect(c)
        for n in ("1", "2", "3"):
            con.execute("INSERT INTO documents(uid,source,native_id,path,mtime,size,txt_hash,rdf_done,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,1,0)",
                        (f"t:{n}", "t", n, str(c.corpus_dir / n), T0, 5, _h(b"old " + n.encode())))
        con.commit()
    hashed: list[str] = []
    real_hash_one = discovery.hash_one

    def counted(plugin, task):
        hashed.append(task["uid"])
        return real_hash_one(plugin, task)
    monkeypatch.setattr(discovery, "hash_one", counted)
    yield made, cons, real, hashed
    for con in cons.values():
        con.close()
    scan_share.invalidate()


def _write(path, data: bytes, mtime: int) -> None:
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))


def _refs(c, names=("1", "2", "3")) -> list[DocRef]:
    out = []
    for n in names:
        st = (c.corpus_dir / n).stat()
        out.append(DocRef(source_id="t", native_id=n, locator=str(c.corpus_dir / n),
                          mtime=int(st.st_mtime), size=st.st_size))
    return out


def _scan(con, c, plugin, monkeypatch, now: int = NOW) -> dict:
    monkeypatch.setattr(discovery.time, "time", lambda: now + 0.5)
    monkeypatch.setattr(parallel, "compute",
                        lambda kind, coll, tasks, **kw: [(True, discovery.hash_one(plugin, t)) for t in tasks])
    counts = {k: 0 for k in KEYS}
    assert discovery._apply_batch(con, plugin, _refs(c), counts, None, wait=True,
                                  withdraw=None, collection=c)
    return counts


def _row(con, n):
    return con.execute("SELECT path, mtime, size, txt_hash, rdf_done FROM documents WHERE uid=?",
                       (f"t:{n}",)).fetchone()


def test_a_sister_reads_no_bytes_her_sister_hashed(sisters, monkeypatch):
    (a, b), cons, real, hashed = sisters
    for n in ("1", "2", "3"):
        _write(real / n, b"new " + n.encode(), T0 + 100)          # changed, settled
    pa, pb = _Plugin(), _Plugin()
    first = _scan(cons["a"], a, pa, monkeypatch)
    assert first["changed"] == 3 and len(pa.fetched) == 3 and sorted(hashed) == ["t:1", "t:2", "t:3"]
    hashed.clear()
    second = _scan(cons["b"], b, pb, monkeypatch)
    assert hashed == [] and pb.fetched == [], "her sister's hashes were taken, no byte read again"
    assert second["changed"] == 3 and second["hashes_taken"] == 3
    for n in ("1", "2", "3"):
        rb = _row(cons["b"], n)
        assert rb["txt_hash"] == _h(b"new " + n.encode()) == _row(cons["a"], n)["txt_hash"]
        assert rb["mtime"] == T0 + 100 and rb["rdf_done"] == 0
        assert rb["path"] == str(b.corpus_dir / n)                # her own locator, not her sister's


def test_the_same_bytes_taken_keep_her_stages(sisters, monkeypatch):
    (a, b), cons, real, hashed = sisters
    for n in ("1", "2", "3"):
        os.utime(real / n, (T0 + 100, T0 + 100))                 # touched, the same bytes
    _scan(cons["a"], a, _Plugin(), monkeypatch)
    hashed.clear()
    pb = _Plugin()
    second = _scan(cons["b"], b, pb, monkeypatch)
    assert hashed == [] and pb.fetched == [] and second["changed"] == 0
    assert all(_row(cons["b"], n)["rdf_done"] == 1 for n in ("1", "2", "3"))


def test_a_racy_unit_is_hashed_again(sisters, monkeypatch):
    (a, b), cons, real, hashed = sisters
    _write(real / "1", b"new 1", NOW)                              # within the racy window
    _scan(cons["a"], a, _Plugin(), monkeypatch)
    assert _row(cons["a"], "1")["mtime"] is None                  # her sister recorded no stamp
    hashed.clear()
    pb = _Plugin()
    _scan(cons["b"], b, pb, monkeypatch)
    assert hashed == ["t:1"] and pb.fetched == [str(b.corpus_dir / "1")]


def test_a_unit_rewritten_in_its_second_at_its_size_is_never_taken(sisters, monkeypatch):
    """Her sister hashed "new 1" while its second was not over; it is then
    rewritten, same size, same mtime. Racy or settled by the time she scans,
    she never takes her sister's hash: she reads the bytes."""
    (a, b), cons, real, hashed = sisters
    m = NOW - 1
    _write(real / "1", b"new 1", m)
    _scan(cons["a"], a, _Plugin(), monkeypatch)
    _write(real / "1", b"NEW 1", m)
    for later in (NOW, NOW + 60):                                   # still racy, then settled
        hashed.clear()
        pb = _Plugin()
        _scan(cons["b"], b, pb, monkeypatch, now=later)
        assert hashed == ["t:1"] and pb.fetched == [str(b.corpus_dir / "1")]
        assert _row(cons["b"], "1")["txt_hash"] == _h(b"NEW 1") != _row(cons["a"], "1")["txt_hash"]


def test_the_cursors_word_is_never_answered_by_a_sisters_hash(sisters, monkeypatch):
    (a, b), cons, real, hashed = sisters
    _write(real / "1", b"new 1", T0 + 100)
    _scan(cons["a"], a, _Plugin(), monkeypatch)
    hashed.clear()
    from dataclasses import replace
    monkeypatch.setattr(discovery.time, "time", lambda: NOW + 0.5)
    need = [("t:1", replace(_refs(b, ("1",))[0], look=True), _row(cons["b"], "1"))]
    assert scan_share.taken(b, need, NOW, looks=lambda ref, row: discovery._looks(None, ref, row)) == {}


def test_another_physical_folder_shares_nothing(tmp_path, isolated_config, monkeypatch):
    a_root, b_root = tmp_path / "a_origin", tmp_path / "b_origin"
    a_root.mkdir()
    _write(a_root / "1", b"new 1", T0 + 100)
    shutil.copytree(a_root, b_root)
    os.utime(b_root / "1", (T0 + 100, T0 + 100))                   # same name, stamp and bytes
    a, b = _collection(tmp_path, "a", a_root), _collection(tmp_path, "b", b_root)
    monkeypatch.setattr(scan_share, "_held", lambda: [a, b])
    scan_share.invalidate()
    hashed: list[str] = []
    real_hash_one = discovery.hash_one
    monkeypatch.setattr(discovery, "hash_one", lambda p, t: (hashed.append(t["uid"]), real_hash_one(p, t))[1])
    cons = {c.name: db.connect(c) for c in (a, b)}
    try:
        for c in (a, b):
            cons[c.name].execute("INSERT INTO documents(uid,source,native_id,path,mtime,size,txt_hash,"
                                 "updated_at) VALUES('t:1','t','1',?,?,5,'x',0)", (str(c.corpus_dir / "1"), T0))
            cons[c.name].commit()
        for c in (a, b):
            monkeypatch.setattr(discovery.time, "time", lambda: NOW + 0.5)
            monkeypatch.setattr(parallel, "compute", lambda kind, coll, tasks, **kw:
                                [(True, discovery.hash_one(_Plugin(), t)) for t in tasks])
            counts = {k: 0 for k in KEYS}
            assert discovery._apply_batch(cons[c.name], _Plugin(), _refs(c, ("1",)), counts, None,
                                          wait=True, withdraw=None, collection=c)
        assert hashed == ["t:1", "t:1"]
        assert scan_share.share(b).sisters == ()
    finally:
        for con in cons.values():
            con.close()
        scan_share.invalidate()


def test_a_sisters_rows_are_read_by_their_key(sisters):
    (_a, b), cons, _real, _hashed = sisters
    plan = " ".join(r[3] for r in cons["b"].execute(
        "EXPLAIN QUERY PLAN SELECT uid," + ",".join(scan_share.COLS) + " FROM documents WHERE uid IN (?,?)",
        ("t:1", "t:2")))
    assert "SEARCH" in plan and "TEMP B-TREE" not in plan and "SCAN documents" not in plan


# ---- one scan of a folder at a time, across processes ------------------------

def test_a_scan_thread_waits_for_its_sisters_scan_of_the_same_folder(sisters, monkeypatch):
    (a, b), cons, _real, _hashed = sisters
    monkeypatch.setattr(scan_share, "TURN_POLL_S", 0.01)
    ran: list[str] = []
    monkeypatch.setattr(discovery, "_sync_collection",
                        lambda con, c, **kw: ran.append(c.name) or {"seen": 0})
    stop = threading.Event()
    said: list[dict] = []

    def scan_b() -> None:
        con = db.connect(b)                     # a manifest connection is its thread's
        try:
            with scan_share.waiting():          # the scan thread's, app/node/worker_scan.py
                said.append(discovery.sync_collection(con, b, stop=stop))
        finally:
            con.close()
    with scan_share.turn(a) as t:
        assert t.ours
        th = threading.Thread(target=scan_b)
        th.start()
        th.join(0.2)
        assert th.is_alive() and ran == [], "her scan waits while her sister's runs"
        stop.set()
        th.join(5)
    assert ran == [] and said[0]["interrupted"] is True              # stopped while waiting: nothing scanned
    stop.clear()
    with scan_share.waiting():
        discovery.sync_collection(cons["b"], b, stop=stop)            # her turn now: she scans
    assert ran == ["b"]


_HOLDER = """
import sys
from pathlib import Path
from app.store import derived
with derived.writing(Path(sys.argv[1]), "a's corpus scan"):
    print("held", flush=True)
    sys.stdin.read()
"""


def test_the_turn_is_held_across_processes_and_the_main_loop_defers(sisters, monkeypatch):
    """Another process (an operator pass) holds the folder's scan: a caller
    that may not wait — a round of the main loop, a request — scans nothing
    and defers, as from a locked manifest; the scan thread waits, then runs."""
    import subprocess
    import sys
    (a, b), cons, _real, _hashed = sisters
    monkeypatch.setattr(scan_share, "TURN_POLL_S", 0.01)
    ran: list[str] = []
    monkeypatch.setattr(discovery, "_sync_collection",
                        lambda con, c, **kw: ran.append(c.name) or {"seen": 0})
    lock = scan_share.lock_file(a)
    assert lock == scan_share.lock_file(b), "one lock per physical folder, whichever root names it"
    env = {**os.environ, "PYTHONPATH": str(Path(discovery.__file__).parents[2])}
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER, str(lock)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, env=env, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        stats = discovery.sync_collection(cons["b"], b)              # the main loop: not waited for
        assert ran == [] and stats["interrupted"] is True and "a's corpus scan" in stats["busy"]
        assert "error" not in stats
        assert not cons["b"].execute("SELECT 1 FROM events WHERE level='error' LIMIT 1").fetchone()
        done: list[dict] = []

        def scan_b() -> None:
            con = db.connect(b)
            try:
                with scan_share.waiting():
                    done.append(discovery.sync_collection(con, b))
            finally:
                con.close()
        th = threading.Thread(target=scan_b)
        th.start()
        th.join(0.3)
        assert th.is_alive() and ran == []
    finally:
        holder.stdin.close()
        holder.wait(10)
    th.join(10)
    assert ran == ["b"] and done == [{"seen": 0}]


def test_a_round_of_the_main_loop_owes_the_scan_it_deferred(sisters, monkeypatch):
    from app.node import worker_acquire, worker_shared
    (a, b), cons, _real, _hashed = sisters
    monkeypatch.setattr(worker_shared, "_license_allows", lambda *a, **k: True)
    ran: list[str] = []
    monkeypatch.setattr(discovery, "_sync_collection",
                        lambda con, c, **kw: ran.append(c.name) or {"seen": 0})
    with worker_shared._scan_owed_lock:
        worker_acquire._scan_owed.discard("b")
    with scan_share.turn(a) as t:
        assert t.ours
        worker_acquire._scan_only(cons["b"], b, "interval")          # inline, on the main loop
    assert ran == []
    with worker_shared._scan_owed_lock:
        assert "b" in worker_acquire._scan_owed
        assert "deferred" in worker_acquire._scan_owed_why.get("b", "")
        worker_acquire._scan_owed.discard("b")
        worker_acquire._scan_owed_why.pop("b", None)


def test_a_scan_of_another_folder_does_not_wait(tmp_path, isolated_config, monkeypatch):
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    x, y = _collection(tmp_path, "x", tmp_path / "x"), _collection(tmp_path, "y", tmp_path / "y")
    with scan_share.turn(x) as tx:
        with scan_share.turn(y, threading.Event(), wait=False) as ty:
            assert tx.ours and ty.ours


# ---- the held unit's hash, once ------------------------------------------------

class _MovesAlone(_Plugin):
    """A plugin whose next run moves a unit's locator and nothing else
    (wikipedia's, wikidata's): a unit is one file, its locator."""
    ORIGIN_MOVES_ALONE = True

    def unit_files(self, locator):
        return [locator]


@pytest.fixture
def moved_run(sisters):
    """Both sisters hold every unit at the OLD run's file with no hash (a
    first scan's rows); the new run lands beside it."""
    made, cons, real, hashed = sisters
    for c in made:
        cons[c.name].execute("UPDATE documents SET txt_hash=NULL, path=? || '/old-' || native_id",
                             (str(c.corpus_dir),))
        cons[c.name].commit()
    for n in ("1", "2", "3"):
        os.rename(real / n, real / f"old-{n}")
        _write(real / n, b"old " + n.encode(), T0 + 100)             # the next run: the same bytes
    return made, cons, real, hashed


def test_the_old_unit_is_hashed_once_among_sisters(moved_run, monkeypatch):
    (a, b), cons, real, _hashed = moved_run
    pa, pb = _MovesAlone(), _MovesAlone()
    first = _scan(cons["a"], a, pa, monkeypatch)
    assert sorted(pa.fetched) == sorted([str(a.corpus_dir / n) for n in ("1", "2", "3")]
                                        + [str(a.corpus_dir / f"old-{n}") for n in ("1", "2", "3")])
    assert first["changed"] == 0 and first["relocated"] == 3
    second = _scan(cons["b"], b, pb, monkeypatch)
    assert pb.fetched == [], "the new unit from her sister's row, the old one from the ledger"
    assert second["changed"] == 0 and second["relocated"] == 3 and second["hashes_taken"] == 3
    assert all(_row(cons["b"], n)["rdf_done"] == 1 for n in ("1", "2", "3"))


def test_a_changed_page_of_the_moved_run_is_found_by_the_sister_too(moved_run, monkeypatch):
    (a, b), cons, real, _hashed = moved_run
    _write(real / "2", b"NEW 2", T0 + 100)
    assert _scan(cons["a"], a, _MovesAlone(), monkeypatch)["changed"] == 1
    pb = _MovesAlone()
    assert _scan(cons["b"], b, pb, monkeypatch)["changed"] == 1 and pb.fetched == []
    assert _row(cons["b"], "2")["rdf_done"] == 0 and _row(cons["b"], "1")["rdf_done"] == 1


def test_an_old_unit_rewritten_in_its_second_at_its_size_is_never_taken(moved_run, monkeypatch):
    """Her sister hashed the old unit while its second was not over; it is
    then rewritten, same size, same mtime. She hashes it herself, racy or
    settled by then."""
    (a, b), cons, real, _hashed = moved_run
    m = NOW - 1
    _write(real / "old-1", b"old 1", m)
    _scan(cons["a"], a, _MovesAlone(), monkeypatch)
    _write(real / "old-1", b"OLD 1", m)                               # the bytes the row was parsed from differ
    for later in (NOW, NOW + 60):
        pb = _MovesAlone()
        _scan(cons["b"], b, pb, monkeypatch, now=later)
        assert str(b.corpus_dir / "old-1") in pb.fetched
        assert _row(cons["b"], "1")["rdf_done"] == 0, "the old unit's own bytes decide: changed"
        cons["b"].execute("UPDATE documents SET txt_hash=NULL, rdf_done=1, mtime=?, path=? WHERE uid='t:1'",
                          (T0, str(b.corpus_dir / "old-1")))
        cons["b"].commit()


def test_an_old_unit_whose_stat_moved_is_hashed_again(moved_run, monkeypatch):
    (a, b), cons, real, _hashed = moved_run
    _scan(cons["a"], a, _MovesAlone(), monkeypatch)
    _write(real / "old-1", b"OLD 1", T0 + 50)                        # settled, another stamp
    pb = _MovesAlone()
    _scan(cons["b"], b, pb, monkeypatch)
    assert pb.fetched == [str(b.corpus_dir / "old-1")]


def test_a_missing_or_unreadable_ledger_hashes(moved_run, monkeypatch):
    (a, b), cons, real, _hashed = moved_run
    _scan(cons["a"], a, _MovesAlone(), monkeypatch)
    ledger = Path(scan_share.held_context(b)["ledger"])
    assert ledger.is_file()
    for f in ledger.parent.iterdir():
        f.unlink()
    ledger.mkdir()                                                     # where the ledger was: not a database
    scan_share._ledgers.by = {}
    pb = _MovesAlone()
    stats = _scan(cons["b"], b, pb, monkeypatch)
    assert sorted(pb.fetched) == sorted(str(b.corpus_dir / f"old-{n}") for n in ("1", "2", "3"))
    assert stats["relocated"] == 3 and stats["changed"] == 0
