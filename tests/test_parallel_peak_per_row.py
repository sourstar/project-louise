"""A plugin whose rows' `size` is a container's declares its parse estimate
PER ROW, by kind (2026-12-23, wikipedia: each metadata part reserved the
undeclared 1.1 GiB, two parts fitted beside the worker, five of seven
children idle; München measured a page's metadata at <= 0.65 MB)."""
from types import SimpleNamespace

from app.engines import parallel
from app.plugins.wikipedia.source import WikipediaSource
from app.store import config
from tests.test_parallel_large_lane import GB, _cgroup, _HeldPool, _rows, fake_compute  # noqa: F401

D = parallel.UNDECLARED_PART_PEAK_BYTES


class _PerRow:
    PARSE_PEAK_PER_ROW = {"metadata": 1 << 20}


def _coll():
    plugin = _PerRow()
    return SimpleNamespace(name="wikipedia", plugin_instance=lambda: plugin)


def test_wikipedia_declares_its_measured_metadata_figure_and_no_other():
    assert WikipediaSource.PARSE_PEAK_PER_ROW == {"metadata": 1 << 20}
    assert not getattr(WikipediaSource, "PARSE_PEAK_PER_BYTE", 0)


def test_a_part_reserves_its_rows_and_the_read_cache(fake_compute, monkeypatch):
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    parallel.compute("metadata", _coll(), _rows([10, 10]))
    want = 2 * (1 << 20) + config.READ_CACHE_BYTES
    assert pool.reserved_at_submit and set(pool.reserved_at_submit) == {want} and want < D


def test_many_more_parts_fit_the_room_two_undeclared_ones_took(fake_compute, monkeypatch):
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: 16 * GB)
    _cgroup(monkeypatch, used=int(0.85 * 24 * GB) - (2 * D + D // 2))     # room for two undeclared
    rows = _rows([10] * 16)
    assert parallel.compute("metadata", _coll(), rows) == [(True, r["uid"]) for r in rows]
    part = 2 * (1 << 20) + config.READ_CACHE_BYTES
    assert max(pool.reserved_at_submit) == 8 * part, "all eight parts in flight, where two undeclared fitted"


def test_a_kind_it_does_not_declare_reserves_the_undeclared_figure(fake_compute, monkeypatch):
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    parallel.compute("chunks", _coll(), _rows([10, 10]))
    assert set(pool.reserved_at_submit) == {D}
