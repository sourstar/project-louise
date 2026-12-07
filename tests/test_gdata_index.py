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
    assert gi.stratum(_rec(birth=1785, death=1873)) == {"lang": "it", gi.WORK_CENTURY: "19th century"}, \
        "the authors' dates, their middle"
    assert gi.time_frame(_rec(birth=1265, death=1321)) == "13th century"
    assert gi.time_frame(_rec()) == gi.UNPLACED, "a record that does not place its work: never guessed"
    assert gi.said(gi.stratum(_rec(lang="en", birth=1812, death=1870))) == "en 19th century"
    assert [gi._ordinal(n) for n in (1, 2, 3, 11, 12, 13, 21, 22)] == \
        ["1st", "2nd", "3rd", "11th", "12th", "13th", "21st", "22nd"]


IT19 = {"lang": "it", gi.WORK_CENTURY: "19th century"}
EN18 = {"lang": "en", gi.WORK_CENTURY: "18th century"}


def _keyed():
    return {"r1": {"run": "a", "uid": "b1", "stratum": IT19}, "r2": {"run": "a", "uid": "b1", "stratum": IT19},
            "r3": {"run": "a", "uid": "b2", "stratum": IT19}, "r4": {"run": "a", "uid": "b2", "stratum": IT19},
            "r5": {"run": "a", "uid": "b3", "stratum": EN18}, "r6": {"run": "b", "uid": "b1", "stratum": None}}


VERDICTS = [{"id": "r1", "verdict": "right"}, {"id": "r2", "verdict": "wrong"}, {"id": "r3", "verdict": "unsure"},
            {"id": "r4", "verdict": "right"}, {"id": "r5", "verdict": "right"}, {"id": "r6", "verdict": "right"},
            {"id": "zz", "verdict": "right"}]


def test_an_entry_is_09_s_shape_units_per_book_and_r_is_computed_never_written():
    es = gi.entries(_keyed(), VERDICTS, "sha256:m", "a", sample={"id": "gdata-blind-1 n=100", "seed": None},
                    rubric="Judge…", scored="2026-12-07")
    assert [e["stratum"] for e in es] == [EN18, IT19], "sorted by the canonical stratum"
    it = es[1]
    assert set(it) == {"method", "stratum", "units", "sample", "rubric", "scored", "carried_from"}
    assert it["units"] == [[1, 1, 0], [1, 0, 1]], "[good, wrong, unsure] per book, in the sample's order"
    assert it["rubric"]["text"] == "Judge…" and len(it["rubric"]["sha256"]) == 64 and it["carried_from"] is None
    got = gi.computed(it)
    assert got["R"] == 0.5 and got["good_of_judged"] == pytest.approx(2 / 3), "correct over TOTAL, unsure in it"
    assert got["books"] == 2 and "R" not in it
    assert gi.computed(es[0])["ci95"] is None, "one book: no interval"


def test_the_interval_is_over_books_wider_than_one_over_facts_and_the_same_each_time():
    # ten books, each all right or all wrong: the facts are not independent
    books = [[10, 0, 0]] * 7 + [[0, 10, 0]] * 3
    seed = gi.interval_seed("sha256:m", IT19, books)
    assert len(seed) == 32
    lo, hi = gi.bootstrap(books, seed)
    assert gi.bootstrap(books, seed) == (lo, hi), "seeded: the same counts, the same interval"
    from tools.measure import gdata_blind
    wlo, whi = gdata_blind.wilson(70, 100)
    assert lo < 0.7 < hi and (hi - lo) > 1.5 * (whi - wlo), "an interval over 100 facts would claim too much"
    assert gi.bootstrap([[5, 0, 0]], seed) is None
    assert gi.bootstrap([[5, 0, 0], [0, 0, 0]], seed) is None, "a unit with no claims is left out"
    assert gi.interval_seed("sha256:m", EN18, books) != seed


def test_the_draws_are_09_s_hmac_counter_stream_byte_for_byte():
    """09 §9.3 `reliability` (#1279): draw j of resample r is the j-th 8-byte
    big-endian word of HMAC-SHA256(seed, u32be(r) ‖ u32be(b)), mod m; the
    seed is the raw H(method ‖ C(stratum) ‖ C(units))."""
    import hashlib
    import hmac
    us = [[2, 1, 0], [0, 1, 1], [3, 0, 0]]
    # §9.1's one concatenation: SHA-256 over the canonical JSON ARRAY of the strings
    seed = hashlib.sha256(b'["sha256:m","{\\"lang\\":\\"it\\"}","[[2,1,0],[0,1,1],[3,0,0]]"]').digest()
    assert gi.interval_seed("sha256:m", {"lang": "it"}, us) == seed
    from app.hold.codex import digest
    assert "sha256:" + seed.hex() == digest(b'["sha256:m","{\\"lang\\":\\"it\\"}","[[2,1,0],[0,1,1],[3,0,0]]"]')
    assert seed != hashlib.sha256(b'sha256:m{"lang":"it"}[[2,1,0],[0,1,1],[3,0,0]]').digest(), \
        "never the bytes joined end to end"
    want = []
    for b in range(2):
        block = hmac.new(seed, (7).to_bytes(4, "big") + b.to_bytes(4, "big"), hashlib.sha256).digest()
        want += [int.from_bytes(block[k:k + 8], "big") % 3 for k in range(0, 32, 8)]
    assert gi._draws(seed, 7, 3) == want[:3]
    assert gi._draws(seed, 7, 6) == [int.from_bytes(hmac.new(seed, (7).to_bytes(4, "big") + (b).to_bytes(4, "big"),
                                                             hashlib.sha256).digest()[k:k + 8], "big") % 6
                                     for b in range(2) for k in range(0, 32, 8)][:6]


def test_the_key_is_the_whole_method_block_and_a_run_without_one_has_no_index(tmp_path):
    from tools.measure import gutenberg_data_pilot as pilot
    m = pilot.method_block("qwen3.6-35b-a3b-q4_k_m")
    assert set(m) == {"model", "prompts", "decoding", "max_tokens", "corrections"}
    assert gi.method_digest(m) == gi.method_digest(json.loads(json.dumps(m)))
    assert gi.method_digest({**m, "max_tokens": 1}) != gi.method_digest(m), "any part of the block moves the key"
    assert pilot.method_block("another-model") != m
    idx = gi.index(_keyed(), VERDICTS, {"a": m, "b": None}, sample={"id": "s", "seed": None}, rubric="r",
                   scored="2026-12-07")
    assert idx["a"]["method_digest"] == gi.method_digest(m)
    assert all(e["method"] == gi.method_digest(m) for e in idx["a"]["entries"])
    assert idx["b"]["method_digest"] is None and idx["b"]["entries"][0]["stratum"][gi.WORK_CENTURY] == gi.UNPLACED
    gi.write(tmp_path, idx)
    assert "NO KEY" in (tmp_path / "index.md").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["a"]["method"] == m
