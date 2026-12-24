"""The grow profile's two boxes, Text and Images (07 §7.8 `embed_text`,
`embed_figures`; operator, 2026-12-24: "Embedding mode rules any kind of
embedding. Embedding of text and images must be different check boxes in the
grow profile page"; docs/notes/figures-embed-stage.md).

The embed mode rules both: off embeds nothing, whatever is checked (the 12-18
rule stands). While it embeds, each box decides its own kind. Not stated:
checked, so no held collection changes at the deploy."""
from __future__ import annotations

import tomllib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.engines import collection_file, collections as collections_mod
from app.hold import figure_embed as fe
from app.store import config, db


def _c(mode="all", text=None, figures=None, side=True):
    space = SimpleNamespace(figures=SimpleNamespace() if side else None)
    return SimpleNamespace(name="met", embed_mode_default=mode, embed_text=text, embed_figures=figures,
                           codex=SimpleNamespace(space=space))


@pytest.mark.parametrize("mode, text, figures, want_text, want_images", [
    ("all", None, None, True, True),          # not stated: checked
    ("lazy", None, None, True, True),
    ("off", None, None, False, False),        # the mode rules every kind
    ("off", True, True, False, False),        # ...whatever is checked
    ("all", False, None, False, True),        # images only: the Met's case
    ("all", None, False, True, False),
    ("p2p", False, False, False, False),
])
def test_the_mode_rules_both_and_each_box_its_own_kind(mode, text, figures, want_text, want_images):
    c = _c(mode, text, figures)
    assert collections_mod.text_embed_of(c)[0] is want_text
    assert collections_mod.figures_embed_of(c)[0] is want_images


def test_the_mode_in_force_is_the_one_asked_where_the_caller_read_it():
    c = _c("all")
    assert collections_mod.text_embed_of(c, text_mode="off")[0] is False
    assert collections_mod.figures_embed_of(c, text_mode="off")[0] is False


def test_a_space_with_no_figures_side_has_no_images_box():
    on, why = collections_mod.figures_embed_of(_c(side=False))
    assert on is False and "no figures side" in why


def _file():
    return collections_mod.config_toml_path("gutenberg")


def test_the_text_box_is_set_through_the_one_writer_and_carried(isolated_config):
    collection_file.set_values("gutenberg", {"embed_text": "false"})
    assert tomllib.loads(_file().read_text(encoding="utf-8"))["embed_text"] is False
    c = collections_mod.by_name("gutenberg")
    assert c.embed_text is False and collections_mod.text_embed_of(c)[0] is False
    # carried through a rewrite of another value
    collection_file.set_values("gutenberg", {"share": "true"})
    assert collections_mod.by_name("gutenberg").embed_text is False
    # "default" removes the line: checked again
    collection_file.set_values("gutenberg", {"embed_text": "default"})
    assert "embed_text" not in tomllib.loads(_file().read_text(encoding="utf-8"))
    assert collections_mod.text_embed_of(collections_mod.by_name("gutenberg"))[0] is True


def test_an_images_box_on_a_space_with_no_figures_side_is_refused_and_nothing_written(isolated_config):
    before = _file().read_bytes()
    with pytest.raises(collection_file.SetRefused, match="no figures side"):
        collection_file.set_values("gutenberg", {"embed_figures": "true"})
    assert _file().read_bytes() == before


def test_a_box_that_is_not_true_or_false_is_refused(isolated_config):
    with pytest.raises(collection_file.SetRefused, match="true or false"):
        collection_file.set_values("gutenberg", {"embed_text": "maybe"})


def test_the_library_posts_the_two_boxes_and_the_card_reads_them(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    from app.surfaces.api import app
    with TestClient(app) as client:
        client.headers["X-Admin-Token"] = "sekrit"
        r = client.post("/admin/library/gutenberg/embed-kinds", json={"text": False})
        assert r.status_code == 200, r.text
        kinds = r.json()["embed_kinds"]
        assert kinds["text"] is False and kinds["images"] is None     # no figures side: no box
        # its images box is refused where it has no images
        r = client.post("/admin/library/gutenberg/embed-kinds", json={"images": True})
        assert r.status_code == 400 and "no images" in r.text
    assert collections_mod.by_name("gutenberg").embed_text is False


def test_figures_work_off_reads_the_mode_first_then_the_box_from_the_file(isolated_config, monkeypatch):
    c = collections_mod.by_name("gutenberg")
    monkeypatch.setattr(db, "model_work_off", lambda col, **kw: "gutenberg: embed is off")
    assert fe.figures_work_off(c) == "gutenberg: embed is off"
    monkeypatch.setattr(db, "model_work_off", lambda col, **kw: None)
    assert fe.figures_work_off(c) is None
    # the box unchecked in the file, read as it is now (not the object's word)
    path = _file()
    path.write_text(path.read_text(encoding="utf-8") + "embed_figures = false\n", encoding="utf-8")
    assert "Images box" in fe.figures_work_off(c)


def test_the_text_producer_stands_down_on_an_unchecked_text_box(isolated_config, monkeypatch):
    """The embed stage offers nothing to the encoder while the Text box is
    unchecked, and marks nothing (an idle, not an error)."""
    from app.node import worker, worker_shared
    collection_file.set_values("gutenberg", {"embed_text": "false", "embed": "all"})
    c = collections_mod.by_name("gutenberg")
    said: list[str] = []
    monkeypatch.setattr(worker_shared, "_idle", lambda why, repeat=True: said.append(why) or False)
    monkeypatch.setattr(worker_shared, "_live_collection", lambda col: c)
    con = db.connect(c)
    try:
        db.set_scope(con, {**db.get_scope(con), "embed_mode": "all"})
        assert worker._producer_step(con, c) is False
    finally:
        con.close()
    assert said and "Text box" in said[-1]


def test_the_images_box_is_written_and_carried_by_every_rewrite(isolated_config):
    """The round trip tests/test_toml_roundtrip.py cannot take (its fixture's
    space has no figures side, where the loader refuses the key): the box
    stated is what `_fields` carries and the file's writer writes."""
    import dataclasses
    path = _file()
    c = dataclasses.replace(collections_mod.by_name("gutenberg"), embed_figures=False)
    fields = collection_file._fields(c, collection_file._raw(path))
    assert fields["embed_figures"] is False
    text = collection_file._codex_toml_text(path, **fields)
    assert tomllib.loads(text)["embed_figures"] is False
    unstated = collection_file._fields(dataclasses.replace(c, embed_figures=None), collection_file._raw(path))
    assert "embed_figures" not in tomllib.loads(collection_file._codex_toml_text(path, **unstated))
