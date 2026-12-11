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
    assert [f.rel_path for f in files] == ["objects/cl010000/cl010000780.json", "objects/cl010062/cl010062370.json"]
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
    p = tmp_path / al.unit_path(ark)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes((FIX / f"{ark}.json").read_bytes())
    return p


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
    from app import db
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
    assert sorted(transport.asked) == [al.remote_of(arks[1]), al.remote_of(arks[2])], "the current one adopted"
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


# ---- B2: a picture only of a work out of copyright --------------------------------

def _figs(extra):
    return SRC.origin_figures({"extra": extra})


def test_a_picture_of_a_protected_work_is_denied_whatever_its_credit():
    image = [{"urlImage": "https://collections.louvre.fr/media/cache/large/x.jpg", "position": 0,
              "copyright": "© 2010 Musée du Louvre / Angèle Dequier"}]
    braque = {"image": image, "dateCreated": [{"startYear": 1953, "endYear": 1953}],
              "creator": [{"label": "Braque, Georges", "dates": [
                  {"date": "1963", "place": "Paris", "type": "date de mort"},
                  {"date": "1882", "type": "date de naissance"}]}]}
    assert [f.admitted for f in _figs(braque)] == [False]
    assert not ls.out_of_copyright(dict(braque, creator=[{"label": "Anonyme"}])), "no death year: denied"
    assert not ls.out_of_copyright({"image": image}), "no dates at all: denied"
    assert ls.out_of_copyright(dict(braque, creator=[{"dates": [{"date": "1900", "type": "date de mort"}]}]))
    assert not ls.out_of_copyright(dict(braque, creator=[
        {"dates": [{"date": "1900", "type": "date de mort"}]}, {"label": "École de Paris"}])), \
        "every creator entry must state its death"
    for ark in ("cl010062370", "cl010000780"):        # Leonardo (1519), Byzantine (641)
        assert ls.out_of_copyright(SRC.parse(_raw(ark)).extra), ark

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
