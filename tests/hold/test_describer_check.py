"""The attribution check in the describer (operator, 2026-12-06, "B"): a
reading whose maker or date disagrees with its record's is corrected by the
model once, in its own exchange; what still disagrees is cut; the reading
file keeps the first text and what was done; a record whose maker or date
moves re-checks the first text instead of reading again (RULE 1)."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

from app.hold import attribution as at
from app.hold import describer as d
from app.plugins import step

from tests.hold.test_describer import METHOD, PIN, _answer, _fig, _jpeg, _load

CHECK_PROMPT = "Record:\n{record}\nDisagrees:\n{disagreements}\nRewrite it."
CHECKED = METHOD | {"check": {"version": at.VERSION, "fields": dict(at.DEFAULT_FIELDS),
                              "prompt": {"text": CHECK_PROMPT,
                                         "sha256": hashlib.sha256(CHECK_PROMPT.encode()).hexdigest()}}}
CARPEAUX = at.as_fields(at.Attribution(("Jean-Baptiste Carpeaux",), 1865, 1867, "1865–67"))
RODIN = at.as_fields(at.Attribution(("Auguste Rodin",), 1880, 1882, "1880–82"))

FIRST = 'A marble group. It is signed "A. Cain" on the base. The surface is worn.'
FIXED = "A marble group. It bears a signature on the base. The surface is worn."


def _figure(fields=CARPEAUX, content_hash="e" * 32):
    f, data = _fig(content_hash=content_hash)
    return d.Figure(f.source_uid, f.content_hash, f.snapshot, f.figure_sha256, f.load, fields), data


def _server(*answers):
    """A describer whose answers come in order; every request body kept."""
    bodies: list[dict] = []
    it = iter(answers)

    def post(url, json, timeout):
        bodies.append(json)
        return SimpleNamespace(status_code=200, json=lambda a=next(it): a)
    return d.Describer("http://m", "x", CHECKED, post=post), bodies


def _batch(root, figs, desc):
    return d.read_batch(root, figs, desc, pin=PIN, config_digest=lambda: PIN, load_of=_load)


def _file(root):
    [p] = list(root.rglob("*.json"))
    return json.loads(p.read_bytes())


# --- checked: the decision alone -----------------------------------------------

def _never(prompt):
    raise AssertionError("no correction is asked")


def test_a_method_without_a_check_an_agreeing_reading_and_an_unread_one_pass_unchanged():
    f, _ = _figure()
    r = d.Reading(FIRST, None)
    assert d.checked(METHOD, f, r, _never) is r
    agrees = d.Reading("A marble group signed “J.B. Carpeaux”.", None)
    assert d.checked(CHECKED, f, agrees, _never) is agrees
    refused = d.Reading("", "refused")
    assert d.checked(CHECKED, f, refused, _never) is refused


def test_a_disagreement_is_corrected_once_and_the_first_text_kept():
    f, _ = _figure()
    asked = []
    r = d.checked(CHECKED, f, d.Reading(FIRST, None), lambda p: asked.append(p) or d.Reading(FIXED, None))
    assert r.text == FIXED and r.unread is None
    assert asked == ['Record:\nMade by: Jean-Baptiste Carpeaux\nDate: 1865–67\nDisagrees:\n'
                     '- "A. Cain" names a maker the record does not state.\nRewrite it.']
    assert r.check == {"version": at.VERSION, "read": FIRST,
                       "disagreed": [{"kind": "maker", "said": '"A. Cain"'}],
                       "corrected": FIXED, "correction": None, "still": [], "cut": []}


def test_what_the_correction_still_gets_wrong_is_cut():
    f, _ = _figure()
    still = 'A marble group. It is signed "A. Rodin" on the base. The surface is worn.'
    r = d.checked(CHECKED, f, d.Reading(FIRST, None), lambda p: d.Reading(still, None))
    assert r.text == "A marble group. The surface is worn."
    assert r.check["corrected"] == still and r.check["still"] == [{"kind": "maker", "said": '"A. Rodin"'}]
    assert r.check["cut"] == ['It is signed "A. Rodin" on the base.']


def test_a_refused_or_cut_correction_cuts_the_first_text():
    f, _ = _figure()
    for fixed, why in ((d.Reading("", "refused"), "refused"),
                       (d.Reading("A marble", None, cut=True), "cut")):
        r = d.checked(CHECKED, f, d.Reading(FIRST, None), lambda p, x=fixed: x)
        assert r.text == "A marble group. The surface is worn."
        assert r.check["correction"] == why and r.check["corrected"] is None


def test_a_reading_cut_to_nothing_is_unread_empty_with_its_check():
    f, _ = _figure()
    r = d.checked(CHECKED, f, d.Reading('It is signed "A. Cain".', None), lambda p: d.Reading("", "empty"))
    assert (r.text, r.unread) == ("", "empty") and r.check["read"] == 'It is signed "A. Cain".'


# --- the batch: the correction in the reading's own exchange -------------------

def test_the_correction_is_asked_in_the_readings_exchange_and_written_with_its_check(tmp_path):
    f, data = _figure()
    desc, bodies = _server(_answer(FIRST), _answer(FIXED))
    assert _batch(tmp_path, [f], desc).written == 1
    first, second = bodies
    assert second["messages"][0] == first["messages"][0]           # the prompt and the figure
    assert second["messages"][1] == {"role": "assistant", "content": FIRST}
    assert second["messages"][2]["role"] == "user" and "A. Cain" in second["messages"][2]["content"]
    assert {k: second[k] for k in ("temperature", "top_k", "seed")} == \
        {k: first[k] for k in ("temperature", "top_k", "seed")}
    got = _file(tmp_path)
    assert got["text"] == FIXED and got["check"]["read"] == FIRST
    assert got["consistency"]["output_sha256"] == hashlib.sha256(FIXED.encode()).hexdigest()
    assert got["read_key"] == d.read_key(f, CHECKED)
    # the step-sister's record keeps it (invariant 11)
    [ref] = list(step.SOURCE.discover(SimpleNamespace(corpus_root=str(tmp_path))))
    doc = step.SOURCE.parse(step.SOURCE.fetch(ref))
    assert doc.sections == [("", FIXED)] and doc.extra["check"]["read"] == FIRST
    assert set(doc.extra) == set(step.source.CHECK_EXTRA_KEYS)


def test_an_agreeing_reading_asks_once_and_writes_a_null_check(tmp_path):
    f, _ = _figure()
    desc, bodies = _server(_answer("A marble group."))
    _batch(tmp_path, [f], desc)
    got = _file(tmp_path)
    assert len(bodies) == 1 and got["check"] is None and got["text"] == "A marble group."


def test_a_method_without_a_check_writes_the_bytes_it_always_did(tmp_path):
    f, data = _fig()
    desc = d.Describer("http://m", "x", METHOD, post=lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: _answer(FIRST)))
    _batch(tmp_path, [f], desc)
    got = _file(tmp_path)
    assert "check" not in got and "read_key" not in got and got["text"] == FIRST
    [ref] = list(step.SOURCE.discover(SimpleNamespace(corpus_root=str(tmp_path))))
    assert set(step.SOURCE.parse(step.SOURCE.fetch(ref)).extra) == set(step.source.EXTRA_KEYS)


# --- the carry: a record whose maker moved re-checks the first text (RULE 1) ----

def test_a_moved_maker_that_the_first_text_agrees_with_is_carried_with_no_model(tmp_path):
    f, _ = _figure(fields=CARPEAUX)
    desc, _ = _server(_answer('A marble group signed "A. Rodin".'), _answer("A marble group."))
    _batch(tmp_path, [f], desc)
    assert _file(tmp_path)["text"] == "A marble group."           # Rodin cut against Carpeaux
    moved, _ = _figure(fields=RODIN, content_hash="9" * 32)
    desc2, asked = _server()
    r = _batch(tmp_path, [moved], desc2)
    assert (r.carried, r.written) == (1, 0) and not asked
    got = _file(tmp_path)
    assert got["text"] == 'A marble group signed "A. Rodin".' and got["check"] is None
    assert got["carry_key"] == d.carry_key(moved, CHECKED) and got["source"]["content_hash"] == "9" * 32
    assert got["consistency"]["output_sha256"] == hashlib.sha256(got["text"].encode()).hexdigest()


def test_a_moved_maker_the_first_text_disagrees_with_reads_again(tmp_path):
    f, _ = _figure(fields=CARPEAUX)
    _batch(tmp_path, [f], _server(_answer("A marble group signed “J.B. Carpeaux”."))[0])
    moved, _ = _figure(fields=RODIN, content_hash="9" * 32)
    desc, asked = _server(_answer("A marble group."))
    r = _batch(tmp_path, [moved], desc)
    assert r.written == 1 and asked


def test_a_carried_check_is_the_bytes_a_fresh_read_writes(tmp_path):
    """RULE 1: indistinguishable from the book — the carried file equals the
    file a fresh read under the new fields writes."""
    f, _ = _figure(fields=CARPEAUX)
    text = 'A marble group signed "A. Rodin".'
    _batch(tmp_path / "a", [f], _server(_answer(text), _answer("A marble group."))[0])
    moved, _ = _figure(fields=RODIN, content_hash="9" * 32)
    _batch(tmp_path / "a", [moved], _server()[0])
    _batch(tmp_path / "b", [moved], _server(_answer(text))[0])
    assert _file(tmp_path / "a") == _file(tmp_path / "b")


def test_the_read_key_ignores_the_check_and_the_carry_key_does_not():
    f, _ = _figure()
    other = CHECKED | {"check": CHECKED["check"] | {"version": 99}}
    assert d.read_key(f, CHECKED) == d.read_key(f, other) == d.read_key(f, METHOD)
    assert d.carry_key(f, CHECKED) != d.carry_key(f, other)
    assert _jpeg()                                                # the fixture is a real image
