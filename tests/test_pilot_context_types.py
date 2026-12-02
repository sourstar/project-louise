"""gutenberg-data's pilot, the operator's "A+C" and "I agree" (2026-12-02):
A, the hedge flag by ConText's scope (tools/measure/pilot_context.py);
C, where the implied kinds go (tools/measure/pilot_implied.py); 1, the
candidates ordered by the item's type (tools/measure/pilot_types.py); and
two defects of München's report on the Italian run — the evidence cut at an
end's first occurrence, a defined item's id left as a literal."""
from __future__ import annotations

import json

from tools.measure import gutenberg_data_pilot as pilot
from tools.measure import pilot_context as ctx
from tools.measure import pilot_implied, pilot_types


def _span(sentence: str, word: str) -> list[tuple[int, int]]:
    i = sentence.index(word)
    return [(i, i + len(word))]


# ---- A: ConText ---------------------------------------------------------------

def test_a_trigger_hedges_what_its_scope_covers_and_nothing_past_a_clause_mark():
    s = "Il duca, che non aveva figli, prese Milano"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == [], "the relative clause's negation stops at its comma"
    assert ctx.hedged(s, _span(s, "figli"), "it") == ["negation: non"]
    s = "gli offerse la libertà mediante il pagamento di ventimila ducati"
    assert ctx.hedged(s, _span(s, "ventimila ducati"), "it") == ["offer: offerse", "condition: mediante"]


def test_a_termination_term_and_the_window_end_a_scope():
    s = "non lo vide ma prese Milano"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == []
    s = "non uno due tre quattro cinque sei sette otto Milano"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == [], f"past {ctx.MAX_SCOPE} words"
    s = "he did not take Milan"
    assert ctx.hedged(s, _span(s, "Milan"), "en") == ["negation: not"]
    s = "he was not there, but he took Milan"
    assert ctx.hedged(s, _span(s, "Milan"), "en") == []


def test_a_pseudo_trigger_is_no_trigger():
    s = "non solo prese Milano"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == []
    s = "il duca se ne andò a Pavia"
    assert ctx.hedged(s, _span(s, "Pavia"), "it") == [], "a clitic «se ne» is no condition"
    s = "no doubt he took Milan"
    assert ctx.hedged(s, _span(s, "Milan"), "en") == []
    s = "se il duca prendesse Milano"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == ["condition: se"]


def test_a_backward_trigger_and_the_conditional_both_ways():
    s = "Il duca morì a Pavia, come si dice"
    assert ctx.hedged(s, _span(s, "Pavia"), "it") == [], "the comma ends the backward scope"
    s = "Il duca morì a Pavia come si dice"
    assert ctx.hedged(s, _span(s, "Pavia"), "it") == ["hearsay: come si dice"]
    s = "Milano sarebbe stata presa dal duca"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == ["conditional: sarebbe"]
    assert [h.said() for h in ctx.triggers("si dice che il duca", "it")] == ["hearsay: si dice"]


def test_every_trigger_word_of_the_old_flag_is_still_a_trigger():
    for lang, classes in pilot.HEDGES.items():
        for cls, words in classes.items():
            for w in words:
                assert f"{cls}: {w}" in [h.said() for h in ctx.triggers(f"x {w} y", lang)], (lang, w)


def test_a_hedging_word_out_of_scope_is_kept_apart_and_read_again():
    text = "Il duca, che non aveva figli, prese Milano."
    answers = iter([pilot.Call(json.dumps({
        "items": [{"id": "e1", "label": "duca", "type": "person"}, {"id": "e2", "label": "Milano", "type": "place"}],
        "statements": [{"subject": "e1", "property": "P1", "property_label": "captured", "object": "e2"}]}),
        1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [],
                        prop_ok=lambda p, label: (p, "id and label"), lang="it")
    st = r.statements[0]
    assert st["flags"] == {"hedge_sentence": ["negation: non"]}
    assert pilot.flagged(st, None) == ["hedge_sentence"]


def test_the_old_runs_hedge_flags_are_split_by_scope_with_their_second_reading(tmp_path):
    out = tmp_path / "run"
    (out / "it").mkdir(parents=True)
    s1, s2 = "Il duca, che non aveva figli, prese Milano.", "Il duca non prese Milano."
    sts = [{"subject": "e1", "object": "e2", "property_label": "captured", "evidence": [0, len(s)],
            "evidence_text": s, "flags": {"hedge": ["negation: non"]}} for s in (s1, s2)]
    book = {"uid": "gutenberg:1", "lang": "it", "chunks": [{"chunk_id": "c", "items": [
        {"id": "e1", "surface": "duca", "start": 3, "end": 7},
        {"id": "e2", "surface": "Milano", "start": s1.index("Milano"), "end": s1.index("Milano") + 6}],
        "statements": sts[:1]}, {"chunk_id": "d", "items": [
            {"id": "e1", "surface": "duca", "start": 3, "end": 7},
            {"id": "e2", "surface": "Milano", "start": s2.index("Milano"), "end": s2.index("Milano") + 6}],
            "statements": sts[1:]}]}
    (out / "it" / "1.json").write_text(json.dumps(book), encoding="utf-8")
    (out / pilot.FLAGS_FILE).write_text(json.dumps({"books": {"it/1.json": [
        {"flags": ["hedge"], "reading": "yes"}, {"flags": ["hedge"], "reading": "no"}]}}), encoding="utf-8")
    res = ctx.rehedge(out)
    assert res["sides"]["out of scope"]["flagged"] == 1 and res["sides"]["out of scope"]["yes"] == 1
    assert res["sides"]["in scope"]["flagged"] == 1 and res["sides"]["in scope"]["no"] == 1
    assert "| out of scope | 1 | 1 | 0 | 0 | 0 |" in ctx.rehedge_lines(res)
    assert (out / ctx.REHEDGE_FILE).is_file()


# ---- the evidence at the ends' nearest occurrences (München's defect 2) ------

def test_the_evidence_holds_the_occurrences_of_both_ends_nearest_each_other():
    text = "Milano piangeva il Colonna morto. Poi Milano diede denaro a Francesco II. Fine."
    items = {"e1": {"surface": "Milano", "start": 0, "end": 6},
             "e2": {"surface": "Francesco II", "start": text.index("Francesco"), "end": text.index("II") + 2}}
    lo, hi = pilot.evidence(text, {"subject": "e1", "object": "e2"}, items)
    assert text[lo:hi] == "Poi Milano diede denaro a Francesco II."
    assert pilot.evidence_ends(text, {"subject": "e1", "object": "e2"}, items)[0] == (text.index("Poi") + 4,
                                                                                      text.index("Poi") + 10)


# ---- a defined item's id as a literal (München's defect 1) ----------------------

def test_a_defined_items_id_as_a_literal_takes_the_item_or_its_name():
    text = "Sforza tornò in Milano."
    answers = iter([pilot.Call(json.dumps({
        "items": [{"id": "e1", "label": "Sforza", "type": "person"}, {"id": "e2", "label": "Milano", "type": "place"}],
        "statements": [{"subject": "e1", "property": "P551", "property_label": "residence", "value": "'e2'"},
                       {"subject": "e1", "property": "P1", "property_label": "said", "value": "the city of e2"}]}),
        1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [],
                        prop_ok=lambda p, label: (p, "id and label"))
    assert r.statements[0]["object"] == "e2" and "value" not in r.statements[0]
    assert r.statements[1]["value"] == "the city of Milano"
    assert r.leaked["in_values"] == 2 and r.leaked["ids"] == 0


# ---- 1: the candidates in their type's order ------------------------------------

def _reaches(kinds: dict[str, bool | None]):
    def reaches(qid, classes, relation):
        return kinds.get(qid)
    return reaches


def test_the_candidates_of_the_items_type_come_first_nothing_removed():
    cands = [{"qid": "Q1"}, {"qid": "Q2"}, {"qid": "Q3"}]
    got, said = pilot_types.by_type(cands, "place", _reaches({"Q1": False, "Q2": None, "Q3": True}))
    assert [c["qid"] for c in got] == ["Q3", "Q2", "Q1"]
    assert said["moved"] == {"first_before": "Q1", "first_after": "Q3"} and said["fits"] == 1
    assert pilot_types.by_type(cands, "concept", _reaches({}))[0] is cands
    assert pilot_types.chosen(said, "Q1")["chosen"] == "other"
    assert pilot_types.chosen(said, None)["chosen"] == "none"


def test_one_chunk_orders_by_type_and_says_what_moved_it():
    text = "Bergamo si arrese."
    shown = []

    def ask(messages):
        if "Passage:" in messages[-1]["content"] and "candidates" in messages[-1]["content"]:
            shown.append(messages[-1]["content"])
            return pilot.Call('{"e1": "Q628"}', 1.0, 1, 1)
        return pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Bergamo", "type": "place"}],
                                      "statements": []}), 1.0, 1, 1)
    found = [{"qid": "Q16154", "label": "Bergamo"}, {"qid": "Q628", "label": "Bergamo"}]
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: found,
                        prop_ok=lambda p, label: (p, "id and label"),
                        reaches=_reaches({"Q16154": False, "Q628": True}))
    it = r.items[0]
    assert it["qid"] == "Q628"
    assert it["type_fit"]["moved"] == {"first_before": "Q16154", "first_after": "Q628"}
    assert it["type_fit"]["chosen"] == "fits" and "of" not in it["type_fit"]
    assert shown[0].index("Q628") < shown[0].index("Q16154")
    lines = "\n".join(pilot_types.summary([{"chunks": [{"items": r.items}]}]))
    assert "the first candidate changed for 1" in lines and "the new first chosen 1" in lines


# ---- C: where the implied kinds go ----------------------------------------------

def test_each_implied_item_has_its_fate_counted():
    text = "I Cappuccini di porta Vercellina e la Contrada de' Due Muri."
    answers = iter([pilot.Call(json.dumps({
        "items": [{"id": "e1", "label": "Cappuccini di porta Vercellina", "type": "place"},
                  {"id": "e2", "label": "monastero", "type": "concept", "implied": True},
                  {"id": "e3", "label": "Contrada", "type": "concept", "implied": True},
                  {"id": "e4", "label": "convento", "type": "concept", "implied": True},
                  {"id": "e5", "label": "chiesa", "type": "concept", "implied": True}],
        "statements": [{"subject": "e1", "property": "P31", "property_label": "instance of", "object": "e2"},
                       {"subject": "e5", "property": "P131", "property_label": "located in", "object": "e1"}]}),
        1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [],
                        prop_ok=lambda p, label: (p, "id and label"))
    assert r.implied_seen == 4
    assert r.implied_fates == {"placed": 1, "kept": 1, "no statement": 1, "only as subject": 1}
    assert {it["id"] for it in r.items} == {"e1", "e2", "e3"}


def test_an_older_runs_implied_items_are_read_by_their_counts():
    book = {"chunks": [{"implied_seen": 5, "implied_dropped": 2, "items": [
        {"id": "e1", "start": 0}, {"id": "e2", "implied": True, "start": None},
        {"id": "v1", "from_value": True, "start": None}],
        "statements": [{"subject": "e1", "property_resolved": "P31", "object": "v1"},
                       {"subject": "e1", "property_resolved": "P31", "value": "monastero"}]}]}
    text = "\n".join(pilot_implied.summary([book]))
    assert "5 items marked implied by the extraction: placed 2, kept 1, no statement 2, only as subject 0" in text
    assert "a literal made an item 1, a literal 1" in text
