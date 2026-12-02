"""gutenberg-data's pilot (tools/measure/gutenberg_data_pilot.py; operator,
2026-11-30): the books it picks, and what one chunk gives — Wikidata-shaped
items placed in the text by us, linked only inside their candidates, and
statements whose property is checked."""
from __future__ import annotations

import json

import pytest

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
        pilot.Call('{"e9": "unnamed"}', 0.5, 50, 5),          # e9 is used and never defined: one retry
        pilot.Call('<think>…</think>{"e1": "Q91", "e2": "Q12345"}', 1.0, 400, 20)])
    searched = []

    def search(q, d=None):
        searched.append(q)
        return [{"qid": "Q91", "label": "Abraham Lincoln"}] if "Lincoln" in q else [{"qid": "Q1", "label": "x"}]
    by_id = {"P19": "place of birth", "P569": "date of birth"}
    by_label = {v.casefold(): k for k, v in by_id.items()}
    r = pilot.one_chunk(TEXT, ask=lambda m: next(answers), search=search,
                        prop_ok=lambda p, label: pilot.resolve_property(p, label, by_id, by_label))
    items = {i["id"]: i for i in r.items}
    assert set(items) == {"e1", "e2"} and r.dropped_items == 1
    assert items["e1"]["qid"] == "Q91" and items["e1"]["start"] == 0
    assert items["e2"]["qid"] is None, "a QID outside its candidates is none"
    assert [s["property"] for s in r.statements] == ["P19", "P569", "P99999"]
    assert r.statements[1]["value"] == "1809" and not r.statements[2]["property_known"]
    assert r.statements[0]["property_known_by"] == "id and label"
    assert [c["step"] for c in r.calls] == ["extract", "resolve", "link"] and len(searched) == 2
    assert r.leaked == {"ids": 1, "named": 0, "open": 1}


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


def test_a_wikidata_hit_is_its_item_by_the_record_s_own_uid():
    """2026-12-01 09:00Z: linked 0 % in every language — the records are
    `wikidata:<n>` (app/plugins/wikidata/ids.py), never `wikidata:Q<n>`."""
    from app.plugins.wikidata import ids
    assert pilot.qid_of({"chunk_id": "wikidata:20124:0:1"}) == "Q20124"
    assert pilot.qid_of({"chunk_id": f"wikidata:{ids.native_id_of('P31')}:0:1"}) is None, "a property is no item"
    assert pilot.qid_of({"chunk_id": "gutenberg:not-a-number:0:1"}) is None


def test_a_property_is_known_by_its_id_and_its_label_or_found_by_its_label():
    """2026-12-01 09:00Z: "publisher (P50)", P50 being author, was counted known."""
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE wikidata_entity (id TEXT PRIMARY KEY, kind TEXT, lang TEXT, label TEXT)")
    con.executemany("INSERT INTO wikidata_entity VALUES (?,?,?,?)", [
        ("P50", "property", "en", "author"), ("P123", "property", "en", "publisher"),
        ("P17", "property", "en", "country"), ("Q42", "item", "en", "Douglas Adams")])
    by_id, by_label = pilot.properties(con)
    assert by_id == {"P50": "author", "P123": "publisher", "P17": "country"}
    assert pilot.resolve_property("P50", "author", by_id, by_label) == ("P50", "id and label")
    assert pilot.resolve_property("P50", "publisher", by_id, by_label) == ("P123", "by label")
    assert pilot.resolve_property("P9", "located in", by_id, by_label) == (None, "unknown")
    assert pilot.resolve_property("P17", None, by_id, by_label) == ("P17", "id only")


def test_a_run_whose_candidate_search_cannot_link_stops_before_any_book():
    """München, 2026-12-01 10:00Z: the c20b run linked nothing for an hour."""
    import pytest

    from app import retrieval

    def unavailable(q):
        raise retrieval.CandidatesUnavailable("wikidata: no vector table at /x in this process")
    with pytest.raises(SystemExit, match="no vector table"):
        pilot.probe(unavailable)
    with pytest.raises(SystemExit, match="no wikidata item"):
        pilot.probe(lambda q: [])
    pilot.probe(lambda q: [{"qid": "Q1035"}])


def test_a_chunk_stops_the_run_when_no_candidate_search_can_run():
    import pytest

    from app import retrieval
    answer = pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Abraham Lincoln", "type": "person"}],
                                    "statements": []}), 1.0, 10, 10)

    def unavailable(q, d=None):
        raise retrieval.CandidatesUnavailable("wikidata: the vector leg is withheld")
    with pytest.raises(retrieval.CandidatesUnavailable):
        pilot.one_chunk(TEXT, ask=lambda m: answer, search=unavailable, prop_ok=lambda p, label: "unknown")


def _shown(n):
    return {f"e{i}": {"label": f"x{i}", "candidates": [{"qid": f"Q{i}"}]} for i in range(1, n + 1)}


def test_the_link_step_asks_in_groups_and_halves_one_the_server_refuses():
    """München, 2026-12-01 13:22Z: a chunk's items and their candidate lists in
    one call, over the 35B's 16,384-token context: HTTP 400, twice."""
    import pytest
    asked = []

    def ask(messages):
        part = json.loads(messages[1]["content"].split("Items:\n", 1)[1])
        asked.append(len(part))
        if len(part) > 5:
            raise pilot.ChatRefused(400, "the request exceeds the available context size")
        return pilot.Call(json.dumps({iid: v["candidates"][0]["qid"] for iid, v in part.items()}), 1.0, 10, 5)
    calls: list[dict] = []
    chosen = pilot.link(TEXT, _shown(20), ask=ask, calls=calls)
    assert chosen == {f"e{i}": f"Q{i}" for i in range(1, 21)}
    assert asked == [8, 4, 4, 8, 4, 4, 4], "8, 8, 4 a call; an 8 refused is asked as 4 and 4"
    assert [c.get("refused") for c in calls if "refused" in c] == [8, 8]
    with pytest.raises(pilot.ChatRefused, match="HTTP 400"):
        pilot.link(TEXT, _shown(1), ask=lambda m: (_ for _ in ()).throw(pilot.ChatRefused(400, "bad field")),
                   calls=[])


def test_a_refused_request_keeps_the_server_s_own_words(monkeypatch):
    import pytest

    from app import httpc

    class Answer:
        status_code, text = 400, '{"error":{"code":400,"message":"the request exceeds the available context size"}}'
    monkeypatch.setattr(httpc, "post", lambda *a, **kw: Answer())
    with pytest.raises(pilot.ChatRefused, match="exceeds the available context size") as e:
        pilot._chat(pilot.MODEL_35B)([{"role": "user", "content": "x"}])
    assert e.value.status == 400


def test_b_picks_each_property_from_its_list_and_a_checks_the_pick():
    """The operator's "A+B": the relation in the model's own words, the
    property chosen among the properties found for it; an answer outside
    the list is none; then A's verdict."""
    answers = iter([
        pilot.Call(json.dumps({"items": [
            {"id": "e1", "label": "Abraham Lincoln", "type": "person"},
            {"id": "e2", "label": "Hodgenville", "type": "place"}],
            "statements": [
                {"subject": "e1", "relation": "was born in", "object": "e2"},
                {"subject": "e1", "relation": "was born on", "value": "1809"},
                {"subject": "e1", "relation": "liked", "object": "e2"}]}), 2.0, 300, 120),
        pilot.Call('{"e1": "Q91", "e2": "Q12345"}', 1.0, 100, 10),
        pilot.Call('{"s1": "P19", "s2": "P31", "s3": "none"}', 1.0, 200, 10)])

    def search(q, d=None):
        return [{"qid": "Q91"}] if "Lincoln" in q else [{"qid": "Q12345"}]
    found = {"was born in": [{"pid": "P19", "label": "place of birth"}, {"pid": "P20", "label": "place of death"}],
             "was born on": [{"pid": "P569", "label": "date of birth"}],
             "liked": []}
    seen = []

    def check(pid, *, subject, obj, has_object, value=None):
        seen.append((pid, subject, obj))
        from tools.measure.wikidata_constraints import Verdict
        return Verdict(True) if pid == "P19" else Verdict(None, ["the property is not known"])
    r = pilot.one_chunk(TEXT, ask=lambda m: next(answers), search=search, prop_ok=lambda p, l: (None, "unknown"),
                        find_props=lambda q: found[q], check=check)
    by = {s["relation"]: s for s in r.statements}
    assert by["was born in"]["property"] == "P19" and by["was born in"]["property_known_by"] == "from the list"
    assert by["was born in"]["candidates"] == ["P19", "P20"]
    assert by["was born on"]["property"] is None, "P31 is not in its list: none"
    assert by["liked"]["property_known_by"] == "none" and by["liked"]["candidates"] == []
    assert by["was born in"]["constraints"] == {"verdict": "ok", "why": []}
    assert seen[0] == ("P19", "Q91", "Q12345"), "A checks the pick, with the linked QIDs"
    assert [c["step"] for c in r.calls] == ["extract", "link", "properties", "pick"]


def test_the_property_search_ranks_each_property_by_its_best_row():
    import numpy as np

    from tools.measure.wikidata_constraints import Checker
    entities = {"P19": {"labels": {"en": {"value": "place of birth"}},
                        "descriptions": {"en": {"value": "most specific known birth location"}}},
                "P20": {"labels": {"en": {"value": "place of death"}}}}
    pv = pilot.PropertyVectors(None, Checker(entities.get),
                               np.eye(3, dtype=np.float32), [1000000019, 1000000019, 1000000020])
    got = pv.rank(np.array([0.9, 0.95, 0.2]))
    assert [g["pid"] for g in got] == ["P19", "P20"], "one entry a property, at its best row"
    assert got[0]["label"] == "place of birth" and got[0]["description"].startswith("most specific")


def _book(tmp, folder, statements, *, method="a", calls=None):
    d = tmp / folder / "it"
    d.mkdir(parents=True, exist_ok=True)
    book = {"uid": "gutenberg:7", "title": "Storia di Milano 3", "lang": "it", "model": "m", "seconds": 10.0,
            "chunks_total": 9, "cap": 20, "method": method,
            "chunks": [{"chunk_id": "c1", "items": [{"id": "e1", "surface": "Lodovico", "qid": "Q1"},
                                                     {"id": "e2", "surface": "Milano", "qid": "Q490"}],
                        "statements": statements, "dropped_items": 0,
                        "calls": calls or [{"step": "extract", "s": 4.0, "prompt": 1, "generated": 1}],
                        "search_s": 0.5, "error": None}]}
    (d / "7.json").write_text(json.dumps(book), encoding="utf-8")
    return tmp / folder


def test_a_rescores_saved_books_and_the_comparison_says_what_changed(tmp_path):
    from tools.measure import wikidata_constraints as wc
    before = _book(tmp_path, "c20d", [
        {"subject": "e1", "property": "P570", "property_label": "date of death", "property_resolved": "P570",
         "property_known_by": "id and label", "property_known": True, "object": "e2"},
        {"subject": "e1", "property": "P19", "property_label": "place of birth", "property_resolved": "P19",
         "property_known_by": "id and label", "property_known": True, "object": "e2"}])

    class Fake:
        def check(self, pid, *, subject, obj, has_object, value=None):
            return wc.Verdict(False, ["datatype: P570 takes a time, an item was given"]) if pid == "P570" \
                else wc.Verdict(True)
    doc = pilot.rescore(before, Fake())
    assert [v["verdict"] for v in doc["books"]["it/7.json"]] == ["dropped", "ok"]
    after = _book(tmp_path, "ab", [
        {"subject": "e1", "relation": "was born in", "property": "P19", "property_resolved": "P19",
         "property_known_by": "from the list", "property_known": True, "object": "e2",
         "constraints": {"verdict": "ok", "why": []}},
        {"subject": "e1", "relation": "loved", "property": None, "property_resolved": None,
         "property_known_by": "none", "property_known": False, "object": "e2",
         "constraints": {"verdict": "unchecked", "why": ["the property is not known"]}}],
        method="b", calls=[{"step": "extract", "s": 4.0}, {"step": "properties", "s": 0.3},
                           {"step": "pick", "s": 1.2}])
    text = pilot.compare(before, after)
    row = [line for line in text.splitlines() if line.startswith("| Storia di Milano 3")][0]
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[3:14] == ["2/2", "2/2", "2", "1", "2", "1", "0 (—)", "1", "1 (0)", "0 (0)", "0"], cells
    assert cells[-1] == "1.5", "B's seconds a chunk: the property search and the pick"
    assert "dropped by A" in pilot.report(before)



def test_the_candidates_are_named_first_then_both_dense_lists_in_turn():
    """München's diagnosis (2026-12-01): "Bergamo — City" found the province
    and no Q628; by name, Q628 is first."""
    c = lambda q, via="x": {"qid": q, "via": via}  # noqa: E731
    by_name = [c(f"Q{i}", "name") for i in range(1, 9)]
    bare, described = [c("Q2"), c("Q20"), c("Q21")], [c("Q30"), c("Q20"), c("Q31")]
    got = [x["qid"] for x in pilot.merge_candidates(by_name, bare, described, cap=12, by_name_first=6)]
    assert got[:6] == ["Q1", "Q2", "Q3", "Q4", "Q5", "Q6"], "named first, at most six"
    assert got[6:10] == ["Q30", "Q20", "Q21", "Q31"], "then the dense lists in turn, once each QID"
    assert got[10:] == ["Q7", "Q8"], "then the rest named"
    assert len(pilot.merge_candidates(by_name * 3, bare * 5, described, cap=12)) <= 12


def test_a_compound_name_is_broken_into_parts_and_its_kind_may_be_implied():
    """The operator's example: "Cappuccini di porta Vercellina", a monastery
    (not named in the passage) of the Capuchins in porta Vercellina."""
    text = "Andarono ai Cappuccini di porta Vercellina, poi tornarono."
    answers = iter([
        pilot.Call(json.dumps({"items": [
            {"id": "e1", "label": "Cappuccini di porta Vercellina", "type": "organization"},
            {"id": "e2", "label": "Cappuccini", "type": "organization"},
            {"id": "e3", "label": "porta Vercellina", "type": "place"},
            {"id": "e4", "label": "monastery", "type": "concept", "implied": True},
            {"id": "e5", "label": "friary", "type": "concept", "implied": True},
            {"id": "e6", "label": "Duomo di Milano", "type": "place"}],
            "statements": [
                {"subject": "e1", "property": "P31", "property_label": "instance of", "object": "e4"},
                {"subject": "e1", "property": "P611", "property_label": "religious order", "object": "e2"},
                {"subject": "e1", "property": "P276", "property_label": "location", "object": "e3"},
                {"subject": "e4", "property": "P279", "property_label": "subclass of", "object": "e5"}]}),
            2.0, 300, 120),
        pilot.Call('{"e2": "Q1", "e3": "Q2", "e4": "Q44613"}', 1.0, 100, 10)])
    found = {"Cappuccini": [{"qid": "Q1"}], "porta Vercellina": [{"qid": "Q2"}], "monastery": [{"qid": "Q44613"}]}
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: found.get(q, []),
                        prop_ok=lambda p, label: (p, "id and label"))
    items = {i["id"]: i for i in r.items}
    assert items["e4"]["implied"] and items["e4"]["start"] is None and items["e4"]["qid"] == "Q44613"
    assert "e5" not in items, "an implied item no named whole points at is dropped"
    assert "e6" not in items, "a name not in the passage, not implied, is dropped as before"
    assert r.dropped_items == 2 and r.implied_seen == 2 and r.implied_dropped == 1
    assert [s["property"] for s in r.statements] == ["P31", "P611", "P276"], "nothing ABOUT the implied kind"
    assert items["e1"]["qid"] is None, "the whole stays unlinked: Wikidata lacks it"


def test_a_new_item_is_one_wikidata_lacks_joined_to_a_linked_one():
    chunk = {"items": [{"id": "e1", "qid": None}, {"id": "e2", "qid": "Q1"}, {"id": "e3", "qid": "Q2"},
                       {"id": "e4", "qid": "Q44613", "implied": True}, {"id": "e5", "qid": None}],
             "statements": [{"subject": "e1", "object": "e2"}, {"subject": "e1", "object": "e4"},
                            {"subject": "e1", "object": "e3"}, {"subject": "e2", "object": "e3"},
                            {"subject": "e5", "value": "1500"}]}
    verdicts = [{"verdict": "unchecked"}, {"verdict": "ok"}, {"verdict": "dropped"}, {"verdict": "ok"},
                {"verdict": "ok"}]
    assert pilot.new_items(chunk, verdicts) == (1, 2, 1), \
        "e1: two statements kept to linked items (one dropped by A); e5 joins nothing; one implied"


def test_the_properties_named_by_the_phrase_come_first():
    """München, 2026-12-01: "died in" by dense search alone gave causes and
    manners of death and no P20; P20's alias "died in" names it."""
    import numpy as np

    from tools.measure.wikidata_constraints import Checker
    entities = {"P20": {"labels": {"en": {"value": "place of death"}}, "datatype": "wikibase-item"},
                "P1196": {"labels": {"en": {"value": "manner of death"}}, "datatype": "wikibase-item"},
                "P509": {"labels": {"en": {"value": "cause of death"}}, "datatype": "wikibase-item"}}
    pv = pilot.PropertyVectors(None, Checker(entities.get), np.eye(3, dtype=np.float32),
                               [1000001196, 1000000509, 1000000020])
    got = pv.rank(np.array([0.9, 0.8, 0.1]), named=[1000000020])
    assert [g["pid"] for g in got] == ["P20", "P1196", "P509"]
    assert got[0]["via"] == "name" and got[1]["via"] == "dense" and got[0]["datatype"] == "wikibase-item"


@pytest.mark.parametrize("st, first", [
    ({"object": "e2"}, "P20"),                  # "died in" Milano: an item
    ({"value": "28 dicembre 1523"}, "P570"),    # "died on" a date: a time
    ({"value": "4000"}, "P570"),                # a year reads as a date first, a number next
])
def test_a_statements_candidates_are_ordered_by_what_its_object_fits(st, first):
    cands = [{"pid": "P1120", "datatype": "quantity"}, {"pid": "P570", "datatype": "time"},
             {"pid": "P20", "datatype": "wikibase-item"}, {"pid": "P9", "datatype": None}]
    got = [c["pid"] for c in pilot.by_datatype(cands, st)]
    assert got[0] == first and sorted(got) == sorted(c["pid"] for c in cands), "a reorder, nothing removed"


def test_every_property_record_the_manifest_holds_is_searched_by_name():
    """München, 2026-12-01: P20 and P570 are held and named, not yet embedded;
    by name restricted to the embedded ids found neither."""
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE documents (uid TEXT PRIMARY KEY, native_id TEXT)")
    for native in ["42", "100000002", "100009999", "1000000020", "1000000570", "1000014956", "2000000001"]:
        con.execute("INSERT INTO documents VALUES (?, ?)", (f"wikidata:{native}", native))
    con.execute("INSERT INTO documents VALUES ('other:1000000031', '1000000031')")
    assert pilot.property_book_ids(con) == [1000000020, 1000000570, 1000014956], \
        "the properties alone: no nine-digit item sorting among them, no other source"
    plan = " ".join(r[3] for r in con.execute(
        "EXPLAIN QUERY PLAN SELECT native_id FROM documents WHERE uid >= ? AND uid < ?", ("a", "b")))
    assert "USING INDEX" in plan and "SCAN" not in plan, plan


def test_the_report_reads_bs_call_entries_and_a_refused_one(tmp_path):
    """München, 2026-12-01 00:10Z: the A+B run's report stopped at KeyError
    'generated' — B's "properties" entry carries no tokens."""
    out = _book(tmp_path, "ab", [], method="b", calls=[
        {"step": "extract", "s": 4.0, "prompt": 10, "generated": 40},
        {"step": "properties", "s": 0.3, "phrases": 2},
        {"step": "pick", "refused": 8, "why": "context"},
        {"step": "pick", "s": 1.0, "prompt": 5, "generated": 10}])
    text = pilot.report(out)
    row = [line for line in text.splitlines() if line.startswith("| it |")][0]
    assert row.rstrip(" |").endswith("10"), "50 tokens in 5 s of model calls"


def test_an_implied_flag_written_as_a_string_counts():
    """A model may write "implied": "true"; it was dropped as a name not placed."""
    text = "I Cappuccini di porta Vercellina."
    answers = iter([pilot.Call(json.dumps({"items": [
        {"id": "e1", "label": "Cappuccini di porta Vercellina", "type": "place"},
        {"id": "e2", "label": "monastery", "type": "concept", "implied": "true"}],
        "statements": [{"subject": "e1", "property": "P31", "property_label": "instance of", "object": "e2"}]}),
        1.0, 1, 1), pilot.Call("{}", 1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [],
                        prop_ok=lambda p, label: (p, "id and label"))
    assert [i["id"] for i in r.items] == ["e1", "e2"] and r.implied_seen == 1 and r.implied_dropped == 0


def test_an_external_identifier_is_never_offered_to_a_statement():
    """München, 2026-12-02: "was duke of" got DUC ID, INDUCKS character ID…"""
    import numpy as np

    from tools.measure.wikidata_constraints import Checker
    entities = {"P1": {"datatype": "external-id"}, "P39": {"datatype": "wikibase-item"},
                "P2": {"datatype": "url"}, "P97": {"datatype": "wikibase-item"}}
    pv = pilot.PropertyVectors(None, Checker(entities.get), np.eye(4, dtype=np.float32),
                               [1000000001, 1000000039, 1000000002, 1000000097])
    got = pv.rank(np.array([0.9, 0.8, 0.7, 0.6]), named=[1000000001])
    assert [g["pid"] for g in got] == ["P39", "P97"]


def test_a_pick_from_the_core_is_taken_and_the_core_is_shown_once_a_call():
    """"was duke of Milano" names no property; P39 position held is the core's."""
    prompts = []
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Lodovico", "type": "person"},
                                         {"id": "e2", "label": "Milano", "type": "place"}],
                               "statements": [{"subject": "e1", "relation": "was duke of", "object": "e2"},
                                              {"subject": "e1", "relation": "had", "object": "e2"}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Q1", "e2": "Q490"}', 1.0, 1, 1),
        pilot.Call('{"s1": "P39", "s2": "P9999"}', 1.0, 1, 1)])

    def ask(messages):
        prompts.append(messages[-1]["content"])
        return next(answers)

    class Props:
        def __call__(self, q):
            return [{"pid": "P1", "label": "DUC ID", "datatype": "wikibase-item"}]

        def core(self):
            return [{"pid": "P39", "label": "position held", "datatype": "wikibase-item"}]
    text = "Lodovico, duca di Milano, aveva Milano."
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: [{"qid": "Q1"}] if q == "Lodovico" else [{"qid": "Q490"}],
                        prop_ok=lambda p, label: (None, "unknown"), find_props=Props())
    by = {st["relation"]: st for st in r.statements}
    assert by["was duke of"]["property"] == "P39" and by["was duke of"]["property_known_by"] == "from the core"
    assert by["had"]["property"] is None, "outside its list and the core: none"
    assert by["had"]["new_relationship"] and by["had"]["at"]["subject"] == [0, 8], \
        "kept as a new relationship, where it stands (the operator: keep events as relationships)"
    assert prompts[-1].count("Core properties") == 1 and '"P39"' in prompts[-1]


def test_a_statements_date_is_its_qualifier_and_links_its_items_in_their_time():
    """The Italian book, chunk 13: "in questo stesso anno 1523, col carattere di
    luogotenente generale cesareo" -> P39 with P580 1523; and "Francia" in 1523
    brings the Kingdom of France before the Republic."""
    from tools.measure import periods
    from tests.test_periods import ENTITIES
    text = "In questo stesso anno 1523 il Lannoy, luogotenente di Francia, venne a Milano."
    shown = []
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Lannoy", "type": "person"},
                                         {"id": "e2", "label": "Francia", "type": "place"}],
                               "statements": [
                                   {"subject": "e1", "property": "P39", "property_label": "position held",
                                    "object": "e2", "when": {"start": "1523"}},
                                   {"subject": "e1", "property": "P570", "property_label": "date of death",
                                    "value": "1527", "when": {"point": "qualche tempo dopo"}}]}), 1.0, 1, 1),
        pilot.Call('{"e2": "Q70972"}', 1.0, 1, 1)])

    def ask(messages):
        shown.append(messages[-1]["content"])
        return next(answers)
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: [{"qid": "Q142"}, {"qid": "Q70972"}] if q == "Francia" else [],
                        prop_ok=lambda p, label: (p, "id and label"),
                        check=lambda pid, **kw: __import__("tools.measure.wikidata_constraints", fromlist=["x"]).Verdict(True),
                        entity=ENTITIES.get, book=periods.Period(1800, 1900, "the book's catalogue"))
    items = {i["id"]: i for i in r.items}
    assert items["e2"]["period"] == {"years": "1523", "source": "the statement"}, "the passage's date, not the book's"
    assert shown[-1].index('"Q70972"') < shown[-1].index('"Q142"') and "987–1792" in shown[-1]
    assert r.statements[0]["qualifiers"] == {"P580": "1523"}
    assert "qualifiers" not in r.statements[1] and r.statements[1]["qualifiers_dropped"], "a date that reads as none"


def test_a_new_relationship_is_never_checked_by_a_and_its_phrases_are_counted(tmp_path):
    """The operator, 2026-12-02: "Keep events as relationships" — "Lautrec |
    headed to | Piacenza", "Morone | paid ransom | ventimila ducati"."""
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Lautrec", "type": "person"},
                                         {"id": "e2", "label": "Piacenza", "type": "place"}],
                               "statements": [{"subject": "e1", "relation": "headed to", "object": "e2",
                                               "when": {"point": "1522"}}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Q1", "e2": "Q2"}', 1.0, 1, 1),
        pilot.Call('{"s1": "none"}', 1.0, 1, 1)])
    checked = []

    def check(pid, **kw):
        checked.append(pid)
        from tools.measure.wikidata_constraints import Verdict
        return Verdict(True)
    text = "Lautrec si diresse a Piacenza nel 1522."
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [{"qid": "Q1" if q == "Lautrec" else "Q2"}],
                        prop_ok=lambda p, label: (None, "unknown"), find_props=lambda q: [], check=check)
    st = r.statements[0]
    assert st["new_relationship"] and st["relation"] == "headed to" and st["qualifiers"] == {"P585": "1522"}
    assert st["constraints"]["verdict"] == "relationship" and checked == [], "A does not check it"
    _book(tmp_path, "rel", [st, {**st, "relation": "Headed to"}, {**st, "relation": "paid ransom"}], method="b")
    text = pilot.report(tmp_path / "rel")
    assert "New relationships: 3 in 2 phrases" in text and "- headed to — 2" in text
    assert pilot.book_row(tmp_path / "rel", tmp_path / "rel" / "it" / "7.json")["relationships"] == 3


def test_both_extract_prompts_ask_for_each_list_member_and_a_named_treaty():
    """The operator, 2026-12-02, "Add it to the next run": the Treaty of Aachen
    passage (Italian book, chunk 159) kept Piacenza and lost Parma, Guastalla
    and the treaty."""
    for prompt in (pilot.EXTRACT, pilot.EXTRACT_B):
        assert "Each member of a list is an item" in prompt and "Parma" in prompt and "Guastalla" in prompt
        assert "named treaty or agreement" in prompt
        assert pilot.COMPOUND in prompt and pilot.WHEN in prompt, "the rules before it kept"


def test_a_list_of_members_gives_each_its_statement():
    text = ("Col trattato di Aquisgrana del 1748 si cedettero i ducati di Parma, Piacenza e Guastalla, "
            "da erigersi in sovranità a favore dell'infante don Filippo.")
    answers = iter([
        pilot.Call(json.dumps({"items": [
            {"id": "e1", "label": "trattato di Aquisgrana", "type": "event"},
            {"id": "e2", "label": "Parma", "type": "place"}, {"id": "e3", "label": "Piacenza", "type": "place"},
            {"id": "e4", "label": "Guastalla", "type": "place"}, {"id": "e5", "label": "don Filippo", "type": "person"}],
            "statements": [{"subject": e, "relation": "was ceded to", "object": "e5", "when": {"point": "1748"}}
                           for e in ("e2", "e3", "e4")]}), 1.0, 1, 1),
        pilot.Call("{}", 1.0, 1, 1),
        pilot.Call('{"s1": "none", "s2": "none", "s3": "none"}', 1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [{"qid": "Q9"}],
                        prop_ok=lambda p, label: (None, "unknown"), find_props=lambda q: [])
    assert {i["surface"] for i in r.items} >= {"trattato di Aquisgrana", "Parma", "Piacenza", "Guastalla"}
    assert [st["subject"] for st in r.statements] == ["e2", "e3", "e4"]
    assert all(st["qualifiers"] == {"P585": "1748"} for st in r.statements)


def test_a_leaked_id_is_named_on_one_retry_or_its_statement_kept_open():
    """The operator, 2026-12-02, "I agree": "tregua quinquennale | concluded
    according to | e36", "Carlo Lannoy | succeeded e1 in command"."""
    text = "Carlo Lannoy succedette al Pescara nel comando. Poi la tregua fu conclusa secondo quanto stabilito."
    prompts = []
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e2", "label": "Carlo Lannoy", "type": "person"},
                                         {"id": "e3", "label": "tregua", "type": "event"}],
                               "statements": [
                                   {"subject": "e2", "relation": "succeeded e1 in command"},
                                   {"subject": "e3", "relation": "concluded according to", "object": "e36"}]}),
                   1.0, 1, 1),
        pilot.Call('{"e1": {"label": "Pescara", "type": "person"}, "e36": "unnamed"}', 1.0, 1, 1),
        pilot.Call('{"e1": "Q1", "e2": "Q2", "e3": "Q3"}', 1.0, 1, 1),
        pilot.Call('{"s1": "none", "s2": "none"}', 1.0, 1, 1)])

    def ask(messages):
        prompts.append(messages[-1]["content"])
        return next(answers)
    checked = []

    def check(pid, **kw):
        checked.append(kw)
        from tools.measure.wikidata_constraints import Verdict
        return Verdict(None, ["value type: the value is not linked"])
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: [{"qid": "Q1"}, {"qid": "Q2"}, {"qid": "Q3"}],
                        prop_ok=lambda p, label: (None, "unknown"),
                        find_props=lambda q: [{"pid": "P1365", "label": "replaces", "datatype": "wikibase-item"}],
                        check=check)
    items = {i["id"]: i for i in r.items}
    assert items["e1"]["surface"] == "Pescara" and items["e1"]["named_on_retry"] and items["e1"]["qid"] == "Q1"
    first, second = r.statements
    assert first["object"] == "e1" and first["relation"] == "succeeded in command", "the id taken out of the words"
    assert second["somevalue"] and second["object"] is None and "value" not in second
    assert second["open"]["referent"] == "e36" and second["open"]["why"] == "referent not named in the passage"
    lo, hi = second["open"]["evidence"]
    assert text[lo:hi].startswith("Poi la tregua") and text[lo:hi].endswith(".")
    assert r.leaked == {"ids": 2, "named": 1, "open": 1}
    assert '"e1"' in prompts[1] and '"e36"' in prompts[1] and "Ids not defined" in prompts[1]
    assert "an unknown value" in prompts[-1], "the pick sees an unknown value, not the id"
