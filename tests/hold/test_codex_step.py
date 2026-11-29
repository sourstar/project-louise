"""A STEP-SISTER's Codex (operator, 2026-11-29: "Step sister it is … Build
both met and its step-sister"; STEP_VERSION, 02 §2.7 as amended;
docs/notes/derived-reading-amendment.md, reviewed by Architecture).

Version 13 is version 11 plus `step_of`: the source and the method, inside
`collection_id`, outside `space_id`. Her method is a frozen model read with
GREEDY decoding, its prompt byte-exact with its sha256, its precision stated.
Her uids are a function of identity, never a counter; her licence is the
stricter of her source's and her model's, with one ack over both texts."""
from __future__ import annotations

import hashlib
import json

import pytest

from app import licensing
from app.hold import codex as cx
from app.hold.codex import CodexError
from app.plugins import step
from tests.hold.conftest import pubmed

PROMPT = "Describe what is visible in this image. Do not name places, people or works."
SOURCE_ID = "sha256:" + "a" * 64
SET_ID = "sha256:" + "b" * 64


def _step(**method) -> dict:
    d = json.loads(pubmed(version=5).canonical())
    engine = d["space"]["encoder"]["engine"]
    d.update(version=13, plugin="step", record_line=1)
    d["origin"] = dict(d["origin"], spec={"source_id": "step", "nonce": "0" * 32},
                       unit="figure", cutoff_rule="record-date")
    d["slicing"] = dict(d["slicing"], container="jsonl")
    d["space"] = dict(d["space"], exactness="exact", document={"instruction": "passage: "})
    d["validation"] = dict(d["validation"],
                           checks=[c for c in d["validation"]["checks"] if c in cx.STEP_CHECKS],
                           required=[c for c in d["validation"]["required"] if c in cx.STEP_CHECKS])
    m = {"kind": "model", "mode": "describe",
         "model": {"weights": "sha256:" + "1" * 64, "projector": "sha256:" + "2" * 64,
                   "precision": "F16", "label": "Qwen3.6-35B-A3B"},
         "engine": engine,
         "prompt": {"sha256": hashlib.sha256(PROMPT.encode()).hexdigest(), "text": PROMPT},
         "decoding": {"temperature": 0, "seed": 0, "max_tokens": 512, "top_k": 1},
         "input": {"max_side": 1024, "format": "jpeg"},
         "set": SET_ID, "config": "sha256:" + "3" * 64}
    m.update(method)
    d["step_of"] = {"collection_id": SOURCE_ID, "snapshot": "2026-11", "method": m}
    return d


def test_a_step_sister_round_trips_at_version_13():
    c = cx.from_dict(_step())
    cx.validate(c)
    assert c.version == cx.STEP_VERSION and cx.is_step(c) and not cx.is_annotations(c)
    assert cx.loads(c.canonical()) == c
    assert json.loads(c.canonical())["step_of"]["collection_id"] == SOURCE_ID
    assert cx.written_version(c.space, cx.STEP_VERSION) == cx.STEP_VERSION


def test_the_method_is_inside_collection_id_and_outside_space_id():
    a = cx.from_dict(_step())
    b = cx.from_dict(_step(input={"max_side": 768, "format": "jpeg"}))
    assert a.collection_id != b.collection_id, "another method is another collection"
    assert a.space_id == b.space_id, "the space is how text becomes vectors; the method is upstream"


def test_step_of_is_refused_below_13_and_required_at_13():
    d = _step()
    d["version"] = 11
    with pytest.raises(CodexError, match="unknown field.*step_of"):
        cx.from_dict(d)
    d = _step()
    del d["step_of"]
    with pytest.raises(CodexError, match="missing field.*step_of"):
        cx.from_dict(d)
    from dataclasses import replace
    eleven = cx.from_dict({k: v for k, v in _step().items() if k != "step_of"} | {"version": 11})
    with pytest.raises(CodexError, match="version 13 Codex alone"):
        replace(eleven, step_of={"collection_id": SOURCE_ID}).to_dict()
    with pytest.raises(CodexError, match="is a step-sister"):
        cx.validate(eleven)          # a version-11 Codex of plugin "step" is not one


@pytest.mark.parametrize("decoding", [
    {"temperature": 1, "seed": 0, "max_tokens": 512, "top_k": 1},
    {"temperature": 0, "seed": 0, "max_tokens": 512, "top_k": 40},
    {"temperature": True, "seed": 0, "max_tokens": 512, "top_k": 1},
])
def test_non_greedy_decoding_is_refused_at_create(decoding):
    with pytest.raises(CodexError, match="GREEDY"):
        cx.validate(cx.from_dict(_step(decoding=decoding)))


def test_a_prompt_whose_sha256_is_not_its_texts_is_refused():
    with pytest.raises(CodexError, match="not the sha256 of its text"):
        cx.validate(cx.from_dict(_step(prompt={"sha256": "0" * 64, "text": PROMPT})))


def test_the_precision_is_stated_never_defaulted():
    d = _step()
    del d["step_of"]["method"]["model"]["precision"]
    with pytest.raises(CodexError, match="missing field.*precision"):
        cx.validate(cx.from_dict(d))
    d = _step()
    d["step_of"]["method"]["model"]["precision"] = ""
    with pytest.raises(CodexError, match="precision is stated"):
        cx.validate(cx.from_dict(d))


def test_the_mode_is_a_closed_enum():
    with pytest.raises(CodexError, match="closed enum"):
        cx.validate(cx.from_dict(_step(mode="ocr")))


def test_records_vs_origin_is_not_planned_for_a_step_sister():
    d = _step()
    d["validation"]["checks"] = list(d["validation"]["checks"]) + ["records-vs-origin"]
    with pytest.raises(CodexError, match="not planned for a step-sister"):
        cx.validate(cx.from_dict(d))


def test_her_fixed_fields_are_held():
    d = _step()
    d["origin"]["unit"] = "file"
    with pytest.raises(CodexError, match='unit "figure"'):
        cx.validate(cx.from_dict(d))
    d = _step()
    d["plugin"] = "met"
    with pytest.raises(CodexError, match="plugin is 'step'"):
        cx.validate(cx.from_dict(d))


def test_figure_is_a_unit_of_a_step_sister_only():
    d = json.loads(pubmed(version=5).canonical())
    d["origin"]["unit"] = "figure"
    with pytest.raises(CodexError, match="origin.unit must be"):
        cx.validate(cx.from_dict(d))


# --- the uid ----------------------------------------------------------------

def test_the_uid_is_a_function_of_identity_and_an_integer_below_2_63():
    fig = "c" * 64
    a, b = step.native_id("met:436535", fig), step.native_id("met:436535", fig)
    assert a == b and isinstance(a, int) and 0 <= a < 2 ** 63
    expect = int.from_bytes(hashlib.blake2b(f"met:436535\x00{fig}".encode(), digest_size=8).digest(),
                            "big") >> 1
    assert a == expect
    assert step.uid("met:436535", fig) == f"step:{a}"
    assert step.native_id("met:436535", "d" * 64) != a
    assert step.native_id("met:436536", fig) != a


def test_a_collision_is_refused_and_a_repeat_is_not_one(monkeypatch):
    fig = "c" * 64
    assert len(step.check_unique([("met:1", fig), ("met:1", fig), ("met:2", fig)])) == 2
    monkeypatch.setattr(step.source, "native_id", lambda u, f: 7)
    with pytest.raises(step.StepIdCollision):
        step.source.check_unique([("met:1", fig), ("met:2", fig)])


def test_a_bad_identity_is_refused():
    with pytest.raises(ValueError):
        step.native_id("met:1", "not hex")
    with pytest.raises(ValueError):
        step.native_id("", "c" * 64)


# --- the licence --------------------------------------------------------------

def test_the_stricter_class_wins():
    assert licensing.stricter("green", "green") == "green"
    assert licensing.stricter("green", "yellow") == "yellow"
    assert licensing.stricter("red", "yellow") == "red"
    with pytest.raises(ValueError):
        licensing.stricter("green", "blue")


def test_one_ack_covers_both_terms_texts(tmp_path):
    from app.hold.codex import canonical_json
    src, mod = tmp_path / "source.txt", tmp_path / "model.txt"
    src.write_bytes(b"the source's terms\r\n")          # byte-exact, never converted
    mod.write_bytes(b"the model's licence\n")
    a, b = (hashlib.sha256(p.read_bytes()).hexdigest() for p in (src, mod))
    combined = licensing.combined_terms_of(src, mod)
    assert combined == licensing.combined_terms_sha256(a, f"sha256:{b}")
    # 09 §9.3: H over the canonical JSON of the terms list
    assert combined == hashlib.sha256(canonical_json(
        [{"of": "source", "sha256": f"sha256:{a}"}, {"of": "method", "sha256": f"sha256:{b}"}])).hexdigest()
    assert licensing.combined_terms_of(mod, src) != combined, "the order is source, then method"
    mod.write_bytes(b"the model's licence, changed\n")
    assert licensing.combined_terms_of(src, mod) != combined, "a changed text asks again"
    with pytest.raises(FileNotFoundError):
        licensing.combined_terms_of(src, tmp_path / "missing.txt")


def test_the_combined_hash_is_defined_with_one_null_and_null_with_two():
    one = licensing.combined_terms_sha256(None, "2" * 64)          # a green source, a yellow model
    assert one is not None and one != licensing.combined_terms_sha256("2" * 64, None)
    assert licensing.combined_terms_sha256(None, None) is None    # nothing to acknowledge


def test_the_combined_pin_is_acknowledged_by_the_one_hash_rule():
    """The Codex pins the combined hash as `license.terms_sha256`, and an ack of
    it is recorded as any ack is: `state_for` reads one hash, as before."""
    combined = licensing.combined_terms_sha256("1" * 64, "2" * 64)

    class _Lic:
        cls, terms_sha256 = "yellow", f"sha256:{combined}"

    class _Codex:
        license = _Lic()

    class _Col:
        codex, license_ack, plugin, name = _Codex(), f"2026-11-29T00:00:00Z/{combined}", "step", "x"
        manifest_path = "/nonexistent/x/manifest.db"

    licensing.reset_peer_acks()
    assert licensing.state_for(_Col()) == licensing.ACKNOWLEDGED
    _Col.license_ack = "2026-11-29T00:00:00Z/" + "1" * 64        # one text alone does not
    assert licensing.state_for(_Col()) != licensing.ACKNOWLEDGED


# --- create, the plugin -------------------------------------------------------

def test_create_step_validates_her_codex_and_creates_nothing(tmp_path, capsys):
    import argparse
    from app import louise
    recipe = tmp_path / "step.json"
    recipe.write_text(json.dumps(_step()), encoding="utf-8")
    assert louise.cmd_create(argparse.Namespace(plugin="step", recipe=str(recipe),
                                                root=str(tmp_path))) == 0
    out = capsys.readouterr().out
    assert "collection_id sha256:" in out and "not created" in out and SOURCE_ID in out
    assert list(tmp_path.iterdir()) == [recipe], "stage (b) writes no collection"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(_step(decoding={"temperature": 1, "seed": 0, "max_tokens": 9,
                                              "top_k": 1})), encoding="utf-8")
    with pytest.raises(CodexError, match="GREEDY"):
        louise.cmd_create(argparse.Namespace(plugin="step", recipe=str(bad), root=str(tmp_path)))


def test_the_step_plugin_is_registered_with_no_acquisition():
    from app.acquire.specs import ACQUIRE_REGISTRY
    from app.collections import PLUGIN_REGISTRY
    assert PLUGIN_REGISTRY["step"].source_id == "step"
    assert "step" not in ACQUIRE_REGISTRY, "her origin is her method: nothing is acquired"


def test_a_reading_parses_to_a_record_and_an_unread_one_yields_none(tmp_path):
    from types import SimpleNamespace
    from app.plugins.step import source as step_source
    fig = "c" * 64
    text = "A wheat field under a swirling sky."
    n = step.native_id("met:436535", fig)
    good = {"source": {"uid": "met:436535", "content_hash": "e" * 32, "snapshot": "2026-11"},
            "figure_sha256": fig, "text": text,
            "consistency": {"input_sha256": "f" * 64,
                            "output_sha256": hashlib.sha256(text.encode()).hexdigest()},
            "run": "run-1", "unread": None}
    p = tmp_path / step_source.reading_path(n)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(good), encoding="utf-8")
    m = step.native_id("met:1", fig)
    q = tmp_path / step_source.reading_path(m)
    q.parent.mkdir(parents=True, exist_ok=True)
    q.write_text(json.dumps(dict(good, source=dict(good["source"], uid="met:1"), text="",
                                 unread="refused")), encoding="utf-8")
    src = step.SOURCE
    refs = list(src.discover(SimpleNamespace(corpus_root=str(tmp_path))))
    assert [r.native_id for r in refs] == [str(n)], "a refusal is a result, and yields no record"
    doc = src.parse(src.fetch(refs[0]))
    assert doc.uid == f"step:{n}" and doc.title == "" and doc.sections == [("", text)]
    assert doc.extra["source"]["uid"] == "met:436535" and doc.extra["run"] == "run-1"
    from tests.origin_coverage import assert_covered
    assert assert_covered(src, refs[0], tmp_path), "parse reads only what fetch hashed"
    tampered = dict(good, text="Something else.")
    p.write_text(json.dumps(tampered), encoding="utf-8")
    from app.plugins.base import UnindexableDocument
    with pytest.raises(UnindexableDocument, match="consistency"):
        src.parse(src.fetch(refs[0]))


def test_the_describers_model_file_is_pinned_by_sha256():
    """Option B (operator, 2026-11-29): Louise's own config names the model."""
    for bad in (None, "", "3" * 64, "sha256:short"):
        with pytest.raises(cx.CodexError, match="config"):
            cx.validate(cx.from_dict(_step(config=bad)))
    d = _step()
    del d["step_of"]["method"]["config"]
    with pytest.raises(cx.CodexError, match="config"):
        cx.validate(cx.from_dict(d))
