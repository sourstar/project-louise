"""THE BOOK'S OWN MARKS: the parser's walk keeps each paragraph's classes
(pg_epub.sections_marked), read at read time beside the record (the
operator, 2026-12-07: "then B + A"; docs/notes/gutenberg-structure.md). The
text must stay parser 12's byte for byte (measured: 159 books, 0 differ)."""
from __future__ import annotations

import re
from pathlib import Path

from app.plugins.gutenberg import pg_epub, structure
from tests.test_plugins_gutenberg_epub import build, page

BOOK = (
    '<div class="titlepage"><p class="center">MAROCCO</p><p>DI EDMONDO DE AMICIS</p></div>'
    '<div class="verso"><p>PROPRIETÀ LETTERARIA</p></div>'
    "<h2>INDICE</h2>"
    '<table class="indice"><tr><td>Tangeri</td><td class="pag">1</td></tr>'
    '<tr><td>Fez</td><td class="pag">201</td></tr></table>'
    '<div class="chapter"><h2>TANGERI</h2><p>Il viaggiatore<a class="tag" href="#note1">[1]</a> giunge.</p>'
    "<p><i>Un altro</i> paragrafo.</p></div>"
    '<div class="footnotes"><h2>NOTE:</h2><div class="footnote"><p>1. Una nota.</p></div></div>'
    '<div class="tnote"><p class="tntitle">Nota del Trascrittore</p><p>Corretti refusi.</p></div>')


def _runs(r):
    return [(tuple(t), n) for t, n in r]


def test_every_paragraph_keeps_the_marks_it_was_written_under(tmp_path: Path):
    p = build(tmp_path / "b.epub", [("a.xhtml", page(BOOK))])
    secs, unplaced, marks = pg_epub.sections_marked(p)
    assert [h for h, _ in secs] == ["Front matter", "INDICE", "TANGERI", "NOTE:"]
    assert _runs(marks[0]) == [(("div.titlepage", "p.center"), 1), (("div.titlepage",), 1), (("div.verso",), 1)]
    assert _runs(marks[1]) == [(("table.indice",), 2)]
    assert _runs(marks[2]) == [(("div.chapter",), 2)]
    assert _runs(marks[3]) == [(("div.footnote", "div.footnotes"), 1), (("div.tnote", "p.tntitle"), 1),
                               (("div.tnote",), 1)]
    for (h, t), r in zip(secs, marks):
        assert sum(n for _, n in r) == len(structure.paragraphs(t))


def test_the_text_is_what_it_was_with_no_mark_left_in_it(tmp_path: Path):
    p = build(tmp_path / "b.epub", [("a.xhtml", page(BOOK))])
    secs, _, _ = pg_epub.sections_marked(p)
    assert pg_epub.sections(p) == (secs, [])
    assert secs[2] == ("TANGERI", "Il viaggiatore[1] giunge.\n\n_Un altro_ paragrafo.")
    whole = pg_epub.read_clean(p) + "".join(h + t for h, t in secs)
    assert not re.search(r"[\x00-\x08\x0e-\x1f]", whole), "no sentinel survives"


def test_a_mark_inside_italics_leaves_the_italics_as_they_were(tmp_path: Path):
    """A block break inside an italic run closes and reopens the run; the
    paragraph of marks sits between, and the text reads as before."""
    p = build(tmp_path / "b.epub", [("a.xhtml", page(
        '<h2>I</h2><i><p class="a">uno</p><div class="b"><p>due</p></div></i>'))])
    secs, _, marks = pg_epub.sections_marked(p)
    assert secs == [("I", "_uno_\n\n_due_")]
    assert _runs(marks[0]) == [(("p.a",), 1), (("div.b",), 1)]


def test_a_book_without_heading_markup_has_no_marks(tmp_path: Path):
    p = build(tmp_path / "b.epub", [("a.xhtml", page('<div class="x"><p>Solo testo.</p></div>'))])
    assert pg_epub.sections_marked(p)[2] is None
