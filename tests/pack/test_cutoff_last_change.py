"""A period's cutoff for an origin that REPLACES a record in place and dates
it by its last change (the Met's `metadataDate`, the Louvre's `modified`;
operator, 2026-12-12, "B"). Such a record past the cutoff cannot be left
out, because its state at the cutoff is gone, so the build REFUSES it and
nothing is promoted. A build records its newest record key, so that
`snapshot create` can check the built records belong to the period."""
import shutil
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.engines import collections as collections_mod
from app.store import db
from app.engines import discovery
from app.pack import build as pack_build
from app.pack import cutoff

MET_CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "met" / "corpus"


def test_the_mets_key_is_its_metadata_date_as_a_utc_instant():
    assert cutoff.normalise_instant("2026-11-06T04:53:14.23Z") == "2026-11-06T04:53:14.230000Z"
    assert cutoff.normalise_instant("2026-11-06T00:53:14-04:00") == "2026-11-06T04:53:14.000000Z"
    assert cutoff.normalise_instant("2026-11-06") is None, "no time, no zone: not an instant"
    assert cutoff.normalise_instant("junk") is None and cutoff.normalise_instant(None) is None
    rec = {"extra": {"metadataDate": "2026-11-06T04:53:14.23Z"}}
    assert cutoff.record_key("met", rec) == "2026-11-06T04:53:14.230000Z"


def test_until_is_the_cutoff_instant_for_the_met_and_the_day_before_for_a_day_rule():
    cut = datetime(2027, 1, 1, tzinfo=ZoneInfo("America/New_York"))
    assert cutoff.until_for("met", cut) == "2027-01-01T05:00:00.000000Z"
    assert cutoff.until_for("louvre", datetime(2027, 1, 1, tzinfo=ZoneInfo("Europe/Paris"))) == "2026-12-31"
    assert cutoff.until_for("gutenberg", cut) == "2026-12-31"
    assert cutoff.until_for("wikipedia", cut) is None, "no per-record rule"
    with pytest.raises(ValueError):
        cutoff.until_for("met", datetime(2027, 1, 1))  # noqa: DTZ001 — a naive instant is refused
    assert cutoff.check_until("2027-01-01T05:00:00.000000Z") == "2027-01-01T05:00:00.000000Z"


def test_a_record_changed_after_the_cutoff_is_after_it_one_at_it_is_not():
    until = "2027-01-01T05:00:00.000000Z"
    at = {"extra": {"metadataDate": "2027-01-01T05:00:00Z"}}
    after = {"extra": {"metadataDate": "2027-01-01T05:00:00.001Z"}}
    assert cutoff.excluded("met", at, until) is None
    assert cutoff.excluded("met", after, until).startswith("after cutoff")
    assert "no cutoff date" in cutoff.excluded("met", {"extra": {}}, until)
    louvre = {"extra": {"modified": "2027-01-01"}}
    assert cutoff.excluded("louvre", louvre, "2026-12-31").startswith("after cutoff")
    assert cutoff.excluded("louvre", {"extra": {"modified": "2026-12-31"}}, "2026-12-31") is None
    assert cutoff.refuses("met") and cutoff.refuses("louvre")
    assert not cutoff.refuses("gutenberg") and not cutoff.refuses("pubmed")


def _met(tmp_path: Path):
    corpus = tmp_path / "met-corpus"
    shutil.copytree(MET_CORPUS, corpus)
    d = tmp_path / "met"
    origin = collections_mod.Collection(
        name="met", plugin="met", profile=None, embed_mode_default=None, corpus_dir=corpus,
        manifest_path=d / "manifest.db", fts_dir=d / "fts", lance_dir=d / "lancedb")
    con = db.connect(origin)
    discovery.sync_collection(con, origin)
    con.close()
    return origin


def test_a_met_build_refuses_a_record_changed_after_its_cutoff_and_promotes_nothing(
        isolated_config, tmp_path):
    """The fixture's newest object changed 2026-11-06: a build to October's
    cutoff (2026-11-01 New York) refuses it, naming it and the hold."""
    origin = _met(tmp_path)
    until = cutoff.until_for("met", datetime(2026, 11, 1, tzinfo=ZoneInfo("America/New_York")))
    pack_dir = tmp_path / "packs" / "met-2026-10"
    with pytest.raises(pack_build.BuildError) as e:
        pack_build.build(origin, pack_dir, until=until, sign=False, log=lambda *_: None)
    words = str(e.value)
    assert "met:436535" in words and "cutoff_hold" in words and "Nothing was promoted" in words
    assert not (pack_dir / "manifest.json").exists()


def test_a_met_build_to_a_later_cutoff_keeps_every_record_and_records_the_newest(
        isolated_config, tmp_path):
    origin = _met(tmp_path)
    until = cutoff.until_for("met", datetime(2026, 12, 1, tzinfo=ZoneInfo("America/New_York")))
    pack_dir = tmp_path / "packs" / "met-2026-11"
    r = pack_build.build(origin, pack_dir, until=until, sign=False, log=lambda *_: None)
    assert r.records == 3 and r.skipped == 0
    assert pack_build.staged_until(pack_dir) == until
    assert pack_build.staged_newest(pack_dir) == "2026-11-06T04:53:14.230000Z"


def test_a_build_without_a_cutoff_still_records_its_newest_record(isolated_config, tmp_path):
    """A first snapshot, or one within a period, cuts at the instant it is
    made: no `until`, but `snapshot create` still reads how new it is."""
    origin = _met(tmp_path)
    pack_dir = tmp_path / "packs" / "met-open"
    assert pack_build.build(origin, pack_dir, sign=False, log=lambda *_: None).records == 3
    assert pack_build.staged_until(pack_dir) == ""
    assert pack_build.staged_newest(pack_dir) == "2026-11-06T04:53:14.230000Z"
    assert pack_build.staged_newest(tmp_path / "packs" / "never-built") is None
