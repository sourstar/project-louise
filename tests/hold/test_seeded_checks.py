"""A seeded snapshot's checks from what is already proved (RULE 1; 03 §3.4,
amended 2026-12-18; app/hold/seeded_checks.py).

München, 2026-12-18: gutenberg-nemo's roots re-read 1,643 parts (250 s) the
seed had just hashed; eurlex5-nemo-1024's re-cut 1,309 parts (734 s) and
re-parsed from the origin (12,126 s) the parts EUR-Lex5's own checks had
passed, byte for byte. The seeded snapshot now takes roots from the seed's
own hashes and this key's verdicts of the source; the first scheduled run
keeps what this key attested of the snapshot within the cadence. Each test
holds the carried result to the one computed by the book.
"""
from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path

import pytest
from nacl import signing

from app.hold import copy_state
from app.hold import check as chk, envelope as env, seed, seeded_checks as sc, shard as shard_mod, \
    snapshot as sn
from tests.hold.conftest import KEY, NOW, PLATFORM
from tests.hold.test_carry import pair  # noqa: F401  (the fixture)

quiet = lambda *_a, **_k: None                       # noqa: E731
SIGMA = bytes(range(32))
KEY_TEXT = env.key_text(KEY.verify_key)
OTHER = signing.SigningKey(b"\x42" * 32)
#: the image this process runs, another than the one the source's checks ran
HERE = "sha256:" + "2e" * 32
#: the first scheduled run, a minute after the seed
SOON = lambda: time.time() + 60.0                    # noqa: E731


def _attest(root, name, codex, snap, checks, *, key=KEY, seed_=SIGMA, only=None, now=NOW):
    report = chk.run(root, name, codex, snap, seed=seed_, checks=checks, only_shards=only)
    assert all(o.result == chk.PASS for o in report.outcomes), [(o.check, o.why) for o in report.outcomes]
    return chk.write_attestations(root, name, report, codex, snap, key, platform_image=PLATFORM, now=now)


def _source(root, old):
    return sn.load(root / "old" / "shard" / "snapshots" / "2026-08.json")


def _seeded(root):
    out = seed.seed_shards(root, "new", "old", log=quiet)
    return out, sn.create(root, "new", snapshot_id=out["snapshot_id"], log=quiet)


def _bodies(root, name, codex) -> dict[str, dict]:
    d = root / name / "state" / "attestations" / shard_mod._hex(codex.collection_id)
    out = {}
    for p in d.glob("*.json"):
        body = env.verify(env.ATTESTATION, json.loads(p.read_bytes()))
        out[env.body_id(body)] = body
    return out


@pytest.fixture
def reads(monkeypatch):
    """Every record part whose bytes `roots` reads."""
    seen: list[str] = []
    real = chk._root_part

    def counting(path, root):
        seen.append(Path(path).name)
        return real(path, root)
    monkeypatch.setattr(chk, "_root_part", counting)
    return seen


def test_the_seed_s_hashes_are_its_roots_and_the_source_s_verdicts_are_carried(pair, reads):
    root, old, new = pair
    _attest(root, "old", old, _source(root, old), ("records", "chunks"))
    out, snap = _seeded(root)
    assert set(out["verified"]) == {p for p, _b, _r in seed.parts_of(_source(root, old))}
    got = sc.attest_seeded(root, "new", new, snap, source="old", verified=out["verified"], key=KEY,
                           platform_image=HERE, log=quiet)
    assert reads == [], "no part the seed hashed is read again"
    assert set(got["carried"]) == {"records", "chunks"}
    assert "records-vs-origin" in got["not_carried"]
    bodies = _bodies(root, "new", new)
    roots = bodies[got["roots"]]
    assert roots["check"] == "roots" and roots["result"] == "pass" and roots["platform_image"] == HERE
    assert len(roots["shards"]) == len(snap.shards)
    # RULE 1's test: each carried attestation is, byte for byte, the one this
    # key writes when it runs the check on the new snapshot with the same
    # seed, under the same image, at the same time
    for check, aid in got["carried"].items():
        by_the_book = chk.run(root, "new", new, snap, seed=SIGMA, checks=(check,)).outcome(check)
        want = chk.attestation(by_the_book, new, snap, KEY, platform_image=PLATFORM, now=NOW)
        assert bodies[aid] == want["body"], check
        assert bodies[aid]["collection_id"] == new.collection_id and bodies[aid]["snapshot_hash"] == snap.hash
    # and her quarantine's own test passes at seed end
    test = copy_state._roots_and_chunks(copy_state.attestations(root, "new", new), KEY_TEXT, "new")
    assert test.status == copy_state.PASSED


def test_another_key_s_verdict_is_never_carried(pair):
    root, old, new = pair
    _attest(root, "old", old, _source(root, old), ("chunks",), key=OTHER)
    out, snap = _seeded(root)
    got = sc.attest_seeded(root, "new", new, snap, source="old", verified=out["verified"], key=KEY,
                           platform_image=HERE, log=quiet)
    assert got["roots"] and got["carried"] == {}
    assert "by this key" in got["not_carried"]["chunks"]


def test_a_reproduced_claim_is_not_the_plan_s_sample_and_is_not_carried(pair):
    root, old, new = pair
    src = _source(root, old)
    drawn = {f"{s.slice}/{s.n:05d}" for s in chk.sampled_shards(old, src, "chunks", seed=SIGMA)}
    other = next(f"{s.slice}/{s.n:05d}" for s in src.shards if f"{s.slice}/{s.n:05d}" not in drawn)
    _attest(root, "old", old, src, ("chunks",), only=[other])
    out, snap = _seeded(root)
    got = sc.attest_seeded(root, "new", new, snap, source="old", verified=out["verified"], key=KEY,
                           platform_image=HERE, log=quiet)
    assert "chunks" not in got["carried"] and "draws other parts" in got["not_carried"]["chunks"]


def test_a_part_the_seed_did_not_hash_is_read_and_nothing_is_carried(pair, reads):
    root, old, new = pair
    _attest(root, "old", old, _source(root, old), ("chunks",))
    _out, snap = _seeded(root)
    got = sc.attest_seeded(root, "new", new, snap, source="old", verified={}, key=KEY,
                           platform_image=HERE, log=quiet)
    assert len(reads) == len(snap.shards) and got["roots"]
    assert got["carried"] == {} and "not hashed by this seed" in got["not_carried"]["chunks"]


def test_a_failure_is_checked_again_not_carried(pair):
    root, old, new = pair
    src = _source(root, old)
    o = chk.run(root, "old", old, src, seed=SIGMA, checks=("chunks",)).outcome("chunks")
    failed = chk.Outcome("chunks", chk.FAIL, {"records": 1, "failed": ["x"]}, o.seed, o.shards)
    chk.write_attestation(root, "old", old,
                          chk.attestation(failed, old, src, KEY, platform_image=PLATFORM, now=NOW))
    out, snap = _seeded(root)
    got = sc.attest_seeded(root, "new", new, snap, source="old", verified=out["verified"], key=KEY,
                           platform_image=HERE, log=quiet)
    assert got["carried"] == {} and "fail" in got["not_carried"]["chunks"]


def test_without_a_key_or_an_image_nothing_is_attested(pair):
    root, _old, new = pair
    out, snap = _seeded(root)
    assert sc.attest_seeded(root, "new", new, snap, source="old", verified=out["verified"], key=None,
                            platform_image=HERE, log=quiet)["why"]
    assert sc.attest_seeded(root, "new", new, snap, source="old", verified=out["verified"], key=KEY,
                            platform_image=None, log=quiet)["why"]
    assert not (root / "new" / "state" / "attestations").exists()


# ---- the first scheduled run keeps what is attested ------------------------------

def _seeded_and_attested(root, old, new):
    """The source checked a moment ago, as on the node: its verdicts carry
    their own time, and the first run keeps them within the cadence."""
    _attest(root, "old", old, _source(root, old), ("records", "chunks"), now=sc.utc_now())
    out, snap = _seeded(root)
    sc.attest_seeded(root, "new", new, snap, source="old", verified=out["verified"], key=KEY,
                     platform_image=HERE, log=quiet)
    return snap


def test_the_first_run_reports_what_is_attested_and_runs_nothing_again(pair, reads, monkeypatch):
    root, old, new = pair
    snap = _seeded_and_attested(root, old, new)
    reads.clear()
    cut = []
    monkeypatch.setattr(chk, "_chunks_part", lambda *a: cut.append(a) or (0, []))
    before = set(_bodies(root, "new", new))
    keep = sc.kept(root, "new", new, snap, key_text=KEY_TEXT, period_s=30 * 86400.0, now=SOON())
    report = chk.run(root, "new", new, snap, seed=b"\x07" * 32, checks=("roots", "records", "chunks"),
                     keep=keep)
    assert reads == [] and cut == [], "nothing attested is computed again"
    assert all(o.kept and o.result == chk.PASS for o in report.outcomes)
    written = chk.write_attestations(root, "new", report, new, snap, KEY, platform_image=HERE, now=NOW)
    assert set(_bodies(root, "new", new)) == before, "nothing new is attested"
    assert written == {o.check: o.kept for o in report.outcomes}


def test_what_is_older_than_the_cadence_or_of_another_snapshot_runs_again(pair, reads):
    root, old, new = pair
    snap = _seeded_and_attested(root, old, new)
    old_now = sc.kept(root, "new", new, snap, key_text=KEY_TEXT, period_s=60.0, now=time.time() + 3600.0)
    assert old_now("roots") is None and old_now("chunks") is None
    moved = dataclasses.replace(snap, previous="sha256:" + "0" * 64)
    assert moved.hash != snap.hash
    other = sc.kept(root, "new", new, moved, key_text=KEY_TEXT, period_s=1e9, now=SOON())
    assert other("roots") is None
    assert sc.kept(root, "new", new, snap, key_text=env.key_text(OTHER.verify_key), period_s=1e9,
                   now=SOON())("roots") is None, "another key's attestation is never this peer's"


def test_a_landed_roots_over_some_parts_does_not_cover_the_plan(pair):
    """attest_landed checks the parts that landed in one take; the plan's
    roots covers every part held, so it still runs."""
    root, old, new = pair
    _out, snap = _seeded(root)
    first = f"{snap.shards[0].slice}/{snap.shards[0].n:05d}"
    chk.attest_landed(root, "new", new, snap, [first], key=KEY, platform_image=HERE, now=NOW)
    keep = sc.kept(root, "new", new, snap, key_text=KEY_TEXT, period_s=1e9, now=SOON())
    assert keep("roots") is None
    # chunks over the one part is kept only where its own seed draws exactly
    # that part under the plan's fraction: the plan's run with that seed
    landed = next(b for b in _bodies(root, "new", new).values() if b["check"] == "chunks")
    drawn = {f"{s.slice}/{s.n:05d}" for s in chk.sampled_shards(new, snap, "chunks",
                                                                 seed=bytes.fromhex(landed["seed"]))}
    assert (keep("chunks") is not None) == (drawn == {first})
    every = [f"{s.slice}/{s.n:05d}" for s in snap.shards]
    chk.attest_landed(root, "new", new, snap, every, key=KEY, platform_image=HERE, now=NOW)
    keep = sc.kept(root, "new", new, snap, key_text=KEY_TEXT, period_s=1e9, now=SOON())
    assert keep("roots") is not None and keep("calibration") is None


def test_the_command_attests_a_seeded_snapshot(pair, monkeypatch, capsys):
    from app.surfaces import louise
    root, old, new = pair
    _attest(root, "old", old, _source(root, old), ("chunks",))
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", HERE)
    monkeypatch.setattr("app.bundles.keys.load_signing_key", lambda *a, **k: KEY)
    assert louise.main(["hold", "snapshot", "create", "new", "--root", str(root),
                        "--shards-from", "old:2026-08"]) == 0
    err = capsys.readouterr().err
    assert "[seeded checks] new: roots pass" in err and "chunks PASS carried" in err
    checks = sorted(b["check"] for b in _bodies(root, "new", new).values())
    assert checks == ["chunks", "roots"]


def test_the_check_command_keeps_with_the_flag_only(pair, monkeypatch, capsys):
    from app.surfaces import louise
    root, old, new = pair
    _seeded_and_attested(root, old, new)
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", HERE)
    monkeypatch.setattr("app.bundles.keys.load_signing_key", lambda *a, **k: KEY)
    before = len(_bodies(root, "new", new))
    assert louise.main(["hold", "check", "new", "--root", str(root), "--checks", "roots,chunks",
                        "--keep-attested", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert all(c["result"] == "pass" and c["attestation"] for c in got["checks"])
    assert len(_bodies(root, "new", new)) == before
    assert louise.main(["hold", "check", "new", "--root", str(root), "--checks", "roots,chunks",
                        "--json"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert {c["attestation"] for c in again["checks"]} - {c["attestation"] for c in got["checks"]}, \
        "without the flag every check runs (a fresh seed) and attests"
    assert len(_bodies(root, "new", new)) > before


def test_a_newer_fail_of_the_snapshot_keeps_nothing(pair):
    """A later run that found a part changed is this key's latest word on the
    check: an older pass of the same snapshot is not kept over it."""
    root, old, new = pair
    snap = _seeded_and_attested(root, old, new)
    roots = next(b for b in _bodies(root, "new", new).values() if b["check"] == "roots")
    later = time.strftime(sc.TIME_FORM, time.gmtime(sc._epoch(roots["time"]) + 1))
    failed = chk.Outcome("roots", chk.FAIL, dict(roots["detail"]), None, tuple(roots["shards"]))
    chk.write_attestation(root, "new", new, chk.attestation(failed, new, snap, KEY, platform_image=HERE,
                                                            now=later))
    keep = sc.kept(root, "new", new, snap, key_text=KEY_TEXT, period_s=1e9, now=SOON())
    assert keep("roots") is None, "the latest roots verdict is a fail: the plan runs"
    assert keep("chunks") is not None, "a fail of another check blocks only its own"
