"""The attribution check (operator, 2026-12-06, "B"): a description's maker
and date against the source record's (app/hold/attribution.py)."""
from __future__ import annotations

import pytest

from app.hold import attribution as at

UGOLINO = at.Attribution(("Jean-Baptiste Carpeaux",), 1865, 1867, "1865–67")
ARISTOTLE = at.Attribution(("Rembrandt (Rembrandt van Rijn)",), 1653, 1653, "1653")
NOBODY = at.Attribution((), None, None, "")

# the two describers' own words on 2026-12-06's masterpieces (met:204812, met:437394)
QWEN4_UGOLINO = ('The group stands on a larger brown pedestal. On the front right side of this '
                 'marble base, there is a signature carved into the stone, which reads: "A. Cain". '
                 'The condition of the sculpture is good.')
OLD_UGOLINO = ("On the front-right corner of the octagonal base, there is faintly visible engraved "
               "text: “A. Rodin” followed by a signature-like mark beneath it.")
OLD_ARISTOTLE = ("- In the lower-left corner, near the base of the bust, there is a small, faint "
                 "inscription: “Rembrandt f.” — indicating the artist’s signature (f. = fecit, Latin "
                 "for “made this”).\n\nCondition: - The painting shows signs of age.")


def said(text: str, a: at.Attribution) -> list[tuple[str, str]]:
    return [(d.kind, d.said) for d in at.disagreements(text, a)]


def test_the_two_misread_signatures_disagree():
    assert said(QWEN4_UGOLINO, UGOLINO) == [("maker", '"A. Cain"')]
    assert said(OLD_UGOLINO, UGOLINO) == [("maker", "“A. Rodin”")]


def test_rembrandts_signature_and_its_gloss_agree():
    # "f." is fecit's formula; "made this" is a lowercase gloss, never a name
    assert said(OLD_ARISTOTLE, ARISTOTLE) == []


@pytest.mark.parametrize("text", [
    "It is signed “J.B. Carpeaux”.",
    "It is signed “JBC”.",
    "It is signed “Carp.” at the lower right.",
    "The monogram “J. B. C.” is cut into the base.",
    "A signature, “Rome 1866 JBte Carpeaux”, runs along the base.",
])
def test_signature_forms_that_can_be_the_maker_agree(text):
    assert said(text, UGOLINO) == []


@pytest.mark.parametrize("text, kind", [
    ("It is signed “A. C.”.", "maker"),
    ("A sculpture by Auguste Rodin.", "maker"),
    ("It was carved by Antoine-Louis Barye.", "maker"),
    ("The sculptor Auguste Rodin modelled it.", "maker"),
])
def test_a_maker_the_record_does_not_state_disagrees(text, kind):
    assert [k for k, _ in said(text, UGOLINO)] == [kind]


def test_quotes_that_are_not_signatures_are_never_checked():
    assert said("The title reads “Paris 1900”.", UGOLINO) == []
    assert said("A banner reads “Long live the King”.", UGOLINO) == []
    assert said("It reads “A. Cain”.", UGOLINO) == []           # no signature cue: plain text
    assert said("The caption, “Rodin”, is printed below; it is signed elsewhere.", UGOLINO) == []


def test_a_subject_named_without_an_authorship_phrase_is_not_a_maker():
    assert said("A bust of Homer stands beside the figure.", ARISTOTLE) == []
    assert said("The artist's signature is not visible.", ARISTOTLE) == []


@pytest.mark.parametrize("text, n", [
    ("A painting by Rembrandt, dated 1653.", 0),
    ("A painting by Rembrandt, from 1660.", 1),
    ("A work of the 1650s.", 0),
    ("A work of the 1660s.", 1),
    ("A 17th-century painting.", 0),
    ("A seventeenth century painting.", 0),
    ("An 18th-century painting.", 1),
    ("The canvas is about 1200 mm wide.", 0),     # a measure, not a year
    ("It is signed “Rembrandt f. 1653”.", 0),
    ("It is signed “Rembrandt f. 1663”.", 1),
    ("It is dated “1653”.", 0),
    ("A letter in the picture reads “1789”.", 0),   # text in the image, not the work's date
])
def test_dates_against_the_records_range(text, n):
    assert len([k for k, _ in said(text, ARISTOTLE) if k == "date"]) == n


def test_dates_before_the_era():
    vase = at.Attribution((), -530, -520, "ca. 530–520 B.C.")
    assert said("A sixth century BC vase.", vase) == []
    assert said("Made in 500 BC.", vase) == [("date", "500 BC")]


def test_what_the_record_does_not_state_is_never_contradicted():
    assert said("A painting by Rembrandt, dated 1700, signed “Hals”.", NOBODY) == []


def test_the_cut_removes_only_the_sentences_that_disagree():
    text, removed = at.cut(QWEN4_UGOLINO, at.disagreements(QWEN4_UGOLINO, UGOLINO))
    assert removed == ['On the front right side of this marble base, there is a signature carved '
                       'into the stone, which reads: "A. Cain".']
    assert text == ("The group stands on a larger brown pedestal. The condition of the sculpture "
                    "is good.")


def test_sentences_hold_quoted_full_stops_and_abbreviations():
    spans = at.sentences("It is signed “Rembrandt f.” here. It is c. 1650 (f. = fecit). End")
    assert len(spans) == 3


def test_the_record_read_by_the_methods_fields():
    record = {"creators": ["Jean-Baptiste Carpeaux"], "date": "1865",
              "extra": {"artistDisplayName": "Jean-Baptiste Carpeaux", "objectBeginDate": 1865,
                        "objectEndDate": 1867, "objectDate": "1865–67"}}
    fields = {"makers": ["creators", "extra.artistDisplayName"], "begin": "extra.objectBeginDate",
              "end": "extra.objectEndDate", "date": "extra.objectDate"}
    assert at.of_record(record, fields) == UGOLINO
    assert at.of_fields(at.as_fields(UGOLINO)) == UGOLINO
    assert at.of_record(record, at.DEFAULT_FIELDS) == at.Attribution(
        ("Jean-Baptiste Carpeaux",), 1865, 1865, "1865")


def test_the_correction_prompt_names_the_record_and_what_disagrees():
    ds = at.disagreements(QWEN4_UGOLINO, UGOLINO)
    p = at.correction_prompt("Record:\n{record}\nDisagrees:\n{disagreements}\n", UGOLINO, ds)
    assert p == ('Record:\nMade by: Jean-Baptiste Carpeaux\nDate: 1865–67\nDisagrees:\n'
                 '- "A. Cain" names a maker the record does not state.\n')


def test_what_the_record_states_as_no_one_and_no_date_is_neither():
    """The Met's API: an anonymous maker by name, an unknown date as 0 and 0."""
    fields = {"makers": ["creators", "extra.artistDisplayName"], "begin": "extra.objectBeginDate",
              "end": "extra.objectEndDate", "date": "extra.objectDate"}
    record = {"creators": ["Unidentified artist"],
              "extra": {"artistDisplayName": "Anonymous, British, 18th century",
                        "objectBeginDate": 0, "objectEndDate": 0, "objectDate": ""}}
    a = at.of_record(record, fields)
    assert a == NOBODY
    assert said("A sampler signed “Mary Smith” and dated 1789.", a) == []
    # a range across the era keeps its 0
    span = {"extra": {"objectBeginDate": -100, "objectEndDate": 0}}
    assert (at.of_record(span, fields).begin, at.of_record(span, fields).end) == (-100, 0)
