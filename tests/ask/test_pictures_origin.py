"""Pictures on a hit and on the record's reader page for a collection whose
pictures are ORIGIN-ONLY (04 §4.4; docs/notes/origin-only-content.md §3):
the held ones shown and offered, the others named in plain words and linked
to the origin's page, nothing fetched to show them."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from app.ask import pictures as pc
from app.hold import codex as cx
from app.plugins.louvre import SOURCE as LOUVRE
from app.rage import origin_figures as of
from tests.hold.test_origin_only import _v15

JPEG = b"\xff\xd8\xff" + b"louvre" * 100
SMALL = b"\xff\xd8\xff" + b"small" * 10
A, AT, B = ("https://collections.louvre.fr/media/a.JPG", "https://collections.louvre.fr/media/a-t.JPG",
            "https://collections.louvre.fr/media/b.JPG")


def _record():
    return {"uid": "louvre:cl010000780", "title": "La Joconde", "figures": [],
            "extra": {"url": "https://collections.louvre.fr/ark:/53355/cl010000780",
                      "displayDateCreated": "1503",
                      "image": [{"urlImage": A, "urlThumbnail": AT, "position": 0,
                                 "copyright": "© GrandPalaisRmn (musée du Louvre) / Michel Urtado"},
                                {"urlImage": B, "position": 1, "copyright": "© ADAGP, Paris"}]}}


@pytest.fixture
def louvre(tmp_path):
    root = tmp_path / "collections"
    return root, SimpleNamespace(name="louvre", plugin="louvre", codex=cx.from_dict(_v15()))


def _admitted_names(monkeypatch):
    """The plugin's real reading, its copyright rule fixed for the test: the
    first picture admitted, the ADAGP one never."""
    from app.plugins.louvre import source
    monkeypatch.setattr(source, "out_of_copyright", lambda extra: True)
    monkeypatch.setattr(source, "admitted", lambda credit: "ADAGP" not in credit)


def test_a_hit_shows_the_held_thumbnail_offers_the_image_and_names_the_rest(louvre, monkeypatch):
    _admitted_names(monkeypatch)
    root, c = louvre
    of.record(root, "louvre", A, JPEG, "image/jpeg")
    of.record(root, "louvre", AT, SMALL, "image/jpeg")
    pics = pc.of_origin(c, LOUVRE, _record(), root=root)
    assert pics["preview"]["by"] == "source"
    assert pics["preview"]["hash"] == "sha256:" + hashlib.sha256(SMALL).hexdigest(), "the thumbnail, as fetched"
    assert [d["hash"] for d in pics["downloads"]] == ["sha256:" + hashlib.sha256(JPEG).hexdigest()]
    assert "download=1" in pics["downloads"][0]["url"]
    assert pics["link"] == "https://collections.louvre.fr/ark:/53355/cl010000780" and pics["at"] == "the Louvre"
    assert pics["elsewhere"] == [{"n": 1, "says": pc.ORIGIN_SAYS["not-admitted"], "credits": ["© ADAGP, Paris"]}]


def test_nothing_fetched_yet_names_every_picture_and_links_the_origin(louvre, monkeypatch):
    _admitted_names(monkeypatch)
    root, c = louvre
    pics = pc.of_origin(c, LOUVRE, _record(), root=root)
    assert pics["preview"] is None and pics["downloads"] == []
    assert {e["says"]: e["n"] for e in pics["elsewhere"]} == {pc.ORIGIN_SAYS["not-fetched"]: 1,
                                                               pc.ORIGIN_SAYS["not-admitted"]: 1}


def test_the_ask_page_and_the_reader_page_draw_them_in_plain_words(louvre, monkeypatch):
    from app import web
    _admitted_names(monkeypatch)
    root, c = louvre
    of.record(root, "louvre", A, JPEG, "image/jpeg")
    pics = pc.of_origin(c, LOUVRE, _record(), root=root)
    hit = {"chunk_id": "louvre:780:0:1", "book_id": 780, "uid": "louvre:cl010000780", "title": "La Joconde",
           "lang": "fr", "text": "La Joconde", "source_collection": "louvre", "pictures": pics}
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": [hit], "catalog": [], "facts": [], "timings": {}})
    assert "at the Louvre ↗" in html and "1 picture under its owner&#39;s rights" in html
    assert "/api/ask/figure?" in html and "at the Met" not in html
    doc = {"header": {"title": "La Joconde", "uid": "louvre:cl010000780", "reference": "", "lang": "fr"},
           "chunks": [], "pictures": pics}
    page = web.TEMPLATES.env.get_template("reader.html").render(
        doc=doc, collection="louvre", book_id=780, highlights=[], fragment=True, plugin_label="Louvre")
    assert "reader-pictures" in page and "at the Louvre ↗" in page and "picture ↓" in page


def test_the_reader_page_asks_the_resolution_only_for_an_origin_only_collection(louvre, monkeypatch):
    from app import web
    from app.ask import figures as figures_mod
    asked = []
    monkeypatch.setattr(figures_mod, "record_of", lambda *a: asked.append(a) or None)
    met = SimpleNamespace(name="met", plugin="met", codex=SimpleNamespace(license=cx.License("green", None)))
    doc = {"header": {"uid": "met:9"}}
    web._reader_pictures(met, doc)
    assert asked == [] and "pictures" not in doc
    root, c = louvre
    from app.ask import results as ask_results
    monkeypatch.setattr(ask_results, "_root", lambda: root)
    web._reader_pictures(c, {"header": {"uid": "louvre:cl010000780"}})
    assert len(asked) == 1, "the louvre record is looked up; none held: no pictures, no error"
