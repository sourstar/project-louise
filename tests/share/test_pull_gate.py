"""tests/share/test_pull_gate.py — what a peer hands out of a collection is
decided by ONE resolution, `seeder.refusal` (04 §4.2, §4.3, §4.4; invariant
9). Found 2026-12-11: a pull for a part patch — the part's own record or
figure lines — was answered whatever the sharer's acknowledgement of the
terms, its `share` flag or its `--slices/--kinds` narrowing; and the digest
named the members of a collection whose terms this peer had not
acknowledged, which the seeder withholds."""
from dataclasses import replace

import pytest

from app.engines import collections as collections_mod
from app.engines import licensing
from app.store import platform_config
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


def _attested(node, c, codex) -> None:  # noqa: F811
    """One attestation held for the collection, as a check leaves it."""
    from app.hold import envelope as env
    from app.hold.codex import canonical_json
    from tests.share.test_messages import PEER, PEER_KEY
    d = node / c.name / "state" / "attestations" / shard_mod._hex(codex.collection_id)
    d.mkdir(parents=True, exist_ok=True)
    body = {"kind": "louise-attestation", "version": 1, "key": PEER_KEY, "time": "2026-10-01T00:00:00Z",
            "check": "roots", "result": "pass", "n": 0}
    (d / f"{'ab' * 16}00.json").write_bytes(canonical_json(env.sign(env.ATTESTATION, body, PEER)))


def _not_in_use(monkeypatch, c):
    from app.hold import copy_state
    monkeypatch.setattr(copy_state, "of", lambda collection: copy_state.CopyState(
        copy_state.QUARANTINE, ("its roots are not checked yet",), copy_state.ORIGIN_PASSED, True))


def _no_file(monkeypatch, c):
    monkeypatch.setattr(collections_mod, "by_name", lambda name: None)
    monkeypatch.setattr(collections_mod, "load_annotations", list)
    monkeypatch.setattr(collections_mod, "load_offline", list)


@pytest.mark.parametrize("what", ["codex", "snapshot", "attestations"])
@pytest.mark.parametrize("change", [
    lambda m, c: _as(m, replace(c, share=False)),
    lambda m, c: m.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING),
    _not_in_use,
    _no_file,
], ids=["share-off", "terms-not-acknowledged", "copy-not-in-use", "no-file-names-it"])
def test_no_pull_is_answered_for_a_collection_this_peer_does_not_give(node, monkeypatch, what, change):  # noqa: F811
    """THE SAME RESOLUTION AS THE DIGEST, THE SEEDER AND THE PATCH (found
    2026-12-18): a neighbour that named the id was given the Codex, the
    snapshot — its parts, their roots, every uid of its delta — and the
    attestations of a collection whose file says `share = false`, and of one
    whose terms this peer never acknowledged. The answer is the one a
    collection not held gets."""
    c, codex, *_ = a_shared_collection(node, monkeypatch)
    _attested(node, c, codex)
    body = {"what": what, "collection_id": codex.collection_id, "snapshot_id": None, "since": None}
    assert messages.answer_pull(node, body)["items"], "shared from here: answered"
    change(monkeypatch, c)
    assert messages.answer_pull(node, body) == {"items": []}


def test_a_share_that_cannot_be_read_answers_nothing(node, monkeypatch):  # noqa: F811
    c, codex, *_ = a_shared_collection(node, monkeypatch)

    def broken(collection, member_name=None):
        raise OSError("the collection's file cannot be read")
    monkeypatch.setattr(seeder, "refusal", broken)
    for what in ("codex", "snapshot", "attestations"):
        assert messages.answer_pull(node, {"what": what, "collection_id": codex.collection_id,
                                           "snapshot_id": None, "since": None}) == {"items": []}


def test_what_the_digest_names_a_pull_answers_and_nothing_else(node, monkeypatch):  # noqa: F811
    """04 §4.2: "announcing what you do not serve would be a lie" — and the
    other way round, answering what is not announced gives what was
    withheld."""
    c, codex, *_ = a_shared_collection(node, monkeypatch)
    body = {"what": "codex", "collection_id": codex.collection_id}
    for change in (None, lambda: _as(monkeypatch, replace(c, share=False))):
        if change is not None:
            change()
        held = collections_mod.by_name(c.name)
        named = [e["collection_id"] for e in gossip.entries(node, [held])]
        answered = bool(messages.answer_pull(node, body)["items"])
        assert answered == (named == [codex.collection_id])


def test_the_digest_does_not_name_a_collection_whose_terms_are_not_acknowledged(node, monkeypatch):  # noqa: F811
    """The seeder withholds it (app/acquire/seeding.py), so naming its
    members would be a lie (04 §4.2)."""
    c, codex, *_ = a_shared_collection(node, monkeypatch)
    assert [e["collection_id"] for e in gossip.entries(node, [c])] == [codex.collection_id]
    monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING)
    assert gossip.entries(node, [c]) == []


def test_the_seeder_neither_publishes_nor_announces_a_collection_whose_terms_are_not_acknowledged(
        node, monkeypatch):  # noqa: F811
    """Found 2026-12-18: its torrents were hashed and its keys announced
    through the DHT — one announce in the probe — while the digest named
    nothing of it, the live set withheld the torrents and a pull answered
    nothing: a searcher led to a peer that gives it nothing (04 §4.2)."""
    from app.store import db
    from tests.share.test_seeder import FakeSession, quiet_sessions
    c, codex, *_ = a_shared_collection(node, monkeypatch)
    quiet_sessions(monkeypatch)
    monkeypatch.setattr(seeder, "_last_announce", {})
    monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING)
    con = db.connect(c)
    s = FakeSession()
    got = seeder.sync([c], {c.name: con}, con, "running", session=s, port=30042)
    assert (got["published"], got["announced"], got["swarm"], s.calls) == ([], 0, 0, [])
    assert seeder.served(con) is None, "nothing was hashed for it"


def test_a_collection_served_whose_terms_stop_being_acknowledged_is_unpublished(node, monkeypatch):  # noqa: F811
    """An acknowledgement is of a text, by its hash (04 §4.4): terms that
    change leave the collection shared in its file and not acknowledged."""
    from app.store import db
    from tests.share.test_seeder import FakeSession, quiet_sessions
    c, codex, *_ = a_shared_collection(node, monkeypatch)
    quiet_sessions(monkeypatch)
    monkeypatch.setattr(seeder, "_last_announce", {})
    con = db.connect(c)
    s = FakeSession()
    got = seeder.sync([c], {c.name: con}, con, "running", session=s, port=30042)
    assert got["published"] == [c.name] and got["announced"] == 1
    monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING)
    monkeypatch.setattr(seeder, "_last_announce", {})
    got = seeder.sync([c], {c.name: con}, con, "running", session=s, port=30042)
    assert got["unpublished"] == [c.name] and got["announced"] == 0 and len(s.calls) == 1


def test_a_gate_that_fails_publishes_nothing(node, monkeypatch):  # noqa: F811
    from app.store import db
    from tests.share.test_seeder import FakeSession, quiet_sessions
    c, codex, *_ = a_shared_collection(node, monkeypatch)
    quiet_sessions(monkeypatch)
    monkeypatch.setattr(seeder, "_last_announce", {})

    def broken(c, *a, **k):
        raise OSError("terms unreadable")
    monkeypatch.setattr(licensing, "state_for", broken)
    con = db.connect(c)
    s = FakeSession()
    got = seeder.sync([c], {c.name: con}, con, "running", session=s, port=30042)
    assert (got["published"], got["announced"], s.calls) == ([], 0, [])


def test_the_refusal_says_why(node, monkeypatch):  # noqa: F811
    c, *_ = a_shared_collection(node, monkeypatch)
    assert seeder.refusal(c) is None and seeder.refusal(c, f"records-{SLICE}") is None
    assert "share" in seeder.refusal(replace(c, share=False))
    assert "narrowed out" in seeder.refusal(replace(c, share_slices=("year=1999",)), f"records-{SLICE}")
    assert seeder.refusal(replace(c, share_slices=("year=1999",)), "terms") is None, \
        "a whole-collection member is always served"
    monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING)
    assert "acknowledged" in seeder.refusal(c)
