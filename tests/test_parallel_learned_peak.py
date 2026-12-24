"""THE POOL LEARNS WHAT A PART NEEDS (2026-12-23, operator: B;
docs/notes/pool-learns-memory.md). A pool child measures each row's rise,
the VmHWM after the row less the RSS it was reset to before it. The parent
keeps the largest per (manifest path, kind) and, after LEARN_AFTER_PARTS
parts, reserves it a row, rounded up to a MiB, where nothing per byte is
declared."""
import pickle
from types import SimpleNamespace

import pytest

from app.engines import parallel
from app.store import config
from tests.test_parallel_large_lane import GB, _cgroup, _HeldPool, _rows, fake_compute  # noqa: F401

D = parallel.UNDECLARED_PART_PEAK_BYTES
MIB = 2 ** 20
N = parallel.LEARN_AFTER_PARTS


class _Nothing:
    pass


class _PerRow:
    PARSE_PEAK_PER_ROW = {"metadata": MIB}


class _PerByte:
    PARSE_PEAK_PER_BYTE = 4.0


def _coll(plugin=None, path="/data/collections/w/manifest.sqlite", name="w"):
    plugin = plugin or _Nothing()
    return SimpleNamespace(name=name, manifest_path=path, plugin_instance=lambda: plugin)


def _report(rise, *, life=0, mature=False, n=2):
    got = parallel.Measured([(True, f"e:{i}") for i in range(n)])
    got.rise_per_row, got.life_peak, got.mature = rise, life, mature
    return got


def _taught(coll, kind, rise, parts=N):
    for _ in range(parts):
        parallel.learn(coll, kind, _report(rise))


# ── the child's side ───────────────────────────────────────────────────────
def test_a_pool_child_measures_what_a_row_holds_and_answers_as_before(monkeypatch):
    kept = []

    def one(kind, collection, row):
        block = bytearray(64 * MIB)
        for i in range(0, len(block), 4096):
            block[i] = 1                   # resident, not only reserved
        kept.append(block)                 # what a row's result keeps
        return row["uid"]
    monkeypatch.setattr(parallel, "_one", one)
    monkeypatch.setattr(parallel, "_measures", True)
    got = parallel._compute("metadata", _coll(), _rows([1, 1]))
    assert isinstance(got, parallel.Measured) and list(got) == [(True, "e:0"), (True, "e:1")]
    assert 60 * MIB <= got.rise_per_row < 80 * MIB, "a row's 64 MiB, read as its rise"
    assert got.life_peak >= got.rise_per_row


def test_the_main_process_never_resets_its_peak(monkeypatch):
    monkeypatch.setattr(parallel, "_one", lambda kind, collection, row: row["uid"])
    monkeypatch.setattr(parallel, "_peak_reset", lambda: pytest.fail("the main process's VmHWM reset"))
    assert parallel._measures is False, "only `_child_init` sets it"
    got = parallel._compute("metadata", _coll(), _rows([1]))
    assert type(got) is list and got == [(True, "e:0")]


def test_where_the_peak_cannot_be_reset_nothing_is_measured_again(monkeypatch):
    monkeypatch.setattr(parallel, "_one", lambda kind, collection, row: row["uid"])
    monkeypatch.setattr(parallel, "_measures", True)
    monkeypatch.setattr(parallel, "_status_self", lambda: None)
    got = parallel._compute("metadata", _coll(), _rows([1, 1]))
    assert type(got) is list and parallel._measures is False


def test_the_report_crosses_the_process_boundary():
    got = pickle.loads(pickle.dumps(_report(651_264, life=90 * MIB, mature=True)))
    assert isinstance(got, parallel.Measured) and got == [(True, "e:0"), (True, "e:1")]
    assert (got.rise_per_row, got.life_peak, got.mature) == (651_264, 90 * MIB, True)


def _measures_here() -> bool:
    return parallel._measures


def test_a_pool_child_measures_and_the_process_that_started_it_does_not():
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                             initializer=parallel._child_init, initargs=({}, None)) as ex:
        assert ex.submit(_measures_here).result(timeout=120) is True
    assert parallel._measures is False


# ── what the parent keeps ──────────────────────────────────────────────────
def test_nothing_is_used_before_the_parts_are_enough_then_rounded_up_to_a_mib(capsys):
    c = _coll()
    _taught(c, "metadata", 651_264, parts=N - 1)
    assert parallel.learned_per_row(c, "metadata") == 0
    parallel.learn(c, "metadata", _report(10))
    assert parallel.learned_per_row(c, "metadata") == MIB, "wikipedia's hand-measured figure, learned"
    err = capsys.readouterr().err
    assert "w: a metadata part now reserves 1 MiB a row, learned from 8 parts" in err


def test_a_rise_of_nothing_still_reserves_a_mib():
    c = _coll()
    _taught(c, "metadata", 0)
    assert parallel.learned_per_row(c, "metadata") == MIB


def test_it_only_rises_and_is_said_again_when_it_doubles(capsys):
    c = _coll()
    _taught(c, "chunks", 3 * MIB)
    parallel.learn(c, "chunks", _report(MIB // 2))
    assert parallel.learned_per_row(c, "chunks") == 3 * MIB, "never lowered"
    parallel.learn(c, "chunks", _report(5 * MIB))
    assert parallel.learned_per_row(c, "chunks") == 5 * MIB
    parallel.learn(c, "chunks", _report(6 * MIB + 1))
    err = capsys.readouterr().err
    assert err.count("a chunks part now reserves") == 2 and "reserves 7 MiB a row" in err


def test_it_is_kept_by_the_manifest_s_path_and_the_kind_never_by_the_name():
    a, b = _coll(path="/data/a/manifest.sqlite"), _coll(path="/data/b/manifest.sqlite")
    _taught(a, "metadata", 2 * MIB)
    assert parallel.learned_per_row(b, "metadata") == 0, "the same name, another manifest"
    assert parallel.learned_per_row(a, "chunks") == 0, "another kind"


def test_a_mature_child_s_lifetime_peak_is_a_child_s_weight(monkeypatch):
    monkeypatch.setattr(parallel, "_child_weight", 0)
    parallel.learn(_coll(), "metadata", _report(MIB, life=900 * MIB, mature=False))
    assert parallel._child_weight == 0, "a young child is not weighed"
    parallel.learn(_coll(), "metadata", _report(MIB, life=900 * MIB, mature=True))
    assert parallel._child_weight == 900 * MIB


def test_answers_that_are_no_report_teach_nothing():
    c = _coll()
    for _ in range(2 * N):
        parallel.learn(c, "metadata", [(True, "e:0")])
    assert parallel.learned_per_row(c, "metadata") == 0


# ── where it is used ───────────────────────────────────────────────────────
def _reserved(monkeypatch, coll, kind, rows):
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    parallel.compute(kind, coll, rows)
    return set(pool.reserved_at_submit)


def test_an_undeclared_kind_reserves_the_learned_figure_in_place_of_the_guess(fake_compute, monkeypatch):
    c = _coll()
    assert _reserved(monkeypatch, c, "chunks", _rows([10, 10])) == {D}
    _taught(c, "chunks", 651_264)
    assert _reserved(monkeypatch, c, "chunks", _rows([10, 10])) == {2 * MIB + config.READ_CACHE_BYTES}


def test_a_declared_figure_is_raised_by_a_larger_learned_one_and_never_lowered(fake_compute, monkeypatch):
    low, high = _coll(_PerRow(), path="/l"), _coll(_PerRow(), path="/h")
    _taught(low, "metadata", 1000)
    _taught(high, "metadata", 3 * MIB)
    assert _reserved(monkeypatch, low, "metadata", _rows([10, 10])) == {2 * MIB + config.READ_CACHE_BYTES}
    assert _reserved(monkeypatch, high, "metadata", _rows([10, 10])) == {6 * MIB + config.READ_CACHE_BYTES}


def test_a_per_byte_plugin_keeps_its_own_figure(fake_compute, monkeypatch):
    c = _coll(_PerByte())
    before = _reserved(monkeypatch, c, "fts", _rows([MIB, MIB]))
    _taught(c, "fts", 500 * MIB)
    assert _reserved(monkeypatch, c, "fts", _rows([MIB, MIB])) == before == {8 * MIB}


def test_the_parts_answers_teach_the_pool_as_they_come_back(fake_compute, monkeypatch):
    """End to end through `compute`: the first parts reserve the guess, and
    what they reported is what the next batch reserves."""
    monkeypatch.setattr(parallel, "_compute", lambda kind, collection, part: _report(651_264, n=len(part)))
    c = _coll()
    first = _reserved(monkeypatch, c, "chunks", _rows([10] * (2 * N)))
    assert first and all(r % D == 0 for r in first), "the first batch reserves the guess"
    assert parallel.learned_per_row(c, "chunks") == MIB
    assert _reserved(monkeypatch, c, "chunks", _rows([10, 10])) == {2 * MIB + config.READ_CACHE_BYTES}


def test_eight_parts_fit_where_two_guessed_ones_did(fake_compute, monkeypatch):
    c = _coll()
    _taught(c, "chunks", 651_264)
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: 16 * GB)
    _cgroup(monkeypatch, used=int(0.85 * 24 * GB) - (2 * D + D // 2))     # room for two guessed parts
    rows = _rows([10] * 16)
    assert parallel.compute("chunks", c, rows) == [(True, r["uid"]) for r in rows]
    part = 2 * MIB + config.READ_CACHE_BYTES
    assert max(pool.reserved_at_submit) == 8 * part


# ── §3a: a part's own rise, not rows × the largest row (2026-12-24) ────────
def _part_report(rise, part_rise, n):
    got = _report(rise, n=n)
    got.part_rise = part_rise
    return got


def test_a_pool_child_reports_the_part_s_own_rise(monkeypatch):
    """Two rows that each allocate and free 64 MiB: each row rises 64 MiB,
    the part rises 64 MiB too, not 128."""
    def one(kind, collection, row):
        block = bytearray(64 * MIB)
        for i in range(0, len(block), 4096):
            block[i] = 1
        del block
        return row["uid"]
    monkeypatch.setattr(parallel, "_one", one)
    monkeypatch.setattr(parallel, "_measures", True)
    got = parallel._compute("fts", _coll(), _rows([1, 1, 1, 1]))
    assert 60 * MIB <= got.rise_per_row < 80 * MIB
    assert 60 * MIB <= got.part_rise < 80 * MIB, "the part's peak, not the rows' sum"


def test_one_heavy_row_is_not_multiplied_by_the_part_s_rows(fake_compute, monkeypatch):
    """The node, 2026-12-24 04:25Z: wikipedia's fts learned 1,450,119,168 bytes
    for one row, and every part of 22 rows reserved 22 x 1383 MiB, ~30 GB,
    that never fitted: fts deferred for an hour."""
    c = _coll()
    heavy = 1_450_119_168
    for _ in range(N):
        parallel.learn(c, "fts", _part_report(heavy, heavy + 22 * MIB, 22))
    need = parallel.learned_part_peak(c, "fts", _rows([10] * 22))
    assert need < 2 * GB, need
    assert need >= heavy, "the heavy row still has its room"
    # the pool cuts the rows into parts: each reserves its own estimate, and
    # one part's is the heavy row's room (the set holds the running totals)
    reserved = _reserved(monkeypatch, c, "fts", _rows([10] * 22))
    assert parallel.learned_row_peak(c, "fts") + config.READ_CACHE_BYTES <= min(reserved) < 2 * GB


def test_rows_that_accumulate_are_reserved_per_further_row(fake_compute):
    c = _coll()
    for _ in range(N):
        parallel.learn(c, "fts", _part_report(4 * MIB, 40 * MIB, 10))   # 4 MiB each further row keeps
    assert parallel.learned_per_row(c, "fts") == 4 * MIB
    assert parallel.learned_part_peak(c, "fts", _rows([10] * 20)) == 80 * MIB + config.READ_CACHE_BYTES


def test_one_heavy_row_in_a_small_part_is_not_charged_to_every_row_of_a_large_one(fake_compute):
    """The node, 2026-12-24 14:55 CET, on f951865: wikipedia's fts learned
    139 MiB a row (a part's rise over its rows, one 1.38 GB row in a part
    of ten), and a part of 360 rows was estimated at 49.9 GB: it never
    fitted, fts stood in ONE step for 30 min, deferred every 120 s."""
    c = _coll()
    heavy, small = 1_384 * MIB, 2 * MIB
    for _ in range(N):
        parallel.learn(c, "fts", _part_report(heavy, heavy + 9 * small, 10))
    need = parallel.learned_part_peak(c, "fts", _rows([10] * 360))
    assert need == heavy + 359 * small + config.READ_CACHE_BYTES, need
    assert need < 3 * GB


def test_every_part_reported_fits_its_own_estimate():
    """R = P + (n − 1) a for each report, P and a at most the largest
    learned: the estimate is never below a part already seen."""
    import random
    rnd = random.Random(2412)
    c = _coll()
    seen = []
    for _ in range(200):
        n = rnd.randint(1, 400)
        row = rnd.randint(0, 2 * 1024) * MIB
        part = row + rnd.randint(0, 64 * MIB) * max(0, n - 1) // max(1, n)
        parallel.learn(c, "fts", _part_report(row, part, n))
        seen.append((n, part))
    for n, part in seen:
        assert parallel.learned_part_peak(c, "fts", _rows([10] * n)) >= part


def test_parts_of_one_row_say_nothing_of_a_further_row():
    """Until a part of two rows or more has reported, every further row is
    reserved as the largest (the safe side)."""
    c = _coll()
    for _ in range(N):
        parallel.learn(c, "fts", _part_report(10 * MIB, 10 * MIB, 1))
    assert parallel.learned_per_row(c, "fts") == 10 * MIB
    parallel.learn(c, "fts", _part_report(10 * MIB, 13 * MIB, 4))
    assert parallel.learned_per_row(c, "fts") == MIB


def test_a_report_without_the_part_s_rise_keeps_the_old_bound():
    c = _coll()
    _taught(c, "fts", 5 * MIB)                   # rows x the largest row, as before §3a
    assert parallel.learned_per_row(c, "fts") == 5 * MIB
    assert parallel.learned_row_peak(c, "fts") == 5 * MIB

