"""A snapshot that lists no figures container its SHARD holds (EUR-Lex5 and
eurlex5-nemo-1024, 2026-12-17: "0 distinct image(s)").

Until 32fd6019 (2026-12-11) `_figures_shards` listed containers for
`record_line` 2 only, so a line-3 snapshot (EUR-Lex at parser 6) listed
none: its images counted 0, no peer could fetch one, and the figures check
passed. The snapshot here is the real one with its figures list emptied —
exactly what such an older snapshot holds.
"""
import dataclasses
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.hold import check as chk, collection as col, figure_embed as fe, \
    shard as shard_mod, snapshot as snap
from app.hold.codex import CodexError
from tests.hold.test_figures_end_to_end import (  # noqa: F401 — fixtures
    SEED, plates_corpus, plates_shard)


def _older(snapshot):
    """The snapshot as one made before 32fd6019 left it: no figures list."""
    return dataclasses.replace(snapshot, figures=())


def _ctx(root, codex, snapshot):
    return chk.Ctx(root=root, name="plates", codex=codex, snapshot=snapshot, seed=SEED)


def _shard_dir(root):
    return col.shard_dir_of(Path(root), "plates")


def test_a_snapshot_that_lists_its_containers_has_none_unlisted(plates_shard):
    root, snapshot, codex = plates_shard
    assert snapshot.figures, "the fixture's snapshot lists its containers"
    assert snap.figures_unlisted(_shard_dir(root), codex, snapshot) == []


def test_an_older_snapshot_names_every_part_whose_container_the_shard_holds(plates_shard):
    root, snapshot, codex = plates_shard
    parts = snap.figures_unlisted(_shard_dir(root), codex, _older(snapshot))
    assert parts == [f"{s.slice}/{s.n:05d}" for s in snapshot.shards]
    said = snap.unlisted_said("plates", _shard_dir(root), codex, _older(snapshot), parts)
    assert "lists no figures container" in said and parts[0] in said
    assert "louise hold snapshot create plates" in said


def test_nothing_is_unlisted_for_line_1_or_for_origin_only_figures(plates_shard, monkeypatch):
    root, snapshot, codex = plates_shard
    assert snap.figures_unlisted(_shard_dir(root), dataclasses.replace(codex, record_line=1),
                                 _older(snapshot)) == []
    from app.rage import origin_only
    monkeypatch.setattr(origin_only, "marked", lambda c: ("figures",))
    assert not origin_only.figures_listed(codex)
    assert snap.figures_unlisted(_shard_dir(root), codex, _older(snapshot)) == []


def test_the_figures_check_FAILS_a_snapshot_that_lists_no_container(plates_shard):
    root, snapshot, codex = plates_shard
    assert chk.check_figures(_ctx(root, codex, snapshot)).result == chk.PASS
    out = chk.check_figures(_ctx(root, codex, _older(snapshot)))
    assert out.result == chk.FAIL, out.why
    assert any("lists no container" in f for f in out.detail["failed"])


def test_a_peer_holding_no_container_still_finds_the_hole(plates_shard):
    """On a peer spared the images, named N and held 0 passed as "spared":
    the records say what the snapshot should list."""
    root, snapshot, codex = plates_shard
    for s in snapshot.shards:
        (_shard_dir(root) / shard_mod.figures_path(s.slice, s.n)).unlink()
    assert chk.check_figures(_ctx(root, codex, snapshot)).result == chk.PASS
    assert chk.check_figures(_ctx(root, codex, _older(snapshot))).result == chk.FAIL


def test_an_origin_only_collection_is_never_failed_for_listing_none(plates_shard, monkeypatch):
    root, snapshot, codex = plates_shard
    from app.rage import origin_only
    monkeypatch.setattr(origin_only, "marked", lambda c: ("figures",))
    out = chk.check_figures(_ctx(root, codex, _older(snapshot)))
    assert out.result == chk.PASS, out.why


def test_the_dry_run_refuses_to_count_0_from_such_a_snapshot(plates_shard, monkeypatch, capsys):
    """The card's row is never written from the hole, and the reason names
    the command that makes the snapshot listing them (RULE 2)."""
    from app.surfaces import louise
    root, snapshot, codex = plates_shard
    monkeypatch.setattr(louise, "_latest_snapshot", lambda r, n, sid=None: _older(snapshot))
    a = SimpleNamespace(root=root, collection="plates", shard=None, slice=None, snapshot=None,
                        dry_run=True)
    before = fe.read_progress(root, "plates")
    with pytest.raises(CodexError, match="lists no figures container") as e:
        louise._figures_count_only(a, "plates", codex)
    assert "louise hold snapshot create plates" in str(e.value)
    assert "would embed" not in capsys.readouterr().out
    assert fe.read_progress(root, "plates") == before, "no 0 written over the card's count"

    monkeypatch.setattr(louise, "_latest_snapshot", lambda r, n, sid=None: snapshot)
    assert louise._figures_count_only(a, "plates", codex) == 0
    assert fe.read_progress(root, "plates")["held"]["plates"] == fe.plates_of(snapshot) == 3
