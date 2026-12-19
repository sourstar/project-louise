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
    from app.engines import parallel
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


# ---- the seeded snapshot's id: its source's, or P.01 past P's cutoff ---------

def _dated(monkeypatch, day):
    """Every dated record of the fixture dated `day` (it holds 2003-11-01,
    inside 2026-08's cutoff of 2026-08-31)."""
    from app.pack import cutoff as cutoff_mod
    real = cutoff_mod.record_key
    monkeypatch.setattr(cutoff_mod, "record_key",
                        lambda plugin, r: day if real(plugin, r) is not None else None)


def test_records_inside_the_period_keep_the_source_id(pair):  # noqa: F811
    root, _old, _new = pair
    out = seed.seed_shards(root, "new", "old", log=quiet)
    assert (out["snapshot_id"], out["source_snapshot_id"]) == ("2026-08", "2026-08")
    assert "snapshot_id_why" not in out


@pytest.mark.parametrize("day, sid", [("2026-09-15", "2026-08.01"), ("2026-09-30", "2026-08.01"),
                                      ("2026-10-02", "2026-09.01")])
def test_records_past_the_cutoff_take_the_snapshot_within_the_period_that_followed(pair, monkeypatch, day, sid):  # noqa: F811
    """gutenberg-nemo's "2026-10", made mid-November before the record-date
    rule: 121 books issued 2026-11-01..15. Its records are what was held at
    an instant within November — `2026-10.01` (09 §9.4) — and every part is
    the source's, so nothing is rebuilt."""
    root, _old, _new = pair
    _dated(monkeypatch, day)
    lines = []
    out = seed.seed_shards(root, "new", "old", log=lines.append)
    assert (out["snapshot_id"], out["source_snapshot_id"]) == (sid, "2026-08")
    assert f"its records reach {day}" in out["snapshot_id_why"] and f"its snapshot is {sid}" in lines[-1]
    snap = sn.create(root, "new", snapshot_id=out["snapshot_id"], log=quiet)
    assert snap.snapshot_id == sid
    assert seed.same_parts_or_withdraw(root, "new", snap, "old", "2026-08") == []


def test_the_source_id_refused_in_snapshot_creates_own_words(pair, monkeypatch):  # noqa: F811
    """The premise: under the source's id the same build is refused."""
    from app.hold.codex import CodexError
    root, _old, _new = pair
    _dated(monkeypatch, "2026-09-15")
    seed.seed_shards(root, "new", "old", log=quiet)
    with pytest.raises(CodexError, match="holds a record dated 2026-09-15, after it"):
        sn.create(root, "new", snapshot_id="2026-08", log=quiet)


def test_a_record_with_no_date_takes_the_snapshot_within(pair, monkeypatch):  # noqa: F811
    from app.pack import cutoff as cutoff_mod
    root, _old, _new = pair
    monkeypatch.setattr(cutoff_mod, "record_key", lambda plugin, r: None)
    out = seed.seed_shards(root, "new", "old", log=quiet)
    assert out["snapshot_id"] == "2026-08.01" and "no cutoff date" in out["snapshot_id_why"]


def test_the_recreation_seeds_under_the_id_and_finds_it_again_on_the_rerun(pair, monkeypatch):  # noqa: F811
    from app.hold import recreate
    root, _old, _new = pair
    _dated(monkeypatch, "2026-09-15")
    first = recreate.seed_parts(root, "old", "new", now="2026-12-17T10:00:00Z", log=quiet)
    assert first["seeded"] == "seeded" and first["snapshot_id"] == "2026-08.01"
    again = recreate.seed_parts(root, "old", "new", now="2026-12-17T10:00:00Z", log=quiet)
    assert again["seeded"] == "present" and again["snapshot_id"] == "2026-08.01"



def _with_relations(monkeypatch, roots):
    """Each collection's latest snapshot as if it listed a relations part of
    the root `roots[name]` (this fixture's books carry no catalogue edge)."""
    from dataclasses import replace
    from app.hold import carry
    real = carry.latest_snapshot

    def latest(root, name, *a, **kw):
        snap = real(root, name, *a, **kw)
        if name not in roots:
            return snap
        s0 = snap.shards[0]
        return replace(snap, relations=(sn.RelationShard(s0.slice, s0.n, roots[name], 3, 300),))
    monkeypatch.setattr(carry, "latest_snapshot", latest)


def test_a_seeded_snapshot_past_the_cut_is_carried_into(pair, monkeypatch):  # noqa: F811
    """gutenberg-nemo.next, 2026-12-17 11:10Z: seeded under 2026-10.01, its
    relations written for 2026-10.01 — each edge names the snapshot it was
    first seen in (09 §9.14), so every relations root differs from its
    source's 2026-10 — and the carry refused: "does not name the parts".
    No vector is computed from a relations part: the carry holds the parts
    its vectors were computed from — records and figures — to be the same."""
    from app.hold import carry
    from tests.hold.test_carry import _vectors
    root, old, _new = pair
    _dated(monkeypatch, "2026-09-15")
    out = seed.seed_shards(root, "new", "old", log=quiet)
    assert sn.create(root, "new", snapshot_id=out["snapshot_id"], log=quiet).snapshot_id == "2026-08.01"
    _with_relations(monkeypatch, {"old": "sha256:" + "a" * 64, "new": "sha256:" + "b" * 64})
    uids, _ids = _vectors(root, old)
    done = carry.carry(root, "old", "new", copy=True, apply=True, log=quiet)
    assert done["done"]["lance"] == "copied" and done["documents"] == len(uids)


def test_the_carry_still_holds_the_figures_to_be_the_same(pair, monkeypatch):  # noqa: F811
    """A figure vector IS computed from a container: a figures part that
    differs still refuses, before anything moves."""
    from dataclasses import replace
    from app.hold import carry
    from app.hold.codex import CodexError
    from tests.hold.test_carry import _vectors
    root, old, _new = pair
    seed.seed_shards(root, "new", "old", log=quiet)
    sn.create(root, "new", snapshot_id="2026-08", log=quiet)
    real = carry.latest_snapshot

    def latest(root_, name, *a, **kw):
        snap = real(root_, name, *a, **kw)
        s0 = snap.shards[0]
        r = "sha256:" + ("c" if name == "new" else "d") * 64
        return replace(snap, figures=(sn.FiguresShard(s0.slice, s0.n, r, 2, 200),))
    monkeypatch.setattr(carry, "latest_snapshot", latest)
    _vectors(root, old)
    with pytest.raises(CodexError, match="does not name the parts"):
        carry.carry(root, "old", "new", copy=True, apply=True, log=quiet)
    assert not (root / "new" / "state" / carry.MARKER).exists()


def test_the_recreation_finds_a_p01_seed_again_whatever_its_relations(pair, monkeypatch):  # noqa: F811
    """The re-run of the same re-creation step after gutenberg-nemo.next's
    refused carry: its 2026-10.01 holds relations of its own id, and it is
    still the seed already made — not seeded and frozen again."""
    from dataclasses import replace
    from app.hold import recreate
    root, _old, _new = pair
    _dated(monkeypatch, "2026-09-15")
    first = recreate.seed_parts(root, "old", "new", now="2026-12-17T10:00:00Z", log=quiet)
    assert first["seeded"] == "seeded" and first["snapshot_id"] == "2026-08.01"
    real = seed.latest_snapshot

    def latest(root_, name, *a, **kw):
        snap = real(root_, name, *a, **kw)
        s0 = snap.shards[0]
        r = "sha256:" + ("b" if name == "new" else "a") * 64
        return replace(snap, relations=(sn.RelationShard(s0.slice, s0.n, r, 3, 300),))
    monkeypatch.setattr(seed, "latest_snapshot", latest)
    again = recreate.seed_parts(root, "old", "new", now="2026-12-17T10:00:00Z", log=quiet)
    assert again["seeded"] == "present" and again["snapshot_id"] == "2026-08.01"
