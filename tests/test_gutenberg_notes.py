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
    from app.ask import reader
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
    from app.ask import reader
    doc = {"header": {"source": "gutenberg"}, "chunks": [{"chunk_id": "c", "seq": 0, "text": CH1}]}
    reader.footnotes(doc)
    html = tpl.render(doc=doc, highlights=[])
    assert '<span class="fn"' in html and "[Footnote 1: Francesco II Sforza.]</span>" in html
    import re
    assert re.sub(r"<[^>]+>", "", html).strip() == doc["chunks"][0]["text"], "textContent = the translated text"


def test_the_pilot_reads_the_chunk_with_its_notes_and_keeps_the_chunk_s_hash():
    from app.engines.embeddings import chunk_text_hash
    from tools.measure import gutenberg_data_pilot as pilot
    pieces = [CH1]
    f = n.find(pieces)
    read = n.inline(pieces, f)
    said = pilot.notes_read(f, 0, CH1, read[0])
    assert said == {"notes_inlined": 2, "read_hash": chunk_text_hash(read[0]).hex(), "read_chars": len(read[0])}
    assert pilot.notes_read(f, 0, "x", "x") == {}


def test_the_forms_ebookmaker_s_italian_books_use():
    """Measured on 30 books against their own links (tools/measure/
    gutenberg_notes_truth.py): "1. …" and "(1) …" notes, a table's label in a
    cell of its own, "(1)" markers."""
    stop = "Il duca[1] entrò.\n\nNOTE:\n\n1. Francesco II Sforza."
    assert n.inline([stop]) == ["Il duca[Footnote 1: Francesco II Sforza.] entrò.\n\nNOTE:"]
    paren = "Il Sarpi (1), poi il Pallavicino (2).\n\n(1) Storia del Concilio.\n\n(2) Istoria."
    assert n.inline([paren]) == ["Il Sarpi [Footnote 1: Storia del Concilio.], poi il Pallavicino "
                                 "[Footnote 2: Istoria.]."]
    cell = "Il Re»^{1}: ragione.\n\n————\n\n[1] |\n\n_Villabianca_, _Diario_, p. 294."
    assert n.inline([cell]) == ["Il Re»[Footnote 1: _Villabianca_, _Diario_, p. 294.]: ragione.\n\n————"]


def test_a_heading_calls_a_note_and_where_it_is_unread_the_note_stays():
    pieces = ["GOETHE E DIDEROT[1]", "Il testo.[2]\n\n1. Pubblicato nel 1885.\n\n2. Seconda."]
    f = n.find(pieces, frozenset({0}))
    assert [(m.piece, m.label) for m in f.markers] == [(0, "1"), (1, "2")]
    shown = n.inline(pieces, f, frozenset({0}))
    assert shown == ["GOETHE E DIDEROT[Footnote 1: Pubblicato nel 1885.]", "Il testo.[Footnote 2: Seconda.]"]
    read = n.inline(pieces, f, frozenset({0}), unread=frozenset({0}))
    assert read[1] == "Il testo.[Footnote 2: Seconda.]\n\n1. Pubblicato nel 1885.", "read once, where it stands"


def test_a_heading_is_never_a_note():
    pieces = ["1. Introduzione", "Testo[1].\n\n1. Nota."]
    f = n.find(pieces, frozenset({0}))
    assert [x.piece for x in f.notes] == [1]


def test_the_reader_shows_a_heading_s_note_in_the_heading_alike_on_every_chunk():
    from app.ask import reader
    doc = {"header": {"source": "gutenberg"},
           "chunks": [{"chunk_id": "a", "seq": 0, "chapter": "GOETHE[1]", "text": "Primo."},
                      {"chunk_id": "b", "seq": 1, "chapter": "GOETHE[1]", "text": "Secondo.\n\n1. Del 1885."}]}
    reader.footnotes(doc)
    a, b = doc["chunks"]
    assert a["chapter"] == b["chapter"] == "GOETHE[Footnote 1: Del 1885.]"
    assert b["text"] == "Secondo." and a["chapter_parts"][1] == {"note": "1", "text": "Del 1885."}


def test_the_pilot_s_headings_are_pieces_and_its_chunks_map_to_theirs(monkeypatch):
    from app.format import layers
    from tools.measure import gutenberg_data_pilot as pilot

    def chunker(codex, row, sections, title=None):
        return [{"text": t} for h, t in sections for t in [t]]
    monkeypatch.setattr(layers, "chunks_for_document", chunker)
    record = {"uid": "gutenberg:1", "native_id": "1",
              "sections": [["GOETHE[1]", "Il testo[2].\n\n1. Del 1885.\n\n2. Seconda."]]}
    cut = [("c0", "Il testo[2].\n\n1. Del 1885.\n\n2. Seconda.")]
    found, read, piece_of = pilot.read_with_notes(None, record, cut)
    assert read == ["Il testo[Footnote 2: Seconda.].\n\n1. Del 1885."] and piece_of == [1]
    assert pilot.notes_read(found, piece_of[0], cut[0][1], read[0])["notes_inlined"] == 1
    found, read, piece_of = pilot.read_with_notes(None, {**record, "sections": []}, cut)
    assert piece_of == [0], "unaligned or no sections: the chunks alone"
