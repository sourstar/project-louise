"""tests/hold/test_calibration_images.py — the FIGURE calibration set is what
09 §9.12 fixes ("The figure set"), and the one this platform ships spans the
regimes it exists to span.

docs/09-formats.md §9.12; docs/notes/figure-embeddings.md D5.
"""
import hashlib
import io
import json

import pytest

from app.hold import calibration as cal
from app.hold import describer
from app.hold.calibration import CalibrationError


def a_png(seed: int) -> bytes:
    from PIL import Image
    im = Image.new("RGB", (3 + seed % 5, 2 + seed % 7), (seed % 256, 7, 9))
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def a_set(n=cal.IMAGE_SIZE):
    raws = [a_png(i) for i in range(n)]
    return raws, [cal.image_name(r, "image/png") for r in raws]


def a_platform(tmp_path, raws, names):
    d = tmp_path / "calibration"
    (d / cal.IMAGE).mkdir(parents=True)
    for r, n in zip(raws, names):
        (d / cal.IMAGE / n).write_bytes(r)
    (d / f"{cal.IMAGE}.jsonl").write_bytes(cal.render_images(names))
    return d


# ---- the file's bytes -----------------------------------------------------

def test_a_figure_is_named_by_the_hash_of_its_bytes_and_its_type():
    raw = a_png(1)
    assert cal.image_name(raw, "image/png") == hashlib.sha256(raw).hexdigest() + ".png"
    assert cal.image_name(raw, "image/jpeg").endswith(".jpg")
    with pytest.raises(CalibrationError, match="image/webp"):
        cal.image_name(raw, "image/webp")


def test_a_line_is_index_then_name_compact_and_newline_terminated():
    line = cal.image_line(3, "ab" * 32 + ".gif")
    assert line == b'{"i":3,"image":"' + b"ab" * 32 + b'.gif"}\n'
    assert list(json.loads(line)) == ["i", "image"]


def test_the_file_round_trips_and_its_id_is_its_hash():
    _, names = a_set()
    data = cal.render_images(names)
    assert cal.parse_images(data) == names
    assert cal.set_id(data) == "sha256:" + hashlib.sha256(data).hexdigest()
    assert data.count(b"\n") == cal.IMAGE_SIZE


def test_a_set_is_exactly_32_figures():
    _, names = a_set(31)
    with pytest.raises(CalibrationError, match="is 32 figures, got 31"):
        cal.render_images(names)


def test_a_duplicate_wastes_a_probe_and_is_refused():
    _, names = a_set()
    names[9] = names[2]
    with pytest.raises(CalibrationError, match="figures 2 and 9 are the same bytes"):
        cal.check_images(names)


@pytest.mark.parametrize("bad", ["x.png", "AB" * 32 + ".png", "ab" * 32 + ".webp",
                                 "ab" * 32, "../" + "ab" * 32 + ".png"])
def test_a_name_that_is_not_a_hash_and_an_extension_is_refused(bad):
    _, names = a_set()
    names[0] = bad
    with pytest.raises(CalibrationError, match="figure 0 is named"):
        cal.check_images(names)


def test_a_hole_in_the_index_is_refused():
    _, names = a_set()
    lines = cal.render_images(names).split(b"\n")
    lines[4] = cal.image_line(5, names[4]).rstrip(b"\n")
    with pytest.raises(CalibrationError, match="line 4: index is 5"):
        cal.parse_images(b"\n".join(lines))


def test_an_extra_key_is_refused():
    _, names = a_set()
    data = cal.render_images(names).replace(b'{"i":0,', b'{"i":0,"x":1,', 1)
    with pytest.raises(CalibrationError, match="keys are exactly i and image"):
        cal.parse_images(data)


def test_bytes_written_otherwise_are_refused():
    """Pretty-printed is the same JSON and another id: 09 §9.12 writes one form."""
    _, names = a_set()
    data = cal.render_images(names).replace(b'{"i":0,"image"', b'{"i": 0,"image"', 1)
    with pytest.raises(CalibrationError, match="not as 09 §9.12 writes it"):
        cal.parse_images(data)


# ---- the platform's copy -----------------------------------------------------

def test_load_gives_the_figures_bytes_in_set_order(tmp_path):
    raws, names = a_set()
    d = a_platform(tmp_path, raws, names)
    sid, got = cal.load_images(d)
    assert got == raws
    assert sid == cal.set_id(cal.render_images(names))


def test_a_figure_whose_bytes_are_others_is_refused(tmp_path):
    """The line names the figure by its hash, so the id binds the figures:
    a file swapped under its name is another set."""
    raws, names = a_set()
    d = a_platform(tmp_path, raws, names)
    (d / cal.IMAGE / names[7]).write_bytes(a_png(99))
    with pytest.raises(CalibrationError, match="figure 7: .* does not hash to its name"):
        cal.load_images(d)


def test_a_missing_figure_is_named(tmp_path):
    raws, names = a_set()
    d = a_platform(tmp_path, raws, names)
    (d / cal.IMAGE / names[30]).unlink()
    with pytest.raises(CalibrationError, match=f"figure 30 \\({names[30]}\\) is not in"):
        cal.load_images(d)


def test_a_platform_with_no_figure_set_says_so(tmp_path):
    with pytest.raises(CalibrationError, match="ships no figure calibration set"):
        cal.load_images(tmp_path)


def test_verify_refuses_a_platform_whose_set_hashes_otherwise(tmp_path):
    raws, names = a_set()
    d = a_platform(tmp_path, raws, names)
    sid, _ = cal.load_images(d)
    assert cal.verify_images(sid, d) == raws
    with pytest.raises(CalibrationError, match="the Codex names sha256:00"):
        cal.verify_images("sha256:" + "00" * 32, d)


# ---- the set this platform actually ships --------------------------------

def _shipped():
    sid, figures = cal.load_images()
    sources = json.loads((cal.SETS_DIR / f"{cal.IMAGE}.sources.json").read_bytes())
    return sid, figures, sources


def test_the_shipped_figure_set_is_32_figures_each_prepared_at_both_sizes():
    """Every figure goes through the rule the stage uses (`describer.prepare`)
    at the two sizes D9 measures: a figure that does not decode would fail
    every engine's gate, and the set exists to fail engines, not itself."""
    from PIL import Image
    _, figures, _ = _shipped()
    assert len(figures) == cal.IMAGE_SIZE
    for max_side in (1120, 560):
        for raw in figures:
            p = describer.prepare(raw, max_side=max_side)
            with Image.open(io.BytesIO(p.encoded)) as im:
                assert im.mode == "RGB" and im.size == p.size
                assert max(p.size) <= max_side


def test_the_shipped_set_spans_sizes_shapes_and_modes():
    """What a figure set is FOR (09 §9.12): the tiny and the large, the wide
    and the tall, colour, palette and greyscale — line art, halftones, maps."""
    _, figures, sources = _shipped()
    assert [s["image"] for s in sources] == cal.parse_images(
        (cal.SETS_DIR / f"{cal.IMAGE}.jsonl").read_bytes())
    sizes = [(s["width"], s["height"]) for s in sources]
    assert min(max(w, h) for w, h in sizes) < 32          # a degenerate figure
    assert sum(max(w, h) > 1120 for w, h in sizes) >= 1     # one the rule scales down
    assert sum(max(w, h) > 560 for w, h in sizes) >= 8      # several at 560
    assert any(h > 3 * w for w, h in sizes)                 # tall
    assert any(w > 1.7 * h for w, h in sizes)               # wide
    assert {s["mode"] for s in sources} >= {"RGB", "P", "L"}
    assert {s["image"].rsplit(".", 1)[1] for s in sources} >= {"png", "jpg"}
    assert len({s["book"] for s in sources}) == 8
    for s, raw in zip(sources, figures):
        assert s["bytes"] == len(raw)


def test_the_shipped_figure_sets_id_is_stable():
    """The id is the file's hash, and every Codex whose space embeds figures
    names it forever: a changed set is a NEW set and a new id, never a
    correction. `tools/build_image_calibration_set.py` reproduces it from
    the eight illustrated epubs `calibration/image.sources.json` names."""
    sid, _, _ = _shipped()
    assert sid == ("sha256:2922d3dd6328a7326c09c75df34c574c"
                   "2120553777ba049c1acc84ba217b69fa")


def test_the_figure_set_is_no_text_sets_candidate():
    """`hold embedder calibrate` finds a text set among the platform's
    `*.jsonl`; the figure set lives beside them and is not one (it broke the
    re-creation path once, 2026-12-13: "keys are exactly i and text")."""
    from app.hold import calibrate
    from app.hold.codex import CodexError
    sid, texts = calibrate.load_set(None)
    assert len(texts) == cal.SIZE and sid == cal.load("text")[0]
    image_id, _, _ = _shipped()
    with pytest.raises(CodexError, match="ships no calibration set"):
        calibrate.load_set(image_id)
