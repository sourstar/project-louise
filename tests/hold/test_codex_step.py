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
import re
from types import SimpleNamespace

import pytest

from app.engines import licensing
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
         "model": {"weights": "sha256:" + "1" * 64,
                   "precision": "F16", "label": "Qwen3.6-35B-A3B"},
         "engine": engine,
         "prompt": {"sha256": hashlib.sha256(PROMPT.encode()).hexdigest(), "text": PROMPT},
         "decoding": {"temperature": 0, "seed": 0, "max_tokens": 512, "top_k": 1},
         "input": {"max_side": 1024, "format": "png", "resizer": "pillow-12.3.0/lanczos"},
         "set": SET_ID, "config": "sha256:" + "3" * 64}
    m.update(method)
    d["step_of"] = {"collection_id": SOURCE_ID, "snapshot": "2026-11", "method": m}
    d["license"] = {"class": "green", "terms_sha256": None,
                    "terms": [{"of": "source", "sha256": None}, {"of": "own", "sha256": None}]}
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
    b = cx.from_dict(_step(input={"max_side": 768, "format": "png", "resizer": "pillow-12.3.0/lanczos"}))
    assert a.collection_id != b.collection_id, "another method is another collection"
    assert a.space_id == b.space_id, "the space is how text becomes vectors; the method is upstream"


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
    # 09 §9.5, byte for byte: BLAKE2b-64 over the canonical JSON of [uid, "sha256:<hex>"]
    msg = ('["met:436535","sha256:' + fig + '"]').encode()
    expect = int.from_bytes(hashlib.blake2b(msg, digest_size=8).digest(), "big") >> 1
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


# --- the record (09 §9.5, "A step-sister's record") -----------------------------

def _write_reading(root, uid="met:436535", fig="c" * 64, text="A bronze horse.", unread=None,
                   **over):
    n = step.native_id(uid, fig)
    r = {"source": {"uid": uid, "content_hash": "e" * 32, "snapshot": "sha256:" + "f" * 64},
         "figure_sha256": fig, "figure_origin_hash": "1" * 32, "text": text,
         "consistency": {"input_sha256": "2" * 64,
                         "output_sha256": hashlib.sha256(text.encode()).hexdigest()},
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


def test_a_record_names_its_figure_and_no_run(tmp_path):
    n, path = _write_reading(tmp_path)
    [(ref, raw, doc)] = _docs(tmp_path)
    assert doc.uid == f"step:{n}" and doc.title == "" and doc.sections == [("", "A bronze horse.")]
    assert set(doc.extra) == set(step.source.EXTRA_KEYS) == {"source", "consistency", "unread"}
    assert doc.extra["unread"] is None and "run" not in doc.extra
    assert raw.raw_hash == "1" * 32           # origin_hash: the FIGURE's BLAKE2b-128
    assert step.SOURCE.origin_of(str(path), n, None) == "met:436535#figure=" + "c" * 64


def test_a_refusal_is_a_record_with_no_sections(tmp_path):
    n, _ = _write_reading(tmp_path, text="", unread="refused")
    [(_, _, doc)] = _docs(tmp_path)
    assert doc.sections == [] and doc.extra["unread"] == "refused"
    assert doc.extra["consistency"]["output_sha256"] == hashlib.sha256(b"").hexdigest()


def test_a_reading_without_its_figures_origin_hash_is_refused(tmp_path):
    _write_reading(tmp_path, figure_origin_hash=None)
    with pytest.raises(step.source.UnindexableDocument, match="figure_origin_hash"):
        _docs(tmp_path)


def test_an_empty_text_not_marked_unread_and_a_wrong_hash_are_refused(tmp_path):
    _write_reading(tmp_path, text="  ")
    with pytest.raises(step.source.UnindexableDocument, match="not marked unread"):
        _docs(tmp_path)
    _write_reading(tmp_path, consistency={"input_sha256": "2" * 64, "output_sha256": "0" * 64})
    with pytest.raises(step.source.UnindexableDocument, match="consistency"):
        _docs(tmp_path)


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
        [{"of": "source", "sha256": f"sha256:{a}"}, {"of": "own", "sha256": f"sha256:{b}"}])).hexdigest()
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
    from app.store import config
    from app.surfaces import louise

    def ns(**k):
        return argparse.Namespace(**({"plugin": "step", "recipe": None, "step_of": "met",
                                      "name": "met-described", "root": str(tmp_path)} | k))
    with pytest.raises(CodexError, match="no --recipe"):
        louise.cmd_create(ns(recipe="x.json"))
    with pytest.raises(CodexError, match="--of"):
        louise.cmd_create(ns(step_of=None))
    monkeypatch.setattr(config, "image_to_text_model", lambda: None)
    with pytest.raises(CodexError, match="image_to_text"):
        louise.cmd_create(ns())
    assert list(tmp_path.iterdir()) == [], "nothing is made before every field is determined"


def test_the_step_plugin_is_registered_with_no_acquisition():
    from app.acquire.specs import ACQUIRE_REGISTRY
    from app.engines.collections import PLUGIN_REGISTRY
    assert PLUGIN_REGISTRY["step"].source_id == "step"
    assert "step" not in ACQUIRE_REGISTRY, "her origin is her method: nothing is acquired"


def test_parse_reads_only_what_fetch_read_and_a_tampered_text_is_refused(tmp_path):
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
    path.write_text(json.dumps(dict(r, text="Something else.")), encoding="utf-8")
    with pytest.raises(UnindexableDocument, match="consistency"):
        src.parse(src.fetch(ref))


def test_the_describers_model_file_is_pinned_by_sha256():
    """Option B (operator, 2026-11-29): Louise's own config names the model."""
    for bad in (None, "", "3" * 64, "sha256:short"):
        with pytest.raises(cx.CodexError, match="config"):
            cx.validate(cx.from_dict(_step(config=bad)))
    d = _step()
    del d["step_of"]["method"]["config"]
    with pytest.raises(cx.CodexError, match="config"):
        cx.validate(cx.from_dict(d))


def test_the_model_is_the_loads_weights_and_a_projector_key_is_refused():
    d = _step()
    d["step_of"]["method"]["model"]["projector"] = "sha256:" + "2" * 64
    with pytest.raises(CodexError, match="projector"):
        cx.validate(cx.from_dict(d))


def test_her_license_names_both_terms_in_order_and_their_combined_hash():
    cx.validate(cx.from_dict(_step()))
    d = _step()
    d["license"]["terms"] = d["license"]["terms"][::-1]
    with pytest.raises(CodexError, match="in that order"):
        cx.validate(cx.from_dict(d))
    d = _step()
    t = "sha256:" + "2" * 64
    d["license"] = {"class": "yellow", "terms_sha256": "sha256:" + "0" * 64,
                    "terms": [{"of": "source", "sha256": None}, {"of": "own", "sha256": t}]}
    with pytest.raises(CodexError, match="H over the canonical"):
        cx.validate(cx.from_dict(d))
    d["license"]["terms_sha256"] = "sha256:" + licensing.combined_terms_sha256(None, t)
    cx.validate(cx.from_dict(d))
    d = _step()
    del d["license"]["terms"]
    with pytest.raises(CodexError, match="license.terms"):
        cx.validate(cx.from_dict(d))


def test_a_thumbnail_in_her_method_is_refused():
    """The operator, 2026-11-30: "the preview thumbnail for the met go in the
    collection and not in met described" — a rendering for display is a VIEW
    (CLAUDE.md), so her method makes none and her records carry no plate."""
    d = _step()
    d["step_of"]["method"]["thumbnail"] = {"max_side": 600, "format": "png",
                                           "resizer": "pillow-12.3.0/lanczos"}
    with pytest.raises(CodexError, match="thumbnail"):
        cx.validate(cx.from_dict(d))
    d = _step()
    d["record_line"] = 2
    with pytest.raises(CodexError, match="record_line is 1"):
        cx.validate(cx.from_dict(d))


# --- the attribution check (operator, 2026-12-06, "B"; 09 §9.3 step_of.method.check)

CHECK_TEXT = "The record states:\n{record}\nIt disagrees:\n{disagreements}\nRewrite it."


def _check(**over) -> dict:
    from app.hold import attribution
    c = {"version": attribution.VERSION,
         "fields": {"makers": ["creators", "extra.artistDisplayName"], "begin": "extra.objectBeginDate",
                    "end": "extra.objectEndDate", "date": None},
         "prompt": {"sha256": hashlib.sha256(CHECK_TEXT.encode()).hexdigest(), "text": CHECK_TEXT}}
    c.update(over)
    return c


def test_a_method_with_a_check_validates_and_the_check_is_inside_collection_id():
    with_ = cx.from_dict(_step(check=_check()))
    cx.validate(with_)
    without = cx.from_dict(_step())
    assert with_.collection_id != without.collection_id and with_.space_id == without.space_id


@pytest.mark.parametrize("over, words", [
    ({"version": 4}, "check.version"),
    ({"fields": {"makers": [], "begin": None, "end": None, "date": None}}, "makers"),
    ({"fields": {"makers": ["extra.a b"], "begin": None, "end": None, "date": None}}, "makers"),
    ({"fields": {"makers": ["creators"], "begin": "title", "end": None, "date": None}}, "begin"),
    ({"fields": {"makers": ["creators.label"], "begin": None, "end": None, "date": None}}, "makers"),
    ({"fields": {"makers": ["creators"], "begin": "extra.a..b", "end": None, "date": None}}, "begin"),
    ({"fields": {"makers": ["creators"], "begin": None, "end": "extra.a.", "date": None}}, "end"),
    ({"fields": {"makers": ["creators"], "begin": None, "end": None, "date": "extra.a.b c"}}, "date"),
    ({"prompt": {"sha256": hashlib.sha256(b"Rewrite.").hexdigest(), "text": "Rewrite."}}, "{record}"),
    ({"prompt": {"sha256": "0" * 64, "text": CHECK_TEXT}}, "sha256"),
    ({"extra": 1}, "check"),
])
def test_a_malformed_check_is_refused(over, words):
    with pytest.raises(CodexError, match=re.escape(words)):
        cx.validate(cx.from_dict(_step(check=_check(**over))))


def test_a_check_may_read_a_key_inside_an_extra_value():
    """09 §9.3, amended 2026-12-12: the Louvre's dates are items of
    `extra.dateCreated`, read as `extra.dateCreated.startYear`."""
    f = {"makers": ["creators", "extra.creator.label"], "begin": "extra.dateCreated.startYear",
         "end": "extra.dateCreated.endYear", "date": "extra.displayDateCreated",
         "object": ["extra.objectType.label"], "medium": "extra.materials.text"}
    cx.validate(cx.from_dict(_step(check=_check(fields=f))))


_V1 = {"makers": ["creators"], "begin": None, "end": None, "date": None}


def test_a_version_2_check_may_read_the_objects_names_and_medium_and_a_version_1_may_not():
    """(Version 3 since 2026-12-07: version 2 was never held and is not kept.)"""
    """Operator, 2026-12-07, "A": the object kind and material against the
    record (app/hold/object_check.py); a version-1 Codex validates as it was."""
    from app.hold import attribution
    at_v = attribution.VERSION
    v2 = _V1 | {"object": ["extra.objectName", "title"], "medium": "extra.medium"}
    cx.validate(cx.from_dict(_step(check=_check(version=at_v, fields=v2))))
    cx.validate(cx.from_dict(_step(check=_check(version=1, fields=dict(_V1)))))
    cx.validate(cx.from_dict(_step(check=_check(version=at_v, fields=dict(_V1)))))
    with pytest.raises(CodexError, match="object"):
        cx.validate(cx.from_dict(_step(check=_check(version=1, fields=v2))))
    for bad in ({"object": []}, {"object": ["creators"]}, {"medium": "title"}, {"medium": ["extra.medium"]}):
        with pytest.raises(CodexError, match="object|medium"):
            cx.validate(cx.from_dict(_step(check=_check(version=at_v, fields=_V1 | bad))))


def test_a_record_keeps_its_readings_check(tmp_path):
    chk = {"version": 1, "read": 'Signed "A. Cain".', "disagreed": [{"kind": "maker", "said": '"A. Cain"'}],
           "corrected": "Signed.", "correction": None, "still": [], "cut": []}
    _write_reading(tmp_path, text="Signed.", check=chk, read_key="9" * 64)
    [(_, _, doc)] = _docs(tmp_path)
    assert doc.extra["check"] == chk and set(doc.extra) == set(step.source.CHECK_EXTRA_KEYS)
    _write_reading(tmp_path, text="Signed.", check={"read": 3})
    with pytest.raises(step.source.UnindexableDocument, match="check"):
        _docs(tmp_path)


def test_version_2_was_never_held_and_is_refused():
    from app.hold import attribution
    assert attribution.VERSIONS == (1, 3)
    with pytest.raises(CodexError, match="check.version"):
        cx.validate(cx.from_dict(_step(check=_check(version=2, fields=dict(_V1)))))
