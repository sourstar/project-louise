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


def test_a_path_goes_on_into_an_extra_value_through_its_lists():
    """09 §9.3, amended 2026-12-12 (the Louvre's dates): `extra.<key>.<sub>`
    reads <sub> of every item; begin is the least year, end the greatest; a
    scalar path reads as it always did."""
    record = {"creators": ["Léonard de Vinci"], "extra": {
        "dateCreated": [{"startYear": 1503, "endYear": 1519, "text": "1e quart du XVIe siècle"},
                        {"startYear": -30, "endYear": 641, "text": "époque romaine"},
                        {"startYear": None, "text": ""}, "not a date", {"other": 1}],
        "displayDateCreated": "(1503 - 1519)", "one": {"startYear": "1600"},
        "nested": [{"a": [{"y": 7}, {"y": 9}]}, {"a": {"y": 3}}]}}
    fields = {"makers": ["creators"], "begin": "extra.dateCreated.startYear",
              "end": "extra.dateCreated.endYear", "date": "extra.dateCreated.text"}
    a = at.of_record(record, fields)
    assert (a.begin, a.end) == (-30, 1519)
    assert a.date == "1e quart du XVIe siècle; époque romaine", "a list of displays is joined"
    assert at._path(record, "extra.one.startYear") == ["1600"]
    assert at.of_record(record, fields | {"begin": "extra.one.startYear", "end": None}).begin == 1600
    assert at._path(record, "extra.nested.a.y") == [7, 9, 3]
    assert at._path(record, "extra.missing.y") == [] and at._path(record, "extra.dateCreated.none") == []
    assert at.of_record(record, fields | {"begin": "extra.missing.y", "end": "extra.missing.y"}).begin is None
    stated = at.of_record({"extra": {"d": [{"s": 0, "e": 0}]}},
                          {"makers": [], "begin": "extra.d.s", "end": "extra.d.e", "date": None})
    assert (stated.begin, stated.end) == (None, None), "0 and 0 state no date, read through a list too"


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


# --- version 2: the object kind and material against the record (operator, 2026-12-07, "A";
# app/hold/object_check.py). The describer's own words on campaign 1's objects.

def rec(objects=(), medium="") -> at.Attribution:
    return at.Attribution((), None, None, "", tuple(objects), medium)


@pytest.mark.parametrize("text, objects", [
    ("They appear to be paired items, possibly from a belt or harness, designed for wear.",
     ("Shoe Buckles", "Shoe buckles")),
    ("The image displays two identical oval-shaped brooches positioned side by side.", ("Shoe Buckles",)),
    ("This image shows a circular, shallow dish or tray viewed from directly above.", ("Shield (Dhàl)",)),
    ("The object appears to be a decorative plate or disc, possibly made of metal.",
     ("War hat (Jingasa) with storage bag",)),
    ("The image shows two small, ornate miniature furniture pieces placed side by side.",
     ("Shoes", "Hammam Shoes")),
    ("The image shows a single glass goblet or stemmed drinking vessel.", ("Vase",)),
])
def test_an_object_the_record_names_otherwise_disagrees(text, objects):
    assert [k for k, _ in said(text, rec(objects))] and {k for k, _ in said(text, rec(objects))} == {"object"}


@pytest.mark.parametrize("text, objects", [
    ("This image shows a single, ornate glass pedestal bowl or compote.", ("Tazza",)),
    ("This image shows a single, ornate glass goblet or chalice.", ("Standing cup",)),
    ("The image shows a seated figure resembling a shield bearer.", ("Figure",)),     # no listed kind
    ("The image shows a pair of shoe buckles.", ("Shoe Buckles",)),
    ("It depicts a colorful coat of arms featuring a shield.", ("Presentation smallsword",)),
    # what the work shows is not what it is (Architecture's B3)
    ("The image shows a man holding a sword.", ("Dish",)),
    ("The image depicts a woman wearing a hat.", ("Bowl",)),
    ("The image shows a bowl with a sword painted on it.", ("Bowl",)),
])
def test_an_object_of_the_records_kind_or_of_no_listed_kind_agrees(text, objects):
    assert said(text, rec(objects)) == []


@pytest.mark.parametrize("text, medium", [
    ("It appears to be made of ceramic or terracotta, with a matte surface.", "Schist with objects of copper"),
    ("This image shows a single, spherical ceramic object resting on a surface.", "Schist"),
    ("The material appears to be dark stone — possibly basalt or similar volcanic rock — with a matte face.",
     "Schist"),
    ("The chair is constructed entirely of dark-stained wood, likely walnut or a similar hardwood, with a "
     "smooth finish.", "Cherry, ash"),
    ("It is made of gilded copper.", "Copper alloy with copper and silver inlay"),
    # every cue alone (Architecture's B1, 2026-12-07)
    ("The buckle is made of brass.", "Steel"),
    ("The buckle is made from brass.", "Steel"),
    ("It is carved from marble.", "Schist"),
    ("It is carved out of marble.", "Schist"),
    ("It is cast in bronze.", "Wood"),
    ("It is crafted from oak.", "Porcelain"),
    ("It is fashioned from ivory.", "Glass"),
    ("It is sculpted from marble.", "Bronze"),
    ("It is constructed of mahogany.", "Steel"),
    ("It is formed of clay.", "Bronze"),
    ("The bowl appears to be porcelain.", "Jade (nephrite)"),
    ("The bowl is likely porcelain.", "Jade (nephrite)"),
    ("This is a porcelain object.", "Jade (nephrite)"),
    ("A gilt bronze statue.", "Bronze"),
])
def test_a_material_the_medium_contradicts_disagrees(text, medium):
    assert {k for k, _ in said(text, rec(medium=medium))} == {"material"}


@pytest.mark.parametrize("text, medium", [
    ("The object appears to be made of metal, likely bronze or brass, with a golden surface.", "Brass with pigment"),
    ("It is made of stone, likely sandstone or limestone, given its texture.", "Limestone"),
    ("Metal components are primarily silver-toned.", "Steel, wood (walnut)"),
    ("Above each glass panel is an ornate, carved wooden tracery.", "Oak, pine"),        # a part, not the work
    ("There is what appears to be a stone ledge or architectural element.", "Rosewood"),  # depicted
    ("It is made of wood, likely walnut.", "Oil on canvas"),                              # a flat work
    ("The fabric is possibly silk or brocade.", "Metal wrapped thread; brocaded"),        # textiles unchecked
    ("The figure is likely bronze.", "Copper alloy"),
    ("It is made of gilt bronze.", "Gilt bronze"),
    # gilding said of a part is not what the work is made of (Architecture's B2)
    ("A porcelain vase with a gilded rim.", "Hard-paste porcelain, enamel"),
    ("The bowl has gilded decoration on the rim.", "Porcelain painted with cobalt blue"),
    ("The statue has significant areas of gilding.", "Copper alloy"),
    # what a medium word covers
    ("It is made of porcelain.", "Bone china"),
    ("It is made of soapstone.", "Steatite"),
    ("It is made of terra-cotta.", "Terracotta"),
])
def test_a_material_the_medium_names_or_covers_or_that_is_not_the_works_agrees(text, medium):
    assert said(text, rec(medium=medium)) == []


def test_a_version_1_record_checks_neither_and_its_fields_key_is_as_it_was():
    text = "This image shows a ceramic bowl."
    assert said(text, NOBODY) == []
    assert at.as_fields(UGOLINO) == (("makers", ["Jean-Baptiste Carpeaux"]), ("begin", 1865), ("end", 1867),
                                     ("date", "1865–67"))
    two = rec(("Cup",), "Porcelain")
    assert at.of_fields(at.as_fields(two)) == two


def test_the_record_paths_read_the_objects_names_and_medium_and_the_prompt_states_them():
    record = {"title": "Shoe buckles", "creators": [],
              "extra": {"objectName": "Shoe Buckles", "classification": "", "medium": "metal, paste"}}
    a = at.of_record(record, {"makers": ["creators"], "begin": None, "end": None, "date": None,
                              "object": ["extra.objectName", "title", "extra.classification"],
                              "medium": "extra.medium"})
    assert a.objects == ("Shoe Buckles", "Shoe buckles") and a.medium == "metal, paste"
    ds = at.disagreements("The image displays two brooches.", a)
    assert "Object: Shoe Buckles; Shoe buckles\nMedium: metal, paste" in at.record_lines(a)
    assert at.disagreement_lines(ds) == "- brooches names an object the record does not state."
    assert at.cut("The image displays two brooches. They are bright.", ds)[0] == "They are bright."


def test_version_2s_rules_are_frozen():
    """Architecture's B4: app/hold/object_check.py — its lists, patterns and
    functions — is what check version 2 is; a change of a rule is a new
    version."""
    from app.hold import object_check
    assert object_check.rules_digest() == object_check.DIGESTS[at.VERSION], \
        ("app/hold/object_check.py changed: a rule changed, bump attribution.VERSION and pin its "
         "digest; no rule changed (a comment), re-pin the digest in review")


def test_a_rule_in_a_function_moves_the_digest(tmp_path, monkeypatch):
    """The digest covers the functions, not only the tables: the "-ing" stop of
    `objects` is a rule (2026-12-07, review of 81762f95)."""
    from pathlib import Path
    from app.hold import object_check
    src = Path(object_check.__file__).read_text(encoding="utf-8")
    assert "def objects(" in src
    moved = tmp_path / "object_check.py"
    moved.write_text(src.replace("def objects(", "def objects_(", 1), encoding="utf-8")
    monkeypatch.setattr(object_check, "__file__", str(moved))
    assert object_check.rules_digest() != object_check.DIGESTS[at.VERSION]
    moved.write_text(src.replace("\nDIGESTS:", "\nDIGESTS:  ", 1), encoding="utf-8")
    assert object_check.rules_digest() == object_check.DIGESTS[at.VERSION], "the pin itself is left out"



# --- version 3 (operator, 2026-12-07, "Run unattended"): campaign 2's misses and false alarms

@pytest.mark.parametrize("text, medium", [
    ("Each key has a white head (possibly ivory, bone, or plastic).", "Wood, various materials"),   # open
    ("The rows are possibly mother-of-pearl or plastic.", "Wood, maple, spruce, abalone, ebony"),   # abalone
    ("Several key cups with flat, possibly ivory or bone pads underneath.", "Silver-plated brass"),  # a part
    ("It is likely made of pewter or a similar alloy.", "Lead; pierced at the top."),
    ("The fabric is possibly silk.", "Metal wrapped thread; brocaded"),            # threads, not the ground
])
def test_campaign_2s_false_alarms_agree(text, medium):
    assert said(text, rec(medium=medium)) == []


@pytest.mark.parametrize("text, medium", [
    ("The material has a woven appearance, suggesting it may be cotton or a similar natural fiber.", "Silk"),
    ("The fabric is likely linen.", "Silk"),
    ("The strands appear to be natural plant fibers.", "Camelid hair"),
    ("It is likely papyrus.", "Pottery fragment with ink inscription"),
    ("It is possibly ceramic or stone.", "Mud"),
    ("The object appears to be a fragment of stone or rock.", "Stucco; carved"),
    ("It appears to be made of stone.", "Shell"),
    ("It is made of glazed brick or fired clay.", "Limestone, paint (mostly modern)"),
    ("The soundboard is possibly spruce.", "Cypress, boxwood, paint, leather, fir"),
    ("The print is likely an etching.", "Wood engraving"),
    ("It may be an etching or aquatint.", "Mezzotint on chine collé"),
])
def test_campaign_2s_record_contradictions_disagree(text, medium):
    assert {k for k, _ in said(text, rec(medium=medium))} == {"material"}


@pytest.mark.parametrize("text, medium", [
    ("This is likely a bronze sculpture of a horse.", "Marble"),
    ("It appears to be a marble statue.", "Bronze"),
    ("It is likely a terracotta vessel.", "Bronze"),
    ("This is likely carved wood figurine.", "Limestone"),
    ("It is possibly ivory or bone figurine.", "Wood"),
])
def test_a_material_said_of_the_work_by_its_noun_is_not_a_parts(text, medium):
    """Architecture's review of #1286: version 3's part rule read the noun
    that names the work ("a bronze sculpture") as a part, and silenced the
    plainest contradictions version 2 flagged."""
    assert {k for k, _ in said(text, rec(medium=medium))} == {"material"}


@pytest.mark.parametrize("text, medium", [
    ("The print is likely an engraving.", "Wood engraving"),
    ("It is likely a lithograph.", "Commercial color lithograph"),
    ("It may be an etching or aquatint.", "Etching and aquatint"),
    ("It is likely an etching.", "Oil on canvas"),                     # the medium names no technique
    # the Met's own words for a chromolithograph (Architecture's review of #1286)
    ("It is likely a chromolithograph.", "Lithograph printed in colors"),
    ("It is likely a chromolithograph.", "Lithograph printed in five colors; second state"),
])
def test_a_technique_the_medium_names_or_covers_agrees(text, medium):
    assert said(text, rec(medium=medium)) == []


@pytest.mark.parametrize("medium", ["Lithograph, hand-colored", "Lithograph", "Etching printed in colors"])
def test_colours_added_by_hand_or_another_technique_are_not_a_chromolithograph(medium):
    assert {k for k, _ in said("It is likely a chromolithograph.", rec(medium=medium))} == {"material"}


@pytest.mark.parametrize("text, objects", [
    ("This image shows a single object: a harpsichord, viewed from a three-quarter angle.", ("Grand Piano",)),
    ("A fragment of pottery, likely from a vessel such as a bowl or cup.", ("Hydria fragment",)),
])
def test_campaign_2s_kinds_disagree(text, objects):
    assert {k for k, _ in said(text, rec(objects))} == {"object"}
