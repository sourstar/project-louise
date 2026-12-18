"""A snapshot WITHIN a period (09 §9.4, amended 2026-12-08; the operator,
through München: the Met's 174 objects fetched after 2026-11's cutoff,
which a step-sister reads only from a snapshot).

`2026-11.01` is made after 2026-11 while 2026-12 is open; it sorts between
them, follows 2026-11 in the chain, and 2026-12 follows the last of them.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest

from app.hold import annotations_delta, chain, codex as cx, relations, seed, shard as shard_mod
from app.hold import annotations as ann
from app.hold import snapshot as sn
from app.hold.codex import CodexError
from app.share import fetch, messages, seeder
from tests.hold.test_snapshot import snap


# ---- the id ---------------------------------------------------------------

IDS = {"2026-11": True, "2026-W48": True, "2026-11.01": True, "2026-11.99": True,
       "2026-W48.02": True, "2026-11.00": False, "2026-11.1": False, "2026-11.100": False,
       "2026-1": False, "2026-11.": False, "../codex": False, "2026-11/../x": False}


@pytest.mark.parametrize("sid,ok", sorted(IDS.items()))
def test_every_reader_of_a_snapshot_id_takes_the_one_form(sid, ok):
    """Codex, seeding, annotations, relations, the pull and `create` read
    one form (codex.SNAPSHOT_ID_FORM): a reader left on the old one would
    refuse the step-sister's source pin or a claim's target snapshot."""
    import re
    got = {"codex": bool(cx._SNAPSHOT_ID_RE.match(sid)), "seed": bool(seed.SNAPSHOT_ID_RE.match(sid)),
           "annotations": bool(ann._SNAP_RE.match(sid)), "relations": bool(relations.SNAPSHOT_ID.match(sid)),
           "pull": bool(messages._SNAPSHOT_ID_RE.fullmatch(sid)), "create": bool(re.fullmatch(sn.ID_FORM, sid))}
    assert set(got.values()) == {ok}, got


def test_the_ids_sort_in_chain_order():
    ids = ["2026-12", "2026-11.02", "2026-10", "2026-11", "2026-11.01", "2026-11.10"]
    assert sorted(ids) == ["2026-10", "2026-11", "2026-11.01", "2026-11.02", "2026-11.10", "2026-12"]
    assert sorted(["2026-W49", "2026-W48.01", "2026-W48"]) == ["2026-W48", "2026-W48.01", "2026-W49"]


def test_what_follows_what():
    assert sn.follows("2026-11", "2026-11.01")
    assert sn.follows("2026-11.01", "2026-11.02")
    assert sn.follows("2026-11.01", "2026-12") and sn.follows("2026-11", "2026-12")
    assert not sn.follows("2026-11", "2026-11.02"), "no gap within a period"
    assert not sn.follows("2026-11.01", "2026-11.01")
    assert not sn.follows("2026-10.03", "2026-11.01"), "a within snapshot follows its own period"
    assert sn.next_snapshot_id("2026-12.03") == "2027-01"
    assert sn.next_within_id("2026-11") == "2026-11.01" and sn.next_within_id("2026-11.09") == "2026-11.10"
    with pytest.raises(CodexError, match="99 snapshots within one period"):
        sn.next_within_id("2026-11.99")
    assert sn.previous_candidates("2026-11.01") == ["2026-11"]
    assert sn.previous_candidates("2026-11.02") == ["2026-11.01"]
    assert sn.cadence_of("2026-W48.01") == "weekly"
    assert fetch.previous_snapshot_id("2026-12.01") == "2026-11"


def test_a_within_snapshot_names_no_cutoff_of_its_own():
    with pytest.raises(CodexError, match="its cutoff is the instant it was made"):
        sn.cutoff_instant("2026-11.01", cadence="monthly", day=1, clock="UTC")


def test_a_chain_through_snapshots_within_a_period_verifies():
    s1 = snap(snapshot_id="2026-11")
    s2 = snap(snapshot_id="2026-11.01", previous=s1.hash, shards=())
    s3 = snap(snapshot_id="2026-11.02", previous=s2.hash)
    s4 = snap(snapshot_id="2026-12", previous=s3.hash, shards=())
    sn.verify_chain([s1, s2, s3, s4])
    with pytest.raises(CodexError, match="nor the next snapshot within it"):
        sn.verify_chain([s1, snap(snapshot_id="2026-11.02", previous=s1.hash)])


# ---- create's checks ------------------------------------------------------

def _codex(annotations: bool = False):
    return NS(update=NS(cadence="monthly", day=1), origin=NS(clock="UTC"),
              annotates=[{"collection_id": "x"}] if annotations else None)


def _hold(shard_dir: Path, *ids: str) -> None:
    d = shard_dir / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    for i in ids:
        (d / f"{i}.json").write_text("{}")


DEC = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)


def test_a_snapshot_within_a_period_is_checked_before_anything_is_read(tmp_path):
    _hold(tmp_path, "2026-10", "2026-11")
    sn.check_id(tmp_path, _codex(), "met", "2026-11.01", now=DEC)
    with pytest.raises(CodexError, match="the snapshot before it is 2026-11.01"):
        sn.check_id(tmp_path, _codex(), "met", "2026-11.02", now=DEC)
    with pytest.raises(CodexError, match="2026-12 closed at 2027-01-01"):
        sn.check_id(tmp_path, _codex(), "met", "2026-11.01", now=datetime(2027, 1, 2, tzinfo=timezone.utc))
    with pytest.raises(CodexError, match="annotations collection"):
        sn.check_id(tmp_path, _codex(annotations=True), "met-notes", "2026-11.01", now=DEC)
    with pytest.raises(CodexError, match="is not a snapshot id"):
        sn.check_id(tmp_path, _codex(), "met", "2026-11.1", now=DEC)
    _hold(tmp_path, "2026-12")
    with pytest.raises(CodexError, match="2026-12 is held already"):
        sn.check_id(tmp_path, _codex(), "met", "2026-11.01", now=DEC)


def test_an_id_already_written_and_a_first_snapshot_are_not_asked(tmp_path):
    """A re-run compares bytes as every re-run does; a first snapshot (a
    carry, a re-creation) takes its predecessor's id, as a period's does."""
    sn.check_id(tmp_path / "empty", _codex(), "met-next", "2026-11.01", now=datetime(2027, 3, 1, tzinfo=timezone.utc))
    _hold(tmp_path, "2026-11", "2026-11.01", "2026-12")
    sn.check_id(tmp_path, _codex(), "met", "2026-11.01", now=DEC)


def test_the_refusal_of_other_bytes_names_the_id_to_give(tmp_path):
    _hold(tmp_path, "2026-11")
    assert sn.within_hint(tmp_path, _codex(), "2026-11", now=DEC) == "2026-11.01"
    _hold(tmp_path, "2026-11.01")
    assert sn.within_hint(tmp_path, _codex(), "2026-11", now=DEC) == "2026-11.02"
    assert sn.within_hint(tmp_path, _codex(annotations=True), "2026-11", now=DEC) is None
    assert sn.within_hint(tmp_path, _codex(), "2026-11", now=datetime(2027, 1, 2, tzinfo=timezone.utc)) is None


def test_the_operators_case_end_to_end(isolated_config, tmp_path, corpus_dir, monkeypatch):
    """Records added after the period's snapshot: the default id refuses
    and names `P.01`; `--snapshot P.01` freezes them, linked to P, and the
    step-sister's read takes it as her source's latest."""
    from app.hold import collection as col
    from tests.hold.test_build_and_snapshot import _build, _collection
    from tests.hold.test_later_delta import _revise
    monkeypatch.setattr(shard_mod, "_origin_versions", {})
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=2)
    p = sn.create(root, "gutenberg", log=lambda *_: None)
    period = p.snapshot_id
    shard_dir = col.shard_dir_of(root, "gutenberg")
    uid = _revise(root, corpus_dir, shard_dir, p.shards[0])
    _build(root, corpus_dir, records_per_shard=2)
    with pytest.raises(CodexError, match=rf"`--snapshot {period}\.01`"):
        sn.create(root, "gutenberg", log=lambda *_: None)
    with pytest.raises(CodexError, match="the snapshot before it is"):
        sn.create(root, "gutenberg", snapshot_id=f"{period}.02", log=lambda *_: None)
    within = sn.create(root, "gutenberg", snapshot_id=f"{period}.01", log=lambda *_: None)
    assert within.previous == p.hash
    assert within.delta.to_dict() == {"added": [], "changed": [uid], "tombstoned": []}
    sn.verify_chain([p, within])
    assert seed.snapshot_ids(root, "gutenberg")[-1] == f"{period}.01", "the read's newest"
    assert seed.latest_snapshot(root, "gutenberg").hash == within.hash
    assert chain.delta(root, "gutenberg", period, f"{period}.01")["delta"]["changed"] == [uid]
    # the re-run: identical bytes, nothing to do
    assert sn.create(root, "gutenberg", snapshot_id=f"{period}.01", log=lambda *_: None).hash == within.hash


# ---- walking a chain ------------------------------------------------------

def _tree(tmp_path: Path, *snaps) -> Path:
    d = tmp_path / "shard"
    (d / "snapshots").mkdir(parents=True)
    for s in snaps:
        (d / shard_mod.snapshot_path(s.snapshot_id)).write_bytes(s.canonical())
    return d


def _chain4():
    s1 = snap(snapshot_id="2026-11")
    s2 = snap(snapshot_id="2026-11.01", previous=s1.hash, delta=sn.Delta(("u:2",), (), ()))
    s3 = snap(snapshot_id="2026-11.02", previous=s2.hash, delta=sn.Delta(("u:3",), (), ()))
    s4 = snap(snapshot_id="2026-12", previous=s3.hash, delta=sn.Delta(("u:4",), (), ()))
    return s1, s2, s3, s4


def test_the_delta_walk_goes_through_the_snapshots_within(tmp_path, monkeypatch):
    s1, s2, s3, s4 = _chain4()
    tree = _tree(tmp_path, s1, s2, s3, s4)
    monkeypatch.setattr(chain, "_load", lambda root, name, sid: sn.load(tree / shard_mod.snapshot_path(sid))
                        if (tree / shard_mod.snapshot_path(sid)).is_file() else None)
    assert [s.snapshot_id for s in chain.walk(tmp_path, "met", "2026-11", "2026-12")] == \
        ["2026-11", "2026-11.01", "2026-11.02", "2026-12"]
    assert [d.added for d in annotations_delta.chain(tree, "2026-11", "2026-12")] == [("u:2",), ("u:3",), ("u:4",)]
    assert [d.added for d in annotations_delta.chain(tree, "2026-11.01", "2026-11.02")] == [("u:3",)]


def test_a_snapshot_within_that_is_not_held_is_named_as_the_gap(tmp_path, monkeypatch):
    s1, s2, s3, s4 = _chain4()
    tree = _tree(tmp_path, s1, s2, s4)                 # 2026-11.02 missing
    monkeypatch.setattr(chain, "_load", lambda root, name, sid: sn.load(tree / shard_mod.snapshot_path(sid))
                        if (tree / shard_mod.snapshot_path(sid)).is_file() else None)
    with pytest.raises(CodexError, match="a snapshot within 2026-11 that met does not hold"):
        chain.walk(tmp_path, "met", "2026-11", "2026-12")


# ---- fetching -------------------------------------------------------------

class _Peer:
    """A peer that answers snapshot pulls from what it holds."""

    def __init__(self, *snaps):
        self.held = {s.snapshot_id: s for s in snaps}
        self.asked: list[str | None] = []

    def pull(self, source, what, cid, *, snapshot_id=None, **_):
        self.asked.append(snapshot_id)
        sid = snapshot_id or max(self.held)
        s = self.held.get(sid)
        return [] if s is None else [(shard_mod.snapshot_path(sid), s.canonical())]

    def lie(self, *a):
        raise AssertionError(a)


CODEX = NS(collection_id=snap().collection_id, continues=None, continues_through=None)


def test_a_fetch_walks_back_through_the_snapshots_within(tmp_path):
    s1, s2, s3, s4 = _chain4()
    peer = _Peer(s1, s2, s3, s4)
    got = fetch.pull_snapshots(peer, fetch.Source("http://p"), CODEX)
    assert [g.snapshot.snapshot_id for g in got] == ["2026-12", "2026-11.02", "2026-11.01", "2026-11"]
    assert peer.asked.count("2026-11.01") == 1 and peer.asked.count("2026-11") == 1, "each id asked once"
    # what this peer holds stops the walk, by hash
    peer2 = _Peer(s1, s2, s3, s4)
    got = fetch.pull_snapshots(peer2, fetch.Source("http://p"), CODEX, held={"2026-11.02": s3.hash})
    assert [g.snapshot.snapshot_id for g in got] == ["2026-12"]
    assert peer2.asked == [None]


def test_a_chain_with_no_snapshot_within_asks_nothing_more(tmp_path):
    s1 = snap(snapshot_id="2026-11")
    s2 = snap(snapshot_id="2026-12", previous=s1.hash, shards=())
    peer = _Peer(s1, s2)
    got = fetch.pull_snapshots(peer, fetch.Source("http://p"), CODEX)
    assert [g.snapshot.snapshot_id for g in got] == ["2026-12", "2026-11"]
    assert peer.asked == [None, "2026-11"]


def test_a_daughter_stops_at_her_mothers_snapshot_within(tmp_path):
    mother = snap(snapshot_id="2026-11.01", collection_id="sha256:" + "d" * 64)
    first = snap(snapshot_id="2026-12", previous=mother.hash)
    codex = NS(collection_id=first.collection_id, continues="sha256:" + "d" * 64,
               continues_through="2026-11.01")
    got = fetch.pull_snapshots(_Peer(first), fetch.Source("http://p"), codex)
    assert [g.snapshot.snapshot_id for g in got] == ["2026-12"]


def test_a_pull_answers_only_a_snapshot_id(tmp_path, monkeypatch):
    """The pull names a file by the asker's id: one not of 09 §9.4's form
    answers nothing, whatever it points at."""
    from app.hold import collection as col
    tree = tmp_path / "shard"
    (tree / "snapshots").mkdir(parents=True)
    (tree / "codex.json").write_text("{}")
    monkeypatch.setattr(col, "name_of", lambda root, cid: "met")
    monkeypatch.setattr(col, "read", lambda root, name: NS())
    monkeypatch.setattr(col, "shard_dir_of", lambda root, name: tree)
    monkeypatch.setattr(messages, "withheld", lambda name, codex: (NS(name=name), None))
    assert messages.answer_pull(tmp_path, {"collection_id": "x", "what": "snapshot",
                                           "snapshot_id": "../codex"}) == {"items": []}
    (tree / "snapshots" / "2026-11.01.json").write_text("{}")
    got = messages.answer_pull(tmp_path, {"collection_id": "x", "what": "snapshot", "snapshot_id": "2026-11.01"})
    assert [i["path"] for i in got["items"]] == ["snapshots/2026-11.01.json"]


def test_a_snapshot_within_is_announced_under_its_periods_keys(monkeypatch):
    """A searcher with no Codex probes period ids only (fetch.probe_ids)."""
    from app.share import members as mem
    codex = NS(collection_id="sha256:" + "c" * 64)
    monkeypatch.setattr(seeder, "_lineage_id", lambda c, r: c.collection_id)
    keys = seeder.keys_for(codex, NS(snapshot_id="2026-11.01"), None)
    assert keys[0] == mem.collection_key(codex.collection_id, "2026-11")
    assert "2026-11.01" not in fetch.probe_ids(datetime(2026, 12, 8, tzinfo=ZoneInfo("UTC")))
