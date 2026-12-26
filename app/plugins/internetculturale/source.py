"""InternetCulturaleSource — CorpusSource over the catalogue of Internet
Culturale (internetculturale.it, ICCU): 1.28 million books, periodical issues,
articles, manuscripts, maps, photographs, scores and recordings of some 180
Italian libraries, described; docs/notes/internetculturale-collection.md.

ONE RECORD PER CATALOGUE ENTRY, whatever the thing is: its description, never
its scans. Every newspaper issue is a record (operator, 2026-12-26: "Decision
2 A"); the text of the scans is a later step-sister's.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the plugin.
The portal gives its catalogue through OAI-PMH 2.0 alone, whole, in two
formats, and BOTH are kept (operator, 2026-12-26: "Harvest both formats"):

  * `mag`, ICCU's own MAG 2.0.1 metadata of a digital object: the holding,
    shelfmark, inventory, the year and issue, every image with its size, MD5
    and place, the structure, the OCR files, the licence of access. It is the
    fuller of the two.
  * `pico`, CulturaItalia's application profile of Dublin Core: the type words
    in one spelling, the thesaurus, the holder with its ISIL code, the IIIF
    manifest and the object's page on the portal, none of them in `mag`.

The portal's own pages show less than either, and the libraries' catalogues
(OPAC SBN) are other origins. A record is made only of what its two formats
say; one that has come in one format so far waits for the other.

WHAT A RECORD KEEPS: the two formats whole (`extra.mag`, `extra.pico`: every
element and attribute, app/plugins/internetculturale/oai.py `_value`), and the
CATALOGUE CARD, the same fields for every kind of thing, read from them by
fixed rules (card.py, dates.py). `origin` is the OAI identifier: `GetRecord`
gives the record again in each format (app/acquire/oai_pmh.py `refetch`), and
`origin_hash` covers its set and its two `<metadata>` elements as sent.

THE NATIVE ID is the identifier's BLAKE2b-64 cut to 63 bits, as a
step-sister's: the text index and the vector table take a whole number, and
the origin gives none. Two of 1.3 million share one with odds of 1 in 11
million; the whole harvest is counted for it before the collection is created
(the note, §9). The identifier itself is `extra.identifier`.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.acquire import oai_pmh
from app.acquire.oai_ledger import LEDGER, ROOT
from app.engines.backend import OriginForm, Template
from app.format import chunking
from app.rage import scan
from ..base import (PROTOCOL_VERSION, CanonicalDoc, DiscoverState, DocRef, Erasure, Issue, LicenseClass, Modality,
                    Mutability, PrivacyClass, RawDoc, UnindexableDocument, heard_stop)
from .. import cursor
from . import card, oai, pairing

SOURCE_ID = "internetculturale"
#: a manifest locator: the `mag` page's path, the `pico` page's from the
#: corpus, and the record's identifier in both
LOCATOR_SEP = "::"
#: 09 §9.5: `extra`'s keys, fixed for the collection's life
EXTRA_KEYS = ("identifier", "url", "kind", "level", "access", "library", "holder", "isil", "collection", "part_of",
              "date_span", "languages", "people", "places", "catalogue_ids", "sets", "mag", "pico")

ISSUES = {
    "no-title": "the record states no title",
    "kind-not-read": "a type word the kinds table does not list; the record's kind is not-stated",
    "date-not-read": "a date no rule reads; the record has none",
    "language-not-read": "a language word the table does not list; read as und",
    "collection-not-read": "the collection is named by a web address alone, which the names table does not list",
    "name-not-listed": "an element of a namespace this parser does not know; kept under its full name",
}


def native_id_of(identifier: str) -> str:
    """The record's native id (module docstring)."""
    n = int.from_bytes(hashlib.blake2b(identifier.encode("utf-8"), digest_size=8).digest(), "big") >> 1
    if n == 0:
        raise ValueError(f"{identifier}: its native id is 0")
    return str(n)


def split_locator(locator: str) -> tuple[Path, Path, str]:
    """(the `mag` page, the `pico` page, the identifier)."""
    mag, _, rest = str(locator).partition(LOCATOR_SEP)
    pico, _, ident = rest.partition(LOCATOR_SEP)
    base, found, _ = mag.rpartition(f"/{ROOT}/")
    if not ident or not found:
        raise ValueError(f"not a locator of {SOURCE_ID}: {locator!r}")
    return Path(mag), Path(base) / pico, ident


_YEARS = re.compile(r"\d{4}")


def section_text(title: str, extra: dict[str, Any], subjects: list[str], mag: dict[str, Any],
                 pico: dict[str, Any]) -> str:
    """What the text index and the encoder read (the note, §6): the
    description in the catalogue's words, a line a field. Image lists and scan
    data are never in it.

    AN ISSUE'S IS ITS PERIODICAL'S (the note, §6: one text per title): its own
    number and date are fields (`part_of`, `date`), so a title's issues have one
    text and any of them can carry it. A date that is the periodical's whole
    run (`1881-1945`) is the periodical's, and stays."""
    issue = extra["level"] == "s"
    dates_ = card.stated(mag, pico, "date")
    said = {
        "Autori": [p["name"] + (f" ({p['role']})" if p["role"] else "") for p in extra["people"]
                   if p["name"] != card.ANONYMOUS],
        "Fa parte di": [b["title"] for b in extra["part_of"] if not issue],
        "Data": [d for d in dates_ if len(set(_YEARS.findall(d))) > 1] if issue else dates_,
        "Pubblicazione": card.stated(mag, pico, "publisher"),
        "Soggetti": subjects,
        "Luoghi": extra["places"],
        "Descrizione": card.stated(mag, pico, "description"),
        "Raccolta": [extra["collection"]] if extra["collection"] else [],
        "Biblioteca": [extra["holder"] or extra["library"]],
    }
    lines = [title] if title else []
    return "\n".join(lines + [f"{label}: {' ; '.join(dict.fromkeys(v))}" for label, v in said.items() if any(v)])


class InternetCulturaleSource:
    source_id = SOURCE_ID
    protocol_version = PROTOCOL_VERSION
    #: 1 (2026-12-26): the first; no collection made from it yet
    PARSER_VERSION = 1
    ISSUES = ISSUES
    EXTRA_KEYS = EXTRA_KEYS
    LOCATOR_SEP = LOCATOR_SEP
    #: BY-NC-SA 3.0 IT, non-commercial (operator, 2026-12-26)
    license_class = LicenseClass.YELLOW
    corpus_provider = "Internet Culturale (ICCU)"
    corpus_license = "CC-BY-NC-SA-3.0-IT"
    corpus_attribution = ("Internet Culturale, internetculturale.it, Istituto centrale per il catalogo unico delle "
                          "biblioteche italiane, and the library each record names (CC BY-NC-SA 3.0 IT)")
    #: a hit's link to the object's page on the portal (app/ask/pictures.py)
    page_key = "url"
    privacy_class = PrivacyClass.PUBLIC
    #: a short description: one chunk a record
    chunking_profile = chunking.ABSTRACT
    #: the libraries correct their entries in place
    mutability = Mutability.MUTABLE
    backend = (OriginForm("the harvest's OAI-PMH pages, mag and pico", Template.MEMBER),)
    #: 06 §6.2: the catalogue serves the current entry only
    origin_versions = "replaces"
    modality = Modality.TEXT
    erasure = Erasure.RETRACTABLE          # an entry the portal withdraws
    native_id_order = "numeric"
    default_facets = [
        {"field": "extra.kind", "kind": "flat", "separator": None, "authority": None},
        {"field": "date", "kind": "range", "separator": None, "authority": None},
        {"field": "lang", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.library", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.collection", "kind": "flat", "separator": None, "authority": None},
        {"field": "subjects", "kind": "flat", "separator": None, "authority": None},
    ]

    # -- the corpus: the harvest's pages, paired by its ledger ----------------

    def discover(self, state: DiscoverState) -> Iterator[DocRef]:
        """Every record held in both formats, page by page; then every one the
        origin withdrew. A page the cursor knows is not opened. A record is
        found from either of its two pages, and given from the first of them
        this scan walks."""
        corpus = Path(state.corpus_root)
        if not (corpus / ROOT).is_dir():
            return
        # a corpus copied without its ledger, a page landed at a stop
        oai_pmh.read_in(corpus, between=lambda: heard_stop(state))
        if not (corpus / LEDGER).is_file():
            return
        # THE SCAN UNIT, and its bound: one page, 100 records of one format
        progress = cursor.Progress(state, self.source_id)
        places = pairing.Places(corpus)
        try:
            gone, walked, waiting = places.gone(), set(), 0
            stamps: dict[int, scan.Stamp] = {}

            def ref(p: pairing.Place, look: bool) -> DocRef:
                for n in (p.mag, p.pico):
                    if n not in stamps:            # 25,574 pages in all
                        stamps[n] = scan.stamp(places.path(n))
                a, b = stamps[p.mag], stamps[p.pico]
                return DocRef(source_id=self.source_id, native_id=native_id_of(p.identifier),
                              locator=LOCATOR_SEP.join((str(places.path(p.mag)),
                                                        places.path(p.pico).relative_to(corpus).as_posix(),
                                                        p.identifier)),
                              mtime=max(a.mtime, b.mtime), size=a.size + b.size, look=look)
            for prefix, n in places.files:
                path = places.path(n)
                if progress.unchanged(path):
                    continue
                look = progress.moved(path)
                heard_stop(state)
                try:
                    held = oai.page(path).at
                except (OSError, ValueError) as e:
                    yield DocRef(source_id=self.source_id, native_id=path.name, locator=str(path), scope="container",
                                 error=f"unreadable page {path.name}: {type(e).__name__}: {e}"[:200])
                    continue
                for ident, place in places.of(prefix, n, held):
                    if ident in gone:
                        continue
                    if place is None:
                        waiting += prefix == "mag"
                    elif (place.pico if prefix == "mag" else place.mag) not in walked:
                        yield ref(place, look)
                walked.add(n)
                progress.stage(path)
            for ident in sorted(gone):
                yield DocRef(source_id=self.source_id, native_id=native_id_of(ident),
                             locator=LOCATOR_SEP.join((str(corpus / LEDGER), "", ident)),
                             error="withdrawn by the origin", deleted=True, extra={"reason": "withdrawn"})
            if waiting and state.log is not None:
                state.log(f"{waiting:,} record(s) wait for their second format, still to be harvested")
        finally:
            places.close()
        progress.flush()

    def fetch(self, ref: DocRef) -> RawDoc:
        mag, pico, ident = split_locator(ref.locator)
        try:
            data = oai.unit(mag, pico, ident)
        except KeyError as e:
            raise UnindexableDocument(f"{ident}: not in the page the harvest names") from e
        except oai.PageError as e:
            raise UnindexableDocument(f"{ident}: {e}") from e
        return RawDoc(ref=ref, raw_hash=oai.origin_hash(data), path=mag, data=data)

    # -- the record's origin: its OAI identifier ------------------------------

    def origin_of(self, locator: str, native_id: str | int, base: Path) -> str:
        """09 §9.5's `origin`: the OAI identifier, a URI by OAI-PMH 2.0 §2.4
        and the origin's own name for the entry in both formats."""
        from app.engines import plugin_io
        mag, _pico, ident = split_locator(locator)
        if plugin_io.relative_to_base(mag, Path(base)) is None:
            raise plugin_io.OriginOutsideBase(f"{mag} is not under the origin base {base}")
        if native_id_of(ident) != str(native_id):
            raise ValueError(f"{locator}: the record is {native_id}, the locator names another")
        return ident

    def _held(self, origin: str, base: Path) -> tuple[Path, Path]:
        """The two files `origin` is read from under `base`: asked for again
        by name (records-vs-origin), or the harvest's. Files that are not there
        where neither has it: the caller's to find missing."""
        asked = tuple(oai_pmh.asked_again(base, p, origin) for p in pairing.FORMATS)
        if all(p.is_file() for p in asked):
            return asked
        return pairing.find(base, origin) or asked

    def local_of(self, origin: str, base: Path, run: str | None) -> tuple[Path, str]:
        mag, pico = self._held(origin, Path(base))
        return mag, LOCATOR_SEP.join((str(mag), pico.relative_to(base).as_posix(), origin))

    def origin_files(self, origin: str, base: Path, run: str | None) -> list[Path]:
        return list(self._held(origin, Path(base)))

    # -- the record -----------------------------------------------------------

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        ident = split_locator(raw.ref.locator)[2]
        if native_id_of(ident) != str(raw.ref.native_id):
            raise UnindexableDocument(f"{raw.ref.native_id}: the unit is another record's ({ident})")
        try:
            sets, mag, pico = oai.read(raw.data)
        except (ValueError, SyntaxError) as e:         # ET.ParseError is a SyntaxError
            raise UnindexableDocument(f"{ident}: {e}") from e
        issues: list[Issue] = []

        def say(code: str, *what: str | None) -> None:
            if detail := ", ".join(w for w in what if w):
                issues.append(Issue(code, detail[:200]))
        bib = next(iter(mag.get("bib") or ()), None)
        level = str(bib.get("@level") or "") if isinstance(bib, dict) else ""
        title = next(iter(card.stated(mag, pico, "title")), "")
        if not title:
            issues.append(Issue("no-title"))
        kind, word = card.kind(level, mag, pico)
        say("kind-not-read", word)
        catalogue_ids = card.stated(mag, pico, "identifier")
        belongs = card.part_of(level, title, catalogue_ids, mag, pico)
        span, unread = card.dated(level, mag, pico, belongs)
        say("date-not-read", *unread)
        languages, unread = card.languages(card.stated(mag, pico, "language"))
        say("language-not-read", *unread)
        collection, address = card.collection(mag, pico)
        say("collection-not-read", address)
        say("name-not-listed", *sorted(_foreign(mag) | _foreign(pico)))
        people = card.people(mag, pico)
        holder, isil = card.holder(mag, pico)
        # `pico` adds the thesaurus's addresses to its subjects: kept in it
        subjects = card.stated(mag, {}, "subject")
        access = next(iter(oai.words(mag, "gen", "access_rights")), None)
        extra = {
            "identifier": ident, "url": card.page_url(pico), "kind": kind,
            "level": level or None, "access": {"0": "private", "1": "open"}.get(access or ""),
            "library": card.library(sets[0]) if sets else None, "holder": holder, "isil": isil,
            "collection": collection, "part_of": belongs, "date_span": span.edtf if span else None,
            "languages": languages, "people": people, "places": card.stated(mag, pico, "coverage"),
            "catalogue_ids": catalogue_ids, "sets": sets, "mag": mag, "pico": pico,
        }
        text = section_text(title, extra, subjects, mag, pico)
        return CanonicalDoc(
            uid=f"{self.source_id}:{raw.ref.native_id}",
            title=title,
            creators=list(dict.fromkeys(p["name"] for p in people if p["stated_as"] == "creator")),
            language=languages[0] if languages else "und",
            date=span.date if span else None,
            subjects=subjects,
            keys=[],
            extra=extra,
            sections=[("", text)] if text else [],
            raw_hash=raw.raw_hash,
            issues=issues,
        )

    def one_text_of(self, doc: CanonicalDoc) -> dict[str, Any] | None:
        """The title an issue is of, its date and its number (app/store/
        one_text.py): one of a title's issues carries its text. An issue with
        no catalogue number stands alone, as every other record does."""
        x = doc.extra
        belongs = next(iter(x["part_of"]), None) if x["level"] == "s" else None
        if belongs is None or not belongs["id"]:
            return None
        return {"title": belongs["id"], "date": doc.date, "issue": belongs["issue"]}

    def shelf_of(self, doc: CanonicalDoc) -> str:
        """The card's kind, on the manifest's row: its slice without a parse."""
        return str(doc.extra.get("kind") or "")

    def attribution(self, record: dict[str, Any]) -> dict[str, Any]:
        """What the licence asks of every hit: whom the entry is from, its
        page and its licence (BY-NC-SA 3.0 IT, art. 4)."""
        x = record.get("extra") or {}
        library = x.get("library")
        return {"by": f"{library}, {self.corpus_provider}" if library else self.corpus_provider,
                "updated": None, "link": x.get("url"), "license": self.corpus_license}


def _foreign(value: Any) -> set[str]:
    """The names kept whole because their namespace is not in oai.PREFIXES."""
    out: set[str] = set()
    todo = [value]
    while todo:
        v = todo.pop()
        if isinstance(v, dict):
            out.update(k for k in v if k.lstrip("@").startswith("{"))
            todo += v.values()
        elif isinstance(v, list):
            todo += v
    return out


SOURCE = InternetCulturaleSource()
