"""WHAT A RECORD IS FOUND BY: its text, written for the kind of thing it is
(docs/notes/internetculturale-collection.md §6, "The text, by kind").

136 libraries describe nine kinds of thing in one set of Dublin Core fields,
and what a field holds follows the KIND more than the library. `description`
is a newspaper's holdings (`[consistenza] 1(1889)-9(1903)`), a film poster's
credits, a letter's summary; `relation` is an article's issue, a poster's
original title, a newspaper's other names. The libraries say which, in a label
before the words (`'titolo uniforme:' …`, `[numerazione] …`). So one table by
label says what each statement is, and a few rows by kind say the rest:

  * a statement that is no description of the thing (what a library holds of
    a run, a printer's device, a sheet's size) stays in the record and out of
    the text;
  * another title of the same thing enters it: a poster of "L'uomo della
    Grande Muraglia" is found by "The Great Wall of China" too;
  * a placeholder (`[S.l. : s.n.]`) and a bare code (`IT`, `4108`) say nothing.

Everything left out here is in `extra.mag` and `extra.pico`, whole.
"""
from __future__ import annotations

import re
from typing import Any

from . import card

#: a relation's label -> what it gives. `part` is `card.part_of`'s; `down` is
#: the other end of the same link, on the part's own record
RELATIONS = {
    "fa parte di": "part", "comprende": "down", "contiene": "down", "contiene anche": "down",
    **dict.fromkeys(("titolo uniforme", "titolo musicale uniforme", "variante del titolo", "titolo parallelo",
                     "titolo paralleto", "titolo presente", "titolo elaborato", "titolo identificato", "titolo film",
                     "titolo alternativo", "titolo aggiunto", "titolo letterario", "titolo di raggruppamento",
                     "opera letteraria desunta", "appellativo", "già"), "title"),
    **dict.fromkeys(("incipit testuale", "incipiti testuale", "incipit"), "incipit"),
    **dict.fromkeys(("continua con", "contina con", "continuazione di", "fuso con", "supplemento di", "pubblicato con",
                     "legato con", "vedi anche", "risorse collegate", "collana"), "related"),
}
#: a relation without a label is another name of the thing in these kinds
#: (`Il Piccolo: edizione del meriggio`); a letter's is the folder it lies in
UNLABELLED_TITLE = frozenset({"periodicals", "images", "sound", "sheet-music"})
#: a description's label -> no word of what the thing is about
NOT_ABOUT = frozenset({"consistenza", "numerazione", "impronta", "marca", "descrizione basata su", "tecnica"})

_LABEL = re.compile(r"""^(?:(['"])\s*([^'":]{2,40}?)\s*(:?)\s*\1\s*:?|\[([a-z]{4,20})\]|([^\W\d][^:.;\[\]]{3,30}?)\s*:)\s*""",
                    re.I)
_NUMBER = re.compile(r"\s*\{[^{}]*\}\s*$")
_SIZE = re.compile(r"(?:cartaceo|membranaceo|carta)?[\s,;]*(?:\d+\s*x\s*\d+\s*(?:mm|cm)\.?)?", re.I)
_CODE = re.compile(r"\d+|[A-Za-z]{2}")
_DEWEY = re.compile(r"^\d{3}(?:\.\d+)?(?:\s*-\s*|$)")
#: `[S.l. : s.n.]`, `s.d.`: no place, no publisher, no date
_NOWHERE = re.compile(r"(?<![\w.])s\.\s?[lnd]\.?(?=[\s\[\](),;:!]|$)", re.I)
_YEARS = re.compile(r"\d{4}")
_YEAR = re.compile(r"(?<!\d)(?<!\bn\. )(?<!\bn\.)(?:1[4-9]|20)\d\d(?!\d)")


def label(text: str) -> tuple[str | None, str]:
    """(the label before a statement, in lower case, the statement). Quotes
    without a colon are a label only where the table has it: a title can start
    with a quoted word."""
    m = _LABEL.match(text)
    if m is None:
        return None, text
    name = re.sub(r"\s+", " ", m[2] or m[4] or m[5]).lower()
    if m[2] and not m[3] and name not in RELATIONS:
        return None, text
    return name, text[m.end():].strip()


def relations(kind: str, stated: list[str]) -> dict[str, list[Any]]:
    """The record's `relation` lines, each by its label: other titles, the
    first words of the text, and what else it is linked to."""
    out: dict[str, list[Any]] = {"titles": [], "incipit": [], "related": []}
    for line in stated:
        m = _LABEL.match(line)
        name, said = label(line) if m is not None and (m[2] or m[4]) else (None, line)
        if not said or "://" in said:
            continue
        gives = RELATIONS.get(name) if name else ("title" if kind in UNLABELLED_TITLE else "related")
        number = _NUMBER.search(said)
        words = said[:number.start()].strip() if number else said
        if gives == "title":
            out["titles"].append(card.title_of(words).lstrip("*").strip())
        elif gives == "incipit":
            out["incipit"].append(words)
        elif gives == "related":
            out["related"].append({"relation": name, "title": card.title_of(words),
                                   "id": number[0].strip()[1:-1].strip() if number else None})
    for k in ("titles", "incipit"):
        out[k] = [t for t in dict.fromkeys(out[k]) if t]
    return out


def published(text: str) -> str:
    """Where and by whom, the cataloguer's "no place, no publisher" taken out."""
    text = _NOWHERE.sub("", text)
    text = re.sub(r"\[[\s:;,.]*\]", "", text)
    if text.count("[") > text.count("]"):
        text = re.sub(r"\[[\s:;,.]*$", "", text)
    text = re.sub(r"\[[\s:;,.]+", "[", text)
    text = re.sub(r"(?:\s*[:;]\s*)+(?=[;:])", " ", text)
    return re.sub(r"\s+", " ", text).strip(" :;,") if text.strip(" .:;,") else ""


def about(title: str, stated: list[str]) -> list[str]:
    """The descriptions that say something of the thing, beyond its title."""
    out = []
    for t in stated:
        name, _said = label(t)
        if name in NOT_ABOUT or _SIZE.fullmatch(t) or t.rstrip(".").lower() == title.rstrip(".").lower():
            continue
        out.append(t)
    return out


def _run_of(stated: list[str]) -> str | None:
    """A periodical's years from its numbering: `[numerazione] A. 1, n. 1 (1
    gen. 1882)-a. 4, n. 52 (30 dic. 1885)` is 1882-1885."""
    for t in stated:
        name, said = label(t)
        years = _YEAR.findall(said) if name == "numerazione" else []
        if len(years) > 1 and years[-1] >= years[0]:
            return f"{years[0]}-{years[-1]}"
        if years:                                  # `-a. 4, n. 9 (1870)`: its end alone; `(1895)-`: no end given
            return f"{'-' if said.startswith('-') else ''}{years[0]}{'-' if said.rstrip(' .').endswith('-') else ''}"
    return None


def supplied_title(extra: dict[str, Any], dates: list[str]) -> str:
    """A title for the record that states none, IN SQUARE BRACKETS, as ISBD
    writes a title the cataloguer supplied: a letter by its writer and reader,
    a track by its record. "" where nothing names it."""
    names = [p["name"] for p in extra["people"] if p["name"] != card.ANONYMOUS][:2]
    of = " ; ".join(names) or next((b["title"] for b in extra["part_of"] if b["title"]), "")
    return f"[{', '.join([of, *dates[:1]])}]" if of else ""


def text(title: str, extra: dict[str, Any], subjects: list[str], date: str | None, mag: dict[str, Any],
         pico: dict[str, Any]) -> str:
    """What the text index and the encoder read: the description in the
    catalogue's words, a line a field.

    AN ISSUE'S IS ITS PERIODICAL'S (the note, §6: one text per title): its own
    number and date are fields, so a title's issues have one text and any of
    them can carry it. Its date line is the periodical's whole run."""
    issue = extra["level"] == "s"
    dates, notes = card.stated(mag, pico, "date"), card.stated(mag, pico, "description")
    if issue:
        dates = [d for d in dates if len(set(_YEARS.findall(d))) > 1] or [d for d in (_run_of(notes),) if d]
    elif not dates and date:                       # an article: its issue's year
        dates = [date]
    said = {
        "Altri titoli": [t for t in extra["other_titles"] if t.lower() != title.lower()],
        "Autori": [p["name"] + (f" ({p['role']})" if p["role"] else "") for p in extra["people"]
                   if p["name"] != card.ANONYMOUS],
        "Fa parte di": [b["title"] for b in extra["part_of"] if not issue],
        "Data": dates,
        "Pubblicazione": [t for t in map(published, card.stated(mag, pico, "publisher")) if t],
        "Soggetti": [t for t in (_DEWEY.sub("", s) for s in subjects) if t],
        "Luoghi": extra["places"],
        "Descrizione": about(title, notes),
        "Incipit": extra["incipit"],
        "Raccolta": [extra["collection"]] if extra["collection"] else [],
        "Biblioteca": [extra["holder"] or extra["library"]],
    }
    lines = [title] if title else []
    return "\n".join(lines + [f"{k}: {' ; '.join(dict.fromkeys(v))}" for k, v in said.items() if any(v)]
                     ).replace(card.LOST, "\ufffd")


def places(stated: list[str]) -> list[str]:
    """The places as the library wrote them; a bare number or country code is none."""
    return [p for p in stated if not _CODE.fullmatch(p)]
