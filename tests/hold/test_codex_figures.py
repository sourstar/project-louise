"""The figures side of a space (operator, 2026-12-13: "Add the image embedding
to each collection holding images"; 09 §9.3 version 16,
docs/notes/figure-embeddings.md D1): `space.figures` `{projector, engine,
input, calibration}`, the projector and the input rule inside `space_id`
where declared, the engine and the calibration outside, and no space
already written moved."""
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.hold import codex as cx
from app.hold.codex import CodexError, canonical_json, digest
from tests.hold.test_codex_document_instruction import _v10, _v11

TERMS = "sha256:" + "ab" * 32
PROJECTOR = "sha256:" + "9e" * 32
TREE = "sha256:" + "5d" * 32
ENGINE = {"name": "localai/llama-cpp", "build": TREE[7:19], "variant": None, "image": TREE,
          "args": ["${BACKEND}/run.sh", "--addr", "127.0.0.1:${PORT}"],
          "env": {"GGML_SYCL_ENABLE_DNN": "0"}, "device": "intel-arc-b70",
          "options": {"Model": "${WEIGHTS}", "MMProj": "${WEIGHTS:MMProj}", "Embeddings": True}}
INPUT = {"max_side": 1120, "format": "png", "resizer": "pillow-11.3.0/lanczos"}
CALIBRATION = {"set": "sha256:" + "c1" * 32, "vectors": "sha256:" + "c2" * 32}


def _figures(**over) -> dict:
    f = {"projector": PROJECTOR, "engine": json.loads(json.dumps(ENGINE)),
         "input": dict(INPUT), "calibration": dict(CALIBRATION)}
    f.update(over)
    return f


def _v16(base=_v11, record_line=2, **over) -> dict:
    d = dict(base(), version=16, record_line=record_line)
    d["space"] = dict(d["space"], figures=_figures(**over))
    return d


def test_version_16_is_version_11_with_figures_inside_the_space():
    eleven = cx.from_dict(dict(_v11(), record_line=2))
    sixteen = cx.from_dict(_v16())
    cx.validate(sixteen)
    assert sixteen.version == cx.FIGURES_VERSION == 16
    assert sixteen.space.figures.projector == PROJECTOR
    assert sixteen.space_id != eleven.space_id, "every figure vector is a function of it"
    assert cx.loads(sixteen.canonical()) == sixteen, "round trip"
    assert json.loads(sixteen.canonical())["space"]["figures"]["input"] == INPUT
    assert "figures" not in json.loads(eleven.canonical())["space"], \
        "absent where none is declared, so no space_id already written moves"
    assert cx.written_version(sixteen.space, cx.CODEX_VERSION) == 16
    assert cx.written_version(eleven.space, cx.CODEX_VERSION) == 11, "the others as before"


def test_projector_and_input_are_the_function_engine_and_calibration_are_not():
    base = cx.from_dict(_v16())
    same = [_v16(calibration={"set": CALIBRATION["set"], "vectors": "sha256:" + "d3" * 32}),
            _v16(engine=dict(ENGINE, image="sha256:" + "6e" * 32))]
    for d in same:
        c = cx.from_dict(d)
        cx.validate(c)
        assert c.space_id == base.space_id and c.collection_id != base.collection_id
    for d in (_v16(projector="sha256:" + "8f" * 32), _v16(input=dict(INPUT, max_side=560))):
        assert cx.from_dict(d).space_id != base.space_id


def test_the_figure_load_binds_the_text_weights_and_the_projector(tmp_path):
    """09 §9.3's weights digest of a load with a second file, as the run a
    VeGa wrapper states computes it (app/vega/runs.py)."""
    from app.vega.runs import load_weights_digest
    c = cx.from_dict(_v16())
    proj = tmp_path / "mmproj.gguf"
    proj.write_bytes(b"x")
    want = load_weights_digest(c.space.encoder.weights, {"${WEIGHTS:MMProj}": str(proj)},
                               file_digest=lambda _p: PROJECTOR)
    assert cx.figures_load_weights(c.space) == want == digest(canonical_json(
        {"${WEIGHTS}": c.space.encoder.weights, "${WEIGHTS:MMProj}": PROJECTOR}))
    assert cx.figures_load_weights(cx.from_dict(_v11()).space) is None


def test_version_16_is_also_the_version_10_object_with_figures():
    c = cx.from_dict(_v16(_v10))
    cx.validate(c)
    assert c.space.document_instruction is None
    assert "document" not in json.loads(c.canonical())["space"]


def test_figures_are_unknown_below_16_and_required_at_it():
    d = _v11()
    d["space"] = dict(d["space"], figures=_figures())
    with pytest.raises(CodexError, match="unknown field.*figures"):
        cx.loads(canonical_json(d))
    d = _v16()
    del d["space"]["figures"]
    with pytest.raises(CodexError, match="missing field.*figures"):
        cx.loads(canonical_json(d))
    eleven = cx.from_dict(_v11())
    with pytest.raises(CodexError, match="declared exactly in a version 16"):
        cx.validate(replace(eleven, space=replace(eleven.space,
                                                  figures=cx.from_dict(_v16()).space.figures)))


@pytest.mark.parametrize("over, why", [
    ({"projector": "abc"}, "projector"),
    ({"engine": dict(ENGINE, args=["llama-server", "-m", "${WEIGHTS}"])}, "backend engine"),
    ({"engine": dict(ENGINE, options={"Model": "${WEIGHTS}"})}, "MMProj"),
    ({"input": dict(INPUT, format="jpeg")}, "format"),
    ({"input": dict(INPUT, resizer="pil/bicubic")}, "resizer"),
    ({"input": dict(INPUT, max_side=0)}, "max_side"),
    ({"calibration": {"set": CALIBRATION["set"]}}, "calibration"),
])
def test_a_figures_side_that_cannot_be_reproduced_is_refused(over, why):
    with pytest.raises(CodexError, match=why):
        cx.validate(cx.from_dict(_v16(**over)))


def test_the_projector_is_not_the_weights():
    d = _v16()
    d["space"]["figures"]["projector"] = d["space"]["encoder"]["weights"]
    with pytest.raises(CodexError, match="not the weights"):
        cx.validate(cx.from_dict(d))


def test_figures_belong_to_records_that_carry_them():
    with pytest.raises(CodexError, match="record_line"):
        cx.validate(cx.from_dict(_v16(record_line=1)))
    cx.validate(cx.from_dict(_v16(record_line=3)))


def test_a_near_exact_space_cannot_embed_figures():
    c = cx.from_dict(_v16())
    with pytest.raises(CodexError, match="exactness"):
        cx.validate(replace(c, space=replace(c.space, exactness=None)))


def test_origin_only_figures_are_carried_at_16_where_declared():
    """The Louvre: its pictures are origin-only AND embedded on the node that
    fetched them (04 §4.4): version 16 carries the mark where declared."""
    d = _v16(record_line=3)
    d["license"] = {"class": "yellow", "terms_sha256": TERMS, "origin_only": ["figures"]}
    c = cx.from_dict(d)
    cx.validate(c)
    assert cx.origin_only(c) == ("figures",)
    assert cx.loads(c.canonical()).collection_id == c.collection_id
    assert cx.keeps_origin_only(c, 16) == 16, "a figures space keeps 16 with the mark"
    assert cx.keeps_origin_only(c, 11) == 15, "a space without figures takes 15"
    assert cx.written_version(c.space, cx.ORIGIN_ONLY_VERSION) == 16
    d["license"]["origin_only"] = []
    with pytest.raises(CodexError, match="non-empty"):
        cx.validate(cx.from_dict(d))
    d["license"]["origin_only"] = ["figures"]
    d["record_line"] = 2
    with pytest.raises(CodexError, match="record_line 3"):
        cx.validate(cx.from_dict(d))


def test_the_template_keeps_16_for_an_origin_only_plugin():
    from app.hold import template
    louvre = SimpleNamespace(source_id="louvre", origin_only=("figures",))
    assert template._origin_only_version(louvre, 16) == 16
    assert template._origin_only_version(louvre, 11) == 15


def test_a1m_the_space_without_its_figures_has_the_same_document_vectors():
    """A1m (docs/notes/figure-embeddings.md D7): a collection re-created with
    figures admits its old space's bundles — the figures side makes figure
    vectors only — and with a query instruction, each removed alone and both."""
    eleven = cx.from_dict(dict(_v11(), record_line=2))
    sixteen = cx.from_dict(_v16())
    assert sixteen.admitted_spaces[0] == sixteen.space_id
    assert eleven.space_id in sixteen.admitted_spaces, "the same document vectors"
    assert sixteen.space_id not in eleven.admitted_spaces, "never the other way: it has no figure vectors"
    instructed = replace(sixteen, space=replace(sixteen.space, query=replace(
        sixteen.space.query, instruction="Instruct: find the passage\nQuery: ")))
    got = instructed.admitted_spaces
    no_q = instructed._space_id_of(replace(instructed.space, query=replace(instructed.space.query,
                                                                           instruction=None)))
    assert got[0] == instructed.space_id and len(got) == 4 and len(set(got)) == 4
    neither = instructed._space_id_of(replace(instructed.space, figures=None, query=replace(
        instructed.space.query, instruction=None)))
    assert got[1:] == (sixteen.space_id if sixteen.space.query.instruction is None else got[1], no_q, neither) \
        or set(got[1:]) == {instructed._space_id_of(replace(instructed.space, figures=None)), no_q, neither}


def test_a1m_a_carry_into_the_same_space_with_figures_finds_no_difference():
    from app.hold import carry
    eleven = cx.from_dict(dict(_v11(), record_line=2))
    sixteen = cx.from_dict(_v16())
    assert carry.space_differences(eleven, sixteen) == [], \
        "the text function is the same: its vectors cross, then only figures are embedded"


def test_a_carry_asks_whether_the_figures_side_is_lost():
    """2026-12-18: `space_differences` names the text function's fields and
    not the figures side, and a carry moves `lance/` whole, the `figures`
    table in it. Added is A1m; changed or removed is another function for
    the rows that would cross. The side's engine and calibration are not the
    function, as the text's are not."""
    from app.hold import carry
    eleven = cx.from_dict(dict(_v11(), record_line=2))
    sixteen = cx.from_dict(_v16())
    projector = cx.from_dict(_v16(projector="sha256:" + "77" * 32))
    resized = cx.from_dict(_v16(input={**INPUT, "max_side": 560}))
    engine = cx.from_dict(_v16(engine={**ENGINE, "device": "another"},
                               calibration={**CALIBRATION, "vectors": "sha256:" + "c3" * 32}))
    for a, b in ((sixteen, projector), (sixteen, resized), (sixteen, eleven)):
        assert carry.space_differences(a, b) == [], "the text function is one: it does not say"
        assert carry.figures_side_lost(a, b)
    for a, b in ((eleven, sixteen), (sixteen, sixteen), (sixteen, engine), (eleven, eleven)):
        assert not carry.figures_side_lost(a, b)


# ---- case F: a re-creation that adds the figures side (D7, 2026-12-15) ----
# gutenberg-nemo, made by the default before D8 and holding 4.8 M text vectors:
# `new --re-create` called the figures side "layers" and refused it, so D7's
# route — carry the text, embed the figures — could not be taken.

def test_a_re_creation_that_adds_the_figures_side_keeps_the_space():
    from app.hold import recreate
    eleven = cx.from_dict(dict(_v11(), record_line=2))
    sixteen = cx.from_dict(_v16())
    d = recreate.differences(eleven, sixteen)
    assert d["space"] == [] and "space.figures" in d["changed"], d
    assert recreate.refusal("gutenberg-nemo", eleven, sixteen) is None
    assert recreate.text_space_id(sixteen) == eleven.space_id
    assert recreate.same_text_space(eleven.space_id, sixteen), "after the forget too (the run's record)"
    assert recreate.same_text_space(sixteen.space_id, sixteen)


def test_a_figures_side_removed_or_changed_is_named_and_refused():
    from app.hold import recreate
    eleven = cx.from_dict(dict(_v11(), record_line=2))
    sixteen = cx.from_dict(_v16())
    other = cx.from_dict(_v16(projector="sha256:" + "77" * 32))
    for pred, new in ((sixteen, eleven), (sixteen, other)):
        assert recreate.differences(pred, new)["space"] == [
            "figures (the projector or the input rule its figure vectors were made with)"]
        assert "differs in figures" in recreate.refusal("c", pred, new)
        assert not recreate.same_text_space(pred.space_id, new)


def test_a_figures_side_added_with_other_layers_is_still_a_layers_difference():
    from app.hold import recreate
    eleven = cx.from_dict(dict(_v11(), record_line=2))
    d = _v16()
    d["layers"] = [dict(d["layers"][0], chunker={**d["layers"][0]["chunker"], "version": 2})]
    relayered = cx.from_dict(d)
    assert recreate.differences(eleven, relayered)["space"] == [
        "layers (their chunkers, parameters, rules or input forms)"]
    assert not recreate.same_text_space(eleven.space_id, relayered)
