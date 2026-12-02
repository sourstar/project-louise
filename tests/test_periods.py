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


def test_the_period_is_a_lookup_the_outside_removed_the_latest_starting_first():
    """The operator, 2026-12-02: "Errors 1, 3, 4 and 6 are bugs"; "Period
    awareness, what's wrong? It is a simple lookup table" — and "'reorder,
    never remove' is wrong: remove the not plausible candidates"."""
    cands = [{"qid": "Q142"}, {"qid": "Q9"}, {"qid": "Q70972"}]
    removed: list[dict] = []
    got = pr.by_period(cands, pr.Period(1523, 1523, "the statement"), ENTITIES.get, removed)
    assert [c["qid"] for c in got] == ["Q70972", "Q9"], "fits, then not known; the outside left out"
    assert removed == [{"qid": "Q142", "dates": "1958–"}]
    assert got[0]["dates"] == "987–1792" and "dates" not in got[1]
    assert [c["qid"] for c in pr.by_period(cands, None, ENTITIES.get)] == ["Q142", "Q9", "Q70972"], "no period"
    # "Francia" in 1661: the Kingdom of France (987) before France (481), both fitting
    both = {"QF": {"claims": {"P571": [_time(481)]}}, "QK": {"claims": {"P571": [_time(987)], "P576": [_time(1791)]}},
            "QS": {"claims": {"P576": [_time(1900)]}}}
    got = pr.by_period([{"qid": "QF"}, {"qid": "QS"}, {"qid": "QK"}], pr.Period(1661, 1661, "the passage"), both.get)
    assert [c["qid"] for c in got] == ["QK", "QF", "QS"], "latest-starting first, a start not known after"


@pytest.mark.parametrize("label, date", [
    ("1850", True), ("4 maggio 1523", True), ("1523-05-04", True), ("the year 1850", True), ("nel 1523", True),
    ("1500 soldati", False), ("maggio", False), ("Francia", False), ("300", False)])
def test_a_label_that_is_a_year_or_a_date(label, date):
    assert pr.reads_as_date(label) is date
