"""A book's parts by role (app/plugins/gutenberg/structure.py; the operator,
2026-12-07): the blind sheet's Italian books, as München quoted them —
contents read as prose, a title page split into nonsense, a collection of
lectures not seen as one."""
from __future__ import annotations

from app.plugins.gutenberg import structure as st

PROSE = ("Il viaggiatore che giunge a Tangeri per la prima volta, dopo una traversata di poche ore dallo stretto, "
         "si trova d'improvviso in un mondo che non somiglia a nulla di ciò che ha visto prima; le strade sono "
         "strette e tortuose, le case bianche e senza finestre, e la gente che vi passa ha un aspetto e un "
         "portamento che rammentano i tempi più antichi della storia del mondo.")

DE_AMICIS = [
    ("Front matter", "MAROCCO\n\nDI EDMONDO DE AMICIS\n\n_Quarta Edizione._\n\nMILANO\nFRATELLI TREVES, EDITORI\n1877"),
    ("INDICE", "Tangeri | Pag. 1\nHad-El-Garbìa | 93\nAlcazar | 135\nFez | 201"),
    ("TANGERI", PROSE + "\n\n" + PROSE),
    ("HAD-EL-GARBÌA", PROSE),
    ("ALCAZAR", PROSE),
    ("FEZ", PROSE),
]


def _by_section(r):
    return [set(x) for x in r.paragraphs]


def test_the_title_page_and_the_contents_are_not_body():
    r = st.roles(DE_AMICIS)
    assert set(r.paragraphs[0]) == {"title_page"}
    assert set(r.paragraphs[1]) == {"toc"}
    assert all(set(x) == {"body"} for x in r.paragraphs[2:])
    assert not r.collection


def test_a_contents_reflowed_into_one_line_and_one_with_leaders():
    one = [("Front matter", "LIBRO"), ("Indice", "Tangeri Pag. 1 Had-El-Garbìa 93 Alcazar 135 Fez 201 Mechinez 289"),
           ("TANGERI", PROSE)]
    assert st.roles(one).paragraphs[1] == ("toc",)
    leaders = [("TANGERI", PROSE + "\n\nTangeri . . . . . . 1\nAlcazar . . . . . 135\nFez . . . . . . 201")]
    assert st.roles(leaders).paragraphs[0] == ("body", "toc")


def test_a_chapter_summary_at_its_head_is_an_argument():
    crispi = [("CAPITOLO OTTAVO", "Il Cancelliere Caprivi e Crispi. — La questione balcanica. — La Francia contro "
                                  "il credito italiano. — Le alleanze.\n\n" + PROSE),
              ("CAPITOLO NONO", "Sommario: la politica coloniale.\n\n" + PROSE)]
    r = st.roles(crispi)
    assert r.paragraphs == (("argument", "body"), ("argument", "body"))


def test_a_dash_in_prose_is_no_argument():
    assert not st.is_argument(PROSE + " — e ancora — come si è detto.")


def test_a_collection_of_lectures_by_several_hands():
    lectures = [("Front matter", "CONFERENZE TENUTE A FIRENZE NEL 1896\n\nFIRENZE\nTIP. FRATELLI TREVES\n1897"),
                ("INDICE", "Il Regno d'Etruria . . . . E. Melchior de Vogüé\nVincenzo Monti . . . . Ernesto Masi"),
                ("IL REGNO D'ETRURIA", "E. MELCHIOR DE VOGÜÉ\n\n" + PROSE),
                ("VINCENZO MONTI", "di Ernesto Masi\n\n" + PROSE)]
    r = st.roles(lectures)
    assert r.collection and set(r.authors) >= {"E. MELCHIOR DE VOGÜÉ", "Ernesto Masi"}
    assert r.paragraphs[0] == ("title_page", "title_page") and r.paragraphs[1] == ("toc",)
    assert r.paragraphs[2] == ("byline", "body") and r.paragraphs[3] == ("byline", "body")


def test_a_chapter_heading_or_one_author_is_no_collection():
    one = [("CAPITOLO PRIMO", "CAPITOLO PRIMO\n\n" + PROSE), ("II", "Parte seconda\n\n" + PROSE),
           ("III", "di Edmondo De Amicis\n\n" + PROSE)]
    r = st.roles(one)
    assert r.paragraphs[0][0] != "byline" and r.paragraphs[1][0] != "byline"
    assert not r.collection


def test_gutenberg_s_own_header_is_its_own_role():
    r = st.roles([("Front matter", "Title: Conferenze\nAuthor: Various\nRelease Date: 2010\n\nCONFERENZE"),
                  ("I", PROSE)])
    assert r.paragraphs[0] == ("pg_header", "title_page")


def test_a_book_of_verse_is_not_swallowed_as_a_title_page():
    verse = "Nel mezzo del cammin di nostra vita\nmi ritrovai per una selva oscura"
    book = [("Canto I", "\n\n".join([verse] * 40))]
    r = st.roles(book)
    assert r.paragraphs[0].count("title_page") <= st.FRONT_PARAS


def test_each_chunk_takes_its_section_s_role():
    def cut(h, t):                      # the book chunker's shape: paragraphs, never across sections
        return [p for p in st.paragraphs(t)]
    roles = st.chunk_roles(DE_AMICIS, cut)
    assert roles[:4] == ["title_page"] * 4 and roles[4] == "toc" and set(roles[5:]) == {"body"}


def test_the_same_text_gives_the_same_roles():
    assert st.roles(DE_AMICIS) == st.roles([tuple(x) for x in DE_AMICIS])


def test_the_pilot_reads_body_chunks_drawn_anywhere_never_the_book_s_start():
    from tools.measure import gutenberg_data_pilot as pilot
    roles = ["title_page", "title_page", "toc"] + ["body"] * 30 + ["argument"] + ["body"] * 20
    got = pilot.body_indices(roles, 2, 2, "gdata-blind-1gutenberg:7")
    assert len(got) == 2 and got[1] == got[0] + 1 and all(roles[i] == "body" for i in got)
    assert got != [3, 4], "not the body's first two by construction"
    assert got == pilot.body_indices(roles, 2, 2, "gdata-blind-1gutenberg:7"), "the same seed, the same chunks"
    assert pilot.body_indices(roles, None, 1, "k") == [i for i, r in enumerate(roles) if r == "body"]
    six = pilot.body_indices(roles, 6, 2, "k")
    assert len(six) == 6 and all(roles[i] == "body" for i in six)


def test_the_pilot_s_chunk_roles_follow_the_sections_and_fall_back_when_unaligned(monkeypatch):
    from app.format import layers
    from tools.measure import gutenberg_data_pilot as pilot

    def chunker(codex, row, sections, title=None):
        return [{"text": p} for h, t in sections for p in st.paragraphs(t)]
    monkeypatch.setattr(layers, "chunks_for_document", chunker)
    record = {"uid": "gutenberg:1", "native_id": "1", "sections": [list(x) for x in DE_AMICIS]}
    cut = [(str(i), c["text"]) for i, c in enumerate(chunker(None, None, DE_AMICIS))]
    roles, said = pilot.chunk_roles(None, record, cut)
    assert roles[:5] == ["title_page"] * 4 + ["toc"] and said["chunks"]["body"] == len(cut) - 5
    roles, said = pilot.chunk_roles(None, record, cut[1:])
    assert set(roles) == {"body"} and "unaligned" in said


def test_the_census_shows_what_is_not_body_and_where_the_body_starts():
    from tools.measure import gutenberg_structure_census as census
    b = census.book_census({"uid": "gutenberg:1", "title": "Marocco", "lang": "it",
                            "sections": [list(x) for x in DE_AMICIS]})
    assert b["counts"]["title_page"] == 4 and b["counts"]["toc"] == 1
    assert [m["role"] for m in b["marked"]] == ["title_page"] * 4 + ["toc"]
    assert b["first_body"][0]["heading"] == "TANGERI"
    text = "\n".join(census.summary([b]))
    assert "| it | 1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |" in text


# ---- version 2: the book's own marks first, the rules for the rest (the operator, 2026-12-07:
# "Count marks first, then B + A"; measured on München's hand check of 30 books, 118 of 119 hold)

def _marked(*paras):
    """One section from (text, marks) pairs: its text and its marks' runs."""
    return "\n\n".join(t for t, _ in paras), [[list(m), 1] for _, m in paras]


def test_the_book_s_marks_name_the_roles_the_text_cannot():
    front, fm = _marked(("MAROCCO", ["div.titlepage"]), ("Tip. Treves", ["div.verso"]),
                        ("Proprietà letteraria riservata.", ["div.verso"]), ("ALLA MIA GINA", ["div.dedica"]))
    body, bm = _marked((PROSE, ["div.chapter"]), ("1. Una nota del libro.", ["div.footnote"]),
                       ("[Illustration: Fez]", ["div.figcenter"]), ("Pag. 3 | destasse | dettasse", ["table.errata"]))
    back, km = _marked(("Babilonia, 84.", ["div.index"]), ("Nota del Trascrittore", ["div.tnote", "p.tntitle"]),
                       ("Profili di Donne — Milano, 1878.", ["div.opere"]))
    r = st.roles([("Front matter", front), ("TANGERI", body), ("FINE", back)], [fm, bm, km])
    assert r.paragraphs == (("title_page", "title_page", "imprint", "dedication"),
                            ("body", "note", "caption", "errata"),
                            ("index", "transcriber_note", "catalogue"))
    assert set(r.marked) >= {"note", "errata", "index", "dedication"}


def test_marks_that_do_not_count_the_section_s_paragraphs_are_never_forced_onto_it():
    text, m = _marked(("Una nota del curatore.", ["div.footnote"]), (PROSE, ["div.chapter"]))
    secs = [("I", PROSE), ("II", text)]
    assert st.roles(secs, [[[[], 1]], m]).paragraphs[1] == ("note", "body")
    assert st.roles(secs, [[[[], 1]], m[:1]]).paragraphs[1] == ("body", "body"), "one run for two paragraphs"
    assert st._expand(m[:1], 2) is None and st._expand(m, 2) is not None


def test_a_kind_the_book_marks_is_not_guessed_elsewhere_and_a_contents_classed_index_is_a_contents():
    lines = "\n\n".join(f"Capitolo {n} . . . . {n * 10}" for n in range(1, 5))
    toc, tm = _marked(("Tangeri | 1", ["table.indice"]),)
    r = st.roles([("INDICE", toc), ("I", PROSE + "\n\n" + lines)], [tm, [[[], 5]]])
    assert r.paragraphs[1] == ("body",) * 5, "the book marks its contents: a run elsewhere is not guessed one"
    ix, im = _marked(("CHAPTER", ["table.index"]), ("I. The Start | 1", ["table.index"]))
    assert st.roles([("CONTENTS.", ix)], [im]).paragraphs[0] == ("toc", "toc")


def test_verse_and_the_book_s_own_lines_are_no_contents():
    verse, vm = _marked(*[(x, ["div.poem", "div.stanza"]) for x in
                          ("Gial. Piú fa caldo,", "tanto meglio. 5", "Col. E non crepi?", "Ma il fuoco arde. 10")])
    assert set(st.roles([("LA STUFA", verse)], [vm]).paragraphs[0]) == {"body"}
    tome = [("CAPITOLO XXIX", PROSE + "\n\nFINE DEL TOMO V\n\n* * * * *")]
    assert "toc" not in st.roles(tome).paragraphs[0]


def test_a_summary_named_alone_then_given_and_dashes_that_are_a_writer_s_style():
    r = st.roles([("Front matter", "IL LIBRO\n\nSOMMARIO\n\nLa corruzione nell'antichità.—I culti di Venere. "
                                   "I misteri di Iside.\n\nNapoli—Società Editrice")])
    assert r.paragraphs[0][1:3] == ("argument", "argument")
    garibaldi = ("Nacqui il 4 Luglio 1807 in Nizza-marittima — verso il fondo del porto Olimpio — in una casa "
                 "sulla sponda del mare.")
    assert not st.is_argument(garibaldi)
    assert st.is_argument("Dottrine di Lutero, Calvino, Zuinglio diffuse negli Svizzeri—Descrizione della "
                          "Valtellina—I nuovi insegnamenti penetrano in Italia")


def test_an_italic_head_is_a_summary_unless_the_section_goes_on_in_italics():
    head = "_Ricerche sulla Religione imposta all'antico Popolo Ebreo dal suo legislatore Mosè._"
    r = st.roles([("I", PROSE), ("CAPITOLO III.", head + "\n\n" + PROSE)])
    assert r.paragraphs[1] == ("argument", "body")
    preface = "_Gli scritti raccolti in questo volume vennero pubblicati in un giornale politico._"
    r = st.roles([("I", PROSE), ("PREFAZIONE", preface + "\n\n_Se si riflette che la critica è tollerata._\n\n"
                  + PROSE)])
    assert r.paragraphs[1][0] == "body"


def test_a_title_an_addressee_or_a_heading_is_no_byline():
    for p in ("La Conversione.", "IL CONTE CAGLIOSTRO.", "A SALVATORE FARINA.", "AD JOANNEM BAPTISTAM BECCARIAM",
              "Il Talmud", "RIFLESSIONI E DOCUMENTI"):
        assert st.byline_name(p) is None, p
    assert st.byline_name("di Ernesto Masi") == "Ernesto Masi"
    assert st.byline_name("E. MELCHIOR DE VOGÜÉ") == "E. MELCHIOR DE VOGÜÉ"


def test_the_front_its_rights_notice_its_dedication_and_the_producers_credit():
    front = ("Produced by Claudio Paganelli and the Online\n\nDistributed Proofreading team\n\nNUOVI STUDII\n\n"
             "TORINO\nTip. F. Andò\n1885\n\nProprietà letteraria riservata.\n\nALLA MIA GINA\n\n"
             "LA MIGLIORE DELLE MIE OPERE")
    r = st.roles([("Front matter", front), ("CAPITOLO I", PROSE)])
    assert r.paragraphs[0] == ("pg_header", "pg_header", "title_page", "title_page", "imprint", "dedication",
                               "dedication")


def test_a_play_s_verse_after_its_title_is_no_title_page():
    r = st.roles([("Front matter", "L'ENDIMIONE"), ("PARTE PRIMA", "[DIANA e NICE.]\n\nDIA.\n\nNice, Nice, che fai?")])
    assert set(r.paragraphs[1]) == {"body"}


def test_an_index_its_head_and_its_entries_and_errata_and_a_publisher_s_list():
    index = "\n\n".join(("Abecedari antichi, 238.", "Abbondanti A., 88.", "Azzorre, 54, 195.",
                         "Bacon, Nathaniel (rivolta di), 151-52, 157.", "Babilonia, 84."))
    r = st.roles([("I", PROSE), ("INDICE ALFABETICO DELLE NOTE", index), ("Z", PROSE + "\n\n" + index)])
    assert set(r.paragraphs[1]) == {"index"} and r.paragraphs[2] == ("body",) + ("index",) * 5
    r = st.roles([("I", PROSE + "\n\nERRATA-CORRIGE\n\nPag. 12 | destasse | dettasse\n\n"
                        "DELLO STESSO AUTORE\n\nProfili di Donne — Milano, Brigola, 1878.")])
    assert r.paragraphs[0] == ("body", "errata", "errata", "catalogue", "catalogue")
    bib = "\n\n".join(f"Autore {c}, Opera. Milano, 18{n}5." for n, c in enumerate("ABCDEF", 3))
    assert "index" not in st.roles([("FONTI", bib)]).paragraphs[0], "a year is no page"


def test_signatures_make_a_collection_only_where_each_closes_a_work_of_its_own():
    part = "\n\n".join([PROSE] * 12)
    mag = [("R. H. Budden", part + "\n\nNicola Vigna\n(Sezione di Aosta)."),
           ("Crioconite", part + "\n\nDott. Piero Giacosa\n(Sezione di Torino).")]
    r = st.roles(mag)
    assert r.collection and r.authors == ("Nicola Vigna", "Piero Giacosa")
    assert r.paragraphs[0][-1] == r.paragraphs[1][-1] == "signed"
    letters = [("I", part + "\n\nCorrado Guidetti\n(Dottore in lettere)."),
               ("2º", "Breve lettera.\n\nServitor\n\nDott. Johannes Calzavacha.")]
    assert not st.roles(letters).collection, "a letter's signature in a monograph is no part's author"


def test_a_contents_names_its_authors_only_as_people_never_its_titles():
    toc = ("Mader Fritz | Escursioni nelle Alpi Marittime | » 181\nDott. P. Giacosa | Crioconite | » 90\n"
           "Avv. L. Sinigaglia | Nelle Dolomiti | » 120")
    r = st.roles([("INDICE", toc)])
    assert r.collection and set(r.authors) == {"Dott. P. Giacosa", "Avv. L. Sinigaglia"}
    titles = "Three Fables | Walter Houghton | 292\nChap. I. | Of Two Processes | 27\nFans: No. | Kind | Size"
    assert not st.roles([("CONTENTS", titles)]).collection


def test_the_marks_at_read_time_are_the_parser_s_own_and_only_for_the_record_s_own_text(tmp_path):
    from tests.test_gutenberg_marks import BOOK
    from tests.test_plugins_gutenberg_epub import build, page
    from app.plugins.gutenberg import pg_epub
    d = tmp_path / "7"
    d.mkdir()
    build(d / "pg7-images.epub", [("a.xhtml", page(BOOK))])
    secs, _, marks = pg_epub.sections_marked(d / "pg7-images.epub")
    assert st.marks_at_read(d, "7", secs) == marks
    assert st.marks_at_read(d, "7", secs[:-1]) is None, "another text: the rules alone"
    assert st.marks_at_read(tmp_path / "8", "8", secs) is None, "no EPUB"
    r = st.roles(secs, marks)
    assert r.paragraphs[0][:2] == ("title_page", "title_page") and r.paragraphs[0][2] == "imprint"
    assert set(r.paragraphs[1]) == {"toc"} and r.paragraphs[3][0] == "note"


def test_the_census_checks_the_hand_findings():
    from tools.measure import gutenberg_structure_census as census
    rec = {"uid": "gutenberg:1", "sections": [list(x) for x in DE_AMICIS]}
    exp = {"roles": [["1", "Tangeri | Pag. 1", "toc"], ["1", "di edmondo de amicis", "title_page"],
                     ["1", "MAROCCO", "not:body"], ["1", "nowhere in the book", "body"]],
           "collection": [["1", False]]}
    got = census.check(exp, [rec])
    assert [x[1] for x in got["passed"]] == ["Tangeri | Pag. 1", "di edmondo de amicis", "MAROCCO"]
    assert got["unmatched"] == [["1", "nowhere in the book", "body"]] and got["collection"] == [["1", False, False]]


def test_a_table_of_figures_is_no_contents_its_numbers_do_not_go_forward():
    figures = "\n\n".join(("Life Annuities | 20,000,000", "Clarette | 6 | 0", "Tontines | 1,200",
                           "Lead, calculated as lead chloride | 0·19", "Rents | 45"))
    assert "toc" not in st.roles([("LETTER XXVIII.", PROSE + "\n\n" + figures)]).paragraphs[0]
    pages = "\n\n".join(("Tangeri | 1", "Had-El-Garbìa | 93", "Alcazar | 135", "Fez | 201"))
    assert st.roles([("I", PROSE + "\n\n" + pages)]).paragraphs[0] == ("body",) + ("toc",) * 4
