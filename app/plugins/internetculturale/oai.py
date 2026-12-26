"""A harvested page of Internet Culturale, and what one record of it says.

A page (app/acquire/oai_pmh.py) is the origin's OAI-PMH answer as it came: 100
records of one format, a zstd file. `page` finds each record in its bytes
without parsing them; `unit` is the bytes a record is made of, and what
`origin_hash` covers; `read` turns those bytes into plain values.

THE UNIT: the record's `<setSpec>` elements, its `mag` `<metadata>` element and
its `pico` one, their bytes as the origin sent them, one after the other. The
set is the holding library, which the record states, so it is hashed. The rest
of the OAI header is not in the record: the identifier is its `origin`, and the
datestamp is the day the portal last touched its own row (one record of 25,600
had two, one a format).

NOTHING IS LEFT OUT of either format (invariant 11) but XML itself: prefixes,
`xsi:schemaLocation` and comments ("begin img section", the name of the firm
that wrote the file).
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.acquire import oai_pmh
from app.engines.backend import read_cache

OAI = "http://www.openarchives.org/OAI/2.0/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
#: the namespaces of the two formats, and the prefix a kept name takes; a
#: format's own (its root's) takes none, and one not listed is written whole
PREFIXES = {
    "http://purl.org/dc/elements/1.1/": "dc",
    "http://purl.org/dc/terms/": "dcterms",
    "http://purl.org/pico/1.0/": "pico",
    "http://www.iccu.sbn.it/metaAG1.pdf": "mag",
    "http://www.niso.org/pdfs/DataDict.pdf": "niso",
    "http://www.w3.org/TR/xlink": "xlink",
    "http://www.w3.org/1999/xlink": "xlink",
    "http://www.w3.org/XML/1998/namespace": "xml",
    XSI: "xsi",
    OAI: "oai",
}
_RECORD = re.compile(rb"<record>(.*?)</record>\s*(?=<record>|<resumptionToken|</ListRecords>|</GetRecord>)", re.S)
_IDENTIFIER = re.compile(rb"<identifier>\s*(.*?)\s*</identifier>", re.S)
_SET = re.compile(rb"<setSpec>.*?</setSpec>", re.S)
_CACHE = read_cache("internetculturale-pages")


class PageError(ValueError):
    """The page's bytes are not a list of records."""


@dataclass(frozen=True)
class Page:
    """One page: its bytes, and where each record's parts are in them."""
    data: bytes
    #: identifier -> (its sets' bytes, start and end of its <metadata>)
    at: dict[str, tuple[bytes, int, int]]


def _index(data: bytes) -> Page:
    at: dict[str, tuple[bytes, int, int]] = {}
    n = 0
    for m in _RECORD.finditer(data):
        n += 1
        start = data.find(b"<metadata", m.start(), m.end())
        head = data[m.start():start if start >= 0 else m.end()]
        ident = _IDENTIFIER.search(head)
        if ident is None:
            raise PageError("a record without an identifier")
        if start < 0:                        # a deleted record: a header alone
            continue
        end = data.rfind(b"</metadata>", start, m.end())
        if end < 0:
            raise PageError(f"{ident[1][:80]!r}: its metadata does not end")
        name = _text(ident[1].decode("utf-8"))
        at[name] = (b"".join(_SET.findall(head)), start, end + len(b"</metadata>"))
    if n != data.count(b"<header"):
        raise PageError(f"{n} records read, {data.count(b'<header')} headers in it")
    return Page(data, at)


def page(path: Path) -> Page:
    """The page at `path`, through the process's read cache: a page is ~2 MB
    unpacked and holds 100 neighbours, which are read one after another."""
    st = path.stat()
    key = (str(path), st.st_ino, st.st_size, st.st_mtime_ns)

    def load() -> tuple[Page, int]:
        got = _index(oai_pmh.unpacked(path))
        return got, len(got.data) + 400 * len(got.at)
    return _CACHE.get_or_load(key, load)


def unit(mag: Path, pico: Path, identifier: str) -> bytes:
    """The record's bytes (module docstring); KeyError where a page does not
    hold it."""
    m, p = page(mag), page(pico)
    sets, a, b = m.at[identifier]
    _sets, c, d = p.at[identifier]
    return sets + m.data[a:b] + p.data[c:d]


def origin_hash(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=16).hexdigest()


def _text(value: str | None) -> str:
    """NFC, LF, no space at either end or before a line's end (09 §9.5)."""
    text = unicodedata.normalize("NFC", value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def _name(tag: str, home: str) -> str:
    if not tag.startswith("{"):
        return tag
    uri, _, local = tag[1:].partition("}")
    if uri == home:
        return local
    prefix = PREFIXES.get(uri)
    return f"{prefix}:{local}" if prefix else tag


def _value(e: ET.Element, home: str) -> Any:
    """An element as plain data: its text where it has nothing else; else an
    object of `@attribute`, child name -> list of children in their order, and
    its own text under `#`."""
    out: dict[str, Any] = {}
    for k, v in e.attrib.items():
        if k != f"{{{XSI}}}schemaLocation":
            out["@" + _name(k, home)] = _text(v)
    said = [_text(e.text)]
    for c in e:
        out.setdefault(_name(c.tag, home), []).append(_value(c, home))
        said.append(_text(c.tail))
    text = "\n".join(s for s in said if s)
    if not out:
        return text
    if text:
        out["#"] = text
    return out


def read(data: bytes) -> tuple[list[str], dict[str, Any], dict[str, Any]]:
    """(the sets, `mag`, `pico`) of a unit's bytes, each format as `_value`
    gives its root element. The unit is read inside the OAI namespace, as in
    its page: a few `pico` names (`rights`, `subject`) are written without a
    prefix and take it."""
    root = ET.fromstring(b'<unit xmlns="' + OAI.encode() + b'">' + data + b"</unit>")
    sets = [_text(s.text) for s in root.findall(f"{{{OAI}}}setSpec")]
    forms = []
    for m in root.findall(f"{{{OAI}}}metadata"):
        if len(m) != 1:
            raise PageError(f"a <metadata> of {len(m)} elements")
        home = m[0].tag[1:].partition("}")[0] if m[0].tag.startswith("{") else ""
        got = _value(m[0], home)
        forms.append(got if isinstance(got, dict) else {})
    if len(forms) != 2:
        raise PageError(f"{len(forms)} formats in the unit, not 2")
    return sets, forms[0], forms[1]


def words(form: dict[str, Any], *path: str) -> list[str]:
    """The stated texts at `path` in a format, in order, the empty ones out."""
    at: list[Any] = [form]
    for name in path:
        at = [c for e in at if isinstance(e, dict) for c in e.get(name, ()) if isinstance(e.get(name), list)]
    said = [e.get("#", "") if isinstance(e, dict) else e for e in at]
    return [s for s in said if s]
