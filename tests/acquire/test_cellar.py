"""Cellar as an acquisition origin (app/acquire/cellar.py; engine
the engine's generic `_unit_fetch` through `cellar.UNITS`; legal-fr-de-eu.md §4.1, §7.1), against a LOCAL mock of
its two faces: the SPARQL endpoint (SPARQL 1.1 Protocol, JSON results) and
the content negotiation on `/resource/celex/<CELEX>` — 303 to the branch
notice, the items by the names the notice gives, or a 300 Multiple Choices
listing them. Never the real origin.

The Formex items are the real fixtures (tests/fixtures/eurlex); the French
unit is the English Formex with its LG.DOC set to FR, built here to stand
for a second language (none was found on GitHub; the README)."""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from types import SimpleNamespace

import httpx
import pytest

from app.store import db
from app.acquire import cellar, engine, specs
from app.acquire.spec import Endpoint, Filter, TransportError, Transport
from app.plugins.eurlex import source as src
from tests.acquire.test_engine import _collection

FORMEX = Path(__file__).resolve().parent.parent / "fixtures" / "eurlex" / "formex"
#: eurlex is YELLOW (operator, 2026-11-08, A): a pass moves no byte before the
#: acknowledgement of its terms (invariant 9), as a peer records it
_ACK = engine.make_ack(specs.EURLEX_SPEC.terms_text_path)
ACT, CONS = "32016R1036", "02016R1036-20180608"


def _formex(celex_dir: str, lang: str) -> dict[str, bytes]:
    files = {p.name: p.read_bytes() for p in sorted((FORMEX / celex_dir).iterdir())}
    if lang != "en":
        files = {n: b.replace(b"<LG.DOC>EN</LG.DOC>", f"<LG.DOC>{lang.upper()}</LG.DOC>".encode())
                 for n, b in files.items()}
    return files


#: each language's expression number under a mocked Cellar work
EXPR = {"en": "0006", "fr": "0007", "de": "0008"}


def _cellar(base: str, uuid: str, lang: str | None = None, manif: bool = False) -> str:
    uri = f"{base}/resource/cellar/{uuid}"
    if lang is not None:
        uri += f".{EXPR[lang]}"
    return uri + (".02" if manif else "")


def _dates(uri: str | None, when: str | None) -> str:
    """A notice element's cellar URI and LASTMODIFICATIONDATE, as Cellar writes them."""
    if uri is None:
        return ""
    out = f"<URI><VALUE>{uri}</VALUE><TYPE>cellar</TYPE></URI>"
    return out + (f'<LASTMODIFICATIONDATE type="date"><VALUE>{when}</VALUE></LASTMODIFICATIONDATE>'
                  if when else "")


def _notice(base: str, celex: str, lang: str, files: dict[str, bytes] | None, uuid: str | None = None,
            work_modified: str | None = None, manif_modified: str | None = None) -> bytes:
    """A branch notice in Cellar's shape (NOTICE/WORK, NOTICE/EXPRESSION,
    NOTICE/MANIFESTATION with its items' TECHMD), naming the items when
    `files` is given; under a Cellar work `uuid`, the items' URIs in
    Cellar's own shape (`…/resource/cellar/<uuid>.<expr>.<manif>/DOC_<n>`)
    and the work, expression and manifestation dated as the tree dates them."""
    code = src.LANGUAGES[lang]
    where = _cellar(base, uuid, lang, True) if uuid else f"{base}/items/{celex}/{lang}"
    w = _dates(_cellar(base, uuid) if uuid else None, work_modified or manif_modified)
    e = _dates(_cellar(base, uuid, lang) if uuid else None, manif_modified)
    m = _dates(where if uuid else None, manif_modified)
    items = "".join(
        f"<MANIFESTATION_HAS_ITEM><URI><VALUE>{where}/DOC_{i}</VALUE><TYPE>cellar</TYPE></URI>"
        f"<TECHMD><STREAM_NAME type=\"data\"><VALUE>{name}</VALUE></STREAM_NAME>"
        f"<STREAM_SIZE type=\"data\"><VALUE>{len(data)}</VALUE></STREAM_SIZE>"
        f"<STREAM_ORDER type=\"data\"><VALUE>{i}</VALUE></STREAM_ORDER></TECHMD></MANIFESTATION_HAS_ITEM>"
        for i, (name, data) in enumerate(reversed(list((files or {}).items())), 1))
    return (f'<NOTICE decoding="{code.lower()}" type="branch"><WORK>{w}<RESOURCE_LEGAL_ID_CELEX type="data">'
            f'<VALUE>{celex}</VALUE></RESOURCE_LEGAL_ID_CELEX></WORK><EXPRESSION>{e}<EXPRESSION_USES_LANGUAGE '
            f'type="concept"><IDENTIFIER>{code}</IDENTIFIER></EXPRESSION_USES_LANGUAGE></EXPRESSION>'
            f'<MANIFESTATION manifestation-type="fmx4">{m}{items}</MANIFESTATION></NOTICE>').encode()


RDF_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "eurlex" / "rdf"
_EMPTY_RDF = b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/>'


def _dated_tree(base: str, uuid: str, langs: dict[str, str | None], work_modified: str | None = None) -> bytes:
    """A work's tree as Cellar's is shaped: the work, each language's
    expression (its language linked) and its manifestation, each stating its
    last modification (`langs`: language → that date); its items state none."""
    def stamp(when):
        return (f'<cmr:lastModificationDate rdf:datatype="http://www.w3.org/2001/XMLSchema#dateTime">'
                f'{when}</cmr:lastModificationDate>') if when else ""
    first = next(iter(langs.values()), None)
    out = [f'<rdf:Description rdf:about="{_cellar(base, uuid)}">{stamp(work_modified or first)}</rdf:Description>']
    for lang, when in langs.items():
        code = src.LANGUAGES[lang]
        out.append(f'<rdf:Description rdf:about="{_cellar(base, uuid, lang)}">{stamp(when)}'
                   f'<cdm:expression_uses_language rdf:resource="http://publications.europa.eu/resource/'
                   f'authority/language/{code}"/></rdf:Description>')
        out.append(f'<rdf:Description rdf:about="{_cellar(base, uuid, lang, True)}">{stamp(when)}'
                   f'<cdm:manifestation_manifests_expression rdf:resource="{_cellar(base, uuid, lang)}"/>'
                   f'</rdf:Description>')
    return (f'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            f'xmlns:cmr="http://publications.europa.eu/ontology/cdm/cmr#" '
            f'xmlns:cdm="http://publications.europa.eu/ontology/cdm#">{"".join(out)}</rdf:RDF>').encode()


class Cellar:
    """The mock: `units[(celex, lang)] = {"files": …, "modified": iso, "listed": bool}`."""

    def __init__(self) -> None:
        self.units: dict[tuple[str, str], dict] = {}
        self.requests: list[tuple[str, str, dict]] = []
        self.fail: dict[str, int] = {}          # path prefix → 503s still to answer
        #: path prefix → "until-identity" | "always": the item's body sent
        #: with a Content-Encoding it does not have (2026-11-18, Hungarian .html)
        self.bad_coding: dict[str, str] = {}
        self.short_pages = False                # the pages answer fewer rows than the count
        #: Virtuoso's sorted-TOP cap (cellar.SORTED_TOP_MAX): a page whose
        #: LIMIT + OFFSET passes it answers 500 SR353, as Cellar does
        self.sorted_top: int | None = None
        self.rdf_asked: list[str] = []          # the CELEX whose tree was asked
        self.lock = threading.Lock()
        owner = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, status: int, body: bytes = b"", headers: dict | None = None) -> None:
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _failing(self) -> bool:
                with owner.lock:
                    for prefix, n in owner.fail.items():
                        if self.path.startswith(prefix) and n > 0:
                            owner.fail[prefix] = n - 1
                            return True
                return False

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                query = parse_qs(self.rfile.read(n).decode())["query"][0]
                with owner.lock:
                    owner.requests.append(("POST", self.path, {"query": query}))
                if self._failing():
                    return self._send(503)
                # the no-year window (cellar.NO_YEAR) names none: no unit of the mock is in it
                named = re.search(r'resource_legal_year "(\d{4})"\^\^xsd:gYear', query)
                year = named.group(1) if named else None
                langs = {src.notice_mod.CODE_OF[c] for c in re.findall(r"language/([A-Z]{3})>", query)}
                rows = sorted((c, lg) for (c, lg), u in owner.units.items()
                              if u.get("listed", True) and c[1:5] == year and lg in langs)
                if "COUNT(" in query:
                    row = {"n": {"value": str(len(rows))}}
                    if "AS ?max" in query and rows:
                        row["max"] = {"type": "literal", "value": max(owner.units[r]["modified"] for r in rows)}
                    body = {"results": {"bindings": [row]}}
                else:
                    off = int(re.search(r"OFFSET (\d+)", query).group(1))
                    lim = int(re.search(r"LIMIT (\d+)", query).group(1))
                    if owner.sorted_top is not None and off + lim > owner.sorted_top:
                        return self._send(500, f"Virtuoso 22023 Error SR353: Sorted TOP clause specifies more "
                                               f"then {off + lim} rows to sort. Only {owner.sorted_top} are "
                                               f"allowed.".encode())
                    page = rows[off:off + lim]
                    if owner.short_pages:
                        page = page[:-1] if off == 0 else []
                    body = {"results": {"bindings": [
                        {"celex": {"type": "literal", "value": c},
                         "language": {"type": "uri",
                                      "value": f"http://publications.europa.eu/resource/authority/language/"
                                               f"{src.LANGUAGES[lg]}"},
                         "last": {"type": "literal", "value": owner.units[(c, lg)]["modified"]},
                         # parser 4's listing asks each work's in-force (cellar.page_query)
                         **({"force": {"type": "literal", "value": owner.units[(c, lg)].get("in_force", "true")}}
                            if "?force" in query and owner.units[(c, lg)].get("in_force", "true") is not None
                            else {})}
                        for c, lg in page]}}
                self._send(200, json.dumps(body).encode(), {"Content-Type": "application/sparql-results+json"})

            def do_GET(self):
                with owner.lock:
                    owner.requests.append(("GET", self.path, dict(self.headers)))
                if self._failing():
                    return self._send(503)
                path = urlparse(self.path).path
                base = f"http://127.0.0.1:{owner.port}"
                if path.startswith("/resource/celex/"):
                    celex = unquote(path.rsplit("/", 1)[1])
                    accept = self.headers.get("Accept", "")
                    if "notice=non-inferred-tree" in accept:
                        # the work's tree (parser 3): a fixture where one is held
                        rdf_file = RDF_FIXTURES / f"{celex}.rdf"
                        body = rdf_file.read_bytes() if rdf_file.is_file() else _EMPTY_RDF
                        dated = {lg: u for (c, lg), u in owner.units.items() if c == celex and u.get("uuid")}
                        if dated:
                            one = next(iter(dated.values()))
                            body = _dated_tree(base, one["uuid"], {lg: u.get("manif_modified") for lg, u in dated.items()},
                                               one.get("work_modified"))
                        owner.rdf_asked.append(celex)
                        return self._send(200, body, {"Content-Type": "application/rdf+xml"})

                    lang = src.notice_mod.CODE_OF.get(self.headers.get("Accept-Language", "").upper())
                    unit = owner.units.get((celex, lang))
                    if unit is None:
                        return self._send(404)
                    accept = self.headers.get("Accept", "")
                    if "notice=branch" in accept:
                        return self._send(303, headers={"Location": f"{base}/notices/{celex}/{lang}"})
                    if "type=fmx4" in accept:
                        links = "".join(f'<li><a href="{base}/items/{celex}/{lang}/DOC_{i}">{n}</a></li>'
                                        for i, n in enumerate(reversed(list(unit["files"])), 1))
                        return self._send(300, f"<html><body><ul>{links}</ul></body></html>".encode(),
                                          {"Content-Type": "text/html"})
                    return self._send(406)
                if path.startswith("/notices/"):
                    _, _, celex, lang = path.split("/")
                    unit = owner.units[(celex, lang)]
                    return self._send(200, _notice(base, celex, lang, None if unit.get("no_items") else unit["files"],
                                                   unit.get("uuid"), unit.get("work_modified"),
                                                   unit.get("manif_modified")),
                                      {"Content-Type": "application/xml"})
                if path.startswith("/resource/cellar/"):
                    node, doc = path.split("/")[3], path.rsplit("/", 1)[1]
                    uuid, expr = node.split(".")[0], node.split(".")[1]
                    (celex, lang), unit = next(((k, u) for k, u in owner.units.items()
                                                if u.get("uuid") == uuid and EXPR[k[1]] == expr))
                    names = list(reversed(list(unit["files"])))
                    return self._send(200, unit["files"][names[int(doc.split("_")[1]) - 1]],
                                      {"Content-Type": "application/xml"})
                if path.startswith("/items/"):
                    _, _, celex, lang, doc = path.split("/")
                    names = list(reversed(list(owner.units[(celex, lang)]["files"])))
                    name = names[int(doc.split("_")[1]) - 1]
                    mode = next((m for prefix, m in owner.bad_coding.items() if path.startswith(prefix)), None)
                    lie = mode == "always" or (mode == "until-identity"
                                               and self.headers.get("Accept-Encoding") != "identity")
                    return self._send(200, owner.units[(celex, lang)]["files"][name],
                                      {"Content-Type": "application/xml",
                                       **({"Content-Encoding": "gzip"} if lie else {})})
                self._send(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, celex: str, lang: str, celex_dir: str, modified: str = "2018-06-08T10:00:00Z", **kw) -> None:
        self.units[(celex, lang)] = {"files": _formex(celex_dir, lang), "modified": modified, **kw}

    def gets(self, prefix: str) -> list:
        return [r for r in self.requests if r[0] == "GET" and r[1].startswith(prefix)]

    def queries(self) -> list[str]:
        return [r[2]["query"] for r in self.requests if r[0] == "POST"]


@pytest.fixture
def mock():
    m = Cellar()
    for lang in ("en", "fr", "de"):
        m.add(ACT, lang, ACT)
        m.add(CONS, lang, CONS)
    yield m
    m.server.shutdown()


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(cellar.time, "sleep", lambda s: None)


@pytest.fixture(autouse=True)
def listing_cache(monkeypatch, tmp_path):
    """Each test's own place for the windows kept between passes."""
    from app.acquire import cellar_listing
    monkeypatch.setattr(cellar_listing, "_base", lambda: tmp_path / "listing-cache")


def _spec(mock):
    """The plugin's spec, its endpoint the mock."""
    import dataclasses
    real = specs.EURLEX_SPEC
    return dataclasses.replace(real, endpoints=(Endpoint(transport=Transport.HTTPS, url=mock.base, max_conns=2),))


def _years(monkeypatch):
    monkeypatch.setattr(cellar, "FIRST_YEAR", 2016)
    import time as _t
    monkeypatch.setattr(cellar.time, "gmtime", lambda *a: _t.struct_time((2016, 1, 1, 0, 0, 0, 4, 1, 0)))


# ---- the inventory --------------------------------------------------------------------------

def test_the_listing_asks_only_the_profile_s_languages_counted_then_paged(mock):
    spec = _spec(mock)
    got = list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=fr/*",)), years=range(2016, 2017)))
    assert sorted(f.rel_path for f in got) == [f"lang=fr/2016/{CONS}/tree.json", f"lang=fr/2016/{ACT}/tree.json"]
    assert all(cellar.is_unit(f) and cellar.unit_of(f)["lang"] == "fr" for f in got)
    assert all(f.mtime == 1528452000 for f in got), "the work's last modification, as the listing's date"
    q = mock.queries()
    assert "COUNT(" in q[0] and "language/FRA>" in q[0] and "language/ENG" not in "".join(q)
    assert "OFFSET 0" in q[1] and 'resource_legal_year "2016"^^xsd:gYear' in q[1] and '"0"^^xsd:string' in q[1]


def test_every_page_is_read_to_the_window_s_count(mock, monkeypatch):
    monkeypatch.setattr(cellar, "PAGE", 1)
    spec = _spec(mock)
    got = list(cellar.listing(spec.endpoints[0], spec, Filter(), years=range(2016, 2017)))
    counts = [q for q in mock.queries() if "COUNT(" in q]
    assert len(got) == 6 and len(counts) == 24 and len(mock.queries()) == 24 + 6, \
        "a count for each language's window, and a page for each of the six units"


def test_a_window_cut_short_is_the_origin_s_episode(mock):
    mock.short_pages = True
    spec = _spec(mock)
    with pytest.raises(TransportError, match="answered 1 of the 2 rows") as e:
        list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=en/*",)), years=range(2016, 2017)))
    assert engine.transient(str(e.value)), "deferred, never the file's error"


def test_a_5xx_is_retried_then_raised_as_a_deferral(mock):
    spec = _spec(mock)
    mock.fail["/webapi"] = 2
    assert len(list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=de/*",)),
                                   years=range(2016, 2017)))) == 2
    mock.fail["/webapi"] = 99
    with pytest.raises(TransportError) as e:
        list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=de/*",)), years=range(2016, 2017)))
    assert engine.transient(str(e.value)) and " 503 to " in str(e.value)


def test_languages_of_a_filter():
    assert cellar.languages_of(Filter(include=("lang=fr/*", "lang=de/*"))) == ("de", "fr")
    assert len(cellar.languages_of(Filter())) == 24


# ---- one unit -------------------------------------------------------------------------------

def test_a_unit_lands_whole_its_items_by_the_notice_s_names(mock, tmp_path):
    charged: list[int] = []
    dest = tmp_path / src.unit_rel("en", ACT)
    got = cellar.fetch_unit(mock.base, ACT, "en", dest, charge=charged.append)
    want = _formex(ACT, "en")
    assert sorted(p.name for p in dest.iterdir()) == sorted([*want, "notice.xml", "tree.json"])
    assert all((dest / n).read_bytes() == b for n, b in want.items())
    assert sum(charged) == got.moved == sum(len(b) for b in want.values()) + (dest / "notice.xml").stat().st_size \
        + (RDF_FIXTURES / f"{ACT}.rdf").stat().st_size, "the tree's bytes as Cellar sent them"
    assert mock.rdf_asked == [ACT]
    assert not list(dest.parent.glob(".*")), "no staging left behind"
    first = mock.gets("/resource/celex/")[0][2]
    assert first["Accept"] == "application/xml;notice=branch" and first["Accept-Language"] == "eng"


def test_without_items_in_the_notice_the_300_lists_them_by_name(mock, tmp_path):
    mock.units[(CONS, "en")]["no_items"] = True
    dest = tmp_path / src.unit_rel("en", CONS)
    cellar.fetch_unit(mock.base, CONS, "en", dest)
    assert sorted(p.name for p in dest.iterdir()) == sorted([*_formex(CONS, "en"), "notice.xml", "tree.json"])
    assert any("type=fmx4" in h.get("Accept", "") for _, _, h in mock.gets("/resource/celex/"))


def test_the_300_s_names_are_read_from_its_links():
    body = (b'<html><a href="http://x/resource/cellar/u.0022.01/DOC_2">CL2016R0679EN0000020.0001.doc.xml</a>'
            b'<a href="http://x/resource/cellar/u.0022.01/DOC_1">CL2016R0679EN0000020.0001.xml</a>'
            b' and http://x/resource/cellar/u.0022.01/DOC_3</html>')
    assert cellar.items_from_choices(body) == [
        ("http://x/resource/cellar/u.0022.01/DOC_2", "CL2016R0679EN0000020.0001.doc.xml"),
        ("http://x/resource/cellar/u.0022.01/DOC_1", "CL2016R0679EN0000020.0001.xml"),
        ("http://x/resource/cellar/u.0022.01/DOC_3", None)]


def test_a_refetch_replaces_the_unit_and_drops_what_the_origin_no_longer_lists(mock, tmp_path):
    dest = tmp_path / src.unit_rel("en", ACT)
    cellar.fetch_unit(mock.base, ACT, "en", dest)
    (dest / "stale.xml").write_bytes(b"<x/>")
    cellar.fetch_unit(mock.base, ACT, "en", dest)
    assert not (dest / "stale.xml").exists()


def test_a_text_in_another_language_under_the_expression_lands_as_the_origin_files_it(mock, tmp_path):
    """Operator, 2026-11-16, B: an English text Cellar files under the French
    expression is held as it is — the parser labels it (`text_language`,
    the issue), it is never refused at the fetch."""
    mock.units[(ACT, "fr")]["files"] = _formex(ACT, "en")          # the French expression's items, in English
    cellar.fetch_unit(mock.base, ACT, "fr", tmp_path / src.unit_rel("fr", ACT))
    assert (tmp_path / src.unit_rel("fr", ACT)).is_dir()


def test_a_body_its_content_encoding_does_not_decode_is_asked_again_at_once_as_identity(mock, tmp_path):
    """2026-11-18 (München): four Hungarian .html items came with a
    Content-Encoding their body does not decode; as episodes they cooled
    Cellar for every worker and EUR-Lex4's pass deferred all 5,977 units.
    Asked again at once with `Accept-Encoding: identity`, with no wait."""
    import time as _time
    mock.bad_coding[f"/items/{ACT}/en/DOC_1"] = "until-identity"
    t0 = _time.monotonic()
    cellar.fetch_unit(mock.base, ACT, "en", tmp_path / src.unit_rel("en", ACT))
    assert _time.monotonic() - t0 < 5, "no backoff wait"
    asked = [h for _m, p, h in (r[:3] for r in mock.requests) if p == f"/items/{ACT}/en/DOC_1"]
    assert len(asked) == 2 and asked[1].get("Accept-Encoding") == "identity"
    assert (tmp_path / src.unit_rel("en", ACT)).is_dir()


def test_a_body_undecodable_even_as_identity_is_the_item_s_verdict_never_an_episode(mock, tmp_path):
    mock.bad_coding[f"/items/{ACT}/en/DOC_1"] = "always"
    with pytest.raises(TransportError, match="even asked for identity") as e:
        cellar.fetch_unit(mock.base, ACT, "en", tmp_path / src.unit_rel("en", ACT))
    assert not cellar._episode(e.value) and not engine.transient(str(e.value)), \
        "a verdict: marked tried, the endpoint not cooled, the pass goes on"


def test_an_item_of_another_size_than_the_notice_says_is_refused(mock, tmp_path, monkeypatch):
    original = cellar._get

    def short(client, url, headers, what, **kw):
        r = original(client, url, headers, what, **kw)
        if "/items/" in url and url.endswith("DOC_1"):
            import httpx
            return httpx.Response(200, content=r.content[:-1], headers=r.headers)
        return r
    monkeypatch.setattr(cellar, "_get", short)
    with pytest.raises(TransportError, match="the notice says"):
        cellar.fetch_unit(mock.base, ACT, "en", tmp_path / src.unit_rel("en", ACT))


# ---- through the engine ---------------------------------------------------------------------

def test_a_node_holding_only_french_fetches_only_french(tmp_path, mock, monkeypatch):
    _years(monkeypatch)
    collection = _collection(tmp_path, plugin="eurlex", license_ack=_ACK)
    con = db.connect(collection)
    spec = _spec(mock)
    got = engine.run_acquisition(con, collection, spec, "fr")
    assert got["fetched"] == 2 and got["failed"] == 0
    assert sorted(p.relative_to(collection.corpus_dir).as_posix()
                  for p in collection.corpus_dir.glob("lang=*/*/*")) == [
        f"lang=fr/2016/{CONS}", f"lang=fr/2016/{ACT}"]
    assert {h.get("Accept-Language") for _, _, h in mock.gets("/resource/celex/")
            if "rdf" not in h.get("Accept", "")} == {"fra"}, "the tree is the work's, asked with no language"
    # the listing compared with what is held: nothing moved, nothing fetched
    before = len(mock.gets("/"))
    again = engine.run_acquisition(con, collection, spec, "fr")
    assert again["fetched"] == 0 and len(mock.gets("/")) == before
    # a work Cellar modified is fetched again, and only it
    mock.units[(ACT, "fr")]["modified"] = "2026-11-01T00:00:00Z"
    third = engine.run_acquisition(con, collection, spec, "fr")
    assert third["fetched"] == 1
    # and the plugin discovers what landed, in French
    from app.plugins.base import DiscoverState
    from app.plugins.eurlex import SOURCE
    refs = [r for r in SOURCE.discover(DiscoverState(corpus_root=collection.corpus_dir)) if r.error is None]
    assert len(refs) == 2 and all("/lang=fr/" in r.locator for r in refs)


def test_a_language_added_later_fetches_that_language_alone(tmp_path, mock, monkeypatch):
    _years(monkeypatch)
    collection = _collection(tmp_path, plugin="eurlex", license_ack=_ACK)
    con = db.connect(collection)
    spec = _spec(mock)
    engine.run_acquisition(con, collection, spec, "fr")
    n = len(mock.gets("/resource/celex/"))
    got = engine.run_acquisition(con, collection, spec, "fr,de")
    assert got["fetched"] == 2
    new = mock.gets("/resource/celex/")[n:]
    assert {h.get("Accept-Language") for _, _, h in new if "rdf" not in h.get("Accept", "")} == {"deu"}, \
        "nothing French fetched again"


def test_records_vs_origin_refetches_one_unit_by_its_cellar_uri(mock):
    """Through the generic unit origin (app/acquire/unit_origin.py): the spec
    declares a UnitFetcher with `refetch`, and nothing names the plugin."""
    from app.acquire import unit_origin
    # a parser-3 unit holds its notice (parser 4: tests/acquire/test_eurlex_dump.py)
    origin = unit_origin.UnitOrigin(_spec(mock), parser=3)
    try:
        out = origin.materialise(f"lang=de/2016/{ACT}")
        assert sorted(p.name for p in out.iterdir()) == sorted([*_formex(ACT, "de"), "notice.xml", "tree.json"])
        assert origin.unit(f"lang=de/2016/{ACT}") == (f"lang=de/2016/{ACT}", None)
        assert origin.bytes_read > 0
        with pytest.raises(FileNotFoundError):
            origin.materialise("lang=de/2016/39999R9999")
    finally:
        origin.close()
    from types import SimpleNamespace
    assert isinstance(unit_origin.for_codex(SimpleNamespace(plugin="eurlex")), unit_origin.UnitOrigin)
    assert unit_origin.for_codex(SimpleNamespace(plugin="normattiva")) is None


# ---- a slow window (München, 2026-11-14: 1990's count in 235.5 s, 2021's in 45.9 s) ---------

def test_a_sparql_query_waits_past_a_download_s_bound_and_its_error_names_the_window(monkeypatch):
    """The query's own bound, not TIMEOUT_S; a timeout says which window."""
    seen = {}

    class Client:
        def stream(self, method, url, **kw):
            seen["timeout"] = kw.get("timeout")
            raise httpx.ReadTimeout("slow")
    with pytest.raises(TransportError) as e:
        cellar.sparql(Client(), "http://x", "SELECT 1", what="the count of 1990", charge=lambda n: None)
    assert seen["timeout"].read == cellar.SPARQL_TIMEOUT_S > 235.5 * 3 > cellar.TIMEOUT_S
    assert "the count of 1990" in str(e.value) and engine.transient(str(e.value))


def test_a_stop_ends_a_long_query_s_wait_at_once(monkeypatch):
    """A Virtuoso query evaluates before its first byte: the wait is in a
    thread, and a stop (SIGTERM, node pause) is honoured within a poll."""
    import threading
    import time as _t

    from app.acquire.spec import TransferAborted
    stop = threading.Event()
    monkeypatch.setattr(cellar, "current_handle", lambda: SimpleNamespace(stop=stop))
    release = threading.Event()
    threading.Timer(0.2, stop.set).start()
    t0 = _t.monotonic()
    with pytest.raises(TransferAborted):
        cellar._answer_of(lambda: release.wait(30), poll_s=0.05)
    assert _t.monotonic() - t0 < 5
    release.set()


def test_the_listing_names_each_query_it_asks(mock):
    spec = _spec(mock)
    mock.fail["/webapi"] = 99
    with pytest.raises(TransportError, match="to the count of 2016"):
        list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=de/*",)), years=range(2016, 2017)))


def test_every_window_is_one_language_wide(mock, monkeypatch):
    """2026-12-17: the complete listing's windows are prepare's, one language
    each (a page of four languages answered 500 four times of four; one
    language 2-9 s). The split learned within a pass is gone with the wide
    windows it answered."""
    spec = _spec(mock)
    got = list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=en/*", "lang=fr/*", "lang=de/*")),
                              years=range(2016, 2018)))
    assert len(got) == 6
    widths = {len(re.findall(r"language/[A-Z]{3}>", q)) for q in mock.queries()}
    assert widths == {1}
    assert sum(1 for q in mock.queries() if "COUNT(" in q) == 3 * 2, "each language of each year, once"


def test_a_window_whose_count_times_out_is_left_out_and_the_others_listed(mock, monkeypatch):
    """München, 2026-12-16 18:43Z: one window's episode (a 500 to the 1968
    page) threw the whole complete listing away. Now that window is said and
    left out, its units wait for the next pass, and every other is listed."""
    real = cellar.sparql

    def slow_for_french(client, base, query, **kw):
        if "language/FRA>" in query and "COUNT(" in query:
            raise TransportError("cellar: connection timed out on the count: ReadTimeout after 5 s")
        return real(client, base, query, **kw)
    monkeypatch.setattr(cellar, "sparql", slow_for_french)
    said: list[str] = []
    spec = _spec(mock)
    got = list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=en/*", "lang=fr/*", "lang=de/*")),
                              years=range(2016, 2017), say=said.append))
    assert sorted({cellar.unit_of(f)["lang"] for f in got}) == ["de", "en"] and len(got) == 4
    assert any("the 2016 window (fr) is not listed" in m and "next pass" in m for m in said)
    assert said[-1].startswith("cellar: the complete listing: 2 of 3 window(s)") and "1 not listed" in said[-1]


def test_a_window_past_virtuoso_s_sorted_cap_is_split_by_its_languages(mock, monkeypatch):
    """München, 2026-12-23 00:10Z: "cellar: 500 to the 1968 page at offset
    10000" on every pass since 12-22. Virtuoso sorts at most 10,000 rows for
    a page (SR353, asked of Cellar the same day), and 1968 at 24 languages
    counts 11,884. A window counted past the cap is split by its languages
    before a page is asked; each half fits and is paged to its end."""
    import httpx
    from app.plugins.eurlex.source import LANGUAGES
    monkeypatch.setattr(cellar, "PAGE", 2)
    monkeypatch.setattr(cellar, "SORTED_TOP_MAX", 4)
    mock.sorted_top = 4                         # 6 rows at three languages: a page at offset 4 refused
    code_of = {v: k for k, v in LANGUAGES.items()}
    with httpx.Client() as client:
        got = list(cellar._window_files(client, mock.base, 2016, ("de", "en", "fr"), code_of, lambda n: None))
    assert sorted((cellar.unit_of(f)["celex"], cellar.unit_of(f)["lang"]) for f in got) == sorted(mock.units)
    pages = [q for q in mock.queries() if "OFFSET" in q]
    assert pages and all(len(re.findall(r"language/[A-Z]{3}>", q)) < 3 for q in pages), \
        "no page asked of the window that does not fit"


def test_one_language_past_the_sorted_cap_is_said_never_an_episode(mock, monkeypatch):
    import httpx
    from app.plugins.eurlex.source import LANGUAGES
    monkeypatch.setattr(cellar, "SORTED_TOP_MAX", 1)
    code_of = {v: k for k, v in LANGUAGES.items()}
    with httpx.Client() as client, pytest.raises(TransportError, match="SR353") as e:
        list(cellar._window_files(client, mock.base, 2016, ("en",), code_of, lambda n: None))
    assert not cellar._episode(e.value) and not engine.transient(str(e.value)), \
        "a window that cannot be paged is not asked again for ever as Cellar's episode"
    assert not [q for q in mock.queries() if "OFFSET" in q]


def test_one_language_whose_count_times_out_is_deferred(mock, monkeypatch):
    def always_slow(client, base, query, **kw):
        raise TransportError("cellar: connection timed out on the count: ReadTimeout")
    monkeypatch.setattr(cellar, "sparql", always_slow)
    spec = _spec(mock)
    with pytest.raises(TransportError) as e:
        list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=it/*",)), years=range(2016, 2017)))
    assert engine.transient(str(e.value))


# ---- the windows kept between passes (app/acquire/cellar_listing.py) ----------------------------

def _listed(mock, langs=("lang=en/*",)):
    spec = _spec(mock)
    return sorted((f.rel_path, f.mtime) for f in cellar.listing(spec.endpoints[0], spec, Filter(include=langs),
                                                               years=range(2016, 2017)))


def _pages(mock) -> int:
    return sum(1 for q in mock.queries() if "OFFSET" in q)


def test_an_unchanged_window_is_asked_its_fingerprint_alone_and_lists_the_same(mock):
    first = _listed(mock)
    assert _pages(mock) == 1
    again = _listed(mock)
    assert again == first and _pages(mock) == 1, "no page asked again: count and latest date the same"
    assert sum(1 for q in mock.queries() if "COUNT(" in q) == 2, "every pass still asks every window"


def test_a_work_cellar_changed_pages_its_window_again(mock):
    _listed(mock)
    mock.units[(ACT, "en")]["modified"] = "2026-11-14T12:00:00Z"
    got = dict(_listed(mock))
    assert _pages(mock) == 2 and got[cellar.rel_path("en", ACT)] == cellar._epoch("2026-11-14T12:00:00Z")


def test_a_row_removed_pages_its_window_again(mock):
    _listed(mock)
    mock.units[(CONS, "en")]["listed"] = False
    got = _listed(mock)
    assert _pages(mock) == 2 and [p for p, _ in got] == [cellar.rel_path("en", ACT)]


def test_another_language_set_is_another_window(mock):
    _listed(mock)
    _listed(mock, ("lang=en/*", "lang=fr/*"))
    assert _pages(mock) == 2


def test_a_body_that_does_not_decode_is_asked_again_as_identity_then_a_verdict():
    """A body its Content-Encoding does not decode is asked again at once for
    identity (RFC 9110 §12.5.3): the 3,258 Italian units of 2026-11-14/15
    came whole when asked again. Undecodable even so, it is the item's
    verdict, never an episode — as an episode, four Hungarian items cooled
    Cellar for every worker and stalled EUR-Lex4's pass (2026-11-18)."""
    calls = {"n": 0, "bad": 1, "asked": []}

    def answer(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        calls["asked"].append(request.headers.get("accept-encoding"))
        if calls["n"] <= calls["bad"]:
            return httpx.Response(200, headers={"content-encoding": "gzip"}, content=b"<rdf>not gzip</rdf>")
        return httpx.Response(200, content=b"<rdf/>")

    client = httpx.Client(transport=httpx.MockTransport(answer))
    got = cellar._get(client, "http://cellar.test/x", {}, "the tree of X", charge=lambda n: None)
    assert got.content == b"<rdf/>" and calls["n"] == 2 and calls["asked"][1] == "identity"
    calls.update(n=0, bad=99, asked=[])
    with pytest.raises(TransportError) as e:
        cellar._get(client, "http://cellar.test/x", {}, "the tree of X", charge=lambda n: None)
    assert calls["n"] == 2, "asked twice, never retried as an episode"
    assert not engine.transient(str(e.value)) and not cellar._episode(e.value)
    assert "even asked for identity" in str(e.value)


def test_a_formex_manifestation_without_a_wrapper_gives_way_to_the_next_form():
    """82 Italian consolidations of 1976–79 (01978L0764-20160101, München
    2026-11-15): their fmx4 items name no `….doc.xml`, and the unit was refused."""
    from types import SimpleNamespace
    from app.plugins.eurlex.notice import Item
    def item(name):
        return Item(uri=f"x/{name}", name=name, size=1, order=1)
    bare = {"fmx4": [item("CL1978L0764IT0010010.0001.xml")], "xhtml": [item("CL1978L0764IT0010010.html")]}
    assert cellar.form_of(SimpleNamespace(items=bare)) == "xhtml"
    wrapped = {**bare, "fmx4": [item("L_1978246IT.01002801.doc.xml"), item("L_1978246IT.01002801.xml")]}
    assert cellar.form_of(SimpleNamespace(items=wrapped)) == "fmx4"
    assert cellar.form_of(SimpleNamespace(items={"fmx4": bare["fmx4"]})) == "fmx4", "the only form stays"
    unnamed = {**bare, "fmx4": [Item(uri="x/DOC_1", name=None, size=None, order=1)]}
    assert cellar.form_of(SimpleNamespace(items=unnamed)) == "fmx4", "unnamed items: as before"


def test_a_stopped_query_s_thread_keeps_its_own_socket_after_the_caller_closes_its_client(monkeypatch):
    """2026-11-28, EUR-Lex5.next's manifest overwritten from byte 5 by a TLS
    alert: a stop abandoned the SPARQL thread mid-read, the caller's `with
    httpx.Client()` closed the socket under it, and the freed descriptor's
    number went to a manifest. Real sockets: the server answers after the
    caller has stopped and closed its client — the abandoned thread must
    still read it, on a connection of its own (charged: its bytes arrived).
    On the shared one its descriptor is gone: a plain socket raises, and an
    SSL socket's OpenSSL reads whatever file has the number now."""
    import socket
    import threading

    from app.acquire.spec import TransferAborted
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    seen: dict = {}
    done, read = threading.Event(), threading.Event()
    charged: list[int] = []
    # Events, not time.sleep: this module's `no_wait` makes sleep a no-op

    def serve():
        conn, _ = srv.accept()
        data = b""
        while b"\r\n\r\n" not in data:
            data += conn.recv(65536)
        head, _sep, body = data.partition(b"\r\n\r\n")
        length = int(re.search(rb"(?i)content-length: *(\d+)", head).group(1))
        while len(body) < length:
            body += conn.recv(65536)
        threading.Event().wait(2.5)                     # the query evaluates; the caller stops meanwhile
        answer = b'{"results": {"bindings": []}}'
        try:
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/sparql-results+json\r\n"
                         b"Content-Length: %d\r\n\r\n%s" % (len(answer), answer))
        except OSError:
            pass
        conn.close()
        done.set()
    threading.Thread(target=serve, daemon=True).start()

    stop = threading.Event()
    monkeypatch.setattr(cellar, "current_handle", lambda: SimpleNamespace(stop=stop))
    threading.Timer(0.3, stop.set).start()
    with pytest.raises(TransferAborted):
        with httpx.Client(timeout=cellar.TIMEOUT_S) as client:
            cellar.sparql(client, f"http://127.0.0.1:{port}", "SELECT 1", what="the count",
                          charge=lambda n: (charged.append(n), read.set()))
    assert done.wait(10), "the server never answered"
    read.wait(5)
    srv.close()
    assert sum(charged) == len(b'{"results": {"bindings": []}}'), (charged, seen)


def test_a_query_s_own_client_is_made_only_for_a_socket_pool():
    """A fake or a MockTransport holds no socket: used as it is; a real
    client's thread gets its own, sharing only the TLS context."""
    class Fake:
        pass
    fake = Fake()
    assert cellar._thread_client(fake) == (fake, False)
    mocked = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert cellar._thread_client(mocked) == (mocked, False)
    with httpx.Client() as real:
        own, owned = cellar._thread_client(real)
        try:
            assert owned and own is not real and own._transport is not real._transport
        finally:
            own.close()
