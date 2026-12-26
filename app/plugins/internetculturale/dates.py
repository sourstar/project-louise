"""Internet Culturale's dates, read by fixed rules (docs/notes/
internetculturale-collection.md §5, "Dates").

`read("fine 18. sec.")` is the first and last year a written date states, and
the date itself where the origin states one; None where no rule reads it. The
catalogues write a date in some 130 shapes; each rule here is one of them, and
what fits none is "not stated", never guessed.

INIZIO, METÀ, FINE ARE THE THIRDS OF WHAT THEY QUALIFY (operator, 2026-12-26):
of n years the first n/3 rounded, the last n/3 rounded, and what lies between.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as _day

#: no catalogue entry here is of a later year
LATEST = 2100


@dataclass(frozen=True)
class Span:
    """The years a date covers; `first` or `last` None where it is open."""
    first: int | None
    last: int | None
    #: `YYYY[-MM[-DD]]`: the date stated, or a range's first year; None where
    #: only a century or a decade is
    date: str | None = None

    @property
    def edtf(self) -> str:
        """EDTF's interval (ISO 8601-2): `1877/1923`, `1877/..`."""
        return "/".join(".." if y is None else f"{y:04d}" for y in (self.first, self.last))


_ROMAN = {"I": 1, "V": 5, "X": 10}
_MONTHS = ("gennaio|genn?|febbraio|febbr?|marzo|mar|aprile|apr|maggio|magg?|giugno|giu|luglio|lug|agosto|ago|"
           "settembre|sett?|ottobre|ott|novembre|nov|dicembre|dic")
_MONTH_OF = {"gen": 1, "feb": 2, "mar": 3, "apr": 4, "mag": 5, "giu": 6, "lug": 7, "ago": 8, "set": 9,
             "ott": 10, "nov": 11, "dic": 12}
_ISO = re.compile(r"(\d{4})(?:[-/.](\d{2})(?:[-/.](\d{2}))?)?(?:T00:00:00)?")
#: a day or a month not known is written `__`: `__/10/1828`, `23/__/1740`
_DMY = re.compile(r"(\d{2}|__)/(\d{2}|__)/(\d{4})")
#: `191976-2-3`: the century, then the whole date (Città di Castello's photographs)
_CENTURY_TWICE = re.compile(r"19(19\d{2})-(\d{1,2})-(\d{1,2})")
_COMPACT = re.compile(r"(\d{4})(\d{2})(\d{2})")
_WORDED = re.compile(rf"(?:(\d{{1,2}})\s+)?(?:({_MONTHS})\.?\s+)?(?:del\s+)?(\d{{4}})", re.I)
#: `19..`, `18XX`, `171X`: a century or a decade, its last figures not given
_PARTIAL = re.compile(r"(?:(?:\d{2}|__)/(?:\d{2}|__)/)?(\d{2})(\d?)[.X]{1,2}", re.I)
_CENTURY = re.compile(r"(?:sec(?:olo|\.)?\s*(\d{1,2}|[ivx]+)|(\d{1,2}|[ivx]+)\s*\.?\s*sec(?:olo|\.)?|([ivx]+))\.?", re.I)
_PART = re.compile(r"(prima metà|seconda metà|primo quarto|inizio|inizi|metà|fine)\s+(?:del\s+)?(.+)", re.I)
_FROM_TO = re.compile(r"\bdal (\d{4}) al (\d{4})\b", re.I)
_AFTER = re.compile(r"(?:post|dopo il)\s+(\d{4})|(\d{4})\s+sgg\.", re.I)
_BEFORE = re.compile(r"(?:ante|prima del)\s+(\d{4})|(\d{4})\s+prec\.", re.I)
_ABOUT = re.compile(r"\s*(?:\bca\.?|\bcirca)$", re.I)


def _tidy(text: str) -> str:
    """The brackets and question marks of a cataloguer's own supply taken out,
    one spelling of the apostrophe'd `metà`."""
    text = re.sub(r"[\[\]]|\(\?\)|\?", "", text)
    text = re.sub(r"\bmet(?:a'|a|à|à)(?=\W|$)", "metà", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def _real(y: int, m: int | None = None, d: int | None = None) -> str | None:
    """`YYYY[-MM[-DD]]` as far as it names a real day; None past LATEST."""
    if not 1 <= y <= LATEST:
        return None
    if not m or not 1 <= m <= 12:
        return f"{y:04d}"
    if not d:
        return f"{y:04d}-{m:02d}"
    try:
        return _day(y, m, d).isoformat()
    except ValueError:
        return f"{y:04d}-{m:02d}"


def _stated(text: str) -> Span | None:
    """One date: a year, a month or a day."""
    text = _ABOUT.sub("", text)
    if m := _ISO.fullmatch(text):
        # a time of day on 1 January is a year put in a field for instants
        y, mo, d = int(m[1]), int(m[2] or 0), int(m[3] or 0)
        said = _real(y) if text.endswith("-01-01T00:00:00") else _real(y, mo, d)
    elif m := _DMY.fullmatch(text):
        month = int(m[2]) if m[2] != "__" else None
        y, said = int(m[3]), _real(int(m[3]), month, int(m[1]) if m[1] != "__" else None)
    elif m := _CENTURY_TWICE.fullmatch(text):
        y, said = int(m[1]), _real(int(m[1]), int(m[2]), int(m[3]))
    elif m := _COMPACT.fullmatch(text):
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            return None
        said = _real(y, mo, d)
    elif m := _WORDED.fullmatch(text):
        y = int(m[3])
        said = _real(y, _MONTH_OF[m[2][:3].lower()] if m[2] else None, int(m[1] or 0))
        if m[1] and not m[2]:
            return None
    else:
        return None
    return Span(y, y, said) if said else None


def _number(text: str) -> int | None:
    if text.isdigit():
        n = int(text)
    else:
        n, last = 0, 0
        for c in reversed(text.upper()):
            v = _ROMAN[c]
            n, last = (n - v, last) if v < last else (n + v, v)
    return n if 1 <= n <= 21 else None


def part_of(first: int, last: int, word: str) -> tuple[int, int]:
    """The part of `first`..`last` that `word` names (module docstring)."""
    n, word = last - first + 1, word.lower()
    if word == "prima metà":
        return first, first + n // 2 - 1
    if word == "seconda metà":
        return first + n // 2, last
    if word == "primo quarto":
        return first, first + n // 4 - 1
    third = (2 * n + 3) // 6                       # n/3 rounded
    if word in ("inizio", "inizi"):
        return first, first + third - 1
    if word == "fine":
        return last - third + 1, last
    return first + third, last - third             # metà


def _century(text: str) -> tuple[int, int] | None:
    """A century, or the part of one that a word names."""
    word = None
    if m := _PART.fullmatch(text):
        word, text = m[1], m[2].strip()
    m = _CENTURY.fullmatch(text)
    # a two-figure century of the first millennium (`06. sec.`) is not read:
    # the one seen was a slip for the 16th
    if m is None or (m[1] or m[2] or "").startswith("0"):
        return None
    n = _number(m[1] or m[2] or m[3])
    if n is None:
        return None
    first, last = (n - 1) * 100 + 1, n * 100
    return part_of(first, last, word) if word else (first, last)


def _centuries(text: str) -> Span | None:
    """`sec. XVI`, `XVII-XVIII`, `fine 18. sec.-inizio 19. sec.`; a lone Roman
    numeral is a century only where the text says `sec` or a part of one:
    `VI` alone is an issue's number."""
    if not re.search(r"\bsec|secolo", text, re.I) and not _PART.search(text):
        return None
    ends = [_century(p.strip()) for p in re.split(r"\s*-\s*|\s+o\s+", text)]
    if len(ends) > 2 or None in ends or ends[0][0] > ends[-1][0]:
        return None
    return Span(ends[0][0], ends[-1][1])


def read(text: str) -> Span | None:
    """The years `text` states, by the first rule that reads it."""
    text = _tidy(text)
    if not text:
        return None
    if one := _stated(text):
        return one
    if m := _FROM_TO.search(text):                 # stated years win over words
        a, b = int(m[1]), int(m[2])
        return Span(a, b, _real(a)) if a <= b <= LATEST else None
    if m := _PARTIAL.fullmatch(text):
        a = int(m[1] + m[2]) * (10 if m[2] else 100)
        n = 10 if m[2] else 100
        # `187` + `.`: a figure given and one not; `19` + `..`: two not
        return Span(a, a + n - 1) if len(text.split("/")[-1]) == 4 and a < LATEST else None
    if m := _AFTER.fullmatch(text):
        y = int(m[1] or m[2])
        return Span(y, None, _real(y))
    if m := _BEFORE.fullmatch(text):
        return Span(None, int(m[1] or m[2]))
    text = _ABOUT.sub("", text)
    if text.endswith("-") and (one := _stated(text[:-1].strip())):      # still running, or no end given
        return Span(one.first, None, _real(one.first))
    # ranges, alone or in a list: from the first's start to the last's end
    ranges = []
    for piece in text.split(","):
        ends = [_stated(p.strip()) for p in piece.split("-")] if piece.count("-") == 1 else [_stated(piece.strip())]
        if None in ends or ends[0].first > ends[-1].first:
            ranges = []
            break
        ranges.append((ends[0].first, ends[-1].first))
    if ranges and ranges == sorted(ranges):
        return Span(ranges[0][0], max(b for _a, b in ranges), _real(ranges[0][0]))
    return _centuries(text)


def period(text: str) -> Span | None:
    """`pico`'s `start=1991; end=2000;` (dcterms:Period)."""
    m = re.fullmatch(r"\s*start=([^;]*);\s*end=([^;]*);?\s*", text)
    if m is None or (a := _stated(_tidy(m[1]))) is None:
        return None
    b = _stated(_tidy(m[2]))
    if b is not None and b.first < a.first:
        return None
    return Span(a.first, b.first if b else None, _real(a.first))
