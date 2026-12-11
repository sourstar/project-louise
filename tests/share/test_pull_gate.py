"""tests/share/test_pull_gate.py — what a peer hands out of a collection is
decided by ONE resolution, `seeder.refusal` (04 §4.2, §4.3, §4.4; invariant
9). Found 2026-12-11: a pull for a part patch — the part's own record or
figure lines — was answered whatever the sharer's acknowledgement of the
terms, its `share` flag or its `--slices/--kinds` narrowing; and the digest
named the members of a collection whose terms this peer had not
acknowledged, which the seeder withholds."""
from dataclasses import replace

import pytest

from app import collections as collections_mod
from app import licensing, platform_config
from app.hold import shard as shard_mod
from app.hold import snapshot as sn
from app.share import gossip, messages, patch, seeder
from tests.deposit.test_deposit_identity import node  # noqa: F401
from tests.share.test_patch import part, rec
from tests.share.test_seeder import SLICE, a_shared_collection


def _patch_pull(node, monkeypatch):  # noqa: F811
    """A shared collection whose snapshot lists part 1, and the body of a
    patch pull for it from an older version of that part."""
    c, codex, snap, d, _ = a_shared_collection(node, monkeypatch)
    path = d / f"records/{SLICE}/00001.jsonl.zst"
    part(path, [rec(1), rec(2, "revised")])
    entry = snap.shards[0]
    snap2 = sn.Snapshot(collection_id=snap.collection_id, snapshot_id="2026-08", previous=None,
                        shards=(sn.Shard(slice=entry.slice, n=1, root=shard_mod.pieces_root_of(path),
                                         records_root=entry.records_root, first_id=entry.first_id,
                                         last_id=entry.last_id, records=2, chunks=4,
                                         chunks_root=entry.chunks_root, tokens=entry.tokens,
                                         bytes=path.stat().st_size), snap.shards[1]),
                        delta=snap.delta, files={})
    (d / "snapshots" / "2026-08.json").write_bytes(snap2.canonical())
    monkeypatch.setattr(platform_config, "load", lambda: platform_config.PlatformConfig())
    old = part(node / "old.jsonl.zst", [rec(1), rec(2)])
    body = {"what": "patch", "collection_id": codex.collection_id, "snapshot_id": "2026-08",
            "part": f"{SLICE}/00001", "have": patch.have_of(old)}
    return c, body


def _as(monkeypatch, c):
    """The node's own file for `c` says what `c` says."""
    real = collections_mod.by_name
    monkeypatch.setattr(collections_mod, "by_name", lambda name: c if name == c.name else real(name))


def test_a_patch_is_answered_where_the_part_is_served(node, monkeypatch):  # noqa: F811
    _, body = _patch_pull(node, monkeypatch)
    assert [i["path"] for i in messages.answer_pull(node, body)["items"]] == [f"patch/{SLICE}/00001.json.gz"]


def test_no_patch_without_this_peers_acknowledgement_of_the_terms(node, monkeypatch):  # noqa: F811
    """04 §4.4: "a sharer without one does not announce or serve the gated
    members" — and a patch carries the part's own lines."""
    c, body = _patch_pull(node, monkeypatch)
    monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING)
    assert messages.answer_pull(node, body) == {"items": []}
    assert not (node / c.name / "state" / "patches").exists(), "nothing was made for the asker"


def test_a_gate_that_fails_withholds_the_patch(node, monkeypatch):  # noqa: F811
    _, body = _patch_pull(node, monkeypatch)

    def broken(c, *a, **k):
        raise OSError("terms unreadable")
    monkeypatch.setattr(licensing, "state_for", broken)
    assert messages.answer_pull(node, body) == {"items": []}


@pytest.mark.parametrize("change", [
    lambda c: replace(c, share=False),
    lambda c: replace(c, share_slices=("year=1999",)),
    lambda c: replace(c, share_kinds=("vectors",)),
], ids=["share-off", "slice-narrowed-out", "kind-narrowed-out"])
def test_no_patch_for_a_part_the_seeder_does_not_serve(node, monkeypatch, change):  # noqa: F811
    c, body = _patch_pull(node, monkeypatch)
    _as(monkeypatch, change(c))
    assert messages.answer_pull(node, body) == {"items": []}


def test_no_patch_for_a_collection_this_node_does_not_share(node, monkeypatch):  # noqa: F811
    """A SHARD on disk with no collection file naming it — a LOCKED or
    retired one — answers nothing."""
    c, body = _patch_pull(node, monkeypatch)
    monkeypatch.setattr(collections_mod, "by_name", lambda name: None)
    monkeypatch.setattr(collections_mod, "load_annotations", list)
    monkeypatch.setattr(collections_mod, "load_offline", lambda: [replace(c, locked=True)])
    assert messages.answer_pull(node, body) == {"items": []}


def test_the_digest_does_not_name_a_collection_whose_terms_are_not_acknowledged(node, monkeypatch):  # noqa: F811
    """The seeder withholds it (app/acquire/seeding.py), so naming its
    members would be a lie (04 §4.2)."""
    c, codex, *_ = a_shared_collection(node, monkeypatch)
    assert [e["collection_id"] for e in gossip.entries(node, [c])] == [codex.collection_id]
    monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING)
    assert gossip.entries(node, [c]) == []


def test_the_refusal_says_why(node, monkeypatch):  # noqa: F811
    c, *_ = a_shared_collection(node, monkeypatch)
    assert seeder.refusal(c) is None and seeder.refusal(c, f"records-{SLICE}") is None
    assert "share" in seeder.refusal(replace(c, share=False))
    assert "narrowed out" in seeder.refusal(replace(c, share_slices=("year=1999",)), f"records-{SLICE}")
    assert seeder.refusal(replace(c, share_slices=("year=1999",)), "terms") is None, \
        "a whole-collection member is always served"
    monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING)
    assert "acknowledged" in seeder.refusal(c)
