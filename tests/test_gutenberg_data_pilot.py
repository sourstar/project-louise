"""gutenberg-data's pilot (tools/measure/gutenberg_data_pilot.py; operator,
2026-11-30): the books it picks, and what one chunk gives — Wikidata-shaped
items placed in the text by us, linked only inside their candidates, and
statements whose property is checked."""
from __future__ import annotations

import json

from tools.measure import gutenberg_data_pilot as pilot

TEXT = "Abraham Lincoln was born in Hodgenville, Kentucky, in 1809."


def test_the_books_are_picked_by_a_fixed_seed_whatever_the_order():
    uids = [f"gutenberg:{i}" for i in range(40)]
    assert pilot.pick(uids) == pilot.pick(list(reversed(uids)))
    assert len(pilot.pick(uids)) == pilot.BOOKS


def test_round_robin_covers_every_language_first():
    order = pilot.round_robin({"en": ["a", "b"], "zh": ["c"], "fr": []}, ("en", "zh", "fr"))
    assert order == [("en", "a"), ("zh", "c"), ("en", "b")]


def test_an_item_is_placed_by_us_and_one_not_in_the_text_is_dropped():
    assert pilot.place("Hodgenville", TEXT) == (28, 39)
    assert pilot.place("abraham lincoln", TEXT) == (0, 15)
    assert pilot.place("Springfield", TEXT) is None


def test_one_chunk_gives_wikidata_shaped_facts():
    answers = iter([
        pilot.Call(json.dumps({"items": [
            {"id": "e1", "label": "Abraham Lincoln", "type": "person", "description": "president"},
            {"id": "e2", "label": "Hodgenville", "type": "place"},
            {"id": "e3", "label": "Springfield", "type": "place"}],
            "statements": [
                {"subject": "e1", "property": "P19", "property_label": "place of birth", "object": "e2"},
                {"subject": "e1", "property": "P569", "property_label": "date of birth", "value": "1809"},
                {"subject": "e9", "property": "P19", "object": "e2"},
                {"subject": "e1", "property": "P99999", "object": "e2"}]}), 2.0, 300, 120),
        pilot.Call('<think>…</think>{"e1": "Q91", "e2": "Q12345"}', 1.0, 400, 20)])
    searched = []

    def search(q):
        searched.append(q)
        return [{"qid": "Q91", "label": "Abraham Lincoln"}] if "Lincoln" in q else [{"qid": "Q1", "label": "x"}]
    r = pilot.one_chunk(TEXT, ask=lambda m: next(answers), search=search, prop_ok=lambda p: p in ("P19", "P569"))
    items = {i["id"]: i for i in r.items}
    assert set(items) == {"e1", "e2"} and r.dropped_items == 1
    assert items["e1"]["qid"] == "Q91" and items["e1"]["start"] == 0
    assert items["e2"]["qid"] is None, "a QID outside its candidates is none"
    assert [s["property"] for s in r.statements] == ["P19", "P569", "P99999"]
    assert r.statements[1]["value"] == "1809" and not r.statements[2]["property_known"]
    assert [c["step"] for c in r.calls] == ["extract", "link"] and len(searched) == 2


def test_the_report_reads_the_books_written(tmp_path):
    book = {"uid": "gutenberg:6812", "title": "Lincoln", "lang": "en", "model": pilot.MODEL_35B, "seconds": 3.0,
            "chunks": [{"chunk_id": "c0", "text_hash": "0" * 32, "chars": len(TEXT), "dropped_items": 0,
                        "search_s": 0.1, "error": None,
                        "calls": [{"step": "extract", "s": 2.0, "prompt": 300, "generated": 120}],
                        "items": [{"id": "e1", "surface": "Abraham Lincoln", "qid": "Q91"},
                                  {"id": "e2", "surface": "Hodgenville", "qid": None}],
                        "statements": [{"subject": "e1", "property": "P19", "property_label": "place of birth",
                                        "property_known": True, "object": "e2"}]}]}
    (tmp_path / "en").mkdir()
    (tmp_path / "en" / "6812.json").write_text(json.dumps(book), encoding="utf-8")
    text = pilot.report(tmp_path)
    assert "| en | louise-chat-qwen3.6-35b-a3b | 1 | 1 | 2 | 50% | 1 | 100% |" in text
    assert "Abraham Lincoln (Q91) — place of birth (P19) — Hodgenville (—)" in text


def test_a_capped_book_reads_its_chunks_spread_from_first_to_last():
    assert pilot.spread(5, None) == [0, 1, 2, 3, 4]
    assert pilot.spread(5, 9) == [0, 1, 2, 3, 4]
    assert pilot.spread(101, 5) == [0, 25, 50, 75, 100]
    assert pilot.spread(300, 20)[0] == 0 and pilot.spread(300, 20)[-1] == 299 and len(pilot.spread(300, 20)) == 20
