"""09 §9.3 `reliability`, Codex version 14 (operator, 2026-12-07: "Embed the
default reliability index in the codex"; docs/notes/reliability-index.md):
the entry's shape, its place inside `collection_id`, and the reader's R and
interval as pure functions of the entry."""
from __future__ import annotations

import copy
import hashlib
import json
from fractions import Fraction
from pathlib import Path

import pytest

from app.hold import codex as cx, reliability as rel
from app.hold.codex import CodexError
from tests.hold.test_codex_step import _check, _step

GOLDEN = json.loads((Path(__file__).parent.parent / "fixtures" / "reliability"
                     / "met-described-2026-12-08.json").read_text(encoding="utf-8"))
RUBRIC = b"Score each claim good, wrong or unverifiable.\n"


def _entry(method="sha256:" + "a" * 64, units=((3, 1, 0), (2, 0, 1)), **kw):
    e = {"method": method, "stratum": {}, "units": [list(u) for u in units],
         "sample": {"id": "campaign-1", "seed": None},
         "rubric": {"sha256": hashlib.sha256(RUBRIC).hexdigest(), "text": RUBRIC.decode()},
         "scored": "2026-12-08", "carried_from": None}
    e.update(kw)
    return e


def _v14(entries=None):
    d = _step()
    d["version"] = cx.RELIABILITY_VERSION
    m = rel.method_digest(d["step_of"]["method"])
    d["reliability"] = entries if entries is not None else [_entry(m)]
    return d


def test_the_golden_entry_gives_its_interval_with_the_real_method_digest():
    e = _entry(GOLDEN["method"], GOLDEN["units"])
    assert len(e["units"]) == 221
    assert rel.r(e) == Fraction(3533, 4369)
    assert rel.interval(e) == (Fraction(3502, 4399), Fraction(3681, 4484))
    assert rel.shown(e) == "R 80.9 [79.6, 82.1], 221 units"


def test_the_interval_is_a_function_of_method_stratum_and_units_alone():
    e = _entry(GOLDEN["method"], GOLDEN["units"][:30])
    same = _entry(GOLDEN["method"], GOLDEN["units"][:30], scored="2027-01-01",
                  sample={"id": "another", "seed": "0" * 64})
    assert rel.interval(e) == rel.interval(same)
    assert rel.interval(e) != rel.interval(_entry("sha256:" + "f" * 64, GOLDEN["units"][:30]))
    assert rel.interval(e) != rel.interval(dict(e, stratum={"extra.department": "Asian Art"}))


def test_a_unit_with_no_claims_is_left_out_and_one_unit_has_no_interval():
    assert rel.interval(_entry(units=((3, 1, 0), (0, 0, 0)))) is None
    assert "no interval" in rel.shown(_entry(units=((3, 1, 0),)))
    with_empty = _entry(units=((3, 1, 0), (2, 0, 1), (0, 0, 0)))
    assert rel.interval(with_empty) == rel.interval(_entry(units=((3, 1, 0), (2, 0, 1))))


def test_a_step_sister_with_her_index_round_trips_at_14_and_the_index_is_inside_collection_id():
    c = cx.from_dict(_v14())
    cx.validate(c)
    assert c.version == 14 and cx.is_step(c)
    assert cx.loads(c.canonical()) == c
    d = _v14()
    d["reliability"][0]["units"][0][0] += 1
    other = cx.from_dict(d)
    assert other.collection_id != c.collection_id
    assert other.space_id == c.space_id, "the index is outside space_id"


def test_the_index_is_absent_below_14_and_required_at_14():
    d = _step()
    d["reliability"] = [_entry()]
    with pytest.raises(CodexError):
        cx.from_dict(d)
    d = _v14()
    del d["reliability"]
    with pytest.raises(CodexError):
        cx.from_dict(d)
    with pytest.raises(CodexError, match="at least one"):
        cx.from_dict(_v14([])).canonical()


def test_14_is_written_for_a_step_sister_alone_in_this_build():
    d = _v14()
    del d["step_of"]
    with pytest.raises(CodexError, match="step-sister alone"):
        cx.from_dict(d)


def test_an_entry_of_another_method_than_hers_is_refused():
    with pytest.raises(CodexError, match="not a method whose claims"):
        cx.validate(cx.from_dict(_v14([_entry("sha256:" + "e" * 64)])))


@pytest.mark.parametrize("change, words", [
    (lambda e: e.update(units=[]), "at least one"),
    (lambda e: e.update(units=[[1, 2]]), "three integers"),
    (lambda e: e.update(units=[[1, -1, 0]]), "three integers"),
    (lambda e: e.update(units=[[1, True, 0]]), "three integers"),
    (lambda e: e["rubric"].update(sha256="0" * 64), "not the sha256"),
    (lambda e: e.update(scored="8 Dec 2026"), "YYYY-MM-DD"),
    (lambda e: e.update(sample={"id": "x"}), "sample"),
    (lambda e: e.update(stratum={"department": ""}), "stratum"),
    (lambda e: e.update(stratum={"not a field": "x"}), "stratum"),
    (lambda e: e.update(carried_from=e["method"]), "carried_from"),
    (lambda e: e.update(R="80.9"), "unknown"),
    (lambda e: e.update(adopted=None), "adopted"),
    (lambda e: e.update(adopted="12 Dec 2026", carried_from="sha256:" + "b" * 64), "adopted"),
    (lambda e: e.update(adopted="2026-12-12"), "names no method"),
])
def test_a_malformed_entry_is_refused(change, words):
    e = _entry()
    change(e)
    with pytest.raises(CodexError, match=words):
        rel.validate([e])


def test_entries_are_sorted_unique_and_their_strata_nested():
    a = _entry(stratum={})
    b = _entry(stratum={"extra.department": "Asian Art"})
    c = _entry(stratum={"extra.department": "Asian Art", "extra.classification": "Bronzes"})
    rel.validate(sorted([a, b, c], key=rel.sort_key))
    with pytest.raises(CodexError, match="sorted"):
        rel.validate(sorted([a, b, c], key=rel.sort_key, reverse=True))
    with pytest.raises(CodexError, match="share both"):
        rel.validate([a, copy.deepcopy(a)])
    d = _entry(stratum={"extra.culture": "Japan"})
    with pytest.raises(CodexError, match="neither"):
        rel.validate(sorted([b, d], key=rel.sort_key))


def test_with_index_gives_her_codex_at_14_in_the_same_space_and_refuses_a_second_time():
    old = cx.from_dict(_step())
    m = rel.method_digest(old.step_of["method"])
    b = _entry(m, stratum={"extra.department": "Asian Art"})
    a = _entry(m)
    new = rel.with_index(old, [a, b])                       # sorted on the way in, by canonical bytes:
    assert new.version == 14 and new.space_id == old.space_id   # '{"' sorts before '{}'
    assert [e["stratum"] for e in new.reliability] == [{"extra.department": "Asian Art"}, {}]
    assert new.collection_id != old.collection_id
    with pytest.raises(CodexError, match="already"):
        rel.with_index(new, [a, b])
    with pytest.raises(CodexError, match="not a method whose claims"):
        rel.with_index(old, [_entry()])


def test_load_reads_a_list_or_one_entry(tmp_path):
    f = tmp_path / "e.json"
    f.write_text(json.dumps(_entry()), encoding="utf-8")
    assert rel.load(f) == [_entry()]
    f.write_text("{", encoding="utf-8")
    with pytest.raises(CodexError, match="JSON"):
        rel.load(f)


# --------------------------------------------------------------------------
# an index ADOPTED from another step-sister (09 §9.3, amended 2026-12-12;
# operator: "Use the same reliability index of the Met described")

#: the Louvre's attribution fields (app/plugins/louvre/source.py), against
#: the Met's in `_check`: the two sisters' methods differ in `check.fields`
LOUVRE_FIELDS = {"makers": ["creators"], "begin": "extra.dateCreated.startYear",
                 "end": "extra.dateCreated.endYear", "date": "extra.displayDateCreated"}


def _sister(entries=None, fields=None):
    d = _step(check=_check(**({"fields": fields} if fields else {})))
    c = cx.from_dict(d)
    if entries is None:
        return c
    d["version"] = cx.RELIABILITY_VERSION
    d["reliability"] = entries(rel.method_digest(d["step_of"]["method"]))
    return cx.from_dict(d)


def test_an_adopted_entry_is_valid_and_absent_elsewhere_so_no_entry_written_moves():
    e = _entry(carried_from="sha256:" + "b" * 64, adopted="2026-12-12")
    rel.validate([e])
    assert "adopted" not in _entry(), "an entry not adopted carries no key, never null"
    assert rel.shown(e) == rel.shown(_entry(carried_from="sha256:" + "b" * 64))


def test_adopt_takes_the_sisters_counts_for_her_own_method_naming_the_sisters():
    met = _sister(lambda m: [_entry(m, GOLDEN["units"], sample={"id": "met-campaign-1+met-campaign-2",
                                                                "seed": None})])
    louvre = _sister(fields=LOUVRE_FIELDS)
    mine = rel.method_digest(louvre.step_of["method"])
    (a,) = rel.adopt(met, louvre, "2026-12-12")
    (m,) = met.reliability
    assert a["method"] == mine != m["method"]
    assert a["carried_from"] == m["method"] and a["adopted"] == "2026-12-12"
    assert {k: a[k] for k in ("stratum", "units", "sample", "rubric", "scored")} == \
        {k: m[k] for k in ("stratum", "units", "sample", "rubric", "scored")}
    assert rel.r(a) == rel.r(m) and rel.shown(a) == rel.shown(m) == "R 80.9 [79.6, 82.1], 221 units"
    new = rel.with_index(louvre, rel.adopt(met, louvre, "2026-12-12"))
    assert new.version == 14 and new.space_id == louvre.space_id
    assert cx.loads(new.canonical()) == new
    assert rel.method_diff(met.step_of["method"], louvre.step_of["method"]) == ["check.fields"]


def test_adopt_refuses_no_index_her_own_method_and_a_stratum_of_the_other_source():
    louvre = _sister(fields=LOUVRE_FIELDS)
    with pytest.raises(CodexError, match="no reliability index"):
        rel.adopt(_sister(), louvre, "2026-12-12")
    same = _sister(lambda m: [_entry(m)])
    with pytest.raises(CodexError, match="nothing is adopted"):
        rel.adopt(same, _sister(), "2026-12-12")
    strata = _sister(lambda m: [_entry(m, stratum={"extra.department": "Asian Art"})])
    with pytest.raises(CodexError, match="pooled index"):
        rel.adopt(strata, louvre, "2026-12-12")
    import dataclasses
    with pytest.raises(CodexError, match="step-sister"):
        rel.adopt(cx.from_dict(_v14()), dataclasses.replace(louvre, step_of=None), "2026-12-12")


def test_method_diff_names_the_paths_two_levels_deep():
    a = {"model": {"weights": "w", "label": "x"}, "check": {"version": 3, "fields": {"date": "date"}}}
    b = {"model": {"weights": "w", "label": "y"}, "check": {"version": 3, "fields": {"date": "d2"}}}
    assert rel.method_diff(a, b) == ["check.fields", "model.label"]
    assert rel.method_diff(a, a) == []
