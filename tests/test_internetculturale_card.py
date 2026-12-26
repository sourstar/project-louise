"""The catalogue card's fixed rules (app/plugins/internetculturale/card.py and
dates.py; docs/notes/internetculturale-collection.md §5). Every written form is
one the libraries use, read from the harvest of 2026-12-26."""
import pytest

from app.plugins.internetculturale import card, dates


@pytest.mark.parametrize("text, span, date", [
    ("1992", "1992/1992", "1992"), ("[1729]", "1729/1729", "1729"), ("[1554?]", "1554/1554", "1554"),
    ("1728-01-01T00:00:00", "1728/1728", "1728"), ("1918-12-31", "1918/1918", "1918-12-31"),
    ("1849-03", "1849/1849", "1849-03"), ("30/06/1724", "1724/1724", "1724-06-30"),
    ("17450430", "1745/1745", "1745-04-30"), ("1882.12.30", "1882/1882", "1882-12-30"),
    ("19 settembre 1440", "1440/1440", "1440-09-19"), ("luglio 1456", "1456/1456", "1456-07"),
    ("1898 ca.", "1898/1898", "1898"), ("1859 circa", "1859/1859", "1859"),
    ("1932-02-30", "1932/1932", "1932-02"),                    # a day that does not exist
    ("1401-1500", "1401/1500", "1401"), ("1969 - 1979", "1969/1979", "1969"),
    ("[1845]-[1851]", "1845/1851", "1845"), ("1580-[1729]", "1580/1729", "1580"),
    ("[1823-1824]", "1823/1824", "1823"), ("1907(?)-1915(?)", "1907/1915", "1907"),
    ("1911-1913, 1923-1934", "1911/1934", "1911"),
    ("1878-", "1878/..", "1878"), ("1907-[?]", "1907/..", "1907"), ("1887-?", "1887/..", "1887"),
    ("post 1415", "1415/..", "1415"), ("1853 sgg.", "1853/..", "1853"),
    ("sec. 18", "1701/1800", None), ("Sec. XVIII", "1701/1800", None), ("XIX Sec.", "1801/1900", None),
    ("[15.sec.]", "1401/1500", None), ("sec. XVII-XVIII", "1601/1800", None),
    ("sec. 18-sec. 19", "1701/1900", None), ("Sec. XV o XVI", "1401/1600", None), ("19..", "1900/1999", None),
    ("prima metà 18. sec.", "1701/1750", None), ("seconda meta' 18.sec.", "1751/1800", None),
    ("Primo quarto XX", "1901/1925", None),
    # inizio, metà, fine are the thirds of what they qualify (operator, 2026-12-26)
    ("inizio 18. sec.", "1701/1733", None), ("metà 18. sec.", "1734/1767", None),
    ("fine del 18. sec.", "1768/1800", None), ("fine 18. sec.-inizio 19. sec.", "1768/1833", None),
    ("Fine XIX- inizio XX", "1868/1933", None),
    ("fine 17. sec.-prima metà 18. sec.", "1668/1750", None),
    ("meta' XIX secolo dal 1840 al 1860", "1840/1860", "1840"),
])
def test_a_date_reads_as_the_years_it_states(text, span, date):
    got = dates.read(text)
    assert (got.edtf, got.date) == (span, date)


@pytest.mark.parametrize("text", ["s.d.", "S.d", "", "191951-5-1", "11899-1910", "727", "32", "T. 10", "VI", "VII",
                                  "metà 08. sec.", "0000", "7164", "1900-1800", "18991341"])
def test_what_no_rule_reads_is_not_a_date(text):
    assert dates.read(text) is None


def test_a_third_of_any_range():
    assert [dates.part_of(1981, 1990, w) for w in ("inizio", "metà", "fine")] == \
        [(1981, 1983), (1984, 1987), (1988, 1990)]
    for first, last in ((1701, 1800), (1981, 1990), (1901, 1911)):
        a, b, c = (dates.part_of(first, last, w) for w in ("inizio", "metà", "fine"))
        assert a[0] == first and b[0] == a[1] + 1 and c[0] == b[1] + 1 and c[1] == last, "the thirds meet"


def _dated(level="m", mag=(), pico=(), temporal=(), piece=None, belongs=()):
    bib = {"dc:date": list(mag)}
    if piece:
        bib["piece"] = [{"year": [piece]}]
    got, unread = card.dated(level, {"bib": [bib]}, {"dc:date": list(pico), "dcterms:temporal": list(temporal)},
                             list(belongs))
    return (got.edtf, got.date) if got else unread


def test_mag_dates_first_then_pico_then_its_period_then_the_issue_an_article_is_in():
    assert _dated(mag=["1971"], pico=["VI"]) == ("1971/1971", "1971")
    assert _dated(mag=["s.d."], pico=["1820"]) == ("1820/1820", "1820")
    assert _dated(temporal=["start=1991; end=2000;"]) == ("1991/2000", "1991")
    assert _dated(temporal=["start=1991; end=s.d.;"]) == ("1991/..", "1991")
    assert _dated("a", belongs=[{"year": 1862}]) == ("1862/1862", "1862")
    assert _dated(mag=["s.d.", "191951-5-1"]) == ["191951-5-1"], "undated is a statement, a slip is counted"


def test_two_stated_dates_are_a_range():
    assert _dated(mag=["1900", "1959"]) == ("1900/1959", "1900")
    assert _dated(mag=["1201-1300", "1401-1500"]) == ("1201/1500", "1201")
    assert _dated(mag=["1860-01-01", "1860-12-31"]) == ("1860/1860", "1860")
    assert _dated(mag=["1884-05-02", "1884-05-02"]) == ("1884/1884", "1884-05-02")


def test_an_issue_has_its_own_year_not_its_periodicals_run():
    assert _dated("s", mag=["1881", "1945"], piece="1899") == ("1899/1899", "1899")
    assert _dated("s", mag=["1878-"], piece="1902") == ("1902/1902", "1902")
    assert _dated("s", mag=["1899-05-02"], piece="1899") == ("1899/1899", "1899-05-02")
    assert _dated("s", mag=["1971"], piece="VIII") == ("1971/1971", "1971"), "a volume's number is no year"


@pytest.mark.parametrize("level, mag, pico, subject, kind", [
    ("m", [], ["Registrazione sonora musicale", "Sound"], [], "sound"),
    ("m", [], ["Musica a stampa"], [], "sheet-music"), ("m", [], ["libretto per musica"], [], "sheet-music"),
    ("m", [], ["cartografia manoscritta"], [], "maps"), ("a", ["testo manoscritto"], ["Text"], [], "manuscripts"),
    ("d", [], ["Materiale grafico"], [], "images"), ("s", [], ["Testo a stampa"], [], "periodicals"),
    ("a", [], ["testo a stampa"], [], "articles"), ("m", [], ["testo a stampa"], [], "books"),
    ("m", [], ["Testo digitale"], [], "books"),
    # no type word: the origin's thesaurus
    ("a", [], ["StillImage"], ["beni_librari", "carte_geografiche_mappe"], "maps"),
    ("m", [], ["Text"], ["beni_librari", "manoscritti"], "manuscripts"),
    ("m", [], ["Text"], ["manoscritti", "spartiti_musicali"], "sheet-music"),
    ("m", [], ["Text", "PhysicalObject"], ["beni_librari"], "books"),
    ("s", [], ["Text", "PhysicalObject"], ["beni_librari"], "periodicals"),
    ("m", [], ["StillImage"], ["beni_librari"], "images"),
    ("m", [], ["Text"], [], "not-stated"), ("m", [], [], [], "not-stated"),
])
def test_the_kinds_table(level, mag, pico, subject, kind):
    got = card.kind(level, {"bib": [{"dc:type": mag}]},
                    {"dc:type": pico, "dc:subject": [f"http://culturaitalia.it/pico/thesaurus/4.3#{s}" for s in subject]})
    assert got == (kind, None) and kind in card.KINDS


def test_a_type_word_no_row_lists_is_said():
    assert card.kind("m", {}, {"dc:type": ["ologramma"]}) == ("not-stated", "ologramma")


def test_languages_are_read_from_the_table_only():
    assert card.languages(["ITA", "ita, lat", "IT; FR"]) == (["it", "la", "fr"], [])
    assert card.languages(["NPI"]) == (["nap"], []), "the sound archive's own code, not ISO's Nepali"
    assert card.languages(["RMI", "ita"]) == (["und", "it"], ["RMI"])
    assert card.languages(["und"]) == (["und"], []) and card.languages([]) == ([], [])


@pytest.mark.parametrize("text, name, when, about, role", [
    ("Verdi, Giuseppe <1813-1901>", "Verdi, Giuseppe", "1813-1901", None, None),
    ("Cave, Nick [interprete]", "Cave, Nick", None, None, "interprete"),
    ("Vicario, Marco <1925- > [regista]", "Vicario, Marco", "1925-", None, "regista"),
    ("Ruggeri, Teresa <cantante>, interprete", "Ruggeri, Teresa", None, "cantante", "interprete"),
    ("Ximenes, Leonardo <padre ; 1716-1786>", "Ximenes, Leonardo", "1716-1786", "padre", None),
    ("[Aristidis]", "[Aristidis]", None, None, None), ("Plutarchus [Plutarchi]", "Plutarchus [Plutarchi]", None, None, None),
    ("Anonymo", "anonymous", None, None, None), ("s.a.", "anonymous", None, None, None),
    ("S. Augustinus", "S. Augustinus", None, None, None), ("Anonimous 4", "Anonimous 4", None, None, None),
])
def test_a_person_is_split_and_a_piece_of_a_name_is_not_a_role(text, name, when, about, role):
    assert card.person(text, "creator") == \
        {"name": name, "dates": when, "about": about, "role": role, "stated_as": "creator"}


def _part_of(line, level="a"):
    return card.part_of(level, "T", ["CFI1"], {"bib": [{"dc:relation": [line]}]}, {})


def test_what_a_part_belongs_to():
    assert _part_of("'fa parte di:' Il politecnico (1862:lug., 1, fasc. 31, serie 4, vol. 11) {EVA_118_F2939}") == \
        [{"title": "Il politecnico", "year": 1862, "issue": "lug., 1, fasc. 31, serie 4, vol. 11",
          "id": "EVA_118_F2939"}]
    assert _part_of("'fa parte di:' Atlante (nuovo)") == \
        [{"title": "Atlante (nuovo)", "year": None, "issue": None, "id": None}]
    assert _part_of("'fa parte di:'") == [] and _part_of("'titolo uniforme:' Aida") == []
    assert _part_of("anything", level="s") == [{"title": "T", "year": None, "issue": None, "id": "CFI1"}]


def test_the_library_the_holder_and_the_collection():
    assert card.library("biblioteca_nazionale_marciana_-_venezia") == "Biblioteca Nazionale Marciana - Venezia"
    assert card.library("biblioteca__q_girolamo_comi_q__-_lucugnano_-_tricase_%28le%29") == \
        'Biblioteca "Girolamo Comi" - Lucugnano - Tricase (LE)'
    assert card.library("archivio_storico_dell%27istituto_luigi_sturzo_-_roma") == \
        "Archivio Storico dell'Istituto Luigi Sturzo - Roma"
    assert card.library("biblioteca_nazionale_vittorio_emanuele_iii_-_napoli") == \
        "Biblioteca Nazionale Vittorio Emanuele III - Napoli"
    assert card.holder({}, {"dcterms:rightsHolder": ["Biblioteca Medicea Laurenziana - Firenze - IT-FI0100"]}) == \
        ("Biblioteca Medicea Laurenziana - Firenze", "IT-FI0100")
    assert card.holder({}, {}) == (None, None)
    address = "http://geoweb.venezia.sbn.it/geoweb/CarteGeografiche_02.html"
    assert card.collection({"gen": [{"collection": [address]}]}, {}) == ("Cartografia Marciana", None)
    assert card.collection({"gen": [{"collection": ["http://x.it/a"]}]}, {}) == (None, "http://x.it/a")
    assert card.collection({"gen": [{"collection": ["http://x.it/a"]}]},
                           {"isDigitisedBy": ["stprog=p;collection=Il Lavoro;agency=G"]}) == ("Il Lavoro", None)
