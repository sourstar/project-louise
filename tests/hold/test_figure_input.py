"""A figure vector's input is its IMAGE EMBEDDER's own (operator, 2026-12-15,
verbatim: "Match the model: bicubic at 1120, tell Architecture and make is
permanent: an image embedder must carry these information so that a collection
using it adopts the optimal setting automatically. If the original image is
smaller it shall not be upscaled since no new details can be generated, only
embedding time will increase"; docs/notes/figure-embeddings.md D10).

- `describer.fitted` is llama.cpp's `mtmd_image_preprocessor_longest_edge`
  target, so the engine copies what Louise sends and resamples nothing more;
- the figure is resampled once, with Pillow's BICUBIC, and never enlarged but
  for the engine's own grid;
- the embedder carries the rule (app/hold/image_embedders.py) and a recipe
  naming its projector takes it with nothing typed;
- the Codex admits the rule on a figures side only (09 §9.3, amended)."""
from __future__ import annotations

import io
import json
import math
import random

import numpy as np
import pytest
from PIL import Image

from app.hold import codex as cx, default_space, describer, image_embedders, template
from app.hold.codex import CodexError
from tests.hold.test_codex_figures import _v16

NEMOTRON = image_embedders.NEMOTRON_351
RULE = NEMOTRON.input()


def _engine_target(w: int, h: int, longest: int = 1120, patch: int = 14, merge: int = 2):
    """llama.cpp 7c02357 tools/mtmd/mtmd-image.cpp, `get_target_size` of the
    longest-edge preprocessor with `calc_size_preserved_ratio`, transcribed
    with its own number types: the floor step in doubles, the scale and the
    alignment in floats (numpy.float32)."""
    if True:                                            # image_floor_before_align
        ratio = float(max(w, h)) / longest
        if ratio > 1.0:
            w, h = math.floor(w / ratio), math.floor(h / ratio)
    align = patch * merge
    edge = min(longest, max(w, h))
    f32 = np.float32
    scale = min(f32(edge) / f32(w), f32(edge) / f32(h))
    return (int(math.ceil(f32(f32(w) * scale) / f32(align))) * align,
            int(math.ceil(f32(f32(h) * scale) / f32(align))) * align)


def _png(w: int, h: int, seed: int = 1, mode: str = "RGB") -> bytes:
    rng = np.random.default_rng(seed)
    im = Image.fromarray(rng.integers(0, 256, (h, w, 3), dtype=np.uint8), "RGB").convert(mode)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


# ---- the size: the engine's own ------------------------------------------------

@pytest.mark.parametrize("size, want", [
    ((4000, 3000), (1120, 840)), ((3000, 4000), (840, 1120)), ((1121, 700), (1120, 700)),
    ((1000, 700), (1008, 700)), ((18, 18), (28, 28)), ((5, 300), (28, 308)),
    ((8192, 5461), (1120, 756)), ((60, 3000), (28, 1120)), ((1120, 1120), (1120, 1120)),
    ((1401, 802), (1120, 644)), ((777, 333), (784, 336)),
])
def test_the_size_is_the_engines_target(size, want):
    assert describer.fitted(*size, 1120, 28) == want == _engine_target(*size)


def test_the_size_agrees_with_the_engine_over_ten_thousand_shapes():
    rng = random.Random(15)
    for _ in range(10_000):
        w, h = rng.randint(1, 9000), rng.randint(1, 9000)
        if max(w, h) / 1120 > 1 and min(math.floor(w / (max(w, h) / 1120)),
                                         math.floor(h / (max(w, h) / 1120))) < 1:
            continue                                     # the engine refuses those too
        assert describer.fitted(w, h, 1120, 28) == _engine_target(w, h), (w, h)


def test_a_prepared_figure_is_one_the_engine_copies():
    """Its sides are on the grid and within max_side, so the engine's own
    target for it is its size: `img_tool::resize` copies, and the pixels the
    model sees are the ones `input_sha256` covers."""
    for w, h in ((4000, 3000), (1000, 700), (18, 18), (5, 300), (1121, 700)):
        tw, th = describer.fitted(w, h, 1120, 28)
        assert (tw % 28, th % 28) == (0, 0) and max(tw, th) <= 1120
        assert _engine_target(tw, th) == (tw, th)
        assert describer.fitted(tw, th, 1120, 28) == (tw, th)


def test_a_smaller_figure_is_never_enlarged_but_for_the_grid():
    """The operator: "If the original image is smaller it shall not be
    upscaled". Within max_side a side grows by the grid's rounding alone —
    under 28 px, the rounding the engine applies to whatever it is sent."""
    rng = random.Random(7)
    for _ in range(2_000):
        w, h = rng.randint(1, 1120), rng.randint(1, 1120)
        tw, th = describer.fitted(w, h, 1120, 28)
        assert 0 <= tw - w < 28 and 0 <= th - h < 28, (w, h, tw, th)


def test_a_larger_figure_fits_max_side_and_keeps_its_shape():
    for w, h in ((4000, 3000), (2241, 1120), (8192, 5461), (1500, 1499)):
        tw, th = describer.fitted(w, h, 1120, 28)
        assert max(tw, th) == 1120
        assert abs(tw / th - w / h) < 28 / min(tw, th)


def test_a_side_brought_below_one_pixel_is_refused_as_the_engine_refuses_it():
    with pytest.raises(ValueError, match="below one pixel"):
        describer.fitted(100_000, 10, 1120, 28)


# ---- the pixels: one bicubic resample from the original --------------------------

def test_the_figure_is_resampled_once_with_bicubic():
    raw = _png(1000, 700)
    p = describer.prepare_by_rule(raw, RULE)
    assert p.size == (1008, 700)
    want = Image.open(io.BytesIO(raw)).convert("RGB").resize((1008, 700), Image.Resampling.BICUBIC)
    assert Image.open(io.BytesIO(p.encoded)).convert("RGB").tobytes() == want.tobytes()
    assert p.input_sha256 == __import__("hashlib").sha256(want.tobytes()).hexdigest()
    lanczos = describer.prepare(raw, max_side=1120, filter="lanczos", grid=28)
    assert lanczos.input_sha256 != p.input_sha256, "the filter is the rule's, not a default"


def test_a_figure_already_on_the_grid_is_not_resampled():
    raw = _png(560, 336, seed=3)
    p = describer.prepare_by_rule(raw, RULE)
    assert p.size == (560, 336)
    assert Image.open(io.BytesIO(p.encoded)).tobytes() == Image.open(io.BytesIO(raw)).tobytes()


def test_a_reading_keeps_its_rule():
    """A step-sister's reading (09 §9.3 `step_of.method.input`) is not an
    image embedder's: LANCZOS, the round-half-even size, no grid — every held
    reading's input_sha256 stays what it was."""
    raw = _png(1500, 1001, seed=5)
    p = describer.prepare(raw, max_side=1120)
    assert p.size == describer.scaled(1500, 1001, 1120) == (1120, 747)
    want = Image.open(io.BytesIO(raw)).convert("RGB").resize((1120, 747), Image.Resampling.LANCZOS)
    assert Image.open(io.BytesIO(p.encoded)).tobytes() == want.tobytes()


def test_another_pillow_or_filter_is_refused():
    for resizer in ("pillow-0.0.0/bicubic", "pillow-0.0.0/lanczos", describer.resizer_name() + "x",
                    "pil/bicubic", None):
        with pytest.raises(ValueError, match="other pixels are other inputs"):
            describer.prepare_by_rule(_png(40, 40), dict(RULE, resizer=resizer))
    with pytest.raises(ValueError):
        describer.resizer_name("nearest")


# ---- the embedder carries it ------------------------------------------------------

def test_the_default_projector_is_an_embedder_the_platform_knows():
    assert NEMOTRON.projector == default_space.FIGURES["projector"]
    assert image_embedders.of(default_space.FIGURES["projector"]) is NEMOTRON
    assert "input" not in default_space.FIGURES, "the embedder carries it; nothing to type"
    assert RULE == {"max_side": 1120, "format": "png", "grid": 28,
                    "resizer": describer.resizer_name("bicubic")}


def test_a_recipe_naming_the_projector_takes_its_input():
    assert template.figure_input({"projector": NEMOTRON.projector}) == RULE
    assert template.figure_input({"projector": NEMOTRON.projector, "input": {"max_side": 560}}) \
        == dict(RULE, max_side=560), "what the recipe states stands; the rest is the embedder's"


def test_another_projector_takes_the_readings_rule():
    assert template.figure_input({"projector": "sha256:" + "9e" * 32, "input": {"max_side": 560}}) \
        == {"max_side": 560, "format": "png", "resizer": describer.resizer_name()}
    assert image_embedders.of("sha256:" + "9e" * 32) is None and image_embedders.of(None) is None


# ---- the Codex (09 §9.3, amended 2026-12-15) ------------------------------------

def test_a_figures_side_holds_the_embedders_rule_inside_its_space_id():
    with_rule = cx.from_dict(_v16(input=dict(RULE)))
    cx.validate(with_rule)
    assert json.loads(with_rule.canonical())["space"]["figures"]["input"] == RULE
    assert cx.loads(with_rule.canonical()) == with_rule
    other = cx.from_dict(_v16(input=dict(RULE, grid=14)))
    assert other.space_id != with_rule.space_id, "the grid is part of the function"


@pytest.mark.parametrize("bad, match", [
    (dict(RULE, grid=0), "grid"), (dict(RULE, grid=True), "grid"), (dict(RULE, grid=1121), "grid"),
    (dict(RULE, grid="28"), "grid"), (dict(RULE, resizer="pillow-12.3.0/nearest"), "resizer"),
    (dict(RULE, extra=1), "unknown field"),
])
def test_a_wrong_figure_rule_is_refused(bad, match):
    with pytest.raises(CodexError, match=match):
        cx.validate(cx.from_dict(_v16(input=bad)))


def test_a_reading_names_neither_bicubic_nor_a_grid():
    for bad in (dict(RULE), {"max_side": 1120, "format": "png",
                             "resizer": describer.resizer_name(), "grid": 28}):
        with pytest.raises(CodexError):
            cx._validate_figure_input(bad, "step_of.method.input")
    cx._validate_figure_input({"max_side": 1120, "format": "png",
                               "resizer": describer.resizer_name()}, "step_of.method.input")
