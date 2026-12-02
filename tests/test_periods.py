"""The time a statement is about, and the candidates that existed then
(tools/measure/periods.py; the operator, 2026-12-02: "the book's period only
if dates are not mentioned; the text may refer to a different time frame")."""
from __future__ import annotations

import pytest

from tools.measure import periods as pr


@pytest.mark.parametrize("text, years", [
    ("in questo stesso anno 1523, col carattere di luogotenente", [1523]),
    ("Milan (Italy) -- History -- 1535-1796", [1535, 1796]),
    ("Italy -- History -- 16th century", [1500, 1599]),
    ("nel secolo XVI", [1500, 1599]),
    ("3,000 soldiers and 12 cannons, 1.500 lire", []),
    ("nel 1523, poi nel 1527.", [1523, 1527]),
])
def test_the_years_a_text_states(text, years):
    assert pr.years_in(text) == years


def test_the_books_period_from_its_own_catalogue_headings_then_its_summary():
    rec = {"extra": {"subjects_by_scheme": {"LCSH": ["Milan (Italy) -- History -- 1535-1796"]},
                     "marc": {"520": ["A history written in 1854."]}}}
    assert pr.book_period(rec) == pr.Period(1535, 1796, "the book's catalogue")
    rec = {"extra": {"subjects_by_scheme": {"LCSH": ["Milan (Italy) -- History"]},
                     "marc": {"520": ["The wars of the 1520s and 1530s."]}}}
    assert pr.book_period(rec) == pr.Period(1520, 1539, "the book's catalogue"), "decades are periods"
    rec["extra"]["marc"]["520"] = ["No date at all."]
    assert pr.book_period(rec) is None


def _time(y):
    return {"mainsnak": {"datavalue": {"value": {"time": f"{'+' if y >= 0 else '-'}{abs(y):04d}-00-00T00:00:00Z"}}},
            "rank": "normal"}


ENTITIES = {"Q70972": {"claims": {"P571": [_time(987)], "P576": [_time(1792)]}},   # the Kingdom of France
            "Q142": {"claims": {"P571": [_time(1958)]}},                           # (as dated here)
            "Q9": {"claims": {}}}


def test_a_candidates_span_from_its_own_claims():
    assert pr.span_of(ENTITIES["Q70972"]) == (987, 1792)
    assert pr.span_of(ENTITIES["Q142"]) == (1958, None)
    assert pr.span_of(ENTITIES["Q9"]) == (None, None)


def test_the_candidates_that_existed_then_come_first_and_none_is_removed():
    cands = [{"qid": "Q142"}, {"qid": "Q9"}, {"qid": "Q70972"}]
    got = pr.by_period(cands, pr.Period(1523, 1523, "the statement"), ENTITIES.get)
    assert [c["qid"] for c in got] == ["Q70972", "Q9", "Q142"], "fits, not known, outside"
    assert got[0]["dates"] == "987–1792" and "dates" not in got[1]
    assert [c["qid"] for c in pr.by_period(cands, None, ENTITIES.get)] == ["Q142", "Q9", "Q70972"], "no period"
