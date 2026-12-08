"""FOOTNOTE MATCHING MEASURED against the book's own links (app/plugins/
gutenberg/notes.py; the operator, 2026-12-07). Read only.

An ebookmaker EPUB links each marker to its note: `<a href="…#note1">[1]</a>`
in the text, the target inside the note (`div.footnote`, `table.footnote`,
an id `Footnote_…`). Those links are the TRUTH, by the book itself: marker
k of the book calls note t(k). Parser 12 drops the links, so notes.py
matches by label and order; this tool says how often that match is the
book's.

For each book: the links in reading order (the spine), the record's text
as parser 12 makes it, notes.find on it; the record's marker candidates
aligned to the links by label sequence (difflib, Python's own standard
for it). Then, per marker the book links:
    right    notes.find put at it the note the link names
    wrong    it put another note there
    missed   it put none
and `false`: a note put at a candidate the book links to no note.
The note texts are compared on their first words (normalised).

    python -m tools.measure.gutenberg_notes_truth BOOK.epub [BOOK.epub …] [--json OUT]
"""
from __future__ import annotations

import argparse
import difflib
import json
import posixpath
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path

#: a note's container: these classes, or an id naming a footnote
_NOTE_CLASS = {"footnote", "footnotes", "footnote-group", "fndef", "note"}
_NOTE_ID = re.compile(r"^(footnote|fn|note)(?![-_]?(anchor|ref))[-_]?\w*", re.I)
#: words compared, from a note's start
WORDS = 6


def _key(s: str) -> str:
    """A note's first words, normalised: its label and markup gone."""
    s = re.sub(r"^\s*(\[\s*Footnote\s+\w+\s*:|\[[^\]\s]{1,4}\]|\([^)\s]{1,4}\)|\^\{\w{1,3}\}|\d{1,3}[.)])"
               r"[\s|.]*", "", s.strip(), flags=re.I)
    words = re.findall(r"[^\W_]+", s.casefold())
    return " ".join(words[:WORDS])


class _Links(HTMLParser):
    """One spine document: every element with an id and whether it is inside
    a note, each note's text, and every link with its target and text."""

    def __init__(self, doc: str):
        super().__init__(convert_charrefs=True)
        self.doc = doc
        self.stack: list[tuple[str, bool, int | None]] = []   # (tag, opens a note, note index)
        self.notes: list[list[str]] = []
        self.ids: dict[str, int | None] = {}
        self.links: list[dict] = []
        self._a: dict | None = None

    def _note(self) -> int | None:
        for _, _, n in reversed(self.stack):
            if n is not None:
                return n
        return None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = set((a.get("class") or "").split())
        opens = None
        block = tag in ("div", "aside", "table", "p", "li", "section", "tr")
        in_block_of_notes = any(t == "notes-block" for t, _, _ in self.stack)
        if self._note() is None and block and (
                classes & _NOTE_CLASS or "footnote" in (a.get("epub:type") or "") or in_block_of_notes):
            if classes & {"footnotes", "footnote-group"}:            # a block of notes: each block in it is one
                self.stack.append(("notes-block", False, None))
                self.stack.append((tag, False, None))
                return
            self.notes.append([])
            opens = len(self.notes) - 1
        if tag == "a" and a.get("id") and a.get("href") and _NOTE_ID.match(a["id"]) and self._note() is None:
            # a note's id on its label's anchor: the block around it is the note
            for i in range(len(self.stack) - 1, -1, -1):
                t, _, _ = self.stack[i]
                if t in ("p", "div", "li", "td", "tr", "aside", "section"):
                    self.notes.append([])
                    self.stack[i] = (t, True, len(self.notes) - 1)
                    break
        if tag not in ("br", "img", "hr", "meta", "link", "input"):
            self.stack.append((tag, opens is not None, opens))
        n = self._note()
        if a.get("id"):
            self.ids[a["id"]] = n
        if tag == "a":
            href = a.get("href") or ""
            self._a = {"href": href, "text": [], "in_note": n is not None, "id": a.get("id")}
            if a.get("id") and n is None and _NOTE_ID.match(a["id"]) and not href:
                pass

    def handle_endtag(self, tag):
        if tag == "a" and self._a is not None:
            self._a["text"] = "".join(self._a["text"]).strip()
            self.links.append(self._a)
            self._a = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if i and self.stack[i - 1][0] == "notes-block":
                    i -= 1                  # the block of notes closes with its own element
                del self.stack[i:]
                return

    def handle_data(self, data):
        n = self._note()
        if n is not None:
            self.notes[n].append(data)
        if self._a is not None:
            self._a["text"].append(data)


def truth(epub: Path) -> list[tuple[str, str]]:
    """(label, note key) of every marker the book links to a note, in reading order."""
    from app.plugins.gutenberg import pg_epub
    z = zipfile.ZipFile(epub)
    manifest, spine = pg_epub._manifest_and_spine(z)
    docs = []
    for idref in spine:
        if idref in manifest:
            href, media = manifest[idref]
            if "html" in media or "xml" in media or not media:
                p = _Links(href)
                p.feed(pg_epub._decode(z.read(href)))
                docs.append(p)
    where = {(p.doc, i): (p, n) for p in docs for i, n in p.ids.items()}
    out = []
    for p in docs:
        for a in p.links:
            if a["in_note"] or "#" not in a["href"]:
                continue
            target, frag = a["href"].split("#", 1)
            doc = posixpath.normpath(posixpath.join(posixpath.dirname(p.doc), target)) if target else p.doc
            hit = where.get((doc, frag))
            if hit is None or hit[1] is None:
                continue
            q, n = hit
            label = re.sub(r"[\[\]()^{}\s.]", "", a["text"])
            out.append((label, _key("".join(q.notes[n]))))
    return out


def measure(epub: Path) -> dict:
    from app.plugins.gutenberg import notes, pg_epub
    secs = pg_epub.sections(epub)
    secs = secs[0] if isinstance(secs, tuple) else secs
    pieces = [str(x or "") for h, t in secs for x in (h, t)]       # each section's heading, then its text
    heads = frozenset(range(0, len(pieces), 2))
    found = notes.find(pieces, heads)
    cands = notes.candidates(pieces, heads)              # every marker form, matched or not, in order
    put = {(m.piece, m.start): _key(found.notes[m.note].text) for m in found.markers}
    links = truth(epub)
    sm = difflib.SequenceMatcher(None, [c[2] for c in cands], [x[0] for x in links], autojunk=False)
    right = wrong = 0
    aligned: set[int] = set()
    for blk in sm.get_matching_blocks():
        for j in range(blk.size):
            c, (_, key) = cands[blk.a + j], links[blk.b + j]
            aligned.add(blk.a + j)
            got = put.get((c[0], c[1]))
            if got is None:
                continue
            right += got == key
            wrong += got != key
    false = sum(1 for i, c in enumerate(cands) if i not in aligned and (c[0], c[1]) in put)
    return {"book": epub.stem, "links": len(links), "right": right, "wrong": wrong,
            "missed": len(links) - right - wrong, "false": false, **found.counts()}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("epubs", nargs="+", type=Path)
    p.add_argument("--json", type=Path)
    a = p.parse_args(argv)
    rows = [measure(e) for e in a.epubs]
    tot = {k: sum(r[k] for r in rows) for k in ("links", "right", "wrong", "missed", "false")}
    print("| book | links | right | wrong | missed | false |\n|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['book']} | {r['links']} | {r['right']} | {r['wrong']} | {r['missed']} | {r['false']} |")
    print(f"| all {len(rows)} | {tot['links']} | {tot['right']} | {tot['wrong']} | {tot['missed']} | {tot['false']} |")
    if a.json:
        a.json.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
