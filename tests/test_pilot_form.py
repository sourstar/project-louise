"""THE FORM (tools/measure/pilot_form.py; the operator, 2026-12-04, "Try the
form as a measurement on the 8 chunks"): the property pick asked as
questions — the fact's kind, and for each candidate whether the sentence
states it — and decided by a script, on a saved run, scored on the
hand-checked statements."""
from __future__ import annotations

import json

from tools.measure import gutenberg_data_pilot as pilot
from tools.measure import pilot_form
from tools.measure.wikidata_constraints import Verdict

CLASSES = {"Q1": {"person"}, "Q490": {"place"}}
#: each property's (subject, value) classes; P99 reads place → person
TYPES = {"P19": ("person", "place"), "P20": ("person", "place"), "P99": ("place", "person")}
DATATYPES = {"P569": "time"}
TEXTS = {"P19": {"reads": "SUBJECT → VALUE: the VALUE is most specific known birth location of a person"}}


class Constraints:
    def type_fit(self, pid, *, subject, obj, has_object):
        s_cls, v_cls = TYPES.get(pid, (None, None))
        bad = (s_cls and s_cls not in CLASSES[subject]) or (has_object and v_cls and v_cls not in CLASSES[obj])
        return Verdict(False, ["type"]) if bad else Verdict(True)

    def inverse_of(self, pid):
        return None

    def label_of(self, pid):
        return pid.lower()

    def datatype_of(self, pid):
        return DATATYPES.get(pid, "wikibase-item")

    def text_of(self, pid):
        return TEXTS.get(pid, {})


ITEMS = {"e1": {"id": "e1", "surface": "Ludovico", "qid": "Q1"}, "e2": {"id": "e2", "surface": "Milano", "qid": "Q490"}}


def test_the_candidates_are_the_pick_s_own_then_the_core_the_object_s_datatype_kept():
    """The pick's saved offers, their direction judged again (P99 fits only
    the other way round: asked with its ends swapped), then the core it may
    take; a date-valued core property is no candidate for an item."""
    st = {"subject": "e1", "object": "e2", "relation": "nacque a", "candidates": ["P19", "P99"],
          "evidence_text": "Ludovico nacque a Milano."}
    cands = pilot_form.candidates(st, ITEMS, Constraints(), ("P31", "P20", "P569"))
    assert [c["pid"] for c in cands] == ["P19", "P99", "P31", "P20"]
    assert cands[1].get("reversed") and not cands[0].get("reversed")
    q = pilot_form.question(st, ITEMS, cands, Constraints())
    assert q["sentence"] == "Ludovico nacque a Milano." and (q["SUBJECT"], q["VALUE"]) == ("Ludovico", "Milano")
    assert "relation" not in q, "the phrase is not shown: the sentence is the premise"
    assert q["candidates"]["P19"]["reads"].startswith("SUBJECT → VALUE")
    assert (q["candidates"]["P99"]["SUBJECT"], q["candidates"]["P99"]["VALUE"]) == ("Milano", "Ludovico")
    literal = {**st, "object": None, "value": "1452"}
    literal.pop("object")
    assert [c["pid"] for c in pilot_form.candidates({**literal, "candidates": []}, ITEMS, None,
                                                    ())] == [], "no checker, no core: nothing to ask"


def test_the_script_takes_one_yes_and_never_guesses():
    cands = [{"pid": "P19"}, {"pid": "P20"}, {"pid": "P99", "reversed": True}]
    assert pilot_form.decide({"kind": "lasting", "states": {"P19": "yes", "P20": "partly"}}, cands) == {
        "decision": "property", "pid": "P19", "kind": "lasting", "yes": ["P19"], "partly": ["P20"]}
    assert pilot_form.decide({"kind": "episode", "states": {}}, cands)["decision"] == "none"
    assert pilot_form.decide({"states": {"P19": "yes", "P20": "Yes"}}, cands)["decision"] == "several"
    stray = pilot_form.decide({"kind": "lasting", "states": {"P555": "yes"}}, cands)
    assert stray["decision"] == "none" and stray["not_offered"] == ["P555"]
    assert pilot_form.decide({"states": "P19"}, cands) == {"decision": "unread", "kind": "unread"}
    assert pilot_form.decide({"states": {"P99": "yes"}}, cands)["reversed"] is True


def test_the_form_is_asked_on_a_saved_run_and_scored_on_the_hand_checked_statements(tmp_path):
    """One call a statement the pick chose for; a form's statement and one
    with no sentence are not asked; the books stay as they were; the score
    says whether the hand-known wrong pick is repeated."""
    sts = [{"subject": "e1", "object": "e2", "relation": "nacque a", "property": "P20",
            "property_known_by": "from the list", "candidates": ["P19", "P20"],
            "evidence_text": "Ludovico nacque a Milano."},
           {"subject": "e1", "object": "e2", "relation": "amava", "property": None,
            "property_known_by": "none", "candidates": [], "evidence_text": "Ludovico amava Milano."},
           {"subject": "e1", "object": "e2", "relation": "fought", "property": "P607",
            "property_known_by": "event form", "form": {"kind": "battle"}, "evidence_text": "x"},
           {"subject": "e1", "object": "e2", "relation": "visited", "property": None,
            "property_known_by": "none", "candidates": []}]
    book = {"uid": "gutenberg:7", "lang": "it", "chunks": [{"index": 13, "items": list(ITEMS.values()),
                                                            "statements": sts}]}
    (tmp_path / "it").mkdir()
    (tmp_path / "it" / "7.json").write_text(json.dumps(book), encoding="utf-8")
    on_disk = (tmp_path / "it" / "7.json").read_text(encoding="utf-8")
    answers = iter([{"kind": "lasting", "states": {"P19": "yes"}}, {"kind": "episode", "states": {}}])
    asked: list = []

    def ask(messages):
        asked.append(messages)
        return pilot.Call(json.dumps(next(answers)), 2.0, 300, 12)
    card = [{"subject": "ludovico", "property": "P20", "object": "Milano", "verdict": "wrong"},
            {"subject": "Bernabò", "property": "P19", "object": "", "verdict": "right"}]
    doc = pilot.form_again(tmp_path, ask_for=lambda lang: ask, constraints=Constraints(), card=card,
                           say=lambda m: None)
    assert len(asked) == 2 and asked[0][0]["content"].startswith(pilot_form.FORM)
    assert json.loads(asked[0][1]["content"])["sentence"] == "Ludovico nacque a Milano."
    rows = doc["books"]["it/7.json"]["rows"]
    assert [r["relation"] for r in rows] == ["nacque a", "amava", "visited"], "the form's statement is not asked"
    assert [pilot_form.outcome(r["pick"], r["form"]) for r in rows if "form" in r] == ["other property", "both none"]
    report = "\n".join(doc["report"])
    assert "asked: 2 (no sentence saved: 1)" in report and "episode 1" in report
    assert "not found 1, not repeated 1" in report, report
    assert "| Bernabò P19 … | right | not found |" in report, "a card line found nowhere is named"
    assert json.loads((tmp_path / pilot_form.FORM_FILE).read_text(encoding="utf-8"))["books"]
    assert (tmp_path / "it" / "7.json").read_text(encoding="utf-8") == on_disk, "the books stay as they were"


def test_a_right_pick_the_form_keeps_and_one_it_loses_are_told_apart():
    rows = [{"subject": "Morone", "value": "apologia", "pick": "P800",
             "form": {"decision": "property", "pid": "P800", "kind": "lasting"}},
            {"subject": "Svizzeri", "value": "Francia", "pick": "P108",
             "form": {"decision": "none", "kind": "lasting"}},
            {"subject": "Francia", "value": "Lannoy", "pick": "P1366",
             "form": {"decision": "none", "kind": "episode"}}]
    card = [{"subject": "Morone", "property": "P800", "object": "apologia", "verdict": "right"},
            {"subject": "Svizzeri", "property": "P108", "object": "", "verdict": "right"},
            {"subject": "Lannoy", "property": "P1366", "object": "Francia", "verdict": "wrong"}]
    assert pilot_form.score(card, rows)[0] == "kept 1, lost 1, not repeated 1", "either way round"
    linked = [{"subject": "guerra", "property": "P31", "object": "", "verdict": "wrong value"}]
    lines = pilot_form.score(linked, rows)
    assert lines[0] == "not scored 1" and "not picked" in lines[-1], \
        "a wrong link the event form wrote is no pick: said so, never 'not found'"


def test_the_scorecard_kept_with_the_tool_reads():
    card = pilot_form.load_card(None)
    assert card and all({"subject", "property", "verdict"} <= set(e) for e in card)
    assert {e["verdict"] for e in card} <= {"wrong", "right", "wrong value"}


def test_main_asks_the_form_with_the_checker_and_the_scorecard(tmp_path, monkeypatch):
    got = {}
    monkeypatch.setattr(pilot, "_checker", lambda root: "checker")
    monkeypatch.setattr(pilot, "form_again", lambda out, **k: got.update(out=out, **k) or {"report": []})
    card = tmp_path / "card.json"
    card.write_text(json.dumps({"statements": [{"subject": "a", "property": "P1", "verdict": "wrong"}]}))
    pilot.main(["--out", str(tmp_path), "--root", str(tmp_path), "--form", "--scorecard", str(card)])
    assert got["out"] == tmp_path and got["constraints"] == "checker"
    assert got["card"] == [{"subject": "a", "property": "P1", "verdict": "wrong"}]
