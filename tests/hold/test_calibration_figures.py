"""tests/hold/test_calibration_figures.py — the FIGURE reference: `create`
embeds the figure set with the space's figure run, writes its hash into
`space.figures.calibration.vectors` and stores the vectors in the member as
`figure_vectors` (09 §9.12, amended 2026-12-13; docs/notes/figure-embeddings.md
D5). A space without figures is byte for byte what it was.
"""
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from app.hold import calibration as cal, collection as col, describer, shard as shard_mod
from app.hold import template
from app.hold.calibration import CalibrationError
from app.hold.codex import CodexError
from app.hold.template import TemplateError
from tests.hold.conftest import KEY, PLATFORM, fake_embed, fake_query_embed
from tests.hold.test_template import SPACE, VALIDATION, recipe

NOW = "2026-12-13T00:00:00Z"
DIM = 768
PROJECTOR = "sha256:" + "9e" * 32
TREE = "sha256:" + "5d" * 32
FIGURE_ENGINE = {"name": "localai/llama-cpp", "build": TREE[7:19], "variant": None,
                 "image": TREE, "args": ["${BACKEND}/run.sh", "--addr", "127.0.0.1:${PORT}"],
                 "env": {"GGML_SYCL_ENABLE_DNN": "0"}, "device": "intel-arc-b70",
                 "options": {"Model": "${WEIGHTS}", "MMProj": "${WEIGHTS:MMProj}",
                             "Embeddings": True}}
RULE = {"max_side": 560, "format": "png", "resizer": describer.resizer_name()}


def fake_embed_figures(prepared, *, dim=DIM):
    """A deterministic stand-in for the figure run: each vector a function of
    the PREPARED figure's pixels, so the test sees what the run was given."""
    out = []
    for p in prepared:
        assert isinstance(p, describer.Prepared)
        seed = int.from_bytes(hashlib.sha256(p.input_sha256.encode()).digest()[:8], "little")
        out.append(np.random.default_rng(seed).standard_normal(dim).astype(np.float32).tolist())
    return out


def figure_recipe(**figures_over):
    figures = {"projector": PROJECTOR, "engine": dict(FIGURE_ENGINE),
               "input": {"max_side": 560},
               "calibration": {"set": cal.load_images()[0]}}
    figures.update(figures_over)
    validation = dict(VALIDATION, checks=list(VALIDATION["checks"]) + ["figures"],
                      sample=dict(VALIDATION["sample"], figures={"shards": "0.05"}))
    slicing = dict(template.default_slicing(template.source_for("gutenberg")), container="jsonl")
    return recipe(space=dict(SPACE, figures=figures, exactness="exact",
                             document={"instruction": "passage: "}),
                  record_line=2, validation=validation, slicing=slicing)


def created(root: Path, r=None, **kw):
    kw.setdefault("embed_figures", fake_embed_figures)
    kw.setdefault("embed", fake_embed)
    codex = col.create_from_recipe(root, "gutenberg", r or figure_recipe(),
                                   platform_image=PLATFORM,
                                   embed_query=fake_query_embed, key=KEY, now=NOW, **kw)
    return codex, root / "gutenberg" / "shard"


# ---- the reference ------------------------------------------------------------

def test_the_figure_reference_is_the_prepared_set_embedded_and_normalised():
    _, figures = cal.load_images()
    asked = []

    def embed(prepared):
        asked.extend(prepared)
        return fake_embed_figures(prepared)

    v, h = cal.build_figure_member(figures, embed, rule=RULE, normalise=True, dim=DIM)
    assert v.shape == (cal.IMAGE_SIZE, DIM) and v.dtype == np.float32
    assert np.allclose(np.linalg.norm(v, axis=1), 1.0, atol=1e-6)
    assert h == cal.tensor_hash(v)
    assert [p.input_sha256 for p in asked] == [
        describer.prepare(f, max_side=560).input_sha256 for f in figures], \
        "the stage's own preparation, in set order"
    assert max(max(p.size) for p in asked) == 560


def test_another_pillow_is_other_pixels_and_is_refused():
    _, figures = cal.load_images()
    with pytest.raises(CalibrationError, match="other pixels are other inputs"):
        cal.figure_inputs(figures, dict(RULE, resizer="pillow-1.0.0/lanczos"))


def test_a_figure_run_that_answers_the_wrong_count_or_width_is_refused():
    _, figures = cal.load_images()
    with pytest.raises(CalibrationError, match="31 vectors for 32 calibration figures"):
        cal.build_figure_member(figures, lambda p: fake_embed_figures(p)[:31],
                                rule=RULE, normalise=True, dim=DIM)
    with pytest.raises(CalibrationError, match=r"\(32, 768\)"):
        cal.build_figure_member(figures, lambda p: fake_embed_figures(p, dim=512),
                                rule=RULE, normalise=True, dim=DIM)


# ---- the member ---------------------------------------------------------------

def test_figure_vectors_travel_with_their_headers_or_not_at_all(tmp_path):
    v = np.zeros((cal.SIZE, 4), np.float32)
    env_ = cal.envelope_of(v)
    fv = np.ones((cal.IMAGE_SIZE, 4), np.float32)
    heads = {"figures_set": "sha256:" + "01" * 32, "figures_engine": "e" * 12,
             "figures_weights": "sha256:" + "02" * 32}
    for bad in ({"figure_vectors": fv}, {"figures": heads},
                {"figure_vectors": fv, "figures": dict(heads, extra="x")}):
        with pytest.raises(CalibrationError, match="figure reference vectors with exactly"):
            cal.write_member(tmp_path / "m.safetensors", v, env_, set_id_="sha256:" + "03" * 32,
                             encoder_weights="sha256:" + "04" * 32, key="k",
                             encoder_engine="e" * 12, **bad)
    p = tmp_path / "m.safetensors"
    cal.write_member(p, v, env_, set_id_="sha256:" + "03" * 32,
                     encoder_weights="sha256:" + "04" * 32, key="k", encoder_engine="e" * 12,
                     figure_vectors=fv, figures=heads)
    assert np.array_equal(cal.read_figure_vectors(p, expect=cal.tensor_hash(fv)), fv)
    with pytest.raises(CalibrationError, match="hashes to"):
        cal.read_figure_vectors(p, expect="sha256:" + "00" * 32)
    from safetensors import safe_open
    with safe_open(str(p), "np") as f:
        assert {k: f.metadata()[k] for k in heads} == heads


# ---- `create` -----------------------------------------------------------------

def test_create_embeds_the_figure_set_and_writes_its_hash(tmp_path):
    codex, d = created(tmp_path)
    fi = codex.space.figures
    assert codex.version == 16
    assert fi.input == RULE, "the platform's resizer where the recipe names none"
    member, sig = shard_mod.calibration_paths(codex.space.calibration.set)
    fv = cal.read_figure_vectors(d / member, expect=fi.calibration["vectors"])
    want, h = cal.build_figure_member(cal.load_images()[1], fake_embed_figures,
                                      rule=RULE, normalise=True, dim=DIM)
    assert h == fi.calibration["vectors"] and np.array_equal(fv, want)
    # the text side is what it always was
    cal.read_member(d / member, expect_vectors=codex.space.calibration.vectors,
                    expect_envelope=codex.space.envelope)
    body = json.loads((d / sig).read_text())["body"]
    assert body["version"] == 4
    from app.hold.codex import figures_load_weights
    assert body["figures"] == {"set": fi.calibration["set"], "vectors": h,
                               "engine": fi.engine.engine_id,
                               "weights": figures_load_weights(codex.space)}


def test_a_space_without_figures_writes_the_member_it_always_did(tmp_path):
    codex, d = created(tmp_path, recipe(), embed_figures=None)
    member, sig = shard_mod.calibration_paths(codex.space.calibration.set)
    from safetensors import safe_open
    with safe_open(str(d / member), "np") as f:
        assert cal.FIGURE_VECTORS not in f.keys()
        assert not set(cal.FIGURE_HEADERS) & set(f.metadata())
    body = json.loads((d / sig).read_text())["body"]
    assert body["version"] == 2 and "figures" not in body


def test_a_figures_space_with_no_figure_run_is_refused_before_anything(tmp_path):
    with pytest.raises(CodexError, match="Name the figure run"):
        created(tmp_path, embed_figures=None)
    assert not list(tmp_path.iterdir())


def test_a_recipe_may_not_assert_the_figure_reference(tmp_path):
    r = figure_recipe(calibration={"set": cal.load_images()[0],
                                   "vectors": "sha256:" + "aa" * 32})
    with pytest.raises(TemplateError, match="never computed"):
        created(tmp_path, r)


def test_a_figure_set_this_platform_does_not_ship_is_refused_before_the_card(tmp_path):
    calls = []
    r = figure_recipe(calibration={"set": "sha256:" + "ff" * 32})
    with pytest.raises(CalibrationError, match="figure calibration set is"):
        created(tmp_path, r, embed=lambda t: calls.append(t) or fake_embed(t))
    assert not calls and not list(tmp_path.iterdir())


def test_the_figure_reference_is_outside_space_id(tmp_path):
    a, _ = created(tmp_path / "a")
    b, _ = created(tmp_path / "b",
                   embed_figures=lambda p: [list(np.roll(v, 1)) for v in fake_embed_figures(p)])
    assert a.space.figures.calibration["vectors"] != b.space.figures.calibration["vectors"]
    assert a.space_id == b.space_id and a.collection_id != b.collection_id


def test_a_known_image_embedder_gives_its_own_input_to_codex_and_reference(tmp_path):
    """RULE 2 and the operator's 2026-12-15 rule: a recipe naming Nemotron
    3.5.1's projector and no input gets the embedder's own — bicubic straight
    to its grid at 1,120 — in the Codex, and the figure reference is built
    from the same rule (the gate compares like with like)."""
    from app.hold import image_embedders
    nem = image_embedders.NEMOTRON_351
    r = figure_recipe(projector=nem.projector)
    del r["space"]["figures"]["input"]
    seen = []

    def run(prepared):
        seen.extend(prepared)
        return fake_embed_figures(prepared)

    codex, d = created(tmp_path, r, embed_figures=run)
    fi = codex.space.figures
    assert fi.input == nem.input() == {"max_side": 1120, "format": "png",
                                       "resizer": describer.resizer_name("bicubic"),
                                       "grid": 28}
    images = cal.load_images()[1]
    assert [p.input_sha256 for p in seen] == [
        describer.prepare_by_rule(f, fi.input).input_sha256 for f in images]
    for p in seen:
        w, h_ = p.size
        assert w % 28 == 0 and h_ % 28 == 0 and max(w, h_) <= 1120
    member, _ = shard_mod.calibration_paths(codex.space.calibration.set)
    want, h = cal.build_figure_member(images, fake_embed_figures, rule=fi.input,
                                      normalise=True, dim=DIM)
    assert h == fi.calibration["vectors"]
    assert np.array_equal(cal.read_figure_vectors(d / member, expect=h), want)


# ---- a derived collection inherits the figure reference with the text one ----

def _plain_and_figs(root):
    """Two collections of one text reference: `plain` embeds no figures,
    `figs` does (its space is plain's with the side added, A1m)."""
    slicing = dict(template.default_slicing(template.source_for("gutenberg")), container="jsonl")
    figured = figure_recipe()
    plain = col.create_from_recipe(
        root, "gutenberg", recipe(space=dict(SPACE, exactness="exact", document={"instruction": "passage: "}),
                                  record_line=2, slicing=slicing, validation=figured["validation"]),
        platform_image=PLATFORM, embed=fake_embed, embed_query=fake_query_embed, key=KEY, now=NOW,
        name="plain")
    figs = col.create_from_recipe(root, "gutenberg", figured, platform_image=PLATFORM, embed=fake_embed,
                                  embed_figures=fake_embed_figures, embed_query=fake_query_embed,
                                  key=KEY, now=NOW, name="figs")
    assert col._same_reference(plain, figs), "one text reference"
    return plain, figs


def test_a_sister_takes_the_member_that_holds_her_figure_reference(isolated_config, tmp_path):
    """2026-12-18: her own sister's member was the first of the same text
    reference and was copied — with no `figure_vectors`, which her Codex
    pins; a figure run found it out much later. Found by moving every field
    of the Codex in turn: `_same_reference` does not hear the figures side."""
    root = tmp_path / "collections"
    plain, figs = _plain_and_figs(root)
    child = col.derive(root, plain.collection_id, space_from=figs, key=KEY, now=NOW, name="child")
    assert child.space.figures == figs.space.figures
    member, _ = shard_mod.calibration_paths(child.space.calibration.set)
    got = cal.read_figure_vectors(root / "child" / "shard" / member,
                                  expect=child.space.figures.calibration["vectors"])
    assert got.shape == (cal.IMAGE_SIZE, DIM)


def test_a_child_whose_figure_reference_no_source_holds_is_refused_in_words(isolated_config, tmp_path):
    root = tmp_path / "collections"
    plain, figs = _plain_and_figs(root)
    with pytest.raises(CodexError, match="embeds figures, and no source it derives from holds its figure"):
        col.carry_calibration(root, figs, tmp_path / "elsewhere", plain)
    # and the same member, from the source that holds it, is taken
    col.carry_calibration(root, figs, tmp_path / "there", plain, figs)
