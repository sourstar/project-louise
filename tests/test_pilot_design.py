"""The design note's pieces, measured (the operator, 2026-12-02, "9. Do it
but monitor the effort"): (a) the search cache, (b) one sense per book in
shadow, (c) potential entities at three trust levels, (d) groups by
Gutenberg's own subjects resolved in a second pass."""
from __future__ import annotations

import json
import threading

from tools.measure import gutenberg_data_pilot as pilot
from tools.measure import pilot_cache, pilot_entities as pe


def test_a_search_is_asked_once_and_read_back_under_the_same_version(tmp_path):
    asked = []

    def search(q, d=None):
        asked.append((q, d))
        return [{"qid": "Q490", "label": q}]
    cache = pilot_cache.SearchCache(tmp_path / "c.sqlite", "v1")
    cached = pilot_cache.items(cache, search)
    threads = [threading.Thread(target=lambda: cached("Milano", "city")) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert cached("Milano", "city") == [{"qid": "Q490", "label": "Milano"}]
    assert cached("Milano") == [{"qid": "Q490", "label": "Milano"}], "another description is another search"
    s = cache.stats()
    assert s["hits"] + s["misses"] == 6 and s["misses"] == len(asked) and ("Milano", None) in asked
    assert s["bytes"] > 0
    cache.close()
    later = pilot_cache.SearchCache(tmp_path / "c.sqlite", "v2")      # a write to the collection meanwhile
    pilot_cache.items(later, search)("Milano", "city")
    assert later.stats()["misses"] == 1, "a new version misses: nothing stale is read"


def test_the_property_search_through_the_cache_keeps_its_core(tmp_path):
    class Find:
        def __call__(self, q):
            return [{"pid": "P20"}]

        def core(self):
            return [{"pid": "P39"}]
    props = pilot_cache.Properties(pilot_cache.SearchCache(tmp_path / "c.sqlite", "v"), Find())
    assert props("died in") == props("died in") == [{"pid": "P20"}] and props.core() == [{"pid": "P39"}]


def test_one_sense_per_book_is_counted_in_shadow():
    sense: dict = {}
    calls = [{"step": "link", "s": 4.0, "items": 4}]
    first = [{"surface": "Milano", "qid": "Q490"}, {"surface": "Francia", "qid": "Q142"},
             {"surface": "Sforza", "qid": None}, {"surface": "il Moro", "qid": "Q1", "before": True}]
    assert pe.one_sense(sense, first, calls, 3.0)["known"] == 0
    assert sense == {"milano": "Q490", "francia": "Q142"}, "a QID is remembered, never a none, nor a carried item"
    again = [{"surface": "MILANO", "qid": "Q490"}, {"surface": "Francia", "qid": "Q70972"},
             {"surface": "Milano", "qid": None}, {"surface": "Pavia", "qid": "Q1"}]
    got = pe.one_sense(sense, again, calls, 2.0)
    assert {k: got[k] for k in ("known", "agree", "disagree", "would_link")} == \
        {"known": 3, "agree": 1, "disagree": 1, "would_link": 1}
    assert got["s_saved"] == 3 * (0.5 + 1.0)
    assert sense["francia"] == "Q142" and sense["pavia"] == "Q1", "the first link stands"


def _book(lcsh, chunks):
    return {"uid": "u", "lang": "it", "subjects": {"LCSH": lcsh, "LCC": []}, "chunks": chunks}


def test_potential_entities_at_three_trust_levels_with_every_mention():
    book = _book([], [
        {"chunk_id": "c1", "items": [
            {"id": "e1", "surface": "Contrada de' Due Muri", "type": "place", "qid": None, "start": 3, "end": 24},
            {"id": "e2", "surface": "Milano", "type": "place", "qid": "Q490", "start": 30, "end": 36},
            {"id": "k1", "surface": "monastero", "type": "concept", "qid": None, "start": None, "implied": True},
            {"id": "p1", "surface": "Lodovico", "type": "person", "qid": None, "start": None, "before": True}],
         "unplaced": [{"label": "la Contrada de' Due Muri", "type": "place"}, {"label": "Bicocca", "type": "event"}]},
        {"chunk_id": "c2", "items": [
            {"id": "e1", "surface": "contrada de' due muri", "type": "place", "qid": None, "start": 0, "end": 21}],
         "unplaced": [{"label": "Bicocca", "type": "event", "description": "a battle"}]}])
    got = {(e["name"], e["level"]): e for e in pe.potential(book)}
    assert set(got) == {("Contrada de' Due Muri", "placed"), ("la Contrada de' Due Muri", "not in passage"),
                        ("Bicocca", "not in passage"), ("monastero", "implied")}
    assert len(got[("Contrada de' Due Muri", "placed")]["mentions"]) == 2
    assert [m["chunk_id"] for m in got[("Bicocca", "not in passage")]["mentions"]] == ["c1", "c2"]


def test_books_grouped_by_their_own_subjects_share_entities_in_any_order(tmp_path):
    item = lambda s: {"id": "e1", "surface": s, "type": "place", "qid": None, "start": 0, "end": 1}  # noqa: E731
    books = {"it/1.json": _book(["Milan (Italy) -- History -- 1535-1796"], [{"chunk_id": "a", "items": [item("Porta Tosa")]}]),
             "it/2.json": _book(["Milan (Italy) -- Description"], [{"chunk_id": "b", "items": [item("Porta Tosa")]}]),
             "it/3.json": _book(["Poetry"], [{"chunk_id": "c", "items": [item("Porta Tosa")]}])}
    for rel, b in books.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(json.dumps(b), encoding="utf-8")
    paths = sorted(tmp_path.glob("*/*.json"))
    doc = pe.write_groups(tmp_path, paths)
    again = pe.write_groups(tmp_path, list(reversed(paths)))
    assert doc["groups"] == again["groups"], "the second pass does not depend on the order read"
    (g,) = doc["groups"]
    assert g["group"] == "LCSH: Milan (Italy)" and g["books"] == ["it/1.json", "it/2.json"]
    assert [(e["name"], e["books"]) for e in g["shared_entities"]] == [("Porta Tosa", ["it/1.json", "it/2.json"])]
    assert (tmp_path / pe.GROUPS_FILE).is_file() and doc["bytes"] > 0


def test_the_report_says_each_piece_and_its_effort(tmp_path):
    book = {**_book(["Milan (Italy) -- History"], [
        {"chunk_id": "c1", "items": [{"id": "e1", "surface": "Porta Tosa", "type": "place", "qid": None,
                                      "start": 0, "end": 10}],
         "unplaced": [], "statements": [], "calls": [], "search_s": 0.0, "dropped_items": 0,
         "one_sense": {"known": 2, "agree": 1, "disagree": 0, "would_link": 1, "s_saved": 3.5}}]),
        "title": "t", "model": "m", "seconds": 1.0, "cache": {"hits": 3, "misses": 1, "saved_s": 2.0}}
    (tmp_path / "it").mkdir()
    (tmp_path / "it" / "1.json").write_text(json.dumps(book), encoding="utf-8")
    text = "\n".join(pilot.design_summary(tmp_path))
    assert "(a) search cache: 3 hits of 4 searches (75%), 2 s saved" in text
    assert "agrees 1, disagrees 0, would link 1" in text and "would save 4 s" in text
    assert "(c) potential entities: placed 1 (1 mentions)" in text and (tmp_path / pe.POTENTIAL_FILE).is_file()
    assert "(d) groups by Gutenberg's subjects: 0 of two books or more" in text
