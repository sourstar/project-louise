"""`hold check`'s calibration asks the run its own gate measured exact through
the answers that gate kept (03 §3.3, the gate per embedder; RULE 1, amended
2026-12-13): the probe and the sixteen fingerprint texts asked now, byte for
byte the kept ones, and the 512 texts served — the same verdict on the same
bytes. A card that drifted under the same run is asked in full, as before."""
from __future__ import annotations

from app.engines import collections as collections_mod, run_check
from app.surfaces import louise
from app.hold import calibration as cal, check as chk, gate_answers, runs as hold_runs, \
    shard as shard_mod
from tests.hold.conftest import KEY
from tests.test_run_check import endpoint, node  # noqa: F401

SEED = bytes(range(32))


def _gated(root, collection, codex):
    rec = collections_mod.recipe_for(collection)
    assert hold_runs.passing(run_check.validate(root, "gutenberg", codex, rec, role="document",
                                                key=KEY), codex)
    return rec


def _ctx(root, codex, rec, *, kept: bool, said=None):
    member = root / "gutenberg" / "shard" / shard_mod.calibration_paths(
        codex.space.calibration.set)[0]
    return chk.Ctx(root, "gutenberg", codex, None, SEED,
                   embed=run_check.checking(root, "gutenberg", codex, rec),
                   reference=louise._read_member(member)[0],
                   calibration_answers=(lambda: run_check.check_answers(
                       root, "gutenberg", codex, rec, key=KEY,
                       log=(said.append if said is not None else None))) if kept else None)


def test_the_check_asks_the_probe_and_the_sixteen_and_serves_the_set(node, endpoint):
    root, collection, codex = node
    rec = _gated(root, collection, codex)
    said: list[str] = []
    before = endpoint.texts
    got = chk.check_calibration(_ctx(root, codex, rec, kept=True, said=said))
    assert endpoint.texts - before == 1 + 16, "the probe and the sixteen, nothing of the set"
    assert got.result == chk.PASS
    assert any("answered from run" in m for m in said), said


def test_the_verdict_is_the_one_the_encoder_would_give(node, endpoint):
    root, collection, codex = node
    rec = _gated(root, collection, codex)
    served = chk.check_calibration(_ctx(root, codex, rec, kept=True))
    before = endpoint.texts
    asked = chk.check_calibration(_ctx(root, codex, rec, kept=False))
    assert endpoint.texts - before >= cal.SIZE, "the encoder asked the whole set"
    assert (served.result, served.detail, served.why) == (asked.result, asked.detail, asked.why)


def test_a_card_that_drifted_under_the_run_is_asked_in_full(node, endpoint):
    root, collection, codex = node
    rec = _gated(root, collection, codex)
    endpoint.tag = b"drifted"           # the same run, other bytes
    said: list[str] = []
    before = endpoint.texts
    got = chk.check_calibration(_ctx(root, codex, rec, kept=True, said=said))
    assert endpoint.texts - before >= cal.SIZE, "nothing served: the sixteen differed"
    assert got.result == chk.FAIL, "and the drift is the gate's verdict, as before"
    assert any("16 did not" in m for m in said), said


def test_nothing_is_served_where_no_answer_was_kept(node, endpoint):
    root, collection, codex = node
    rec = _gated(root, collection, codex)
    for p in gate_answers.where(root).rglob("*.bin"):
        p.unlink()
    said: list[str] = []
    before = endpoint.texts
    assert chk.check_calibration(_ctx(root, codex, rec, kept=True, said=said)).result == chk.PASS
    assert endpoint.texts - before >= cal.SIZE
    assert any("had none kept" in m for m in said), said
    # ...and what it asked is kept: the next check is served
    before = endpoint.texts
    assert chk.check_calibration(_ctx(root, codex, rec, kept=True)).result == chk.PASS
    assert endpoint.texts - before == 1 + 16


def test_a_session_compares_what_it_finds_kept(tmp_path):
    with gate_answers.session(tmp_path, "sha256:" + "a" * 64, serve=False) as s:
        s.record(["x"], [[1.0, 0.0]], {"sha256:" + "a" * 64}, api="openai", window=None)
        s.record(["x"], [[1.0, 0.0]], {"sha256:" + "a" * 64}, api="openai", window=None)
        s.record(["x"], [[1.0, 1e-9]], {"sha256:" + "a" * 64}, api="openai", window=None)
    assert (s.same, s.differed) == (1, 1)
    assert gate_answers.read(tmp_path, "sha256:" + "a" * 64,
                             gate_answers.request_key(["x"], api="openai", window=None)) == [[1.0, 0.0]], \
        "the first kept still wins"
