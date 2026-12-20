"""PubMed's update files through the worker's own path — discovery (the
supersede rule, DeleteCitation's withdraw, the pack built in the calling
process), the rdf and fts stages — over a baseline and many update files,
with PMIDs revised again and again across files: the Python heap stays
FLAT, whatever the number of files (tracemalloc, the standard tool).

Written for the worker's OOM kills of 2026-11-08 (docs/notes/STATUS.md):
on fixtures this path holds nothing per file or per PMID beyond the
process's one byte-budgeted read cache, which is pinned small here so that
it is full from the first file. What grows on fixtures is the vector
store's caches, native memory tracemalloc cannot see
(tests/test_lance_session.py).
"""
from __future__ import annotations

import gc
import random
import sqlite3
import sys
import tracemalloc
import weakref

import pytest

from app.engines import backend, discovery
from app.store import db
from app.node import worker
from app.node import worker_embed
from tests.test_pubmed_updatefiles import _article, _collection, _container, _delete

#: records a file: 960 since 2026-12-12, so that a per-RECORD leak stands
#: clear of what the path holds per FILE (below)
PER_FILE = 960
FILES = 12
#: the first measured files take what the process builds once (a resolver's
#: index for a new stamp, the free lists' fill); the slope is read after them
WARM = 3
#: a leak of 16 bytes a record is 15 KiB a file at PER_FILE. What the path
#: holds per FILE (the scan cursor's entry, the pack's memo and lock) does not
#: grow with the records in it: 4.1-6.1 KiB a file at 960 records and
#: 4.2-5.6 at 480, the same (`_slope` over 9 runs, 3 of them after other test
#: files in the same process, 2026-12-12). The bound sits between the two:
#: 4 KiB over the highest reading, 10 under a 16-byte leak's.
#: Since 2026-12-20 the slope is read less `_cursor_refs` (below), which was
#: most of those readings and of their spread: 2.1, 2.6 and 3.1 KiB a file
#: over three runs alone, 2.6 after twenty other test files in the process
#: (830 tests). The bound stays: now three times the reading, and 7 KiB
#: under a 16-byte leak's
SLOPE_MAX = 10 << 10
#: sqlite3 drops its dead cursor references at about every 200th cursor of
#: a connection (CPython, Modules/_sqlite/connection.c); a reference is 80
#: bytes with its header on a 64-bit build, the list's slot 8, and a list
#: over-allocates by an eighth: what one connection may hold of them
CURSOR_REFS_MAX = 200 * (80 + 8) * 9 // 8 + 512


def _cursor_refs() -> tuple[int, int]:
    """(bytes, connections): what sqlite3 holds of its own cursors.

    THE NOISE OF THIS TEST, FOUND 2026-12-20. A `sqlite3.Connection` keeps a
    weak reference to every cursor it makes — `con.execute` makes one — in a
    list it clears of the dead ones at every 200th cursor. Between two
    clearings the list holds up to 200 dead references: 16 KiB a
    connection, and where in that saw a snapshot falls is the number of
    statements run so far, modulo 200. The path here runs some thousands a
    file on three connections, so the heap read after a file moved by 8 to
    13 KiB up or down with nothing kept ([-135, 11096, 13020, 8993, 8657,
    -8268, 10928, 8350, 8721, -10366, -9497] over eleven files; the drops
    are the clearings: 6,240 bytes at each of two `con.execute` lines, 78
    references of 80 bytes; 16,448 on the reference store's connection, its
    200th statement). Less these the same run reads [.., 2913, 2705, 2820,
    5040, 2270, 2641, 1682, 2295].

    That saw is what the estimators of 2026-11-12, 11-25 and 12-12 were
    each tuned around ("the heap steps in a period of two files"), and what
    stopped a deploy on 2026-12-20 (München's gate): a run of 344 test files
    where no clearing fell in six files, and the one-time build after them —
    10,267 bytes a file against a bound of 10,240. It is the standard
    library's, bounded by its own constant, and no part of what this path
    keeps — a cursor someone HOLDS stays in the reading, with its row and
    its statement.

    Read from the objects: the lists a connection refers to (`gc`), their
    weak references and the lists' own size. The saw's phase cannot be set
    from here (the count is the connection's), so it is taken out."""
    total = connections = 0
    for o in gc.get_objects():
        if isinstance(o, sqlite3.Connection):
            connections += 1
            total += _refs_of(o)
    return total, connections


def _refs_of(connection: sqlite3.Connection) -> int:
    """One connection's part of `_cursor_refs`: its lists of weak references
    (to its cursors, to its blobs), the references and the lists themselves."""
    return sum(sys.getsizeof(held) + sum(sys.getsizeof(r) for r in held)
               for held in gc.get_referents(connection)
               if type(held) is list and all(type(r) is weakref.ReferenceType for r in held))


def _slope(after: list[int]) -> float:
    """The heap's growth a file: the MEDIAN of the two-file differences,
    halved (the Theil-Sen idea on points two apart).

    Not of consecutive steps (the test from 2026-11-25 to 2026-12-12): the
    heap steps in a period of two files, about +13 KiB then -4 KiB at 480
    records ([-2416, 12760, -4316, 13634, -3950, 12178, -5077, -4795]), and
    the median of eight such steps is whichever sign holds five of them:
    -3 KiB on four runs, +7.2 KiB on the one that failed (Tensor, among 17
    files; bound 6 KiB). Two files apart the period cancels.

    Not least squares or the median of every pair: the one-time build of
    2026-11-25 (+7.7 MiB in one step, flat before and after) sits in half
    of all pairs and in two of the seven two-file differences only."""
    from statistics import median
    return median((b - a) / 2 for a, b in zip(after, after[2:]))


def _held_by_the_path(snapshot) -> int:
    """Bytes the traced heap holds, less this test's own bookkeeping (its
    PMID lists) and tracemalloc's."""
    return sum(st.size for st in snapshot.filter_traces([
        tracemalloc.Filter(False, __file__), tracemalloc.Filter(False, tracemalloc.__file__)]
    ).statistics("filename"))


#: a step of the heap this large between two files is no per-record leak's
#: (a record's XML kept is 1.2 MiB a file, on EVERY file): the process built
#: something once
ONE_TIME_BUILD = 4 << 20


def _largest_holders(snapshot, n: int = 5) -> str:
    """The lines that allocated most of what the traced heap holds now."""
    stats = snapshot.filter_traces([
        tracemalloc.Filter(False, __file__), tracemalloc.Filter(False, tracemalloc.__file__)]
    ).statistics("lineno")[:n]
    return "; ".join(f"{st.size:,} bytes from {st.traceback[0].filename}:{st.traceback[0].lineno}"
                     for st in stats)


def _one_time_build(after: list[int], snapshot) -> str | None:
    """The last file's step of the heap, where it is one no per-record leak
    makes, with the lines that hold most after it; None for an ordinary step."""
    if len(after) < 2 or after[-1] - after[-2] <= ONE_TIME_BUILD:
        return None
    return (f"{after[-1] - after[-2]:,} bytes at update file {len(after)} of {FILES}: "
            + _largest_holders(snapshot))


def _drain(con, c) -> int:
    steps = 0
    while True:
        stage, row = worker_embed._next_book(con, db.get_scope(con), embed_allowed=False, collection=c)
        if stage not in ("rdf", "fts"):
            return steps
        worker._execute_step(con, c, stage, row)
        steps += 1


@pytest.fixture
def small_read_cache(monkeypatch):
    monkeypatch.setattr(backend.READ_CACHE, "budget", 256 << 10)
    backend.READ_CACHE.clear()
    yield
    backend.READ_CACHE.clear()


# HERMETIC: pytest's warning capture keeps every warning a test emits until
# it ends, and tantivy deprecates `delete_documents` once per document (fts
# and catalog: 4,608 warnings here) — ~220 KB a file of the test's own,
# linear, which a run without `-W ignore` measured as the path's growth
# (2026-11-08). A process without the capture keeps none: the default filter
# shows a DeprecationWarning once per place, its registry keyed on the place.
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_the_heap_stays_flat_over_many_update_files(tmp_path, isolated_config, small_read_cache,
                                                     monkeypatch, capsys):
    from app.engines import unindexable
    withdrawn = [0]                     # counted, not kept: the test holds no uid
    monkeypatch.setattr(unindexable, "withdraw_many",
                        lambda con_, coll, uids: withdrawn.__setitem__(0, withdrawn[0] + len(uids)))
    rng = random.Random(11)
    c = _collection(tmp_path)
    nxt, held = 30_000_001, []
    for n in (1, 2):                                   # the baseline
        kids = []
        for _ in range(PER_FILE):
            kids.append(_article(nxt, f"Baseline citation {nxt}."))
            held.append(nxt)
            nxt += 1
        _container(c.corpus_dir / f"pubmed26n{n:04d}.xml.gz", *kids)
    con = db.connect(c)
    try:
        discovery.sync_collection(con, c)
        _drain(con, c)
        gc.collect()
        tracemalloc.start(1)
        after: list[int] = []
        net: list[int] = []             # `after` less what sqlite3 holds of its cursors
        built: list[str] = []           # a one-time build, with the lines that hold most after it
        peaks: list[int] = []
        for k in range(3, 3 + FILES):
            revised = rng.sample(held, PER_FILE // 2)  # PMIDs revised again, file after file
            kept = set(revised)
            gone = rng.sample([p for p in held if p not in kept], PER_FILE // 20)
            kids = [_article(p, f"Citation {p}, revision {k}.", f"Corrected in file {k}.") for p in revised]
            for _ in range(PER_FILE // 2 - PER_FILE // 20):
                kids.append(_article(nxt, f"New citation {nxt}."))
                held.append(nxt)
                nxt += 1
            kids.append(_delete(*gone))
            held = [p for p in held if p not in set(gone)]
            _container(c.corpus_dir / "updatefiles" / f"pubmed26n{k:04d}.xml.gz", *kids)
            tracemalloc.reset_peak()
            stats = discovery.sync_collection(con, c)
            assert (stats["added"], stats["changed"]) == (PER_FILE // 2 - PER_FILE // 20, PER_FILE // 2)
            assert _drain(con, c) > 0
            gc.collect()
            peaks.append(tracemalloc.get_traced_memory()[1])
            snapshot = tracemalloc.take_snapshot()
            after.append(_held_by_the_path(snapshot))
            step = _one_time_build(after, snapshot)
            if step:
                built.append(step)
            del snapshot
            refs, connections = _cursor_refs()
            assert refs <= connections * CURSOR_REFS_MAX, \
                f"sqlite3 holds {refs:,} bytes of cursor references on {connections} connections"
            net.append(after[-1] - refs)
        tracemalloc.stop()
        # THE ONE-TIME BUILD NAMES ITSELF (2026-12-20). Seen twice in a long
        # test process (2026-11-25, 2026-12-20: 7.6 to 7.7 MiB in one step
        # near the tenth file), never alone, never reproduced on demand, and
        # so never named: the estimators below stand it, which is why a run
        # that meets it passes and says nothing. Said past pytest's capture
        # (`capsys.disabled`, its own way), so that a gate's log has the line
        # of a test that passed.
        for line in built:
            with capsys.disabled():
                print(f"\n{__file__}: A ONE-TIME BUILD of {line}", flush=True)
        # twice each: before the tombstone commits and after it (discovery.py, defect 7)
        assert withdrawn[0] == 2 * FILES * (PER_FILE // 20), "every DeleteCitation withdrawn"
        pending = con.execute("SELECT COUNT(*) FROM documents WHERE error IS NULL AND "
                              "(rdf_done=0 OR fts_done=0)").fetchone()[0]
        assert pending == 0, "every revision and new citation indexed"
    finally:
        con.close()
    # FLAT: the heap's TREND over the files after the warm-up (how it is
    # read: below), held under what a per-RECORD
    # leak would add — 16 bytes kept a record is 7.5 KiB a file, a record's
    # XML kept ~1.2 MiB. A spot difference (last − second, the test until
    # 2026-11-12) read Python's free lists and one-time builds as growth:
    # ±15 KiB file to file, more than the bound, with nothing kept per record.
    #
    # A ROBUST TREND (`_slope`), since 2026-11-25. In a process that had run
    # other test files first, the heap read [.., 623891, 627090, 8318764,
    # 8320723, 8304253]: ONE step of 7.7 MiB at the tenth file, flat before
    # and after — something built once by the process at that moment (seen by
    # the engine session among 17 files, reproduced among the 25 that read the
    # scheduling notes; alone the test passed). Least squares turned that
    # single step into "1,154,845 bytes a file". A per-record leak moves EVERY
    # file — 16 bytes a record is +15 KiB on each — and `_slope` reads exactly
    # that, whatever one step holds.
    slope = _slope(net[WARM:])
    assert slope < SLOPE_MAX, \
        f"the path's heap grows {slope:,.0f} bytes a file ({PER_FILE} records each): {net} " \
        f"(with sqlite3's cursor references: {after})"
    # THE PER-FILE WORKING MEMORY — a file's peak over what was held before
    # it — and its SECOND highest, since 2026-11-25: the same one-time build
    # sits in the peak of the file it falls in ([.., 2482303, 10189761,
    # 10192099, 10152147]: the tenth file and, through the heap it left, every
    # peak after it). Over the baseline, only that one file carries it; the
    # second highest is as sharp as the highest for a working set that GROWS
    # (its two largest are its last two) and blind to one file's build.
    work = [peak - after[i - 1] for i, peak in enumerate(peaks) if i]
    assert sorted(work[WARM - 1:])[-2] < 1.25 * max(work[:WARM - 1]), \
        f"the per-file working memory grows: {work} (peaks {peaks}, held {after})"


def _traced_here() -> int:
    """Bytes traced that this file allocated: the cursors' references are
    made at its `con.execute` — whatever other threads of a long test
    process do meanwhile is not in it."""
    return sum(st.size for st in tracemalloc.take_snapshot().filter_traces(
        [tracemalloc.Filter(True, __file__)]).statistics("filename"))


def test_sqlite3_holds_up_to_200_dead_cursor_references_and_the_reading_takes_them_out():
    """The saw itself, on one connection: the references add up statement
    after statement, fall at about the 200th, and never pass what
    `CURSOR_REFS_MAX` allows a connection. The traced heap moves with them;
    less them it does not."""
    con = sqlite3.connect(":memory:")
    try:
        gc.collect()
        base, scanned = _refs_of(con), _cursor_refs()[0]
        tracemalloc.start(1)
        peak = prev = 0
        falls: list[int] = []
        high = low = None               # (traced here, references) near the top of the saw, and after its fall
        for i in range(1, 451):
            con.execute("SELECT 1").fetchone()
            refs = _refs_of(con) - base
            if high is None and refs >= 190 * 80:
                high = (_traced_here(), refs)
            if refs < prev - 100 * 80:
                falls.append(i)
                if low is None:
                    low = (_traced_here(), refs)
            peak, prev = max(peak, refs), refs
        tracemalloc.stop()
        assert _cursor_refs()[0] - scanned == _refs_of(con) - base, "the scan of every connection reads this one"
    finally:
        con.close()
    assert peak > 190 * 80, "sqlite3 keeps a reference a cursor"
    assert peak <= CURSOR_REFS_MAX, "and no more than its 200"
    # CPython counts `created_cursors++ < 200`: the clearing falls with the 201st
    assert len(falls) == 2 and falls[1] - falls[0] in (200, 201), f"cleared about every 200th cursor: {falls}"
    assert high is not None and low is not None
    assert high[0] - low[0] > 12_000, f"the traced heap fell with the clearing: {high} then {low}"
    assert abs((high[0] - high[1]) - (low[0] - low[1])) < 2048, \
        f"less the references it did not move: {high} then {low}"


def test_a_one_time_build_is_named_by_the_lines_that_hold_it():
    """What the test says on the terminal when a long process builds
    something once under it: the step, the file it fell in, and who holds
    the heap after it — here five MiB made inside `random`."""
    tracemalloc.start(1)
    try:
        block = random.Random(1).randbytes(5 << 20)
        snapshot = tracemalloc.take_snapshot()
    finally:
        tracemalloc.stop()
    assert len(block) == 5 << 20
    assert _one_time_build([1_157_776], snapshot) is None
    assert _one_time_build([1_206_766, 1_216_392], snapshot) is None, "an ordinary step"
    said = _one_time_build([1_206_766, 1_216_392, 8_855_388], snapshot)
    assert said is not None and said.startswith(f"7,638,996 bytes at update file 3 of {FILES}: ")
    first = said.split(": ", 1)[1].split("; ")[0]
    assert first.endswith(tuple(f"random.py:{n}" for n in range(1, 2000))) and "bytes from" in first, said
    assert int(first.split(" bytes")[0].replace(",", "")) >= 5 << 20, said


def _levels(steps: list[int]) -> list[int]:
    out = [0]
    for s in steps:
        out.append(out[-1] + s)
    return out


@pytest.mark.parametrize("steps", [
    # the run that failed the median of consecutive steps (480 records, 17 files in one process)
    [-14450, 24521, -11394, 10865, 7702, 22811, -22654, 6795],
    # the period of two, alone (480)
    [-2416, 12760, -4316, 13634, -3950, 12178, -5077, -4795],
    # 960 records, the process's one-time build in the fifth step
    [13689, 4985, 4515, 7593, 3895, 7693020, 4753, -14358],
])
def test_the_slope_reads_no_growth_where_the_path_holds_none(steps):
    assert _slope(_levels(steps)) < SLOPE_MAX


def test_the_slope_reads_a_16_byte_leak_a_record():
    clean = [6373, 4411, 5191, 5611, 3966, 2970, 5137, -14034]          # 960 records, measured
    leak = 16 * PER_FILE
    slope = _slope(_levels([s + leak for s in clean]))
    assert slope > SLOPE_MAX, slope
    assert slope - _slope(_levels(clean)) == leak
