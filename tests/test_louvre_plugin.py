"""The Louvre (app/plugins/louvre, app/acquire/louvre.py; docs/notes/louvre.md):
its listing from the sitemap, its units (an object's JSON, naming its own
ark), its records (every key kept, `figures: []`), the pictures it names and
which a node may fetch, its terms reproducible from the origins' bytes, and
its recipe written at Codex version 15 with the origin-only mark."""
from __future__ import annotations

import json
import tomllib
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.acquire import louvre as al
from app.acquire.spec import Endpoint, RemoteFile, Transport, TransportError
from app.plugins.base import DiscoverState, DocRef
from app.plugins.louvre import source as ls, terms

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "louvre"
SRC = ls.LouvreSource()
EP = Endpoint(transport=Transport.HTTPS, url=al.SITE)


def _raw(ark: str):
    data = (FIX / f"{ark}.json").read_bytes()
    ref = DocRef(source_id="louvre", native_id=ark, locator=str(FIX / f"{ark}.json"), mtime=0, size=len(data))
    return SRC.fetch(ref)


# ---- the terms ---------------------------------------------------------------

def test_terms_are_composed_from_the_origins_bytes_and_the_recipe_names_them():
    etalab = (ROOT / "app/plugins/legi/TERMS.txt").read_bytes()
    page = (FIX / "cgu.html").read_bytes()
    held = (ROOT / "app/plugins/louvre/TERMS.txt").read_bytes()
    assert held == terms.compose(etalab, page), "TERMS.txt is reproducible from the two origins"
    assert etalab.rstrip(b"\n") in held, "the Licence Ouverte 2.0 byte for byte"
    text = held.decode("utf-8")
    for clause in ("4.1.1.2", "strictement privé", "GrandPalaisRmn", "Adagp", "licence Ouverte « Etalab »",
                   "19 mars 2026"):
        assert clause in text, clause
    import hashlib
    r = tomllib.loads((ROOT / "docs/notes/louvre-recipe.toml").read_text(encoding="utf-8"))
    assert r["license"] == {"class": "yellow", "terms_sha256": "sha256:" + hashlib.sha256(held).hexdigest()}
    from app.acquire.specs import ACQUIRE_REGISTRY
    assert ACQUIRE_REGISTRY["louvre"].terms_text_path.read_bytes() == held


# ---- the records -------------------------------------------------------------

def test_every_key_is_kept_and_no_figure_is_in_a_record():
    for ark in ("cl010000780", "cl010254414", "cl010062370"):
        raw = _raw(ark)
        doc = SRC.parse(raw)
        obj = json.loads(raw.data)
        assert doc.uid == f"louvre:{ark}" and doc.language == "fr" and doc.figures == []
        assert set(doc.extra) == set(ls.EXTRA_KEYS)
        assert doc.extra["unlisted"] == {} and not [i for i in doc.issues if i.code == "unlisted-field"]
        for k, v in obj.items():
            if k == "modified ":
                assert doc.extra["modified"] == v, "the origin's `modified ` (sic) kept as modified"
            elif k == "title":
                assert doc.title == ls._clean(v)
            elif k != "arkId":
                assert doc.extra[k] == v, k
        assert doc.sections and doc.title in doc.sections[0][1]
        assert doc.raw_hash == ls.origin_hash(raw.data)


def test_the_joconde_names_its_creators_and_its_date():
    doc = SRC.parse(_raw("cl010062370"))
    assert doc.creators[0].startswith("Léonard de Vinci") and doc.date == "1503"
    assert "Auteur(s) : Léonard de Vinci" in doc.sections[0][1]
    assert SRC.parse(_raw("cl010000780")).date is None, "a date before year 1 is no YYYY"


def test_a_new_key_is_kept_and_said():
    raw = _raw("cl010000780")
    obj = json.loads(raw.data)
    obj["newKey"] = {"x": 1}
    doc = SRC.parse(SimpleNamespace(ref=raw.ref, data=json.dumps(obj).encode(), raw_hash="h"))
    assert doc.extra["unlisted"] == {"newKey": {"x": 1}}
    assert [i.code for i in doc.issues] == ["unlisted-field"]


def test_another_objects_json_is_refused():
    from app.plugins.base import UnindexableDocument
    raw = _raw("cl010000780")
    ref = DocRef(source_id="louvre", native_id="cl010000781", locator=raw.ref.locator, mtime=0, size=1)
    with pytest.raises(UnindexableDocument, match="another object"):
        SRC.parse(SimpleNamespace(ref=ref, data=raw.data, raw_hash="h"))


# ---- the pictures: named, and which may be fetched ---------------------------

@pytest.mark.parametrize("credit, ok", [
    ("© 2013 Musée du Louvre / Département des Arts de Byzance et des chrétientés en Orient", True),
    ("© Musée du Louvre", True),
    ("© 2010 Musée du Louvre, Dist. GrandPalaisRmn / Philippe Fuzeau", True),
    ("© 2018 GrandPalaisRmn (musée du Louvre) / Michel Urtado", True),
    ("© GrandPalaisRmn (Musée d’Orsay) / Hervé Lewandowski", False),
    ("© GrandPalaisRmn (Château de Fontainebleau)", False),
    ("© 2020 Musée du Louvre / © Adagp, Paris", False),
    ("© 2019 Muzeum Narodowe w Warszawie", False),
    ("Photo STC", False),
    ("", False),
])
def test_only_the_louvres_own_photographs_are_admitted(credit, ok):
    assert ls.admitted(credit) is ok


def test_origin_figures_reads_the_records_own_image_list():
    doc = SRC.parse(_raw("cl010062370"))
    record = {"uid": doc.uid, "extra": doc.extra, "figures": []}
    figs = SRC.origin_figures(record)
    images = sorted(doc.extra["image"], key=lambda im: im["position"])
    assert [f.url for f in figs[:2]] == [images[0]["urlImage"], images[0]["urlThumbnail"]]
    assert [f.role for f in figs[:2]] == ["image", "thumbnail"]
    assert [f.seq for f in figs] == list(range(len(figs)))
    assert all(f.admitted for f in figs), "GrandPalaisRmn for the Louvre itself"
    off = dict(doc.extra, image=[dict(images[0], urlImage="https://elsewhere.example/a.jpg")])
    assert [f.admitted for f in SRC.origin_figures({"extra": off})] == [False, True], \
        "only the Louvre's own media host"


def test_the_plugin_declares_origin_only_figures_and_is_registered():
    from app import collections as collections_mod
    assert collections_mod.PLUGIN_REGISTRY["louvre"] is not None
    assert SRC.origin_only == ("figures",) and SRC.license_class.value == "yellow"


# ---- the listing -------------------------------------------------------------

INDEX = b"""<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://collections.louvre.fr/media/sitemap/sitemap0.xml</loc></sitemap>
  <sitemap><loc>https://collections.louvre.fr/media/sitemap/sitemap1.xml</loc></sitemap>
</sitemapindex>"""


def _part(*entries) -> bytes:
    urls = "".join(
        f"<url><loc>{loc}</loc>" + (f"<lastmod>{lm}</lastmod>" if lm else "") + "</url>" for loc, lm in entries)
    return ('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            'xmlns:xhtml="http://www.w3.org/1999/xhtml">' + urls + "</urlset>").encode()


PARTS = {
    "media/sitemap/sitemap0.xml": _part(("https://collections.louvre.fr/", None),
                                        ("https://collections.louvre.fr/ark:/53355/cl010000780",
                                         "2025-08-25T16:37:36+02:00"),
                                        ("https://collections.louvre.fr/en/ark:/53355/cl010000780",
                                         "2025-08-25T16:37:36+02:00")),
    "media/sitemap/sitemap1.xml": _part(("https://collections.louvre.fr/ark:/53355/cl010062370",
                                         "2026-01-12T09:00:00+01:00")),
}


class _Client:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, timeout=None):
        self.asked.append(url)
        path = url.removeprefix(al.SITE + "/")
        body = INDEX if path == al.INDEX else self.pages.get(path)
        return httpx.Response(200 if body is not None else 404, content=body or b"",
                              request=httpx.Request("GET", url))


def test_the_listing_reads_every_part_and_dates_each_object(monkeypatch):
    import contextlib
    drawn = []
    monkeypatch.setattr(al.budget, "acquire_bytes", lambda n: drawn.append(n))
    client = _Client(PARTS)
    listing = al.LouvreListing(client_factory=lambda: contextlib.nullcontext(client))
    files = list(listing.list(EP, None))
    assert [f.rel_path for f in files] == ["objects/cl010000/cl010000780.json", "objects/cl010062/cl010062370.json"]
    assert files[0].remote == "ark:/53355/cl010000780.json"
    assert files[0].mtime == al.lastmod_seconds("2025-08-25T16:37:36+02:00") == 1756132656
    assert len(client.asked) == 3 and sum(drawn) == len(INDEX) + sum(len(p) for p in PARTS.values()), \
        "the index and every part, every byte from the budget"
    assert listing.reports() == ["listing: 2 objects in 2 sitemap part(s)"]


def test_a_part_that_cannot_be_read_fails_the_listing(monkeypatch):
    import contextlib
    monkeypatch.setattr(al.budget, "acquire_bytes", lambda n: None)
    client = _Client({"media/sitemap/sitemap0.xml": PARTS["media/sitemap/sitemap0.xml"]})
    with pytest.raises(TransportError, match="404"):
        list(al.LouvreListing(client_factory=lambda: contextlib.nullcontext(client)).list(EP, None))
    with pytest.raises(TransportError, match="not one of its parts"):
        al.parts_of(INDEX.replace(b"media/sitemap/sitemap1.xml", b"elsewhere.xml"))
    with pytest.raises(TransportError, match="without a lastmod"):
        al.objects_of(_part(("https://collections.louvre.fr/ark:/53355/cl010000780", None)))


# ---- the units -----------------------------------------------------------------

class _Transport:
    def __init__(self, answers):
        self.answers = answers

    def fetch_one(self, endpoint, remote, dest, resume_from):
        a = self.answers[remote.remote]
        if isinstance(a, int):
            req = httpx.Request("GET", f"{endpoint.url}/{remote.remote}")
            err = httpx.HTTPStatusError("gone", request=req, response=httpx.Response(a, request=req))
            raise TransportError(f"{a}") from err
        Path(dest).write_bytes(a)
        return len(a)


def test_a_unit_lands_whole_and_must_name_its_own_ark(tmp_path):
    good = (FIX / "cl010000780.json").read_bytes()
    t = _Transport({"ark:/53355/cl010000780.json": good, "ark:/53355/cl010000781.json": good})
    units = al.LouvreUnits(t)
    dest = tmp_path / al.unit_path("cl010000780")
    assert units.fetch(EP, RemoteFile(rel_path=al.unit_path("cl010000780")), dest) == len(good)
    assert dest.read_bytes() == good
    other = tmp_path / al.unit_path("cl010000781")
    with pytest.raises(TransportError, match="another object"):
        units.fetch(EP, RemoteFile(rel_path=al.unit_path("cl010000781")), other)
    assert not other.exists() and not list(other.parent.glob("*.staged")), "never written"


def test_an_object_not_served_is_asked_again_only_when_its_lastmod_moves(tmp_path):
    units = al.LouvreUnits(_Transport({"ark:/53355/cl010000782.json": 404}))
    rel = al.unit_path("cl010000782")
    with pytest.raises(TransportError):
        units.fetch(EP, RemoteFile(rel_path=rel, mtime=100), tmp_path / rel)
    col = SimpleNamespace(corpus_dir=tmp_path)
    assert units.unserved([RemoteFile(rel_path=rel, mtime=100)], col) == {rel}, "same lastmod: left out"
    assert units.unserved([RemoteFile(rel_path=rel, mtime=200)], col) == set(), "its lastmod moved"
    assert units.unserved([RemoteFile(rel_path=rel, mtime=100)], col) == set(), "and the entry is gone"


def test_discover_finds_every_landed_unit_in_ark_order(tmp_path):
    for ark in ("cl010062370", "cl010000780"):
        p = tmp_path / al.unit_path(ark)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((FIX / f"{ark}.json").read_bytes())
    (tmp_path / "objects" / "cl010000" / "cl010000999.json.staged").write_bytes(b"{}")
    refs = list(SRC.discover(DiscoverState(corpus_root=tmp_path)))
    assert [r.native_id for r in refs] == ["cl010000780", "cl010062370"]



def test_parse_reads_only_the_unit_fetch_read_and_its_change_is_seen(tmp_path):
    """Under the origin-coverage guard (tests/origin_coverage.py)."""
    from tests.origin_coverage import assert_covered
    p = tmp_path / al.unit_path("cl010062370")
    p.parent.mkdir(parents=True)
    p.write_bytes((FIX / "cl010062370.json").read_bytes())
    ref = next(iter(SRC.discover(DiscoverState(corpus_root=tmp_path))))
    assert assert_covered(SRC, ref, tmp_path) == {p.resolve()}

# ---- the recipe: Codex version 15, the mark the plugin's -----------------------

def test_the_recipe_with_the_default_space_is_written_at_15_with_the_mark():
    from app.hold import codex as cx, default_space, template as tpl
    from tests.hold.conftest import PLATFORM
    from tests.hold.test_backend_engine import _backend_recipe
    r = tomllib.loads((ROOT / "docs/notes/louvre-recipe.toml").read_text(encoding="utf-8"))
    assert "space" not in r and default_space.apply(r) is not None
    r["space"]["encoder"]["engine"] = _backend_recipe()["space"]["encoder"]["engine"]
    r["space"]["tolerance"] = "0.999995"
    c = tpl.from_recipe("louvre", r, platform_image=PLATFORM,
                        calibration=("sha256:" + "1" * 64, "sha256:" + "2" * 64, None))
    cx.validate(c)
    assert c.version == cx.ORIGIN_ONLY_VERSION and c.license.origin_only == ("figures",)
    assert c.record_line == 3 and c.license.cls == "yellow" and c.plugin == "louvre"
    from app.rage import origin_only
    assert origin_only.refusal(SimpleNamespace(codex=c), "figures-all") is not None
