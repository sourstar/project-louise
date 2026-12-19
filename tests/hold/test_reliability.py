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
    assert rel.interval(e) == (Fraction(1178, 1479), Fraction(3581, 4361))
    assert rel.shown(e) == "R 80.9 [79.6, 82.1], 221 units"


def test_the_seed_is_9_1s_one_concatenation_never_the_bytes_joined():
    """09 §9.3's seed `H(method ‖ C(stratum) ‖ C(units))` is §9.1's H:
    SHA-256 over the canonical JSON ARRAY of the three strings. The reader
    joined them end to end until 2026-12-12 (gutenberg-data found it)."""
    method = "sha256:" + "ab" * 32
    e = {"method": method, "stratum": {"department": "Arms and Armor"},
         "units": [[1, 2, 0], [3, 0, 1]]}
    expected = hashlib.sha256(
        b'["' + method.encode() + b'","{\\"department\\":\\"Arms and Armor\\"}","[[1,2,0],[3,0,1]]"]'
    ).digest()
    assert rel.seed_of(e) == expected
    joined = hashlib.sha256(method.encode() + b'{"department":"Arms and Armor"}'
                            + b"[[1,2,0],[3,0,1]]").digest()
    assert rel.seed_of(e) != joined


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
    (lambda e: e.update(adopted="2026-12-12"), "unknown"),     # 2ec14ec1's key, withdrawn the same day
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
# the index is the AUTHOR's (09 §9.3, amended 2026-12-12; the operator: "the
# reliability index is to deal with the error rate of the machine made
# descriptions … for the same reason the author tag must be implemented as in
# the met described")

#: the Louvre's attribution fields (app/plugins/louvre/source.py), against
#: the Met's in `_check`: the two sisters' methods differ in `check.fields`
LOUVRE_FIELDS = {"makers": ["creators"], "begin": "extra.dateCreated.startYear",
                 "end": "extra.dateCreated.endYear", "date": "extra.displayDateCreated"}
MET_SAMPLE = {"id": "met-campaign-1+met-campaign-2", "seed": None}


def _sister(entries=None, fields=None, **method):
    """A step-sister (`_step` with a check); with `entries(legacy, author)`,
    at 14 with the entries it returns for her two possible keys."""
    d = _step(check=_check(**({"fields": fields} if fields else {})), **method)
    if entries is not None:
        m = d["step_of"]["method"]
        d["version"] = cx.RELIABILITY_VERSION
        d["reliability"] = sorted(entries(rel.method_digest(m), rel.author_digest(m)), key=rel.sort_key)
    return cx.from_dict(d)


def test_the_author_tag_is_the_12_06_shape_and_only_model_and_prompts_move_its_key():
    plain = _step()["step_of"]["method"]
    assert rel.author_of(plain) == {"kind": "model", "id": "Qwen3.6-35B-A3B", "model": "sha256:" + "1" * 64,
                                    "prompt": "sha256:" + plain["prompt"]["sha256"]}   # one prompt: its own
    m = _step(check=_check())["step_of"]["method"]
    assert rel.author_of(m)["prompt"] == rel.method_digest(
        {"describe": "sha256:" + m["prompt"]["sha256"], "check": "sha256:" + m["check"]["prompt"]["sha256"]})
    key = rel.author_digest(m)
    assert key == rel.method_digest(rel.author_of(m)) != rel.method_digest(m)
    for same in ({"check": _check(fields=LOUVRE_FIELDS)}, {"decoding": dict(m["decoding"], max_tokens=1024)},
                 {"input": dict(m["input"], max_side=2048)}, {"config": "sha256:" + "4" * 64},
                 {"set": "another"}, {"model": dict(m["model"], precision="Q8_0")}):
        assert rel.author_digest(_step(**{"check": _check(), **same})["step_of"]["method"]) == key, same
    other_check = _check(prompt={"sha256": hashlib.sha256(b"Correct it.").hexdigest(), "text": "Correct it."})
    for other in ({"model": dict(m["model"], weights="sha256:" + "2" * 64)},
                  {"model": dict(m["model"], label="another-describer")},
                  {"prompt": {"sha256": hashlib.sha256(b"Describe.").hexdigest(), "text": "Describe."}},
                  {"check": other_check}, {"check": None}):
        method = _step(**{"check": _check(), **other})["step_of"]["method"]
        method = {k: v for k, v in method.items() if v is not None}
        assert rel.author_digest(method) != key, other
    with pytest.raises(CodexError, match="author tag"):
        rel.author_of({"kind": "model", "model": {"weights": "sha256:" + "1" * 64}})
    with pytest.raises(CodexError, match="prompts"):
        rel.author_of({"kind": "model", "model": {"weights": "sha256:" + "1" * 64, "label": "x"}})


def test_keys_of_reads_the_two_earlier_keys_and_of_author_re_keys_either():
    m = _step(check=_check())["step_of"]["method"]
    first = dict(rel.author_of(m), prompt="sha256:" + m["prompt"]["sha256"])     # 9151ab99's tag
    assert rel.keys_of(m) == (rel.author_digest(m), rel.method_digest(first), rel.method_digest(m))
    met = _sister(lambda legacy, author: [_entry(rel.method_digest(first), GOLDEN["units"], sample=MET_SAMPLE)])
    cx.validate(met)
    (e,) = rel.of_author(met, _sister(fields=LOUVRE_FIELDS))
    assert e == dict(met.reliability[0], method=rel.author_digest(m))
    plain = _step()["step_of"]["method"]
    assert len(rel.keys_of(plain)) == 2, "no check: the first tag is the author's"


def test_an_annotations_claims_author_is_model_and_prompt_or_the_whole_matcher():
    model = {"kind": "model", "id": "gdata", "version": 3, "model": "sha256:" + "1" * 64,
             "prompt": "sha256:" + "2" * 64, "temperature": "0"}
    assert rel.claim_author(model) == {"kind": "model", "id": "gdata", "model": "sha256:" + "1" * 64,
                                       "prompt": "sha256:" + "2" * 64}
    assert rel.claim_author(dict(model, version=4)) == rel.claim_author(model), "the code is not the author"
    matcher = {"kind": "matcher", "id": "gutenberg-same-title", "version": 2}
    assert rel.claim_author(matcher) == matcher
    assert rel.claim_author({"kind": "wikidata"}) is None and rel.claim_author({"kind": "human"}) is None
    assert rel.prompts_digest({"a": "3" * 64}) == "sha256:" + "3" * 64
    assert rel.prompts_digest({"a": "3" * 64, "b": "4" * 64}) == rel.prompts_digest({"b": "4" * 64, "a": "3" * 64})
    with pytest.raises(CodexError, match="prompts"):
        rel.prompts_digest({})


def test_her_codex_validates_on_the_author_key_and_on_the_whole_method_key_written_12_08():
    cx.validate(_sister(lambda legacy, author: [_entry(author)]))
    cx.validate(_sister(lambda legacy, author: [_entry(legacy)]))   # met-described as she is
    with pytest.raises(CodexError, match="not a method whose claims"):
        cx.validate(_sister(lambda legacy, author: [_entry("sha256:" + "e" * 64)]))


def test_her_own_index_is_re_keyed_on_her_author_counts_and_strata_untouched():
    met = _sister(lambda legacy, author: [_entry(legacy, GOLDEN["units"], sample=MET_SAMPLE),
                                          _entry(legacy, stratum={"extra.department": "Asian Art"})])
    author = rel.author_digest(met.step_of["method"])
    got = rel.of_author(met, met)
    assert [e["method"] for e in got] == [author, author]
    assert [{k: v for k, v in e.items() if k != "method"} for e in got] == \
        [{k: v for k, v in e.items() if k != "method"} for e in met.reliability]
    assert [e["stratum"] for e in got] == [{"extra.department": "Asian Art"}, {}]   # 09 §9.3's order
    assert rel.r(got[1]) == rel.r(met.reliability[1]) == Fraction(3533, 4369)
    new = rel.with_index(met, got)
    assert new.space_id == met.space_id and new.collection_id != met.collection_id
    assert cx.loads(new.canonical()) == new
    with pytest.raises(CodexError, match="already"):       # a second run writes nothing
        rel.with_index(new, rel.of_author(new, new))


def test_the_louvre_takes_the_mets_pooled_entry_as_it_stands_one_author_one_index():
    met = _sister(lambda legacy, author: [_entry(author, GOLDEN["units"], sample=MET_SAMPLE),
                                          _entry(author, stratum={"extra.department": "Asian Art"})])
    louvre = _sister(fields=LOUVRE_FIELDS)
    (pooled,) = [e for e in met.reliability if not e["stratum"]]
    assert rel.of_author(met, louvre) == [pooled], "the same entry, byte for byte"
    met_legacy = _sister(lambda legacy, author: [_entry(legacy, GOLDEN["units"], sample=MET_SAMPLE)])
    assert rel.of_author(met_legacy, louvre) == [pooled], "re-keyed on the way: the same entry"
    new = rel.with_index(louvre, [pooled])
    assert new.version == 14 and new.space_id == louvre.space_id and new.reliability == (pooled,)


def test_another_author_no_index_a_stratum_alone_and_a_non_sister_are_refused():
    met = _sister(lambda legacy, author: [_entry(author)])
    with pytest.raises(CodexError, match="another author: her descriptions' prompt differ"):
        rel.of_author(met, _sister(prompt={"sha256": hashlib.sha256(b"Describe.").hexdigest(),
                                           "text": "Describe."}))
    m = _step()["step_of"]["method"]
    with pytest.raises(CodexError, match="another author: her descriptions' model differ"):
        rel.of_author(met, _sister(model=dict(m["model"], weights="sha256:" + "2" * 64)))
    with pytest.raises(CodexError, match="no reliability index"):
        rel.of_author(_sister(), _sister(fields=LOUVRE_FIELDS))
    strata = _sister(lambda legacy, author: [_entry(author, stratum={"extra.department": "Asian Art"})])
    with pytest.raises(CodexError, match="no pooled entry"):
        rel.of_author(strata, _sister(fields=LOUVRE_FIELDS))
    import dataclasses
    with pytest.raises(CodexError, match="step-sisters alone"):
        rel.of_author(met, dataclasses.replace(_sister(), step_of=None))


# --------------------------------------------------------------------------
# what a hit shows (05 §5.3, amended 2026-12-13: "Show accuracy beside the hit")

def test_a_hit_takes_the_most_specific_stratum_its_source_record_matches():
    m = _step()["step_of"]["method"]
    a = rel.author_digest(m)
    pooled = _entry(a, ((3, 1, 0), (2, 0, 1)))
    paint = _entry(a, ((1, 1, 0), (1, 1, 0)), stratum={"extra.classification": "Paintings"})
    paint_fr = _entry(a, ((1, 0, 0), (1, 0, 0)), stratum={"extra.classification": "Paintings", "lang": "fr"})
    other = _entry("sha256:" + "f" * 64, ((0, 1, 0), (0, 1, 0)))
    entries = [pooled, paint, paint_fr, other]
    rec = {"lang": "en", "extra": {"classification": "Paintings"}}
    assert rel.entry_for(entries, m, rec) is paint
    assert rel.entry_for(entries, m, dict(rec, lang="fr")) is paint_fr
    assert rel.entry_for(entries, m, {"extra": {"classification": "Prints"}}) is pooled
    assert rel.entry_for(entries, m, None) is pooled, "no source at hand: the pooled entry alone"
    assert rel.entry_for([paint, other], m, None) is None, "another author's entry is never borrowed"
    assert rel.entry_for([_entry(a, stratum={"derive:period@1": "x"})], m, rec) is None, \
        "no derivation is registered: a record matches none"


def test_accuracy_reads_r_its_interval_and_units_and_says_not_measured_otherwise():
    m = _step()["step_of"]["method"]
    e = _entry(rel.author_digest(m), [[3, 1, 0]] * 5 + [[2, 2, 0]] * 5)
    got = rel.accuracy([e], m, {})
    assert got == {"measured": True, "r": 0.625, "low": 0.55, "high": 0.7, "units": 10,
                   "scored": "2026-12-08", "stratum": {},
                   "text": "accuracy 62.5 % (55.0–70.0 %, 10 units)"}
    assert rel.shown(e) == "R 62.5 [55.0, 70.0], 10 units", "the same numbers as the CLI"
    one = rel.accuracy([_entry(rel.author_digest(m), [[3, 1, 0]])], m, {})
    assert one["text"] == "accuracy 75.0 % (1 unit)" and one["low"] is None
    assert rel.accuracy([], m, {}) == {"measured": False, "text": "accuracy not measured"}
    assert rel.accuracy([e], {"kind": "model"}, {}) == {"measured": False, "text": "accuracy not measured"}


def test_the_met_described_golden_reads_as_the_cli_shows_it(monkeypatch):
    e = _entry(GOLDEN["method"], GOLDEN["units"])
    monkeypatch.setattr(rel, "keys_of", lambda method: (GOLDEN["method"],))
    assert rel.accuracy([e], {}, {"extra": {}})["text"] == "accuracy 80.9 % (79.6–82.1 %, 221 units)"


def test_the_webs_start_warms_every_entry_so_no_ask_pays_its_interval(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.surfaces import web
    from app.node import collection_card
    monkeypatch.setattr(collection_card, "_document_counts", lambda c: ({}, 0.0))
    monkeypatch.setattr(rel, "_SHOWN", {})
    e = _entry(units=[[3, 1, 0]] * 5 + [[2, 2, 0]] * 5)
    her = SimpleNamespace(name="met-described", plugin="step", acquire_enabled=False,
                          manifest_path=tmp_path / "h", codex=SimpleNamespace(reliability=(e,)))
    plain = SimpleNamespace(name="met", plugin="met", acquire_enabled=False, manifest_path=tmp_path / "m",
                            codex=SimpleNamespace())
    assert collection_card.prewarm_counts([her, plain]) == {"met-described": ["counts", "accuracy"], "met": ["counts"]}
    assert list(rel._SHOWN) == [rel.seed_of(e)]
    monkeypatch.setattr(rel, "interval", lambda e: pytest.fail("the ask computed the interval again"))
    monkeypatch.setattr(rel, "keys_of", lambda m: (e["method"],))
    assert rel.accuracy([e], {}, {})["text"] == "accuracy 62.5 % (55.0–70.0 %, 10 units)"
