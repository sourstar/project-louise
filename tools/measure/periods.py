"""THE TIME A STATEMENT IS ABOUT, and the candidates that existed then
(the operator, 2026-12-02, verbatim: "the book's period only if dates are
not mentioned; the text may refer to a different time frame").

The period a mention is linked in, in this order:
  (a) a date the passage itself states — for the statement (its "when"),
      else anywhere in the passage;
  (b) only where the passage states none, the BOOK'S period, from
      Gutenberg's own catalogue entry: its LCSH headings ("Milan (Italy) --
      History -- 1535-1796", "-- 16th century") and PG's 520 summary.
Never an outside source (CLAUDE.md, the fundamental rule).

A candidate's own span — inception (P571) or birth (P569) to dissolution
(P576) or death (P570), from its record in our wikidata collection — is
set against that period. A LOOKUP, not a hint (the operator, 2026-12-02,
"Errors 1, 3, 4 and 6 are bugs", and "Period awareness, what's wrong? It is a
simple lookup table"; München's report on the Italian run: "Francesco Sforza"
linked to Francesco I, 1401–1466, in a passage of the 1520s; "milanese" to an
item of 2015):
  - a candidate whose span lies WHOLLY outside the period is never linked:
    removed from the pick, and counted;
  - of those that fit, the LATEST-STARTING is shown first (the default pick):
    "Francia" in 1661 brings the Kingdom of France (987) above France (481);
  - a candidate whose span is not known stays, after them, to the model;
  - WHICH side of a life the date must fall on is what the passage says of
    the item: within it, or after the death for a grave, a burial, heirs…
    (tools/measure/pilot_lifetime.py).
Where the passage states no year, the period is the one the chunks before it
last stated (the narrative), and the book's catalogue only where none did.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

#: a year in prose: 3 or 4 digits, 500 to 2099 (a smaller number is a count),
#: never part of a longer number ("3,000", "1.500"); "the 1520s" is a decade
_YEAR = re.compile(r"(?<!\d)(?<!\d[.,])((?:[5-9]\d{2}|1\d{3}|20\d{2}))(s\b)?(?!\d)(?![.,]\d)")
_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
_CENTURY = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)\s+century\b|\b(?:secolo|siècle|siglo|século)\s+([IVXLC]+)\b|"
    r"\b([IVXLC]+)\s+(?:secolo|siècle|siglo|século)\b|\b(\d{1,2})\.\s*jahrhundert\b", re.I)
#: Wikidata's time value: "+1523-00-00T00:00:00Z"
_TIME = re.compile(r"^([+-])0*(\d{1,})-")
START_PROPS, END_PROPS = ("P571", "P569", "P580"), ("P576", "P570", "P582")


@dataclass(frozen=True)
class Period:
    lo: int
    hi: int
    source: str          # "the statement" | "the passage" | "the book's catalogue"

    def said(self) -> str:
        return f"{self.lo}" if self.lo == self.hi else f"{self.lo}-{self.hi}"


def _roman(s: str) -> int:
    total, prev = 0, 0
    for ch in reversed(s.upper()):
        v = _ROMAN.get(ch, 0)
        total, prev = (total - v, prev) if v < prev else (total + v, v)
    return total


def years_in(text: str) -> list[int]:
    """The years a text states: written years, and centuries as their first
    and last year."""
    text = str(text or "")
    out: list[int] = []
    for year, decade in _YEAR.findall(text):
        out += [int(year), int(year) + 9] if decade else [int(year)]
    for m in _CENTURY.finditer(text):
        n = next((int(g) if g.isdigit() else _roman(g) for g in m.groups() if g), 0)
        if 1 <= n <= 21:
            out += [(n - 1) * 100, (n - 1) * 100 + 99]
    return out


def period_of(texts: Iterable[str], source: str) -> Period | None:
    ys = [y for t in texts for y in years_in(t)]
    return Period(min(ys), max(ys), source) if ys else None


def book_period(record: dict) -> Period | None:
    """(b): the book's period from its own catalogue entry: the LCSH
    headings first, PG's 520 summary where they state no year."""
    extra = record.get("extra") or {}
    headings = ((extra.get("subjects_by_scheme") or {}).get("LCSH")) or record.get("subjects") or []
    got = period_of([str(h) for h in headings], "the book's catalogue")
    if got is None:
        got = period_of([str(s) for s in ((extra.get("marc") or {}).get("520") or [])], "the book's catalogue")
    return got


def _year(snak_value) -> int | None:
    t = (snak_value or {}).get("time") if isinstance(snak_value, dict) else None
    m = _TIME.match(str(t or ""))
    if not m:
        return None
    y = int(m.group(2))
    return -y if m.group(1) == "-" else y


def span_of(entity: dict | None) -> tuple[int | None, int | None]:
    """A candidate's own span: its earliest start (inception, birth) and its
    latest end (dissolution, death); None where its record states none."""
    claims = (entity or {}).get("claims") or {}

    def years(props):
        return [y for p in props for s in claims.get(p) or ()
                if isinstance(s, dict) and s.get("rank") != "deprecated"
                and (y := _year(((s.get("mainsnak") or {}).get("datavalue") or {}).get("value"))) is not None]
    starts, ends = years(START_PROPS), years(END_PROPS)
    return (min(starts) if starts else None, max(ends) if ends else None)


def fits(span: tuple[int | None, int | None], period: Period) -> bool | None:
    """True: the span overlaps the period; False: it lies wholly before or
    after it; None: the span is not known."""
    lo, hi = span
    if lo is None and hi is None:
        return None
    if lo is not None and lo > period.hi:
        return False
    if hi is not None and hi < period.lo:
        return False
    return True


def by_period(cands: list[dict], period: Period | None, entity: Callable[[str], dict | None],
              removed: list[dict] | None = None, rule: str = "alive") -> list[dict]:
    """The candidates the period admits, each with its span said ("dates"):
    those that fit, the latest-starting first (a start not known after the
    known ones), then those whose span is not known; those that cannot be
    the item then are left out, and appended to `removed`. `rule`
    (tools/measure/pilot_lifetime.py): "alive", the span overlaps the period;
    "posthumous", dead by its end; "mixed", the alive order with nothing
    removed. No period: as they were, with their dates."""
    from tools.measure import pilot_lifetime
    fit_, unknown, outside = [], [], []
    for n, c in enumerate(cands):
        span = span_of(entity(c["qid"])) if c.get("qid") else (None, None)
        said = "–".join("" if y is None else str(y) for y in span) if span != (None, None) else None
        c = {**c, **({"dates": said} if said else {})}
        got = (None if period is None else
               pilot_lifetime.dead_by(span, period) if rule == "posthumous" else fits(span, period))
        if got is False and rule != "mixed":
            if removed is not None:
                removed.append(c)
        elif got is False:
            outside.append(c)
        elif got is True:
            fit_.append((span[0] is None, -(span[0] or 0), n, c))
        else:
            unknown.append(c)
    if period is None:
        return unknown
    return [c for *_, c in sorted(fit_, key=lambda t: t[:3])] + unknown + outside


#: a word a date is written with besides its numbers: articles, "year", months
_DATE_WORDS = frozenset({
    "nel", "il", "l", "anno", "dell", "del", "di", "in", "a", "d", "the", "year", "of", "on", "circa", "ca", "c",
    "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre",
    "novembre", "dicembre", "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "st", "nd", "rd", "th"})


def reads_as_date(label: str) -> bool:
    """A label that is a year or a date and nothing else — "1850", "4 maggio
    1523", "1523-05-04", "the year 1850": a time, never an item (the operator,
    2026-12-02: "publication date → 1850 [Q7653]" is a bug)."""
    words = re.findall(r"[^\W\d_]+|\d+", str(label or "").casefold())
    if not words or not years_in(str(label)):
        return False
    return all(w.isdigit() and len(w) <= 4 or w in _DATE_WORDS for w in words)
