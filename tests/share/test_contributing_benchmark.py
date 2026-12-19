"""The benchmark a peer sizes its job batch on and publishes is the run it
CONTRIBUTES with: its latest statement that passes (09 §9.9, 03 §3.3).

2026-12-19, Perugia: `own_benchmarks` returned every statement and
`live_peers` took the first by file name (a run id): the job batch
(`leading.BATCH_S`, ten minutes of this peer's work) was sized on 902
tokens/s, a run that failed its gate, while the run embedding gave 6,508 —
the "ten minutes" lasted ~1.4. The digest took the latest, passing or not."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.hold import embedder as emb, runs
from app.share import coverage as cov, gossip

SPACE = "sha256:" + "5" * 64
OWN = "ed25519:" + "1" * 64


def _body(run: str, time: str, tps: int, ok: bool) -> dict:
    return {"version": 5, "run": run, "time": time, "tokens_per_s": tps, "space_id": SPACE,
            "engine": {"backend": run}, "encoder_weights": "sha256:" + "w" * 64, "_ok": ok}


# Perugia's five statements, by run id (the file order), as the node held them
STATED = {
    "sha256:1f8ed": _body("sha256:1f8ed", "2026-12-19T09:39:05Z", 902, False),
    "sha256:4a68d": _body("sha256:4a68d", "2026-12-19T12:52:35Z", 6508, True),
    "sha256:869a5": _body("sha256:869a5", "2026-12-17T19:10:42Z", 1230, True),
    "sha256:cc4d8": _body("sha256:cc4d8", "2026-12-18T23:39:23Z", 1716, False),
    "sha256:da3c6": _body("sha256:da3c6", "2026-12-19T12:07:09Z", 5835, False),
}


@pytest.fixture
def judged(monkeypatch):
    monkeypatch.setattr(runs, "passing", lambda body, codex: body["_ok"])
    monkeypatch.setattr(runs, "applies", lambda codex: True)
    monkeypatch.setattr(runs, "statements", lambda root, name, codex, role, signer: STATED)
    return SimpleNamespace(space_id=SPACE, admitted_spaces=(SPACE,))


def test_the_latest_passing_run_not_the_first_file_nor_the_latest_failing(judged):
    assert cov.contributing(STATED, judged)["run"] == "sha256:4a68d"
    later_fail = {**STATED, "sha256:ffff0": _body("sha256:ffff0", "2026-12-20T00:00:00Z", 99999, False)}
    assert cov.contributing(later_fail, judged)["run"] == "sha256:4a68d", "a later FAILING run is no benchmark"
    assert cov.contributing({k: v for k, v in STATED.items() if not v["_ok"]}, judged) is None


def test_a_statement_that_cannot_be_judged_is_not_a_validated_run(judged, monkeypatch):
    monkeypatch.setattr(runs, "passing", lambda body, codex: 1 / 0)
    assert cov.contributing(STATED, judged) is None


def test_the_job_batch_and_the_digest_read_the_same_one_rate(judged, monkeypatch):
    monkeypatch.setattr(emb, "benchmarks_entry",
                        lambda b: {"space_id": b["space_id"], "tokens_per_s": b["tokens_per_s"]})
    own = cov.own_benchmarks("/nowhere", "gutenberg", judged, OWN)
    assert own == [{"space_id": SPACE, "tokens_per_s": 6508}], "one entry: the run embedding now"
    leading = SimpleNamespace(name="gutenberg", codex=judged, embed_mode_default="p2p", share=True)
    monkeypatch.setattr(gossip, "leads", lambda c, frozen=None: True)
    assert gossip.benchmarks("/nowhere", [leading], OWN) == own
