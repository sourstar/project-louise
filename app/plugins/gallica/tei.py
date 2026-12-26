"""One book of BnF's TGB set (Gallica's OCR as TEI) read into its parts: the
header's facts, the text in sections, and each page's place in that text with
its scan (docs/notes/gallica-plugin.md).

NOT A SOURCE YET: the plugin is not registered (app/engines/collections.py)
until BnF's terms are held byte-exact (invariant 9). This module is the pure
half: bytes in, `Book` out, no file and no network.

THE FILES ARE NOT ALWAYS XML: 9 % of a drawn sample have mismatched tags. Such
file is read by libxml2's recovery and `repaired` says so. Recovery kept every
word of every sampled file, and it is checked, not assumed: what it lost is the
issue `recovery-lost-text`. A repaired tree nests as it can (a `p` inside a `p`), so the walk is
over events and never recursive, and text is kept wherever it stands: what the
body holds, less its white space, is in `sections`, always
(tests/test_gallica_tei.py; measured over the sample, same note §2.2).

SECTIONS. One per `div`, in reading order, headed by its `head`; text before
the first `div`, or after a nested one closes, is a section of its own.
Paragraphs are parted by a blank line, and the lines the OCR kept inside one
stay lines (a poem's are its verses). Italics and sizes are markup, dropped.
BnF inferred the headings, and they are unreliable: a title page may be
several sections.

PAGES. `pages` has one `Page` per `pb`, in reading order: the scan's number
(`view`), the number printed on it, and where its text starts, as (section,
offset in code points; a heading stands outside the text, so it has no
offset). The text is returned clean (NFC, LF, no space at a
line's end), so an offset holds in the record as written. A blank page starts
where the next one does.
"""
from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field, replace

from lxml import etree

_TEI = "{http://www.tei-c.org/ns/1.0}"
_XML = "{http://www.w3.org/XML/1998/namespace}"
_ARK = re.compile(r"ark:/12148/(\w+)")
_SCAN = re.compile(r"ark:/12148/(\w+)/f(\d+)\.image$")
_SPACES = re.compile(r"[ \t\r\f\v]+")
_NOT_SPACE = re.compile(r"\S")

#: every element a header holds, by path, counted over 1,945 books (the note,
#: §2.2). One that is not here is said as an issue, never dropped in silence
_HEADER = frozenset(
    "fileDesc fileDesc/titleStmt fileDesc/titleStmt/title fileDesc/titleStmt/author "
    "fileDesc/titleStmt/respStmt fileDesc/titleStmt/respStmt/resp fileDesc/titleStmt/respStmt/name "
    "fileDesc/publicationStmt fileDesc/publicationStmt/publisher "
    "fileDesc/seriesStmt fileDesc/seriesStmt/title fileDesc/seriesStmt/biblScope fileDesc/seriesStmt/idno "
    "fileDesc/sourceDesc fileDesc/sourceDesc/bibl fileDesc/sourceDesc/bibl/idno "
    "fileDesc/sourceDesc/bibl/publisher fileDesc/sourceDesc/bibl/date".split())

#: 06 §6.1's issues: what the origin has wrong with it
ISSUES = {
    "not-well-formed": "the file is not well-formed XML; read by recovery, its text whole",
    "recovery-lost-text": "recovery gave less text than the file's own bytes hold",
    "unlisted-header-element": "the header holds an element this parser does not list",
    "page-without-scan": "a page break whose address is not a scan of this book",
    "no-pages": "the book marks no page, so none is linked to its scan",
    "no-ark": "the header names no Gallica identifier",
}


@dataclass(frozen=True)
class Person:
    """An author or contributor as the header names it: `key` is BnF's
    authority number, `role_key` its code for the role (contributors only)."""
    name: str
    role: str
    key: str
    role_key: str = ""


@dataclass(frozen=True)
class Series:
    """The set a volume belongs to: its titles with their TEI level (`s` the
    whole, `a` the volume), the volume's number, the set's catalogue id."""
    titles: tuple[tuple[str, str], ...]
    unit: str
    n: str
    catalogue: str


@dataclass(frozen=True)
class Page:
    view: int           # the scan's number, from 1: `scan_url(ark, view)`
    printed: str        # the number printed on the page; "" where none was read
    section: int        # index into `sections`
    offset: int         # code points into that section's text


@dataclass(frozen=True)
class Book:
    number: str                         # the set's own number, the file's name
    ark: str                            # Gallica's identifier, "bpt6k5711395s"
    catalogue: str                      # BnF's catalogue id, "cb31510734t"
    language: str                       # as the file states it
    title: str
    authors: tuple[Person, ...]
    contributors: tuple[Person, ...]
    publisher: str
    date: str | None                    # "YYYY", or None where BnF gives no year
    date_text: str                      # the date as catalogued: "1857-1858", "[18..]"
    series: Series | None
    sections: list[tuple[str, str]]
    pages: list[Page]
    issues: list[tuple[str, str]] = field(default_factory=list)

    @property
    def repaired(self) -> bool:
        return any(code == "not-well-formed" for code, _ in self.issues)


def scan_url(ark: str, view: int) -> str:
    """The page of Gallica that shows a scan: the address the file gives."""
    return f"https://gallica.bnf.fr/ark:/12148/{ark}/f{view}.image"


def parse(data: bytes) -> Book:
    """The book a file holds. ValueError where the bytes are no TEI book."""
    root, fault = _tree(data)
    header, body = root.find(f"{_TEI}teiHeader"), root.find(f"{_TEI}text/{_TEI}body")
    if root.tag != f"{_TEI}TEI" or header is None or body is None:
        raise ValueError("not a TEI book: no teiHeader or no body")
    issues = [("not-well-formed", fault)] if fault else []
    paths = {_path(header, e) for e in header.iterdescendants(etree.Element)}
    issues += [("unlisted-header-element", p) for p in sorted(paths - _HEADER)]

    stmt, bibl = header.find(f"{_TEI}fileDesc/{_TEI}titleStmt"), header.find(f".//{_TEI}bibl")
    if stmt is None or bibl is None:
        raise ValueError("not a TEI book: no titleStmt or no bibl")
    found = _ARK.search(_said(bibl, "idno"))
    ark = found.group(1) if found else ""
    if not ark:
        issues.append(("no-ark", _said(bibl, "idno")))
    when = bibl.find(f"{_TEI}date")
    year = when.get("when", "") if when is not None else ""

    sections, pages, strays = _read(body, ark)
    if fault:
        held, read = _solid(_stripped(data)), _solid("".join(body.itertext()))
        if read < held:
            issues.append(("recovery-lost-text", f"{held - read} of {held} characters"))
    issues += [("page-without-scan", s) for s in strays]
    if not pages:
        issues.append(("no-pages", ""))
    return Book(
        number=root.get("n", ""), ark=ark, catalogue=root.get(f"{_XML}id", ""),
        language=root.get(f"{_XML}lang", "") or "und",
        title=_said(stmt, "title"),
        authors=tuple(Person(_line(a), a.get("role", ""), a.get("key", ""))
                      for a in stmt.iterfind(f"{_TEI}author")),
        contributors=tuple(_contributors(stmt)),
        publisher=_said(bibl, "publisher"),
        date=year if re.fullmatch(r"\d{4}", year) and year != "0000" else None,
        date_text=_said(bibl, "date"),
        series=_series(header.find(f".//{_TEI}seriesStmt")),
        sections=sections, pages=pages, issues=issues)


def _tree(data: bytes) -> tuple[etree._Element, str]:
    """The file's tree, and what was wrong with it ("" when nothing was)."""
    safe = {"huge_tree": True, "resolve_entities": False, "no_network": True}
    try:
        return etree.fromstring(data, etree.XMLParser(**safe)), ""
    except etree.XMLSyntaxError as e:
        fault = str(e)
    root = etree.fromstring(data, etree.XMLParser(recover=True, **safe)) if data.strip() else None
    if root is None:
        raise ValueError(f"not XML, and nothing to recover: {fault}")
    return root, fault


def _stripped(data: bytes) -> str:
    """The body's text by the plain road: the bytes, their tags taken out."""
    text = data.decode("utf-8", "replace").partition("<body>")[2]
    return html.unescape(re.sub(r"<[^>]*>", "", text))


def _path(header: etree._Element, e: etree._Element) -> str:
    names = [e.tag] + [a.tag for a in e.iterancestors()]
    return "/".join(reversed([str(n).removeprefix(_TEI) for n in names[:names.index(header.tag)]]))


def _clean(text: str) -> str:
    """09 §9.5's text: NFC, LF, no space at a line's ends, no blank line."""
    lines = unicodedata.normalize("NFC", text).split("\n")
    return "\n".join(s for s in (_SPACES.sub(" ", line).strip() for line in lines) if s)


def _line(e: etree._Element) -> str:
    return " ".join(_clean("".join(e.itertext())).split("\n"))


def _said(parent: etree._Element, tag: str) -> str:
    e = parent.find(f"{_TEI}{tag}")
    return _line(e) if e is not None else ""


def _contributors(stmt: etree._Element):
    for r in stmt.iterfind(f"{_TEI}respStmt"):
        role = r.find(f"{_TEI}resp")
        for n in r.iterfind(f"{_TEI}name"):
            yield Person(_line(n), _said(r, "resp"), n.get("key", ""),
                         role.get("key", "") if role is not None else "")


def _series(e: etree._Element | None) -> Series | None:
    if e is None:
        return None
    scope = e.find(f"{_TEI}biblScope")
    return Series(tuple((t.get("level", ""), _line(t)) for t in e.iterfind(f"{_TEI}title")),
                  scope.get("unit", "") if scope is not None else "",
                  scope.get("n", "") if scope is not None else "", _said(e, "idno"))


class _Section:
    def __init__(self) -> None:
        self.head = ""
        self.paragraphs: list[str] = []
        self.breaks: list[tuple[int, str, int]] = []    # view, printed, characters before it
        self.count = 0                                  # characters so far, white space left out

    def text(self) -> str:
        return "\n\n".join(self.paragraphs)


def _read(body: etree._Element, ark: str) -> tuple[list[tuple[str, str]], list[Page], list[str]]:
    sections = [_Section()]
    buffer: list[str] = []
    in_head = after_div = False
    strays: list[str] = []

    def close() -> None:
        """What was gathered since the last block, as a heading or a paragraph."""
        nonlocal in_head
        text, here = _clean("".join(buffer)), sections[-1]
        buffer.clear()
        if in_head:
            in_head = False
            if text:
                text = " ".join(text.split("\n"))
                if here.head or here.paragraphs:
                    sections.append(here := _Section())
                here.head = text
        elif text:
            here.paragraphs.append(text)
            here.count += _solid(text)

    def say(text: str | None) -> None:
        nonlocal after_div
        if text and text.strip() and after_div:     # a `div` closed before it: its own section
            sections.append(_Section())
            after_div = False
        buffer.append(text or "")

    for event, e in etree.iterwalk(body, events=("start", "end", "comment", "pi")):
        if event in ("comment", "pi"):
            say(e.tail)
            continue
        tag = str(e.tag).removeprefix(_TEI)
        if event == "start":
            if tag in ("div", "p", "head"):
                close()
            if tag == "div":
                sections.append(_Section())
                after_div = False
            elif tag == "head":
                in_head = True
            elif tag == "pb":
                m = _SCAN.search(e.get("corresp", ""))
                if m and m.group(1) == ark:
                    before = 0 if in_head else _solid(unicodedata.normalize("NFC", "".join(buffer)))
                    sections[-1].breaks.append((int(m.group(2)), e.get("n", ""), sections[-1].count + before))
                else:
                    strays.append(e.get("corresp", ""))
            say(e.text)
        else:
            if tag in ("div", "p", "head", "body"):
                close()
            if tag == "div":
                after_div = True
            if tag != "body":
                say(e.tail)
    return *_placed(sections), strays


def _solid(text: str) -> int:
    return sum(1 for _ in _NOT_SPACE.finditer(text))


def _placed(sections: list[_Section]) -> tuple[list[tuple[str, str]], list[Page]]:
    """The sections that hold anything, and each page at its offset: a page
    starts at the character after those before it. A page of a section that
    holds nothing starts where the next one does, or at the end of the book."""
    out: list[tuple[str, str]] = []
    pages: list[Page] = []
    waiting: list[tuple[int, str]] = []
    for s in sections:
        text = s.text()
        if not s.head and not text:
            waiting += [(view, printed) for view, printed, _ in s.breaks]
            continue
        at = len(out)
        out.append((s.head, text))
        pages += [Page(view, printed, at, 0) for view, printed in waiting]
        waiting = []
        if s.breaks:
            starts = [m.start() for m in _NOT_SPACE.finditer(text)]
            pages += [Page(view, printed, at, starts[n] if n < len(starts) else len(text))
                      for view, printed, n in s.breaks]
    end = (len(out) - 1, len(out[-1][1])) if out else (0, 0)
    pages += [Page(view, printed, *end) for view, printed in waiting]
    # a break at a section's end: the page's text starts with the next section
    return out, [replace(p, section=p.section + 1, offset=0)
                 if p.section + 1 < len(out) and p.offset == len(out[p.section][1]) else p for p in pages]
