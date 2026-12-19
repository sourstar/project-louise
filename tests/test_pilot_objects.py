"""AN UNLINKED OBJECT (tools/measure/pilot_objects.py; the operator,
2026-12-03, "I agree, do it", fix 2, on München's #216 of the ab2e08de
rerun: «… per l'imperatore» kept as P1393 "proxy" → "imperatore", linked to
nothing): a title named from the passage, or the statement waits — never a
bare noun, never dropped. Refined the same day ("Refine or discard unlinked
objects fix", München: REFINE): a proper name is a new entity, not a wait."""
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
    assert got == {"asked": 2, "named": 1, "new": 0, "waits": 2}
    assert sts[0]["object"] == "e1" and sts[0]["object_named"] == {"was": "imperatore", "item": "e1",
                                                                   "label": "Carlo V"}
    assert sts[1]["object"] == "e4" and sts[1]["waits"]["why"] == pilot_objects.NOT_NAMED, "kept, never dropped"
    assert sts[4]["waits"]["why"] == pilot_objects.NOT_PLACED, "an implied class waits without a question"
    assert not any(k in st for st in (sts[2], sts[3], sts[5]) for k in ("waits", "object_named"))
    shown = asked[0][-1]["content"]
    objects = json.loads(shown.split("Objects:\n", 1)[1])
    assert objects["o1"] == {"object": "imperatore",
                             "sentence": "Il Morone trattò per l'imperatore con il papa, e ne ebbe la città in pegno.",
                             "statements": [{"subject": "Morone", "relation": "proxy", "object": "imperatore"}]}
    listed = json.loads(shown.split("Items:\n", 1)[1].split("\n\nObjects:", 1)[0])
    assert set(listed) == {"e1", "e2"}, "only the linked items may answer"
    assert calls[0]["step"] == "name objects" and calls[0]["statements"] == 2 and calls[0]["objects"] == 2
    assert calls[0]["answers"] == [["imperatore", "", "e1"], ["papa", "", "none"]], "each wait readable for its cause"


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


def test_a_proper_name_is_a_new_entity_and_is_asked_once_with_no_linked_item():
    """d34c673c's rerun: 95 of 97 waited, most of them names the linker had
    searched and linked to nothing. A name is kept as a new entity; one
    question per object, every statement that has it answered alike."""
    items = {k: {**v, "qid": None} for k, v in _items().items()}
    sts = [{"subject": "e2", "property_label": "proxy", "object": "e3"},
           {"subject": "e2", "property_label": "met", "object": "e3"},
           {"subject": "e2", "property_label": "negotiated with", "object": "e4"}]
    asked: list = []
    got = pilot_objects.resolve(TEXT, sts, items, ask=_ask({"o1": "Name", "o2": "e1"}, asked), calls=[],
                                sentence=pilot._sentence, parse=pilot.parse_json)
    assert got == {"asked": 3, "named": 0, "new": 2, "waits": 1}
    assert len(asked) == 1, "asked though nothing is linked: a name needs no item"
    objects = json.loads(asked[0][-1]["content"].split("Objects:\n", 1)[1])
    assert list(objects) == ["o1", "o2"] and len(objects["o1"]["statements"]) == 2, "one question per object"
    assert sts[0]["new_entity"] == sts[1]["new_entity"] == {"object": "imperatore", "item": "e3"}
    assert "waits" not in sts[0] and sts[0]["object"] == "e3", "kept as the passage wrote it, not waiting"
    assert sts[2]["waits"]["why"] == pilot_objects.NOT_NAMED, "an item not linked cannot name a title"

    def refused(messages):
        raise pilot.ChatRefused(400, "too long")
    st = {"subject": "e2", "property_label": "proxy", "object": "e3"}
    calls: list = []
    pilot_objects.resolve(TEXT, [st], _items(), ask=refused, calls=calls, sentence=pilot._sentence,
                          parse=pilot.parse_json)
    assert st["waits"]["why"] == pilot_objects.REFUSED and calls[0]["refused"] == 1


def test_the_kind_and_the_item_are_two_answers():
    """München's 8-chunk run of ffb09ddf: 13 of 15 proper names answered
    "none" — one word had to say both what the object is and which item it
    is. Two answers now: a listed item names it whatever its kind, a name
    with no item is a new entity, a title with no item waits."""
    items = {**_items(), "e6": {"id": "e6", "surface": "Bernabò", "start": 0, "end": 7, "qid": None},
             "e7": {"id": "e7", "surface": "Ludovico il Moro", "start": 0, "end": 7, "qid": None}}
    sts = [{"subject": "e2", "property_label": "proxy", "object": "e3"},      # a title, no item: waits
           {"subject": "e2", "property_label": "met", "object": "e6"},        # a name, no item: new
           {"subject": "e2", "property_label": "served", "object": "e7"},     # a name of a listed item: named
           {"subject": "e1", "property_label": "met", "object": "e4"}]        # a name said to be the subject: waits
    asked: list = []
    answer = {"o1": {"kind": "title", "item": "none"}, "o2": {"kind": "name", "item": "none"},
              "o3": {"kind": "name", "item": "e1"}, "o4": {"kind": "name", "item": "e1"}}
    calls: list = []
    got = pilot_objects.resolve(TEXT, sts, items, ask=_ask(answer, asked), calls=calls, sentence=pilot._sentence,
                                parse=pilot.parse_json)
    assert got == {"asked": 4, "named": 1, "new": 1, "waits": 2}
    assert sts[0]["waits"]["why"] == pilot_objects.NOT_NAMED and sts[1]["new_entity"]["object"] == "Bernabò"
    assert sts[2]["object"] == "e1" and sts[3]["waits"]["why"] == pilot_objects.NOT_NAMED
    assert calls[0]["answers"][1] == ["Bernabò", "name", "none"]
    assert '"kind"' in pilot_objects.OBJECT_OF and '"item"' in pilot_objects.OBJECT_OF
    assert pilot_objects.answer_of("Name") == ("name", "none") and pilot_objects.answer_of(None) == ("", "")


def test_the_step_is_asked_again_on_a_saved_run_with_no_extraction(tmp_path, monkeypatch):
    """The operator, 2026-12-04, "A": the names fix tried on the 8 saved
    chunks. Each statement goes back as it was before the step; the books on
    disk stay as they were; OUT/objects-again.json holds the new answers."""
    from app.engines.embeddings import chunk_text_hash
    from app.hold import annotations
    from app.hold import collection as col
    from app.pack import records as pack_records
    its = [{**v} for v in _items().values()] + [{"id": "e6", "surface": "Bernabò", "start": 0, "end": 7, "qid": None}]
    sts = [{"subject": "e2", "property_label": "proxy", "object": "e1",
            "object_named": {"was": "imperatore", "item": "e1", "label": "Carlo V"}},
           {"subject": "e2", "property_label": "met", "object": "e6",
            "waits": {"object": "Bernabò", "why": pilot_objects.NOT_NAMED}}]
    book = {"uid": "gutenberg:7", "lang": "it", "chunks": [
        {"chunk_id": "c3", "index": 3, "text_hash": chunk_text_hash(TEXT).hex(), "items": its, "statements": sts}]}
    (tmp_path / "it").mkdir()
    (tmp_path / "it" / "7.json").write_text(json.dumps(book), encoding="utf-8")
    on_disk = (tmp_path / "it" / "7.json").read_text(encoding="utf-8")
    monkeypatch.setattr(pilot, "books", lambda root, name: {"it": [{"uid": "gutenberg:7", "part": "p"}]})
    monkeypatch.setattr(col, "read", lambda root, name: {})
    monkeypatch.setattr(pack_records, "read_fields", lambda part, uid, fields: {"uid": uid})
    monkeypatch.setattr(annotations, "chunks_of", lambda codex, rec: {f"c{i}": "x" if i != 3 else TEXT
                                                                     for i in range(5)})
    asked: list = []
    answer = {"o1": {"kind": "title", "item": "e1"}, "o2": {"kind": "name", "item": "none"}}
    doc = pilot.objects_again(tmp_path, tmp_path, "gutenberg", ask_for=lambda lang: _ask(answer, asked), say=lambda m: None)
    objects = json.loads(asked[0][-1]["content"].split("Objects:\n", 1)[1])
    assert [o["object"] for o in objects.values()] == ["imperatore", "Bernabò"], "back to what the passage wrote"
    assert doc["books"]["it/7.json"]["counts"] == {"asked": 2, "named": 1, "new": 1, "waits": 0}
    assert "New entities (proper names nothing links): 1." in "\n".join(doc["report"])
    assert json.loads((tmp_path / pilot.OBJECTS_FILE).read_text(encoding="utf-8"))["books"]
    assert (tmp_path / "it" / "7.json").read_text(encoding="utf-8") == on_disk, "the books stay as they were"


def test_the_report_counts_titles_names_and_waits_apart():
    its = [{"id": "e1", "surface": "Ludovico", "qid": "Q1"}, {"id": "e2", "surface": "Milano", "qid": "Q490"},
           {"id": "e3", "surface": "città"}, {"id": "e4", "surface": "Bernabò"}, {"id": "e5", "surface": "re"},
           {"id": "k1", "surface": "siege"}]
    sts = [{"subject": "e1", "property_resolved": "P1", "object": "e2",
            "object_named": {"was": "città", "item": "e2", "label": "Milano"}},
           {"subject": "e1", "property_resolved": "P2", "object": "e4", "new_entity": {"object": "Bernabò", "item": "e4"}},
           {"subject": "e1", "property_resolved": "P3", "object": "e5",
            "waits": {"object": "re", "why": pilot_objects.NOT_NAMED}},
           {"subject": "e1", "property_resolved": "P31", "object": "k1",
            "waits": {"object": "siege", "why": pilot_objects.NOT_PLACED}}]
    text = "\n".join(pilot_objects.summary([{"chunks": [{"items": its, "statements": sts,
                                                         "objects": {"asked": 3}}]}]))
    assert ("Asked: 3. Titles named from the passage: 1. Titles waiting: 1. "
            "New entities (proper names nothing links): 1. Not in the passage, waiting: 1.") in text
    assert "Refused" not in text and "Names linked again: none sought." in text
    assert "| Ludovico (Q1) | P2 | Bernabò |" in text and "| Ludovico (Q1) | P3 | re |" in text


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
    assert r.objects == {"asked": 1, "named": 1, "new": 0, "waits": 0}
    book = {"chunks": [{"items": r.items, "statements": r.statements, "objects": r.objects}]}
    text_r = "\n".join(pilot_objects.summary([book]))
    assert "Asked: 1. Titles named from the passage: 1. Titles waiting: 0." in text_r
    assert "| Ludovico (Q1) | P1 | città | Milano (Q490) |" in text_r
    assert pilot_objects.summary([{"chunks": [{"statements": [{}]}]}]) == []
