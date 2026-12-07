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
    leaders = [("TANGERI", PROSE + "\n\nTangeri . . . . . . 1\nFez . . . . . . 201\nAlcazar . . . . . 135")]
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
    from app import layers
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
