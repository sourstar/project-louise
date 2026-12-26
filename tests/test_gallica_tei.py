"""BnF's TGB books read into sections and pages (app/plugins/gallica/tei.py,
docs/notes/gallica-plugin.md): no word lost, each page at its place in the
text, a file that is not XML read whole. The books here are written for the
test, in the shape of the origin's."""
import re
import unicodedata

import pytest
from lxml import etree

from app.plugins.gallica import tei

ARK = "bpt6k1234567x"


def _pb(n: int, printed: str = "", ark: str = ARK) -> str:
    return (f'<pb xml:id="PAG_{n:08d}" n="{printed}" '
            f'corresp="http://gallica.bnf.fr/ark:/12148/{ark}/f{n}.image"/>')


HEADER = f"""<fileDesc><titleStmt><title>Les Fables,
 suivies d'un conte</title>
<respStmt><resp key="680">Traducteur</resp><name key="12207839">Julien, Stanislas (1799-1873)</name></respStmt>
<author role="Auteur du texte" key="13092231">Dupont, Anne (1794-1862)</author></titleStmt>
<publicationStmt><publisher>TGB (BnF – OBVIL)</publisher></publicationStmt>
<seriesStmt><title level="s">Les Fables</title><title level="a">Tome 2</title>
<biblScope unit="volumes" n="2"/><idno>cb31510734t</idno></seriesStmt>
<sourceDesc><bibl><idno>http://gallica.bnf.fr/ark:/12148/{ARK}</idno><publisher>Raynal</publisher>
<date when="1857">1857-1858</date></bibl></sourceDesc></fileDesc>"""


def book(body: str, header: str = HEADER) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<TEI xmlns="http://www.tei-c.org/ns/1.0" xml:lang="fr" '
            f'n="1234567" xml:id="cb31510734t"><teiHeader>{header}</teiHeader>'
            f"<text><body>{body}</body></text></TEI>").encode("utf-8")


BODY = (_pb(1) + _pb(2) + '<p rend="left">AVIS</p><div><head>Le <hi rend="i">corbeau</hi>\n et le renard</head>'
        + _pb(3, "1") + "<p>\nMaître corbeau, sur un arbre\nperché, tenait en son </p><p>bec un " + _pb(4, "2")
        + "fromage\u00a0; <hi rend=\"i\">renard</hi> par l’odeur.   \n</p><div><head>Morale</head><p>Tout flatteur.</p></div>"
        + _pb(5) + "<p>Fin.</p></div>" + _pb(6))


def _solid(text: str) -> str:
    return re.sub(r"\s", "", unicodedata.normalize("NFC", text))


def _by_page(data: bytes) -> list[str]:
    """Each page's characters, headings left out, taken from the file by
    another road than the parser's: its text cut at every `pb`."""
    root = etree.fromstring(data, etree.XMLParser(recover=True, huge_tree=True))
    body = root.find(".//{*}body")
    for e in body.iter("{*}head"):
        if not len(e):
            e.text = None
        elif not e.findall(".//{*}pb") and not e.findall(".//{*}p"):
            etree.strip_elements(e, "{*}*", with_tail=True)
            e.text = None
    for e in body.iter("{*}pb"):
        e.tail = "\ue000" + (e.tail or "")
    return [_solid(t) for t in "".join(body.itertext()).split("\ue000")]


def _cut(b: tei.Book) -> list[str]:
    """The same pages, cut from the sections by the offsets."""
    whole, starts = "", []
    for _, text in b.sections:
        starts.append(len(whole))
        whole += text
    at = [starts[p.section] + p.offset for p in b.pages]
    return [_solid(whole[a:z]) for a, z in zip(at, at[1:] + [len(whole)])]


def test_the_header_is_kept_whole():
    b = tei.parse(book(BODY))
    assert (b.number, b.ark, b.catalogue, b.language) == ("1234567", ARK, "cb31510734t", "fr")
    assert b.title == "Les Fables, suivies d'un conte"
    assert b.authors == (tei.Person("Dupont, Anne (1794-1862)", "Auteur du texte", "13092231"),)
    assert b.contributors == (tei.Person("Julien, Stanislas (1799-1873)", "Traducteur", "12207839", "680"),)
    assert b.series == tei.Series((("s", "Les Fables"), ("a", "Tome 2")), "volumes", "2", "cb31510734t")
    assert (b.publisher, b.date, b.date_text) == ("Raynal", "1857", "1857-1858")
    assert b.issues == [] and not b.repaired


def test_the_text_in_sections():
    assert tei.parse(book(BODY)).sections == [
        ("", "AVIS"),
        ("Le corbeau et le renard",
         "Maître corbeau, sur un arbre\nperché, tenait en son\n\nbec un fromage\u00a0; renard par l’odeur."),
        ("Morale", "Tout flatteur."),
        ("", "Fin.")]


def test_each_page_starts_where_its_text_does():
    b = tei.parse(book(BODY))
    assert [(p.view, p.printed) for p in b.pages] == [(1, ""), (2, ""), (3, "1"), (4, "2"), (5, ""), (6, "")]
    text = b.sections[1][1]
    assert b.pages[1] == tei.Page(2, "", 0, 0)
    assert b.pages[2] == tei.Page(3, "1", 1, 0)
    assert text[b.pages[3].offset:].startswith("fromage")
    assert b.pages[4].section == 3 and b.pages[4].offset == 0
    assert (b.pages[5].section, b.pages[5].offset) == (3, len("Fin."))      # a blank last page: the book's end
    assert tei.scan_url(b.ark, 4) == f"https://gallica.bnf.fr/ark:/12148/{ARK}/f4.image"


def test_a_decomposed_accent_moves_no_page():
    b = tei.parse(book("<p>" + _pb(1) + "e\u0301te\u0301 " + _pb(2) + "hiver</p>"))
    assert b.sections == [("", "été hiver")]
    assert b.pages[1].offset == len("été ")


@pytest.mark.parametrize("body", [
    BODY,
    _pb(1) + "<div><p>un</div>" + _pb(2) + "<p>deux</p>",                    # an unclosed paragraph
    _pb(1) + "<p>un <hi>deux</p><p>trois</hi> " + _pb(2) + "quatre</p>",      # tags that cross
    _pb(1) + "<p>" * 1000 + "fond" + _pb(2) + "suite",                        # deep, and never closed
])
def test_no_word_is_lost_and_every_page_cuts_its_own(body):
    data = book(body)
    b, pages = tei.parse(data), _by_page(data)
    assert len(b.pages) == len(pages) - 1
    assert _cut(b) == pages[1:]
    assert b.repaired is (body != BODY) and "recovery-lost-text" not in [c for c, _ in b.issues]


def test_an_unclosed_heading_loses_no_word():
    b = tei.parse(book(_pb(1) + "<div><head>titre<p>un</p>" + _pb(2) + "<p>deux</p></div>"))
    assert b.sections == [("titre", "un\n\ndeux")] and b.pages[1] == tei.Page(2, "", 0, 4)


def test_text_that_recovery_drops_is_said():
    """libxml2 reads no deeper than its limit; what stood below is counted."""
    b = tei.parse(book("<p>haut</p>" + "<p>" * 5000 + "fond"))
    assert dict(b.issues)["recovery-lost-text"] == "4 of 8 characters"


def test_a_repaired_file_says_so():
    b = tei.parse(book("<div><p>un</div><p>deux</p>" + _pb(1)))
    assert b.repaired and [c for c, _ in b.issues] == ["not-well-formed"]
    assert {c for c, _ in b.issues} <= set(tei.ISSUES)


def test_what_the_origin_lacks_is_said():
    undated = HEADER.replace('when="1857">1857-1858', 'when="">[18..]').replace(f"ark:/12148/{ARK}", "ark:/12148/")
    b = tei.parse(book("<p>texte</p>", undated))
    assert (b.date, b.date_text, b.ark) == (None, "[18..]", "")
    assert [c for c, _ in b.issues] == ["no-ark", "no-pages"]


def test_a_page_of_another_book_is_no_page_of_this_one():
    b = tei.parse(book(_pb(1) + "<p>texte</p>" + _pb(2, ark="bpt6k7654321z")))
    assert [p.view for p in b.pages] == [1]
    assert b.issues[0][0] == "page-without-scan" and "bpt6k7654321z" in b.issues[0][1]


def test_a_header_element_not_listed_is_said():
    more = HEADER.replace("</bibl>", "<pubPlace>Paris</pubPlace></bibl>")
    assert ("unlisted-header-element", "fileDesc/sourceDesc/bibl/pubPlace") in tei.parse(book("", more)).issues


def test_an_empty_book_is_a_book():
    b = tei.parse(book(_pb(1)))
    assert b.sections == [] and b.pages == [tei.Page(1, "", 0, 0)]


@pytest.mark.parametrize("data", [b"", b"   ", b"no xml", b"<html><body/></html>"])
def test_what_is_no_book_is_refused(data):
    with pytest.raises(ValueError):
        tei.parse(data)


def test_an_entity_is_never_fetched(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("SECRET")
    data = book("<p>a &x; b</p>").replace(b"\n<TEI", f'\n<!DOCTYPE TEI [<!ENTITY x SYSTEM "file://{secret}">]>\n<TEI'
                                          .encode(), 1)
    assert "SECRET" not in repr(tei.parse(data))
