"""The reliability index of gutenberg-data's machine-made facts (the operator,
2026-12-07; architecture's corrections; tools/measure/gdata_index.py):
correct over total per (method, stratum), the stratum read from the book's
own record, the counts stored and R computed, the interval over books."""
from __future__ import annotations

import json

import pytest

from tools.measure import gdata_index as gi


def _rec(lang="it", birth=None, death=None, summary=None):
    detail = [{"name": "Manzoni, Alessandro", "role": "aut", "birth": birth, "death": death}] if birth else []
    return {"uid": "gutenberg:1", "lang": lang, "title": "I promessi sposi",
            "extra": {"creators_detail": detail, "marc": {"520": [summary] if summary else []}}}


def test_the_stratum_is_the_language_and_the_century_the_record_places_the_work_in():
    assert gi.stratum(_rec(birth=1785, death=1873)) == "it 19th century", "the authors' dates, their middle"
    assert gi.time_frame(_rec(birth=1265, death=1321)) == "13th century"
    assert gi.time_frame(_rec()) == gi.UNPLACED, "a record that does not place its work: never guessed"
    assert gi.stratum(_rec(lang="en", birth=1812, death=1870)) == "en 19th century"
    assert [gi._ordinal(n) for n in (1, 2, 3, 11, 12, 13, 21, 22)] == \
        ["1st", "2nd", "3rd", "11th", "12th", "13th", "21st", "22nd"]


def test_counts_are_per_stratum_unsure_in_the_total_and_r_is_computed_never_stored():
    vs = [("it 19th century", "b1", "right"), ("it 19th century", "b1", "wrong"),
          ("it 19th century", "b2", "unsure"), ("it 19th century", "b2", "right"),
          ("en 18th century", "b3", "right"), ("it 19th century", "b2", "bogus")]
    c = gi.counts(vs, sample="gdata-blind-1", date="2026-12-07")
    it = c["it 19th century"]
    assert gi.stored(it) == {"good": 2, "wrong": 1, "unsure": 1, "units": 2, "sample": "gdata-blind-1",
                             "date": "2026-12-07"}
    got = gi.computed(it)
    assert got["R"] == 0.5 and got["good_of_judged"] == pytest.approx(2 / 3), "correct over TOTAL, unsure in it"
    assert got["n_books"] == 2 and got["facts"] == 4
    assert "R" not in gi.stored(it) and gi.computed(c["en 18th century"])["ci95"] is None, "one book: no interval"


def test_the_interval_is_over_books_wider_than_one_over_facts_and_the_same_each_time():
    # ten books, each all right or all wrong: the facts are not independent
    books = [[10, 0, 0]] * 7 + [[0, 10, 0]] * 3
    lo, hi = gi.bootstrap(books)
    assert gi.bootstrap(books) == (lo, hi), "seeded: the same counts, the same interval"
    from tools.measure import gdata_blind
    wlo, whi = gdata_blind.wilson(70, 100)
    assert lo < 0.7 < hi and (hi - lo) > 1.5 * (whi - wlo), "an interval over 100 facts would claim too much"
    assert gi.bootstrap([[5, 0, 0]]) is None


def test_the_key_is_the_whole_method_block_and_a_run_without_one_has_no_index(tmp_path):
    from tools.measure import gutenberg_data_pilot as pilot
    m = pilot.method_block("qwen3.6-35b-a3b-q4_k_m")
    assert set(m) == {"model", "prompts", "decoding", "max_tokens", "corrections"}
    assert gi.method_digest(m) == gi.method_digest(json.loads(json.dumps(m)))
    assert gi.method_digest({**m, "max_tokens": 1}) != gi.method_digest(m), "any part of the block moves the key"
    assert pilot.method_block("another-model") != m
    keyed = {"r1": {"run": "a", "uid": "b1", "stratum": "it 19th century"},
             "r2": {"run": "a", "uid": "b2", "stratum": "it 19th century"},
             "r3": {"run": "b", "uid": "b1", "stratum": None}}
    verdicts = [{"id": "r1", "verdict": "right"}, {"id": "r2", "verdict": "wrong"}, {"id": "r3", "verdict": "right"},
                {"id": "zz", "verdict": "right"}]
    idx = gi.index(keyed, verdicts, {"a": m, "b": None}, sample="s", date="d")
    assert idx["a"]["method_digest"] == gi.method_digest(m)
    assert idx["a"]["strata"]["it 19th century"]["counts"]["good"] == 1 and idx["a"]["all"]["R"] == 0.5
    assert idx["b"]["method_digest"] is None and gi.UNPLACED in idx["b"]["strata"]
    gi.write(tmp_path, idx)
    assert "NO KEY" in (tmp_path / "index.md").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["a"]["method"] == m
