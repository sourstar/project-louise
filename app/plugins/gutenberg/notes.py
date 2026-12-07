"""A BOOK'S FOOTNOTES AT THEIR MARKERS, at read time (the operator,
2026-12-07: "A. but insert the note were the link is and not at the end of
the sentence. Edit the reader's page to do the same at read time";
docs/notes/gutenberg-structure.md, "Footnotes").

The parser (12) keeps a footnote's two halves apart, as the book printed
them: the MARKER in the line — `[1]`, or `^{1}` where the EPUB set it in a
`<sup>` — and the NOTE as a paragraph of its own, after its paragraph, at
the chapter's end or in a notes section of its own, opening with its label:
`[1] …`, `^{1} …`, or the plain-text edition's `[Footnote 1: …]`. This
module finds both in a document's texts (its sections' bodies, or its
chunks in order), matches each marker to its note, and gives the text with
each note AT ITS MARKER, as `[Footnote 1: …]`, and the note's own paragraph
taken away, so it is read once, where it is called.

THE FORM IS GUTENBERG'S OWN, not ours (CLAUDE.md, "do not reinvent the
wheel"): `[Footnote 1: …]` is how Project Gutenberg's plain-text editions
write a note where it is called. A reader that knows it, knows this.

A VIEW, NOT A CHANGE (CLAUDE.md, "a rendering for display is a view"):
nothing is written back. The records, the chunks, their ids and hashes and
the vectors are untouched; no chunker or cleaning version moves (invariant
3). The same texts give the same result: rules over the text alone, no
model.

THE MATCH. Numbering restarts in most books (each chapter's notes from 1),
so a label alone names no note. A note follows its marker, so each marker,
in document order, takes the FIRST note with its label that comes after
it and is not taken yet. A note no marker takes stays where it is; a
marker with no note stays as it is. A marker inside a note is a note's
own and is left alone.

Known weak, to be counted in the census (tools/measure/
gutenberg_structure_census.py): a bracketed number in the prose that is
no marker (a citation "[3]", an exponent "m^{2}") takes the next note
with its label, if one follows; a note of several paragraphs moves its
first only.

STANDARD NOT ADOPTED, written down: the anchors' targets
(`href="#Footnote_1_1"`) would match a marker to its note exactly, as
EPUB 3's `epub:type="noteref"` / `"footnote"` and TEI's `<note
place="foot">` do. Parser 12 drops the href, so keeping it is a parser
change (13), a records rebuild: for when the census shows the label match
fails often.
"""
from __future__ import annotations

import re
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

#: the rules' version: any change to a rule bumps it
VERSION = 2

#: a note's label: a number, one letter, asterisks, or a printer's mark
_LABEL = r"(\d{1,3}|[A-Za-z]|\*{1,3}|[†‡§¶])"
#: a note paragraph's head: the plain-text edition's form (its words in Gutenberg's languages) …
_HEAD_WORD = re.compile(r"\[(?:Footnote|Note|Nota|Notes?|Anmerkung|Fu(?:ß|ss)note|Nota\s+del\s+\w+)\s+"
                        + _LABEL + r"\s*[:.]\s*", re.I)
#: … or the label alone, bracketed, superscript, in parentheses or a number with a stop ("1. ", "1) "),
#: before the note's words — on the paragraph, or, where a table set the label in a cell of its
#: own ("[1] |"), on the next one
_HEAD_LABEL = re.compile(r"(?:\[" + _LABEL + r"\]|\^\{" + _LABEL + r"\}|\(" + _LABEL + r"\)|(\d{1,3})[.)](?=\s))"
                         r"[\s.:)|]*")
#: a marker in the line
_MARKER = re.compile(r"\[" + _LABEL + r"\]|\^\{" + _LABEL + r"\}|\(" + _LABEL + r"\)")
#: a note of the bracketed form closes within this many paragraphs of its head
_MAX_PARAS = 20


@dataclass(frozen=True)
class Note:
    """A note paragraph: `piece` and the span of the whole paragraph(s) in
    it, its label, and its words without the label."""
    piece: int
    start: int
    end: int
    label: str
    text: str


@dataclass(frozen=True)
class Marker:
    """A marker matched to its note (`note`, an index into `Found.notes`)."""
    piece: int
    start: int
    end: int
    label: str
    note: int


@dataclass(frozen=True)
class Found:
    notes: tuple[Note, ...]
    markers: tuple[Marker, ...]
    #: markers no note was found for, left as they are
    unmatched_markers: int

    @property
    def taken(self) -> frozenset[int]:
        return frozenset(m.note for m in self.markers)

    def taken_from(self, pieces: frozenset[int] | set[int]) -> frozenset[int]:
        """The notes markers in these pieces took: where a piece is not shown
        (a heading the extraction does not read), its notes stay in place."""
        return frozenset(m.note for m in self.markers if m.piece in pieces)

    def counts(self) -> dict[str, int]:
        return {"notes": len(self.notes), "inlined": len(self.markers),
                "notes_left": len(self.notes) - len(self.taken), "markers_left": self.unmatched_markers}


def _paragraphs(text: str) -> list[tuple[int, int]]:
    """(start, end) of each non-blank paragraph, blank-line separated as the
    book chunker splits them; the span excludes the paragraph's outer blanks."""
    out = []
    at = 0
    for sep in [*re.finditer(r"\n[ \t\r\f\v]*\n\s*", text), None]:
        a, b = at, (sep.start() if sep else len(text))
        seg = text[a:b]
        if seg.strip():
            out.append((a + len(seg) - len(seg.lstrip()), b - (len(seg) - len(seg.rstrip()))))
        if sep:
            at = sep.end()
    return out


def _close(text: str, i: int) -> int | None:
    """The index just past the bracket closing the one at `i`, or None."""
    depth = 0
    for j in range(i, len(text)):
        c = text[j]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return j + 1
    return None


def _flat(s: str) -> str:
    """A note's words on one line: inlined, it must not cut its paragraph."""
    return re.sub(r"\s+", " ", s).strip()


def _notes_of(piece: int, text: str) -> list[Note]:
    paras = _paragraphs(text)
    out: list[Note] = []
    k = 0
    while k < len(paras):
        a, b = paras[k]
        m = _HEAD_WORD.match(text, a)
        if m:
            end = _close(text, a)
            last = next((j for j in range(k, min(len(paras), k + _MAX_PARAS)) if end is not None
                         and paras[j][0] < end <= paras[j][1]), None)
            if last is not None and not text[end:paras[last][1]].strip():
                label = m.group(1)
                out.append(Note(piece, a, paras[last][1], label, _flat(text[m.end():end - 1])))
                k = last + 1
                continue
        m = _HEAD_LABEL.match(text, a)
        if m:
            label = next(g for g in m.groups() if g)
            words = _flat(text[m.end():b])
            if words:
                out.append(Note(piece, a, b, label, words))
            elif k + 1 < len(paras) and not m.group(4):          # the label's own cell, the words next
                out.append(Note(piece, a, paras[k + 1][1], label, _flat(text[paras[k + 1][0]:paras[k + 1][1]])))
                k += 1
        k += 1
    return out


def _markers_of(piece: int, text: str, notes: list[Note]) -> list[tuple[int, int, int, str]]:
    """(piece, start, end, label) of every marker outside a note, never an
    exponent (a `^{…}` right after a digit)."""
    inside = [(n.start, n.end) for n in notes]
    out = []
    for m in _MARKER.finditer(text):
        a = m.start()
        if any(s <= a < e for s, e in inside):
            continue
        if text.startswith("^", a) and a and text[a - 1].isdigit():
            continue
        out.append((piece, a, m.end(), next(g for g in m.groups() if g)))
    return out


def candidates(pieces: Sequence[str], heads: frozenset[int] = frozenset()) -> list[tuple[int, int, str]]:
    """(piece, start, label) of every marker, matched or not, in order."""
    out = []
    for p, text in enumerate(pieces):
        ns = [] if p in heads else _notes_of(p, str(text or ""))
        out += [(m[0], m[1], m[3]) for m in _markers_of(p, str(text or ""), ns)]
    return out


def find(pieces: Sequence[str], heads: frozenset[int] = frozenset()) -> Found:
    """Every note and every marker of a document's texts, in order, each
    marker matched to the first untaken note with its label after it.
    `heads`: the pieces that are HEADINGS (a chapter's title calls a note as
    often as its text: "GOETHE E DIDEROT[15]"); they hold markers, never a note."""
    notes: list[Note] = []
    marks: list[tuple[int, int, int, str]] = []
    for p, text in enumerate(pieces):
        ns = [] if p in heads else _notes_of(p, str(text or ""))
        notes += ns
        marks += _markers_of(p, str(text or ""), ns)
    by_label: dict[str, deque[int]] = {}
    for i, n in enumerate(notes):
        by_label.setdefault(n.label, deque()).append(i)
    matched: list[Marker] = []
    left = 0
    for piece, a, b, label in marks:
        q = by_label.get(label)
        # a note before this marker is before every later one: none can take it
        while q and (notes[q[0]].piece, notes[q[0]].start) < (piece, a):
            q.popleft()
        if q:
            matched.append(Marker(piece, a, b, label, q.popleft()))
        else:
            left += 1
    return Found(tuple(notes), tuple(matched), left)


def segments(found: Found, piece: int, text: str, keep: frozenset[int] = frozenset()) -> list[dict]:
    """The piece as the reader shows it: `{"text": …}` runs and `{"note":
    label, "text": words}` at each marker; the taken notes' paragraphs gone
    (with the blank line before or after each), but those in `keep`."""
    taken = found.taken - keep
    edits: list[tuple[int, int, dict | None]] = []
    for m in found.markers:
        if m.piece == piece:
            edits.append((m.start, m.end, {"note": m.label, "text": found.notes[m.note].text}))
    for i, n in enumerate(found.notes):
        if n.piece == piece and i in taken:
            a, b = n.start, n.end
            if text[b:b + 2] == "\n\n":
                b += 2
            elif a >= 2 and text[a - 2:a] == "\n\n":
                a -= 2
            edits.append((a, b, None))
    edits.sort(key=lambda e: e[0])
    out: list[dict] = []
    at = 0
    for a, b, part in edits:
        if a < at:
            if part is not None:        # never two edits over one span
                continue
            a = at                      # two taken notes running on: their blank line went with the first
            if a >= b:
                continue
        if a > at:
            out.append({"text": text[at:a]})
        if part is not None:
            out.append(part)
        at = b
    if at < len(text):
        out.append({"text": text[at:]})
    return out


def rendered(part: dict) -> str:
    """One segment as text: a note in Gutenberg's own plain-text form."""
    return f"[Footnote {part['note']}: {part['text']}]" if "note" in part else part["text"]


def inline(pieces: Sequence[str], found: Found | None = None, heads: frozenset[int] = frozenset(),
           unread: frozenset[int] = frozenset()) -> list[str]:
    """The pieces with each note at its marker (module docstring). `unread`:
    pieces nobody reads (the extraction reads no heading): a note their
    markers took stays where the book put it, so it is read somewhere."""
    found = found if found is not None else find(pieces, heads)
    keep = found.taken_from(unread)
    out = []
    for p, t in enumerate(pieces):
        text = str(t or "")
        parts = segments(found, p, text, keep)
        out.append(text if parts == [{"text": text}] else "".join(rendered(x) for x in parts).strip())
    return out
