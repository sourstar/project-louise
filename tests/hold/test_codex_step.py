"""A STEP-SISTER's Codex (operator, 2026-11-29: "Step sister it is … Build
both met and its step-sister"; STEP_VERSION, 02 §2.7 as amended;
docs/notes/derived-reading-amendment.md, reviewed by Architecture;
docs/notes/step-sister-authors-amendment.md, the operator, 2026-12-06).

Version 13 is version 11 plus `step_of`: her source, its snapshot and her
MODE, inside `collection_id`, outside `space_id` — and no author: each
description names its own (`extra.method`, the two tags). Her uids are a
function of identity (the source record, the figure, the author), never a
counter: one record per figure PER AUTHOR. Her licence is the stricter of
her source's and her method's, with one ack over both texts."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from app import licensing
from app.hold import codex as cx
from app.hold.codex import CodexError
from app.plugins import step
from tests.hold.conftest import pubmed

PROMPT = "Describe what is visible in this image. Do not name places, people or works."
SOURCE_ID = "sha256:" + "a" * 64
LABEL = "Qwen3.6-35B-A3B"
WEIGHTS = "sha256:" + "1" * 64
#: a model's two tags (09 §9.5 as amended 2026-12-06)
MODEL = step.model_method(LABEL, WEIGHTS, PROMPT)
#: a person's
HUMAN = step.human_method("Anna")


def _step(**step_of) -> dict:
    d = json.loads(pubmed(version=5).canonical())
    d.update(version=13, plugin="step", record_line=1)
    d["origin"] = dict(d["origin"], spec={"source_id": "step", "nonce": "0" * 32},
                       unit="figure", cutoff_rule="record-date")
    d["slicing"] = dict(d["slicing"], container="jsonl")
    d["space"] = dict(d["space"], exactness="exact", document={"instruction": "passage: "})
    d["validation"] = dict(d["validation"],
                           checks=[c for c in d["validation"]["checks"] if c in cx.STEP_CHECKS],
                           required=[c for c in d["validation"]["required"] if c in cx.STEP_CHECKS])
    d["step_of"] = {"collection_id": SOURCE_ID, "snapshot": "2026-11", "mode": "describe"} | step_of
    d["license"] = {"class": "green", "terms_sha256": None,
                    "terms": [{"of": "source", "sha256": None}, {"of": "method", "sha256": None}]}
    return d


def test_a_step_sister_round_trips_at_version_13():
    c = cx.from_dict(_step())
    cx.validate(c)
    assert c.version == cx.STEP_VERSION and cx.is_step(c) and not cx.is_annotations(c)
    assert cx.loads(c.canonical()) == c
    assert json.loads(c.canonical())["step_of"]["collection_id"] == SOURCE_ID
    assert cx.written_version(c.space, cx.STEP_VERSION) == cx.STEP_VERSION


def test_two_creators_stay_apart_by_the_nonce_and_share_the_space():
    a = cx.from_dict(_step())
    d = _step()
    d["origin"]["spec"]["nonce"] = "1" * 32
    b = cx.from_dict(d)
    cx.validate(b)
    assert a.collection_id != b.collection_id, "two creators of one source are two collections"
    assert a.space_id == b.space_id, "her space is her source's: no author is in it"
    c = cx.from_dict(_step(snapshot="2026-12"))
    assert c.collection_id != a.collection_id and c.space_id == a.space_id


@pytest.mark.parametrize("extra", [
    {"method": {"kind": "model", "model": {"weights": WEIGHTS}}},
    {"describer": LABEL},
    {"set": "sha256:" + "b" * 64},
    {"config": "sha256:" + "3" * 64},
])
def test_step_of_refuses_any_key_beyond_the_three(extra):
    """09 §9.3 as redefined 2026-12-06: `step_of` is exactly {collection_id,
    snapshot, mode}; who described a figure is each record's own."""
    with pytest.raises(CodexError, match=f"unknown field.*{next(iter(extra))}"):
        cx.validate(cx.from_dict(_step(**extra)))


@pytest.mark.parametrize("key", ["collection_id", "snapshot", "mode"])
def test_step_of_requires_each_of_the_three(key):
    d = _step()
    del d["step_of"][key]
    with pytest.raises(CodexError, match=f"missing field.*{key}"):
        cx.validate(cx.from_dict(d))


def test_step_of_is_refused_below_13_and_required_at_13():
    d = _step()
    d["version"] = 11
    d["license"] = {"class": "green", "terms_sha256": None}     # `terms` is a version-13 key too
    with pytest.raises(CodexError, match="unknown field.*step_of"):
        cx.from_dict(d)
    d = _step()
    del d["step_of"]
    with pytest.raises(CodexError, match="missing field.*step_of"):
        cx.from_dict(d)
    from dataclasses import replace
    eleven = cx.from_dict({k: v for k, v in _step().items() if k != "step_of"}
                          | {"version": 11, "license": {"class": "green", "terms_sha256": None}})
    with pytest.raises(CodexError, match="version 13 Codex alone"):
        replace(eleven, step_of={"collection_id": SOURCE_ID}).to_dict()
    with pytest.raises(CodexError, match="is a step-sister"):
        cx.validate(eleven)          # a version-11 Codex of plugin "step" is not one


@pytest.mark.parametrize("mode", ["ocr", "summarize", "", None, "Describe"])
def test_the_mode_is_a_closed_enum(mode):
    with pytest.raises(CodexError, match="closed enum"):
        cx.validate(cx.from_dict(_step(mode=mode)))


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

def test_the_uid_formula_byte_for_byte():
    """09 §9.5 as amended 2026-12-06: BLAKE2b-64 over the canonical JSON of
    `[source uid, "sha256:<figure>", extra.method]`, read big-endian and
    shifted right by one bit; the uid is `step:<n>`."""
    fig = "c" * 64
    a = step.native_id("met:436535", fig, MODEL)
    assert a == step.native_id("met:436535", fig, dict(reversed(list(MODEL.items()))))
    assert isinstance(a, int) and 0 < a < 2 ** 63
    msg = ('["met:436535","sha256:' + fig + '",{"id":"' + LABEL + '","kind":"model","model":"'
           + WEIGHTS + '","prompt":"sha256:' + hashlib.sha256(PROMPT.encode()).hexdigest()
           + '"}]').encode()
    assert a == int.from_bytes(hashlib.blake2b(msg, digest_size=8).digest(), "big") >> 1
    assert step.uid("met:436535", fig, MODEL) == f"step:{a}"
    human = ('["met:436535","sha256:' + fig + '",{"id":"Anna","kind":"human"}]').encode()
    assert step.native_id("met:436535", fig, HUMAN) == int.from_bytes(
        hashlib.blake2b(human, digest_size=8).digest(), "big") >> 1


def test_one_record_per_figure_per_author():
    fig = "c" * 64
    ids = {step.native_id("met:436535", fig, m) for m in (
        MODEL, HUMAN,
        step.human_method("Marco"),
        step.model_method(LABEL, "sha256:" + "2" * 64, PROMPT),       # another weights file, one name
        step.model_method(LABEL, WEIGHTS, PROMPT + " Be brief."),     # the same model asked otherwise
        step.model_method("Qwen3.5-9B", WEIGHTS, PROMPT))}
    assert len(ids) == 6, "each author of a figure is a record of its own"
    assert step.native_id("met:436535", "d" * 64, MODEL) not in ids
    assert step.native_id("met:436536", fig, MODEL) not in ids


def test_a_collision_is_refused_and_a_repeat_is_not_one(monkeypatch):
    fig = "c" * 64
    assert len(step.check_unique([("met:1", fig, MODEL), ("met:1", fig, dict(MODEL)),
                                  ("met:1", fig, HUMAN), ("met:2", fig, MODEL)])) == 3
    monkeypatch.setattr(step.source, "native_id", lambda u, f, m: 7)
    with pytest.raises(step.StepIdCollision):
        step.source.check_unique([("met:1", fig, MODEL), ("met:1", fig, HUMAN)])


@pytest.mark.parametrize("bad", [
    None, {}, {"kind": "robot", "id": "x"},
    {"kind": "human", "id": "Anna", "model": WEIGHTS},                  # a person has no weights
    {"kind": "human", "id": ""}, {"kind": "human", "id": "Anna\nB"}, {"kind": "human", "id": " Anna"},
    {"kind": "model", "id": LABEL, "model": WEIGHTS},                   # no prompt
    {"kind": "model", "id": LABEL, "model": "1" * 64, "prompt": MODEL["prompt"]},
    {"kind": "model", "id": LABEL, "model": WEIGHTS, "prompt": PROMPT},
    dict(MODEL, engine="llama.cpp"),
])
def test_a_bad_method_is_refused(bad):
    with pytest.raises(ValueError):
        step.native_id("met:1", "c" * 64, bad)


def test_a_bad_identity_is_refused():
    with pytest.raises(ValueError):
        step.native_id("met:1", "not hex", MODEL)
    with pytest.raises(ValueError):
        step.native_id("", "c" * 64, MODEL)


# --- the record (09 §9.5, "A step-sister's record") -----------------------------

def _write_reading(root, uid="met:436535", fig="c" * 64, text="A bronze horse.", unread=None,
                   method=MODEL, **over):
    n = step.native_id(uid, fig, method)
    r = {"source": {"uid": uid, "content_hash": "e" * 32, "snapshot": "sha256:" + "f" * 64},
         "figure_sha256": fig, "figure_origin_hash": "1" * 32, "method": method, "text": text,
         "unread": unread} | over
    path = root / step.source.reading_path(n)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(r), encoding="utf-8")
    return n, path


def _docs(root):
    src = step.SOURCE
    out = []
    for ref in src.discover(SimpleNamespace(corpus_root=str(root))):
        raw = src.fetch(ref)
        out.append((ref, raw, src.parse(raw)))
    return out


def test_a_record_names_its_figure_and_its_author(tmp_path):
    n, path = _write_reading(tmp_path)
    [(_, raw, doc)] = _docs(tmp_path)
    assert doc.uid == f"step:{n}" and doc.title == "" and doc.sections == [("", "A bronze horse.")]
    assert set(doc.extra) == set(step.source.EXTRA_KEYS) == {"source", "method", "unread"}
    assert doc.extra["method"] == MODEL and doc.extra["method"]["kind"] == "model"
    assert doc.extra["unread"] is None and "run" not in doc.extra and "consistency" not in doc.extra
    assert raw.raw_hash == "1" * 32           # origin_hash: the FIGURE's BLAKE2b-128
    assert step.SOURCE.origin_of(str(path), n, None) == "met:436535#figure=" + "c" * 64


def test_a_refusal_is_a_record_with_no_sections(tmp_path):
    _write_reading(tmp_path, text="", unread="refused")
    [(_, _, doc)] = _docs(tmp_path)
    assert doc.sections == [] and doc.extra["unread"] == "refused"


def test_a_reading_without_its_figures_origin_hash_is_refused(tmp_path):
    _write_reading(tmp_path, figure_origin_hash=None)
    with pytest.raises(step.source.UnindexableDocument, match="figure_origin_hash"):
        _docs(tmp_path)


def test_an_empty_text_not_marked_unread_and_a_bad_method_are_refused(tmp_path):
    _write_reading(tmp_path, text="  ")
    with pytest.raises(step.source.UnindexableDocument, match="not marked unread"):
        _docs(tmp_path)
    _, path = _write_reading(tmp_path)
    r = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(dict(r, method={"kind": "model", "id": LABEL})), encoding="utf-8")
    with pytest.raises(step.source.UnindexableDocument, match="method"):
        _docs(tmp_path)


def test_a_model_and_a_person_describing_one_figure_are_two_records(tmp_path):
    a, _ = _write_reading(tmp_path)
    b, _ = _write_reading(tmp_path, text="A small horse, cast in bronze.", method=HUMAN)
    docs = {d.uid: d for _, _, d in _docs(tmp_path)}
    assert set(docs) == {f"step:{a}", f"step:{b}"}, "the person's replaces nothing"
    assert docs[f"step:{a}"].extra["method"] == MODEL
    assert docs[f"step:{b}"].extra["method"] == {"kind": "human", "id": "Anna"}
    origins = {step.SOURCE.origin_of(str(tmp_path / step.source.reading_path(n)), n, None) for n in (a, b)}
    assert origins == {"met:436535#figure=" + "c" * 64}, "both describe the one figure"


def test_no_tag_reaches_a_chunk(tmp_path):
    """The tags are never embedded (09 §9.5 as amended 2026-12-06): a chunk is
    cut from the record's title and sections through `layers.chunks_for_document`,
    and `extra` is neither."""
    from app.hold import vectors_build
    codex = cx.from_dict(_step())
    cx.validate(codex)
    _write_reading(tmp_path, text="A bronze horse.")
    _write_reading(tmp_path, text="A bronze horse, seen from the left.", method=HUMAN)
    records = [{"uid": doc.uid, "native_id": int(ref.native_id), "title": doc.title,
                "sections": doc.sections, "extra": doc.extra} for ref, _, doc in _docs(tmp_path)]
    chunks = vectors_build.chunks_of(codex, records)
    assert len(chunks) == 2
    tags = {LABEL, WEIGHTS, WEIGHTS.removeprefix("sha256:"), MODEL["prompt"],
            MODEL["prompt"].removeprefix("sha256:"), "Anna", "model", "human"}
    for c in chunks:
        text = c["text"] if isinstance(c["text"], str) else json.dumps(c["text"])
        assert not [t for t in tags if t in text], f"a tag reached chunk {c['id']}: {text!r}"
    assert {c["text"] for c in chunks} == {"A bronze horse.", "A bronze horse, seen from the left."}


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

def test_create_step_takes_her_source_and_name_and_nothing_else(tmp_path, monkeypatch):
    import argparse
    from app import config, louise

    def ns(**k):
        return argparse.Namespace(**({"plugin": "step", "recipe": None, "step_of": "met",
                                      "name": "met-described", "root": str(tmp_path)} | k))
    with pytest.raises(CodexError, match="no --recipe"):
        louise.cmd_create(ns(recipe="x.json"))
    with pytest.raises(CodexError, match="--of"):
        louise.cmd_create(ns(step_of=None))
    # no describer is asked at create (2026-12-06): with none configured, what
    # refuses is her source, which this root does not hold
    monkeypatch.setattr(config, "image_to_text_model", lambda: None)
    with pytest.raises(CodexError, match="no collections under"):
        louise.cmd_create(ns())
    assert list(tmp_path.iterdir()) == [], "nothing is made before every field is determined"


def test_the_step_plugin_is_registered_with_no_acquisition():
    from app.acquire.specs import ACQUIRE_REGISTRY
    from app.collections import PLUGIN_REGISTRY
    assert PLUGIN_REGISTRY["step"].source_id == "step"
    assert "step" not in ACQUIRE_REGISTRY, "her origin is her authors' descriptions: nothing is acquired"


def test_parse_reads_only_what_fetch_read_and_a_tampered_author_is_refused(tmp_path):
    from app.plugins.base import UnindexableDocument
    from tests.origin_coverage import assert_covered
    _, path = _write_reading(tmp_path)
    _write_reading(tmp_path, uid="met:1", text="", unread="refused")
    src = step.SOURCE
    refs = list(src.discover(SimpleNamespace(corpus_root=str(tmp_path))))
    assert len(refs) == 2, "a refusal is a result, and a record (09 §9.5)"
    for ref in refs:
        assert assert_covered(src, ref, tmp_path), "parse reads only what fetch read"
    ref = next(r for r in refs if r.locator == str(path))
    r = json.loads(path.read_text(encoding="utf-8"))
    # another author written into a reading is another identity: refused
    path.write_text(json.dumps(dict(r, method=HUMAN)), encoding="utf-8")
    with pytest.raises(UnindexableDocument, match="gives step:"):
        src.parse(src.fetch(ref))


def test_her_license_names_both_terms_in_order_and_their_combined_hash():
    cx.validate(cx.from_dict(_step()))
    d = _step()
    d["license"]["terms"] = d["license"]["terms"][::-1]
    with pytest.raises(CodexError, match="in that order"):
        cx.validate(cx.from_dict(d))
    d = _step()
    t = "sha256:" + "2" * 64
    d["license"] = {"class": "yellow", "terms_sha256": "sha256:" + "0" * 64,
                    "terms": [{"of": "source", "sha256": None}, {"of": "method", "sha256": t}]}
    with pytest.raises(CodexError, match="H over the canonical"):
        cx.validate(cx.from_dict(d))
    d["license"]["terms_sha256"] = "sha256:" + licensing.combined_terms_sha256(None, t)
    cx.validate(cx.from_dict(d))
    d = _step()
    del d["license"]["terms"]
    with pytest.raises(CodexError, match="license.terms"):
        cx.validate(cx.from_dict(d))


def test_her_records_carry_no_plate():
    """The operator, 2026-11-30: "the preview thumbnail for the met go in the
    collection and not in met described" — a rendering for display is a VIEW
    (CLAUDE.md), so her records carry no plate."""
    d = _step()
    d["record_line"] = 2
    with pytest.raises(CodexError, match="record_line is 1"):
        cx.validate(cx.from_dict(d))
