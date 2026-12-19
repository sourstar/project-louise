"""A LATER snapshot's delta (2026-10-28). It read the previous snapshot's
parts at their paths after the build had promoted the new versions over
them: both sides were the new bytes, and every later snapshot would have
said nothing changed. The previous version is now read where it is held —
its superseded name, kept until the snapshot is frozen where the origin
replaces in place — verified by its `records_root`, and only the parts whose
bytes changed are read, compared by an Arrow hash join."""
from __future__ import annotations

import os
import random

import pyarrow as pa
import pytest

from app.hold import collection as col, records as rec, shard as shard_mod, snapshot as sn
from app.hold.codex import CodexError
from tests.hold.test_build_and_snapshot import _build, _collection


def _revise(root, corpus_dir, shard_dir, part) -> str:
    """One book of `part` revised upstream and synced; its uid."""
    from app.store import db
    from app.engines import discovery
    from app.pack import records as pack_records
    uid = next(iter(pack_records.iter_records(shard_dir / part.path)))["uid"]
    book = corpus_dir / uid.split(":")[1]
    txt = next(book.glob("*.txt*"))
    data = txt.read_bytes()
    i = data.index(b"*** END OF")
    txt.write_bytes(data[:i] + b"A paragraph revised upstream.\n\n" + data[i:])
    os.utime(txt, (2_000_000_000, 2_000_000_000))
    os.utime(book, (2_000_000_000, 2_000_000_000))
    coll = rec._local_collection(root, "gutenberg", col.read(root, "gutenberg"), corpus_dir=corpus_dir)
    con = db.connect(coll)
    try:
        assert discovery.sync_collection(con, coll)["changed"] == 1
    finally:
        con.close()
    return uid


def test_an_origin_that_replaces_in_place_keeps_the_old_version_until_the_snapshot(
        isolated_config, tmp_path, corpus_dir, monkeypatch):
    """Gutenberg replaces a book in place. The build keeps the version it
    replaces until the next snapshot is frozen — the delta is computed
    against it — and the snapshot drops it then (01 promise 7)."""
    monkeypatch.setattr(shard_mod, "_origin_versions", {})
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=2)
    snap = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    shard_dir = col.shard_dir_of(root, "gutenberg")
    assert not shard_mod.origin_keeps_history(shard_dir)
    first = snap.shards[0]
    old = (shard_dir / first.path).read_bytes()
    uid = _revise(root, corpus_dir, shard_dir, first)
    _build(root, corpus_dir, records_per_shard=2)
    kept = shard_dir / shard_mod.superseded_name(shard_dir / first.path, "2026-08")
    assert kept.read_bytes() == old, "kept until the snapshot: it is still 2026-08's part"
    said: list[str] = []
    snap2 = sn.create(root, "gutenberg", snapshot_id="2026-09", log=said.append)
    assert snap2.delta.to_dict() == {"added": [], "changed": [uid], "tombstoned": []}
    assert not kept.exists(), "dropped once 2026-09 is frozen"
    assert any("1 replaced version(s) of 2026-08 dropped" in s for s in said)
    # the re-run of an existing snapshot: identical bytes, nothing to drop
    assert sn.create(root, "gutenberg", snapshot_id="2026-09", log=lambda *_: None).hash == snap2.hash


def test_the_re_issued_parts_are_decoded_in_processes(isolated_config, tmp_path, corpus_dir,
                                                     monkeypatch):
    """Both versions of every re-issued part are decoded in the pool's
    processes (wikipedia-v8 re-issues nearly every part in a month: ~2 × 89 GB
    in one thread, docs/notes/multicore-audit.md); the delta is the serial one."""
    from app.store import config
    from app.engines import parallel
    monkeypatch.setattr(shard_mod, "_origin_versions", {})
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=1)
    snap = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    shard_dir = col.shard_dir_of(root, "gutenberg")
    uids = sorted(_revise(root, corpus_dir, shard_dir, part) for part in snap.shards[:2])
    # built FOR 2026-09, as an operator runs it: the relations parts then name
    # the id the snapshot is created under, and create writes none again
    _build(root, corpus_dir, records_per_shard=1, snapshot_id="2026-09")
    pools = []

    class Spy(parallel.ProcessPoolExecutor):
        def __init__(self, *a, **k):
            pools.append(k.get("max_workers"))
            super().__init__(*a, **k)
    monkeypatch.setattr(parallel, "ProcessPoolExecutor", Spy)
    monkeypatch.setattr(config, "PARSE_PROCESSES", 2)
    snap2 = sn.create(root, "gutenberg", snapshot_id="2026-09", log=lambda *_: None)
    assert snap2.delta.to_dict() == {"added": [], "changed": uids, "tombstoned": []}
    assert pools == [2, 2], "the previous versions, then the new ones"


def test_a_previous_version_not_held_is_refused_before_anything_is_read(
        isolated_config, tmp_path, corpus_dir, monkeypatch):
    """A delta that guessed passes every check while naming the wrong
    records. A previous version held nowhere is a refusal, and it comes
    from a stat, not after reading the SHARD."""
    from app.pack import records as pack_records
    monkeypatch.setattr(shard_mod, "_origin_versions", {})
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=2)
    snap = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    shard_dir = col.shard_dir_of(root, "gutenberg")
    first = snap.shards[0]
    _revise(root, corpus_dir, shard_dir, first)
    _build(root, corpus_dir, records_per_shard=2)
    shard_mod.superseded_name(shard_dir / first.path, "2026-08").unlink()
    read: list = []
    real = pack_records.iter_records
    monkeypatch.setattr(pack_records, "iter_records", lambda p, *a, **k: read.append(p) or real(p, *a, **k))
    with pytest.raises(CodexError, match="not held"):
        sn.create(root, "gutenberg", snapshot_id="2026-09", log=lambda *_: None)
    assert read == [], "refused before any part is read"
    assert not (shard_dir / shard_mod.snapshot_path("2026-09")).exists()


def test_a_copy_of_other_bytes_is_not_the_previous_version(isolated_config, tmp_path, corpus_dir,
                                                           monkeypatch):
    """The size says where to look; the records_root says whether it is that
    version. A held file whose records are not the listed ones is refused."""
    monkeypatch.setattr(shard_mod, "_origin_versions", {})
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=2)
    snap = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    shard_dir = col.shard_dir_of(root, "gutenberg")
    first, other = snap.shards[0], snap.shards[1]
    assert sn._pairs(shard_dir / first.path, first.records_root).num_rows == first.records
    assert sn._pairs(shard_dir / first.path, other.records_root) is None, "another part's root"
    _revise(root, corpus_dir, shard_dir, first)
    _build(root, corpus_dir, records_per_shard=2)
    real = sn._pairs
    monkeypatch.setattr(sn, "_pairs", lambda p, r: None if ".2026-08." in p.name else real(p, r))
    with pytest.raises(CodexError, match="no held copy has the records_root"):
        sn.create(root, "gutenberg", snapshot_id="2026-09", log=lambda *_: None)


def test_unchanged_parts_are_not_read(isolated_config, tmp_path, corpus_dir, monkeypatch):
    """A part listed by both snapshots under one root holds the same bytes:
    it adds nothing to the delta and is not read — a Parquet collection
    too, whose previous snapshot is loaded with its container."""
    from app.hold import template
    from app.pack import records as pack_records
    sl = dict(template.default_slicing(template.source_for("gutenberg")))
    root = _collection(tmp_path, slicing={**sl, "container": "parquet"})
    _build(root, corpus_dir, records_per_shard=2)
    sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    _build(root, corpus_dir, records_per_shard=2)
    read: list = []
    real = pack_records.iter_records
    monkeypatch.setattr(pack_records, "iter_records", lambda p, *a, **k: read.append(p) or real(p, *a, **k))
    snap2 = sn.create(root, "gutenberg", snapshot_id="2026-09", log=lambda *_: None)
    assert snap2.delta.to_dict() == {"added": [], "changed": [], "tombstoned": []}
    assert read == []
    prev = sn._previous(col.shard_dir_of(root, "gutenberg"), "2026-09")
    assert all(s.path.endswith(".parquet") for s in prev.shards)


def _side(d: dict[str, str], parts: int) -> list:
    items = list(d.items())
    random.shuffle(items)
    out = []
    for k in range(parts):
        chunk = items[k::parts]
        out.append(pa.table({"uid": pa.array([u for u, _ in chunk], pa.string()),
                             "h": pa.array([bytes.fromhex(h) for _, h in chunk], pa.binary(16))}))
    return out


def test_the_join_is_compute_delta():
    """The Arrow join gives exactly what `compute_delta` gives over the two
    whole maps — added, changed, tombstoned, each sorted."""
    rnd = random.Random(7)
    random.seed(7)
    for _ in range(20):
        uids = [f"c:{rnd.randrange(10**6)}" for _ in range(rnd.randrange(0, 400))]
        prev = {u: os.urandom(16).hex() for u in uids if rnd.random() < 0.8}
        cur = {}
        for u in uids:
            r = rnd.random()
            if u in prev and r < 0.6:
                cur[u] = prev[u]
            elif r < 0.85:
                cur[u] = os.urandom(16).hex()
        assert sn._join_delta(_side(prev, 3), _side(cur, 4), name="c") == sn.compute_delta(prev, cur)
    assert sn._join_delta([], [], name="c") == sn.Delta((), (), ())


def test_a_uid_in_two_parts_is_refused():
    h = os.urandom(16)
    t = pa.table({"uid": pa.array(["c:1"], pa.string()), "h": pa.array([h], pa.binary(16))})
    with pytest.raises(CodexError, match="two parts"):
        sn._join_delta([], [t, t], name="c")


def test_a_first_delta_is_read_from_the_parts_indexes(isolated_config, tmp_path, corpus_dir, monkeypatch):
    """A first snapshot's delta from each part's own index, by threads: the
    same uids as decoding every record, which was the whole 43-57 min of
    wikipedia-v8's first snapshot (2026-10-30), and no record decoded."""
    from app.pack import records as pack_records
    for container in ("jsonl", "parquet"):
        from app.hold import template
        sl = dict(template.default_slicing(template.source_for("gutenberg")))
        root = _collection(tmp_path / container, slicing={**sl, "container": container})
        _build(root, corpus_dir, records_per_shard=2)
        shard_dir = col.shard_dir_of(root, "gutenberg")
        snap = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
        by_records = sorted({r["uid"] for s in snap.shards
                             for r in pack_records.iter_records(shard_dir / s.path)})
        read: list = []
        real = pack_records.iter_records
        monkeypatch.setattr(pack_records, "iter_records", lambda p, *a, **k: read.append(p) or real(p, *a, **k))
        assert list(sn._first_delta(shard_dir, snap.shards).added) == by_records
        assert read == [], "no record decoded"
        monkeypatch.undo()


# ---- the delta in buckets: a Grace hash join (2026-12-10 04:08Z, architecture's D2) ----

def test_the_bucketed_join_is_the_one_table_join(tmp_path, monkeypatch):
    """Partitioned by a hash of the uid, joined bucket by bucket and merged
    in uid order: exactly `_join_delta`'s lists, tombstone reasons included,
    for any number of buckets."""
    from types import SimpleNamespace

    from app.store import config
    monkeypatch.setattr(config, "PARSE_PROCESSES", 1)        # in-process: the stand-in below
    rnd = random.Random(11)
    random.seed(11)
    for trial in range(8):
        uids = [f"c:Q{rnd.randrange(10**6)}" for _ in range(rnd.randrange(0, 600))]
        prev = {u: os.urandom(16).hex() for u in uids if rnd.random() < 0.8}
        cur = {}
        for u in uids:
            r = rnd.random()
            if u in prev and r < 0.6:
                cur[u] = prev[u]
            elif r < 0.85:
                cur[u] = os.urandom(16).hex()
        old, new = _side(prev, 3), _side(cur, 4)
        tables = {f"o{i}": t for i, t in enumerate(old)} | {f"n{i}": t for i, t in enumerate(new)}
        monkeypatch.setattr(sn, "_first_pairs", lambda paths, root: tables[paths[0]])
        where = [(SimpleNamespace(path=f"o{i}", records_root="r", records=t.num_rows), (f"o{i}",))
                 for i, t in enumerate(old)]
        news = [SimpleNamespace(path=f"n{i}", records_root="r", records=t.num_rows) for i, t in enumerate(new)]
        reasons = {u: "deleted" for u in list(prev)[:3]}
        want = sn._join_delta(old, new, name="c", reasons=reasons)
        for buckets in (2, 7, 64):
            got = sn._bucketed_delta("", where, news, buckets, 0, name="c", reasons=reasons,
                                     log=None, stated=None)
            assert got == want, (trial, buckets)


def test_a_uid_in_two_parts_is_refused_in_buckets_too(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.store import config
    monkeypatch.setattr(config, "PARSE_PROCESSES", 1)
    t = pa.table({"uid": pa.array(["c:1", "c:2"], pa.string()),
                  "h": pa.array([os.urandom(16), os.urandom(16)], pa.binary(16))})
    monkeypatch.setattr(sn, "_first_pairs", lambda paths, root: t)
    news = [SimpleNamespace(path=p, records_root="r", records=2) for p in ("a", "b")]
    with pytest.raises(CodexError, match="two parts"):
        sn._bucketed_delta("", [], news, 5, 0, name="c", reasons=None, log=None, stated=None)


def test_a_later_snapshot_in_buckets_has_the_one_table_snapshot_s_bytes(
        isolated_config, tmp_path, corpus_dir, monkeypatch):
    """The snapshot's hashed bytes stay those of 09 (architecture's D2 test):
    on the fixture, the delta the buckets give is the one-table join's, so
    the snapshot's bytes and hash are; its peak is stated before it starts."""
    monkeypatch.setattr(shard_mod, "_origin_versions", {})
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=1)
    snap = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    shard_dir = col.shard_dir_of(root, "gutenberg")
    uids = sorted(_revise(root, corpus_dir, shard_dir, part) for part in snap.shards[:3])
    _build(root, corpus_dir, records_per_shard=1, snapshot_id="2026-09")
    real = sn._later_delta
    seen = {}

    def both(*a, **k):
        monkeypatch.setattr(sn, "DELTA_BUCKET_BYTES", 2 ** 40)
        one = real(*a, **k)
        monkeypatch.setattr(sn, "DELTA_BUCKET_BYTES", 64)      # every record its own bucket, near enough
        seen["buckets"] = sn.delta_buckets(sum(s.records for s in a[2]))
        stated = []
        many = real(*a, **{**k, "stated": stated.append})
        seen["stated"] = stated
        assert many == one
        return many
    monkeypatch.setattr(sn, "_later_delta", both)
    said: list[str] = []
    snap2 = sn.create(root, "gutenberg", snapshot_id="2026-09", log=said.append)
    assert seen["buckets"] > 1 and seen["stated"] and seen["stated"][0] > 0
    assert snap2.delta.to_dict() == {"added": [], "changed": uids, "tombstoned": []}
    assert any("buckets (a Grace hash join" in s for s in said), "said before it starts"


def test_the_delta_honours_a_stop_between_buckets_and_leaves_no_scratch(tmp_path, monkeypatch):
    """Architecture's B1: the snapshot step stops at its unit, a bucket; and
    F2: one scratch a collection, cleared when a delta starts and when it ends."""
    from types import SimpleNamespace

    from app.store import config, derived
    monkeypatch.setattr(config, "PARSE_PROCESSES", 1)
    monkeypatch.setattr(derived, "root", lambda kind: tmp_path / "cache")
    t = pa.table({"uid": pa.array([f"c:{i}" for i in range(50)], pa.string()),
                  "h": pa.array([os.urandom(16) for _ in range(50)], pa.binary(16))})
    monkeypatch.setattr(sn, "_first_pairs", lambda paths, root: t)
    news = [SimpleNamespace(path="a", records_root="r", records=50)]
    scratch = sn.delta_scratch("", "c")
    assert sn.delta_scratch(tmp_path / "a" / "shard", "c") != sn.delta_scratch(tmp_path / "b" / "shard", "c"), \
        "two roots' same-named collections never share a scratch (architecture, N1)"
    (scratch / "left-by-a-killed-pass").mkdir(parents=True)
    joined = []
    real = sn._join_bucket
    monkeypatch.setattr(sn, "_join_bucket", lambda *a: joined.append(a[2]) or real(*a))
    with pytest.raises(sn.Stopped, match="bucket"):
        sn._bucketed_delta("", [], news, 8, 50, name="c", reasons=None, log=None, stated=None,
                           stop=lambda: len(joined) >= 2)
    assert len(joined) == 2, "stopped at the bucket after the stop was asked"
    assert not scratch.exists(), "cleared at its end, and what a killed pass left with it"


def test_the_stated_peak_holds_the_serialization_of_the_delta():
    """Architecture's F3: after the delta, create's to_dict copies, the
    tombstones' dicts and the canonical JSON — measured, against what is
    stated (`delta_bytes`)."""
    import tracemalloc

    from app.hold.codex import canonical_json
    n = 60_000
    uids = sorted(f"wikidata:Q{i * 7919 % 10 ** 8}" for i in range(n))
    for d in (sn.Delta(tuple(uids[: n // 2]), tuple(uids[n // 2:]), ()),
              sn.Delta((), (), tuple(sn.Tombstone(u, "withdrawn") for u in uids))):
        tracemalloc.start()
        base = tracemalloc.get_traced_memory()[0]
        held = sn.Delta(tuple(str(u) + "" for u in d.added), tuple(d.changed),
                        tuple(sn.Tombstone(t.uid, t.reason) for t in d.tombstoned))
        canonical_json({"delta": held.to_dict()})
        peak = tracemalloc.get_traced_memory()[1] - base
        tracemalloc.stop()
        assert sn.delta_bytes(d) >= peak, (sn.delta_bytes(d), peak)


def test_a_bucketed_create_states_at_least_the_peak_it_reaches(isolated_config, tmp_path, corpus_dir,
                                                               monkeypatch):
    """Architecture's F3, on the fixture: create's peak in the process doing
    the delta (tracemalloc: what Python holds), against the largest it stated
    — the delta and its serialization; what create holds besides (the build's
    rows, the members) is the step's floor, measured here beside it.

    Measured the SECOND time the delta runs in the process. The first pays
    for the modules imported on first use (numpy.ma under pyarrow's join:
    1,291,562 bytes traced, 960,268 of them kept afterwards; the second run
    17,781 — 2026-12-19), which is the child's base
    (`DELTA_CHILD_BASE_BYTES`), set to nothing here: run alone, this test
    failed on it by 231,799 bytes, and passed after any test that had joined.

    Arrow's pool is not asked here: a join's memory is its bucket's budget,
    which this test shrinks to 64 bytes to get many buckets — sampled as each
    call returned it read 1,536 bytes, the join's own 1.7 MB already given
    back, or 1,073,856 when a megabyte was not yet (a 21,802-byte failure
    under load). `test_a_bucket_s_join_holds_what_its_budget_says` measures
    it while the join runs, against the budget as it is."""
    import tracemalloc

    from app.store import config
    monkeypatch.setattr(config, "PARSE_PROCESSES", 1)
    monkeypatch.setattr(shard_mod, "_origin_versions", {})
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=1)
    snap = sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    shard_dir = col.shard_dir_of(root, "gutenberg")
    for part in snap.shards[:3]:
        _revise(root, corpus_dir, shard_dir, part)
    _build(root, corpus_dir, records_per_shard=1, snapshot_id="2026-09")
    monkeypatch.setattr(sn, "DELTA_BUCKET_BYTES", 64)
    # in-process here: no pool child's interpreter to count, the rest must hold
    monkeypatch.setattr(sn, "DELTA_CHILD_BASE_BYTES", 0)
    stated: list[int] = []
    real_delta = sn._later_delta
    delta_peak = [0]

    def measured(*a, **k):
        from app.hold.codex import canonical_json
        canonical_json({"delta": real_delta(*a, **k).to_dict()})    # the first run in the process: its imports
        base = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        d = real_delta(*a, **{**k, "stated": stated.append})
        canonical_json({"delta": d.to_dict()})          # create's serialization of it
        delta_peak[0] = tracemalloc.get_traced_memory()[1] - base
        return d
    monkeypatch.setattr(sn, "_later_delta", measured)
    tracemalloc.start()
    try:
        sn.create(root, "gutenberg", snapshot_id="2026-09", log=lambda *_: None)
    finally:
        tracemalloc.stop()
    assert stated and delta_peak[0] and max(stated) >= delta_peak[0], (max(stated), delta_peak[0])


def test_a_bucket_s_join_holds_what_its_budget_says():
    """What one bucket's join holds in Arrow's pool WHILE IT RUNS — its two
    sides, Acero's hash table, the result — against what `delta_buckets`
    budgets a bucket's rows at (`DELTA_ROW_BYTES` x `DELTA_JOIN_FACTOR`).
    Sampled by a thread during the join: at a call's return the pool has it
    back. Measured 2026-12-19 on wikidata-shaped uids, both sides counted:

        rows        the join's peak     of the budget
        2           1,736,448           (Acero's own, at any size)
        60,000      9,580,864           0.89
        400,000     54,729,600          0.76
        2,000,000   243,765,120         0.68

    A sampler can only read low, so it is also held to have seen the join:
    more than the two sides it was given."""
    import threading

    n = 200_000
    def side(off: int):
        return pa.table({"uid": pa.array([f"wikidata:Q{(i + off) * 7919 % 10 ** 8}" for i in range(n)], pa.string()),
                         "h": pa.array([bytes([(i + off) % 251]) * 16 for i in range(n)], pa.binary(16))})
    base = pa.total_allocated_bytes()
    old, new = side(0), side(n // 2)
    sides = pa.total_allocated_bytes() - base
    top, done = [0], threading.Event()

    def watch():
        while not done.is_set():
            top[0] = max(top[0], pa.total_allocated_bytes() - base)
    t = threading.Thread(target=watch)
    t.start()
    try:
        d = sn._join_delta([old], [new], name="c")
    finally:
        done.set()
        t.join()
    assert len(d.added) == len(d.tombstoned) == n // 2 and not d.changed
    budget = 2 * n * sn.DELTA_ROW_BYTES * sn.DELTA_JOIN_FACTOR
    assert sides < top[0] <= budget, (sides, top[0], budget)
