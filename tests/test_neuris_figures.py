"""NeuRIS parser 6: the manifestation zip's images are the record's figures
(docs/notes/figure-embeddings.md step 8; app/rage/figures.py's plates)."""
from __future__ import annotations

import hashlib
from pathlib import Path

from app.engines import plugin_io
from app.plugins.base import DiscoverState
from app.plugins.neuris import SOURCE, ldml
from app.plugins.neuris import source as nsrc
from app.rage import figures as plates
from tests import neuris_support as ns

JPG = b"\xff\xd8\xff\xe0" + b"jpeg plate" * 20
PNG = b"\x89PNG\r\n\x1a\n" + b"png twin" * 20


def _files(**over) -> dict[str, bytes]:
    _gen, d = ns.directory(ns.S101)
    files = {p.name: p.read_bytes() for p in sorted(d.iterdir())}
    files["bild_1.jpg"], files["bild_1.png"] = JPG, PNG
    files.update(over)
    return files


def _laid(tmp_path, files=None, xml_edit=None) -> tuple[dict, object]:
    files = dict(files or _files())
    if xml_edit is not None:
        files["regelungstext-1.xml"] = xml_edit(files["regelungstext-1.xml"])
    root = tmp_path / "c"
    ns.lay_out(root, ns.S101, data=ns.zip_bytes(ns.S101, files=files),
               api=ns.api_json(ns.S101, main=files["regelungstext-1.xml"]))
    (ref,) = [r for r in SOURCE.discover(DiscoverState(corpus_root=root)) if r.error is None]
    return {"native_id": ref.native_id, "path": ref.locator}, ref


def _doc(plugin, row):
    return plugin_io.canonical_doc(plugin, row)


def _section(doc, needle: str) -> str:
    return next(t for h, t in doc.sections if needle in h)


def test_an_image_of_the_text_is_a_figure_where_it_stands(tmp_path):
    row, _ = _laid(tmp_path)
    doc = _doc(SOURCE, row)
    (f,) = doc.figures
    assert f.href.endswith("/bild_1.jpg") and f.href.startswith(ns.S101)
    assert (f.sha256, f.bytes, f.seq, f.media_type, f.carried) == \
        (hashlib.sha256(JPG).hexdigest(), len(JPG), 0, "image/jpeg", True)
    text = _section(doc, "§ 5")
    assert text.count("[Illustration]") == 1, "Gutenberg's marker, once, in the article that places it"
    assert sum(t.count("[Illustration") for _, t in doc.sections) == len(doc.figures)
    assert ldml.TOKEN_OPEN not in "".join(t for _, t in doc.sections)
    assert not any("[Illustration" in h for h, _ in doc.sections)


def test_an_image_member_no_text_places_is_unplaced(tmp_path):
    row, _ = _laid(tmp_path)
    doc = _doc(SOURCE, row)
    assert [(g["part"].rsplit("/", 1)[-1], g["why"]) for g in doc.origin_gaps] == [("bild_1.png", "unplaced")]
    assert "image-missing" not in [i.code for i in doc.issues]


def test_an_image_the_zip_does_not_hold_is_absent_and_leaves_no_marker(tmp_path):
    files = _files()
    del files["bild_1.jpg"]
    row, _ = _laid(tmp_path, files)
    doc = _doc(SOURCE, row)
    assert doc.figures == []
    assert "[Illustration" not in _section(doc, "§ 5")
    gaps = {g["part"]: g["why"] for g in doc.origin_gaps}
    assert gaps == {"bild_1.jpg": "absent", f"{ns.S101}/1991-01-01/bild_1.png": "unplaced"}
    assert "image-missing" in [i.code for i in doc.issues]


def test_the_alt_text_is_the_caption(tmp_path):
    def alt(xml: bytes) -> bytes:
        return xml.replace(b'class="type-tif units-72"', b'class="type-tif units-72" alt="Muster  des\nSiegels"', 1)
    row, _ = _laid(tmp_path, xml_edit=alt)
    doc = _doc(SOURCE, row)
    assert "[Illustration: Muster des Siegels]" in _section(doc, "§ 5")
    assert doc.figures[0].caption == "Muster des Siegels"


def test_parser_5_carries_no_figure_and_every_article_without_an_image_is_unchanged(tmp_path):
    row, _ = _laid(tmp_path)
    five = SOURCE.at_parser_version(5)
    assert isinstance(five, nsrc.NeurisSourceV5)
    old, new = _doc(five, row), _doc(SOURCE, row)
    assert old.figures == [] and old.origin_gaps == []
    assert "[Illustration" not in "".join(t for _, t in old.sections)
    assert [h for h, _ in old.sections] == [h for h, _ in new.sections]
    changed = [h for (h, a), (_, b) in zip(old.sections, new.sections) if a != b]
    assert len(changed) == 1 and "§ 5" in changed[0], "the text of an article without an image keeps its vectors"
    assert old.extra == new.extra and old.raw_hash == new.raw_hash


def test_the_container_pass_reads_the_plate_from_the_zip(tmp_path):
    row, _ = _laid(tmp_path)
    doc = _doc(SOURCE, row)
    f = doc.figures[0]
    got = dict(plugin_io.figure_items(SOURCE, row, {f.sha256: f.href}))
    assert got == {f.sha256: JPG}
    assert SOURCE.read_figures(Path(row["path"]), int(row["native_id"]), {f.sha256: f.href}) == {f.sha256: JPG}


def test_tokens_are_left_only_when_figures_are_asked_for():
    _gen, d = ns.directory(ns.S101)
    xml = (d / "regelungstext-1.xml").read_bytes()
    flat = "".join(b.text for a in ldml.parse_main(xml).act.articles for b in a.blocks)
    marked = "".join(b.text for a in ldml.parse_main(xml, figures=True).act.articles for b in a.blocks)
    assert ldml.TOKEN_OPEN not in flat
    assert marked.count(ldml.TOKEN_OPEN) == 1 and "bild_1.jpg" in marked


def test_figure_token_takes_the_file_of_the_portal_url():
    t = ldml.figure_token("https://www.ris.bund.de/eli/bund/x/bild%201.jpg", " a\n b ")
    assert t == ldml.TOKEN_OPEN + "bild 1.jpg" + ldml.TOKEN_SEP + "a b" + ldml.TOKEN_CLOSE
    assert ldml.strip_tokens("x" + t + "y") == "xy"


def test_an_image_outside_the_sections_is_placed_in_extra_after_them():
    m = "e/g/"
    members = {m + "regelungstext-1.xml": b"<x/>", m + "a.png": b"A", m + "b.png": b"B"}
    sections = [("§ 1", "before " + ldml.figure_token("a.png") + " after")]
    extra = {"preamble": ["p"], "article_notes": [{"article": "1", "notes": ["see " + ldml.figure_token("b.png", "B")]}]}
    out, figs, gaps = nsrc.place_plates(sections, extra, members, m + "regelungstext-1.xml")
    assert [f.href for f in figs] == [m + "a.png", m + "b.png"] and [f.seq for f in figs] == [0, 1]
    assert out[0][1] == "before " + plates.marker("") + " after"
    assert extra["article_notes"][0]["notes"][0] == "see " + plates.marker("B")
    assert gaps == []


def test_a_record_without_images_is_as_before(tmp_path):
    root = tmp_path / "c"
    ns.lay_out(root, ns.S1016)
    (ref,) = list(SOURCE.discover(DiscoverState(corpus_root=root)))
    row = {"native_id": ref.native_id, "path": ref.locator}
    old, new = _doc(SOURCE.at_parser_version(5), row), _doc(SOURCE, row)
    assert new.figures == [] and new.origin_gaps == []
    assert (old.sections, old.extra, old.title) == (new.sections, new.extra, new.title)


def test_the_recipe_carries_figures_and_keeps_the_shared_text_space():
    """docs/notes/neuris-recipe.toml through the real loader: record_line 3,
    the figures side outside the shared block, and the text space the one
    legi and eurlex hold (A1m: the space without its figures is admitted)."""
    import copy

    from app.node import node_create
    from app.hold import collection as col
    from tests import test_eurlex_recipe as eu

    recipe = copy.deepcopy(node_create._recipe(str(eu.ROOT / "docs" / "notes" / "neuris-recipe.toml")))
    assert eu.SHARED_BLOCK in (eu.ROOT / "docs" / "notes" / "neuris-recipe.toml").read_text(encoding="utf-8")
    recipe["space"]["encoder"]["engine"] = dict(eu.DUMMY_ENGINE)
    recipe["space"]["figures"]["engine"] = dict(eu.DUMMY_ENGINE, options={
        "Model": "${WEIGHTS}", "MMProj": "${WEIGHTS:MMProj}", "Embeddings": True})
    recipe["space"].setdefault("tolerance", "0.99")     # measured by `new`, never typed
    dry = col.dry_codex("neuris", recipe, platform_image=eu.PLATFORM)
    assert dry.version == 16 and dry.record_line == 3
    fi = dry.space.figures
    assert fi.projector == "sha256:4f0eace17a7ad68f10dfd65970ded4980a02a3f8f3ef715186e374ba049a34bf"
    assert fi.input["max_side"] == 1120 and fi.calibration["set"].startswith("sha256:2922d3dd")
    legal = col.dry_codex("eurlex", eu._with_engine(), platform_image=eu.PLATFORM)
    assert dry.space_id != legal.space_id
    assert legal.space_id in dry.admitted_spaces, "the held text vectors are this space's (A1m)"
