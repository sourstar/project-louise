"""What a record of Internet Culturale is found by, by its kind
(app/plugins/internetculturale/describe.py; docs/notes/internetculturale-
collection.md §6). Every written form is one the libraries use, read from the
harvest of 2026-12-26."""
import pytest

from app.plugins.internetculturale import card, dates, describe

P = "\ufffd\ufffd"                                     # one character the origin lost


@pytest.mark.parametrize("line, name, said", [
    ("'titolo uniforme:' Crazy Joe", "titolo uniforme", "Crazy Joe"),
    ("'fa parte di: ' La *Teodora {FR0084}", "fa parte di", "La *Teodora {FR0084}"),
    ('"comprende:" I. Liber Cabbalae', "comprende", "I. Liber Cabbalae"),
    ("'titolo uniforme' *Sancta Maria", "titolo uniforme", "*Sancta Maria"),
    ("[consistenza] 1(1889)-9(1903)", "consistenza", "1(1889)-9(1903)"),
    ("Descrizione basata su: A. 5, n. 1", "descrizione basata su", "A. 5, n. 1"),
    ('"San Francesco" musical', None, '"San Francesco" musical'),
    ("[Aereo italiano in partenza]", None, "[Aereo italiano in partenza]"), ("Settimanale", None, "Settimanale"),
])
def test_a_statement_says_what_it_is_in_its_label(line, name, said):
    assert describe.label(line) == (name, said)


def test_a_relation_is_another_title_or_a_link_by_its_label():
    got = describe.relations("images", [
        "'titolo uniforme:' L'uomo della Grande Muraglia", "The Great Wall", "The Great Wall",
        "'continua con:' Interauto : rivista {CFI0351259}", "'incipit testuale:' Tantum ergo",
        "'fa parte di:' Album {X1}", "'comprende:' Foglio 1 {X2}", "'URL:' https://example.org/x"])
    assert got == {"titles": ["L'uomo della Grande Muraglia", "The Great Wall"], "incipit": ["Tantum ergo"],
                   "related": [{"relation": "continua con", "title": "Interauto : rivista", "id": "CFI0351259"}]}
    folder = "MS.GRANDI.89 ; Lettere 219 di vari a Guido Grandi"
    assert describe.relations("manuscripts", [folder]) == {
        "titles": [], "incipit": [], "related": [{"relation": None, "title": folder, "id": None}]}


@pytest.mark.parametrize("line, title", [
    ('"fa parte di:" Codice {A1}', "Codice"), ("'fa parte di: ' *4 Litanie {FR0084-07A04_08ad}", "4 Litanie"),
    ("'fa parte di :' Omnes quae extant", "Omnes quae extant")])
def test_a_part_names_its_whole_in_every_spelling(line, title):
    assert [b["title"] for b in card.part_of("a", "T", [], {"bib": [{"dc:relation": [line]}]}, {})] == [title]


@pytest.mark.parametrize("said, kept", [
    ("[S.l. : s.n.]", ""), ("[S. l. : s. n.", ""), (".", ""), ("s.l. : s.d.", ""),
    ("Taranto : [s. n.]", "Taranto"), ("[S.l. : s.n.] ; Roma : Rotolito", "Roma : Rotolito"),
    ("[S.l. : s.n., dopo il 1939] ; Roma : Artero", "[dopo il 1939] ; Roma : Artero"),
    ("Suzzara : [s.n.] ; Tip. Giovanazzi", "Suzzara ; Tip. Giovanazzi"), (": Copia, 17/s", "Copia, 17/s"),
    ("s.l. : CHRYSALIS RECORDS", "CHRYSALIS RECORDS"), ("[Milano] : Rizzoli.", "[Milano] : Rizzoli."),
    ("Bologna : BONGIOVANNI, 199.", "Bologna : BONGIOVANNI, 199."), ("Roma : L. S.N.I.A.", "Roma : L. S.N.I.A."),
])
def test_no_place_and_no_publisher_are_no_words(said, kept):
    assert describe.published(said) == kept


def test_what_a_library_holds_of_a_run_is_no_description():
    said = ["Settimanale", "[consistenza] 1(1889)", "[numerazione] A. 1 (1889)-", "'impronta:' a.o. (3) 1723",
            "cartaceo, 580x420mm", "Il nano", "Personaggi e interpreti: Tosca", "[Al centro] il re"]
    assert describe.about("Il nano", said) == ["Settimanale", "Personaggi e interpreti: Tosca", "[Al centro] il re"]


@pytest.mark.parametrize("said, years", [
    ("[numerazione] A. 1, n. 1 (1 gen. 1882)-a. 4, n. 52 (30 dic. 1885)", "1882-1885"),
    ("[numerazione] A. 1, n. 1 (10 giu. 1895)- ", "1895-"), ("[numerazione] -a. 1, n. 111 (30 apr. 1870)", "-1870"),
    ("[numerazione] A. 1 (1889)", "1889"), ("[numerazione] A. 1, n. 1580", None), ("[consistenza] 1(1889)", None),
])
def test_a_periodicals_run_is_read_from_its_numbering(said, years):
    assert describe._run_of([said]) == years


def _extra(**kw):
    x = {"level": "m", "kind": "books", "people": [], "part_of": [], "other_titles": [], "incipit": [], "places": [],
         "collection": None, "holder": None, "library": "Biblioteca X"}
    return x | kw


def _text(title, extra, subjects=(), date=None, **bib):
    return describe.text(title, extra, list(subjects), date, {"bib": [{f"dc:{k}": v for k, v in bib.items()}]}, {})


def test_an_article_is_found_by_its_year_and_an_issue_by_its_periodicals_run():
    of = [{"title": "Annali di medicina", "year": 1838, "issue": "A. 23", "id": "E1"}]
    assert _text("Sul trismo", _extra(level="a", part_of=of), date="1838").split("\n") == [
        "Sul trismo", "Fa parte di: Annali di medicina", "Data: 1838", "Biblioteca: Biblioteca X"]
    one, two = (_text("Il nano", _extra(level="s", part_of=of), date=d, description=[
        "[numerazione] A. 1 (1902)-a. 3 (1904)"]) for d in ("1902", "1903"))
    assert one == two == "Il nano\nData: 1902-1904\nBiblioteca: Biblioteca X", "a title's issues have one text"


def test_a_subject_is_its_words_without_the_dewey_number():
    got = _text("Torino nera", _extra(), ["791.430945 - CINEMA. Italia", "945.755102", "1950-1959"])
    assert "Soggetti: CINEMA. Italia ; 1950-1959" in got.split("\n")
    assert describe.places(["Brema", "4108", "IT", "it", "Re"]) == ["Brema"]


def test_a_record_without_a_title_is_given_one_in_brackets():
    ferrucci = [card.person(t, "creator") for t in ("Cardella Giuseppe", "Ferrucci Michele", "Terzo Nome")]
    assert describe.supplied_title(_extra(people=ferrucci), ["12/06/1854"]) == \
        "[Cardella Giuseppe ; Ferrucci Michele, 12/06/1854]"
    track = _extra(people=[card.person("Anonimo", "creator")], part_of=[{"title": "Birmanie", "id": None}])
    assert describe.supplied_title(track, ["1989"]) == "[Birmanie, 1989]"
    assert describe.supplied_title(_extra(), ["1989"]) == "", "a date alone names nothing"


@pytest.mark.parametrize("came, read", [
    (f"{P}La {P}fisica di Star Trek", "La fisica di Star Trek"),
    (f"{P}L'{P}ultima estate", "L'ultima estate"), (f"{P}The {P}Persian rev{P}yat", "The Persian rev\ufffdyat"),
    (f"{P}1: Prosp. Farinacii ... {P}Praxis", "1: Prosp. Farinacii ... Praxis"),
    (f"in sechs B{P}cher", "in sechs B\ufffdcher"), (f"{P}tienne", "\ufffdtienne"),
])
def test_the_marks_florence_lost_go_and_a_lost_letter_is_not_guessed(came, read):
    assert card.title_of(came) == read


@pytest.mark.parametrize("came, read", [
    (r"Tip. Garramone, \1911!-1932", "Tip. Garramone, [1911]-1932"), ("MagÃ¬a naturale", "Magìa naturale"),
    ("hexÄ“konta prÅ?tos", "hexēkonta prÅ?tos"), ("Perché città «No!»", "Perché città «No!»"), ("ÅSTRÖM", "ÅSTRÖM"),
])
def test_the_catalogues_spellings_are_read(came, read):
    assert card.clean(came) == read


@pytest.mark.parametrize("text, span, date", [
    ("__/10/1828", "1828/1828", "1828-10"), ("23/__/1740", "1740/1740", "1740"),
    ("29/08/17XX", "1700/1799", None), ("12/__/18XX", "1800/1899", None),
    ("191976-2-3", "1976/1976", "1976-02-03"),
])
def test_a_date_with_a_part_unknown_or_a_century_twice(text, span, date):
    got = dates.read(text)
    assert (got.edtf, got.date) == (span, date)


def test_what_a_record_says_of_its_own_rights_is_kept():
    assert card.rights({"bib": [{"dc:rights": ["CC BY"]}]}, {"dc:rights": ["CC BY"], "oai:rights": ["Eredi Martini"]}) \
        == ["CC BY", "Eredi Martini"]
    assert card.rights({}, {}) == []


@pytest.mark.parametrize("word, level, kind", [
    ("monografia antica", "m", "books"), ("item", "m", "books"), ("manoscritto musicale", "m", "sheet-music"),
    ("teato a stampa", "s", "periodicals"), ("evento", "m", "not-stated")])
def test_a_type_word_of_one_library_has_its_kind(word, level, kind):
    assert card.kind(level, {}, {"dc:type": [word]})[0] == kind
