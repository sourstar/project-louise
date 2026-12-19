"""The Louvre (app/plugins/louvre, app/acquire/louvre.py; docs/notes/louvre.md):
its listing from the sitemap, its units on the Met's template (an object's
JSON, naming its own ark, and its admitted pictures, landed through the Met's
loop), its records (every key kept, the held pictures its figures, the others
its origin_gaps), its terms reproducible from the origins' bytes, and its
recipe written at Codex version 15 with the origin-only mark."""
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


def _jpeg(side: int = 8, colour: int = 0) -> bytes:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (side, side), (colour, 0, 0)).save(buf, "JPEG")
    return buf.getvalue()


def _unit(root: Path, ark: str, *, pictures: bool = True) -> Path:
    """A unit as the fetch lands it: the JSON as `object.json`, each admitted
    picture beside it, RAGE's mark naming the ones withheld."""
    from app.rage import degraded
    mark = root / al.unit_path(ark)
    mark.parent.mkdir(parents=True, exist_ok=True)
    data = (FIX / f"{ark}.json").read_bytes()
    pics = al.picture_names(json.loads(data))
    if pictures:
        for i, p in enumerate(pics):
            if p.admitted:
                (mark.parent / p.name).write_bytes(_jpeg(colour=i))
    withheld = [{"part": p.name, "url": p.url, "why": p.why} for p in pics if not p.admitted]
    if withheld:
        degraded.mark(mark, why="withheld", lacks=[], withheld=withheld)
    mark.write_bytes(data)
    return mark


def _raw(ark: str, root: Path | None = None):
    import tempfile
    root = Path(tempfile.mkdtemp()) if root is None else root
    mark = _unit(root, ark)
    data = mark.read_bytes()
    ref = DocRef(source_id="louvre", native_id=al.native_id_of(ark), locator=str(mark), mtime=0,
                 size=len(data))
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

def test_every_key_is_kept_and_the_held_pictures_are_its_figures():
    for ark in ("cl010000780", "cl010254414", "cl010062370"):
        raw = _raw(ark)
        doc = SRC.parse(raw)
        obj = json.loads(raw.data)
        pics = al.picture_names(obj)
        assert doc.uid == f"louvre:{al.native_id_of(ark)}" and doc.language == "fr"
        assert [f.seq for f in doc.figures] == [i for i, p in enumerate(pics) if p.admitted]
        assert all(len(f.sha256) == 64 and f.media_type == "image/jpeg" for f in doc.figures)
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


def test_a_step_sisters_check_reads_every_stated_date_and_the_creators():
    """louvre-described (operator, 2026-12-12: "make the louvre described"):
    the Met's template — its describe prompt, and the record paths her
    attribution check reads, every stated date's span where `date` holds the
    first start year alone and none before year 1."""
    import hashlib

    from app.hold import attribution as at
    from app.hold import step_create
    from app.hold.codex import _validate_step_check
    fields = step_create.attribution_fields("louvre")
    assert fields == SRC.attribution_fields and "object" not in fields and "medium" not in fields
    assert step_create.describe_prompt("louvre") is None          # the platform's default, as the Met's
    text = "The record states:\n{record}\nIt disagrees:\n{disagreements}\nRewrite it."
    _validate_step_check({"version": at.VERSION, "fields": fields,
                          "prompt": {"sha256": hashlib.sha256(text.encode()).hexdigest(), "text": text}})

    def read(ark: str) -> at.Attribution:
        doc = SRC.parse(_raw(ark))
        return at.of_record({"creators": doc.creators, "date": doc.date, "extra": doc.extra}, fields)

    joconde = read("cl010062370")
    assert joconde.makers[0].startswith("Léonard de Vinci") and (joconde.begin, joconde.end) == (1503, 1519)
    assert joconde.date.startswith("Date de création/fabrication") and "(1503 - 1519)" in joconde.date
    assert at.disagreements('It is signed "Leonardo" and dated 1517.', joconde) == []
    assert [d.kind for d in at.disagreements("A panel painted in 1650.", joconde)] == ["date"]
    assert [d.kind for d in at.disagreements('It is signed "A. Rodin".', joconde)] == ["maker"]
    antique = read("cl010000780")
    assert (antique.begin, antique.end) == (-30, 641), "an antiquity is checked, from before year 1"
    assert at.disagreements("A 2nd-century work.", antique) == []
    assert (read("cl010254414").begin, read("cl010254414").end) == (500, 600)


def test_a_new_key_is_kept_and_said():
    raw = _raw("cl010000780")
    obj = json.loads(raw.data)
    obj["newKey"] = {"x": 1}
    doc = SRC.parse(SimpleNamespace(ref=raw.ref, data=json.dumps(obj).encode(), raw_hash="h", images=raw.images))
    assert doc.extra["unlisted"] == {"newKey": {"x": 1}}
    assert [i.code for i in doc.issues] == ["unlisted-field"]


def test_another_objects_json_is_refused():
    from app.plugins.base import UnindexableDocument
    raw = _raw("cl010000780")
    ref = DocRef(source_id="louvre", native_id=al.native_id_of("cl010000781"), locator=raw.ref.locator, mtime=0, size=1)
    with pytest.raises(UnindexableDocument, match="another object"):
        SRC.parse(SimpleNamespace(ref=ref, data=raw.data, raw_hash="h", images=raw.images))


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


def test_picture_names_reads_the_notices_own_image_list_and_renditions_marks_the_thumbnails():
    obj = json.loads((FIX / "cl010062370.json").read_bytes())
    pics = al.picture_names(obj)
    images = sorted(obj["image"], key=lambda im: im["position"])
    assert [p.url for p in pics[:2]] == [images[0]["urlImage"], images[0]["urlThumbnail"]]
    assert [p.role for p in pics[:2]] == ["image", "thumbnail"]
    assert pics[1].name == "2-" + pics[0].name, "the Met's rule: a name taken gets its order in front"
    assert all(p.admitted for p in pics), "GrandPalaisRmn for the Louvre itself"
    assert SRC.renditions({"extra": obj}) == {i for i, p in enumerate(pics) if p.role == "thumbnail"}
    off = dict(obj, image=[dict(images[0], urlImage="https://elsewhere.example/a.jpg")])
    assert [p.why for p in al.picture_names(off)] == ["not the Louvre's own media host", ""], \
        "only the Louvre's own media host"


def test_a_picture_not_held_leaves_its_seq_free_and_is_an_origin_gap(tmp_path):
    """Architecture's Q1 (b): the Met's shape — no figure entry, an
    origin_gaps "not-admitted" (withheld) or "absent" (404), never degraded
    for a withheld one."""
    from app.rage import degraded
    obj = json.loads((FIX / "cl010062370.json").read_bytes())
    for k in ("urlImage", "urlThumbnail"):                                     # not the Louvre's host
        obj["image"][0][k] = str(obj["image"][0][k]).replace("https://collections.louvre.fr/",
                                                             "https://elsewhere.example/")
    mark = tmp_path / al.unit_path("cl010062370")
    mark.parent.mkdir(parents=True)
    mark.write_bytes(json.dumps(obj).encode())
    pics = al.picture_names(obj)
    for p in pics[2:]:
        (mark.parent / p.name).write_bytes(_jpeg())
    degraded.mark(mark, why="w", lacks=[], withheld=[{"part": p.name, "url": p.url, "why": p.why}
                                                     for p in pics if not p.admitted])
    assert degraded.get(mark) is None and not degraded.is_degraded(mark), "withheld only: not degraded"
    ref = DocRef(source_id="louvre", native_id=al.native_id_of("cl010062370"), locator=str(mark), mtime=0, size=1)
    doc = SRC.parse(SRC.fetch(ref))
    assert [f.seq for f in doc.figures] == list(range(2, len(pics))), "seqs 0 and 1 kept free"
    assert doc.origin_gaps == [{"part": pics[0].name, "why": "not-admitted"},
                               {"part": pics[1].name, "why": "not-admitted"}]
    assert not [i for i in doc.issues if i.code == "degraded"]


def test_the_plugin_declares_origin_only_figures_and_is_registered():
    from app.engines import collections as collections_mod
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
    """The Louvre's web server as the listing meets it: each part under an
    ETag (Apache's, size and mtime), a 304 to that ETag sent back."""

    def __init__(self, pages):
        self.pages, self.asked, self.sent = pages, [], []

    def get(self, url, headers=None, timeout=None):
        self.asked.append(url)
        self.sent.append((headers or {}).get("If-None-Match"))
        path = url.removeprefix(al.SITE + "/")
        body = INDEX if path == al.INDEX else self.pages.get(path)
        req = httpx.Request("GET", url)
        if body is None:
            return httpx.Response(404, request=req)
        etag = f'"{len(body):x}"'
        if (headers or {}).get("If-None-Match") == etag:
            return httpx.Response(304, headers={"ETag": etag}, request=req)
        return httpx.Response(200, content=body, headers={"ETag": etag}, request=req)


def test_the_listing_reads_every_part_and_dates_each_object(monkeypatch):
    import contextlib
    drawn = []
    monkeypatch.setattr(al.budget, "acquire_bytes", lambda n: drawn.append(n))
    client = _Client(PARTS)
    now = [1765411200.0]                      # 2025-12-11
    listing = al.LouvreListing(client_factory=lambda: contextlib.nullcontext(client), clock=lambda: now[0])
    files = list(listing.list(EP, None))
    assert [f.rel_path for f in files] == ["objects/cl010000/cl010000780/object.json",
                                           "objects/cl010062/cl010062370/object.json"]
    assert files[0].remote == "ark:/53355/cl010000780.json"
    lastmod = al.lastmod_seconds("2025-08-25T16:37:36+02:00")
    assert lastmod == 1756132656
    assert files[0].mtime == al.ask_by("cl010000780", lastmod, now[0]) >= lastmod
    assert len(client.asked) == 3 and sum(drawn) == len(INDEX) + sum(len(p) for p in PARTS.values()), \
        "the index and every part, every byte from the budget"
    assert listing.reports() == ["listing: 2 objects in 2 sitemap part(s), 2 read, 0 unchanged (ETag)"]

    # B4: the next pass asks each part with its ETag; a 304 reuses it as parsed
    drawn.clear()
    now[0] += 3600
    again = list(listing.list(EP, None))
    assert [(f.rel_path, f.mtime) for f in again] == [(f.rel_path, f.mtime) for f in files]
    assert client.sent[-2:] == [f'"{len(PARTS[k]):x}"' for k in sorted(PARTS)]
    assert sum(drawn) == len(INDEX), "nothing of the parts moved"
    assert listing.reports() == ["listing: 2 objects in 2 sitemap part(s), 0 read, 2 unchanged (ETag)"]

    # a day after its last full read, each part is read in full whatever its ETag
    now[0] += al.FULL_READ_S
    list(listing.list(EP, None))
    assert client.sent[-2:] == [None, None]
    assert listing.reports()[-1].endswith("2 read, 0 unchanged (ETag)")


def test_a_part_whose_etag_moved_is_read_again(monkeypatch):
    import contextlib
    monkeypatch.setattr(al.budget, "acquire_bytes", lambda n: None)
    pages = dict(PARTS)
    client = _Client(pages)
    listing = al.LouvreListing(client_factory=lambda: contextlib.nullcontext(client), clock=lambda: 1765411200.0)
    list(listing.list(EP, None))
    pages["media/sitemap/sitemap1.xml"] = _part(
        ("https://collections.louvre.fr/ark:/53355/cl010062370", "2026-12-01T09:00:00+01:00"),
        ("https://collections.louvre.fr/ark:/53355/cl010254414", "2026-12-01T09:00:00+01:00"))
    files = list(listing.list(EP, None))
    assert [f.rel_path for f in files][-1] == al.unit_path("cl010254414")
    assert listing.reports()[-1].endswith("1 read, 1 unchanged (ETag)")


def test_a_part_that_cannot_be_read_fails_the_listing(monkeypatch):
    import contextlib
    monkeypatch.setattr(al.budget, "acquire_bytes", lambda n: None)
    client = _Client({"media/sitemap/sitemap0.xml": PARTS["media/sitemap/sitemap0.xml"]})
    with pytest.raises(TransportError, match="404"):
        list(al.LouvreListing(client_factory=lambda: contextlib.nullcontext(client)).list(EP, None))
    with pytest.raises(TransportError, match="not one of its parts"):
        al.parts_of(INDEX.replace(b"media/sitemap/sitemap1.xml", b"elsewhere.xml"))


def test_an_object_listed_without_a_lastmod_is_asked_by_its_slot(monkeypatch):
    """sitemaps.org: `<lastmod>` is optional. München, 2026-12-12: one object
    (cl020009666) listed without one refused the whole listing. It is listed
    with NO_LASTMOD and asked by its monthly slot; a lastmod that does not
    read is the same; the same object listed again with a real lastmod
    keeps it."""
    import contextlib
    monkeypatch.setattr(al.budget, "acquire_bytes", lambda n: None)
    bare, bad, twin = (f"https://collections.louvre.fr/ark:/53355/{a}"
                       for a in ("cl020009666", "cl020009667", "cl010000780"))
    part = _part((bare, None), (bad, "the twelfth of January"), (twin, None),
                 (twin, "2025-08-25T16:37:36+02:00"))
    assert al.objects_of(part) == {"cl020009666": al.NO_LASTMOD, "cl020009667": al.NO_LASTMOD,
                                   "cl010000780": al.lastmod_seconds("2025-08-25T16:37:36+02:00")}
    client = _Client({**PARTS, "media/sitemap/sitemap1.xml": part})
    now = [1765411200.0]
    listing = al.LouvreListing(client_factory=lambda: contextlib.nullcontext(client),
                               clock=lambda: now[0])
    files = {f.rel_path: f.mtime for f in listing.list(EP, None)}
    assert files[al.unit_path("cl020009666")] == al.ask_by("cl020009666", 0, now[0])
    assert files[al.unit_path("cl020009666")] <= now[0], "asked in its current slot"
    assert listing.reports()[-1].endswith("; 2 without a lastmod, asked by their monthly slot")


def test_a_sitemap_that_lists_no_object_defers_the_pass(monkeypatch):
    """The template's rule (met.py, München 2026-12-12): a catalogue that
    lists nothing is the origin's episode, deferred and asked again — never
    a listing of 0 objects planned on."""
    import contextlib

    from app.node import worker_acquire
    from app.acquire.transport_https import ListingDeferred
    monkeypatch.setattr(al.budget, "acquire_bytes", lambda n: None)
    empty = {k: _part(("https://collections.louvre.fr/", None)) for k in PARTS}
    client = _Client(empty)
    with pytest.raises(ListingDeferred, match="list no object") as got:
        list(al.LouvreListing(client_factory=lambda: contextlib.nullcontext(client)).list(EP, None))
    assert worker_acquire._origins_episode(got.value)
    with pytest.raises(ListingDeferred, match="names no part"):
        al.parts_of(b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></sitemapindex>')


# ---- the units -----------------------------------------------------------------

class _Transport:
    def __init__(self, answers):
        self.answers = answers

    def fetch_one(self, endpoint, remote, dest, resume_from):
        a = self.answers.get(remote.remote)
        if a is None and remote.remote.startswith("media/"):
            a = _jpeg()                        # a picture of the Louvre's media host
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
    assert units.fetch(EP, RemoteFile(rel_path=al.unit_path("cl010000780")), dest) == len(good) + 2 * len(_jpeg())
    assert dest.read_bytes() == good
    assert sorted(f.name for f in dest.parent.iterdir()) == sorted(
        [al.MARK] + [p.name for p in al.picture_names(json.loads(good))]), "its pictures beside it"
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



# ---- B1: every held notice asked again monthly; B3: adopted on a re-create -------

def test_a_held_notice_whose_lastmod_never_moves_is_asked_again_in_its_slot_and_not_before():
    ark, lastmod, every = "cl010000780", 1756132656, al.ASK_EVERY_S
    first = al.ask_by(ark, lastmod, 1765411200)
    start = first                                  # the slot's start: its offset hashed from the ark
    assert al.ask_by(ark, lastmod, start) == first
    assert al.ask_by(ark, lastmod, start + every - 1) == first, "not before its slot ends"
    assert al.ask_by(ark, lastmod, start + every) == first + every, "asked again in its next slot"
    assert al.ask_by(ark, start + 10, start + 5) == start + 10, "a lastmod that moves wins"
    # the re-asks spread over the month, not one day
    starts = {(al.ask_by(f"cl{n:09d}", 0, 10 * every) % every) // 86400 for n in range(3000)}
    assert len(starts) == 30


def _hold(tmp_path, ark):
    return _unit(tmp_path, ark)


def test_a_landed_notice_records_the_ask_by_it_was_fetched_under(tmp_path):
    good = (FIX / "cl010000780.json").read_bytes()
    units = al.LouvreUnits(_Transport({"ark:/53355/cl010000780.json": good}))
    rel = al.unit_path("cl010000780")
    units.fetch(EP, RemoteFile(rel_path=rel, mtime=1234), tmp_path / rel)
    assert al.read_fetched(tmp_path) == ({"cl010000780": 1234}, 1)
    assert al.LouvreUnits.held_is_current is True


def test_a_re_created_collection_adopts_its_held_notices_and_fetches_the_moved_one(tmp_path):
    """The engine adopts a held unit `prepare` does not name (held_is_current):
    after a re-create its ledger is empty, every notice pending AND held."""
    for ark in ("cl010000780", "cl010062370", "cl010254414"):
        _hold(tmp_path, ark)
    units = al.LouvreUnits(_Transport({}))
    for ark in ("cl010000780", "cl010062370", "cl010254414"):
        units._record_fetched(tmp_path, ark, 100)
    files = [RemoteFile(rel_path=al.unit_path("cl010000780"), mtime=100),
             RemoteFile(rel_path=al.unit_path("cl010062370"), mtime=100 + al.ASK_EVERY_S),   # its slot moved
             RemoteFile(rel_path=al.unit_path("cl010254414"), mtime=100),
             RemoteFile(rel_path=al.unit_path("cl010000781"), mtime=100)]                    # never held
    col = SimpleNamespace(corpus_dir=tmp_path)
    assert units.prepare(files, files, col, EP) == [al.unit_path("cl010062370")]
    # a held notice with no line (a stop between landing and recording) is asked again
    (tmp_path / al.FETCHED).write_text('{"ark": "cl010000780", "mtime": 100}\n{torn\n')
    assert units.prepare(files, files, col, EP) == [al.unit_path("cl010062370"), al.unit_path("cl010254414")]



def test_a_pass_through_the_engine_adopts_the_current_notices_and_fetches_the_moved(tmp_path):
    """End to end (Architecture's nit on 64de2908): a re-created collection —
    its engine ledger empty, its corpus and FETCHED ledger held — asks the
    origin only for the notice whose slot moved and the one never held."""
    from app.store import db
    from app.acquire import engine
    from app.acquire.spec import AcquisitionSpec, ChecksumSource, DeltaSpec, Filter
    from tests.acquire.test_common_engine import FakeInventory, _collection, _manager

    class Counted(_Transport):
        def __init__(self, answers):
            super().__init__(answers)
            self.asked = []

        def fetch_one(self, endpoint, remote, dest, resume_from):
            self.asked.append(remote.remote)
            return super().fetch_one(endpoint, remote, dest, resume_from)

    arks = ("cl010000780", "cl010062370", "cl010254414")
    transport = Counted({al.remote_of(a): (FIX / f"{a}.json").read_bytes() for a in arks})
    units = al.LouvreUnits(transport)
    collection = _collection(tmp_path, plugin="fake")
    corpus = collection.corpus_dir
    for a in arks[:2]:
        _hold(corpus, a)
        units._record_fetched(corpus, a, 100)
    files = [RemoteFile(rel_path=al.unit_path(arks[0]), mtime=100, remote=al.remote_of(arks[0])),
             RemoteFile(rel_path=al.unit_path(arks[1]), mtime=100 + al.ASK_EVERY_S, remote=al.remote_of(arks[1])),
             RemoteFile(rel_path=al.unit_path(arks[2]), mtime=100, remote=al.remote_of(arks[2]))]
    spec = AcquisitionSpec(
        source_id="fake", transport=al.Transport.HTTPS,
        endpoints=(Endpoint(transport=al.Transport.HTTPS, url=al.SITE, max_conns=1),),
        layout="one-file-per-doc", checksums=ChecksumSource(kind="none"),
        delta=DeltaSpec(mode="full-resync"), profiles={"demo": Filter(include=("objects/*",))},
        estimated_bytes={"demo": 1}, inventory=FakeInventory(files), unit_fetcher=units)
    _manager(workers=1)
    con = db.connect(collection)
    out = engine.run_acquisition(con, collection, spec, "demo")
    asked = [r for r in transport.asked if r.endswith(".json")]
    assert sorted(asked) == [al.remote_of(arks[1]), al.remote_of(arks[2])], "the current one adopted"
    assert out["adopted"] == 1
    assert al.read_fetched(corpus)[0] == {arks[0]: 100, arks[1]: 100 + al.ASK_EVERY_S, arks[2]: 100}
    assert con.execute("SELECT COUNT(*) FROM fetch_files WHERE fetch_done=1").fetchone()[0] == 3

def test_the_fetched_ledger_is_compacted_to_one_line_a_notice(tmp_path):
    units = al.LouvreUnits(_Transport({}))
    for m in range(1500):
        units._record_fetched(tmp_path, "cl010000780", m)
    units.prepare([], [], SimpleNamespace(corpus_dir=tmp_path), EP)
    assert al.read_fetched(tmp_path) == ({"cl010000780": 1499}, 1)


def test_a_compaction_on_a_full_disk_is_skipped_and_prepare_answers(tmp_path, monkeypatch):
    import errno
    units = al.LouvreUnits(_Transport({}))
    _hold(tmp_path, "cl010000780")
    for m in range(1500):
        units._record_fetched(tmp_path, "cl010000780", m)
    real = Path.write_text

    def full(self, *a, **k):
        if self.name.endswith(".tmp"):
            real(self, "partial", encoding="utf-8")
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "write_text", full)
    f = RemoteFile(rel_path=al.unit_path("cl010000780"), mtime=1499)
    col = SimpleNamespace(corpus_dir=tmp_path)
    assert units.prepare([f], [f], col, EP) == []
    assert units.prepare([RemoteFile(rel_path=f.rel_path, mtime=1500)], [], col, EP) == [f.rel_path]
    assert al.read_fetched(tmp_path)[1] == 1500 and not (tmp_path / (al.FETCHED + ".tmp")).exists()


def test_a_notice_fetched_under_the_old_picture_rule_is_revisited_once(tmp_path):
    """Operator, 2026-12-17 (rule 2): a notice whose mark names a picture the
    credit or copyright rule withheld is named revised once; a rule-1 notice
    without one is rewritten as rule 2; neither is looked at again."""
    from app.rage import degraded
    withheld, clean = "cl010000780", "cl010062370"
    for ark in (withheld, clean):
        _hold(tmp_path, ark)
    degraded.mark(tmp_path / al.unit_path(withheld), why="w", lacks=[], withheld=[
        {"part": "x.jpg", "url": "https://collections.louvre.fr/media/x.jpg",
         "why": "the credit is outside the admitted list"}])
    (tmp_path / al.FETCHED).write_text("".join(json.dumps({"ark": a, "mtime": 100}) + "\n"
                                               for a in (withheld, clean)))      # rule 1
    files = [RemoteFile(rel_path=al.unit_path(a), mtime=100) for a in (withheld, clean)]
    units = al.LouvreUnits(_Transport({}))
    col = SimpleNamespace(corpus_dir=tmp_path)
    assert units.prepare(files, files, col, EP) == [al.unit_path(withheld)]
    assert al.read_ledger(tmp_path)[1] == {clean}, "the clean one is rule 2 now"
    units._record_fetched(tmp_path, withheld, 100)                  # re-landed under rule 2
    assert units.prepare(files, files, col, EP) == []
    assert al.read_ledger(tmp_path)[1] == {withheld, clean}
    lines = al.read_ledger(tmp_path)[2]
    units.prepare(files, files, col, EP)
    assert al.read_ledger(tmp_path)[2] == lines, "nothing written once all are rule 2"


# ---- B2: a picture only of a work out of copyright --------------------------------

def _figs(extra):
    return al.picture_names(extra)


def test_a_picture_of_a_protected_work_is_held_for_local_use():
    """Operator, 2026-12-17: every picture is held for local use; the copyright
    test stays for what a share would have to ask."""
    image = [{"urlImage": "https://collections.louvre.fr/media/cache/large/x.jpg", "position": 0,
              "copyright": "© 2010 Musée du Louvre / Angèle Dequier"}]
    braque = {"image": image, "dateCreated": [{"startYear": 1953, "endYear": 1953}],
              "creator": [{"label": "Braque, Georges", "dates": [
                  {"date": "1963", "place": "Paris", "type": "date de mort"},
                  {"date": "1882", "type": "date de naissance"}]}]}
    assert [f.admitted for f in _figs(braque)] == [True]
    assert not ls.out_of_copyright(dict(braque, creator=[{"label": "Anonyme"}])), "no death year: denied"
    assert not ls.out_of_copyright({"image": image}), "no dates at all: denied"
    assert ls.out_of_copyright(dict(braque, creator=[{"dates": [{"date": "1900", "type": "date de mort"}]}]))
    assert not ls.out_of_copyright(dict(braque, creator=[
        {"dates": [{"date": "1900", "type": "date de mort"}]}, {"label": "École de Paris"}])), \
        "every creator entry must state its death"
    for ark in ("cl010062370", "cl010000780"):        # Leonardo (1519), Byzantine (641)
        assert ls.out_of_copyright(SRC.parse(_raw(ark)).extra), ark
    assert not ls.out_of_copyright(braque)

def test_discover_finds_every_landed_unit_in_ark_order(tmp_path):
    for ark in ("cl010062370", "cl010000780"):
        _unit(tmp_path, ark)
    staged = tmp_path / "objects" / "cl010000" / "cl010000999"
    staged.mkdir(parents=True)
    (staged / "object.json.staged").write_bytes(b"{}")              # a unit not landed yet
    refs = list(SRC.discover(DiscoverState(corpus_root=tmp_path)))
    assert [r.native_id for r in refs] == ["10000780", "10062370"]



def test_parse_reads_only_the_unit_fetch_read_and_its_change_is_seen(tmp_path):
    """Under the origin-coverage guard (tests/origin_coverage.py)."""
    from tests.origin_coverage import assert_covered
    p = _unit(tmp_path, "cl010062370")
    ref = next(iter(SRC.discover(DiscoverState(corpus_root=tmp_path))))
    assert assert_covered(SRC, ref, tmp_path) == {f.resolve() for f in p.parent.iterdir()}, \
        "the JSON and every picture"

# ---- the recipe: Codex version 15, the mark the plugin's -----------------------

def test_the_recipe_with_the_default_space_is_written_at_16_with_the_figures_side_and_the_mark():
    """The recipe states no [space]; its records carry figures (line 3), so
    `new` gives it the default AND the platform's figures side (D8) — the
    recipe types neither — and the Codex is 16, carrying the mark."""
    from app.hold import codex as cx, default_space, template as tpl
    from tests.hold.conftest import PLATFORM
    from tests.hold.test_backend_engine import _backend_recipe
    from tests.hold.test_calibration_figures import FIGURE_ENGINE
    r = tomllib.loads((ROOT / "docs/notes/louvre-recipe.toml").read_text(encoding="utf-8"))
    assert "space" not in r and "figures side" in (default_space.apply(r) or "")
    assert r["space"]["figures"] == default_space.FIGURES and default_space.is_default(r["space"])
    r["space"]["encoder"]["engine"] = _backend_recipe()["space"]["encoder"]["engine"]
    r["space"]["figures"]["engine"] = dict(FIGURE_ENGINE)
    r["space"]["tolerance"] = "0.999995"
    c = tpl.from_recipe("louvre", r, platform_image=PLATFORM,
                        calibration=("sha256:" + "1" * 64, "sha256:" + "2" * 64, None,
                                     "sha256:" + "3" * 64))
    cx.validate(c)
    assert c.version == cx.FIGURES_VERSION and c.license.origin_only == ("figures",)
    assert c.space.figures is not None and c.space.figures.projector == default_space.FIGURES["projector"]
    assert c.record_line == 3 and c.license.cls == "yellow" and c.plugin == "louvre"
    from app.rage import origin_only
    assert origin_only.refusal(SimpleNamespace(codex=c), "figures-all") is not None


# ---- the records build -------------------------------------------------------

def test_the_native_id_is_the_arks_number_and_its_inverse_gives_the_ark_back():
    """The platform reads a native id as an integer (pack/build `_record_of`,
    app/format/layers.py, the vector table's `book_id`): parser 3's id is the ark's
    nine digits, as the Met's is its objectID. A bijection on every ark the
    platform admits (`cl` and nine digits); ark order is numeric order."""
    for ark in ("cl010000780", "cl020009666", "cl000000001", "cl999999999"):
        nid = al.native_id_of(ark)
        assert int(nid) >= 0 and str(int(nid)) == nid and al.ark_of_native(nid) == ark
    arks = ["cl000000009", "cl000000010", "cl010000780", "cl020009666"]
    assert sorted(arks, key=lambda a: int(al.native_id_of(a))) == sorted(arks)
    for bad in ("cl01000078", "xx010000780", "10000780"):
        with pytest.raises(ValueError):
            al.native_id_of(bad)
    for bad in ("010000780", "cl010000780", "-1", "1000000000"):
        with pytest.raises(ValueError):
            al.ark_of_native(bad)
    assert ls.LouvreSource.native_id_order == "numeric"


def test_a_demo_corpus_builds_one_record_per_landed_object(isolated_config, tmp_path):
    """München, 2026-12-12: 713 landed objects built 0 records — every row's
    `int(native_id)` refused the ark. Built here through the real records
    build: one record per object, its native id the ark's number, its uid
    `louvre:<number>`, the ark kept as served (`extra.arkId`), every record
    verifiable (`origin_hash`)."""
    from app.store import db
    from app.engines import discovery
    from app.pack import build as pack_build, records as pack_records
    from tests.pack.test_build import _collection
    corpus = tmp_path / "corpus"
    arks = ["cl010000780", "cl010062370", "cl010254414"]
    for ark in arks:
        _unit(corpus, ark)
    c = _collection(tmp_path, "louvre", "louvre", corpus)
    con = db.connect(c)
    discovery.sync_collection(con, c)
    con.close()
    result = pack_build.build(c, tmp_path / "pack", sign=False, log=lambda *_: None)
    assert result.records == len(arks) and not result.interrupted
    got = [r for p in sorted((tmp_path / "pack" / "records").rglob("*.jsonl.zst"))
           for r in pack_records.iter_records(p)]
    assert [r["native_id"] for r in got] == [al.native_id_of(a) for a in arks]
    assert [r["uid"] for r in got] == [f"louvre:{al.native_id_of(a)}" for a in arks]
    assert [r["extra"]["arkId"] for r in got] == arks
    assert all(r["origin_hash"] for r in got)


def _withheld_unit(root: Path, ark: str) -> Path:
    """A notice whose every picture the admitted rule withholds (not the
    Louvre's own media host): the fetch lands its JSON and RAGE's mark, no picture —
    the shape of München's 17 of 2026-12-12 (louvre:10000006 …)."""
    from app.rage import degraded
    obj = json.loads((FIX / "cl010062370.json").read_bytes())
    obj["arkId"] = ark
    for im in obj["image"]:        # withheld by the host rule (credit no longer withholds: 2026-12-17)
        for k in ("urlImage", "urlThumbnail"):
            if im.get(k):
                im[k] = str(im[k]).replace("https://collections.louvre.fr/", "https://elsewhere.example/")
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    pics = al.picture_names(obj)
    assert pics and not any(p.admitted for p in pics)
    mark = root / al.unit_path(ark)
    mark.parent.mkdir(parents=True, exist_ok=True)
    degraded.mark(mark, why="withheld", lacks=[],
                  withheld=[{"part": p.name, "url": p.url, "why": p.why} for p in pics])
    mark.write_bytes(data)
    return mark


def _line_3_build(tmp_path, arks_landed, withheld_arks):
    """The records build at `record_line` 3 — the Louvre's Codex — over
    landed units and wholly withheld ones."""
    from types import SimpleNamespace
    from app.store import db
    from app.engines import discovery
    from app.pack import build as pack_build
    from tests.pack.test_build import _collection
    corpus = tmp_path / "corpus"
    for ark in arks_landed:
        _unit(corpus, ark)
    for ark in withheld_arks:
        _withheld_unit(corpus, ark)
    c = _collection(tmp_path, "louvre", "louvre", corpus,
                    codex=SimpleNamespace(record_line=3, slicing=None))
    con = db.connect(c)
    discovery.sync_collection(con, c)
    con.close()
    return c, pack_build


def test_an_object_whose_pictures_are_all_withheld_is_a_record_saying_so(isolated_config, tmp_path):
    """München, 2026-12-12: 696 records of 713 — the 17 objects whose
    pictures the admitted rule withholds were SKIPPED, because the record
    writer's `origin_gaps` reasons lacked 09 §9.5's "not-admitted" (amended
    2026-12-11). Invariant 11: the record is kept, its figures empty, each
    withheld picture an `origin_gaps` entry; and nothing is skipped."""
    from app.pack import records as pack_records
    withheld = "cl010000006"
    c, pack_build = _line_3_build(tmp_path, ["cl010000780", "cl010062370"], [withheld])
    result = pack_build.build(c, tmp_path / "pack", sign=False, log=lambda *_: None)
    assert (result.records, result.skipped) == (3, 0), pack_build.say_skipped(result)
    got = {r["uid"]: r for p in sorted((tmp_path / "pack" / "records").rglob("*.jsonl.zst"))
           for r in pack_records.iter_records(p)}
    r = got[f"louvre:{al.native_id_of(withheld)}"]
    names = sorted(p.name for p in al.picture_names(json.loads((tmp_path / "corpus" / al.unit_path(withheld))
                                                               .read_bytes())))
    assert r["figures"] == []
    assert r["origin_gaps"] == [{"part": n, "why": "not-admitted"} for n in sorted(names, key=str.encode)]
    assert all(g == [] for u, g in ((u, x["origin_gaps"]) for u, x in got.items()) if u != r["uid"])


def test_a_record_the_format_cannot_say_stops_the_build_never_skips_it(isolated_config, tmp_path,
                                                                     monkeypatch):
    """The 17 were dropped in silence: the record writer's ShardFormatError
    became one skipped row in a parse child and the build exited 0. A record
    the format cannot say is this code's defect, never the document's, so
    the BUILD stops and names it (as a missing `origin_hash` does) —
    reproduced with the reasons as they stood before 2026-12-12."""
    from app.pack import records as pack_records
    monkeypatch.setattr(pack_records, "GAP_WHYS", ("absent", "unreadable", "unplaced"))
    c, pack_build = _line_3_build(tmp_path, ["cl010000780"], ["cl010000006"])
    with pytest.raises(pack_build.BuildError, match=r"louvre:10000006: ShardFormatError"):
        pack_build.build(c, tmp_path / "pack", sign=False, log=lambda *_: None)


def test_one_does_not_serve_answer_is_not_a_verdict(tmp_path, monkeypatch):
    """The Met's 436282 (2026-12-16): one 404 is asked once more a day later;
    only a second confirms it."""
    clock = [1_800_000_000.0]
    monkeypatch.setattr(al.time, "time", lambda: clock[0])
    rel = al.unit_path("cl010000782")
    col = SimpleNamespace(corpus_dir=tmp_path)
    files = [RemoteFile(rel_path=rel, mtime=100)]
    units = al.LouvreUnits(_Transport({"ark:/53355/cl010000782.json": 404}))
    with pytest.raises(TransportError):
        units.fetch(EP, files[0], tmp_path / rel)
    assert units.unserved(files, col) == {rel}, "within the day: left out"
    clock[0] += al.CONFIRM_S
    assert units.unserved(files, col) == set(), "a day later: asked once more"
    with pytest.raises(TransportError):
        units.fetch(EP, files[0], tmp_path / rel)
    clock[0] += 30 * al.CONFIRM_S
    assert units.unserved(files, col) == {rel}, "confirmed: waits for its lastmod"


def test_the_figure_embed_takes_the_originals_never_the_thumbnails(tmp_path):
    """The operator, 2026-12-16: "Embed only the originals, not the
    thumbnails". `hold figures embed` drops every seq the plugin's
    `renditions` names (app/hold/figure_embed.py `figures_of`); the
    Louvre's thumbnails are those seqs, at the same positions as its figures."""
    from app.hold import figure_embed
    obj = json.loads((FIX / "cl010062370.json").read_bytes())
    pics = al.picture_names(obj)
    figures = [{"seq": seq, "carried": True, "hash": "sha256:" + f"{seq:064x}"}
               for seq, _ in enumerate(pics)]
    rec = {"uid": "louvre:cl010062370", "native_id": 10062370, "content_hash": "x",
           "extra": obj, "figures": figures}
    out, _ = figure_embed.figures_of([rec], tmp_path, renditions=SRC.renditions)
    assert [f.seq for f in out] == [s for s, p in enumerate(pics) if p.role == "image"]
    assert out and all(pics[f.seq].role == "image" for f in out)
