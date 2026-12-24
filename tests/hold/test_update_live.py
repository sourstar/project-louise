"""THE LIVE CHAIN of the update pass (app/hold/update.py; operator,
2026-12-12: "B, build the fixes and the weekly snapshots"). A Met-like
collection has no run to fetch: its pass freezes the period that closed,
then a snapshot within the next period every week when records changed. A
period whose build meets a record changed after its cutoff is recorded
MISSED, never retried."""
from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.hold import update, update_state
from app.pack import build as pack_build
from tests.acquire.test_cutoff_hold import MET

NY = ZoneInfo("America/New_York")
#: 2026-11's cutoff: 00:00 on 2026-12-01 in New York
CUT_11 = datetime(2026, 12, 1, tzinfo=NY)


def _hold(root: Path, *ids: str, made: datetime | None = None) -> Path:
    snaps = root / "met" / "shard" / "snapshots"
    snaps.mkdir(parents=True, exist_ok=True)
    for sid in ids:
        p = snaps / f"{sid}.json"
        p.write_text("{}")
        if made is not None:
            os.utime(p, (made.timestamp(), made.timestamp()))
    return snaps.parent


def test_the_met_is_updated_by_the_live_chain():
    assert update.live(MET)
    assert update.not_updated(MET) is None


def test_no_snapshot_held_nothing_due(tmp_path):
    sid, why = update.live_target(tmp_path, "met", MET, now=CUT_11 + timedelta(hours=1))
    assert sid is None and "no snapshot yet" in why


def test_the_closed_period_is_due_after_its_cutoff(tmp_path):
    _hold(tmp_path, "2026-10", made=CUT_11 - timedelta(days=3))
    assert update.live_target(tmp_path, "met", MET, now=CUT_11 - timedelta(minutes=1))[0] is None
    sid, why = update.live_target(tmp_path, "met", MET, now=CUT_11 + timedelta(minutes=1))
    assert sid == "2026-11" and "2026-11 closed at 2026-12-01 00:00 America/New_York" in why


def test_a_snapshot_within_the_period_every_week(tmp_path):
    _hold(tmp_path, "2026-10", "2026-11", made=CUT_11 + timedelta(hours=20))
    sid, why = update.live_target(tmp_path, "met", MET, now=CUT_11 + timedelta(days=6))
    assert sid is None and "the next snapshot within 2026-12 after 2026-12-08 20:00 America/New_York" in why
    sid, why = update.live_target(tmp_path, "met", MET, now=CUT_11 + timedelta(days=8))
    assert sid == "2026-11.01" and "7 days since 2026-11" in why
    _hold(tmp_path, "2026-11.01", made=CUT_11 + timedelta(days=8))
    assert update.live_target(tmp_path, "met", MET, now=CUT_11 + timedelta(days=16))[0] == "2026-11.02"
    jan = datetime(2027, 1, 1, 0, 1, tzinfo=NY)
    assert update.live_target(tmp_path, "met", MET, now=jan)[0] == "2026-12", "the period first"


def test_a_pass_that_found_nothing_changed_waits_another_week(tmp_path):
    _hold(tmp_path, "2026-11", made=CUT_11 + timedelta(hours=20))
    looked = CUT_11 + timedelta(days=8)
    mk = {"chain": "live", "step": "done",
          "finished": looked.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    assert update.live_target(tmp_path, "met", MET, now=looked + timedelta(days=1), mk=mk)[0] is None
    assert update.live_target(tmp_path, "met", MET, now=looked + timedelta(days=7), mk=mk)[0] == "2026-11.01"


def test_a_missed_period_is_not_asked_again_the_next_one_follows(tmp_path):
    _hold(tmp_path, "2026-10")
    mk = {"chain": "live", "step": "done", "missed": {"period": "2026-11", "says": "a record changed"}}
    sid, why = update.live_target(tmp_path, "met", MET, now=CUT_11 + timedelta(days=2), mk=mk)
    assert sid is None and "2026-11 was missed" in why and "the next snapshot is 2026-12" in why
    jan = datetime(2027, 1, 1, 0, 1, tzinfo=NY)
    assert update.live_target(tmp_path, "met", MET, now=jan, mk=mk)[0] == "2026-12"


def test_the_keeper_goes_straight_to_the_records_so_it_pauses_the_collection(tmp_path):
    _hold(tmp_path, "2026-10", made=CUT_11 - timedelta(days=3))
    nxt = update.next_step(tmp_path, "met", MET, now=CUT_11 + timedelta(minutes=1))
    assert nxt.step == "records" and nxt.step in update.LOCKED and "snapshot 2026-11" in nxt.why
    assert update.next_step(tmp_path, "met", MET, now=CUT_11 - timedelta(days=1)).step is None


# ---- the chain, its build and its snapshot faked --------------------------

class _Chain:
    def __init__(self, root: Path, monkeypatch, now: datetime) -> None:
        from app.hold import equivalence
        from app.hold import records as rec
        from app.hold import snapshot as sn
        self.root, self.now = root, now
        self.built: list[str] = []
        self.created: list[str] = []
        self.build_error: Exception | None = None
        self.staging = root / "met" / rec.STATE / rec.BUILD
        monkeypatch.setattr(equivalence, "require_reference", lambda *a, **k: None)

        def build(root_, name, *, snapshot_id, **kw):
            self.built.append(snapshot_id)
            (self.staging / ".build").mkdir(parents=True, exist_ok=True)
            if self.build_error is not None:
                raise self.build_error
            return SimpleNamespace(records=3, shards=1, skipped=0, interrupted=False)

        def create(root_, name, *, snapshot_id, **kw):
            self.created.append(snapshot_id)
            _hold(root, snapshot_id)
            return SimpleNamespace(snapshot_id=snapshot_id, origin_run=None, shards=[], records=3, hash="h",
                                   delta=SimpleNamespace(added=[1], changed=[], tombstoned=[]))
        monkeypatch.setattr(rec, "build", build)
        monkeypatch.setattr(sn, "create", create)
        monkeypatch.setattr(sn, "_previous", lambda *a, **k: None)
        monkeypatch.setattr(sn, "reissued", lambda prev, snap: [])

    def run(self) -> update.Outcome:
        ctx = update._Ctx(root=self.root, name="met", codex=MET, spec=None, hook=None,
                          collection=SimpleNamespace(corpus_dir=self.root / "corpus"), now=self.now,
                          stop=threading.Event(), log=lambda m: None, fetch_records=None, fetch_runs=None)
        try:
            return update._run(ctx, retry=False)
        finally:
            ctx.release_lock()


def test_the_period_is_built_to_its_cutoff_and_frozen(tmp_path, monkeypatch):
    _hold(tmp_path, "2026-10")
    chain = _Chain(tmp_path, monkeypatch, CUT_11 + timedelta(hours=20))
    out = chain.run()
    assert out.exit == update.EXIT_DONE, out
    assert chain.built == ["2026-11"] and chain.created == ["2026-11"]
    mk = update_state.read(tmp_path, "met")
    assert mk["chain"] == "live" and mk["step"] == "done" and mk["snapshot_kind"] == "period"
    assert list(mk["steps"]) == ["due", "records", "snapshot"], "no fetch, run, embed or old-run"
    assert update.describe(tmp_path, "met", MET)["says"].startswith("snapshot 2026-11: made, 1 records changed")


def test_a_record_past_the_cutoff_misses_the_period_and_it_is_not_retried(tmp_path, monkeypatch):
    _hold(tmp_path, "2026-10")
    chain = _Chain(tmp_path, monkeypatch, CUT_11 + timedelta(hours=20))
    chain.build_error = pack_build.PastCutoff("met:1: after cutoff")
    out = chain.run()
    assert out.exit == update.EXIT_DONE and chain.created == []
    mk = update_state.read(tmp_path, "met")
    assert mk["step"] == "done" and mk["missed"]["period"] == "2026-11"
    assert not (chain.staging / ".build").exists(), "the refused build is cleared"
    assert "MISSED" in update.describe(tmp_path, "met", MET)["says"]
    assert update.next_step(tmp_path, "met", MET, now=CUT_11 + timedelta(days=1)).step is None


def test_any_other_build_failure_is_counted_and_retried(tmp_path, monkeypatch):
    _hold(tmp_path, "2026-10")
    chain = _Chain(tmp_path, monkeypatch, CUT_11 + timedelta(hours=20))
    chain.build_error = pack_build.BuildError("a part could not be written")
    assert chain.run().exit == update.EXIT_FAILED
    assert update_state.read(tmp_path, "met")["failure"]["step"] == "records"


def test_a_snapshot_within_the_period_is_not_made_when_nothing_changed(tmp_path, monkeypatch):
    _hold(tmp_path, "2026-11", made=CUT_11 + timedelta(hours=20))
    chain = _Chain(tmp_path, monkeypatch, CUT_11 + timedelta(days=8))
    monkeypatch.setattr(update, "_live_unchanged", lambda ctx: "2026-11")
    assert chain.run().exit == update.EXIT_DONE
    assert chain.built == ["2026-11.01"] and chain.created == []
    assert not (chain.staging / ".build").exists(), "a later build plans afresh"
    mk = update_state.read(tmp_path, "met")
    assert mk["steps"]["snapshot"]["counts"] == {"unchanged": "2026-11"}
    assert "nothing changed since 2026-11" in update.describe(tmp_path, "met", MET)["says"]
    later = datetime.strptime(mk["finished"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert update.live_target(tmp_path, "met", MET, now=later + timedelta(days=1), mk=mk)[0] is None


def test_a_snapshot_within_the_period_is_made_when_records_changed(tmp_path, monkeypatch):
    _hold(tmp_path, "2026-11", made=CUT_11 + timedelta(hours=20))
    chain = _Chain(tmp_path, monkeypatch, CUT_11 + timedelta(days=8))
    monkeypatch.setattr(update, "_live_unchanged", lambda ctx: None)
    assert chain.run().exit == update.EXIT_DONE
    assert chain.created == ["2026-11.01"]
    assert update_state.read(tmp_path, "met")["snapshot_kind"] == "within"


def test_unchanged_compares_the_staged_parts_with_the_newest_snapshots(tmp_path, monkeypatch):
    import sqlite3

    from app.hold import records as rec
    from app.hold import snapshot as sn
    _hold(tmp_path, "2026-11")
    db = tmp_path / "met" / rec.STATE / rec.BUILD / ".build" / "build.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE shards(slice TEXT, n INTEGER, root TEXT)")
    con.executemany("INSERT INTO shards VALUES(?,?,?)", [("all", 1, "r1"), ("all", 2, "r2")])
    con.commit()
    con.close()
    held = [SimpleNamespace(slice="all", n=1, root="r1"), SimpleNamespace(slice="all", n=2, root="r2")]
    monkeypatch.setattr(sn, "load", lambda p: SimpleNamespace(shards=held))
    ctx = SimpleNamespace(root=tmp_path, name="met")
    assert update._live_unchanged(ctx) == "2026-11"
    held[1] = SimpleNamespace(slice="all", n=2, root="r2-before")
    assert update._live_unchanged(ctx) is None


def test_the_dry_run_names_the_snapshot_and_writes_nothing(tmp_path):
    _hold(tmp_path, "2026-10")
    ctx = update._Ctx(root=tmp_path, name="met", codex=MET, spec=None, hook=None, collection=None,
                      now=CUT_11 + timedelta(hours=1), stop=threading.Event(), log=lambda m: None,
                      fetch_records=None, fetch_runs=None)
    out = update._dry_run(ctx)
    assert out.state == "dry-run" and out.period == "2026-11" and "snapshot 2026-11" in out.says
    assert update_state.read(tmp_path, "met") is None


@pytest.mark.parametrize("plugin", ["gutenberg", "wikipedia"])
def test_no_other_collection_takes_the_live_chain(plugin):
    other = SimpleNamespace(plugin=plugin, update=MET.update,
                            origin=SimpleNamespace(cutoff_rule="record-date", clock="UTC"))
    assert not update.live(other)


# ---- THE CORPUS AHEAD (docs/notes/images-follow-text.md F1, F2; operator, 2026-12-24: "I want that a
# scanning finds all the images left behind") ---------------------------------------------------------

def _hold_records(root: Path, sid: str, records: int, made: datetime) -> None:
    import json
    snaps = root / "met" / "shard" / "snapshots"
    snaps.mkdir(parents=True, exist_ok=True)
    p = snaps / f"{sid}.json"
    p.write_text(json.dumps({"records": records}))
    os.utime(p, (made.timestamp(), made.timestamp()))


def test_a_corpus_ahead_of_its_snapshot_makes_one_within_a_night_not_a_week(tmp_path):
    made = CUT_11 + timedelta(hours=20)
    _hold_records(tmp_path, "2026-11", 15_244, made)
    # within the day: not yet (UPDATE_FOLLOW_EVERY_S), and it says why it will
    sid, why = update.live_target(tmp_path, "met", MET, now=made + timedelta(hours=12), corpus=500_693)
    assert sid is None and "the corpus holds 500,693 documents, snapshot 2026-11 15,244" in why
    sid, why = update.live_target(tmp_path, "met", MET, now=made + timedelta(days=1, minutes=1), corpus=500_693)
    assert sid == "2026-11.01" and "the corpus holds 500,693 documents" in why
    # the corpus no larger than the snapshot: the week, as before
    assert update.live_target(tmp_path, "met", MET, now=made + timedelta(days=2), corpus=15_244)[0] is None


def test_a_count_the_last_build_was_made_beside_is_not_ahead_so_no_build_every_night(tmp_path):
    made = CUT_11 + timedelta(hours=20)
    _hold_records(tmp_path, "2026-11", 15_244, made)
    mk = {"chain": "live", "step": "done", "finished": made.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "steps": {"snapshot": {"counts": {"unchanged": "2026-11", "corpus_docs": 15_300}}}}
    # 56 documents that have no record (an error, say): the build saw them, nothing is ahead
    assert update.live_target(tmp_path, "met", MET, now=made + timedelta(days=2), mk=mk, corpus=15_300)[0] is None
    # the corpus moved since that build: ahead again
    sid, why = update.live_target(tmp_path, "met", MET, now=made + timedelta(days=2), mk=mk, corpus=15_400)
    assert sid == "2026-11.01" and "15,300 when snapshot 2026-11 was built" in why


def test_the_build_records_the_count_it_was_made_beside(tmp_path, monkeypatch):
    _hold(tmp_path, "2026-11", made=CUT_11 + timedelta(hours=20))
    chain = _Chain(tmp_path, monkeypatch, CUT_11 + timedelta(days=8))
    monkeypatch.setattr(update, "_live_unchanged", lambda ctx: "2026-11")
    monkeypatch.setattr(update, "corpus_docs", lambda root, name, codex: 1234)
    assert chain.run().exit == update.EXIT_DONE
    mk = update_state.read(tmp_path, "met")
    assert mk["steps"]["records"]["counts"]["corpus_docs"] == 1234
    assert mk["steps"]["snapshot"]["counts"] == {"unchanged": "2026-11", "corpus_docs": 1234}
    assert update._last_of(mk)["counts"]["corpus_docs"] == 1234


def test_no_stored_count_is_the_week_alone(tmp_path):
    made = CUT_11 + timedelta(hours=20)
    _hold_records(tmp_path, "2026-11", 15_244, made)
    assert update.corpus_docs(tmp_path, "met", MET) is None
    assert update.live_target(tmp_path, "met", MET, now=made + timedelta(days=2))[0] is None
