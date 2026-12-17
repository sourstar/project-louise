"""hold.seed — a seeded build says how new its records are, as a build of
them would (München, 2026-12-17: gutenberg-nemo's re-create, seeded from a
build database written before 2026-12-12, refused by `snapshot create`:
"the staged build does not say how new its records are"). The two facts
(build.db meta `newest_key`, `undated_uid`) are computed from the seeded
parts' records with the build's own key, never stamped from the cut."""
from __future__ import annotations

import sqlite3

import pytest

from app.hold import records as rec, seed, snapshot as sn
from app.pack import build as pack_build
from tests.hold.test_carry import pair  # noqa: F401  (the fixture)

quiet = lambda *_a, **_k: None                       # noqa: E731
KEYS = (pack_build.NEWEST_KEY, pack_build.UNDATED_KEY)


def _db(root, name):
    return root / name / rec.STATE / rec.BUILD / pack_build.BUILD_DIR / pack_build.BUILD_DB


def _meta(path):
    con = sqlite3.connect(path)
    try:
        return {k: (r[0] if (r := con.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()) else None)
                for k in KEYS}
    finally:
        con.close()


def _forget_dates(path):
    """A build database as one written before 2026-12-12 left it."""
    con = sqlite3.connect(path)
    try:
        con.execute(f"DELETE FROM meta WHERE key IN {KEYS!r}")
        con.commit()
    finally:
        con.close()


def test_the_build_itself_records_dates_in_this_fixture(pair):  # noqa: F811
    """The premise: the source's own build tracked them, so they are the
    reference a seed must reproduce — and at least one record is dated."""
    root, _old, _new = pair
    have = _meta(_db(root, "old"))
    assert None not in have.values() and have[pack_build.NEWEST_KEY]


def test_a_seed_from_a_build_written_before_the_dates_were_tracked_reproduces_them(pair):  # noqa: F811
    root, _old, _new = pair
    want = _meta(_db(root, "old"))
    _forget_dates(_db(root, "old"))
    assert set(_meta(_db(root, "old")).values()) == {None}
    out = seed.seed_shards(root, "new", "old", log=quiet)
    assert out["build_db"].startswith("written; its records' dates read from its parts")
    assert _meta(_db(root, "new")) == want
    staging = root / "new" / rec.STATE / rec.BUILD
    assert pack_build.staged_newest(staging) == want[pack_build.NEWEST_KEY]
    assert pack_build.staged_undated(staging) == want[pack_build.UNDATED_KEY]


def test_a_database_seeded_before_this_fix_gets_its_dates_on_the_rerun_and_only_once(pair, monkeypatch):  # noqa: F811
    root, _old, _new = pair
    want = _meta(_db(root, "old"))
    seed.seed_shards(root, "new", "old", log=quiet)
    _forget_dates(_db(root, "new"))                  # as München's seeded database stands
    out = seed.seed_shards(root, "new", "old", log=quiet)
    assert out["parts"]["present"] and out["build_db"].startswith("present; its records' dates")
    assert _meta(_db(root, "new")) == want
    monkeypatch.setattr(seed, "_record_dates", lambda *a: pytest.fail("read again"))
    assert seed.seed_shards(root, "new", "old", log=quiet)["build_db"] == "present"


def test_the_dates_come_from_the_records_never_from_the_cut(pair, monkeypatch):  # noqa: F811
    """A part whose record is dated past every cutoff: the seed says so, and
    `snapshot create` judges it as it judges a build's."""
    from app.pack import cutoff as cutoff_mod
    root, _old, _new = pair
    real = cutoff_mod.record_key
    monkeypatch.setattr(cutoff_mod, "record_key",
                        lambda plugin, r: "2999-01-01" if real(plugin, r) is not None else None)
    _forget_dates(_db(root, "old"))
    seed.seed_shards(root, "new", "old", log=quiet)
    assert _meta(_db(root, "new"))[pack_build.NEWEST_KEY] == "2999-01-01"


def test_the_parts_are_read_in_the_node_profiles_processes(pair, monkeypatch):  # noqa: F811
    from app import parallel
    root, _old, _new = pair
    want = _meta(_db(root, "old"))
    _forget_dates(_db(root, "old"))
    monkeypatch.setattr(parallel, "processes", lambda: 2)     # spawned children, for real
    monkeypatch.setattr(seed, "SEED_COPIES", 1)               # the copies stay in this process
    seen = []
    real = parallel.each_part

    def spy(fn, tasks, **kw):
        seen.append((fn, len(tasks)))
        return real(fn, tasks, **kw)
    monkeypatch.setattr(parallel, "each_part", spy)
    seed.seed_shards(root, "new", "old", log=quiet)
    src = sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")
    assert seen == [(seed.part_record_dates, len(src.shards))]
    assert _meta(_db(root, "new")) == want
