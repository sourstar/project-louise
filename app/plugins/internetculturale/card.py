"""THE CATALOGUE CARD: what every record of Internet Culturale says in the same
fields, whatever its library, by fixed rules (operator, 2026-12-26: "Fixed
rules only"; docs/notes/internetculturale-collection.md §5).

Each function reads the record's own `mag` and `pico` words, `mag` first, and
answers the tidied value and what it could not read. The words themselves stay
in the record beside the card (`extra.mag`, `extra.pico`), so a wrong row of a
table is seen against them. What no row reads is not stated, said as an Issue
and never guessed.

THE TABLES ARE PART OF THE PARSER: a row changed is a new PARSER_VERSION.
"""
from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import unquote

from . import dates
from .oai import words

#: `mag`'s `bib level`
LEVELS = {"m": "whole work", "s": "issue", "a": "part", "d": "document", "f": "archive unit", "c": "collection"}

#: the kinds, in the order the grow dialog lists them; `not-stated` last
KINDS = ("periodicals", "articles", "books", "images", "maps", "manuscripts", "sheet-music", "sound", "not-stated")
#: a type word -> its kind; `testo a stampa` is told apart by the level
_KIND_OF = {
    "musica manoscritta": "sheet-music", "musica a stampa": "sheet-music", "libretto per musica": "sheet-music",
    "cartografia a stampa": "maps", "cartografia manoscritta": "maps",
    "manoscritto": "manuscripts", "manoscritti": "manuscripts", "testo manoscritto": "manuscripts",
    "materiale grafico": "images",
    "testo a stampa": "printed", "materiale a stampa": "printed", "testo digitale": "printed",
    # words of one library each, read on the whole harvest from what they are on
    "teato a stampa": "printed", "testo": "printed", "monografia antica": "printed", "moografia antica": "printed",
    "item": "printed", "registry": "printed", "internet resources": "printed",
    "partiture musicali a stampa": "sheet-music", "manoscritto musicale": "sheet-music", "still image": "images",
}
_PRINTED = {"s": "periodicals", "a": "articles"}
#: where neither format has a type word: the term of the origin's thesaurus
#: `pico` files the record under, in this order. On the 34,000 records counted
#: that have both, the term and the word name the same kind every time
_KIND_OF_TERM = (("carte_geografiche_mappe", "maps"), ("spartiti_musicali", "sheet-music"),
                 ("edizioni_musicali", "sheet-music"), ("audioregistrazioni", "sound"),
                 ("manoscritti", "manuscripts"))
#: `pico` states the DCMI class beside its type word
_DCMI = {"text", "physicalobject", "stillimage", "sound", "interactiveresource", "image", "movingimage",
         "collection", "dataset", "event", "service", "software"}

#: a language as the libraries write it -> ISO 639-1, or 639-3 where that has
#: none. A code is read only if it is here, NEVER because ISO has it: the sound
#: archive's codes are its own (`NPI` is on "Voce 'e notte", and is Neapolitan)
LANGUAGES = {
    "ita": "it", "it": "it", "italiano": "it",
    "lat": "la", "la": "la", "latino": "la",
    "fre": "fr", "fra": "fr", "fr": "fr", "francese": "fr",
    "eng": "en", "en": "en", "inglese": "en",
    "ger": "de", "deu": "de", "de": "de", "tedesco": "de",
    "spa": "es", "es": "es", "esp": "es", "spagnolo": "es",
    "por": "pt", "pt": "pt", "portoghese": "pt",
    "dut": "nl", "nld": "nl", "nl": "nl", "olandese": "nl",
    "gre": "el", "el": "el", "greco": "el", "grc": "grc", "greco antico": "grc",
    "rus": "ru", "russo": "ru", "pol": "pl", "pl": "pl", "rum": "ro", "yid": "yi", "ara": "ar",
    "heb": "he", "he": "he", "hun": "hu", "swe": "sv", "sv": "sv", "zh": "zh",
    "mul": "mul", "multilingua": "mul",
    # the libraries' own codes, read from the titles they are on
    "npi": "nap", "sii": "scn", "mii": "lmo", "gei": "lij", "pii": "pms",
}

#: the words that are a person's part in the work. Brackets also hold pieces
#: of a name (`[Aristidis]`), so only these are read as a role
ROLES = frozenset({
    "adattatore", "agrimensore", "antecedente bibliografico", "arrangiatore", "artista (pittore, etc.)",
    "autore", "autore citato", "autore dell'allegato", "autore dell'inchiesta", "autore dell'introduzione, etc.",
    "autore incerto", "ballerino", "cantante", "collaboratore", "committente", "compilatore", "compositore",
    "compositore della musica parafrasata", "copista", "coreografo", "costumista", "curatore",
    "curatore scientifico", "dedicante", "dedicatario", "designer del libro", "direttore d'orchestra",
    "direttore di coro", "disegnatore", "distributore", "donatore", "editore", "fotografo",
    "fotografo principale", "geometra", "grafico", "illustratore", "impresario", "incisore", "ingegnere",
    "interprete", "intervistato", "intervistatore", "ispettore", "librettista", "libraio", "licenziatario",
    "licenziatore", "litografo", "luogo di copia", "narratore", "notaio", "onorato",
    "paroliere, autore della poesia", "perito agrimensore", "perito geometra", "personale di produzione",
    "pittore", "possessore", "possessore precedente", "produttore", "provenienza", "regista", "restauratore",
    "sceneggiatore", "scenografo", "tecnico della registrazione", "traduttore",
})
ANONYMOUS = "anonymous"
_ANONYMOUS = {"anonimo", "anonymus", "anonymo", "anonymi", "anon", "anon.", "s.a.", "s.n.", "s.n", "s.a"}

#: a collection named by a web address alone, by that address's own last words
COLLECTIONS = {
    "geoweb.venezia.sbn.it/mag/cartografia.html": "Cartografia Marciana",
    "geoweb.venezia.sbn.it/geoweb/CarteGeografiche_01.html": "Cartografia Marciana",
    "geoweb.venezia.sbn.it/geoweb/CarteGeografiche_02.html": "Cartografia Marciana",
    "geoweb.venezia.sbn.it/geoweb/CarteGeografiche_03.html": "Cartografia Marciana",
    "geoweb.venezia.sbn.it/mag/Coronelli.html": "Coronelli",
    "geoweb.venezia.sbn.it/geoweb/Coronelli.html": "Coronelli",
    "librarsi.comune.palermo.it/it/mappa-biblioteche/biblioteca/Brass-Jazz-Library/": "Brass Jazz Library",
}

_ISIL = re.compile(r"[\s,;–-]*\bIT[-:]([A-Z]{2}\d{4})\s*$")
#: `'fa parte di:'`, and its other spellings: `"fa parte di:"`, `'fa parte di: '`
_PART_OF = re.compile(r"""^(['"])\s*fa parte di\s*:?\s*\1\s*:?\s*\*?\s*(.*)$""", re.S | re.I)
_CATALOGUE_ID = re.compile(r"\s*\{([^{}]*)\}\s*$")
_ISSUE = re.compile(r"\s*\((\d{4})(?:[-/]\d{1,4})*:([^()]*)\)\s*$")
_SMALL = {"a", "ad", "al", "alla", "da", "dal", "dei", "degli", "del", "della", "delle", "dello", "di", "e", "ed",
          "ex", "in", "la", "le", "per", "gli", "i", "il", "lo", "dell", "dall", "nell", "all", "sull", "d", "l"}


def clean(text: str) -> str:
    """A stated text as a person reads it: the entities the origin escaped
    twice (`&amp;quot;`) read, the catalogue's `\\1911!` as the `[1911]` it
    stands for, a text encoded twice (`MagÃ¬a`) once, spaces single."""
    text = _MARKS.sub("", html.unescape(text))
    if _TWICE.search(text):
        text = re.sub(r"\S+", _once, text)
    text = _BRACKET.sub(r"[\1]", text) if "\\" in text else text
    return re.sub(r"[ \t\n]+", " ", text).strip()


#: UTF-8 read as Windows-1252 and written out again: `Ã¬` for `ì`
_TWICE = re.compile("[ÃÄÅ][\u0080-\u00bf\u0152-\u017e\u0192\u02c6\u02dc\u2013-\u203a\u20ac\u2122]")
_BRACKET = re.compile(r"\\([^\\!\n]{1,60})!")


def _once(m: re.Match[str]) -> str:
    try:
        return m[0].encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return m[0]


#: WHAT THE NATIONAL LIBRARY IN FLORENCE LOST. Its records come, in both
#: formats, with every character beyond ASCII as two U+FFFD: `Rav\ufffd\ufffd`
#: is Ravà, and the two marks around a title's article (`_MARKS`) are pairs too.
#: The letter is gone and is not guessed; the marks are told from it, and go
LOST = "\ufffd\ufffd"
_LOST_ARTICLE = re.compile(rf"(?:^|(?<=[\s(\[\"])){LOST}([^\s'’\ufffd]{{1,5}}['’\s]\s*){LOST}")
_LOST_MARK = re.compile(rf"(?:^|(?<=[\s(\[\"'’])){LOST}(?=[A-Z0-9\[\"*])")


def title_of(text: str) -> str:
    """A title without the marks around its article; a letter lost is one `\ufffd`."""
    if LOST not in text:
        return text
    return _LOST_MARK.sub("", _LOST_ARTICLE.sub(r"\1", text)).replace(LOST, "\ufffd")


#: the catalogue's non-sorting marks around an article (`\x98La \x9ccronaca`),
#: as any other control character: nothing a person reads
_MARKS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
#: a catalogue number of the national library service (SBN): three letters or
#: digits naming the library network, seven digits — as `CFI0351259`,
#: `info:sbn/TO00199690`, `IT\ICCU\CFI\0351259`, `IT.ICCU.CFI.0351259`
_SBN = re.compile(r"(?:info:sbn/|IT[\\.]ICCU[\\.])?([A-Z][A-Z0-9]{2})[\\.]?([A-Z0-9]\d{6})", re.IGNORECASE)


def periodical_id(catalogue_ids: list[str]) -> str | None:
    """The number an issue's PERIODICAL has in the catalogue, which its issues
    share: the SBN one, in one spelling. A library that also numbers each
    issue (`EVA_004_F12345`, a viewer's address) states both. Where none is an
    SBN number, the first that is no web address (Museo Galileo states each
    volume's viewer page, then the periodical's own number), else the first."""
    for i in catalogue_ids:
        if m := _SBN.fullmatch(i):
            return (m[1] + m[2]).upper()
    return next((i for i in catalogue_ids if "://" not in i), catalogue_ids[0] if catalogue_ids else None)


def stated(mag: dict[str, Any], pico: dict[str, Any], name: str) -> list[str]:
    """A Dublin Core field: `mag`'s words, `pico`'s where `mag` has none."""
    said = words(mag, "bib", f"dc:{name}") or words(pico, f"dc:{name}")
    return list(dict.fromkeys(t for t in map(clean, said) if t))


def kind(level: str, mag: dict[str, Any], pico: dict[str, Any]) -> tuple[str, str | None]:
    """(the kind, the type word no row reads): `pico`'s word, `mag`'s where
    `pico` has none; without a word, the thesaurus's term."""
    types = words(pico, "dc:type")
    said = [t for t in types if t.lower() not in _DCMI] or words(mag, "bib", "dc:type")
    for t in said:
        word = clean(t).lower()
        got = "sound" if word.startswith("registrazione sonora") else _KIND_OF.get(word)
        if got:
            return _PRINTED.get(level, "books") if got == "printed" else got, None
    terms = {t.rpartition("#")[2].rpartition("/")[2] for t in words(pico, "dc:subject") if t.startswith("http")}
    for term, got in _KIND_OF_TERM:
        if term in terms:
            return got, said[0] if said else None
    if "beni_librari" in terms:                    # a library's holding: a text or a picture, by its class
        if "Text" in types:
            return _PRINTED.get(level, "books"), said[0] if said else None
        if "StillImage" in types:
            return "images", said[0] if said else None
    return "not-stated", said[0] if said else None


def languages(said: list[str]) -> tuple[list[str], list[str]]:
    """(each language once in the order stated, the words no row reads). A
    word not read is `und`: a language is stated, which is not known here."""
    out: list[str] = []
    unread: list[str] = []
    for t in said:
        for word in filter(None, (w.strip() for w in re.split("[,;]", t))):
            code = LANGUAGES.get(word.lower())
            if code is None:
                code = "und"
                if word.lower() != "und":
                    unread.append(word)
            if code not in out:
                out.append(code)
    return out, unread


def person(text: str, stated_as: str) -> dict[str, Any]:
    """`Verdi, Giuseppe <1813-1901>`, `Cave, Nick [interprete]`, `Pius <papa ;
    4.>`: the name, its dates, what else its angle brackets say, its role."""
    text, role = clean(text), None
    m = re.search(r"\s*\[([^\]]*)\]$", text) or re.search(r"(?<=>),\s*([^\[<>]*)$", text)
    if m and m[1].strip().lower() in ROLES:
        role, text = m[1].strip().lower(), text[:m.start()].strip()
    said: list[str] = []
    when = None
    if m := re.search(r"\s*<([^<>]*)>$", text):
        text = text[:m.start()].rstrip(" ,")
        for part in filter(None, (p.strip() for p in m[1].split(";"))):
            if when is None and re.search(r"\d{3,4}|\bsec\b", part):
                when = part
            else:
                said.append(part)
    if text.strip("[]").lower() in _ANONYMOUS:
        text = ANONYMOUS
    return {"name": text, "dates": when, "about": "; ".join(said) or None, "role": role, "stated_as": stated_as}


def people(mag: dict[str, Any], pico: dict[str, Any]) -> list[dict[str, Any]]:
    """The creators, then the contributors, one entry a name as stated."""
    return [p for field in ("creator", "contributor") for p in
            (person(t, field) for t in stated(mag, pico, field)) if p["name"]]


def part_of(level: str, title: str, catalogue_ids: list[str], mag: dict[str, Any],
            pico: dict[str, Any]) -> list[dict[str, Any]]:
    """What the record belongs to: `{title, year, issue, id}` of each "'fa parte
    di:'" line; an issue belongs to its periodical, by the catalogue
    number its issues share (`periodical_id`), its own year and number beside it."""
    out = []
    if level == "s" and title:
        year = next(iter(words(mag, "bib", "piece", "year")), None)
        out.append({"title": title, "year": int(year) if year and year.isdecimal() else None,
                    "issue": clean(next(iter(words(mag, "bib", "piece", "issue")), "")) or None,
                    "id": periodical_id(catalogue_ids)})
    for line in stated(mag, pico, "relation"):
        m = _PART_OF.match(line)
        if m is None or not m[2].strip():
            continue
        text, ident, year, issue = m[2], None, None, None
        if i := _CATALOGUE_ID.search(text):
            ident, text = i[1].strip(), text[:i.start()]
        if i := _ISSUE.search(text):
            year, issue, text = int(i[1]), i[2].strip() or None, text[:i.start()]
        out.append({"title": title_of(text.strip()), "year": year, "issue": issue, "id": ident})
    return out


def _covering(spans: list[dates.Span]) -> dates.Span:
    """Several stated dates are the ends of a range: `pico` writes the same two
    as `start=…; end=…;`."""
    if len(set(spans)) == 1:
        return spans[0]
    first = None if any(s.first is None for s in spans) else min(s.first for s in spans)
    last = None if any(s.last is None for s in spans) else max(s.last for s in spans)
    # a range's date is its first year, where a year is stated at all
    known = first is not None and any(s.first == first and s.date for s in spans)
    return dates.Span(first, last, f"{first:04d}" if known else None)


def dated(level: str, mag: dict[str, Any], pico: dict[str, Any],
          belongs: list[dict[str, Any]]) -> tuple[dates.Span | None, list[str]]:
    """(the first source that reads, the words read by none): `mag`'s dates,
    `pico`'s, its period, then the year in a part's "part of" line. AN ISSUE'S
    OWN YEAR GOES FIRST (`mag`'s `piece year`): the date beside it is its
    periodical's whole run, `1881-1945` on an issue of 1899."""
    said, also = words(mag, "bib", "dc:date"), words(pico, "dc:date")
    got = None
    for source in (said, also):
        if spans := [s for s in map(dates.read, source) if s is not None]:
            got = _covering(spans)
            break
    if got is None:
        got = next((s for s in map(dates.period, words(pico, "dcterms:temporal")) if s is not None), None)
    if level == "s":
        own = next((s for s in map(dates.read, words(mag, "bib", "piece", "year")) if s is not None), None)
        # the stated date stays where it is a finer one of the same year
        if own is not None and (got is None or (got.first, got.last) != (own.first, own.last)):
            got = own
    if got is not None:
        return got, []
    for b in belongs:
        if b["year"]:
            return dates.Span(b["year"], b["year"], f"{b['year']:04d}"), []
    return None, [t for t in dict.fromkeys((*said, *also))
                  if clean(t).strip("[]").replace(" ", "").rstrip(".").lower() not in ("s.d", "sd")]


def library(slug: str) -> str:
    """The holding library's name from its OAI set, which spells it in lower
    case without accents: `biblioteca_angelica_-_roma`."""
    text = unquote(slug).replace("_q_", '"').replace("_", " ")
    text = re.sub(r'"\s*([^"]*?)\s*"', r'"\1"', re.sub(r"\s+", " ", text)).strip()

    def cap(m: re.Match[str]) -> str:
        w = m[0]
        if re.fullmatch(r"ii|iii|iv|vi|vii|viii|ix|xi+|xxiii", w) or (len(w) == 2 and re.match(
                r"\)", text[m.end():]) and text[m.start() - 1] == "("):
            return w.upper()                       # Vittorio Emanuele III, (LE)
        small = w in _SMALL and m.start() and text[m.end():m.end() + 1] != "."
        return w if small else w[:1].upper() + w[1:]
    return re.sub(r"[^\W\d_]+", cap, text)


def holder(mag: dict[str, Any], pico: dict[str, Any]) -> tuple[str | None, str | None]:
    """(who holds the original, as written, its ISIL code): often a library
    other than the one that published the record."""
    for t in (*words(pico, "dcterms:rightsHolder"), *words(mag, "bib", "holdings", "library")):
        text = clean(t)
        m = _ISIL.search(text)
        name = text[:m.start()].strip() if m else text
        return name or None, f"IT-{m[1]}" if m else None
    return None, None


def collection(mag: dict[str, Any], pico: dict[str, Any]) -> tuple[str | None, str | None]:
    """(the digital collection, the address no row reads): `mag`'s name; where
    that is a web address `pico`'s; where both are, the names table, or the
    name after the address's `#`."""
    said = [clean(t) for t in words(mag, "gen", "collection")]
    for t in words(pico, "isDigitisedBy"):
        said += [clean(m[1]) for m in re.finditer(r"(?:^|;)collection=(.*?)(?=;(?:agency|completeness|stprog)=|$)",
                                                  t, re.S)]
    said = [t for t in said if t]
    for t in said:
        if not re.match(r"(https?://|www\.)", t):
            return t, None
    for t in said:
        address = re.sub(r"^https?://", "", t)
        if address in COLLECTIONS:
            return COLLECTIONS[address], None
        if "#" in address and (name := re.sub(r"[\s_]+", " ", unquote(address.rpartition("#")[2])).strip()):
            return name, None
    return None, said[0] if said else None


def rights(mag: dict[str, Any], pico: dict[str, Any]) -> list[str]:
    """What the record itself says of its rights, beside the portal's licence:
    `CC BY`, `Copyright: Comune Città di Castello`, `Solo uso personale`."""
    said = (*words(mag, "bib", "dc:rights"), *words(pico, "dc:rights"), *words(pico, "oai:rights"),
            *words(pico, "dcterms:license"))
    return list(dict.fromkeys(t for t in map(clean, said) if t))


def page_url(pico: dict[str, Any]) -> str | None:
    """The object's page on the portal, where a reader sees its images."""
    for t in words(pico, "dcterms:isReferencedBy"):
        if m := re.search(r"(?:^|;)\s*URL=(https?://\S+)$", t):
            return m[1]
    return None
