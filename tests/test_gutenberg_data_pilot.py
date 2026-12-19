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

    from app.ask import retrieval

    def unavailable(q):
        raise retrieval.CandidatesUnavailable("wikidata: no vector table at /x in this process")
    with pytest.raises(SystemExit, match="no vector table"):
        pilot.probe(unavailable)
    with pytest.raises(SystemExit, match="no wikidata item"):
        pilot.probe(lambda q: [])
    pilot.probe(lambda q: [{"qid": "Q1035"}])


def test_a_chunk_stops_the_run_when_no_candidate_search_can_run():
    import pytest

    from app.ask import retrieval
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

    from app.engines import httpc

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
    assert by["was born in"]["constraints"] == {"verdict": "ok", "why": [], "via": []}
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
        prompts.append("\n\n".join(m["content"] for m in messages))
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
    assert items["e2"]["period"] == {"years": "1523", "source": "the statement", "removes": True,
                                     "removed": [{"qid": "Q142", "dates": "1958–"}]}, "the passage's date, not the book's"
    assert '"Q70972"' in shown[-1] and '"Q142"' not in shown[-1] and "987–1792" in shown[-1], \
        "the Republic, of 1958, is out of the period: removed before the pick (the operator, 2026-12-02)"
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


# ---- the operator's decisions of 2026-12-02: pronouns, values as text, events --

def test_runs_of_consecutive_chunks_keep_a_chunk_s_previous_one():
    assert pilot.spread(300, 20, 1) == pilot.spread(300, 20)
    got = pilot.spread(300, 20, 2)
    assert len(got) == 20 and got[0] == 0 and got[-1] == 299
    assert all(i + 1 in got or i - 1 in got for i in got), "every chunk read with a neighbour"
    assert pilot.spread(5, None, 2) == [0, 1, 2, 3, 4]


def test_a_pronoun_takes_its_subject_from_the_previous_chunk_s_items():
    """The operator, 2026-12-02, "2. I agree": "il quale" at a passage's start."""
    text = "Il quale fuggì a Novara."
    prompts, searched = [], []
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Novara", "type": "place"}],
                               "statements": [{"subject": "p1", "property": "P551", "property_label": "residence",
                                               "object": "e1"}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Q2"}', 1.0, 1, 1)])

    def ask(messages):
        prompts.append(messages)
        return next(answers)

    def search(q, d=None):
        searched.append(q)
        return [{"qid": "Q2"}]
    before = [{"label": "Lodovico Sforza", "type": "person", "description": "duke of Milan", "qid": "Q1"}]
    r = pilot.one_chunk(text, ask=ask, search=search, prop_ok=lambda p, label: (p, "id and label"), before=before)
    assert "p1: Lodovico Sforza (person, Q1)" in prompts[0][1]["content"]
    assert prompts[0][1]["content"].endswith(f"Passage:\n{text}") and "pronoun" in prompts[0][0]["content"]
    items = {i["id"]: i for i in r.items}
    assert items["p1"]["before"] and items["p1"]["qid"] == "Q1" and items["p1"]["start"] is None
    assert searched == ["Novara"], "a carried item is never searched again"
    assert r.statements[0]["subject"] == "p1"
    assert pilot.new_items({"items": r.items, "statements": r.statements}, [None]) == (0, 0, 0)
    assert pilot.context_of(r) == [{"label": "Novara", "type": "place", "description": None, "qid": "Q2"}]
    # without context the passage goes alone, as before
    answers = iter([pilot.Call('{"items": [], "statements": []}', 1.0, 1, 1)])
    prompts.clear()
    pilot.one_chunk(text, ask=ask, search=search, prop_ok=lambda p, label: (p, "id and label"))
    assert prompts[0][1]["content"] == text


class _Props:
    """B's property search: the core holds the event form's properties."""
    CORE = [{"pid": p, "label": lbl, "datatype": dt} for p, lbl, dt in (
        ("P710", "participant", "wikibase-item"), ("P1346", "winner", "wikibase-item"),
        ("P276", "location", "wikibase-item"), ("P585", "point in time", "time"))]

    def __call__(self, q):
        return []

    def core(self):
        return self.CORE


def test_an_action_is_an_event_item_with_its_class_and_the_reverse_links():
    """The operator, 2026-12-02, "6. Build the event form now": "Carlo V
    captured Fonterabia" (1524) -> a siege: P31 siege, P276 Fonterabia, P710 +
    P1346 Carlo V, P585 1524; Fonterabia P793 -> it, Carlo V P607 -> it."""
    from tools.measure import wikidata_constraints as wc
    text = "Nel 1524 Carlo V prese Fonterabia."
    prompts = []
    answers = iter([
        pilot.Call(json.dumps({"items": [
            {"id": "e1", "label": "Carlo V", "type": "person"},
            {"id": "e2", "label": "Fonterabia", "type": "place"},
            {"id": "e3", "label": "prese Fonterabia", "type": "event", "kind": "Siege",
             "description": "the siege of Fonterabia"}],
            "statements": [{"subject": "e3", "relation": "participant", "object": "e1"},
                           {"subject": "e3", "relation": "winner", "object": "e1"},
                           {"subject": "e3", "relation": "location", "object": "e2"},
                           {"subject": "e3", "relation": "point in time", "value": "1524"}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Q1", "e2": "Q2", "k_siege": "Q188055"}', 1.0, 1, 1),
        pilot.Call('{"s1": "P710", "s2": "P1346", "s3": "P276", "s4": "P585"}', 1.0, 1, 1)])

    def ask(messages):
        prompts.append(messages)
        return next(answers)
    found = {"Carlo V": [{"qid": "Q1"}], "Fonterabia": [{"qid": "Q2"}], "siege": [{"qid": "Q188055"}]}
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: found.get(q, []),
                        prop_ok=lambda p, label: (None, "unknown"), find_props=_Props(),
                        check=lambda pid, **kw: wc.Verdict(True), entity=lambda e: None)
    assert "EVENT" in prompts[0][0]["content"]
    items = {i["id"]: i for i in r.items}
    assert items["e3"]["kind"] == "siege" and items["e3"]["start"] == 17 and items["e3"]["qid"] is None
    assert items["k_siege"]["implied"] and items["k_siege"]["qid"] == "Q188055"
    got = {(st["subject"], st["property"], st.get("object") or st.get("value")): st for st in r.statements}
    assert set(got) == {("e3", "P710", "e1"), ("e3", "P1346", "e1"), ("e3", "P276", "e2"), ("e3", "P585", "1524"),
                        ("e3", "P31", "k_siege"), ("e1", "P607", "e3"), ("e2", "P793", "e3")}
    assert got[("e3", "P31", "k_siege")]["form"] == "event" and got[("e3", "P31", "k_siege")]["property_known"]
    assert got[("e2", "P793", "e3")]["form"] == "reverse" and got[("e2", "P793", "e3")]["from_statement"] == 2
    assert "instance of" not in prompts[-1][1]["content"], "the form's statement is never picked"
    assert all(st["constraints"]["verdict"] == "ok" for st in r.statements)
    assert pilot.new_items({"items": r.items, "statements": r.statements}, [None] * 7) == (1, 6, 0), \
        "the siege is new, joined by six statements; its class is no compound's implied kind"


@pytest.mark.parametrize("office, renounced", [(True, True), (False, False)])
def test_renounced_an_office_is_the_office_held_ended_by_abdication(office, renounced):
    """"renounced X" -> P39 X with P582 and P1534 abdication, X an office (P39's
    own value-type constraint, in our wikidata records); any other X stays."""
    from tools.measure import wikidata_constraints as wc
    text = "Nel 1556 Carlo V rinunciò alla corona di Spagna."
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Carlo V", "type": "person"},
                                         {"id": "e2", "label": "corona di Spagna", "type": "concept"}],
                               "statements": [{"subject": "e1", "relation": "renounced", "object": "e2",
                                               "when": {"point": "1556"}}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Q1", "e2": "Q3", "k_abdication": "Q4"}', 1.0, 1, 1),
        pilot.Call('{"s1": "none"}', 1.0, 1, 1)])

    def check(pid, *, subject, obj, has_object, value=None):
        if pid == "P39" and subject is None:
            return wc.Verdict(None, ["subject type: the subject is not linked"]) if office else \
                wc.Verdict(False, ["value type: Q3 is not an instance of Q4164871 (P39's constraint)"])
        return wc.Verdict(True)
    found = {"Carlo V": [{"qid": "Q1"}], "corona di Spagna": [{"qid": "Q3"}], "abdication": [{"qid": "Q4"}]}
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: found.get(q, []),
                        prop_ok=lambda p, label: (None, "unknown"), find_props=_Props(), check=check)
    st = r.statements[0]
    items = {i["id"]: i for i in r.items}
    if renounced:
        assert st["property"] == "P39" and st["form"] == "renounced" and st["relation_given"] == "renounced"
        assert st["qualifiers"] == {"P582": "1556"} and st["qualifier_items"] == {"P1534": "k_abdication"}
        assert "new_relationship" not in st and items["k_abdication"]["qid"] == "Q4"
    else:
        assert st["property"] is None and st["new_relationship"] and st["qualifiers"] == {"P585": "1556"}
        assert "k_abdication" not in items, "an end cause nothing uses is not kept"


def test_a_value_given_as_text_where_an_item_is_due_is_linked_or_made_an_item():
    """The operator, 2026-12-02, "4. I agree": position held -> 'viceré di Napoli'."""
    text = "Il Lannoy fu viceré di Napoli e signore di Gaeta."
    st = lambda v, p="P39", lbl="position held": {"subject": "e1", "property": p,  # noqa: E731
                                                   "property_label": lbl, "value": v}
    prompts, searched = [], []
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Lannoy", "type": "person"}],
                               "statements": [st("viceré di Napoli"), st("signore di Gaeta"), st("re di Francia"),
                                              st("1482", "P569", "date of birth"), st("Lannoy")]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Q1"}', 1.0, 1, 1),
        pilot.Call('{"v1": "none", "v2": "none", "v3": "Q5"}', 1.0, 1, 1)])

    def ask(messages):
        prompts.append(messages[-1]["content"])
        return next(answers)

    def search(q, d=None):
        searched.append((q, d))
        return [{"qid": {"Lannoy": "Q1", "viceré di Napoli": "Q5", "signore di Gaeta": "Q6"}.get(q, "Q7")}]
    datatypes = {"P39": "wikibase-item", "P569": "time"}
    r = pilot.one_chunk(text, ask=ask, search=search, prop_ok=lambda p, label: (p, "id and label"),
                        entity=lambda e: {"datatype": datatypes[e]} if e in datatypes else None)
    assert r.values == {"literals": 4, "linked": 2, "new": 1, "not_placed": 1}
    by = {s.get("value_given") or s.get("value"): s for s in r.statements}
    items = {i["id"]: i for i in r.items}
    assert items[by["viceré di Napoli"]["object"]]["qid"] == "Q5"
    gaeta = items[by["signore di Gaeta"]["object"]]
    assert gaeta["qid"] is None and gaeta["from_value"] and text[gaeta["start"]:gaeta["end"]] == "signore di Gaeta"
    assert by["re di Francia"]["value"] == "re di Francia", "not in the passage: left a literal"
    assert by["1482"]["value"] == "1482", "a date stays a date"
    assert by["Lannoy"]["object"] == "e1", "a literal that is one of the passage's items takes it"
    assert ("viceré di Napoli", "position held") in searched
    assert 'the value of \\"position held\\"' in prompts[-1]


def test_the_comparison_counts_events_pronouns_and_values(tmp_path):
    ok = {"verdict": "ok", "why": []}
    before = _book(tmp_path, "r0", [])
    after = _book(tmp_path, "r1", [])
    path = after / "it" / "7.json"
    b = json.loads(path.read_text(encoding="utf-8"))
    ch = b["chunks"][0]
    ch["items"] += [{"id": "e3", "surface": "prese Milano", "qid": None, "kind": "siege"},
                    {"id": "k_siege", "surface": "siege", "qid": "Q188055", "implied": True},
                    {"id": "p1", "surface": "il Moro", "qid": "Q7", "before": True}]
    ch["values"] = {"literals": 3, "linked": 1, "new": 1, "not_placed": 1}
    ch["statements"] = [
        {"subject": "e3", "property": "P710", "property_resolved": "P710", "object": "e1", "constraints": ok},
        {"subject": "e3", "property": "P31", "property_resolved": "P31", "object": "k_siege", "form": "event",
         "constraints": ok},
        {"subject": "e1", "property": "P607", "property_resolved": "P607", "object": "e3", "form": "reverse",
         "constraints": ok},
        {"subject": "e1", "property": "P39", "property_resolved": "P39", "object": "e2", "form": "renounced",
         "constraints": ok},
        {"subject": "p1", "property": "P551", "property_resolved": "P551", "object": "e2", "constraints": ok},
        {"subject": "e1", "relation": "captured", "property": None, "new_relationship": True, "object": "e2",
         "constraints": {"verdict": "relationship", "why": []}}]
    path.write_text(json.dumps(b), encoding="utf-8")
    text = pilot.compare(before, after)
    header = [line for line in text.splitlines() if line.startswith("| book")][0]
    row = [line for line in text.splitlines() if line.startswith("| Storia di Milano 3")][0]
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert len(cells) == len(header.strip("|").split("|"))
    assert cells[17:22] == ["1 (0; 1; 1)", "1", "1", "1 (1)", "3 → 1 / 1 / 1"], cells


# ---- 5. potential-error flags (the operator, 2026-12-02, "5. I agree") --------

def test_the_hedging_words_of_the_evidence_are_flagged_by_class():
    got = pilot.hedges("gli offerse la libertà mediante il pagamento di ventimila ducati", "it")
    assert got == ["offer: offerse", "condition: mediante"]
    assert pilot.hedges("egli avrebbe voluto la pace, ma non la ebbe", "it") == [
        "negation: non", "conditional: avrebbe"]
    assert pilot.hedges("It is said that he would have signed it", "en") == [
        "hearsay: it is said", "conditional: would"]
    assert pilot.hedges("Lodovico entrò in Milano", "it") == [] and pilot.hedges("x", "zh") == []


def test_the_evidence_is_the_shortest_run_of_sentences_holding_both_ends():
    text = "Lodovico tornò. Poi entrò in Milano con i suoi. Fine."
    items = {"e1": {"start": 0}, "e2": {"start": text.index("Milano")}, "p1": {"start": None}}
    lo, hi = pilot.evidence(text, {"subject": "e1", "object": "e2"}, items)
    assert text[lo:hi] == "Lodovico tornò. Poi entrò in Milano con i suoi."
    lo, hi = pilot.evidence(text, {"subject": "p1", "object": "e2"}, items)
    assert text[lo:hi] == "Poi entrò in Milano con i suoi."
    assert pilot.evidence(text, {"subject": "p1", "object": None, "somevalue": True}, items) is None


def _single(datatype):
    from tools.measure import wikidata_constraints as wc
    return {"datatype": datatype, "claims": {wc.CONSTRAINT: [
        {"mainsnak": {"datavalue": {"value": {"id": "Q19474404"}}}, "rank": "normal"}]}}


def test_a_disagreement_with_our_wikidata_record_is_flagged_never_corrected():
    entities = {
        "P570": _single("time"), "P19": _single("wikibase-item"), "P39": {"datatype": "wikibase-item", "claims": {}},
        "Q1": {"claims": {
            "P570": [{"mainsnak": {"datavalue": {"value": {"time": "+1527-00-00T00:00:00Z"}}}, "rank": "normal"}],
            "P19": [{"mainsnak": {"datavalue": {"value": {"id": "Q490"}}}, "rank": "normal"}],
            "P39": [{"mainsnak": {"datavalue": {"value": {"id": "Q8"}}}, "rank": "normal"}]}}}
    items = {"e1": {"qid": "Q1"}, "e2": {"qid": "Q491"}, "e3": {"qid": "Q490"}, "e4": {"qid": None}}
    st = lambda p, **kw: {"subject": "e1", "property_resolved": p, **kw}  # noqa: E731
    assert pilot.disagreement(st("P570", value="1528"), items, entities.get) == \
        "P570: our record of Q1 says 1527, the book 1528"
    assert pilot.disagreement(st("P570", value="nel 1527"), items, entities.get) is None
    assert "says Q490, the book Q491" in pilot.disagreement(st("P19", object="e2"), items, entities.get)
    assert pilot.disagreement(st("P19", object="e3"), items, entities.get) is None
    assert "an item Wikidata lacks" in pilot.disagreement(st("P19", object="e4"), items, entities.get)
    assert pilot.disagreement(st("P39", object="e2"), items, entities.get) is None, "many values: an addition"
    assert pilot.disagreement({"subject": "e4", "property_resolved": "P570", "value": "1"}, items,
                              entities.get) is None, "an unlinked subject has no record"


def test_every_statement_carries_its_evidence_and_flags_with_the_read_back_cosine():
    text = "Il re gli offerse la libertà mediante il pagamento di ventimila ducati."
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "re", "type": "person"}],
                               "statements": [{"subject": "e1", "property": "P1830", "property_label": "owner of",
                                               "value": "ventimila ducati"}]}), 1.0, 1, 1)])
    embedded = []

    def readback(texts):
        embedded.append(texts)
        return [[1.0, 0.0] if t.endswith("ducati.") and t.startswith("Il") else [0.6, 0.8] for t in texts]
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [],
                        prop_ok=lambda p, label: (p, "id and label"), lang="it", readback=readback)
    st = r.statements[0]
    assert st["evidence"] == [0, len(text)] and st["evidence_text"] == text
    assert st["flags"] == {"hedge": ["offer: offerse", "condition: mediante"], "readback": 0.6}
    assert embedded == [sorted(["re owner of ventimila ducati.", text])]


def test_the_flagged_statements_are_read_again_and_counted(tmp_path):
    d = tmp_path / "run" / "it"
    d.mkdir(parents=True)
    sts = [{"subject": "e1", "property": "P1", "property_label": "paid", "value": f"v{i}",
            "evidence": [0, 10], "evidence_text": f"sentence {i}.",
            "flags": {"readback": 0.9 - i / 100, **({"hedge": ["offer: offerse"]} if i == 3 else {})}}
           for i in range(20)]
    book = {"uid": "gutenberg:7", "lang": "it", "model": "m", "seconds": 1.0, "title": "t",
            "chunks": [{"chunk_id": "c1", "items": [{"id": "e1", "surface": "Morone", "qid": None}],
                        "statements": sts, "calls": [], "search_s": 0.0, "dropped_items": 0}]}
    (d / "7.json").write_text(json.dumps(book), encoding="utf-8")
    out = tmp_path / "run"
    assert pilot.readback_threshold(out) == 0.73          # p10 of 0.71 … 0.90
    asked = []

    def ask(messages):
        asked.append(json.loads(messages[-1]["content"]))
        return pilot.Call('{"f1": "no", "f2": "partly", "f3": "yes"}', 1.0, 1, 1)
    doc = pilot.second_reading(out, ask_for=lambda lang: ask, say=lambda *_: None)
    rows = doc["books"]["it/7.json"]
    assert rows[3] == {"flags": ["hedge"], "reading": "no"}
    assert rows[18] == {"flags": ["readback"], "reading": "partly"} and rows[19]["reading"] == "yes"
    assert sum(1 for r in rows if r) == 3 and asked[0]["f1"] == {"sentence": "sentence 3.",
                                                                 "statement": "Morone paid v3."}
    assert pilot.second_reading(out, ask_for=lambda lang: ask, say=lambda *_: None) == doc and len(asked) == 1
    text = "\n".join(pilot.flags_summary(out))
    assert "| hedge | 1 | 0 | 1 | 0 | 0 |" in text and "| readback | 2 | 1 | 0 | 1 | 0 |" in text
    assert "20 statements, 20 with their evidence sentence; 3 flagged" in text


def test_every_statement_can_be_read_again_to_measure_the_reading(tmp_path):
    """München, 2026-12-03: 13 of 30 kept statements wrong, each past its
    property's constraints — what would reading every one catch, at what cost."""
    d = tmp_path / "run" / "it"
    d.mkdir(parents=True)
    sts = [{"subject": "e1", "property": "P1", "property_label": "funder", "value": f"v{i}",
            "evidence": [0, 10], "evidence_text": f"sentence {i}.", "flags": {"readback": 0.9},
            "constraints": {"verdict": "ok" if i else "dropped", "why": []}} for i in range(3)]
    sts.append({"subject": "e1", "property": "P1", "property_label": "funder", "value": "v3", "flags": {},
                "constraints": {"verdict": "ok", "why": []}})                     # no evidence: not read
    book = {"uid": "gutenberg:7", "lang": "it", "model": "m", "seconds": 1.0, "title": "t",
            "chunks": [{"chunk_id": "c1", "items": [{"id": "e1", "surface": "Svizzeri", "qid": None}],
                        "statements": sts, "calls": [], "search_s": 0.0, "dropped_items": 0}]}
    (d / "7.json").write_text(json.dumps(book), encoding="utf-8")
    out = tmp_path / "run"
    asked = []

    def ask(messages):
        asked.append(json.loads(messages[-1]["content"]))
        return pilot.Call('{"f1": "yes", "f2": "no", "f3": "partly"}', 2.5, 100, 10)
    doc = pilot.second_reading(out, ask_for=lambda lang: ask, say=lambda *_: None, every=True)
    rows = doc["books"]["it/7.json"]
    assert [r and r["reading"] for r in rows] == ["yes", "no", "partly", None]
    assert rows[1] == {"flags": [], "statement": "Svizzeri funder v1.", "reading": "no"}
    assert len(asked) == 1 and len(asked[0]) == 3
    assert (out / pilot.EVERY_FILE).is_file() and not (out / pilot.FLAGS_FILE).exists(), "the flags' file untouched"
    text = "\n".join(pilot.every_summary(out))
    assert "1 call(s), 2 s, 100 prompt and 10 generated tokens." in text
    assert "| dropped | 1 | 0 | 0 | 0 |" in text and "| ok | 0 | 1 | 1 | 0 |" in text
    assert pilot.every_summary(tmp_path) == [], "no reading, no section"


# ---- noise (the operator, 2026-12-02: "Option 1, they can be scrubbed later";
# "make relationships with leaked ids maybe?") ---------------------------------

def test_a_generic_phrase_between_unlinked_ends_is_marked_descriptive_never_dropped():
    """Chunk 80, the funeral procession: «un giovinetto gentilhomo … haveva una spada»."""
    text = "Un giovinetto gentilhomo haveva una spada. Il Moro ebbe Milano. Era il 1500."
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "gentilhomo", "type": "person"},
                                         {"id": "e2", "label": "spada", "type": "other"},
                                         {"id": "e3", "label": "Moro", "type": "person"},
                                         {"id": "e4", "label": "Milano", "type": "place"}],
                               "statements": [{"subject": "e1", "relation": "had", "object": "e2"},
                                              {"subject": "e3", "relation": "had", "object": "e4"},
                                              {"subject": "e1", "relation": "had", "object": "e2",
                                               "when": {"point": "1500"}}]}), 1.0, 1, 1),
        pilot.Call('{"e3": "Q1", "e4": "Q490"}', 1.0, 1, 1),
        pilot.Call('{"s1": "none", "s2": "none", "s3": "none"}', 1.0, 1, 1)])
    found = {"Moro": [{"qid": "Q1"}], "Milano": [{"qid": "Q490"}]}
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: found.get(q, []),
                        prop_ok=lambda p, label: (None, "unknown"), find_props=_Props())
    assert [bool(st.get("descriptive")) for st in r.statements] == [True, False, False]
    assert all(st["new_relationship"] for st in r.statements), "kept, every one"
    assert text[slice(*r.statements[0]["evidence"])] == "Un giovinetto gentilhomo haveva una spada."


@pytest.mark.parametrize("named", [False, True])
def test_a_relationship_whose_other_end_leaked_is_kept_open_with_its_evidence(named):
    """Chunk 27: «… risulta per prove emerse posteriormente all'epoca in cui il
    Verri scriveva» -> "arti lombarde | facts proven later than | writing of
    e20": no property (kept as a new relationship) AND a leaked id the passage
    does not name (kept open) — the two rules compose."""
    from tools.measure import wikidata_constraints as wc
    text = ("L'insussistenza degli altri due fatti riferibili alle arti lombarde risulta per prove emerse "
            "posteriormente all'epoca in cui il Verri scriveva.")
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "arti lombarde", "type": "concept"}],
                               "statements": [{"subject": "e1", "relation": "facts proven later than",
                                               "value": "writing of e20"}]}), 1.0, 1, 1),
        pilot.Call('{"e20": {"label": "Verri", "type": "person"}}' if named else '{"e20": "unnamed"}', 1.0, 1, 1),
        pilot.Call('{"s1": "none"}', 1.0, 1, 1)])
    r = pilot.one_chunk(text, ask=lambda m: next(answers), search=lambda q, d=None: [],
                        prop_ok=lambda p, label: (None, "unknown"), find_props=_Props(),
                        check=lambda pid, **kw: wc.Verdict(None, ["the property is not known"]))
    st = r.statements[0]
    assert st["new_relationship"] and st["relation"] == "facts proven later than"
    assert st["constraints"]["verdict"] == "relationship"
    if named:
        assert st["value"] == "writing of Verri" and r.leaked == {"ids": 1, "named": 1, "open": 0}
    else:
        assert st["somevalue"] and st["object"] is None and "value" not in st
        assert st["open"]["referent"] == "e20" and st["open"]["value_given"] == "writing of e20"
        assert text[slice(*st["open"]["evidence"])] == text and r.leaked == {"ids": 1, "named": 0, "open": 1}


# ---- 8. link + pick in one call (the operator, 2026-12-02, "Measure it") -------

def _merged_case(merged, refuse_first=False):
    text = "Lodovico, duca di Milano, morì in Francia."
    answers = [pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Lodovico", "type": "person"},
                                                {"id": "e2", "label": "Milano", "type": "place"},
                                                {"id": "e3", "label": "Francia", "type": "place"}],
                                      "statements": [{"subject": "e1", "relation": "was duke of", "object": "e2"},
                                                     {"subject": "e1", "relation": "died in", "object": "e3"}]}),
                          1.0, 1, 1)]
    if merged:
        answers.append(pilot.Call('{"e1": "Q1", "e2": "Q490", "e3": "Q142", "s1": "P39", "s2": "P20"}', 2.0, 1, 1))
    else:
        answers += [pilot.Call('{"e1": "Q1", "e2": "Q490", "e3": "Q142"}', 1.5, 1, 1),
                    pilot.Call('{"s1": "P39", "s2": "P20"}', 1.5, 1, 1)]
    answers = iter(answers)
    prompts = []

    def ask(messages):
        prompts.append(messages)
        if refuse_first and len(prompts) == 2:
            raise pilot.ChatRefused(400, "the request exceeds the available context size")
        if refuse_first and len(prompts) == 3:
            return pilot.Call('{"e1": "Q1", "e2": "Q490"}', 1.0, 1, 1)
        if refuse_first and len(prompts) == 4:
            return pilot.Call('{"e3": "Q142", "s1": "P39", "s2": "P20"}', 1.0, 1, 1)
        return next(answers)

    class Props(_Props):
        CORE = [*_Props.CORE, {"pid": "P39", "label": "position held", "datatype": "wikibase-item"}]

        def __call__(self, q):
            return [{"pid": "P20", "label": "place of death", "datatype": "wikibase-item"}] if q == "died in" else []
    found = {"Lodovico": [{"qid": "Q1"}], "Milano": [{"qid": "Q490"}], "Francia": [{"qid": "Q142"}]}
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: found[q], prop_ok=lambda p, label: (None, "unknown"),
                        find_props=Props(), merged=merged)
    return r, prompts


def test_the_link_and_the_pick_in_one_call_choose_as_two_calls_do():
    two, _ = _merged_case(False)
    one, prompts = _merged_case(True)
    assert [c["step"] for c in one.calls if "s" in c and c["step"] != "properties"] == ["extract", "link+pick"]
    assert [c["step"] for c in two.calls if "s" in c and c["step"] != "properties"] == ["extract", "link", "pick"]
    content = prompts[1][1]["content"]
    assert prompts[1][0]["content"] == pilot.MERGED
    assert content.startswith("Passage:\n") and "\n\nItems:\n" in content and "\n\nStatements:\n" in content
    assert content.count("Core properties") == 1, "after the passage, as every run read it until 1faf1b61"
    pick = lambda r: [(s["subject"], s["property"], s["object"]) for s in r.statements]  # noqa: E731
    assert pick(one) == pick(two) == [("e1", "P39", "e2"), ("e1", "P20", "e3")]
    assert [i["qid"] for i in one.items] == [i["qid"] for i in two.items] == ["Q1", "Q490", "Q142"]
    assert one.calls[-1] == {"step": "link+pick", "s": 2.0, "prompt": 1, "generated": 1, "items": 3,
                             "statements": 2}


def test_a_merged_call_the_server_refuses_is_halved():
    r, prompts = _merged_case(True, refuse_first=True)
    steps = [c for c in r.calls if c["step"] == "link+pick"]
    assert steps[0]["refused"] == 5 and [c.get("items") for c in steps[1:]] == [2, 1]
    assert [(s["property"], s["object"]) for s in r.statements] == [("P39", "e2"), ("P20", "e3")]
    assert "Statements" not in prompts[2][1]["content"] and "Core properties" in prompts[3][1]["content"]


def test_the_core_tail_in_the_system_message_is_a_switch(monkeypatch):
    """1faf1b61 moved the core properties into the system message for the
    prompt cache, with the reads change in the same sha; München's partial
    (2026-12-04): constraint ok 94 -> 71. Back after the passage by default;
    the cache's variant is measured on its own (--tail-in-system)."""
    monkeypatch.setattr(pilot, "TAIL_IN_SYSTEM", True)
    _, prompts = _merged_case(True)
    system, content = prompts[1][0]["content"], prompts[1][1]["content"]
    assert system.startswith(pilot.MERGED) and system.count("Core properties") == 1
    assert "Core properties" not in content
    assert pilot.tail_messages("P", "C", "") == [{"role": "system", "content": "P"}, {"role": "user", "content": "C"}]


# ---- disputed claims (the operator, 2026-12-02, "Italian only") ---------------

def test_a_claim_the_passage_disputes_is_the_claim_with_who_disputes_it_and_its_nature():
    """Chunk 27: «l'insussistenza degli altri due fatti riferibili alle arti
    lombarde risulta per prove emerse posteriormente all'epoca in cui il Verri
    scriveva» — Verri's claim, disputed by the later proofs."""
    from tools.measure import wikidata_constraints as wc
    text = ("L'insussistenza degli altri due fatti riferibili alle arti lombarde risulta per prove emerse "
            "posteriormente all'epoca in cui il Verri scriveva.")
    prompts = []
    answers = iter([
        pilot.Call(json.dumps({"items": [{"id": "e1", "label": "Verri", "type": "person"},
                                         {"id": "e2", "label": "arti lombarde", "type": "concept"},
                                         {"id": "e3", "label": "prove emerse posteriormente", "type": "concept"}],
                               "statements": [{"subject": "e1", "relation": "reported facts about", "object": "e2",
                                               "disputed": {"by": "e3", "nature": "False"}}]}), 1.0, 1, 1),
        pilot.Call('{"e1": "Q1", "k_nature_false_statement": "Q9"}', 1.0, 1, 1),
        pilot.Call('{"s1": "none"}', 1.0, 1, 1)])

    def ask(messages):
        prompts.append(messages)
        return next(answers)
    found = {"Verri": [{"qid": "Q1"}], "false statement": [{"qid": "Q9"}]}
    r = pilot.one_chunk(text, ask=ask, search=lambda q, d=None: found.get(q, []),
                        prop_ok=lambda p, label: (None, "unknown"), find_props=_Props(),
                        check=lambda pid, **kw: wc.Verdict(None, ["the property is not known"]))
    assert "disputed" in prompts[0][0]["content"]
    st = r.statements[0]
    assert st["disputed"] and st["qualifier_items"] == {"P1310": "e3", "P5102": "k_nature_false_statement"}
    assert st["relation"] == "reported facts about" and st["new_relationship"], "the claim itself, kept"
    items = {i["id"]: i for i in r.items}
    assert items["k_nature_false_statement"]["qid"] == "Q9", "the nature's class kept: a qualifier uses it"
    assert r.leaked["ids"] == 0


def test_each_answer_is_a_real_use_of_its_model(monkeypatch):
    """München, 2026-12-02: the pilot's 35B, used all night, read 34.5 h idle
    in the use record the card's eviction reads (embed mode unloads a model
    unused for 30 minutes first)."""
    from app.store import config
    from app.engines import httpc, model_use
    touched = []
    monkeypatch.setattr(model_use, "touch", lambda url, model, **kw: touched.append((url, model)))

    class Answer:
        status_code = 200

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "{}"}}], "usage": {}}
    monkeypatch.setattr(httpc, "post", lambda *a, **kw: Answer())
    pilot._chat(pilot.MODEL_35B)([{"role": "user", "content": "x"}])
    assert touched == [(config.CHAT_URL, pilot.MODEL_35B)]


def test_cache_delta_is_the_books_own_share():
    """A book's cache line is the stats now less the stats at its start (2026-12-02:
    a NameError there lost a 69-minute run after every chunk was read)."""
    class Sc:
        def __init__(self, h, m, s):
            self.h, self.m, self.s = h, m, s
        def stats(self):
            return {"hits": self.h, "misses": self.m, "saved_s": self.s, "bytes": 1, "path": "x"}
    sc = Sc(10, 4, 3.0)
    at = sc.stats()
    sc.h, sc.m, sc.s = 15, 6, 4.5
    assert pilot.cache_delta(sc, at) == {"hits": 5, "misses": 2, "saved_s": 1.5}
    assert pilot.cache_delta(None, None) is None


def test_a_book_cut_short_resumes_from_the_chunks_it_had_read(tmp_path):
    """2026-12-02: the Italian book's 20 chunks (69 minutes) were lost to a
    crash at the book's summary. Each chunk is saved as it is read; a rerun
    reads only what is missing, the previous chunk's items still reaching
    the next, and a line the crash cut is read again."""
    from app.engines.embeddings import chunk_text_hash
    cut = [(f"c{i}", f"Testo {i} di Milano.") for i in range(4)]
    saved = tmp_path / "it" / "7.chunks.jsonl"
    asked, befores = [], {}

    def process(i, cid, text, before):
        if i == 2 and not asked.count(2):
            asked.append(2)
            raise RuntimeError("the summary crashed")
        asked.append(i)
        befores[i] = before
        r = pilot.ChunkResult(items=[{"id": "e1", "surface": f"Milano{i}", "start": 0, "type": "place", "qid": None}])
        return {"chunk_id": cid, "index": i, "text_hash": chunk_text_hash(text).hex(), "items": r.items,
                "calls": [], "search_s": 0.0}, r
    with pytest.raises(RuntimeError):
        pilot.read_chunks(cut, range(4), process=process, saved=saved)
    assert asked == [0, 1, 2] and len(saved.read_text().splitlines()) == 2, "the two read are on disk"
    with saved.open("a") as f:
        f.write('{"chunk_id": "c2", "ind')                      # a line the crash cut
    seen = []
    chunks, resumed = pilot.read_chunks(cut, range(4), process=process, saved=saved, on_saved=seen.append)
    assert resumed == 2 and [c["index"] for c in chunks] == [0, 1, 2, 3]
    assert asked == [0, 1, 2, 2, 3], "only the missing chunks are read again"
    assert befores[2] and befores[2][0]["label"] == "Milano1", "the previous chunk's items across the resume"
    assert [c["index"] for c in seen] == [0, 1]
    # a chunk whose text changed is not one of these: read again
    cut[0] = ("c0", "Un altro testo.")
    asked.clear()
    pilot.read_chunks(cut, range(4), process=process, saved=saved)
    assert asked == [0]


def test_chosen_chunks_are_read_alone_with_an_earlier_run_s_context(tmp_path):
    """The operator, 2026-12-04: "stop whole-book reruns" — a fix is tried on
    the problem chunks first. --chunks reads those indexes alone; a chunk
    whose previous one is not read takes it from --context-from's run, so it
    reads as it did there."""
    from app.engines.embeddings import chunk_text_hash
    assert pilot.chunk_indices(10, 3, 1, [7, 2, 12]) == ([7, 2], [12])
    assert pilot.chunk_indices(10, 3, 1, None) == (pilot.spread(10, 3, 1), [])
    cut = [(f"c{i}", f"Testo {i} di Milano.") for i in range(6)]
    run = tmp_path / "ab2e"
    (run / "it").mkdir(parents=True)

    def saved(i, label, text=None):
        return {"chunk_id": f"c{i}", "index": i, "text_hash": chunk_text_hash(text or cut[i][1]).hex(),
                "items": [{"id": "e1", "surface": label, "start": 0, "type": "person", "qid": "Q1"}]}
    lines = [saved(1, "Morone"), saved(3, "de Leyva", "another text"), saved(4, "Lannoy")]
    (run / "it" / "7.chunks.jsonl").write_text("".join(json.dumps(c) + "\n" for c in lines) + '{"index": 5,',
                                               encoding="utf-8")
    prior = pilot.saved_chunks(run, "it", "7")
    assert sorted(prior) == [1, 3, 4], "a partial's chunks, the cut line left out"
    befores = {}

    def process(i, cid, text, before):
        befores[i] = before
        r = pilot.ChunkResult(items=[{"id": "e1", "surface": f"X{i}", "start": 0, "type": "place", "qid": None}])
        return {"chunk_id": cid, "index": i, "text_hash": chunk_text_hash(text).hex(), "items": r.items}, r
    pilot.read_chunks(cut, [2, 4, 5], process=process, saved=tmp_path / "new" / "7.chunks.jsonl", prior=prior)
    assert befores[2][0]["label"] == "Morone", "chunk 1 not read here: the earlier run's"
    assert befores[4] is None, "chunk 3 of the earlier run is not this cut's: no context"
    assert befores[5][0]["label"] == "X4", "read here just before: its own"


def test_a_comparison_counts_the_chunks_both_runs_read_a_partial_included(tmp_path):
    """München's partial of 1faf1b61: 12 of 20 chunks, compared by hand. A
    stopped run's chunks file is a book for the comparison, and each side
    is counted on the chunks both read."""
    def chunk(i, n):
        return {"chunk_id": f"c{i}", "index": i, "items": [{"id": "e1", "surface": "Lodovico", "qid": "Q1"}],
                "statements": [{"subject": "e1", "relation": "r", "property": None,
                                "constraints": {"verdict": "unchecked", "why": []}}] * n,
                "calls": [{"step": "extract", "s": 1.0}], "search_s": 0.1}
    before = tmp_path / "before" / "it"
    before.mkdir(parents=True)
    (before / "7.json").write_text(json.dumps({"uid": "gutenberg:7", "title": "Storia", "lang": "it",
                                               "chunks": [chunk(0, 1), chunk(1, 2), chunk(2, 4)]}), encoding="utf-8")
    after = tmp_path / "after" / "it"
    after.mkdir(parents=True)
    (after / "7.chunks.jsonl").write_text(json.dumps(chunk(1, 3)) + "\n" + json.dumps(chunk(9, 5)) + "\n",
                                          encoding="utf-8")
    text = pilot.compare(before.parent, after.parent)
    row = next(line for line in text.splitlines() if line.startswith("| 7 |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[2] == "1" and cells[5] == "2" and cells[7] == "3", "chunk 1 alone: 2 statements before, 3 after"


def test_main_passes_the_chosen_chunks_the_context_run_and_the_tail_s_place(tmp_path, monkeypatch):
    got = {}
    monkeypatch.setattr(pilot, "run", lambda *a, **k: got.update(k))
    monkeypatch.setattr(pilot, "report", lambda out: "")
    pilot.main(["--out", str(tmp_path), "--root", str(tmp_path), "--books", "gutenberg:7", "--chunks", "41,7",
                "--context-from", str(tmp_path / "ab2e"), "--tail-in-system"])
    assert got["chunks"] == [41, 7] and got["context_from"] == tmp_path / "ab2e" and got["tail_in_system"]
    pilot.main(["--out", str(tmp_path), "--root", str(tmp_path)])
    assert got["chunks"] is None and got["context_from"] is None and not got["tail_in_system"]
    assert got["model"] is None


def test_model_is_the_language_s_unless_one_is_named_for_every_language(tmp_path, monkeypatch):
    """The operator, 2026-12-06: the Italian test book read again on Qwen4."""
    assert pilot.model_for("it") == pilot.MODEL_35B and pilot.model_for("de") == pilot.MODEL_27B
    q4 = "louise-chat-qwen4-35b-a3b"
    assert pilot.model_for("it", q4) == q4 and pilot.model_for("de", q4) == q4
    got = {}
    monkeypatch.setattr(pilot, "run", lambda *a, **k: got.update(k))
    monkeypatch.setattr(pilot, "report", lambda out: "")
    pilot.main(["--out", str(tmp_path), "--root", str(tmp_path), "--model", q4])
    assert got["model"] == q4


def test_an_example_names_a_new_relationship_by_its_phrase_never_none(tmp_path):
    """The 33335d85 rerun: «Prospero Colonna — None — ottant'anni»."""
    out = _book(tmp_path, "rel_ex", [
        {"subject": "e1", "relation": "aged", "property": None, "property_known_by": "none",
         "property_known": False, "value": "ottant'anni"}])
    text = pilot.report(out)
    assert "Lodovico (Q1) — aged (a new relationship) — ottant'anni (—)" in text
    assert "— None —" not in text


def test_each_chunk_says_its_memory_and_what_the_checker_holds():
    """München, 2026-12-03: the #1175 retest was OOM-killed with nothing
    saying what grew — the run log's line after every chunk."""
    from tools.measure.wikidata_constraints import Checker
    c = Checker(lambda eid: None)
    mem = pilot.memory_line(c)
    assert mem["rss"] > 0 and mem["peak"] >= mem["rss"]
    assert mem["checker"] == {"entities": 0, "classes": 0, "walks": 0, "reads": 0}
    line = pilot.said_memory({"rss": 3 * 1024 ** 3, "peak": 4 * 1024 ** 3,
                              "checker": {"entities": 2048, "classes": 51234, "walks": 9, "reads": 70000}})
    assert line == ("rss 3.00 GiB, peak 4.00 GiB; checker holds entities 2,048, classes 51,234, walks 9, "
                    "reads 70,000")
    assert pilot.said_memory({}) == "rss not read"
