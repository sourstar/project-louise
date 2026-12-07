"""A book's footnotes at their markers, at read time (app/plugins/gutenberg/
notes.py; the operator, 2026-12-07: "insert the note were the link is and
not at the end of the sentence. Edit the reader's page to do the same at
read time")."""
from __future__ import annotations

from app.plugins.gutenberg import notes as n

CH1 = ("Il duca entrò in Milano[1] nel 1524, e la città^{2} cadde.\n\n"
       "[1] Francesco II Sforza.\n\n^{2} Milano, allora sotto gli Spagnoli.")
CH2 = "Secondo capitolo[1], la superficie di 10 m^{2}.\n\nAltro testo [3] senza nota."
NOTES = "[Footnote 1: Nota del\n\ncapitolo [sic] secondo.]"


def test_a_note_goes_where_its_marker_is_not_after_the_sentence():
    got = n.inline([CH1])
    assert got == ["Il duca entrò in Milano[Footnote 1: Francesco II Sforza.] nel 1524, e la città"
                   "[Footnote 2: Milano, allora sotto gli Spagnoli.] cadde."]


def test_numbering_that_restarts_takes_the_next_note_and_a_notes_section_at_the_end():
    pieces = [CH1, CH2, NOTES]
    f = n.find(pieces)
    got = n.inline(pieces, f)
    assert got[1].startswith("Secondo capitolo[Footnote 1: Nota del capitolo [sic] secondo.],")
    assert got[2] == "", "the notes section, all taken, reads as nothing"
    assert "10 m^{2}" in got[1] and "[3]" in got[1], "an exponent and a marker with no note stay"
    assert f.counts() == {"notes": 3, "inlined": 3, "notes_left": 0, "markers_left": 2}


def test_a_note_before_its_marker_or_with_no_marker_stays_and_nothing_changes_without_notes():
    lone = "[1] Una nota senza richiamo.\n\nTesto che cita [1] dopo."
    assert n.inline([lone]) == [lone]
    plain = "  Nessuna nota qui.\n\nNemmeno qui.  "
    assert n.inline([plain]) == [plain], "a piece with no note is returned byte for byte"


def test_an_exponent_is_no_marker_and_a_marker_inside_a_note_is_the_note_s_own():
    t = "Un'area di 10^{2} metri[1].\n\n[1] Vedi [2] sotto.\n\n[2] Seconda."
    got = n.inline([t])[0]
    assert "10^{2}" in got and got.startswith("Un'area di 10^{2} metri[Footnote 1: Vedi [2] sotto.].")
    assert got.endswith("[2] Seconda."), "no marker outside a note calls it: it stays"


def test_the_same_texts_give_the_same_result():
    assert n.find([CH1, CH2, NOTES]) == n.find([CH1, CH2, NOTES])


def test_the_reader_shows_the_notes_at_their_markers_and_renders_its_text_byte_for_byte():
    from app import reader
    doc = {"header": {"source": "gutenberg"},
           "chunks": [{"chunk_id": "g:1:0:1", "seq": 0, "text": CH2},
                      {"chunk_id": "g:1:1:1", "seq": 1, "text": NOTES}]}
    reader.footnotes(doc)
    a, b = doc["chunks"]
    assert a["text"].startswith("Secondo capitolo[Footnote 1: Nota del capitolo [sic] secondo.],")
    assert "".join(n.rendered(x) for x in a["parts"]) == a["text"], "the page's text is the translated one"
    assert [x for x in a["parts"] if "note" in x] == [{"note": "1", "text": "Nota del capitolo [sic] secondo."}]
    assert b["moved"] and b["text"] == "" and b["chunk_id"] == "g:1:1:1", "a hit on it still opens"
    assert doc["footnotes"]["inlined"] == 1
    other = {"header": {"source": "pubmed"}, "chunks": [{"chunk_id": "p", "seq": 0, "text": CH2}]}
    reader.footnotes(other)
    assert other["chunks"][0]["text"] == CH2 and "parts" not in other["chunks"][0]


def test_the_reader_template_renders_the_note_as_its_text():
    from pathlib import Path

    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(Path("app/templates"))), autoescape=True)
    src = Path("app/templates/reader.html").read_text(encoding="utf-8")
    line = next(x for x in src.splitlines() if 'class="reader-chunk' in x)
    tpl = env.from_string("{% for ch in doc.chunks %}" + line + "{% endfor %}")
    from app import reader
    doc = {"header": {"source": "gutenberg"}, "chunks": [{"chunk_id": "c", "seq": 0, "text": CH1}]}
    reader.footnotes(doc)
    html = tpl.render(doc=doc, highlights=[])
    assert '<span class="fn"' in html and "[Footnote 1: Francesco II Sforza.]</span>" in html
    import re
    assert re.sub(r"<[^>]+>", "", html).strip() == doc["chunks"][0]["text"], "textContent = the translated text"


def test_the_pilot_reads_the_chunk_with_its_notes_and_keeps_the_chunk_s_hash():
    from app.embeddings import chunk_text_hash
    from tools.measure import gutenberg_data_pilot as pilot
    pieces = [CH1]
    f = n.find(pieces)
    read = n.inline(pieces, f)
    said = pilot.notes_read(f, 0, CH1, read[0])
    assert said == {"notes_inlined": 2, "read_hash": chunk_text_hash(read[0]).hex(), "read_chars": len(read[0])}
    assert pilot.notes_read(f, 0, "x", "x") == {}
