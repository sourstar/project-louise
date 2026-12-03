"""AN UNLINKED OBJECT (tools/measure/pilot_objects.py; the operator,
2026-12-03, "I agree, do it", fix 2, on München's #216 of the ab2e08de
rerun: «… per l'imperatore» kept as P1393 "proxy" → "imperatore", linked to
nothing): named from the passage, or the statement waits — never a bare
noun, never dropped."""
from __future__ import annotations

import json

from tools.measure import gutenberg_data_pilot as pilot
from tools.measure import pilot_objects

TEXT = ("Carlo V scese in Italia. Il Morone trattò per l'imperatore con il papa, "
        "e ne ebbe la città in pegno.")


def _items():
    return {"e1": {"id": "e1", "surface": "Carlo V", "start": 0, "end": 7, "qid": "Q12096"},
            "e2": {"id": "e2", "surface": "Morone", "start": 28, "end": 34, "qid": "Q3857"},
            "e3": {"id": "e3", "surface": "imperatore", "start": 48, "end": 58, "qid": None},
            "e4": {"id": "e4", "surface": "papa", "start": 66, "end": 70, "qid": None},
            "e5": {"id": "e5", "surface": "trattò", "start": 35, "end": 41, "qid": None, "type": "event",
                   "kind": "other"},
            "k_siege": {"id": "k_siege", "surface": "siege", "start": None, "end": None, "qid": None,
                        "implied": True}}


def _ask(answer: dict, asked: list):
    def ask(messages):
        asked.append(messages)
        return pilot.Call(json.dumps(answer), 1.5, 200, 20)
    return ask


def test_an_unlinked_object_is_named_from_the_passage_or_the_statement_waits():
    items = _items()
    sts = [{"subject": "e2", "property_resolved": "P1393", "property_label": "proxy", "object": "e3"},
           {"subject": "e2", "property_label": "negotiated with", "object": "e4"},
           {"subject": "e5", "property_label": "participant", "object": "e2"},          # linked: not asked
           {"subject": "e2", "property_label": "took part in", "object": "e5"},         # an event: the form's own
           {"subject": "e5", "property_label": "instance of", "object": "k_siege", "form": "event"},
           {"subject": "e2", "property_label": "named", "value": "il Morone"}]          # a literal
    asked: list = []
    calls: list = []
    got = pilot_objects.resolve(TEXT, sts, items, ask=_ask({"o1": "e1", "o2": "none"}, asked), calls=calls,
                                sentence=pilot._sentence, parse=pilot.parse_json)
    assert got == {"asked": 2, "named": 1, "waits": 2}
    assert sts[0]["object"] == "e1" and sts[0]["object_named"] == {"was": "imperatore", "item": "e1",
                                                                   "label": "Carlo V"}
    assert sts[1]["object"] == "e4" and sts[1]["waits"]["why"] == pilot_objects.NOT_NAMED, "kept, never dropped"
    assert sts[4]["waits"]["why"] == pilot_objects.NOT_PLACED, "an implied class waits without a question"
    assert not any(k in st for st in (sts[2], sts[3], sts[5]) for k in ("waits", "object_named"))
    shown = asked[0][-1]["content"]
    statements = json.loads(shown.split("Statements:\n", 1)[1])
    assert statements["o1"] == {"subject": "Morone", "relation": "proxy", "object": "imperatore",
                                "sentence": "Il Morone trattò per l'imperatore con il papa, e ne ebbe la città in pegno."}
    listed = json.loads(shown.split("Items:\n", 1)[1].split("\n\nStatements:", 1)[0])
    assert set(listed) == {"e1", "e2"}, "only the linked items may answer"
    assert calls[0]["step"] == "name objects" and calls[0]["statements"] == 2


def test_the_object_a_reversed_pick_moved_to_the_subject_is_the_one_named():
    items = _items()
    st = {"subject": "e3", "object": "e2", "property_resolved": "P1393", "property_label": "proxy",
          "reversed": {"property": "P1393", "how": "swapped"}}
    pilot_objects.resolve(TEXT, [st], items, ask=_ask({"o1": "e1"}, []), calls=[], sentence=pilot._sentence,
                          parse=pilot.parse_json)
    assert (st["subject"], st["object"]) == ("e1", "e2") and st["object_named"]["was"] == "imperatore"


def test_an_answer_that_is_the_other_end_or_not_linked_waits():
    items = _items()
    sts = [{"subject": "e2", "property_label": "proxy", "object": "e3"},
           {"subject": "e2", "property_label": "met", "object": "e4"}]
    pilot_objects.resolve(TEXT, sts, items, ask=_ask({"o1": "e2", "o2": "e3"}, []), calls=[],
                          sentence=pilot._sentence, parse=pilot.parse_json)
    assert all(st["waits"]["why"] == pilot_objects.NOT_NAMED for st in sts)
    assert [st["object"] for st in sts] == ["e3", "e4"], "as the passage wrote them"


def test_with_no_linked_item_nothing_is_asked_and_a_refused_question_waits():
    items = {k: {**v, "qid": None} for k, v in _items().items()}
    st = {"subject": "e2", "property_label": "proxy", "object": "e3"}
    asked: list = []
    assert pilot_objects.resolve(TEXT, [st], items, ask=_ask({}, asked), calls=[], sentence=pilot._sentence,
                                 parse=pilot.parse_json) == {"asked": 0, "named": 0, "waits": 1}
    assert not asked and st["waits"]["why"] == pilot_objects.NOT_NAMED

    def refused(messages):
        raise pilot.ChatRefused(400, "too long")
    st = {"subject": "e2", "property_label": "proxy", "object": "e3"}
    calls: list = []
    pilot_objects.resolve(TEXT, [st], _items(), ask=refused, calls=calls, sentence=pilot._sentence,
                          parse=pilot.parse_json)
    assert st["waits"]["why"] == pilot_objects.REFUSED and calls[0]["refused"] == 1


def test_one_chunk_names_objects_before_the_verdict_and_counts_them():
    """Through the pilot: the object named before its flags and its verdict
    read the ends; the chunk's counts and the report's section."""
    text = "Ludovico nacque a Milano. Poi la città lo accolse."
    found = {"was welcomed by": [{"pid": "P1", "label": "welcomed by", "datatype": "wikibase-item"}]}
    items = [{"id": "e1", "label": "Ludovico", "type": "person"}, {"id": "e2", "label": "Milano", "type": "place"},
             {"id": "e3", "label": "città", "type": "place"}]
    answers = iter([pilot.Call(json.dumps({"items": items, "statements": [
                        {"subject": "e1", "relation": "was welcomed by", "object": "e3"}]}), 1.0, 1, 1),
                    pilot.Call('{"e1": "Q1", "e2": "Q490", "e3": "none"}', 1.0, 1, 1),
                    pilot.Call('{"s1": "P1"}', 1.0, 1, 1),
                    pilot.Call('{"o1": "e2"}', 1.0, 1, 1)])
    asked: list = []

    def ask(m):
        asked.append(m[0]["content"])
        return next(answers)

    class Find:
        def __call__(self, phrase):
            return found.get(phrase, [])

        def core(self):
            return []

    class C:
        def __init__(self):
            self.seen: list = []

        def check(self, pid, *, subject, obj, has_object, value=None):
            from tools.measure.wikidata_constraints import Verdict
            self.seen.append((pid, subject, obj))
            return Verdict(True)

        def type_fit(self, pid, *, subject, obj, has_object):
            from tools.measure.wikidata_constraints import Verdict
            return Verdict(True)

        def label_of(self, pid):
            return "welcomed by"
    c = C()
    qids = {"Ludovico": "Q1", "Milano": "Q490", "città": "Q515"}
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: [{"qid": v} for k, v in qids.items() if k in q][:1],
                        prop_ok=lambda p, l: (None, "unknown"), find_props=Find(), check=c.check, lang="it",
                        constraints=c)
    st = r.statements[0]
    assert asked[3] == pilot_objects.OBJECT_OF and st["object"] == "e2" and st["object_named"]["was"] == "città"
    assert ("P1", "Q1", "Q490") in c.seen, "the verdict reads the end as named"
    assert r.objects == {"asked": 1, "named": 1, "waits": 0}
    book = {"chunks": [{"items": r.items, "statements": r.statements, "objects": r.objects}]}
    text_r = "\n".join(pilot_objects.summary([book]))
    assert "Asked: 1. Named from the passage: 1. Waiting: 0." in text_r
    assert "| Ludovico (Q1) | P1 | città | Milano (Q490) |" in text_r
    assert pilot_objects.summary([{"chunks": [{"statements": [{}]}]}]) == []
