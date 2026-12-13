"""THE ATTRIBUTION CHECK of a describer's reading (operator, 2026-12-06, "B":
"cross check that in the description the name of the author and the date of
the artefact, if any, match the metadata, otherwise fix it";
docs/notes/derived-reading-amendment.md §11).

The describer reads the image alone; its prompt forbids naming the artist or
a date unless they are written in the image, and asks legible text quoted
exactly. What it still says about WHO made the work and WHEN is checked here
against what the SOURCE RECORD states (`step_of.method.check.fields`), never
against anything outside the corpus (CLAUDE.md, "a collection holds only the
information contained in its corpus"). 2026-12-06's ten masterpieces: two
describers read Carpeaux's signature on *Ugolino and His Sons* as "A. Cain"
and "A. Rodin"; both are what this check catches.

Pure functions of (text, record values), so the gate, the read run and the
read stage give the same verdict, and a verifier reproduces it:

- `of_record`: the record's makers and date, by the method's field paths
  (a path may read a key inside an `extra` value, of each item of a list:
  the begin is then the least year, the end the greatest);
- `disagreements`: what the text says about the maker or the date that the
  record contradicts. A maker is said by a QUOTED SIGNATURE (the quote whose
  nearest specific cue is a signature word: "signature", "signed",
  "monogram", "initials", "fecit", ...) or by an authorship phrase ("painted
  by", "attributed to", "a portrait by", "the artist"); a date by a year,
  decade or century outside quotes, or inside a quoted signature or date. A
  quote cued as a title, a caption or plain text is not a claim about the
  work's maker or date and is never checked. What the record does not state
  is never contradicted: no maker in the record, no maker checked;
- `cut`: the sentences that still disagree after the model's correction,
  removed — the last resort (operator's B, its failure path: a description
  that contradicts the record is never held).

A maker agrees when a word of the quote or phrase (three letters or more,
accents and case folded, signature formulas such as "f.", "pinx." and
"sculp." dropped) is a word of one of the record's makers or a prefix of one
("Carp." for Carpeaux); a quote of initials alone agrees when its letters
are, in order, among a maker's initials. A year agrees inside the record's
[begin, end]; a decade or century when it overlaps it.

STANDARD, WRITTEN DOWN (CLAUDE.md, "do not reinvent the wheel"): matching
person names is named-entity recognition and record linkage (spaCy's NER,
the Fellegi–Sunter model). Neither is adopted: the case is narrow — the
describer is told not to name anyone, so what is left is a quoted signature
or a breach of the prompt — and a model dependency would put a second model's
version inside every reading's verdict. Adopting NER would pay if
descriptions were let to name people freely; then `disagreements` would take
its spans in place of the cue rules here.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

from . import object_check

#: `step_of.method.check.version`: what the rules above are. A change of a
#: rule is a new version, so a new method and every figure checked again.
#: 2 (operator, 2026-12-07, "A"): also the work's object kind and material
#: against the record's object names and medium (app/hold/object_check.py),
#: where the method's fields name them; a version-1 method names neither and
#: is checked as it was
#: 3 (operator, 2026-12-07, "Run unattended", after campaign 2 measured
#: version 2 fresh: half its flags false, a fifth of the record's errors
#: caught): open media, parts, abalone; fibres, print techniques, more
#: materials and kinds (app/hold/object_check.py). Version 2 was never held
#: by a collection (met-described stayed at 1), so it is not kept: a
#: node applies the rules of the versions it lists, and only those
VERSION = 3
VERSIONS = (1, 3)

#: the record paths a check reads, by default (a §9.5 key, or `extra.<key>`):
#: a source plugin that states its own (`attribution_fields`) wins
DEFAULT_FIELDS: dict[str, Any] = {"makers": ["creators"], "begin": "date", "end": "date",
                                  "date": "date"}


@dataclass(frozen=True)
class Attribution:
    """What the source record states about who made the work and when."""
    makers: tuple[str, ...]
    begin: int | None
    end: int | None
    #: the record's own display of the date, for the correction prompt
    date: str = ""
    #: what the record names the object (version 2: its object name, title,
    #: classification), and its medium; empty where the method reads none
    objects: tuple[str, ...] = ()
    medium: str = ""


@dataclass(frozen=True)
class Disagreement:
    kind: str           # "maker" | "date" | "object" | "material"
    said: str           # the description's words that disagree
    start: int          # where they are in the text
    end: int

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "said": self.said}


# ---------------------------------------------------------------- the record

def _path(record: dict[str, Any], path: str) -> Any:
    """A §9.5 key, `extra.<key>`, or `extra.<key>.<sub>…` (09 §9.3, amended
    2026-12-12): each `<sub>` is read of the value, of every item where the
    value is a list, and the values found are a list (the Louvre's
    `extra.dateCreated.startYear`: one per stated date).

    STANDARD, WRITTEN DOWN: this is JSONPath's `$.extra.<key>[*].<sub>`
    (RFC 9535), member names and wildcards over arrays only. The RFC is not
    adopted whole — filters, slices and recursive descent would put a query
    language inside every Codex for one case; it would pay if a check had to
    select items by value (the Louvre's dates by `type`)."""
    if not path.startswith("extra."):
        return record.get(path)
    key, *subs = path[6:].split(".")
    v = (record.get("extra") or {}).get(key)
    for sub in subs:
        found = [i.get(sub) for i in (v if isinstance(v, list) else [v]) if isinstance(i, dict)]
        v = [x for f in found for x in (f if isinstance(f, list) else [f]) if x is not None]
    return v


def _years(v: Any) -> list[int]:
    """The years a path's value states: one for a scalar, one per item that
    is a year for a list."""
    return [y for y in (_year(x) for x in (v if isinstance(v, list) else [v])) if y is not None]


def _year(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        m = re.match(r"\s*(-?\d{1,4})\b", v)
        return int(m.group(1)) if m else None
    return None


#: a maker the record names as no one ("Unidentified artist", "Unknown",
#: "Anonymous, British, 18th century"): the record states no maker there
_UNNAMED = re.compile(r"^\s*(?:unidentified|unknown|anonymous|anon\.)", re.I)


def of_record(record: dict[str, Any], fields: dict[str, Any]) -> Attribution:
    """The record's makers and date, by `fields` (`step_of.method.check.fields`).
    What the record states as no one or no date is not a maker or a date: an
    unidentified maker, and a begin and end both 0 (no year 0 exists; the
    Met's API writes 0 and 0 where it knows no date)."""
    makers: list[str] = []
    for p in fields.get("makers") or []:
        v = _path(record, p)
        for name in (v if isinstance(v, list) else [v]):
            if (isinstance(name, str) and name.strip() and not _UNNAMED.match(name)
                    and name.strip() not in makers):
                makers.append(name.strip())
    # a path that reads several years (a list) spans them: the least begins,
    # the greatest ends; a scalar is read as it always was
    begins = _years(_path(record, fields["begin"])) if fields.get("begin") else []
    ends = _years(_path(record, fields["end"])) if fields.get("end") else []
    begin = min(begins) if begins else None
    end = max(ends) if ends else None
    if begin == 0 and end in (0, None) or end == 0 and begin is None:
        begin = end = None
    if begin is None:
        begin = end
    if end is None:
        end = begin
    if begin is not None and end is not None and end < begin:
        begin, end = end, begin
    shown = _path(record, fields["date"]) if fields.get("date") else None
    if isinstance(shown, list):
        shown = "; ".join(x.strip() for x in shown if isinstance(x, str) and x.strip())
    date = shown.strip() if isinstance(shown, str) else ""
    objects: list[str] = []
    for p in fields.get("object") or []:
        v = _path(record, p)
        for name in (v if isinstance(v, list) else [v]):
            if isinstance(name, str) and name.strip() and name.strip() not in objects:
                objects.append(name.strip())
    m = _path(record, fields["medium"]) if fields.get("medium") else None
    medium = m.strip() if isinstance(m, str) else ""
    return Attribution(tuple(makers), begin, end, date, tuple(objects), medium)


def as_fields(a: Attribution) -> tuple:
    """`describer.Figure.fields`: the record values a check reads, so part of
    the carry key (a record whose maker or date moved is checked again). The
    object names and the medium only where the method reads them, so a
    version-1 reading's key is as it was."""
    out: tuple = (("makers", list(a.makers)), ("begin", a.begin), ("end", a.end), ("date", a.date))
    if a.objects or a.medium:
        out += (("objects", list(a.objects)), ("medium", a.medium))
    return out


def of_fields(fields: Iterable) -> Attribution:
    d = dict((k, v) for k, v in fields)
    return Attribution(tuple(d.get("makers") or ()), d.get("begin"), d.get("end"), d.get("date") or "",
                       tuple(d.get("objects") or ()), d.get("medium") or "")


# -------------------------------------------------------------- the text

_QUOTE = re.compile(r"“([^”\n]{1,300})”|\"([^\"\n]{1,300})\"|«([^»\n]{1,300})»|‘([^’\n]{1,300})’")
_SIGN = re.compile(r"\b(?:sign(?:s|ed|ing|ature|atures)?|monogram(?:s|med)?|initial(?:s|led|ed)?"
                   r"|fecit|pinxit|sculpsit|invenit|delineavit)\b", re.I)
_DATE_CUE = re.compile(r"\b(?:dated|date|dates)\b", re.I)
_OTHER_CUE = re.compile(r"\b(?:titl(?:e|ed|es)|caption(?:ed|s)?|legend|dedicat\w*|motto|label(?:led|ed|s)?)\b",
                        re.I)
_NAME = r"([A-Z][\w'’.\-]*(?:\s+(?:van|von|de|del|della|der|da|di|le|la|du|y|[A-Z][\w'’.\-]*)){0,4})"
_AUTHORSHIP = re.compile(
    r"\b(?:(?:painted|drawn|carved|sculpted|modell?ed|made|created|executed|engraved|etched|designed"
    r"|cast|signed|attributed|ascribed)\s+(?:to|by)"
    r"|(?:painting|portrait|sculpture|statue|bust|drawing|print|engraving|etching|work|canvas|panel"
    r"|piece|vase|figure|figurine|relief|photograph)\s+by"
    r"|(?:the\s+)?(?:artist|painter|sculptor|engraver|printmaker|potter|maker)\s*,?(?:\s+is)?)"
    r"\s+" + _NAME)
_ERA_BC = r"\s*(?:BC|BCE|B\.\s?C\.(?:\s?E\.)?)"
_YEAR = re.compile(r"(?<![\w.,])(\d{3,4})(s)?(" + _ERA_BC + r")?(?![\w,]|\.\d)")
_CENTURY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)[\s\-]+century(" + _ERA_BC + r")?", re.I)
_CENTURY_WORDS = ("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth "
                  "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth "
                  "twenty-first").split()
_CENTURY_WORD = re.compile(r"\b(" + "|".join(sorted(_CENTURY_WORDS, key=len, reverse=True)) +
                           r")[\s\-]+century(" + _ERA_BC + r")?", re.I)
_UNIT_AFTER = re.compile(r"\s*(?:mm|cm|m|in|inch|inches|px|pixels|kg|g|%|×|x\s*\d)\b", re.I)
#: the formulas a signature writes beside a name: never a name themselves
_FORMULA = {"f", "fe", "fec", "fecit", "ft", "pinx", "pinxit", "pin", "pt", "p", "sc", "sculp",
            "sculps", "sculpsit", "del", "delin", "delineavit", "inv", "invt", "invenit", "exc",
            "excud", "excudit", "et", "and", "fils", "pere", "jr", "sr", "fecerunt"}
_PARTICLES = {"van", "von", "de", "del", "della", "der", "da", "di", "le", "la", "du", "y", "of",
              "the", "den", "ten", "ter"}


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).casefold()


def _words(s: str) -> list[str]:
    return [w for w in re.split(r"[^\w]+|_|\d", _fold(s)) if w]


def _maker_words(makers: Iterable[str]) -> tuple[set[str], list[list[str]]]:
    words: set[str] = set()
    initials: list[list[str]] = []
    for m in makers:
        ws = _words(m)
        words.update(w for w in ws if len(w) >= 3)
        initials.append([w[0] for w in ws if w not in _PARTICLES])
    return words, initials


def _subsequence(small: list[str], big: list[str]) -> bool:
    it = iter(big)
    return all(c in it for c in small)


def maker_agrees(said: str, makers: Iterable[str]) -> bool:
    """Whether `said` (a quoted signature or a name after an authorship
    phrase) can be one of `makers`. True where it names nobody."""
    words, initials = _maker_words(makers)
    # a name is written with its capital: a lowercase quote ("made this", a
    # gloss of fecit) names nobody
    raw = [r for r in re.findall(r"[^\W\d_]+", said) if r[0].isupper()]
    ws = [w for w in (_fold(r) for r in raw) if w not in _FORMULA]
    long_ = [w for w in ws if len(w) >= 3]
    caps = [r for r in raw if r.isupper() and 2 <= len(r) <= 4 and _fold(r) not in _FORMULA]
    letters = [w for w in ws if len(w) == 1] + [c for r in caps for c in _fold(r)]
    long_ = [w for w in long_ if not any(_fold(r) == w for r in caps)]
    if long_:
        return any(w in words or any(m.startswith(w) or (len(m) >= 4 and w.startswith(m))
                                     for m in words) for w in long_)
    if letters:
        return any(_subsequence(letters, ini) for ini in initials)
    return True


def _spans(text: str) -> list[tuple[int, int, str]]:
    """The quotes of `text`: (start, end, inner text), outer positions."""
    out = []
    for m in _QUOTE.finditer(text):
        inner = next(g for g in m.groups() if g is not None)
        out.append((m.start(), m.end(), inner))
    return out


def sentences(text: str) -> list[tuple[int, int]]:
    """The sentence spans of `text`: a full stop, ! or ? followed by space
    OUTSIDE a quote ("Rembrandt f." is one quote), and every line break."""
    quotes = _spans(text)
    inside = [False] * (len(text) + 1)
    for s, e, _ in quotes:
        for i in range(s, e):
            inside[i] = True
    out: list[tuple[int, int]] = []
    start = 0
    for i, c in enumerate(text):
        end = None
        if c == "\n":
            end = i
        elif c in ".!?" and not inside[i] and _ends_sentence(text, i):
            end = i + 1
        if end is not None:
            if text[start:end].strip():
                out.append((_lstrip(text, start), end))
            start = i + 1
    if text[start:].strip():
        out.append((_lstrip(text, start), len(text)))
    return out


def _lstrip(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t":
        i += 1
    return i


#: words a full stop follows without ending a sentence
_ABBREVIATIONS = {"c", "ca", "st", "mr", "mrs", "dr", "fig", "figs", "vol", "no", "nos", "approx",
                  "cf", "e.g", "i.e", "etc", "inv", "acc", "cat"}


def _ends_sentence(text: str, i: int) -> bool:
    """A full stop at `i` ends a sentence: followed by the end, or by space
    and then a capital, a digit, a quote, a bracket or a bullet — and not
    after a single letter ("f. = fecit") or an abbreviation ("c. 1650")."""
    j = i + 1
    if j < len(text) and not text[j].isspace():
        return False
    while j < len(text) and text[j] in " \t":
        j += 1
    if j < len(text) and text[j] != "\n" and not (text[j].isupper() or text[j].isdigit()
                                                  or text[j] in "\"“‘«(-*•"):
        return False
    if text[i] == ".":
        m = re.search(r"([\w.]+)$", text[:i])
        word = (m.group(1) if m else "").lower()
        if len(word) == 1 or word in _ABBREVIATIONS:
            return False
    return True


def _sentence_of(spans: list[tuple[int, int]], at: int) -> tuple[int, int]:
    for s, e in spans:
        if s <= at < e:
            return s, e
    return at, at


def _cue(text: str, before: str, after: str) -> str | None:
    """The quote's kind: the nearest SPECIFIC cue before it, else the first
    after it, in its sentence; generic words ("reads", "inscription",
    "engraved") name no kind."""
    def last(s: str) -> tuple[int, str] | None:
        best = None
        for kind, rx in (("sign", _SIGN), ("date", _DATE_CUE), ("other", _OTHER_CUE)):
            for m in rx.finditer(s):
                if best is None or m.start() > best[0]:
                    best = (m.start(), kind)
        return best

    def first(s: str) -> tuple[int, str] | None:
        best = None
        for kind, rx in (("sign", _SIGN), ("date", _DATE_CUE), ("other", _OTHER_CUE)):
            m = rx.search(s)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), kind)
        return best
    b = last(before)
    if b is not None:
        return b[1]
    a = first(after)
    return a[1] if a is not None else None


def _ranges(text: str, base: int) -> list[tuple[int, int, str, tuple[int, int]]]:
    """Every year, decade and century said in `text`: (start, end, words, range)."""
    out = []
    for m in _CENTURY.finditer(text):
        c = int(m.group(1))
        r = (-100 * c, -100 * (c - 1)) if m.group(2) else (100 * (c - 1), 100 * c)
        out.append((base + m.start(), base + m.end(), m.group(0), r))
    for m in _CENTURY_WORD.finditer(text):
        c = _CENTURY_WORDS.index(m.group(1).lower()) + 1
        r = (-100 * c, -100 * (c - 1)) if m.group(2) else (100 * (c - 1), 100 * c)
        out.append((base + m.start(), base + m.end(), m.group(0), r))
    taken = [(s - base, e - base) for s, e, _, _ in out]
    for m in _YEAR.finditer(text):
        if any(s <= m.start() < e for s, e in taken):
            continue
        y = int(m.group(1))
        bc = bool(m.group(3))
        if not bc and not (1000 <= y <= 2099) and not m.group(2):
            continue                         # a three-digit number is a year only with its era
        if _UNIT_AFTER.match(text, m.end()):
            continue                         # a measure, not a date
        if m.group(2):
            r = (y, y + 9)
        else:
            r = (y, y)
        if bc:
            r = (-r[1], -r[0])
        out.append((base + m.start(), base + m.end(), m.group(0), r))
    return out


def _date_agrees(r: tuple[int, int], a: Attribution) -> bool:
    if a.begin is None or a.end is None:
        return True
    return r[0] <= a.end and r[1] >= a.begin


def disagreements(text: str, a: Attribution) -> list[Disagreement]:
    """What `text` says about who made the work or when that the record `a`
    contradicts, in text order. [] where it agrees, says nothing, or the
    record states nothing to contradict."""
    out: list[Disagreement] = []
    quotes = _spans(text)
    spans = sentences(text)
    outside = list(text)
    for i, (s, e, inner) in enumerate(quotes):
        for j in range(s, e):
            outside[j] = " "
        ss, se = _sentence_of(spans, s)
        prev_end = max([q[1] for q in quotes[:i] if q[1] <= s] + [ss])
        next_start = min([q[0] for q in quotes[i + 1:] if q[0] >= e] + [se])
        kind = _cue(text, text[prev_end:s], text[e:next_start])
        if kind == "sign" and a.makers and not maker_agrees(inner, a.makers):
            out.append(Disagreement("maker", text[s:e], s, e))
        if kind in ("sign", "date"):
            for rs, re_, said, r in _ranges(inner, s + 1):
                if not _date_agrees(r, a):
                    out.append(Disagreement("date", said, rs, re_))
    plain = "".join(outside)
    if a.makers:
        for m in _AUTHORSHIP.finditer(plain):
            name = m.group(1)
            if not maker_agrees(name, a.makers):
                out.append(Disagreement("maker", text[m.start():m.end()], m.start(), m.end()))
    for rs, re_, said, r in _ranges(plain, 0):
        if not _date_agrees(r, a):
            out.append(Disagreement("date", said, rs, re_))
    if a.objects:
        out += [Disagreement("object", said, s, e) for s, e, said in object_check.objects(text, a.objects)]
    if a.medium:
        out += [Disagreement("material", said, s, e) for s, e, said in object_check.materials(text, a.medium)]
        out += [Disagreement("material", said, s, e) for s, e, said in object_check.techniques(text, a.medium)]
    return sorted(out, key=lambda d: (d.start, d.end))


def cut(text: str, ds: list[Disagreement]) -> tuple[str, list[str]]:
    """`text` without every sentence that holds a disagreement, and those
    sentences, in order. Paragraph breaks are kept as they were."""
    spans = sentences(text)
    drop = []
    for s, e in spans:
        if any(s <= d.start < e for d in ds):
            drop.append((s, e))
    if not drop:
        return text, []
    pieces, removed, at = [], [], 0
    for s, e in drop:
        pieces.append(text[at:s])
        removed.append(text[s:e].strip())
        at = e
        while at < len(text) and text[at] == " ":
            at += 1
    pieces.append(text[at:])
    kept = "".join(pieces)
    kept = re.sub(r"[ \t]+\n", "\n", kept)
    kept = re.sub(r"\n{3,}", "\n\n", kept).strip()
    return kept, removed


# ------------------------------------------------------------ the correction

def record_lines(a: Attribution) -> str:
    """What the record states, as the correction prompt gives it."""
    lines = []
    if a.makers:
        lines.append("Made by: " + "; ".join(a.makers))
    if a.date:
        lines.append(f"Date: {a.date}")
    elif a.begin is not None:
        lines.append(f"Date: {a.begin}" if a.begin == a.end else f"Date: {a.begin} to {a.end}")
    if a.objects:
        lines.append("Object: " + "; ".join(a.objects))
    if a.medium:
        lines.append(f"Medium: {a.medium}")
    return "\n".join(lines)


def disagreement_lines(ds: list[Disagreement]) -> str:
    out = []
    for d in ds:
        if d.kind == "maker":
            out.append(f"- {d.said} names a maker the record does not state.")
        elif d.kind == "object":
            out.append(f"- {d.said} names an object the record does not state.")
        elif d.kind == "material":
            out.append(f"- {d.said} names a material the record does not state.")
        else:
            out.append(f"- {d.said} is a date the record does not state.")
    return "\n".join(out)


def correction_prompt(template: str, a: Attribution, ds: list[Disagreement]) -> str:
    """The method's correction prompt (`step_of.method.check.prompt.text`)
    with the record and the disagreements in its two places."""
    return template.replace("{record}", record_lines(a)).replace("{disagreements}",
                                                                 disagreement_lines(ds))
