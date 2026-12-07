"""Agreement of a description with the Met's record — the correction applied
to a describer's text before it is scored (operator, 2026-12-07: "fix the
description removing or fixing the statements conflicting with the metadata
from the met, always (i.e. artist name, just mention signed with the artist
name if a wrong name is mentioned to avoid full name vs initials mismatch)").

A pure function of (text, the object's API JSON, the Met's names): nothing
outside the Met's own corpus is read (CLAUDE.md, the fundamental rule). Four
checks, each against a field the record states, each leaving the text alone
where the record is silent:

  * NAMES. A name of a Met artist that is not one of this object's
    constituents — a full name anywhere, a surname inside a quotation or a
    sentence about a signature or inscription — replaces its SENTENCE with
    "It is signed with the artist's name." The object's own artist is never
    touched, in whatever form (initials, surname alone).
  * DATES. A year outside the record's `objectBeginDate`..`objectEndDate`
    by more than `YEAR_SLACK` removes its sentence.
  * MATERIALS. A material said of the WORK ITSELF ("carved from marble", "a
    bronze statue", "oil on canvas") whose class the record's `medium` does
    not name, where the medium names one, removes its sentence. A material
    said of something depicted (a painted pewter jug) is not about the work
    and is not checked.
  * OBJECT TYPE. "This painting" of a record classified a sculpture, and so
    on, becomes "This work".

The unit of a correction is the sentence: what a reader sees is whole
sentences the model wrote, or the one fixed sentence above. Every change is
listed (`Change`), so a scorer can tell what the correction did.

The standard alternative, not adopted (CLAUDE.md, do not reinvent the wheel):
the material classes below are a hand-made subset of the Getty AAT
"Materials" hierarchy; adopting AAT would mean mapping the Met's free-text
`medium` to AAT ids, which pays once the check is extended past these
classes. Named-entity recognition (a model) would find names outside
quotations; this check deliberately uses no model, so it is deterministic.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

#: the sentence that takes the place of one naming the wrong artist
SIGNED = "It is signed with the artist's name."
#: a year further than this from the record's dates is a contradiction
YEAR_SLACK = 5

#: material words -> class; a hand-made subset of the AAT Materials hierarchy
MATERIALS: dict[str, str] = {
    **{w: "stone" for w in ("marble", "granite", "limestone", "sandstone", "basalt",
                            "alabaster", "diorite", "granodiorite", "quartzite",
                            "schist", "steatite", "soapstone", "jade", "porphyry",
                            "travertine", "serpentine", "stone")},
    **{w: "bronze" for w in ("bronze",)},
    **{w: "copper" for w in ("copper", "brass")},
    **{w: "iron" for w in ("iron", "steel")},
    **{w: "silver" for w in ("silver",)},
    **{w: "gold" for w in ("gold", "gilt", "gilded", "gilding")},
    **{w: "lead" for w in ("pewter", "lead", "tin")},
    **{w: "wood" for w in ("wood", "wooden", "oak", "walnut", "pine", "poplar", "lime",
                           "limewood", "boxwood", "ebony", "mahogany", "cedar", "panel")},
    **{w: "ceramic" for w in ("ceramic", "porcelain", "terracotta", "terra-cotta",
                              "earthenware", "stoneware", "faience", "clay")},
    **{w: "canvas" for w in ("canvas", "linen")},
    **{w: "paper" for w in ("paper", "parchment", "vellum")},
    **{w: "glass" for w in ("glass",)},
    **{w: "ivory" for w in ("ivory", "bone")},
    **{w: "plaster" for w in ("plaster", "stucco", "gypsum")},
    **{w: "wax" for w in ("wax",)},
}
#: classes that may stand in for one another in the record's wording
_COMPATIBLE = {"bronze": {"copper"}, "copper": {"bronze"}, "lead": {"silver"},
               "ceramic": {"stone"}, "stone": {"ceramic"}}

#: the work's type, as a description names it -> its class
TYPES = {"painting": "painting", "sculpture": "sculpture", "statue": "sculpture",
         "statuette": "sculpture", "figurine": "sculpture",
         "drawing": "drawing"}
#: the record's classification -> the same classes
def _type_of_record(obj: dict) -> str | None:
    c = (obj.get("classification") or "").lower()
    if c.startswith("painting"):
        return "painting"
    if "sculpture" in c:
        return "sculpture"
    if c.startswith("drawing"):
        return "drawing"
    return None


_MAT = "|".join(sorted((re.escape(w) for w in MATERIALS), key=len, reverse=True))
_NOUN = r"(?:sculpture|statue|statuette|figure|figurine|bust|relief|head|vessel|object|piece|work|panel|plaque|bowl|vase|jar|box|mask|armou?r)"
#: a material said of the work itself
_WORK_MATERIAL = re.compile(
    rf"\b(?:made (?:of|from|in)|carved (?:from|in|out of|of)|cast in|crafted (?:from|of|in)|"
    rf"executed (?:in|on)|rendered in|fashioned (?:from|of)|sculpted (?:from|in)|"
    rf"modell?ed in)\s+(?:(?:a|an|the)\s+)?"
    rf"(?:\w+[ -])?({_MAT})\b"
    rf"|\b({_MAT})(?:[ -]\w+)?\s+{_NOUN}\b",
    re.IGNORECASE)
#: a support said of a flat work ("oil on canvas", "the panel"); on a flat
#: work every other material is something depicted, and is not checked
_FLAT_MATERIAL = re.compile(
    rf"\b(?:oil|tempera|watercolou?r|ink|gouache|acrylic|pastel|painted|executed|drawn|done)"
    rf"\s+(?:(?:on|in|upon)\s+)?(?:(?:a|an|the)\s+)?(?:\w+[ -])?({_MAT})\b"
    rf"|\b(?:the|this)\s+(canvas|panel|paper)\b",
    re.IGNORECASE)
_FLAT = ("painting", "drawing", "print", "photograph", "miniature")
#: only "this <type>": "the bust" may be a bust the painting depicts
_TYPE = re.compile(r"\b(This|this)\s+(painting|sculpture|statue|statuette|figurine|drawing)\b")
_YEAR = re.compile(r"(?<![\d.,/])(1[0-9]{3}|20[0-2][0-9])(?![\d.,/]\d)")
_SIGNATURE = re.compile(r"\b(sign(?:ed|ature)|inscri(?:bed|ption)|reads?|written|lettered|monogram)\b",
                        re.IGNORECASE)
_QUOTED = re.compile(r"[\"“”‘’']([^\"“”]{1,200}?)[\"“”’']")
_WORD = re.compile(r"[A-ZÀ-Þ][\w'’-]+")


@dataclass(frozen=True)
class Change:
    rule: str                  # names | dates | materials | type
    before: str                # the sentence as the model wrote it
    after: str                 # what replaced it ("" = removed)
    reason: str                # the record's value it contradicts


@dataclass(frozen=True)
class Corrected:
    text: str
    changes: tuple[Change, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Names:
    """The Met's artists: full names, and surnames of three letters or more."""
    full: frozenset[str]
    surnames: frozenset[str]

    @classmethod
    def of(cls, names: Iterable[str]) -> "Names":
        full, sur = set(), set()
        for n in names:
            n = _fold(n.strip())
            if not n:
                continue
            toks = [t for t in re.split(r"[\s,]+", n) if t]
            if len(toks) >= 2:
                full.add(" ".join(toks))
            last = _surname(n)
            if last and len(last) >= 3 and last[0].isupper():
                sur.add(last)
        return cls(frozenset(full), frozenset(sur))


def _fold(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _surname(name: str) -> str:
    """The family name: before a comma where the name is inverted, else the
    last word."""
    if "," in name:
        return name.split(",")[0].strip().split()[-1] if name.split(",")[0].strip() else ""
    toks = name.split()
    return toks[-1] if toks else ""


def own_name_tokens(obj: dict) -> set[str]:
    """Every word of this object's constituents' names: the record's artist,
    in whatever form the text gives it, is never a wrong name."""
    names = [obj.get("artistDisplayName") or "", obj.get("artistAlphaSort") or ""]
    names += [c.get("name") or "" for c in obj.get("constituents") or [] if isinstance(c, dict)]
    out: set[str] = set()
    for n in names:
        out.update(t.strip(".,") for t in re.split(r"[\s,]+", _fold(n)) if len(t.strip(".,")) >= 2)
    return out


# --- sentences ---------------------------------------------------------------

_ABBR = {"c", "ca", "st", "mr", "mrs", "dr", "no", "fig", "vol", "e.g", "i.e", "cf"}


def sentences(text: str) -> list[tuple[int, int]]:
    """The spans of the text's sentences. A boundary is a newline, or . ! ?
    followed by white space — not inside a quotation, not after an initial
    ("A. Rodin") or a short abbreviation ("c. 1650")."""
    spans, start, i, quote = [], 0, 0, False
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "“":
            quote = True
        elif ch in "”":
            quote = False
        elif ch == '"':
            quote = not quote
        if ch == "\n":
            if text[start:i].strip():
                spans.append((start, i))
            start, quote = i + 1, False
        closing = ch in "”\"" and not quote and i > 0 and text[i - 1] in ".!?"
        if closing and (i + 1 == n or text[i + 1].isspace()):
            spans.append((start, i + 1))
            start = i + 1
        elif ch in ".!?" and not quote and (i + 1 == n or text[i + 1].isspace()):
            word = re.search(r"([\w.]+)$", text[start:i])
            w = word.group(1).lower() if word else ""
            if not (len(w) == 1 and w.isalpha()) and w not in _ABBR:
                spans.append((start, i + 1))
                start = i + 1
        i += 1
    if text[start:].strip():
        spans.append((start, n))
    # trim the leading white space of each span
    out = []
    for a, b in spans:
        while a < b and text[a].isspace():
            a += 1
        out.append((a, b))
    return out


# --- the checks ----------------------------------------------------------------

def _wrong_name(sentence: str, names: Names, own: set[str]) -> str | None:
    s = _fold(sentence)
    for full in names.full:
        if full in s and not any(t in own for t in full.split() if len(t) >= 3):
            return full
    zones = [m.group(1) for m in _QUOTED.finditer(s)]
    if _SIGNATURE.search(s):
        zones.append(s)
    for z in zones:
        for w in _WORD.findall(z):
            w = w.strip(".,;:’'")
            if w in names.surnames and w not in own:
                return w
    return None


def _wrong_year(sentence: str, obj: dict) -> str | None:
    b, e = obj.get("objectBeginDate"), obj.get("objectEndDate")
    if not isinstance(b, int) or not isinstance(e, int) or (b == 0 and e == 0):
        return None
    lo, hi = min(b, e) - YEAR_SLACK, max(b, e) + YEAR_SLACK
    for m in _YEAR.finditer(sentence):
        y = int(m.group(1))
        if not lo <= y <= hi:
            return m.group(1)
    return None


def medium_classes(obj: dict) -> set[str]:
    words = re.findall(r"[a-z-]+", (obj.get("medium") or "").lower())
    return {MATERIALS[w] for w in words if w in MATERIALS}


def is_flat(obj: dict) -> bool:
    return (obj.get("classification") or "").lower().startswith(_FLAT)


def _wrong_material(sentence: str, held: set[str], flat: bool) -> str | None:
    if not held:
        return None
    for m in (_FLAT_MATERIAL if flat else _WORK_MATERIAL).finditer(sentence):
        word = (m.group(1) or m.group(2)).lower()
        cls = MATERIALS[word]
        if cls not in held and not (_COMPATIBLE.get(cls, set()) & held):
            return word
    return None


def correct(text: str, obj: dict, names: Names) -> Corrected:
    """The text with every sentence that contradicts the record removed or
    fixed, and the list of what changed. Pure."""
    own = own_name_tokens(obj)
    held = medium_classes(obj)
    kind = _type_of_record(obj)
    flat = is_flat(obj)
    out: list[str] = []
    changes: list[Change] = []
    last = 0
    signed = False
    for a, b in sentences(text):
        out.append(text[last:a])
        s = text[a:b]
        last = b
        name = _wrong_name(s, names, own)
        if name:
            after = "" if signed else SIGNED
            signed = True
            changes.append(Change("names", s, after,
                                  f"{name!r} is not the record's artist ({obj.get('artistDisplayName') or 'none stated'})"))
            out.append(after)
            continue
        year = _wrong_year(s, obj)
        if year:
            changes.append(Change("dates", s, "",
                                  f"{year} is outside the record's {obj.get('objectBeginDate')}–{obj.get('objectEndDate')}"))
            continue
        mat = _wrong_material(s, held, flat)
        if mat:
            changes.append(Change("materials", s, "", f"{mat!r} is not in the record's medium ({obj.get('medium')})"))
            continue
        if kind:
            def fix(m: re.Match) -> str:
                return f"{m.group(1)} work" if TYPES[m.group(2).lower()] != kind else m.group(0)
            t = _TYPE.sub(fix, s)
            if t != s:
                changes.append(Change("type", s, t, f"the record classifies it {obj.get('classification')}"))
                s = t
        out.append(s)
    out.append(text[last:])
    fixed = re.sub(r"[ \t]+\n", "\n", "".join(out))
    fixed = re.sub(r"\n{3,}", "\n\n", re.sub(r"(?<=\S) {2,}", " ", fixed)).strip()
    return Corrected(fixed, tuple(changes))
