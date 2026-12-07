"""gutenberg-data's pilot, the operator's "A+C" and "I agree" (2026-12-02):
A, the hedge flag by ConText's scope (tools/measure/pilot_context.py);
C, where the implied kinds go (tools/measure/pilot_implied.py); 1, the
candidates of another kind than the item's type removed
(tools/measure/pilot_types.py); the evidence at the ends' nearest
occurrences; and the bugs of the Italian run ("Errors 1, 3, 4 and 6 are
bugs"): an id as a literal, a literal not in the passage, the period as a
lookup with the side of a life it falls on (tools/measure/pilot_lifetime.py),
a year as an item."""
from __future__ import annotations

import json

from tools.measure import gutenberg_data_pilot as pilot
from tools.measure import pilot_context as ctx
from tools.measure import pilot_implied, pilot_lifetime, pilot_types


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


def test_an_event_the_passage_says_is_coming_is_hedged():
    """München's hand judgment of #1179 (2026-12-03): «la prossima estinzione»
    of the Farnese and the Medici became "Farnesi extinct 1729"."""
    s = "si trattò della prossima estinzione delle case Farnese e Medici nel 1729"
    assert ctx.hedged(s, _span(s, "Farnese"), "it") == ["imminent: prossima"]
    s = "il duca stava per prendere Milano"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == ["imminent: stava per"]
    s = "the impending extinction of the house of Farnese"
    assert ctx.hedged(s, _span(s, "Farnese"), "en") == ["imminent: impending"]
    s = "he was about to take Milan"
    assert ctx.hedged(s, _span(s, "Milan"), "en") == ["imminent: about to"]


def test_the_next_year_and_a_close_relative_are_no_imminent_event():
    s = "l'anno prossimo morì il duca a Pavia"
    assert ctx.hedged(s, _span(s, "Pavia"), "it") == [], "the next year came: it happened"
    s = "il parente prossimo del duca prese Milano"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == []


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
    assert r.ids_in_values == 2 and r.leaked["ids"] == 0


# ---- 1: the candidates in their type's order ------------------------------------

def _reaches(kinds: dict[str, bool | None]):
    def reaches(qid, classes, relation):
        return kinds.get(qid)
    return reaches


def test_the_candidates_of_the_items_type_come_first_those_of_another_kind_removed():
    """The operator, 2026-12-02: "'reorder, never remove' is wrong: remove the
    not plausible candidates"; a kind not known stays for the model."""
    cands = [{"qid": "Q1"}, {"qid": "Q2"}, {"qid": "Q3"}]
    got, said = pilot_types.by_type(cands, "place", _reaches({"Q1": False, "Q2": None, "Q3": True}))
    assert [c["qid"] for c in got] == ["Q3", "Q2"]
    assert said["removed"] == ["Q1"] and said["fits"] == 1 and said["unknown"] == 1
    assert said["moved"] == {"first_before": "Q1", "first_after": "Q3"}
    assert pilot_types.by_type(cands, "concept", _reaches({}))[0] is cands
    assert pilot_types.chosen(said, "Q2")["chosen"] == "unknown"
    assert pilot_types.chosen(said, None)["chosen"] == "none"
    assert pilot_types.by_type([{"qid": "Q1"}], "person", _reaches({"Q1": False}))[0] == []


def test_one_chunk_removes_another_kind_and_says_what_it_did():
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
    assert it["type_fit"]["removed"] == ["Q16154"] and r.type_removed == 1
    assert it["type_fit"]["chosen"] == "fits" and "of" not in it["type_fit"]
    assert "Q628" in shown[0] and "Q16154" not in shown[0], "of another kind: never offered"
    lines = "\n".join(pilot_types.summary([{"chunks": [{"items": r.items}]}]))
    assert "1 candidates removed as of another kind" in lines and "the new first chosen 1" in lines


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


# ---- the bugs of the Italian run (the operator, 2026-12-02: "Errors 1, 3, 4 and 6 are bugs") ----

def test_bug_1_an_id_the_passage_does_not_hold_goes_through_the_retry_from_a_literal():
    text = "Lo scritto del Verri fu letto da Pietro."
    answers = iter([
        pilot.Call(json.dumps({
            "items": [{"id": "e1", "label": "Pietro", "type": "person"},
                      {"id": "e2", "label": "Verri's pamphlet", "type": "work"}],      # defined, not in the passage
            "statements": [{"subject": "e1", "property": "P1", "property_label": "read", "value": "e2"},
                           {"subject": "e1", "property": "P2", "property_label": "knew", "value": "'e7'"},
                           {"subject": "e1", "property": "P3", "property_label": "wrote", "value": "e9"}]}),
            1.0, 1, 1),
        pilot.Call(json.dumps({"e2": {"label": "scritto del Verri", "type": "work"},
                               "e7": {"label": "Verri", "type": "person"}, "e9": "unnamed"}), 1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [],
                        prop_ok=lambda p, label: (p, "id and label"))
    by = {st["property"]: st for st in r.statements}
    assert by["P1"]["object"] == "e2" and by["P2"]["object"] == "e7", "named on the retry: the item"
    assert by["P3"]["somevalue"] is True and by["P3"]["open"]["referent"] == "e9", "unnamed: kept open"
    assert r.leaked == {"ids": 3, "named": 2, "open": 1} and r.ids_in_values == 3


def test_bug_3_a_literal_is_the_passages_own_words_reasked_once_else_dropped():
    text = "Il duca entrò in Milano con ventimila fanti."
    r = pilot.ChunkResult(statements=[
        {"subject": "e1", "property": "P1", "value": "'Milan'"},
        {"subject": "e1", "property": "P2", "value": "'ventimila fanti'"},
        {"subject": "e1", "property": "P3", "value": "something else (text cuts off)"},
        {"subject": "e2", "property": "P793", "object": "e1", "form": "reverse", "from_statement": 4},
        {"subject": "e1", "property": "P4", "object": "e2"}])
    items = {"e1": {"surface": "duca"}, "e2": {"surface": "Milano"}}
    asked = []

    def ask(messages):
        asked.append(json.loads(messages[-1]["content"].split("Statements:\n", 1)[1]))
        return pilot.Call('{"l1": "Milano", "l2": "none"}', 1.0, 1, 1)
    pilot._quote_literals(text, r, items, ask=ask)
    assert list(asked[0]) == ["l1", "l2"], "the literals not in the passage, in ONE call"
    assert r.statements[0]["value"] == "Milano" and r.statements[0]["value_given"] == "'Milan'"
    assert r.statements[1]["value"] == "ventimila fanti", "found once its quotes are stripped: no call"
    assert [st["property"] for st in r.statements] == ["P1", "P2", "P793", "P4"]
    assert r.statements[2]["from_statement"] == 3, "the form's source renumbered"
    assert r.literals == {"not_in_passage": 2, "quoted": 1, "dropped": 1}
    assert r.dropped_literals[0]["why"] == "literal not in the passage"


def test_bug_4_the_clock_follows_a_flashback_and_holds_it_for_what_follows():
    """The operator, 2026-12-02: "keep track of the timeline in the narrative,
    covering jumps like 100 years before/after"."""
    from tools.measure import periods, pilot_clock
    text = "Nel 1525 il duca tornò a Milano. Cent'anni prima Francesco Sforza vi regnava."
    pts = pilot_clock.walk(text, None)
    assert [(p.lo, p.hi, p.how) for p in pts] == [(1525, 1525, "absolute"),
                                                   (1425, 1425, "relative: Cent'anni prima from 1525")]
    pos = text.index("Francesco")
    lo, hi = pilot._sentence(text, pos)
    got = pilot_clock.at(pts, lo, hi, pos, None)
    assert (got.lo, got.source) == (1425, "relative: Cent'anni prima from 1525")
    duca = text.index("duca")
    assert pilot_clock.at(pts, *pilot._sentence(text, duca), duca, None).source == "the passage"
    cut = [("c0", text), ("c1", "Il duca allora parlò."), ("c2", "Tornando al 1525, il duca partì.")]
    clock = pilot_clock.Clock()
    assert clock.to(0, cut) is None, "the book's opening: nothing stated yet"
    assert clock.to(2, cut) == periods.Period(
        1425, 1425, "the narrative clock from chunk 0 (relative: Cent'anni prima from 1525)"), \
        "the flashback holds over a chunk the sample does not read"
    assert clock.to(3, cut).lo == 1525, "until the text returns"


def test_bug_4_relative_years_centuries_and_the_same_year():
    from tools.measure import periods, pilot_clock
    start = periods.Period(1525, 1525, "the narrative clock from chunk 3")
    said = lambda t: [(p.lo, p.hi) for p in pilot_clock.walk(t, start)]  # noqa: E731
    assert said("sette anni prima il duca morì") == [(1518, 1518)]
    assert said("l'anno seguente, e due anni dopo") == [(1526, 1526), (1528, 1528)]
    assert said("in questo stesso anno") == [(1525, 1525)]
    assert said("il secolo precedente") == [(1400, 1499)]
    assert said("di lì a un secolo") == [(1625, 1625)]
    assert said("two years later") == [(1527, 1527)]
    assert said("nei secoli IX e X") == [(800, 999)]
    assert said("700 anni prima") == [(825, 825)], "a number in a relative phrase is no year"
    assert pilot_clock.walk("sette anni prima", None) == [], "no clock yet: a relative phrase moves nothing"


def test_bug_4_a_chunk_with_no_year_after_a_1661_chunk_is_ordered_by_the_clock_never_cut():
    """A + B (the operator, 2026-12-02): the clock's date orders the candidates
    and removes none."""
    from tools.measure import periods, pilot_clock
    ents = {"QF": {"claims": {"P571": [_t(481)]}}, "QK": {"claims": {"P571": [_t(987)], "P576": [_t(1791)]}},
            "QR": {"claims": {"P571": [_t(1958)]}}}
    cut = [("c0", "Nel 1661 il re prese il governo."), ("c1", "Francia mandò soldati.")]
    clock = pilot_clock.Clock()
    narrative = clock.to(1, cut)
    shown = []
    answers = iter([pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Francia", "type": "place"}],
                                           "statements": []}), 1.0, 1, 1),
                    pilot.Call('{"e1": "QK"}', 1.0, 1, 1)])

    def ask(m):
        shown.append(m[-1]["content"])
        return next(answers)
    r = pilot.one_chunk(cut[1][1], ask=ask, search=lambda q, d=None: [{"qid": "QF"}, {"qid": "QR"}, {"qid": "QK"}],
                        prop_ok=lambda p, label: (p, "id and label"), entity=ents.get,
                        book=periods.Period(1500, 1999, "the book's catalogue"), narrative=narrative)
    it = r.items[0]
    assert it["period"]["source"] == "the narrative clock from chunk 0" and it["period"]["years"] == "1661"
    assert it["period"]["removes"] is False and "removed" not in it["period"] and r.period_removed == 0
    assert shown[-1].index('"QK"') < shown[-1].index('"QF"') < shown[-1].index('"QR"'), \
        "the Kingdom (987) before France (481); the Republic (1958), outside 1661, offered last"
    assert it["qid"] == "QK" and r.passage_period is None


def _t(y):
    from tests.test_periods import _time
    return _time(y)


def test_bug_6_a_year_is_a_time_never_an_item():
    text = "Il libro uscì nel 1850."
    searched = []
    answers = iter([pilot.Call(json.dumps({
        "items": [{"id": "e1", "label": "libro", "type": "work"}, {"id": "e2", "label": "1850", "type": "other"}],
        "statements": [{"subject": "e1", "property": "P577", "property_label": "publication date",
                        "object": "e2"},
                       {"subject": "e1", "property": "P585", "property_label": "point in time", "value": "e2"}]}),
        1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: searched.append(q) or [],
                        prop_ok=lambda p, label: (p, "id and label"))
    assert searched == ["libro"], "never searched, never linked"
    assert r.statements[0]["value"] == "1850" and "object" not in r.statements[0]
    assert r.statements[1]["value"] == "1850", "its id as a literal: the date, no retry"
    assert r.dates_as_values == 2 and [it["id"] for it in r.items] == ["e1"] and r.leaked["ids"] == 0


# ---- which side of a life (the operator, 2026-12-02: "Visiting the grave of
# someone works instead only if the person is already passed away") ----------

def _life(lo, hi):
    from tests.test_periods import _time
    claims = {}
    if lo is not None:
        claims["P569"] = [_time(lo)]
    if hi is not None:
        claims["P570"] = [_time(hi)]
    return {"claims": claims}


def test_the_dead_end_of_a_statement_by_its_property_or_its_words():
    assert pilot_lifetime.dead_end({"property": "P119"}) == "subject", "place of burial"
    assert pilot_lifetime.dead_end({"relation": "visited the grave of"}) == "object"
    assert pilot_lifetime.dead_end({"relation": "fu sepolto in"}) == "subject"
    assert pilot_lifetime.dead_end({"property": "P20", "property_label": "place of death"}) is None, "dying is alive"
    assert pilot_lifetime.dead_end({"relation": "commanded"}) is None
    sts = [{"subject": "e1", "relation": "visited the grave of", "object": "e2"},
           {"subject": "e3", "relation": "heir of", "object": "e2"},
           {"subject": "e1", "relation": "met", "object": "e3"}]
    assert pilot_lifetime.rule_of("e2", sts) == "posthumous"
    assert pilot_lifetime.rule_of("e1", sts) == "alive"
    assert pilot_lifetime.rule_of("e3", sts + [{"subject": "e3", "relation": "was buried in", "object": "e9"}]) == "mixed"


def test_the_posthumous_rule_removes_the_living_and_keeps_the_long_dead():
    from tools.measure import periods
    ents = {"Qold": _life(1401, 1466), "Qalive": _life(1495, 1535), "Qborn": _life(1600, 1650), "Qnone": {}}
    cands = [{"qid": q} for q in ("Qalive", "Qold", "Qborn", "Qnone")]
    when = periods.Period(1525, 1525, "the statement")
    removed: list[dict] = []
    got = periods.by_period(cands, when, ents.get, removed, rule="posthumous")
    assert [c["qid"] for c in got] == ["Qold", "Qnone"] and [c["qid"] for c in removed] == ["Qalive", "Qborn"]
    removed.clear()
    got = periods.by_period(cands, when, ents.get, removed, rule="alive")
    assert [c["qid"] for c in got] == ["Qalive", "Qnone"]
    removed.clear()
    got = periods.by_period(cands, when, ents.get, removed, rule="mixed")
    assert [c["qid"] for c in got] == ["Qalive", "Qnone", "Qold", "Qborn"] and removed == [], "mixed: none removed"


def test_one_chunk_links_the_grave_to_the_dead_and_flags_the_living_at_its_date():
    from tools.measure import wikidata_constraints as wc
    ents = {"Qvisitor": _life(1490, 1550), "Qsforza1": _life(1401, 1466), "Qsforza2": _life(1495, 1535)}
    text = "Nel 1525 il duca visitò la tomba di Francesco Sforza."
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "duca", "type": "person"},
                                         {"id": "e2", "label": "Francesco Sforza", "type": "person"}],
                               "statements": [{"subject": "e1", "property": "P1", "property_label": "visited the grave of",
                                               "object": "e2", "when": {"point": "1525"}}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Qvisitor", "e2": "Qsforza1"}', 1.0, 1, 1)])
    shown = []

    def ask(m):
        shown.append(m[-1]["content"])
        return next(answers)
    found = {"duca": [{"qid": "Qvisitor"}], "Francesco Sforza": [{"qid": "Qsforza2"}, {"qid": "Qsforza1"}]}
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: found.get(q, []),
                        prop_ok=lambda p, label: (p, "id and label"), check=lambda pid, **kw: wc.Verdict(True),
                        entity=ents.get)
    items = {i["id"]: i for i in r.items}
    assert items["e2"]["period"]["rule"] == "posthumous" and items["e2"]["qid"] == "Qsforza1"
    assert items["e2"]["period"]["removed"] == [{"qid": "Qsforza2", "dates": "1495–1535"}]
    assert "Qsforza2" not in shown[-1], "alive in 1525: never offered for a grave"
    assert "lifetime" not in r.statements[0]["flags"]
    st = {"subject": "e2", "property_label": "refused to give the castle", "object": "e1",
          "qualifiers": {"P585": "1525"}}
    assert pilot_lifetime.flag(st, items, ents.get) == ["subject Qsforza1 (1401–1466) not alive in 1525"]
    st = {"subject": "e1", "relation": "visited the grave of", "object": "e2", "qualifiers": {"P585": "1525"}}
    items["e2"]["qid"] = "Qsforza2"
    assert pilot_lifetime.flag(st, items, ents.get) == ["object Qsforza2 (1495–1535) not yet dead in 1525"]
    assert pilot.flagged({"flags": {"lifetime": ["x"]}}, None) == ["lifetime"]


# ---- the lookup that skips the model (the operator, 2026-12-02, "A") --------

def _named(qid, words=1):
    return {"qid": qid, "via": "name", "name_words": words}


def _human():
    return [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}, "rank": "normal"}]


def _lookup_ents():
    return {"Q2": {"claims": {"P31": _human(), "P569": [_t(1495)], "P570": [_t(1535)]}},
            "Q1": {"claims": {"P31": _human(), "P569": [_t(1401)], "P570": [_t(1466)]}},
            "Q3": {"claims": {"P31": _human(), "P569": [_t(1500)], "P570": [_t(1560)]}},
            "Qcity": {"claims": {"P571": [_t(-50)]}}, "Qprov": {"claims": {"P571": [_t(1859)]}}}


def test_one_left_is_linked_only_when_it_is_positively_the_items():
    from tools.measure import periods, pilot_lookup
    when = periods.Period(1525, 1525, "the passage")
    ents = _lookup_ents()
    fits = {"of": {"Q2": True}}
    got = pilot_lookup.decide("Sforza", [_named("Q2")], when, "alive", ents.get, None, fits)
    assert got == {"rule": "one left", "qid": "Q2", "on": True}
    assert pilot_lookup.decide("duca", [_named("Q2")], when, "alive", ents.get, None, fits) is None, \
        "a common noun is no proper name"
    assert pilot_lookup.decide("Francesco Sforza", [_named("Q2", 1)], when, "alive", ents.get, None, fits) is None, \
        "found by a part of the name only"
    assert pilot_lookup.decide("Sforza", [{"qid": "Q2", "via": "dense"}], when, "alive", ents.get, None, fits) is None
    assert pilot_lookup.decide("Sforza", [_named("Q2")], when, "alive", ents.get, None, {"of": {"Q2": None}}) is None, \
        "a kind not known is not enough"
    assert pilot_lookup.decide("Sforza", [_named("Q2")], periods.Period(1600, 1600, "x"), "alive", ents.get, None,
                               fits) is None, "dates that do not fit"


def test_the_latest_of_one_kind_is_recorded_in_shadow_and_only_for_one_kind():
    from tools.measure import periods, pilot_lookup
    when = periods.Period(1525, 1525, "the passage")
    ents = _lookup_ents()
    human = lambda q, classes, rel: "Q5" in classes  # noqa: E731
    got = pilot_lookup.decide("Francesco", [_named("Q2"), _named("Q3")], when, "alive", ents.get, human, None)
    assert got == {"rule": "the latest of one kind", "qid": "Q3", "on": False, "kinds": ["human"]}

    def places(q, classes, rel):
        return "Q56061" in classes or (q == "Qcity" and "Q486972" in classes)
    assert pilot_lookup.decide("Bergamo", [_named("Qcity"), _named("Qprov")], when, "alive", ents.get, places,
                               None) is None, "a settlement and a territory are two kinds"
    assert pilot_lookup.decide("Francesco", [_named("Q2"), _named("Q3")], when, "posthumous", ents.get, human,
                               None) is None, "the alive rule only"


def test_one_chunk_links_by_the_rule_and_records_what_the_model_said():
    from tools.measure import periods
    ents = _lookup_ents()
    text = "Nel 1525 Sforza tornò."
    answers = iter([pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Sforza", "type": "person",
                                                      "when": "Nel 1525"}],
                                           "statements": []}), 1.0, 1, 1),
                    pilot.Call('{"e1": "none"}', 1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [_named("Q1"), _named("Q2")],
                        prop_ok=lambda p, label: (p, "id and label"), entity=ents.get,
                        reaches=lambda q, classes, rel: "Q5" in classes, book=periods.Period(1500, 1899, "x"))
    it = r.items[0]
    assert it["period"]["removed"] == [{"qid": "Q1", "dates": "1401–1466"}]
    assert it["qid"] == "Q2" and it["lookup"] == {"rule": "one left", "qid": "Q2", "on": True, "model": None}
    text = "\n".join(pilot_lookup_summary([{"chunks": [{"chunk_id": "c", "items": r.items}]}]))
    assert "| one left | yes | 1 | 0 | 0 | 1 |" in text and "Sforza (one left): the rule Q2, the model none" in text


def pilot_lookup_summary(books):
    from tools.measure import pilot_lookup
    return pilot_lookup.summary(books)


def test_a_statement_whose_object_is_its_own_subject_is_dropped_and_counted():
    """München, the 9ce2bb44 rerun: "Prospero Colonna — None — Prospero Colonna"."""
    text = "Prospero Colonna difese Milano."
    answers = iter([pilot.Call(json.dumps({
        "items": [{"id": "e1", "label": "Prospero Colonna", "type": "person"},
                  {"id": "e2", "label": "Milano", "type": "place"}],
        "statements": [{"subject": "e1", "property": "P1", "property_label": "is", "object": "e1"},
                       {"subject": "e1", "property": "P2", "property_label": "defended", "object": "e2"}]}),
        1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [],
                        prop_ok=lambda p, label: (p, "id and label"))
    assert [st["property"] for st in r.statements] == ["P2"] and r.self_statements == 1


def test_a_candidate_whose_record_names_no_kind_is_not_of_another_kind():
    """München, the 9ce2bb44 rerun: "Gastone di Foix" → Q299276, its record
    naming no P31, was removed as of another kind; nothing says its kind."""
    from tools.measure import wikidata_constraints as wc
    ents = {"Qnone": {"claims": {}}, "Qcity": {"claims": {wc.INSTANCE_OF: [
        {"mainsnak": {"datavalue": {"value": {"id": "Q515"}}}, "rank": "normal"}]}}}
    walk_says_no = lambda q, classes, rel: False  # noqa: E731
    got, said = pilot_types.by_type([{"qid": "Qnone"}, {"qid": "Qcity"}], "person", walk_says_no, ents.get)
    assert [c["qid"] for c in got] == ["Qnone"] and said["removed"] == ["Qcity"] and said["unknown"] == 1


# ---- the sentence cut (the operator, 2026-12-02: "Sentence cut must be fixed first") ----

def test_a_line_break_ends_no_sentence():
    """Chunk 13: «Il Bascapè, nella / vita di San Carlo» was cut in two."""
    text = ("Il Sepulveda asserisce che più di cinquantamila uomini vi perirono[49]. Il Bascapè, nella\n\n"
            "vita di San Carlo, dice:[50] _Ut amplius quinquaginta millia hominum in urbe interirent_[51].")
    at = text.index("Bascapè")
    lo, hi = pilot._sentence(text, at)
    assert text[lo:hi] == ("Il Bascapè, nella\n\nvita di San Carlo, dice:[50] _Ut amplius quinquaginta millia "
                           "hominum in urbe interirent_[51].")
    assert pilot._sentence(text, text.index("San Carlo")) == [lo, hi]


def test_a_sentence_ends_at_a_stop_a_question_or_an_exclamation_before_a_capital():
    text = "Lodovico tornò. Poi entrò in Milano? Sì! Ma; e poi tacque. Fine"
    said = [text[a:b] for a, b in pilot.sentence_bounds(text)]
    assert said == ["Lodovico tornò.", "Poi entrò in Milano?", "Sì!", "Ma; e poi tacque.", "Fine"]
    assert pilot._sentence(text, text.index(" Poi")) == list(pilot.sentence_bounds(text)[1]), \
        "the space between two: the next one's"


def test_an_abbreviation_ends_no_sentence():
    text = "Lo dice l'art. 5 della legge. Il duca partì."
    assert [text[a:b] for a, b in pilot.sentence_bounds(text)] == ["Lo dice l'art. 5 della legge.", "Il duca partì."]


def test_a_hedge_scope_runs_across_a_wrapped_line():
    from tools.measure import pilot_context as ctx
    s = "il duca non\nprese Milano"
    assert ctx.hedged(s, _span(s, "Milano"), "it") == ["negation: non"]


# ---- the clock's two defects of the 9ce2bb44 rerun ---------------------------------

def test_a_name_before_any_date_never_takes_a_later_one():
    """Chunk 0: the title page's «PIETRO VERRI» was judged by a 1044 further down."""
    from tools.measure import pilot_clock
    text = "PIETRO VERRI\n\nSTORIA DI MILANO. Nel 1044 i cittadini si sollevarono."
    pts = pilot_clock.walk(text, None)
    lo, hi = pilot._sentence(text, 0)
    assert pilot_clock.at(pts, lo, hi, 0, None) is None, "the book's catalogue, not 1044"


def test_the_same_year_phrase_giving_its_year_moves_nothing():
    """Chunk 13: «sette anni prima; indi, in questo stesso anno 1523» read 1516, then 1523."""
    from tools.measure import periods, pilot_clock
    pts = pilot_clock.walk("sette anni prima; indi, in questo stesso anno 1523, col carattere di luogotenente",
                           periods.Period(1523, 1523, "the narrative clock from chunk 12"))
    assert [(p.lo, p.how.split(":")[0]) for p in pts] == [(1516, "relative"), (1523, "absolute")]


# ---- A + B: only a date the text ties to the item removes (the operator, 2026-12-02) ----

def _ab_chunk(text, item, cands, ents):
    from tools.measure import periods
    answers = iter([pilot.Call(json.dumps({"items": [item], "statements": []}), 1.0, 1, 1),
                    pilot.Call('{"e1": "none"}', 1.0, 1, 1)])
    shown = []

    def ask(m):
        shown.append(m[-1]["content"])
        return next(answers)
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: [{"qid": q_} for q_ in cands],
                        prop_ok=lambda p, label: (p, "id and label"), entity=ents.get,
                        book=periods.Period(1500, 1899, "the book's catalogue"))
    return r, shown


def test_a_year_near_a_name_orders_its_candidates_and_removes_none():
    """Chunk 106: «… un teatro in corte, che durò fino al 1708 …» removed Charles V,
    named in «Francesco Legnano, milanese, fu stipendiato da Carlo V e da Filippo II»."""
    ents = _lookup_ents()
    text = ("Il contestabile fece fabbricare un teatro in corte, che durò fino al 1708, nel quale anno rimase "
            "distrutto da un incendio. Francesco Legnano, milanese, fu stipendiato da Carlo V e da Filippo II.")
    r, shown = _ab_chunk(text, {"id": "e1", "label": "Carlo V", "type": "person"}, ["Q2"], ents)
    per = r.items[0]["period"]
    assert per["years"] == "1708" and per["removes"] is False and r.period_removed == 0
    assert '"Q2"' in shown[-1], "Charles V (here 1495–1535) still offered"


def test_the_items_own_year_removes():
    """«nel 1524 il duca Francesco II entrò»: the passage places Francesco in 1524."""
    ents = _lookup_ents()
    text = "Nel 1524 il duca Francesco Sforza entrò in Milano."
    r, shown = _ab_chunk(text, {"id": "e1", "label": "Francesco Sforza", "type": "person", "when": "Nel 1524"},
                         ["Q1", "Q2"], ents)
    per = r.items[0]["period"]
    assert per["source"] == "the item's year in the passage" and per["removes"] is True
    assert per["removed"] == [{"qid": "Q1", "dates": "1401–1466"}] and '"Q1"' not in shown[-1]
    assert r.item_when == {"given": 1, "kept": 1, "not_in_passage": 0, "no_year": 0}


def test_an_items_year_not_in_the_passage_or_only_relative_removes_nothing():
    """Chunk 133: «Due anni dopo morì … Francesco de Oronco»: a relative phrase states no year."""
    ents = _lookup_ents()
    text = "Due anni dopo morì il governatore Ponze di Leon, e morì pure Francesco Sforza."
    r, _ = _ab_chunk(text, {"id": "e1", "label": "Francesco Sforza", "type": "person", "when": "Due anni dopo"},
                     ["Q1", "Q2"], ents)
    assert r.items[0]["period"]["removes"] is False and r.item_when["no_year"] == 1
    r, _ = _ab_chunk(text, {"id": "e1", "label": "Francesco Sforza", "type": "person", "when": "nel 1668"},
                     ["Q1", "Q2"], ents)
    assert r.items[0]["period"]["removes"] is False and r.item_when["not_in_passage"] == 1, \
        "words the passage does not hold are never a date"


# ---- the 33335d85 rerun's follow-ups ------------------------------------------------

def test_a_statement_date_the_passage_does_not_state_neither_removes_nor_qualifies():
    """Chunk 133: «Due anni dopo morì … Francesco de Oronco» — the model wrote
    "1670" (1668 + two), a year the passage never states; Orozco was removed by it."""
    from tools.measure import periods
    ents = _lookup_ents()
    text = "Due anni dopo morì il governatore Ponze di Leon, e morì pure Francesco Sforza."
    answers = iter([pilot.Call(json.dumps({
        "items": [{"id": "e1", "label": "Francesco Sforza", "type": "person"},
                  {"id": "e2", "label": "Ponze di Leon", "type": "person"}],
        "statements": [{"subject": "e1", "property": "P570", "property_label": "date of death", "value": "morì",
                        "when": {"point": "1670"}}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "none", "e2": "none"}', 1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers),
                        search=lambda q, d=None: [{"qid": "Q1"}, {"qid": "Q2"}] if q == "Francesco Sforza" else [],
                        prop_ok=lambda p, label: (p, "id and label"), entity=ents.get,
                        narrative=periods.Period(1668, 1668, "the narrative clock from chunk 132"))
    it = next(i for i in r.items if i["id"] == "e1")
    assert it["period"]["removes"] is False and r.period_removed == 0, "no removal by a computed year"
    st = r.statements[0]
    assert "qualifiers" not in st and st["qualifiers_dropped"] == ["P585: '1670' is not in the passage"]


def test_the_lifetime_flag_reads_the_statements_own_date_never_the_clock():
    """The 33335d85 rerun: 83 lifetime flags on the clock's dates, 64 of them the
    sentence's own facts read again "yes"."""
    from tools.measure import periods
    ents = _lookup_ents()
    text = "Sforza difese il castello."
    answers = iter([pilot.Call(json.dumps({
        "items": [{"id": "e1", "label": "Sforza", "type": "person"}, {"id": "e2", "label": "castello", "type": "place"}],
        "statements": [{"subject": "e1", "property": "P1", "property_label": "defended", "object": "e2"}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Q1", "e2": "none"}', 1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers),
                        search=lambda q, d=None: [{"qid": "Q1"}] if q == "Sforza" else [],
                        prop_ok=lambda p, label: (p, "id and label"), entity=ents.get,
                        narrative=periods.Period(1600, 1600, "the narrative clock from chunk 9"))
    st = r.statements[0]
    assert st["judged_by"]["source"] == "the narrative clock from chunk 9", "the clock's date said"
    assert "lifetime" not in st["flags"], "Q1 (1401–1466) is outside 1600, but the clock's date flags nothing"


def test_a_family_is_of_the_organizations_and_the_persons_kinds():
    """The 33335d85 rerun: «Vistarini», a family, removed as of another kind."""
    assert "Q8436" in pilot_types.ROOTS["organization"] and "Q8436" in pilot_types.ROOTS["person"]


def test_the_lookup_section_says_when_no_rule_decided():
    from tools.measure import pilot_lookup
    assert "No item was decided by either rule" in "\n".join(pilot_lookup.summary([{"chunks": [{"items": []}]}]))


def test_the_type_walks_are_asked_ahead_once_each_for_typed_items_only():
    from tools.measure import pilot_types, wikidata_constraints as wc
    listed = {"e1": [{"qid": "Q1"}, {"qid": "Q2"}, {"qid": "Q1"}], "e2": [{"qid": "Q3"}], "e3": [{"qid": "Q4"}, {}]}
    items = {"e1": {"type": "person"}, "e2": {"type": "concept"}, "e3": {"type": "Place"}}
    got = pilot_types.asks(listed, items)
    assert got == [("Q1", pilot_types.ROOTS["person"], wc.REL_INSTANCE),
                   ("Q2", pilot_types.ROOTS["person"], wc.REL_INSTANCE),
                   ("Q4", pilot_types.ROOTS["place"], wc.REL_INSTANCE)]
