"""A CHAPTER'S PERIOD (the operator, 2026-12-07, "A"): the years a chapter's
heading and summary state set the narrative clock at its first chunk
(tools/measure/pilot_clock.py `chapter_period`, `Clock`); they ORDER its
candidates and remove none, and are never a fact's own date. Only the body's
chunks move the clock: a title page's printing year is not the narrative's
time."""
from __future__ import annotations

import json

from tools.measure import gutenberg_data_pilot as pilot
from tools.measure import periods, pilot_clock


def _t(y: int) -> dict:
    return {"mainsnak": {"datavalue": {"value": {"time": f"+{y:04d}-00-00T00:00:00Z"}}}}


def test_a_chapter_s_period_is_its_heading_s_and_its_summary_s_years_as_one_span():
    got = pilot_clock.chapter_period("CAPITOLO III — 1494-1500", [])
    assert (got.lo, got.hi) == (1494, 1500) and got.source == "the chapter's heading «CAPITOLO III — 1494-1500»"
    got = pilot_clock.chapter_period("CAPITOLO IV", ["1501. — La lega di Cambrai. — Agnadello, 1509."])
    assert (got.lo, got.hi, got.source) == (1501, 1509, "the chapter's summary")
    got = pilot_clock.chapter_period("Libro II (1525)", ["Pavia, 1525. — Il sacco di Roma, 1527."])
    assert (got.lo, got.hi) == (1525, 1527) and got.source.startswith("the chapter's heading and summary «")
    assert pilot_clock.chapter_period("CAPITOLO XVI", ["Il duca e la corte."]) is None, "a roman numeral is no year"
    long = "CAPITOLO I. " + "della guerra " * 20 + "1494"
    assert pilot_clock.chapter_period(long, []).source.endswith("…»")


def test_a_chapter_sets_the_clock_at_its_first_chunk_and_its_passages_move_it_on():
    cut = [("c0", "Nel 1661 il re prese il governo."), ("c1", "Il re andò."),
           ("c2", "Nel 1495 il re scese."), ("c3", "Il re tornò.")]
    clock = pilot_clock.Clock({2: periods.Period(1494, 1500, "the chapter's heading «III»")})
    assert clock.to(1, cut).said() == "1661"
    got = clock.to(2, cut)
    assert (got.said(), got.source) == ("1494-1500", "the chapter's heading «III», from chunk 2"), \
        "the new chapter's own years, not the last chapter's 1661"
    assert clock.to(2, cut).said() == "1494-1500", "asked again: the same"
    assert clock.to(3, cut) == periods.Period(1495, 1495, "the narrative clock from chunk 2"), \
        "a year the passage states moves it on"


def test_a_chunk_the_clock_does_not_move_on_leaves_it_where_it_was():
    cut = [("c0", "MILANO 1884 Tipografia Bernardoni"), ("c1", "Il duca prese la città.")]
    assert pilot_clock.Clock().to(1, cut).said() == "1884", "the clock before 2026-12-07"
    assert pilot_clock.Clock(moves=lambda j: j != 0).to(1, cut) is None, "the book's catalogue, not the printing"


def test_the_pilot_s_chapters_are_the_sections_holding_body_with_their_summaries():
    record = {"sections": [["STORIA DI MILANO. MILANO 1884", "t"], ["CAPITOLO I — 1494-1500", "a b"],
                           ["CAPITOLO II", "c d"], ["CAPITOLO III", "e"]]}
    per = [["MILANO 1884"], ["1494. — Carlo VIII.", "Il re scese."], ["1509. — Agnadello.", "La lega."],
           ["Il duca."]]
    cut = [(str(i), t) for i, t in enumerate(x for p in per for x in p)]
    roles = ["title_page", "argument", "body", "argument", "body", "body"]
    got = pilot.chapter_periods(record, per, roles, cut)
    assert set(got) == {1, 3}, "the title page's 1884 is not a chapter; chapter III states no year"
    assert (got[1].lo, got[1].hi) == (1494, 1500) and got[1].source.startswith("the chapter's heading and summary")
    assert (got[3].said(), got[3].source) == ("1509", "the chapter's summary")
    assert pilot.chapter_periods(record, per, roles, cut[1:]) == {}, "unaligned: no chapters"
    clock = pilot_clock.Clock(got, moves=lambda j: roles[j] in pilot.CLOCK_ROLES)
    assert clock.to(1, cut).said() == "1494-1500"
    assert clock.to(5, cut).source == "the chapter's summary, from chunk 3", \
        "the summary's years are the chapter's span, not a narrative step"


def test_a_chapter_s_period_orders_the_candidates_and_removes_none():
    ents = {"QF": {"claims": {"P571": [_t(481)]}}, "QK": {"claims": {"P571": [_t(987)], "P576": [_t(1791)]}},
            "QR": {"claims": {"P571": [_t(1958)]}}}
    narrative = pilot_clock.Clock({0: periods.Period(1661, 1715, "the chapter's heading «Luigi XIV, 1661-1715»")}
                                  ).to(0, [("c0", "Francia mandò soldati.")])
    shown = []
    answers = iter([pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Francia", "type": "place"}],
                                           "statements": []}), 1.0, 1, 1),
                    pilot.Call('{"e1": "QK"}', 1.0, 1, 1)])

    def ask(m):
        shown.append(m[-1]["content"])
        return next(answers)
    r = pilot.one_chunk("Francia mandò soldati.", ask=ask,
                        search=lambda q, d=None: [{"qid": "QF"}, {"qid": "QR"}, {"qid": "QK"}],
                        prop_ok=lambda p, label: (p, "id and label"), entity=ents.get,
                        book=periods.Period(1500, 1999, "the book's catalogue"), narrative=narrative)
    it = r.items[0]
    assert it["period"] == {"years": "1661-1715", "removes": False,
                            "source": "the chapter's heading «Luigi XIV, 1661-1715», from chunk 0"}
    assert r.period_removed == 0 and '"QR"' in shown[-1], "the Republic (1958) still offered, last"
    assert shown[-1].index('"QK"') < shown[-1].index('"QF"') < shown[-1].index('"QR"')
    assert it["qid"] == "QK"
