"""A PERIOD'S SNAPSHOT OF A RECORD-DATE ORIGIN IS FROZEN ONLY FROM A BUILD
WHOSE RECORDS ARE ALL AT OR BEFORE ITS CUTOFF (06 §6.2; 2026-12-12). Until
then the id only named the build, and a period's snapshot held whatever the
corpus held when it was built. A build records its newest record key;
`snapshot create` reads it and writes nothing when it is past the cutoff or
unknown."""
import sqlite3

import pytest

from app.hold import records as rec
from app.hold import snapshot as sn
from app.hold.codex import CodexError
from app.pack import build as pack_build


def _staging(root):
    from app.hold import collection as col
    return col.dir_of(root, "gutenberg") / rec.STATE / rec.BUILD


def test_a_period_is_refused_from_a_build_newer_than_its_cutoff(isolated_config, tmp_path, corpus_dir,
                                                                 monkeypatch):
    from tests.hold.test_build_and_snapshot import _build, _collection
    from tests.pack.test_cutoff import _stamp_issued
    _stamp_issued(corpus_dir, {10001: "2025-12-01", 10002: "2026-06-30", 10003: "2026-07-01"})
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=2)
    assert pack_build.staged_newest(_staging(root)) == "2026-07-01", "every build records its newest record"
    assert pack_build.staged_undated(_staging(root)) == ""
    monkeypatch.setattr(rec, "build_until", lambda codex, sid: "2026-06-30")
    with pytest.raises(CodexError, match=r"holds a record dated 2026-07-01, after it"):
        sn.create(root, "gutenberg", log=lambda *_: None)
    assert sn.held_ids(_staging(root).parent.parent / "shard") == [], "nothing was written"


def test_a_period_is_refused_from_a_build_that_kept_an_undated_record(isolated_config, tmp_path, corpus_dir,
                                                                       monkeypatch):
    """A build without a cutoff keeps a record with no date; the period's cut
    leaves it out (`cutoff-undated`), so that build is not the period's."""
    from tests.hold.test_build_and_snapshot import _build, _collection
    from tests.pack.test_cutoff import _stamp_issued, undate
    _stamp_issued(corpus_dir, {10001: "2025-12-01", 10002: "2026-01-30"})
    undate(corpus_dir, 10003)
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=2)
    assert pack_build.staged_newest(_staging(root)) == "2026-01-30"
    assert pack_build.staged_undated(_staging(root)) == "gutenberg:10003"
    monkeypatch.setattr(rec, "build_until", lambda codex, sid: "2026-06-30")
    with pytest.raises(CodexError, match=r"kept gutenberg:10003, which has no cutoff date"):
        sn.create(root, "gutenberg", log=lambda *_: None)
    assert sn.held_ids(_staging(root).parent.parent / "shard") == [], "nothing was written"


def test_a_build_cut_at_another_instant_is_not_this_snapshot(isolated_config, tmp_path, corpus_dir, monkeypatch):
    """A build cut at one period's cutoff left out what a later snapshot holds."""
    from tests.hold.test_build_and_snapshot import _build, _collection
    from tests.pack.test_cutoff import _stamp_issued
    _stamp_issued(corpus_dir, {10001: "2025-12-01", 10002: "2026-06-30", 10003: "2026-07-01"})
    root = _collection(tmp_path)
    monkeypatch.setattr(rec, "build_until", lambda codex, sid: "2026-06-30" if sid == "2026-07" else None)
    _build(root, corpus_dir, snapshot_id="2026-07", records_per_shard=2)
    assert pack_build.staged_until(_staging(root)) == "2026-06-30"
    with pytest.raises(CodexError, match=r"was cut at 2026-06-30, and snapshot 2026-08 is cut at the instant"):
        sn.create(root, "gutenberg", snapshot_id="2026-08", log=lambda *_: None)
    assert sn.held_ids(_staging(root).parent.parent / "shard") == []


def test_a_build_that_does_not_say_how_new_it_is_is_built_again_first(isolated_config, tmp_path, corpus_dir,
                                                                      monkeypatch):
    from tests.hold.test_build_and_snapshot import _build, _collection
    root = _collection(tmp_path)
    _build(root, corpus_dir, records_per_shard=2)
    b = sqlite3.connect(_staging(root) / ".build" / "build.db")
    b.execute("DELETE FROM meta WHERE key IN (?, ?)", (pack_build.NEWEST_KEY, pack_build.UNDATED_KEY))
    b.commit()
    b.close()
    monkeypatch.setattr(rec, "build_until", lambda codex, sid: "2999-12-31")
    with pytest.raises(CodexError, match="does not say how new its records are"):
        sn.create(root, "gutenberg", log=lambda *_: None)


def test_build_until_names_a_period_cutoff_only_for_a_record_date_rule():
    from tests.acquire.test_cutoff_hold import MET
    from tests.hold.conftest import pubmed
    assert rec.build_until(MET, "2026-12") == "2027-01-01T05:00:00.000000Z"
    assert rec.build_until(MET, "2026-12.01") is None, "cut at the instant it is made"
    assert rec.build_until(MET, None) is None
    assert rec.build_until(pubmed(), "2026-12") is None, "update files are cut by what is fetched"
