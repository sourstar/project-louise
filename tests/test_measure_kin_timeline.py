"""tools/measure/kin_timeline.py: the timeline estimate's pure parts — names,
dated statements, the walk over held entities, and the scoring of both arms."""
from __future__ import annotations

import json
from pathlib import Path

from tools.measure import kin_timeline as kt


def _t(y: int) -> dict:
    return {"datavalue": {"value": {"time": f"+{y:04d}-01-20T00:00:00Z"}}}


def _i(q: str) -> dict:
    return {"datavalue": {"value": {"id": q}}}


def _st(value: str, start: int | None = None, end: int | None = None, replaces=(), replaced_by=(),
        rank="normal") -> dict:
    q: dict = {}
    if start is not None:
        q["P580"] = [_t(start)]
    if end is not None:
        q["P582"] = [_t(end)]
    if replaces:
        q["P1365"] = [_i(x) for x in replaces]
    if replaced_by:
        q["P1366"] = [_i(x) for x in replaced_by]
    return {"mainsnak": _i(value), "qualifiers": q, "rank": rank}


def _reader(world: dict[str, dict]):
    reads: list[list[str]] = []

    def read(qids):
        qids = list(qids)
        reads.append(qids)
        return {q: world[q] for q in qids if q in world}
    read.reads = reads
    return read


def test_names_and_years_fold_as_a_passage_reads_them():
    assert kt.surname("Robert F. Wagner Jr.") == "wagner"
    assert kt.surname("U Thant") == "thant"
    assert kt.surname("Dag Hammarskjöld") == "hammarskjold"
    assert kt.surname("Valéry Giscard d'Estaing") == "d'estaing"
    assert kt.year_of(_t(1953)) == 1953 and kt.year_of({"datavalue": {"value": {"time": "-0044-03-15T00:00:00Z"}}}) == -44
    assert kt.year_of(None) is None and kt.year_of({"datavalue": {"value": "text"}}) is None


def test_statements_keep_dates_and_succession_and_leave_deprecated_out():
    obj = {"claims": {"P39": [_st("Q1", 1953, 1960, replaces=["Q9"], replaced_by=["Q2"]),
                              _st("Q1", 1900, rank="deprecated")]}}
    assert kt.statements(obj, "P39") == [{"value": "Q1", "start": 1953, "end": 1960,
                                          "replaces": ["Q9"], "replaced_by": ["Q2"]}]
    assert kt.statements({}, "P39") == []


def test_the_office_walk_follows_officeholders_and_the_succession_chain():
    office = "Q100"
    world = {
        office: {"claims": {"P1308": [_st("Q2", 1953, 1960)]}},
        "Q2": {"claims": {"P39": [_st(office, 1953, 1960, replaces=["Q1"], replaced_by=["Q3"]),
                                  _st("Q555", 1961)]}},                  # another office: not a row
        "Q1": {"claims": {"P39": [_st(office, 1949, 1953, replaced_by=["Q2"])]}},
        "Q3": {"claims": {"P39": [_st(office, 1960, 1961, replaced_by=["Q4"])]}},
        "Q4": {"claims": {"P39": [_st(office, 1961, 1965), _st(office, 1949)]}},   # served twice
    }
    rows = kt.walk_office(office, _reader(world))
    assert [(r["qid"], r["start"]) for r in rows] == [("Q1", 1949), ("Q4", 1949), ("Q2", 1953),
                                                      ("Q3", 1960), ("Q4", 1961)]
    assert {r["via"] for r in rows} == {"holder P39"}, "a holder's own statement wins over P1308's"
    # no P1308 on the office: the query's own hits seed it; a hit that holds
    # no such office adds nothing
    bare = dict(world, **{office: {}})
    seeded = kt.walk_office(office, _reader(bare), seeds=["Q3", "Q777", "wikipedia:5"])
    assert ("Q4", 1961) in [(r["qid"], r["start"]) for r in seeded] and ("Q1", 1949) not in \
        [(r["qid"], r["start"]) for r in seeded], "the chain is followed forward from the seed only as written"
    assert kt.walk_office(office, _reader(bare)) == [], "nothing to start from: no rows"
    budget = kt.walk_office(office, _reader(world), budget=2)
    assert len({r["qid"] for r in budget if r["via"] == "holder P39"}) == 1, \
        "the read budget bounds the walk: the office and one holder"
    assert kt.walk_office(office, _reader(world), budget=1) == [
        {"qid": "Q2", "start": 1953, "end": 1960, "via": "office P1308", "office": office}]


def test_the_city_walk_reads_its_head_and_the_office_it_names():
    world = {"Q60": {"claims": {"P6": [_st("Q7", 1994, 2001)], "P1313": [{"mainsnak": _i("Q200")}]}},
             "Q200": {"claims": {"P1308": [_st("Q8", 2002, 2013)]}},
             "Q8": {"claims": {"P39": [_st("Q200", 2002, 2013)]}}}
    rows = kt.walk_city("Q60", None, _reader(world))
    assert [(r["qid"], r["start"], r["via"]) for r in rows] == [("Q7", 1994, "city P6"), ("Q8", 2002, "holder P39")]


def test_the_person_walk_labels_each_position():
    world = {"Q6279": {"claims": {"P39": [_st("Q4416090", 1973, 2009), _st("Q11699", 2009, 2017)]}}}
    rows = kt.walk_person("Q6279", _reader(world), lambda qs: {"Q4416090": "United States senator",
                                                               "Q11699": "Vice President of the United States"})
    assert [(r["label"], r["start"]) for r in rows] == [("United States senator", 1973),
                                                       ("Vice President of the United States", 2009)]


def _row(kind="office"):
    gold = ([{"name": "senator", "start": 1973}, {"name": "Vice President of the United States", "start": 2009}]
            if kind == "person" else
            [{"name": "Elbert N. Carvel", "start": 1949, "qid": "Q1"}, {"name": "J. Caleb Boggs", "start": 1953, "qid": "Q2"},
             {"name": "Elbert N. Carvel", "start": 1961, "qid": "Q1"}])
    return {"id": "x", "kind": kind, "window": [1945, 1977], "gold": gold}


def test_arm_a_covers_by_name_and_dates_by_name_and_year_in_one_passage():
    q = _row()
    got = kt.cover_a(q, ["Carvel won in 1948 and took office in 1949.", "Boggs, a Republican.", "Also 1953."])
    assert got == [{"covered": True, "dated": True}, {"covered": True, "dated": False},
                   {"covered": True, "dated": False}], "a year in ANOTHER passage dates nothing"
    p = kt.cover_a(_row("person"), ["Biden was elected senator in 1972 and sworn in 1973."])
    assert p == [{"covered": True, "dated": True}, {"covered": False, "dated": False}]


def test_arm_g_covers_by_qid_dates_by_start_and_counts_its_noise():
    q = _row()
    walk = [{"qid": "Q1", "start": 1949}, {"qid": "Q2", "start": 1952}, {"qid": "Q9", "start": 1960},
            {"qid": "Q8", "start": 1930}]
    assert kt.cover_g(q, walk) == [{"covered": True, "dated": True}, {"covered": True, "dated": False},
                                   {"covered": True, "dated": False}]
    assert kt.extra_g(q, walk) == 2, "Q2 at 1952 and Q9 are in the window and in no gold row; Q8 is outside"
    p = kt.cover_g(_row("person"), [{"qid": "Q11699", "label": "Vice President of the United States", "start": 2009}])
    assert p == [{"covered": False, "dated": False}, {"covered": True, "dated": True}]


def test_score_and_table_read_both_arms_and_their_union():
    row = dict(_row(), passages=["Carvel took office in 1949."], walk=[{"qid": "Q2", "start": 1953}])
    s = kt.score_row(row)
    assert (s["A_cov"], s["A_dated"], s["G_cov"], s["G_dated"]) == (2 / 3, 1 / 3, 1 / 3, 1 / 3)
    assert s["AG_dated"] == 2 / 3, "the union: Carvel 1949 from A, Boggs 1953 from G"
    t = kt.table([row, dict(_row("person"), id="p", passages=[], walk=[])])
    assert "| x | office | 3 | 0.67 | 0.33 | 0.00 | 0.00 | 0.33 | 0.33 | 0.67 | 0 | 0/0 |" in t
    assert "**all** (mean)" in t and "**person** (mean)" in t


def test_the_spec_is_wikipedias_gold_and_names_what_the_walk_starts_from():
    spec = json.loads((Path(kt.__file__).parent / "kin_timeline.json").read_text(encoding="utf-8"))
    assert {q["kind"] for q in spec} == set(kt.KINDS) and len({q["id"] for q in spec}) == len(spec)
    for q in spec:
        need = {"person"} if q["kind"] == "person" else ({"office", "city"} if q["kind"] == "city" else {"office"})
        assert need <= set(q["anchor_names"]), q["id"]
        assert q["list"] and q["gold"] and all(isinstance(g["start"], int) for g in q["gold"])
        assert all(g["start"] <= q["window"][1] for g in q["gold"]), q["id"]


def test_the_gold_check_says_what_the_held_list_lacks_and_the_layer_reads_off_the_id():
    from app.plugins.wikipedia import ids
    text = kt.fold("Konrad Adenauer took office in 1949. Ludwig Erhard followed.")
    assert kt.held_check(text, "Konrad Adenauer", 1949, False) is None
    assert kt.held_check(text, "Ludwig Erhard", 1963, False) == "year"
    assert kt.held_check(text, "Helmut Kohl", 1982, False) == "name and year"
    assert kt.layer_of(ids.native_id_of("en", 5, archive=True)) == "archive"
    assert kt.layer_of(ids.native_id_of("en", 5)) == "dump"


def test_gold_fails_on_an_unconfirmed_row_unless_told_the_lists_lack_their_tables(monkeypatch, tmp_path):
    from app.plugins.wikipedia import ids, source as wps
    rows = {t: {"uid": f"wikipedia:{i}", "native_id": ids.native_id_of("en", i, archive=True), "path": t, "title": t}
            for i, t in enumerate(["List of governors of Delaware", "Governor of Delaware", "J. Caleb Boggs"], 1)}
    monkeypatch.setattr(kt, "_collections", lambda names: (object(), object()))
    monkeypatch.setattr(kt, "_held_titles", lambda wp, titles: {t: rows[t] for t in titles if t in rows})
    monkeypatch.setattr(kt, "_article_text", lambda wp, row: "The governor of Delaware is the head of government.")
    monkeypatch.setattr(wps, "item_of", lambda path, nid: {"Governor of Delaware": "Q100", "J. Caleb Boggs": "Q887153"}.get(path))
    spec = [{"id": "de-gov", "kind": "office", "text": "q", "window": [1945, 1977], "list": "List of governors of Delaware",
             "anchor_names": {"office": "Governor of Delaware"}, "gold": [{"name": "J. Caleb Boggs", "start": 1953}]}]
    out = tmp_path / "gold.json"
    assert kt.gold(spec, out, ["wikipedia", "wikidata"]) == 2
    assert kt.gold(spec, out, ["wikipedia", "wikidata"], lists_unchecked=True) == 0
    [q] = json.loads(out.read_text())
    assert q["anchor"] == {"office": "Q100"}
    assert q["gold"] == [{"name": "J. Caleb Boggs", "start": 1953, "checked": False, "qid": "Q887153",
                          "unchecked": "the held 'List of governors of Delaware' lacks the name and year"}]
    spec[0]["gold"].append({"name": "Nobody Held", "start": 1960})
    assert kt.gold(spec, out, ["wikipedia", "wikidata"], lists_unchecked=True) == 2, "an unresolved holder still fails"


def test_arm_a_splits_by_the_collection_each_passage_came_from():
    row = dict(_row(), passages=["Carvel took office in 1949.", "Boggs (1953–1960), Carvel (1961–1965)"],
               final=[{"uid": "wikipedia:5"}, {"uid": "wikidata:100"}], walk=[])
    s = kt.score_row(row)
    assert (s["A_dated"], s["Awp_dated"], s["Awd_dated"]) == (1.0, 1 / 3, 2 / 3)
    assert (s["wp_passages"], s["wd_passages"]) == (1, 1)


def test_the_anchors_office_includes_what_its_list_names_and_positions_that_name_it():
    """München's probe, 2026-12-13: the article's item is not the position
    the holders' P39 name. Outgoing statements only: a list article's "is a
    list of" qualifiers; a position whose P279/P361/P460/P31 names the anchor."""
    listing = {"claims": {"P360": [{"mainsnak": _i("Q5"), "qualifiers": {"P39": [_i("Q20801656")]}}]}}
    world = {"Q887210": listing,
             "Q887153": {"claims": {"P39": [_st("Q20801656", 1953, 1960, replaced_by=["Q881864"]),
                                            _st("Q4416090", 1961, 1973)]}},
             "Q881864": {"claims": {"P39": [_st("Q20801656", 1960, 1961)]}}}
    rows = kt.walk_office("Q887210", _reader(world), seeds=["Q887153"])
    assert [(r["qid"], r["start"], r["office"]) for r in rows] == [("Q887153", 1953, "Q20801656"),
                                                                    ("Q881864", 1960, "Q20801656")]
    chan = {"Q56022": {"claims": {"P31": [{"mainsnak": _i("Q294414")}]}},
            "Q4970706": {"claims": {"P279": [{"mainsnak": _i("Q56022")}]}},
            "Q1939555": {"claims": {"P279": [{"mainsnak": _i("Q486839")}]}},
            "Q2492": {"claims": {"P39": [_st("Q4970706", 1949, 1963, replaced_by=["Q2496"]), _st("Q1939555", 1949)]}},
            "Q2496": {"claims": {"P39": [_st("Q4970706", 1963, 1966)]}}}
    rows = kt.walk_office("Q56022", _reader(chan), seeds=["Q2492"])
    assert [(r["qid"], r["start"]) for r in rows] == [("Q2492", 1949), ("Q2496", 1963)], \
        "the Bundestag seat names no chancellor's office: not a row"
    assert kt.walk_office("Q56022", _reader(chan)) == [], "no seed: the position is not found from the anchor alone"
