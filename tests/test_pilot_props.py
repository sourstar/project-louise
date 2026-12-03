"""PROPERTY MATCHING, the gutenberg-data pilot's step of 2026-12-03
(tools/measure/pilot_props.py; the operator's "Do it", "One retry and flag it,
both if 2nd try is accepted or not, for next improvement" and "The refused
property might also be the only option we had, flag it as well"): the type
constraints before the pick, the direction, number words, one retry."""
from __future__ import annotations

import json
import re

import pytest

from tools.measure import gutenberg_data_pilot as pilot
from tools.measure import pilot_props
from tools.measure.wikidata_constraints import Verdict

TEXT = "Ludovico nacque a Milano, capitale del Ducato, che contava centomila anime; Galeazzo era suo figlio."

#: a miniature Wikidata: each QID's classes, each property's (subject, value) classes
CLASSES = {"Q1": {"person"}, "Q3": {"person"}, "Q490": {"city", "place"}, "Q4": {"state", "place"}}
TYPES = {"P19": ("person", "place"), "P20": ("person", "place"), "P50": ("work", "person"),
         "P36": ("state", "city"), "P1376": ("city", "state"), "P40": ("person", "person"),
         "P1082": ("place", None), "P2046": ("place", None), "P1448": (None, None),
         "P1037": (None, None), "P35": (None, None), "P6": (None, None),
         "P31": (None, None), "P17": ("place", "state")}
DATATYPES = {"P1082": "quantity", "P2046": "quantity", "P1448": "string"}
LABELS = {"P1376": "capital of", "P1037": "director / manager", "P35": "head of state", "P31": "instance of"}


class Constraints:
    """The checker's surface the pilot asks: type_fit, check (the verdict: the
    type constraints, a quantity's number, and `refuse` — a refusal past the
    types, as Wikidata's other constraints give), inverse_of, label_of,
    datatype_of."""

    def __init__(self, refuse: set[str] = frozenset()):
        self.refuse = set(refuse)
        self.checked: list[tuple] = []

    def type_fit(self, pid, *, subject, obj, has_object):
        s_cls, v_cls = TYPES.get(pid, (None, None))
        failed = []
        if s_cls and subject is not None and s_cls not in CLASSES[subject]:
            failed.append(f"subject type: {subject} is not an instance of {s_cls} ({pid}'s constraint)")
        if has_object and v_cls and obj is not None and v_cls not in CLASSES[obj]:
            failed.append(f"value type: {obj} is not an instance of {v_cls} ({pid}'s constraint)")
        if failed:
            return Verdict(False, failed)
        return Verdict(None, ["the value is not linked"]) if has_object and obj is None and v_cls else Verdict(True)

    def check(self, pid, *, subject, obj, has_object, value=None):
        self.checked.append((pid, subject, obj, value))
        if pid in self.refuse:
            return Verdict(False, [f"single value: {pid} refused ({pid}'s constraint)"])
        if DATATYPES.get(pid) == "quantity" and not re.search(r"\d", str(value or "")):
            return Verdict(False, [f"datatype: {pid} takes a quantity, {value!r} holds no number"])
        return self.type_fit(pid, subject=subject, obj=obj, has_object=has_object)

    def inverse_of(self, pid):
        return {"P36": "P1376", "P1376": "P36"}.get(pid)

    def label_of(self, pid):
        return LABELS.get(pid)

    def datatype_of(self, pid):
        return DATATYPES.get(pid, "wikibase-item")


def _cands(*pids):
    return [{"pid": p, "label": LABELS.get(p, p.lower()), "datatype": DATATYPES.get(p, "wikibase-item")}
            for p in pids]


ITEMS = {"e1": {"surface": "Ludovico", "qid": "Q1"}, "e2": {"surface": "Milano", "qid": "Q490"},
         "e3": {"surface": "Galeazzo", "qid": "Q3"}, "e4": {"surface": "Ducato", "qid": "Q4"},
         "e5": {"surface": "Sforza"}}


# ---- 1 and 2: the offer ---------------------------------------------------------

def test_a_candidate_whose_types_fail_is_not_offered_and_one_that_fits_the_other_way_is_reversed():
    st = {"subject": "e2", "relation": "was the birthplace of", "object": "e1"}
    own, excluded, filtered = pilot_props.offers(st, _cands("P50", "P19"), _cands("P31", "P17"), ITEMS,
                                                 Constraints())
    assert [(o["pid"], o.get("reversed")) for o in own] == [("P19", True)], "P19 only fits the other way: reversed"
    assert filtered == {"candidates": ["P50"], "core": ["P17"]}, "P50 fits neither way: filtered before the pick"
    assert excluded == {"P17"} and "P31" not in excluded, "a core property whose value type fails is excluded"


def test_the_inverse_property_is_offered_where_wikidata_names_one():
    st = {"subject": "e2", "relation": "was the capital of", "object": "e4"}
    own, _, filtered = pilot_props.offers(st, _cands("P36"), [], ITEMS, Constraints())
    assert own == [{"pid": "P1376", "label": "capital of", "inverse_of": "P36", "datatype": "wikibase-item"}]
    assert not filtered, "turned, not filtered"
    shown = pilot_props.offer_shown(own[0])
    assert shown["inverse_of"] == "P36" and "reversed" not in shown


@pytest.mark.parametrize("st", [
    {"subject": "e5", "relation": "was born in", "object": "e2"},            # the subject not linked
    {"subject": "e1", "relation": "was born in", "object": "e5"},            # the object not linked
    {"subject": "e1", "relation": "was born in", "object": None, "somevalue": True},   # an unknown value
])
def test_an_end_not_linked_is_offered_as_before(st):
    cands = _cands("P50", "P19")
    own, excluded, filtered = pilot_props.offers(st, cands, _cands("P17"), ITEMS, Constraints())
    assert own == cands and not excluded and not filtered


def test_a_literal_statement_is_judged_on_its_subject():
    st = {"subject": "e1", "relation": "had inhabitants", "value": "centomila"}
    own, excluded, filtered = pilot_props.offers(st, _cands("P1082", "P1448"), _cands("P17"), ITEMS, Constraints())
    assert excluded == {"P17"}
    assert [o["pid"] for o in own] == ["P1448"] and filtered == {"candidates": ["P1082"], "core": ["P17"]}


# ---- 5: depth (the operator, 2026-12-03, "B") ---------------------------------------

def _ranked(*pids):
    return [{**c, "rank": i} for i, c in enumerate(_cands(*pids), 1)]


def test_the_filter_walks_the_ranked_list_until_k_fit_and_flags_what_it_reached_beyond():
    """Ludovico was born in Milano: P50 and P40 fail, P31 (a core property)
    fits and counts, as it did in the top k; the walk reaches P20 at rank 5
    for the third fit. Cut first, then filtered, the top 3 offered P19 alone."""
    st = {"subject": "e1", "relation": "was born in", "object": "e2"}
    cands = _ranked("P50", "P19", "P31", "P40", "P20", "P1448")
    own, excluded, filtered = pilot_props.offers(st, cands, _cands("P31"), ITEMS, Constraints(), k=3)
    assert [o["pid"] for o in own] == ["P19", "P20"] and not excluded
    assert filtered == {"candidates": ["P50", "P40"], "deeper": ["P20"]}
    assert "rank" not in pilot_props.offer_shown(own[1]), "the pick reads no rank"


def test_with_nothing_failing_the_top_k_is_offered_as_before():
    st = {"subject": "e1", "relation": "was born in", "object": "e2"}
    cands = _ranked("P19", "P31", "P20", "P1448", "P1037")
    own, _, filtered = pilot_props.offers(st, cands, _cands("P31"), ITEMS, Constraints(), k=3)
    assert [o["pid"] for o in own] == ["P19", "P20"] and not filtered


def test_an_end_not_linked_is_offered_its_top_k_and_nothing_deeper():
    st = {"subject": "e1", "relation": "was born in", "object": "e5"}
    cands = _ranked("P50", "P31", "P40", "P19", "P20")
    own, excluded, filtered = pilot_props.offers(st, cands, _cands("P31"), ITEMS, Constraints(), k=3)
    assert [o["pid"] for o in own] == ["P50", "P40"] and not excluded and not filtered


def test_the_offers_reached_are_arranged_by_the_order_given():
    st = {"subject": "e1", "relation": "was born in", "object": "e2"}
    cands = _ranked("P50", "P19", "P40", "P20", "P1448", "P1037")
    own, _, _ = pilot_props.offers(st, cands, [], ITEMS, Constraints(), k=3, order=lambda cs: cs[::-1])
    assert [o["pid"] for o in own] == ["P1448", "P20", "P19"], "the first 3 that fit, arranged by `order`"


def test_an_inverse_reached_beyond_the_top_k_keeps_its_rank():
    st = {"subject": "e2", "relation": "was the capital of", "object": "e4"}
    own, _, filtered = pilot_props.offers(st, _ranked("P50", "P40", "P36"), [], ITEMS, Constraints(), k=1)
    assert own[0]["pid"] == "P1376" and own[0]["rank"] == 3 and filtered["deeper"] == ["P1376"]


def test_a_pick_from_beyond_the_top_k_is_flagged_counted_and_listed_for_the_hand_judgment(monkeypatch):
    monkeypatch.setattr(pilot, "PROP_K", 2)
    r, asked, _ = _run([{"subject": "e1", "relation": "was born in", "object": "e2"}],
                       {"was born in": ["P50", "P40", "P17", "P19"]}, [{"s1": "P19"}], core=())
    assert '"P19"' in asked[2] and '"P50"' not in asked[2], "P19, rank 4, reaches the pick"
    st = r.statements[0]
    assert st["property"] == "P19" and st["constraints"]["verdict"] == "ok"
    assert st["picked_deeper"] == {"property": "P19 p19", "rank": 4}
    assert st["filtered"] == {"candidates": ["P50", "P40", "P17"], "deeper": ["P19"]}
    chunk = {"statements": r.statements, "items": r.items, "calls": r.calls}
    assert pilot_props.counts(r.statements, [chunk])["deeper"] == [1, 1, 1]
    text = "\n".join(pilot_props.summary([{"chunks": [chunk]}]))
    assert "| was born in | Ludovico (Q1) | P19 p19 (rank 4) | Milano (Q490) | ok |" in text, text


def test_a_refused_pick_untaken_is_no_longer_a_deeper_pick():
    st = {"property": "P19", "subject": "e1", "object": "e2", "picked_deeper": {"property": "P19", "rank": 14}}
    pilot._untake(st)
    assert "picked_deeper" not in st and st["property"] is None


# ---- 3: number words ------------------------------------------------------------

@pytest.mark.parametrize("said, lang, number", [
    ("centomila", "it", 100000), ("duemilacinquecento", "it", 2500), ("un milione di lire", "it", 1000000),
    ("due milioni", "it", 2000000), ("cento venti", "it", 120), ("ventuno soldati", "it", 21),
    ("twenty eight men", "en", 28), ("mil", "es", 1000),
])
def test_number_words_are_read_in_the_books_language(said, lang, number):
    assert pilot_props.read_number(said, lang) == (number, "")


@pytest.mark.parametrize("said, lang, why", [
    ("metà delle persone", "it", "a fraction or a vague quantity"),
    ("tre quarti", "it", "a fraction or a vague quantity"),
    ("mezzo milione", "it", "a fraction or a vague quantity"),
    ("migliaia", "it", "not a count"),
    ("δέκα", "el", "no number words for el"),
])
def test_a_fraction_a_vague_quantity_or_an_unread_language_is_no_number(said, lang, why):
    n, said_why = pilot_props.read_number(said, lang)
    assert n is None and said_why.startswith(why)


def test_only_a_quantity_propertys_literal_without_a_digit_is_read():
    sts = [{"property_resolved": "P1082", "value": "centomila"},
           {"property_resolved": "P1082", "value": "metà delle persone"},
           {"property_resolved": "P1082", "value": "100000"},
           {"property_resolved": "P1448", "value": "cento"},
           {"property_resolved": "P1448", "value": "cento", "quantity": "100", "number_words": {}}]
    pilot_props.read_numbers(sts, "it", Constraints().datatype_of)
    assert sts[0]["quantity"] == "100000" and sts[0]["number_words"] == {"said": "centomila", "number": 100000}
    assert sts[1]["quantity_quote"] == {"said": "metà delle persone", "why": "a fraction or a vague quantity"} \
        and "quantity" not in sts[1], "kept as a quote, flagged, never a number"
    assert not any(k in sts[2] for k in ("quantity", "quantity_quote")), "digits: nothing to read"
    assert not any(k in sts[3] for k in ("quantity", "quantity_quote")), "not a quantity property"
    assert "quantity" not in sts[4], "read again on each pick: a stale reading is cleared"


# ---- the pilot: the pick, the verdict, the retry ----------------------------------

def _run(statements, found, picks, *, refuse=(), core=("P31",), lang="it"):
    """One chunk through method B with the checker: the extract, the link, the
    pick, then each retry's answer in `picks` (dicts in order)."""
    items = [{"id": "e1", "label": "Ludovico", "type": "person"}, {"id": "e2", "label": "Milano", "type": "place"},
             {"id": "e3", "label": "Galeazzo", "type": "person"}, {"id": "e4", "label": "Ducato", "type": "organization"}]
    answers = iter([pilot.Call(json.dumps({"items": items, "statements": statements}), 2.0, 300, 120),
                    pilot.Call('{"e1": "Q1", "e2": "Q490", "e3": "Q3", "e4": "Q4"}', 1.0, 100, 10),
                    *[pilot.Call(json.dumps(p), 1.0, 100, 10) for p in picks]])
    asked: list[str] = []

    def ask(m):
        asked.append(m[-1]["content"])
        return next(answers)
    qids = {"Ludovico": "Q1", "Milano": "Q490", "Galeazzo": "Q3", "Ducato": "Q4"}

    def search(q, d=None):
        return [{"qid": v} for k, v in qids.items() if k in q][:1]

    class Find:
        def __call__(self, phrase):
            return _cands(*found.get(phrase, ()))

        def core(self):
            return _cands(*core)
    c = Constraints(refuse)
    r = pilot.one_chunk(TEXT, ask=ask, search=search, prop_ok=lambda p, l: (None, "unknown"), find_props=Find(),
                        check=c.check, lang=lang, constraints=c)
    return r, asked, c


def test_the_pick_is_offered_what_the_constraints_allow_and_a_reversed_pick_swaps_the_ends():
    r, asked, _ = _run([{"subject": "e2", "relation": "was the birthplace of", "object": "e1"},
                        {"subject": "e2", "relation": "was the capital of", "object": "e4"}],
                       {"was the birthplace of": ["P50", "P19"], "was the capital of": ["P36"]},
                       [{"s1": "P19", "s2": "P1376"}])
    pick = asked[2]
    assert '"reversed": true' in pick and '"inverse_of": "P36"' in pick and '"P50"' not in pick
    born, capital = r.statements[:2]
    assert (born["subject"], born["property"], born["object"]) == ("e1", "P19", "e2")
    assert born["reversed"] == {"property": "P19", "how": "swapped"} and born["filtered"] == {"candidates": ["P50"]}
    assert capital["property"] == "P1376" and capital["subject"] == "e2"
    assert capital["reversed"] == {"property": "P36", "how": "inverse", "inverse": "P1376"}
    assert born["constraints"]["verdict"] == capital["constraints"]["verdict"] == "ok"
    assert pilot.PICK_MARKS in pilot.PICK and pilot.PICK_MARKS in pilot.MERGED


def test_a_quantity_in_words_is_checked_as_its_number():
    r, _, c = _run([{"subject": "e2", "relation": "had inhabitants", "value": "centomila"}],
                   {"had inhabitants": ["P1082"]}, [{"s1": "P1082"}])
    st = r.statements[0]
    assert st["value"] == "centomila" and st["quantity"] == "100000", "the passage's words kept, the number given"
    assert st["constraints"]["verdict"] == "ok" and ("P1082", "Q490", None, "100000") in c.checked


def test_a_refused_property_is_retried_once_and_accepted_on_the_second_try():
    r, asked, _ = _run([{"subject": "e2", "relation": "had as lord", "object": "e1"},
                        {"subject": "e1", "relation": "was born in", "object": "e2"}],
                       {"had as lord": ["P1037", "P35"], "was born in": ["P19"]},
                       [{"s1": "P1037", "s2": "P19"}, {"s1": "P35"}], refuse={"P1037"})
    lord, born = r.statements[:2]
    assert lord["property"] == "P35" and lord["constraints"]["verdict"] == "ok"
    assert lord["retried"] == {"first": "P1037 director / manager",
                               "first_why": ["single value: P1037 refused (P1037's constraint)"],
                               "second": "P35", "second_verdict": "ok"}
    assert "retried" not in born
    retry = asked[3]
    assert '"P1037"' not in retry.split("Core properties")[0] and '"P35"' in retry, "the refused one is not offered"
    assert [c["step"] for c in r.calls].count("retry") == 1


def test_refused_again_or_none_is_kept_as_a_new_relationship_and_flagged():
    r, _, _ = _run([{"subject": "e2", "relation": "had as lord", "object": "e1"},
                    {"subject": "e2", "relation": "was ruled by", "object": "e1"}],
                   {"had as lord": ["P1037", "P35"], "was ruled by": ["P1037", "P6"]},
                   [{"s1": "P1037", "s2": "P1037"}, {"s1": "P35", "s2": "none"}], refuse={"P1037", "P35"})
    again, none = r.statements[:2]
    assert again["retried"]["second"] == "P35" and again["retried"]["second_verdict"] == "dropped"
    assert again["retried"]["second_why"] == ["single value: P35 refused (P35's constraint)"]
    assert none["retried"]["second"] == "none" and none["retried"]["second_verdict"] == "relationship"
    for st in (again, none):
        assert st["new_relationship"] and st["property"] is None and st["constraints"]["verdict"] == "relationship"
    assert [c["step"] for c in r.calls].count("retry") == 1, "the chunk's refused statements in one pass"
    got = pilot_props.counts(r.statements, [{"calls": r.calls}])
    assert got["retried"] == [2, 0, 1, 1]


def test_the_only_option_refused_is_flagged_and_not_retried():
    r, asked, _ = _run([{"subject": "e2", "relation": "had as lord", "object": "e1"}],
                       {"had as lord": ["P1037"]}, [{"s1": "P1037"}], refuse={"P1037"})
    st = r.statements[0]
    assert st["refused_only_option"] == {"phrase": "had as lord", "property": "P1037 director / manager",
                                         "why": ["single value: P1037 refused (P1037's constraint)"]}
    assert "retried" not in st and st["new_relationship"] and st["constraints"]["verdict"] == "relationship"
    assert "retry" not in [c["step"] for c in r.calls] and len(asked) == 3, "no retry call"


def test_a_refused_core_pick_is_retried_without_it():
    r, asked, _ = _run([{"subject": "e2", "relation": "is", "object": "e4"}], {"is": []},
                       [{"s1": "P31"}, {"s1": "P17"}], refuse={"P31"}, core=("P31", "P17"))
    st = r.statements[0]
    assert '"not": ["P31"]' in asked[3], "the refused core property is named as not to take"
    assert st["property"] == "P17" and st["retried"]["second_verdict"] == "ok"
    assert st["property_known_by"] == "from the core"


def test_a_vague_quantity_stays_a_quote_and_its_refusal_is_flagged():
    r, _, _ = _run([{"subject": "e2", "relation": "had inhabitants", "value": "metà delle persone"}],
                   {"had inhabitants": ["P1082"]}, [{"s1": "P1082"}])
    st = r.statements[0]
    assert st["value"] == "metà delle persone" and "quantity" not in st
    assert st["quantity_quote"]["why"] == "a fraction or a vague quantity"
    assert st["refused_only_option"]["property"].startswith("P1082")


def test_the_counts_reach_compare_and_the_report(tmp_path):
    sts = [{"relation": "had as lord", "filtered": {"candidates": ["P50"], "core": ["P17"], "deeper": ["P35"]},
            "picked_deeper": {"property": "P35 head of state", "rank": 14}, "subject": "e1", "object": "e3",
            "constraints": {"verdict": "ok"},
            "reversed": {"property": "P19", "how": "swapped"}, "number_words": {"said": "cento", "number": 100},
            "retried": {"first": "P1037 director / manager", "first_why": ["single value"], "second": "P35",
                        "second_verdict": "ok"}},
           {"relation": "was ruled by", "reversed": {"property": "P36", "how": "inverse", "inverse": "P1376"},
            "quantity_quote": {"said": "metà", "why": "a fraction or a vague quantity"},
            "refused_only_option": {"phrase": "was ruled by", "property": "P1037", "why": ["single value"]}}]
    chunks = [{"calls": [{"step": "retry", "s": 3.0}, {"step": "pick", "s": 1.0}], "statements": sts}]
    c = pilot_props.counts(sts, chunks)
    assert c == {"filtered": [1, 1, 1], "reversed": [1, 1], "numbers": [1, 1], "retried": [1, 1, 0, 0],
                 "only_option": 1, "retry_s_chunk": 3.0, "deeper": [1, 1, 1]}
    lines = pilot_props.compare_lines([("Storia di Milano 3", c, c)])
    assert "| Storia di Milano 3 | 1 (1 / 1) | 1 / 1 | 1 / 1 | 1 → 1 / 0 / 0 | 1 | 3.0 | 1 / 1 / 1 |" in lines
    before = {k: v for k, v in c.items() if k != "deeper"}           # a run from before the depth
    assert pilot_props.compare_lines([("x", before, before)])[-1].endswith("| 0 / 0 / 0 |")
    chunks[0]["items"] = [{"id": "e1", "surface": "Ludovico", "qid": "Q1"}, {"id": "e3", "surface": "Galeazzo"}]
    text = "\n".join(pilot_props.summary([{"chunks": chunks}]))
    assert "Offered from beyond the top 10: 1 statements, 1 offers, 1 picked." in text
    assert "| had as lord | Ludovico (Q1) | P35 head of state (rank 14) | Galeazzo | ok |" in text
    assert "| had as lord | P1037 director / manager (single value) | P35 | ok |" in text
    assert "| was ruled by | P1037 | single value |" in text
    assert pilot_props.summary([{"chunks": [{"statements": [{}], "calls": []}]}]) == []


# ---- 6: what a property means and which way it reads (the operator, 2026-12-03, "I agree, do it") ----

TEXTS = {"P19": {"reads": "SUBJECT → VALUE: the VALUE is most specific known birth location of a person",
                 "subject": ["person"], "value": ["place"], "example": "Douglas Adams → Cambridge"},
         "P31": {"reads": "SUBJECT → VALUE: the VALUE is that class of which this SUBJECT is a particular example"}}


class Texted(Constraints):
    """The checker with its property texts (wikidata_constraints `text_of`)."""

    def text_of(self, pid):
        return TEXTS.get(pid, {})


def test_the_pick_reads_each_property_s_text_and_the_statement_keeps_what_it_took():
    """#51 P921, #135 P2283, #403 P155: picked by a label that sounded right;
    #216 P1393 the wrong way round. Every candidate, its own and the core's,
    comes with which way it reads, its ends' classes and Wikidata's example."""
    cands = _cands("P19")
    cands[0]["description"] = "most specific known birth location of a person"
    shown = pilot_props.offer_shown(cands[0], Texted())
    assert shown == {"pid": "P19", "label": "p19", **TEXTS["P19"], "takes": "wikibase-item"}, \
        "the description said once, in `reads`"
    assert pilot_props.offer_shown(cands[0])["description"] == "most specific known birth location of a person", \
        "a checker without texts: as before"
    assert pilot.READS in pilot.PICK and pilot.READS in pilot.MERGED and pilot.READS in pilot.SECOND


def test_the_core_tail_and_the_kept_statement_carry_the_text():
    c = Texted()
    calls: list[list[dict]] = []

    class Find:
        def __call__(self, phrase):
            return _cands("P19")

        def core(self):
            return _cands("P31")
    items = [{"id": "e1", "label": "Ludovico", "type": "person"}, {"id": "e2", "label": "Milano", "type": "place"}]
    answers = iter([pilot.Call(json.dumps({"items": items, "statements": [
                        {"subject": "e1", "relation": "was born in", "object": "e2"}]}), 2.0, 300, 120),
                    pilot.Call('{"e1": "Q1", "e2": "Q490"}', 1.0, 100, 10),
                    pilot.Call('{"s1": "P19"}', 1.0, 100, 10)])

    def ask(m):
        calls.append(m)
        return next(answers)
    qids = {"Ludovico": "Q1", "Milano": "Q490"}
    r = pilot.one_chunk(TEXT, ask=ask, search=lambda q, d=None: [{"qid": v} for k, v in qids.items() if k in q][:1],
                        prop_ok=lambda p, l: (None, "unknown"), find_props=Find(), check=c.check, lang="it",
                        constraints=c)
    system, pick = calls[2][0]["content"], calls[2][-1]["content"]
    assert TEXTS["P19"]["reads"] in pick and "Douglas Adams → Cambridge" in pick, "its own candidate's text"
    assert "Core properties" not in pick
    tail = json.loads(system.split("Core properties, which any statement may take:\n", 1)[1])
    assert tail == [{"pid": "P31", "label": "instance of", **TEXTS["P31"], "takes": "wikibase-item"}]
    st = r.statements[0]
    assert st["property_text"] == {"pid": "P19", "label": "p19", **TEXTS["P19"]}, "kept: what the pick was told"
    items_by = {i["id"]: i for i in r.items}
    assert pilot.reading_ends(st, items_by) == {"SUBJECT": "Ludovico", "VALUE": "Milano",
                                                 "property": st["property_text"]}
    assert pilot.reading_ends({"subject": "e1", "value": "x"}, items_by) == {}, "no text kept: read as before"


def test_a_form_s_statement_carries_no_property_text():
    """München's check of d34c673c: #405 and #553, event-form P31, read "no"
    against their sentence once the reading was given P31's text. A form's
    statement was not picked: the reading reads it as before, with no text."""
    sts = [{"property_resolved": "P31", "property_label": "instance of", "form": "event"},
           {"property_resolved": "P19", "property_label": "place of birth"}, {"property_resolved": None}]
    pilot._property_texts(sts, Texted())
    assert "property_text" not in sts[0] and "property_text" not in sts[2]
    assert sts[1]["property_text"] == {"pid": "P19", "label": "place of birth", **TEXTS["P19"]}
    items = {"e1": {"surface": "Ludovico"}, "e2": {"surface": "Milano"}}
    assert pilot.reading_ends({**sts[0], "subject": "e1", "object": "e2"}, items) == {}

