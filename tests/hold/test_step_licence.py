"""A step-sister's own licence, ODbL 1.0 (operator, 2026-12-06: "ODbL 1.0 the
seeding of a corrected part is the easiest way to comply, in any case some
peer will integrate the published fixes anyway";
docs/notes/step-sister-authors-amendment.md §6, 09 §9.13).

Her Codex pins two terms texts, her source's and her own, and ONE
acknowledgement covers both. Every reader of the terms members — create,
`ack`, `check`'s `license`, the snapshot's `files`, the fetch before an
acknowledgement — asks `shard.terms_members`, so no gate judges two texts
by the one hash meant for both.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.engines import licensing
from app.surfaces import louise
from app.hold import check as chk
from app.hold import codex as cx
from app.hold import collection as col
from app.hold import shard as shard_mod
from app.hold import snapshot as sn
from app.hold import step_create as sc
from app.hold.codex import CodexError
from app.share import holdings
from app.share import members as mem
from tests.hold.conftest import TERMS, pubmed

REPO = Path(__file__).resolve().parents[2]
ODBL_SHA256 = "sha256:607680718977f6f6c9607972afd98f208573f19251315ed1362a8589b51beaf5"


def _source(cls: str = "red") -> cx.Codex:
    d = json.loads(pubmed(version=5).canonical())
    d.update(version=11)
    d["slicing"] = dict(d["slicing"], container="jsonl")
    d["space"] = dict(d["space"], exactness="exact", document={"instruction": "passage: "})
    if cls == "green":
        d["license"] = {"class": "green", "terms_sha256": None}
    return cx.from_dict(d)


def _her(src: cx.Codex) -> cx.Codex:
    run = SimpleNamespace(weights="sha256:" + "4" * 64,
                          engine=json.loads(src.canonical())["space"]["encoder"]["engine"])
    settings = sc.defaults()
    from app.hold import read_set
    m = sc.method(run, config="sha256:" + "3" * 64, label="Qwen4-35B-A3B-Q4_K_M",
                  set_id=read_set.set_id(), precision=settings["precision"], settings=settings)
    her = cx.from_dict(sc.codex_dict(src, "2026-11", m, label="Qwen4-35B-A3B-Q4_K_M", nonce="0" * 32))
    cx.validate(her)
    return her


@pytest.fixture
def held(isolated_config, tmp_path):
    """Her source (red pubmed, its LICENSE-TERMS held) and her, created."""
    root = tmp_path / "collections"
    src = _source()
    col.create(root, src, name="pubmed")
    (root / "pubmed" / "shard" / "LICENSE-TERMS").write_bytes(
        (REPO / "app" / "plugins" / "pubmed" / "TERMS.txt").read_bytes())
    her = _her(src)
    col.create(root, her, name="described")
    return root, src, her, root / "described" / "shard"


# ---- the text --------------------------------------------------------------

def test_her_own_licence_is_the_odbl_as_its_publisher_serves_it():
    body = licensing.STEP_TERMS.read_bytes()
    assert licensing.step_terms_sha256() == ODBL_SHA256
    assert body.startswith(b"## ODC Open Database License (ODbL)") and b"\r" not in body
    assert b"4.6 Access to Derivative Databases" in body
    # never converted on checkout (invariant 9)
    assert "app/plugins/step/TERMS.txt -text" in (REPO / ".gitattributes").read_text().splitlines()


# ---- her class and pins ------------------------------------------------------

def test_a_green_source_gives_a_yellow_step_sister_whose_ack_is_owed():
    her = _her(_source("green"))
    assert her.license.cls == "yellow"
    assert [dict(t) for t in her.license.terms] == [{"of": "source", "sha256": None},
                                                     {"of": "own", "sha256": ODBL_SHA256}]
    assert her.license.terms_sha256 == "sha256:" + cx.combined_terms_sha256(None, ODBL_SHA256)
    assert shard_mod.terms_members(her) == ((shard_mod.TERMS_PATH, None),
                                            (shard_mod.TERMS_OWN_PATH, ODBL_SHA256))


def test_a_red_source_keeps_her_red_with_both_texts_pinned():
    src = _source()
    her = _her(src)
    assert her.license.cls == "red"
    assert shard_mod.terms_members(her) == ((shard_mod.TERMS_PATH, TERMS),
                                            (shard_mod.TERMS_OWN_PATH, ODBL_SHA256))


def test_every_other_collection_has_its_one_text():
    src = _source()
    assert shard_mod.terms_members(src) == ((shard_mod.TERMS_PATH, src.license.terms_sha256),)


def test_the_slot_is_her_own_and_no_longer_her_method():
    with pytest.raises(CodexError, match="own"):
        d = json.loads(_her(_source()).canonical())
        d["license"]["terms"][1]["of"] = "method"
        cx.validate(cx.from_dict(d))


# ---- create writes both, each checked ------------------------------------------

def test_create_writes_both_texts_each_from_where_its_bytes_are(held):
    root, _src, her, d = held
    done = col.complete_step_terms(root, her, d)
    assert done == [("LICENSE-TERMS", "pubmed"), ("LICENSE-TERMS-OWN", "the step plugin (ODbL 1.0)")]
    assert (d / "LICENSE-TERMS").read_bytes() == (root / "pubmed" / "shard" / "LICENSE-TERMS").read_bytes()
    assert (d / "LICENSE-TERMS-OWN").read_bytes() == licensing.STEP_TERMS.read_bytes()
    assert col.complete_step_terms(root, her, d) == []        # nothing left to write


def test_the_single_text_path_never_writes_her_one_hash_meant_for_two(held):
    root, _src, her, d = held
    assert col.complete_terms(root, her, d) == ("LICENSE-TERMS from pubmed; "
                                                "LICENSE-TERMS-OWN from the step plugin (ODbL 1.0)")


def test_without_her_source_s_terms_held_create_refuses(held):
    root, _src, her, d = held
    (root / "pubmed" / "shard" / "LICENSE-TERMS").write_bytes(b"other terms\n")
    with pytest.raises(CodexError, match="hold her source"):
        col.complete_step_terms(root, her, d)


def test_a_converted_own_text_is_never_written(held, monkeypatch, tmp_path):
    root, _src, her, d = held
    crlf = tmp_path / "TERMS.txt"
    crlf.write_bytes(licensing.STEP_TERMS.read_bytes().replace(b"\n", b"\r\n"))
    monkeypatch.setattr(licensing, "STEP_TERMS", crlf)
    with pytest.raises(CodexError, match="byte-exact"):
        col.complete_step_terms(root, her, d)
    assert not (d / "LICENSE-TERMS-OWN").exists()


# ---- check's license -------------------------------------------------------------

def _check(her, d):
    return chk.check_license(SimpleNamespace(codex=her, shard_tree=d))


def test_the_license_check_reads_each_text_against_its_own_pin(held):
    root, _src, her, d = held
    col.complete_step_terms(root, her, d)
    assert _check(her, d).result == chk.PASS
    (d / "LICENSE-TERMS-OWN").write_bytes(b"another licence\n")
    out = _check(her, d)
    assert out.result == chk.FAIL and "LICENSE-TERMS-OWN hashes to" in out.why
    (d / "LICENSE-TERMS-OWN").unlink()
    out = _check(her, d)
    assert out.result == chk.FAIL and "carries none" in out.why


def test_a_green_source_s_text_is_absent_and_a_carried_one_fails():
    her = _her(_source("green"))
    import tempfile
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        (d / "LICENSE-TERMS-OWN").write_bytes(licensing.STEP_TERMS.read_bytes())
        assert _check(her, d).result == chk.PASS
        (d / "LICENSE-TERMS").write_bytes(b"terms nothing pins\n")
        assert _check(her, d).result == chk.FAIL


# ---- one acknowledgement over both -----------------------------------------------

def _ack(root, *extra):
    return louise.main(["hold", "collection", "ack", "described", "--root", str(root), *extra])


def test_one_acknowledgement_covers_both_texts(held):
    root, _src, her, d = held
    col.complete_step_terms(root, her, d)
    assert _ack(root, "--yes") == 0
    ack = json.loads((root / "described" / "state" / "ack.json").read_text())
    assert ack["terms_sha256"] == her.license.terms_sha256


def test_both_texts_are_printed_before_the_acknowledgement(held, monkeypatch, capsys):
    root, _src, her, d = held
    col.complete_step_terms(root, her, d)
    monkeypatch.setattr(louise, "_ask", lambda prompt: "y")
    assert _ack(root) == 0
    out = capsys.readouterr().out
    assert "== LICENSE-TERMS " in out and "== LICENSE-TERMS-OWN " in out
    assert "Open Database License" in out


def test_without_her_own_text_the_acknowledgement_is_refused(held, capsys):
    root, _src, her, d = held
    col.complete_step_terms(root, her, d)
    (d / "LICENSE-TERMS-OWN").unlink()
    assert _ack(root, "--yes") == 2
    assert "no shard/LICENSE-TERMS-OWN" in capsys.readouterr().err
    assert not (root / "described" / "state" / "ack.json").exists()


def test_an_altered_own_text_is_refused_and_nothing_recorded(held, capsys):
    root, _src, her, d = held
    col.complete_step_terms(root, her, d)
    (d / "LICENSE-TERMS-OWN").write_bytes(b"a licence nobody chose\n")
    assert _ack(root, "--yes") == 2
    assert "byte-exact" in capsys.readouterr().err
    assert not (root / "described" / "state" / "ack.json").exists()


# ---- it travels before the acknowledgement ---------------------------------------

def test_her_own_text_is_fetched_and_served_before_the_acknowledgement():
    her = _her(_source())
    assert shard_mod.fetchable_before_ack(her) == (
        "codex.json", "snapshots/*", "LICENSE-TERMS", "LICENSE-TERMS-OWN")
    assert not shard_mod.gated_before_ack(her, shard_mod.TERMS_OWN_PATH)
    # every other collection's set stays its three (02 §2.6)
    assert shard_mod.TERMS_OWN_PATH not in shard_mod.fetchable_before_ack(_source())
    assert shard_mod.gated_before_ack(her, "records/all/00000.jsonl.zst")
    assert holdings.kind_of("terms-own") == "terms"
    assert "terms-own" in shard_mod.TERMS_MEMBERS


def test_the_snapshot_lists_her_own_text_and_no_other_collection_s_does(held):
    root, src, her, d = held
    col.complete_step_terms(root, her, d)
    member, sig = shard_mod.calibration_paths(her.space.calibration.set)
    for name in (shard_mod.VALIDATION_PATH, member, sig):
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(b"x")
    files = sn._files(d, her)
    own = (d / "LICENSE-TERMS-OWN").read_bytes()
    assert files["LICENSE-TERMS-OWN"] == {"root": shard_mod.pieces_root(own), "bytes": len(own)}
    assert [m.name for m in mem._whole_collection_members(files) if m.name.startswith("terms")] == [
        "terms", "terms-own"]
    assert "LICENSE-TERMS-OWN" not in sn._files(d, src)


def test_the_gate_waits_for_one_acknowledgement_of_her_one_hash(held):
    _root, _src, her, _d = held
    c = SimpleNamespace(codex=her, license_ack=None, plugin="step", name="described")
    assert licensing.license_class_for(c) == "red"
    licensing.reset_peer_acks()
    assert licensing.state_for(c) == licensing.MISSING
    c.license_ack = "2026-12-06T12:00:00Z/" + her.license.terms_sha256
    assert licensing.state_for(c) == licensing.ACKNOWLEDGED
    c.license_ack = "2026-12-06T12:00:00Z/" + ODBL_SHA256     # her own text alone is not both
    assert licensing.state_for(c) == licensing.MISSING
