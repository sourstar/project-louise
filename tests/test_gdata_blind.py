"""The blind test of gutenberg-data runs and the reliability tag (the
operator, 2026-12-07: "better to find less but correct than find more but
mostly wrong. Add a reliability tag that grows when the entry is checked")."""
from __future__ import annotations

import json

import pytest

from tools.measure import gdata_blind as gb
from tools.measure import gdata_reliability as rel
from tools.measure import gutenberg_data_pilot as pilot

M35, MQ4 = "sha256:aaa", "sha256:bbb"


def _st(subject, prop, obj=None, value=None, verdict="ok", **kw):
    st = {"subject": subject, "property": prop, "property_resolved": prop, "constraints": {"verdict": verdict}, **kw}
    if obj is not None:
        st["object"] = obj
    else:
        st["value"] = value
    return st


def _book(uid, model, chunks):
    return {"uid": uid, "model": model, "chunks": [
        {"index": i, "text_hash": f"h{i}", "items": items, "statements": sts} for i, (items, sts) in enumerate(chunks)]}


ITEMS = [{"id": "e1", "surface": "Morone", "qid": "Q1", "start": 0},
         {"id": "e2", "surface": "Milano", "qid": "Q490", "start": 20},
         {"id": "e3", "surface": "porta Vercellina", "qid": None, "start": 40}]


def _run(model, n_chunks=4):
    return [_book("gutenberg:1", model, [(ITEMS, [_st("e1", "P19", "e2"), _st("e1", "P937", "e3"),
                                                  _st("e1", "P570", value="1529"),
                                                  _st("e2", "P31", "e3", verdict="dropped"),
                                                  _st("e1", "P40", None, somevalue=True)])
                                         for _ in range(n_chunks)])]


# ---- the reliability tag ---------------------------------------------------------

def _check(kind, rid, verdict, at="2026-12-07T10:00"):
    return {"by": {"kind": kind, "id": rid}, "verdict": verdict, "at": at}


def test_the_level_grows_with_each_independent_check():
    assert rel.reliability(None, []).tag == "extracted"
    assert rel.reliability(True, []).tag == "auto-checked"
    model = [_check("model", "sha256:judge", "right")]
    assert rel.reliability(True, model).level == 2
    person = model + [_check("person", "p:anna", "right")]
    assert rel.reliability(True, person).level == 3
    assert rel.reliability(True, person + [_check("person", "p:bruno", "right")]).level == 4


def test_the_extractor_confirms_nothing_and_a_reviewer_counts_once_its_latest():
    own = [_check("model", M35, "right")]
    assert rel.reliability(True, own, extractor=M35).level == 1
    twice = [_check("person", "p:anna", "right", "2026-12-07T10:00"), _check("person", "p:anna", "wrong", "2026-12-07T11:00")]
    r = rel.reliability(True, twice)
    assert r.disputed and r.checks == 1 and r.level == 1


def test_a_wrong_disputes_and_never_deletes_a_later_check_settles_it():
    r = rel.reliability(True, [_check("model", "sha256:judge", "wrong")])
    assert r.disputed and r.tag == "auto-checked, disputed"
    people = [_check("person", "p:anna", "wrong"), _check("person", "p:bruno", "right"),
              _check("person", "p:carla", "right")]
    assert not rel.reliability(True, people).disputed and rel.reliability(True, people).level == 4
    # a person's word outweighs the models': people decide where any checked
    assert not rel.reliability(None, [_check("model", "sha256:j", "wrong"), _check("person", "p:anna", "right")]).disputed


def test_unsure_and_malformed_checks_count_for_neither_side():
    r = rel.reliability(True, [_check("person", "p:anna", "unsure"), {"verdict": "right"}, _check("x", "y", "right")])
    assert r.level == 1 and not r.disputed


def test_the_same_fact_of_two_runs_has_one_key():
    ch = {"text_hash": "h0"}
    items = {i["id"]: i for i in ITEMS}
    a = rel.statement_key(ch, _st("e1", "P19", "e2"), items)
    renamed = {"x": {**items["e1"], "id": "x"}, "y": {**items["e2"], "id": "y"}}
    assert a == rel.statement_key(ch, _st("x", "P19", "y"), renamed)
    assert a != rel.statement_key(ch, _st("e1", "P20", "e2"), items)
    assert a != rel.statement_key({"text_hash": "h1"}, _st("e1", "P19", "e2"), items)


# ---- the sample and the sheet -----------------------------------------------------

def test_only_kept_facts_are_sampled_the_same_number_per_run_shuffled_together():
    runs = {"a": _run(M35), "b": _run(MQ4)}
    assert len(gb.kept(runs["a"][0])) == 12, "the dropped and the open ones are not kept"
    rows = gb.sample(runs, 5)
    assert [r["run"] for r in rows].count("a") == 5 and [r["run"] for r in rows].count("b") == 5
    assert [r["run"] for r in rows] != sorted(r["run"] for r in rows), "the runs are mixed"
    assert rows == gb.sample(runs, 5), "a fixed seed draws the same rows"
    assert gb.sample(runs, 5, seed="other") != rows


def _entity(q):
    return {"Q1": {"labels": {"en": {"value": "Girolamo Morone"}}, "descriptions": {"en": {"value": "chancellor"}}},
            "Q490": {"labels": {"en": {"value": "Milan"}}}, "P19": {"labels": {"en": {"value": "place of birth"}}},
            }.get(q)


TEXT = "Il Morone nacque. A Milano visse. Alla porta Vercellina morì."


def test_the_judge_sees_the_passage_and_the_fact_never_the_model(tmp_path):
    runs = {"35b-run": _run(M35, 1), "q4-run": _run(MQ4, 1)}
    rows = gb.sample(runs, 10)
    blind = [gb.blind_row(r, TEXT, _entity, pilot._sentence) for r in rows]
    gb.write_sheet(rows, blind, tmp_path, {"35b-run": {"model": M35, "chunks": 1, "kept": 3, "sampled": 3},
                                           "q4-run": {"model": MQ4, "chunks": 1, "kept": 3, "sampled": 3}})
    sheet = (tmp_path / "sheet.jsonl").read_text(encoding="utf-8") + (tmp_path / "sheet.md").read_text(encoding="utf-8")
    for leak in ("35b", "q4", M35, MQ4, "gutenberg:1"):
        assert leak not in sheet
    one = next(b for b in blind if b["property"].get("id") == "P19")
    assert one["subject"]["label"] == "Girolamo Morone" and one["object"]["label"] == "Milan"
    assert "Milano" in one["passage"]
    unlinked = next(b for b in blind if b["property"].get("id") == "P937")
    assert unlinked["object"]["item"].startswith("none")
    key = json.loads((tmp_path / "key.json").read_text(encoding="utf-8"))
    assert {k["run"] for k in key["rows"].values()} == {"35b-run", "q4-run"}


# ---- the scores --------------------------------------------------------------------

def test_wilson_and_newcombe_match_their_published_values():
    # Newcombe 1998 (Stat Med 17:873), example (a): 56/70 against 48/80, method 10: 0.0524 to 0.3339
    lo, hi = gb.wilson(56, 70)
    assert lo < 56 / 70 < hi and (round(lo, 4), round(hi, 4)) == (0.6918, 0.877)
    assert gb.wilson(0, 0) == (0.0, 1.0) and gb.wilson(10, 10)[1] == pytest.approx(1.0)
    d, lo, hi = gb.newcombe(56, 70, 48, 80)
    assert (round(d, 4), round(lo, 4), round(hi, 4)) == (0.2, 0.0524, 0.3339)


def test_kappa():
    a = {"1": "right", "2": "right", "3": "wrong", "4": "wrong", "5": "unsure"}
    assert gb.kappa(a, dict(a)) == (4, 1.0, 1.0)
    n, agree, k = gb.kappa(a, {"1": "right", "2": "wrong", "3": "wrong", "4": "right"})
    assert n == 4 and agree == 0.5 and k == pytest.approx(0.0)


def test_the_score_names_the_precision_its_interval_the_gap_and_raises_the_reliability(tmp_path):
    runs = {"a": _run(M35, 10), "b": _run(MQ4, 10)}
    rows = gb.sample(runs, 30)
    gb.write_sheet(rows, [gb.blind_row(r, TEXT, _entity, pilot._sentence) for r in rows], tmp_path,
                   {run: {"model": m, "chunks": 10, "kept": 30, "sampled": 30} for run, m in (("a", M35), ("b", MQ4))})
    judge = {"kind": "model", "id": "sha256:judge"}
    v1 = tmp_path / "v1.jsonl"
    v1.write_text("\n".join(json.dumps({"id": r["id"], "by": judge, "at": "t1",
                                        "verdict": "right" if (r["run"] == "a" or i % 3 == 0) else "wrong",
                                        **({"part": "property"} if r["run"] == "b" and i % 3 else {})})
                            for i, r in enumerate(rows)), encoding="utf-8")
    person = {"kind": "person", "id": "p:operator"}
    v2 = tmp_path / "v2.jsonl"
    v2.write_text("\n".join(json.dumps({"id": r["id"], "by": person, "verdict": "right", "at": "t2"})
                            for r in rows[:10] if r["run"] == "a"), encoding="utf-8")
    res = gb.score(tmp_path, [v1, v2])
    a, b = res["runs"]["a"], res["runs"]["b"]
    assert a["precision"] == 1.0 and a["judged"] == 30 and 0 < b["precision"] < 0.5
    assert a["ci95"][0] > 0.8 and b["ci95"][1] < 0.7
    assert res["gaps"][0]["settled"] and res["gaps"][0]["ci95"][0] > 0
    assert b["wrong_parts"]["property"] == 30 - b["right"]
    assert res["agreement"][0]["agreement"] == 1.0
    assert sum(n for t, n in a["reliability"].items() if t.startswith("person")) >= 1
    assert all(t.endswith("disputed") or t.startswith(("model", "person")) for t in b["reliability"])
    # scoring again adds no check twice
    before = (tmp_path / "checks.jsonl").read_text(encoding="utf-8")
    gb.score(tmp_path, [v1, v2])
    assert (tmp_path / "checks.jsonl").read_text(encoding="utf-8") == before
    assert "precision (95 % CI)" in (tmp_path / "score.md").read_text(encoding="utf-8")
    # the reliability index beside it (tools/measure/gdata_index.py): these runs state no method, so no key
    idx = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert idx["a"]["method_digest"] is None and [x["R"] for x in idx["a"]["shown"]] == [1.0]
    assert idx["a"]["entries"][0]["rubric"]["text"] == gb.RUBRIC and sum(map(sum, idx["a"]["entries"][0]["units"])) == 30


def test_the_pilot_picks_by_another_seed_and_never_an_excluded_book(tmp_path, monkeypatch):
    got = {}
    monkeypatch.setattr(pilot, "run", lambda *a, **k: got.update(k))
    monkeypatch.setattr(pilot, "report", lambda out: "")
    pilot.main(["--out", str(tmp_path), "--root", str(tmp_path), "--seed", "gdata-blind-1",
                "--exclude", "gutenberg:7,gutenberg:9"])
    assert got["seed"] == "gdata-blind-1" and got["exclude"] == ["gutenberg:7", "gutenberg:9"]
    uids = [f"gutenberg:{i}" for i in range(40)]
    assert pilot.pick(uids, seed="gdata-blind-1") != pilot.pick(uids)
