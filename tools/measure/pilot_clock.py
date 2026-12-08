"""THE NARRATIVE CLOCK (the operator, 2026-12-02, verbatim: "fell back to the
whole book's catalogue period is wrong, keep track of the timeline in the
narrative, covering jumps like 100 years before/after").

A book's clock is the time its text is at, read in BOOK ORDER without the
model:
  - an ABSOLUTE date the text states sets it: a year ("1523", "il 28 dicembre
    1523", a margin's "(1524)"), a century ("secolo XVI", "XVI secolo", "the
    16th century", "secoli IX e X");
  - a RELATIVE expression moves it from where it is: "cent'anni prima",
    "sette anni dopo", "l'anno seguente", "il secolo precedente", "di lì a un
    secolo", "two years later"; one of the same time ("in questo stesso
    anno", "pochi giorni dopo") leaves it, said. A flashback holds for what
    follows, until the text states another date ("tornando al 1525").
A chunk starts from the clock at the end of the chunk before it, which is
scanned even when the sample does not read it (`Clock.to`); the book's
catalogue span is the last resort, before the text has stated anything.
A CHAPTER whose heading or summary states years sets the clock at its first
chunk (`chapter_period`; the operator, 2026-12-07, "A"), and only the body's
chunks move it: a title page's printing year is not the narrative's time.

Within a chunk an item is judged by the date nearest it (`at`): the last
one before it in its sentence, else the first after it there, else the last
before the sentence, else the clock it started from — never a date stated
later in another sentence: with none before it, the book's catalogue.
Each says where it came from: "the passage", "relative: cent'anni prima from
1525", "the narrative clock from chunk 12".

The standard, written down: this is HeidelTime's NARRATIVE mode (Strötgen &
Gertz 2013; its reference time for a relative expression is the last date
the text mentioned), and TimeML's TIMEX3 the form of what it finds.
HeidelTime has Italian resources; adopting it means a Java service with
TreeTagger beside the pilot, and it would pay when the clock moves into a
stage, or when its day and month precision matters (here a year is enough).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from tools.measure import periods

_N_IT = {"un": 1, "uno": 1, "una": 1, "due": 2, "tre": 3, "quattro": 4, "cinque": 5, "sei": 6, "sette": 7,
         "otto": 8, "nove": 9, "dieci": 10, "undici": 11, "dodici": 12, "tredici": 13, "quattordici": 14,
         "quindici": 15, "sedici": 16, "diciassette": 17, "diciotto": 18, "diciannove": 19, "venti": 20,
         "trenta": 30, "quaranta": 40, "cinquanta": 50, "sessanta": 60, "settanta": 70, "ottanta": 80,
         "novanta": 90, "cento": 100, "cent": 100, "duecento": 200, "trecento": 300, "quattrocento": 400,
         "cinquecento": 500, "mille": 1000}
_N_EN = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
         "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30,
         "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
         "a hundred": 100, "one hundred": 100, "a thousand": 1000}
_NUM_IT = r"(\d{1,4}|" + "|".join(sorted(_N_IT, key=len, reverse=True)) + r")"
_NUM_EN = r"(\d{1,4}|" + "|".join(sorted(_N_EN, key=len, reverse=True)) + r")"
_APOS = r"['’]?\s*"
_BACK_IT = r"(prima|innanzi|avanti|addietro|indietro)"
_ON_IT = r"(dopo|appresso|più\s+tardi|poi)"
#: (pattern, how it moves the clock): +n/-n years from a group's number, a
#: fixed shift, or a century step ("century", ±1)
RELATIVE: list[tuple[re.Pattern, str, int]] = [
    (re.compile(rf"\b{_NUM_IT}{_APOS}ann[oi]\s+{_BACK_IT}\b", re.I), "years", -1),
    (re.compile(rf"\b{_NUM_IT}{_APOS}ann[oi]\s+{_ON_IT}\b", re.I), "years", +1),
    (re.compile(rf"\b(?:dopo|di\s+lì\s+a|di\s+li\s+a)\s+{_NUM_IT}{_APOS}ann[oi]\b", re.I), "years", +1),
    (re.compile(r"\bl['’]\s*anno\s+(seguente|successivo|dopo|appresso|vegnente)\b", re.I), "fixed", +1),
    (re.compile(r"\bl['’]\s*anno\s+(precedente|innanzi|avanti|prima|antecedente)\b", re.I), "fixed", -1),
    (re.compile(r"\b(?:(?:in|nel)\s+)?(?:questo|quello|quel|lo|il|nello)\s+(?:stesso|medesimo)\s+anno\b"
                r"|\bin\s+quell['’]\s*anno\b|\bnel\s+medesimo\s+anno\b", re.I), "fixed", 0),
    (re.compile(r"\b(?:pochi|alcuni|qualche|parecchi|\d+|due|tre|quattro|cinque|sei|sette|otto|dieci)\s+"
                r"(?:giorni|giorno|mesi|mese|settimane|settimana)\s+(?:dopo|appresso|prima|innanzi)\b"
                r"|\bil\s+giorno\s+(?:seguente|dopo|appresso)\b|\bl['’]\s*indomani\b", re.I), "fixed", 0),
    (re.compile(r"\bil\s+secolo\s+(precedente|innanzi|avanti|passato|scorso|antecedente)\b", re.I), "century", -1),
    (re.compile(r"\bil\s+secolo\s+(seguente|successivo|appresso|dopo|vegnente)\b", re.I), "century", +1),
    (re.compile(rf"\b(un|mezzo)\s+secolo\s+{_BACK_IT}\b", re.I), "secolo", -1),
    (re.compile(rf"\b(un|mezzo)\s+secolo\s+{_ON_IT}\b", re.I), "secolo", +1),
    (re.compile(r"\bdi\s+l[iì]\s+a\s+(un|mezzo)\s+secolo\b", re.I), "secolo", +1),
    (re.compile(rf"\b{_NUM_EN}\s+years?\s+(before|earlier|previously)\b", re.I), "years", -1),
    (re.compile(rf"\b{_NUM_EN}\s+years?\s+(later|after|afterwards|afterward|on)\b", re.I), "years", +1),
    (re.compile(r"\bthe\s+(following|next|succeeding|ensuing)\s+year\b", re.I), "fixed", +1),
    (re.compile(r"\bthe\s+(previous|preceding|former)\s+year\b", re.I), "fixed", -1),
    (re.compile(r"\b(?:in\s+)?(?:that|the)\s+(?:same|very\s+same)\s+year\b", re.I), "fixed", 0),
    (re.compile(r"\bthe\s+(previous|preceding|former)\s+century\b", re.I), "century", -1),
    (re.compile(r"\bthe\s+(following|next|succeeding)\s+century\b", re.I), "century", +1),
    (re.compile(r"\b(a|half\s+a)\s+century\s+(before|earlier)\b", re.I), "century_en", -1),
    (re.compile(r"\b(a|half\s+a)\s+century\s+(later|after|afterwards)\b", re.I), "century_en", +1),
]
#: "secoli IX e X": two centuries, one span
_CENTURIES = re.compile(r"\bsecoli\s+([IVXLC]+)\s+(?:e|ed|al|-)\s+([IVXLC]+)\b", re.I)


@dataclass(frozen=True)
class Point:
    """A date the clock is at, from `at` in the chunk's text on."""
    at: int
    lo: int
    hi: int
    how: str                # "absolute", or "relative: <phrase> from <base>"

    def period(self, source: str | None = None) -> periods.Period:
        return periods.Period(self.lo, self.hi, source or ("the passage" if self.how == "absolute" else self.how))


def _number(word: str, table: dict[str, int]) -> int | None:
    w = " ".join(word.casefold().split())
    return int(w) if w.isdigit() else table.get(w)


def _absolutes(text: str, taken: list[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
    """(start, end, lo, hi) of every year and century the text states, none inside a relative phrase."""
    out = []
    free = lambda a, b: not any(x < b and a < y for x, y in taken)  # noqa: E731
    for m in _CENTURIES.finditer(text):
        a, b = periods._roman(m.group(1)), periods._roman(m.group(2))
        if 1 <= a <= 21 and 1 <= b <= 21 and free(m.start(), m.end()):
            out.append((m.start(), m.end(), (min(a, b) - 1) * 100, max(a, b) * 100 - 1))
            taken = [*taken, (m.start(), m.end())]
    for m in periods._CENTURY.finditer(text):
        n = next((int(g) if g.isdigit() else periods._roman(g) for g in m.groups() if g), 0)
        if 1 <= n <= 21 and free(m.start(), m.end()):
            out.append((m.start(), m.end(), (n - 1) * 100, (n - 1) * 100 + 99))
    for m in periods._YEAR.finditer(text):
        if free(m.start(), m.end()):
            y = int(m.group(1))
            out.append((m.start(), m.end(), y, y + 9 if m.group(2) else y))
    return out


def walk(text: str, start: periods.Period | None) -> list[Point]:
    """The chunk's dates in text order, each where the clock moves to: an
    absolute one sets it, a relative one moves it from where it is (from
    `start`, the clock the chunk began at, before any)."""
    rel = []
    for pat, kind, sign in RELATIVE:
        for m in pat.finditer(text):
            rel.append((m.start(), m.end(), kind, sign, m))
    rel.sort(key=lambda t: (t[0], -(t[1] - t[0])))
    kept: list[tuple] = []
    for t in rel:
        if not any(k[0] < t[1] and t[0] < k[1] for k in kept):
            kept.append(t)
    events = [(a, b, "abs", (lo, hi)) for a, b, lo, hi in _absolutes(text, [(k[0], k[1]) for k in kept])]
    events += [(k[0], k[1], "rel", k) for k in kept]
    events.sort(key=lambda e: e[0])
    # A PHRASE OF THE SAME YEAR GIVING ITS YEAR ("in questo stesso anno 1523"):
    # the year is the date, the phrase moves nothing (chunk 13 read it as the
    # 1516 of the "sette anni prima" before it, then 1523)
    events = [e for n, e in enumerate(events)
              if not (e[2] == "rel" and e[3][2] == "fixed" and e[3][3] == 0 and n + 1 < len(events)
                      and events[n + 1][2] == "abs" and events[n + 1][0] - e[1] <= 3)]
    cur = (start.lo, start.hi, start.said()) if start is not None else None
    out: list[Point] = []
    for a, _b, kind, data in events:
        if kind == "abs":
            lo, hi = data
            out.append(Point(a, lo, hi, "absolute"))
            cur = (lo, hi, periods.Period(lo, hi, "").said())
            continue
        if cur is None:
            continue                         # a relative expression with no clock yet moves nothing
        _, _, how, sign, m = data
        phrase = " ".join(m.group(0).split())
        lo, hi, base = cur
        if how == "years":
            n = _number(m.group(1), _N_IT if m.re.pattern.find("ann") >= 0 else _N_EN)
            if n is None:
                continue
            lo, hi = lo + sign * n, hi + sign * n
        elif how == "fixed":
            lo, hi = lo + sign, hi + sign
        elif how in ("secolo", "century_en"):
            n = 50 if m.group(1).casefold().startswith(("mezzo", "half")) else 100
            lo, hi = lo + sign * n, hi + sign * n
        else:                                # "century": the previous or the next one
            c = lo // 100 + sign
            lo, hi = c * 100, c * 100 + 99
        out.append(Point(a, lo, hi, f"relative: {phrase} from {base}"))
        cur = (lo, hi, periods.Period(lo, hi, "").said())
    return out


def at(points: list[Point], lo: int, hi: int, pos: int, start: periods.Period | None) -> periods.Period | None:
    """The date an item at `pos`, in the sentence [lo, hi), is judged by;
    None where the text has stated none before it (the book's catalogue
    then). Never a date stated LATER in another sentence (München, the
    9ce2bb44 rerun: the title page's «PIETRO VERRI» judged by a 1044 further
    down the chunk)."""
    before = [p for p in points if lo <= p.at <= pos]
    if before:
        return before[-1].period()
    after = [p for p in points if pos < p.at < hi]
    if after:
        return after[0].period()
    earlier = [p for p in points if p.at < lo]
    if earlier:
        return earlier[-1].period()
    return start


#: a heading said in a period's source, cut to this many characters
HEADING_SAID = 80


def chapter_period(heading: str, summaries: list[str]) -> periods.Period | None:
    """A CHAPTER'S PERIOD (the operator, 2026-12-07, "A"): the years its
    heading states ("Capitolo III — 1494-1500") and its summary states
    ("1494. — La discesa di Carlo VIII…", the role `argument`,
    app/plugins/gutenberg/structure.py), as one span. None where neither
    states a year. It ORDERS a chapter's candidates and removes none, and is
    never a fact's own date: the passage did not state it for the fact."""
    h = " ".join(str(heading or "").split())
    own = periods.period_of([h], "")
    summary = periods.period_of(summaries, "")
    got = [p for p in (own, summary) if p is not None]
    if not got:
        return None
    said = (h if len(h) <= HEADING_SAID else h[:HEADING_SAID - 1] + "…")
    source = ("the chapter's heading and summary" if own and summary else
              "the chapter's heading" if own else "the chapter's summary")
    return periods.Period(min(p.lo for p in got), max(p.hi for p in got),
                          f"{source}" + (f" «{said}»" if own else ""))


class Clock:
    """A book's clock over its chunks in book order (`to`): every chunk
    before the one asked is scanned, read by the sample or not — a pure
    function of the texts, so a resumed run gets the same clock.

    `chapters` (`chapter_period`): a chapter's period keyed by its first
    chunk, which sets the clock there as a date the text states would — the
    dates its passages state move it on from it, as before. `moves(j)`: does
    chunk j's text move the clock — the body's chunks do; a title page's
    printing year, a contents line's dates and a summary (already in its
    chapter's period) do not. Without either, every chunk moves it and no
    chapter sets it (the clock before 2026-12-07)."""

    def __init__(self, chapters: dict[int, periods.Period] | None = None,
                 moves: Callable[[int], bool] | None = None) -> None:
        self.done = 0
        self.state: tuple[int, int, str] | None = None     # lo, hi, the source said
        self.chapters = dict(chapters or {})
        self.moves = moves or (lambda j: True)

    def to(self, i: int, cut: list[tuple[str, str]]) -> periods.Period | None:
        """The clock at the start of chunk `i`."""
        for j in range(self.done, i + 1):
            ch = self.chapters.get(j)
            if ch is not None:       # idempotent: at j the state is the chapter's until j is walked
                self.state = (ch.lo, ch.hi, f"{ch.source}, from chunk {j}")
            if j < i and self.moves(j):
                pts = walk(cut[j][1], self.period())
                if pts:
                    p = pts[-1]
                    self.state = (p.lo, p.hi, f"the narrative clock from chunk {j}"
                                  + ("" if p.how == "absolute" else f" ({p.how})"))
        self.done = max(self.done, i)
        return self.period()

    def period(self) -> periods.Period | None:
        if self.state is None:
            return None
        lo, hi, source = self.state
        return periods.Period(lo, hi, source)
