"""A description checked against the Met's record (app/plugins/met/agreement.py;
operator, 2026-12-07). The texts are the describer's own errors measured on
the ten masterpieces (/root/measure/met/ten-1206, rules)."""
from app.plugins.met import agreement as ag

NAMES = ag.Names.of(["Auguste Rodin", "Jean-Baptiste Carpeaux", "Rembrandt (Rembrandt van Rijn)",
                     "Pieter Bruegel the Elder", "Antonio Canova", "Johannes Vermeer",
                     "Rose, Thomas"])

UGOLINO = {"objectID": 204812, "artistDisplayName": "Jean-Baptiste Carpeaux",
           "constituents": [{"name": "Jean-Baptiste Carpeaux", "role": "Artist"}],
           "objectBeginDate": 1865, "objectEndDate": 1867, "medium": "Marble",
           "classification": "Sculpture"}
BRUEGEL = {"objectID": 435809, "artistDisplayName": "Pieter Bruegel the Elder",
           "constituents": [{"name": "Pieter Bruegel the Elder", "role": "Artist"}],
           "objectBeginDate": 1565, "objectEndDate": 1565, "medium": "Oil on wood",
           "classification": "Paintings"}
REMBRANDT = {"objectID": 437394, "artistDisplayName": "Rembrandt (Rembrandt van Rijn)",
             "constituents": [{"name": "Rembrandt (Rembrandt van Rijn)", "role": "Artist"}],
             "objectBeginDate": 1653, "objectEndDate": 1653, "medium": "Oil on canvas",
             "classification": "Paintings"}


def test_a_wrong_signature_becomes_signed_with_the_artists_name():
    t = ("A man sits on a rock. The base is inscribed “A. Rodin / 1884”. "
         "Four boys cling to him.")
    c = ag.correct(t, UGOLINO, NAMES)
    assert c.text == "A man sits on a rock. It is signed with the artist's name. Four boys cling to him."
    assert [ch.rule for ch in c.changes] == ["names"]


def test_the_records_own_artist_in_any_form_is_kept():
    t = 'The base is signed "Bte Carpeaux / Rome 1865". Carpeaux carved it.'
    assert ag.correct(t, UGOLINO, ag.Names.of(["Jean-Baptiste Carpeaux"])).changes == ()
    t2 = 'The canvas is signed "Rembrandt f. / 1653" on the bust.'
    assert ag.correct(t2, REMBRANDT, NAMES).changes == ()


def test_a_surname_that_is_a_common_word_outside_a_quotation_is_not_a_name():
    t = "A rose lies on the table. The Rose garden is behind."
    assert ag.correct(t, BRUEGEL, NAMES).changes == ()


def test_a_year_outside_the_records_dates_removes_its_sentence():
    c = ag.correct('The plinth reads "1884". The marble is white.', UGOLINO, ag.Names.of([]))
    assert c.text == "The marble is white."
    assert c.changes[0].rule == "dates"
    assert ag.correct('It reads "1866".', UGOLINO, ag.Names.of([])).changes == ()


def test_a_material_of_the_work_that_the_medium_contradicts():
    names = ag.Names.of([])
    c = ag.correct("The sculpture is carved from bronze. The boys are thin.", UGOLINO, names)
    assert c.text == "The boys are thin." and c.changes[0].rule == "materials"
    assert ag.correct("A white marble sculpture of five figures.", UGOLINO, names).changes == ()


def test_on_a_flat_work_only_the_support_is_checked():
    names = ag.Names.of([])
    c = ag.correct("It is oil on canvas. A man carries a pewter jug and a silver box.", BRUEGEL, names)
    assert c.text == "A man carries a pewter jug and a silver box."
    assert c.changes[0].rule == "materials"
    assert ag.correct("The panel shows a harvest.", BRUEGEL, names).changes == ()


def test_the_type_the_classification_contradicts_becomes_work():
    c = ag.correct("This painting shows five figures.", UGOLINO, ag.Names.of([]))
    assert c.text == "This work shows five figures." and c.changes[0].rule == "type"
    assert ag.correct("This sculpture shows five figures.", UGOLINO, ag.Names.of([])).changes == ()


def test_sentences_do_not_split_at_initials_quotations_or_abbreviations():
    t = 'It reads "A. Rodin. 1884." Made c. 1865. Next line\nOther.'
    spans = [t[a:b] for a, b in ag.sentences(t)]
    assert spans == ['It reads "A. Rodin. 1884."', "Made c. 1865.", "Next line", "Other."]


def test_a_record_with_no_dates_medium_or_artist_changes_nothing():
    t = 'It is made of bronze. It reads "1999". This painting.'
    assert ag.correct(t, {"objectID": 1}, ag.Names.of([])).changes == ()
