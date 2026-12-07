"""A statement checked against its property's own constraints, read from our
wikidata collection's records (tools/measure/wikidata_constraints.py;
München, 2026-12-01, the operator's "A"): the Italian book's P570 → Milano,
P106 → "80 years old", P1344 → a town, P577 on people — each dropped, never
repaired; what cannot be checked is unchecked, never dropped."""
from __future__ import annotations

import pytest

from tools.measure import wikidata_constraints as wc


def _item(q):
    return {"mainsnak": {"datavalue": {"value": {"id": q}}}, "rank": "normal"}


def _claims(**by):
    return {"claims": {pid: [_item(q) for q in qs] for pid, qs in by.items()}}


def _type(kind, classes, rel=wc.REL_INSTANCE, exceptions=(), rank="normal"):
    quals = {wc.CLASS: [{"datavalue": {"value": {"id": c}}} for c in classes],
             wc.RELATION: [{"datavalue": {"value": {"id": rel}}}]}
    if exceptions:
        quals[wc.EXCEPTIONS] = [{"datavalue": {"value": {"id": e}}} for e in exceptions]
    return {"mainsnak": {"datavalue": {"value": {"id": kind}}}, "qualifiers": quals, "rank": rank}


def _prop(datatype, *constraints):
    return {"datatype": datatype, "claims": {wc.CONSTRAINT: list(constraints)}}


HUMAN, OCCUPATION, EVENT, WORK, GEO = "Q5", "Q12737077", "Q1656682", "Q386724", "Q2221906"
ENTITIES = {
    "P570": _prop("time", _type(wc.SUBJECT_TYPE, [HUMAN])),
    "P106": _prop("wikibase-item", _type(wc.VALUE_TYPE, [OCCUPATION]), _type(wc.SUBJECT_TYPE, [HUMAN])),
    "P1344": _prop("wikibase-item", _type(wc.VALUE_TYPE, [EVENT])),
    "P577": _prop("time", _type(wc.SUBJECT_TYPE, [WORK], rel=wc.REL_EITHER)),
    "P19": _prop("wikibase-item", _type(wc.VALUE_TYPE, [GEO]), _type(wc.SUBJECT_TYPE, [HUMAN], exceptions=["Q99"]),
                 _type(wc.SUBJECT_TYPE, ["Q777"], rank="deprecated")),
    "P1476": _prop("monolingualtext"),
    "P1082": _prop("quantity"),
    "Q1": _claims(P31=[HUMAN]),                       # a person
    "Q490": _claims(P31=["Q515"]),                    # Milano, a city
    "Q515": _claims(P279=["Q486972"]),                # city ⊂ human settlement
    "Q486972": _claims(P279=[GEO]),                   # human settlement ⊂ geographic location
    GEO: _claims(),
    HUMAN: _claims(),
    "Q99": _claims(P31=["Q4167836"]),                 # an exception to P19's subject type
    "Q4167836": _claims(),
}


@pytest.fixture
def check():
    return wc.Checker(lambda eid: ENTITIES.get(eid)).check


@pytest.mark.parametrize("pid, subject, obj, value, kind", [
    ("P570", "Q1", "Q490", None, "datatype"),            # date of death → Milano
    ("P106", "Q1", None, "80 years old", "datatype"),    # occupation → a literal
    ("P1344", "Q1", "Q490", None, "value type"),         # participant in → a town
    ("P577", "Q1", None, "1850", "subject type"),        # publication date on a person
    ("P570", "Q1", None, "the morning", "datatype"),     # a date that is none
    ("P1082", "Q490", None, "many", "datatype"),         # a quantity with no number
    ("P1476", "Q1", "Q490", None, "datatype"),           # a title given as an item
])
def test_the_italian_books_wrong_statements_are_dropped_with_their_reason(check, pid, subject, obj, value, kind):
    v = check(pid, subject=subject, obj=obj, has_object=obj is not None, value=value)
    assert v.ok is False and v.word == "dropped"
    assert wc.kind_of_reason(v.why[0]) == kind, v.why


def test_a_right_statement_passes_through_the_class_chain(check):
    v = check("P19", subject="Q1", obj="Q490", has_object=True)
    assert v.ok is True, v.why                                  # Milano: city ⊂ settlement ⊂ location
    assert check("P570", subject="Q1", obj=None, has_object=False, value="1809").ok is True
    assert check("P570", subject="Q1", obj=None, has_object=False, value="XII secolo").ok is True


def test_what_cannot_be_checked_is_unchecked_never_dropped(check):
    assert check("P19", subject="Q1", obj=None, has_object=True).word == "unchecked", "value not linked"
    assert check("P19", subject=None, obj="Q490", has_object=True).word == "unchecked", "subject not linked"
    assert check("P9999", subject="Q1", obj="Q490", has_object=True).why == ["P9999's record is not held"]
    assert check(None, subject="Q1", obj="Q490", has_object=True).why == ["the property is not known"]


def test_an_exception_passes_and_a_deprecated_constraint_is_none(check):
    assert check("P19", subject="Q99", obj="Q490", has_object=True).ok is True


def test_a_walk_cut_short_or_through_a_class_not_held_is_unchecked():
    entities = dict(ENTITIES, Q486972=None)                     # a class this node does not hold
    v = wc.Checker(lambda eid: entities.get(eid)).check("P19", subject="Q1", obj="Q490", has_object=True)
    assert v.word == "unchecked"
    v = wc.Checker(lambda eid: ENTITIES.get(eid), max_classes=1).check("P19", subject="Q1", obj="Q490",
                                                                       has_object=True)
    assert v.word == "unchecked"


def test_each_entity_is_read_once():
    reads = []
    c = wc.Checker(lambda eid: reads.append(eid) or ENTITIES.get(eid))
    for _ in range(3):
        c.check("P19", subject="Q1", obj="Q490", has_object=True)
    assert len(reads) == len(set(reads))


# ---- PROPERTY MATCHING (2026-12-03): the type constraints alone, the inverse ---

def test_type_fit_judges_the_ends_both_ways_and_says_what_is_not_linked():
    c = wc.Checker(lambda eid: ENTITIES.get(eid))
    assert c.type_fit("P19", subject="Q1", obj="Q490", has_object=True).ok is True
    back = c.type_fit("P19", subject="Q490", obj="Q1", has_object=True)
    assert back.ok is False and any(w.startswith("subject type") for w in back.why) \
        and any(w.startswith("value type") for w in back.why)
    assert c.type_fit("P19", subject="Q1", obj=None, has_object=True).ok is None, "an end not linked: unchecked"
    assert c.type_fit("P9999", subject="Q1", obj="Q490", has_object=True).ok is None, "a record not held"
    # the datatype is the check's, never the type filter's
    assert c.type_fit("P1082", subject="Q1", obj=None, has_object=False).ok is True
    assert c.check("P1082", subject="Q1", obj=None, has_object=False, value="centomila").ok is False


def test_the_inverse_label_and_datatype_are_the_property_records_own():
    ents = {"P36": {"datatype": "wikibase-item", "labels": {"en": {"value": "capital"}},
                    "claims": {wc.INVERSE: [{"mainsnak": {"datavalue": {"value": {"id": "P1376"}}}, "rank": "normal"}]}},
            "P1376": {"datatype": "wikibase-item", "labels": {"en": {"value": "capital of"}}}}
    c = wc.Checker(ents.get)
    assert c.inverse_of("P36") == "P1376" and c.inverse_of("P1376") is None and c.inverse_of("P0") is None
    assert c.label_of("P1376") == "capital of" and c.label_of("P0") is None
    assert c.datatype_of("P36") == "wikibase-item" and c.datatype_of("P0") is None


def test_a_class_walk_is_asked_once():
    c = wc.Checker(lambda eid: ENTITIES.get(eid))
    first = c.reaches("Q490", frozenset({GEO}), wc.REL_INSTANCE)
    n = c.reads
    assert first is True and n > 0
    assert c.reaches("Q490", frozenset({GEO}), wc.REL_INSTANCE) is True and c.reads == n, "memoized"


def test_a_walk_keeps_each_class_by_its_parents_and_whole_records_are_bounded(monkeypatch):
    """München, 2026-12-03: the #1175 retest OOM-killed at 8 GiB — every
    class of every linked item's closure was held as its whole record."""
    chain = {f"Q{i}": _claims(P279=[f"Q{i + 1}"]) for i in range(1000, 1100)}
    chain["Q1100"] = _claims()
    chain["Q7"] = _claims(P31=["Q1000"])
    c = wc.Checker(chain.get)
    assert c.reaches("Q7", frozenset({"Q1"}), wc.REL_INSTANCE) is False, "exhausted: no such class"
    assert c.held()["classes"] == 101 and c.held()["entities"] == 1, "the item's record; its classes by parents"
    monkeypatch.setattr(wc, "ENTITIES_HELD", 10)
    for i in range(1000, 1050):
        c.entity(f"Q{i}")
    assert c.held()["entities"] == 10, "the oldest whole records let go"
    assert c.reaches("Q7", frozenset({"Q1050"}), wc.REL_INSTANCE) is True, "the walk answers as before"
    assert c.entity("Q1049") == chain["Q1049"] and c.entity("Q1000") == chain["Q1000"], "a record let go is read again"


# ---- WHAT A PASS RESTED ON (München, 2026-12-03): P921 on «clero milanese», ---
# ---- P8324 on «Svizzeri» read "ok" with an empty why ------------------------

def _labelled(entities: dict, **names) -> dict:
    return {q: (dict(e, labels={"en": {"value": names[q]}}) if q in names and e is not None else e)
            for q, e in entities.items()}


def test_an_ok_names_the_class_path_each_type_constraint_passed_by():
    ents = _labelled(ENTITIES, Q490="Milan", Q515="city", Q486972="human settlement", Q1="Ann")
    v = wc.Checker(ents.get).check("P19", subject="Q1", obj="Q490", has_object=True)
    assert v.ok is True and v.why == []
    assert sorted(v.via) == [
        "subject type: Q1 (Ann) -P31-> Q5",
        "value type: Q490 (Milan) -P31-> Q515 (city) -P279-> Q486972 (human settlement) -P279-> Q2221906"]


def test_an_exception_says_it_is_one_and_an_item_that_is_the_class_says_itself():
    c = wc.Checker(ENTITIES.get)
    v = c.check("P19", subject="Q99", obj="Q490", has_object=True)
    assert v.ok is True and "subject type: Q99 is one of P19's exceptions" in v.via
    either = {"P9": _prop("wikibase-item", _type(wc.SUBJECT_TYPE, ["Q515"], rel=wc.REL_EITHER)), **ENTITIES}
    got = wc.Checker(either.get).type_fit("P9", subject="Q515", obj=None, has_object=False)
    assert got.ok is True and got.via == ["subject type: Q515, itself"]
    sub = {"P8": _prop("wikibase-item", _type(wc.SUBJECT_TYPE, [GEO], rel=wc.REL_SUBCLASS)), **ENTITIES}
    got = wc.Checker(sub.get).type_fit("P8", subject="Q515", obj=None, has_object=False)
    assert got.via == ["subject type: Q515 -P279-> Q486972 -P279-> Q2221906"]


def test_the_path_is_a_shortest_one():
    ents = {"P7": _prop("wikibase-item", _type(wc.SUBJECT_TYPE, ["Q9"])),
            "Q1": _claims(P31=["Q2", "Q3"]), "Q2": _claims(P279=["Q4"]), "Q4": _claims(P279=["Q9"]),
            "Q3": _claims(P279=["Q9"]), "Q9": _claims()}
    assert wc.Checker(ents.get).type_fit("P7", subject="Q1", obj=None, has_object=False).via == \
        ["subject type: Q1 -P31-> Q3 -P279-> Q9"]


def test_an_unknown_walk_is_never_an_ok_and_the_constraint_that_passed_still_says_how():
    """"ok" with an unknown does not exist: a walk cut short, or through a
    class not held, makes the verdict unchecked; `via` keeps what passed."""
    entities = dict(ENTITIES, Q486972=None)
    v = wc.Checker(entities.get).check("P19", subject="Q1", obj="Q490", has_object=True)
    assert v.ok is None and v.word == "unchecked"
    assert v.why == ["value type: Q490's classes not all held, or the walk cut short"]
    assert v.via == ["subject type: Q1 -P31-> Q5"]
    assert wc.Checker(entities.get).walk("Q490", frozenset({GEO}), wc.REL_INSTANCE) == (None, ())


def test_a_failed_walk_has_no_path_and_the_memo_keeps_the_path():
    c = wc.Checker(ENTITIES.get)
    assert c.walk("Q1", frozenset({GEO}), wc.REL_INSTANCE) == (False, ())
    first = c.walk("Q490", frozenset({GEO}), wc.REL_INSTANCE)
    n = c.reads
    assert first == (True, ("P31", "Q515", "Q486972", GEO))
    assert c.walk("Q490", frozenset({GEO}), wc.REL_INSTANCE) == first and c.reads == n


# ---- PROPERTY SCOPE (München, 2026-12-03: «Beltrame Cristiani assumed office»
# ---- → P580 "start time" kept as a main statement) ----------------------------

def _scope(*scopes):
    return {"mainsnak": {"datavalue": {"value": {"id": wc.SCOPE}}},
            "qualifiers": {wc.SCOPE_OF: [{"datavalue": {"value": {"id": q}}} for q in scopes]}, "rank": "normal"}


def test_a_qualifier_only_property_is_no_main_statement():
    ents = dict(ENTITIES, P580=_prop("time", _scope(wc.AS_QUALIFIER, wc.AS_REFERENCE)),
                P585=_prop("time", _scope(wc.AS_MAIN, wc.AS_QUALIFIER)), P1=_prop("time", _scope(wc.AS_QUALIFIER)))
    c = wc.Checker(ents.get)
    v = c.check("P580", subject="Q1", obj=None, has_object=False, value="1535")
    assert v.word == "dropped" and v.why == [("property scope: P580 is used only as a qualifier or a reference "
                                              "(P580's constraint)")]
    assert wc.kind_of_reason(v.why[0]) == "property scope"
    assert c.check("P1", subject="Q1", obj=None, has_object=False, value="1535").why == \
        ["property scope: P1 is used only as a qualifier (P1's constraint)"]
    assert c.check("P585", subject="Q1", obj=None, has_object=False, value="1535").ok is True, "a main value too"
    assert c.check("P570", subject="Q1", obj=None, has_object=False, value="1535").ok is True, "no scope stated"
    assert c.type_fit("P580", subject="Q1", obj=None, has_object=False).ok is False, "the pick's filter too"


# ---- what a property means and which way it reads (the operator, 2026-12-03, "I agree, do it") ----

def _named(entity: dict, en: str, description: str | None = None) -> dict:
    return {**entity, "labels": {"en": {"value": en}},
            **({"descriptions": {"en": {"value": description}}} if description else {})}


def _example(pid: str, subject: str, value: dict) -> dict:
    return {"mainsnak": {"datavalue": {"value": {"id": subject}}}, "rank": "normal",
            "qualifiers": {pid: [{"datavalue": {"value": value}}]}}


def test_a_property_s_text_says_which_way_it_reads_its_classes_and_wikidata_s_example():
    """#216 of the ab2e08de rerun: «per l'imperatore» stated as P1393 "proxy"
    the wrong way round. The text says the VALUE is the proxy, the one who acts."""
    proxy = _named(_prop("wikibase-item", _type(wc.SUBJECT_TYPE, [HUMAN]), _type(wc.VALUE_TYPE, [HUMAN, "Q43229"])),
                      "proxy", "person authorized to act for another")
    proxy["claims"][wc.EXAMPLE] = [_example("P1393", "Q1", {"id": "Q3"})]
    held = {"P1393": proxy, HUMAN: _named(_claims(), "human"), "Q43229": _named(_claims(), "organization"),
            "Q1": _named(_claims(P31=[HUMAN]), "Ludovico"), "Q3": _named(_claims(P31=[HUMAN]), "Galeazzo")}
    c = wc.Checker(lambda eid: held.get(eid))
    assert c.text_of("P1393") == {"reads": "SUBJECT → VALUE: the VALUE is person authorized to act for another",
                                  "subject": ["human"], "value": ["human", "organization"],
                                  "example": "Ludovico → Galeazzo"}
    reads = c.reads
    assert c.text_of("P1393") is c.text_of("P1393") and c.reads == reads, "read once per property"
    assert c.text_of("P404") == {}, "a property not held tells nothing"
    assert c.held()["entities"] <= 2, "a class or an example's end is read as the walk reads a class, not kept whole"


@pytest.mark.parametrize("description, reads", [
    # a sentence about the subject says both ends itself: kept as written
    ("subject currently or formerly holds the object position or public office",
     "SUBJECT → VALUE: subject currently or formerly holds the object position or public office"),
    ("the subject has the object as their spouse (husband, wife, partner, etc.)",
     "SUBJECT → VALUE: the subject has the object as their spouse (husband, wife, partner, etc.)"),
    # a noun phrase describes the VALUE, and no word in it is replaced: P276's
    # "object" is the thing located, not the VALUE (#342, #548 of d34c673c)
    ("location of the object, structure or event",
     "SUBJECT → VALUE: the VALUE is location of the object, structure or event"),
    ("immediately prior item in a series of which the subject is a part",
     "SUBJECT → VALUE: the VALUE is immediately prior item in a series of which the subject is a part"),
    # the definition only: usage advice after ";" or after a sentence is not read
    ("that class of which this subject is a particular example and member; different from P279",
     "SUBJECT → VALUE: the VALUE is that class of which this subject is a particular example and member"),
    ("type to which this subject corresponds/belongs. Different from P279 (subclass of)",
     "SUBJECT → VALUE: the VALUE is type to which this subject corresponds/belongs"),
    ("primary topic of a work", "SUBJECT → VALUE: the VALUE is primary topic of a work"),
    (None, "SUBJECT → VALUE"),
    ("; advice only", "SUBJECT → VALUE"),
])
def test_a_description_becomes_the_way_round(description, reads):
    assert wc.reads(description) == reads


def test_an_example_s_literal_value_reads_as_words_and_a_constraint_s_classes_are_capped():
    born = _named(_prop("time", _type(wc.SUBJECT_TYPE, [f"Q{n}" for n in range(10, 16)])),
                     "date of birth", "date on which the subject was born")
    born["claims"][wc.EXAMPLE] = [
        {"mainsnak": {"datavalue": {"value": {"id": "Q1"}}}, "rank": "deprecated",
         "qualifiers": {"P569": [{"datavalue": {"value": {"time": "+1900-01-01T00:00:00Z"}}}]}},
        _example("P569", "Q1", {"time": "+1452-04-15T00:00:00Z", "precision": 11})]
    held = {"P569": born, "Q1": _named(_claims(), "Leonardo")}
    text = wc.Checker(lambda eid: held.get(eid)).text_of("P569")
    assert text["example"] == "Leonardo → 1452-04-15", "a deprecated example is not Wikidata's word"
    assert text["subject"] == ["Q10", "Q11", "Q12", "Q13", "+2 more"], "a class not held by its QID; the rest counted"
    assert "value" not in text, "no value type: nothing said"


def _tree(n_items: int = 40, depth: int = 6) -> dict:
    """Items each typed by its own chain of `depth` classes; every third chain
    reaches GEO, the rest end without it, one passes through a class not held."""
    ents: dict = {GEO: _claims()}
    for i in range(n_items):
        chain = [f"Q{9000 + i * 10 + d}" for d in range(depth)]
        ents[f"Q{5000 + i}"] = _claims(P31=[chain[0]])
        for a, b in zip(chain, chain[1:]):
            ents[a] = _claims(P279=[b])
        if i % 3 == 0:
            ents[chain[-1]] = _claims(P279=[GEO])
        elif i % 7 == 1:
            pass                                       # the last class not held: unknown
        else:
            ents[chain[-1]] = _claims()
    return ents


def test_walks_side_by_side_answer_as_one_at_a_time(monkeypatch):
    """München's py-spy, 2026-12-06: the type check read wikidata one record at
    a time on one core. The reads now run side by side; every answer is the
    serial one."""
    ents = _tree()
    asks = [(f"Q{5000 + i}", frozenset({GEO}), wc.REL_INSTANCE) for i in range(40)] + [("Q404", frozenset({GEO}),
                                                                                         wc.REL_INSTANCE)]
    monkeypatch.setattr(wc, "READ_THREADS", 1)
    serial = [wc.Checker(ents.get).reaches(*a) for a in asks]
    assert {True, False, None} <= set(serial)
    monkeypatch.setattr(wc, "READ_THREADS", 6)
    monkeypatch.setattr(wc, "PREFETCH", 24)
    c = wc.Checker(ents.get)
    assert c.reaches_all(asks) == serial
    assert [c.reaches(*a) for a in asks] == serial, "the walk cache keeps the same answers"
    assert [c.walk(*a)[1] for a in asks] == [wc.Checker(ents.get).walk(*a)[1] for a in asks], "the same paths"


def test_the_records_are_read_side_by_side_and_a_walk_never_deadlocks(monkeypatch):
    import threading
    import time
    ents = _tree(n_items=24)
    now, most, lock = [0], [0], threading.Lock()

    def slow(eid):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.01)
        with lock:
            now[0] -= 1
        return ents.get(eid)
    # two threads a pool: every walk waits on reads, and still ends
    monkeypatch.setattr(wc, "READ_THREADS", 2)
    monkeypatch.setattr(wc, "PREFETCH", 8)
    asks = [(f"Q{5000 + i}", frozenset({GEO}), wc.REL_INSTANCE) for i in range(24)]
    got = wc.Checker(slow).reaches_all(asks)
    monkeypatch.setattr(wc, "READ_THREADS", 1)
    assert got == [wc.Checker(ents.get).reaches(*a) for a in asks]
    assert most[0] >= 2, "records read at once"


def test_prefetch_keeps_the_records_entity_then_reads_none_again():
    reads = []
    c = wc.Checker(lambda eid: reads.append(eid) or ENTITIES.get(eid))
    c.prefetch(["Q1", "Q490", "Q1", None, "Q404"])
    assert sorted(reads) == ["Q1", "Q404", "Q490"]
    assert c.entity("Q490") == ENTITIES["Q490"] and c.entity("Q404") is None
    assert sorted(reads) == ["Q1", "Q404", "Q490"], "kept, not read again"
