"""gutenberg-data's BOOK SELECTION: which gutenberg records the annotations
collection makes claims about (docs/notes/wiki-gutenberg-amendments.md,
"Which books", operator 2026-11-08: "keep only non fiction books, and
memories"; "What a summary is", 2026-11-30: English and Chinese first,
modern English, an older stage excluded).

A SELECTION, NOT A PRUNING (invariant 11): every gutenberg record stays as
it is; gutenberg-data makes no claim about a book left out. The rule is the
record's OWN subjects and class — its LCSH headings and its LoCC, both kept
in `extra.subjects_by_scheme` — and its language code. No model decides,
and nothing outside the record is read (CLAUDE.md, the fundamental rule).

The rule, as the note writes it:
- OUT: a subject ending in "Fiction" or naming fiction as the genre (LCSH's
  "… stories" headings: "Sea stories", "Short stories"), LoCC
  PZ, or a "Poetry" or "Drama" subject;
- IN, whatever else: "Biography", "Autobiography", "Memoirs", "Diaries",
  "Correspondence", "Personal narratives", or LoCC CT; a book matching both
  an OUT and an IN subject is IN (a memoir in verse);
- writing ABOUT literature is non-fiction: a subject whose last part is
  "History and criticism", "Technique", "Study and teaching", "Bibliography"
  or "Theory" never counts as OUT; "X poetry -- Translations into Y" is
  poetry, and stays OUT;
- the first wave's languages (`WAVE`): a record coded with a historical
  stage (app/ask/historical.py `STAGE_CODES`: `enm`, `ang`, …) is an older
  stage, out.

`RULE_VERSION` names this rule in the annotations Codex's `method`: a change
of the rule is a new version, never a silent one (invariant 3's spirit).
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

#: this rule's version, in the method the Codex records
RULE_VERSION = 1
#: the first wave's languages (2026-11-30: "English and Chinese books first")
WAVE = ("en", "zh")
#: the headings that make a book IN whatever else it carries
IN_HEADINGS = ("biography", "autobiography", "memoirs", "diaries", "correspondence", "personal narratives")
#: a heading's last part that makes it a study of a genre, never the genre
ABOUT_LAST = ("history and criticism", "technique", "study and teaching", "bibliography", "theory")
#: genre words: a heading part naming one of these is that genre; LCSH
#: names fiction's genres "… stories" too ("Sea stories", "Short stories")
FICTION, POETRY, DRAMA = "fiction", "poetry", "drama"
FICTION_WORDS = (FICTION, "stories")
#: Library of Congress Classification as PG writes it ("PZ", "CT", "E300")
_LCC = re.compile(r"^([A-Z]{1,3})(?:\d+(?:\.\d+)?)?$")


@dataclass(frozen=True)
class Verdict:
    """Whether gutenberg-data reads this book, and the rule that decided."""
    selected: bool
    why: str


def _parts(heading: str) -> list[str]:
    return [p.strip().rstrip(".").casefold() for p in str(heading).split("--") if p.strip()]


def _names(part: str, genre: str) -> bool:
    """`part` names `genre`: the word itself, or a phrase ending in it
    ("Science fiction", "English poetry", "American drama"), also in
    LCSH's inverted form ("Short stories, American", "Poetry, Modern")."""
    return any(c == genre or c.endswith(" " + genre) for c in {part, part.split(",")[0].strip()})


def _schemes(record: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(LCSH headings, LCC classes) as the record states them; a record with
    no schemes recorded has its `subjects` sorted by the class's shape."""
    by = (record.get("extra") or {}).get("subjects_by_scheme") or {}
    if by:
        return [str(s) for s in by.get("LCSH") or []], [str(c) for c in by.get("LCC") or []]
    subjects = [str(s) for s in record.get("subjects") or []]
    return [s for s in subjects if not _LCC.match(s.strip())], [s for s in subjects if _LCC.match(s.strip())]


def _class_letters(classes: Iterable[str]) -> set[str]:
    return {m.group(1) for c in classes if (m := _LCC.match(c.strip()))}


def _out_heading(heading: str) -> str | None:
    """The genre an LCSH heading makes its book, or None."""
    parts = _parts(heading)
    if not parts or parts[-1] in ABOUT_LAST:
        return None
    if any(_names(p, w) for p in parts for w in FICTION_WORDS):
        return FICTION
    for genre in (POETRY, DRAMA):
        if any(_names(p, genre) for p in parts):
            return genre
    return None


def _in_heading(heading: str) -> bool:
    return any(p in IN_HEADINGS or p.startswith(IN_HEADINGS) for p in _parts(heading))


def select(record: dict[str, Any], wave: Iterable[str] = WAVE) -> Verdict:
    """THE RULE, on one gutenberg record (09 §9.5's line, as a dict). `wave`:
    the languages read (the first wave by default; the pilot of 2026-11-30
    names its own)."""
    from .historical import STAGE_CODES
    lang = str(record.get("lang") or record.get("language") or "").casefold()
    if lang in STAGE_CODES:
        return Verdict(False, f"an older stage ({STAGE_CODES[lang][1]})")
    wave = tuple(wave)
    if lang not in wave:
        return Verdict(False, f"language {lang or 'unstated'} is not in the wave read ({', '.join(wave)})")
    headings, classes = _schemes(record)
    letters = _class_letters(classes)
    if "CT" in letters:
        return Verdict(True, "LoCC CT (biography)")
    found_in = next((h for h in headings if _in_heading(h)), None)
    if found_in is not None:
        return Verdict(True, f"subject {found_in!r}")
    if "PZ" in letters:
        return Verdict(False, "LoCC PZ (fiction)")
    for h in headings:
        genre = _out_heading(h)
        if genre is not None:
            return Verdict(False, f"subject {h!r} ({genre})")
    return Verdict(True, "non-fiction (no fiction, poetry or drama subject)")
