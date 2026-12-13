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


KEY = "sha256:" + "a" * 64
W = "sha256:" + "1" * 64


def test_an_entry_is_09_s_shape_units_per_book_and_r_is_computed_never_written():
    es = gi.entries(_keyed(), VERDICTS, KEY, "a", sample={"id": "gdata-blind-1 n=100", "seed": None},
                    rubric="Judge…", scored="2026-12-07")
    assert [e["stratum"] for e in es] == [EN18, IT19], "sorted by the canonical stratum"
    it = es[1]
    assert set(it) == {"method", "stratum", "units", "sample", "rubric", "scored", "carried_from"}
    assert it["units"] == [[1, 1, 0], [1, 0, 1]], "[good, wrong, unsure] per book, in the sample's order"
    assert it["rubric"]["text"] == "Judge…" and len(it["rubric"]["sha256"]) == 64 and it["carried_from"] is None
    from app.hold import reliability
    reliability.validate(es)                     # the shared code accepts them as a Codex's list
    got = gi.computed(it)
    assert got["R"] == 0.5 and got["good_of_judged"] == pytest.approx(2 / 3), "correct over TOTAL, unsure in it"
    assert got["books"] == 2 and "R" not in it
    assert gi.computed(es[0])["ci95"] is None, "one book: no interval"


def test_the_interval_is_the_shared_reader_s_over_books():
    """The figures are the shared reader's (app/hold/reliability.py), so this
    tool and every page agree; over books, wider than one over facts."""
    from app.hold import reliability
    books = [[10, 0, 0]] * 7 + [[0, 10, 0]] * 3
    e = reliability.entry(KEY, books, sample_id="s", rubric=b"r", scored="2026-12-12", stratum=IT19)
    got = gi.computed(e)
    assert got["ci95"] == [float(x) for x in reliability.interval(e)]
    from tools.measure import gdata_blind
    wlo, whi = gdata_blind.wilson(70, 100)
    lo, hi = got["ci95"]
    assert lo < 0.7 < hi and (hi - lo) > 1.5 * (whi - wlo), "an interval over 100 facts would claim too much"


def test_the_key_is_the_author_model_weights_and_every_prompt_never_the_pilot_s_code(tmp_path, monkeypatch):
    """Architecture, 2026-12-12: the key is H of the claim's author (kind, id,
    model, prompt); the pilot's version and temperature stay in the claim."""
    from app.hold import annotations, reliability
    from tools.measure import gutenberg_data_pilot as pilot
    m = pilot.claim_method("Qwen3.6-35B-A3B-Q4_K_M", W)
    assert set(m) == set(annotations.MODEL_METHOD_KEYS) and m["temperature"] == "0"
    assert m["prompt"] == reliability.prompts_digest(pilot.prompt_hashes())
    assert len(pilot.prompt_hashes()) == len(pilot.PROMPT_NAMES) == 17
    key = gi.author_key(m)
    assert key == reliability.method_digest({k: m[k] for k in ("kind", "id", "model", "prompt")})
    assert gi.author_key({**m, "version": m["version"] + 1}) == key, "the pilot's code is not the author"
    assert gi.author_key(pilot.claim_method("Qwen3.6-35B-A3B-Q4_K_M", "sha256:" + "2" * 64)) != key
    monkeypatch.setattr(pilot, "EXTRACT", pilot.EXTRACT + " ")
    assert gi.author_key(pilot.claim_method("Qwen3.6-35B-A3B-Q4_K_M", W)) != key, "any prompt: a new author"
    idx = gi.index(_keyed(), VERDICTS, {"a": m, "b": None}, sample={"id": "s", "seed": None}, rubric="r",
                   scored="2026-12-07")
    assert idx["a"]["method_digest"] == key and all(e["method"] == key for e in idx["a"]["entries"])
    assert idx["b"]["method_digest"] is None and idx["b"]["entries"][0]["stratum"][gi.WORK_CENTURY] == gi.UNPLACED
    gi.write(tmp_path, idx)
    assert "NO KEY" in (tmp_path / "index.md").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["a"]["method"] == m


def test_a_model_whose_weights_cannot_be_named_has_no_author(monkeypatch):
    from app.hold import step_create
    from tools.measure import gutenberg_data_pilot as pilot

    def away(*a, **k):
        raise step_create.CodexError("VeGa names no load of m")
    monkeypatch.setattr(step_create, "load_in_force", away)
    method, why = pilot.author_of_model("m")
    assert method is None and "VeGa names no load" in why
    monkeypatch.setattr(step_create, "load_in_force", lambda *a, **k: type("Run", (), {"weights": W})())
    monkeypatch.setattr(step_create, "describer_label", lambda *a, **k: "Qwen3.6-35B-A3B-Q4_K_M")
    method, why = pilot.author_of_model("m")
    assert why is None and method["model"] == W and method["id"] == "Qwen3.6-35B-A3B-Q4_K_M"
