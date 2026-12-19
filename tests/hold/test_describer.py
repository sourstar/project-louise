"""The describer, stage (c): the resize 09 §9.3 fixes, one reading, the read
gate (03 §3.2 `read-gate`) and the read run's batch under option B (the
model file hashed before and after; a moved file DEFERS)."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.hold import describer as d
from app.plugins import step

PROMPT = "Describe what is visible in this image."
ENGINE = {"name": "localai/x", "device": "Intel(R) Arc(TM) Pro B70 Graphics"}
WEIGHTS = "sha256:" + "4" * 64
METHOD = {"model": {"weights": WEIGHTS, "precision": "F16", "label": "x"}, "engine": ENGINE,
          "prompt": {"text": PROMPT, "sha256": hashlib.sha256(PROMPT.encode()).hexdigest()},
          "decoding": {"temperature": 0, "seed": 0, "max_tokens": 256, "top_k": 1},
          "input": {"max_side": 64, "format": "png", "resizer": d.resizer_name()}}
PIN = "sha256:" + hashlib.sha256(b"model yaml").hexdigest()


def _jpeg(w=200, h=100, colour=(200, 30, 30)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(b, format="JPEG", quality=90)
    return b.getvalue()


# --- the input ----------------------------------------------------------------

@pytest.mark.parametrize("w,h,side,want", [
    (200, 100, 64, (64, 32)), (100, 200, 64, (32, 64)), (50, 40, 64, (50, 40)),
    (1000, 1, 64, (64, 1)),                       # max(1, …)
    (129, 3, 86, (86, 2)),                        # 3·86/129 = 2.0 exactly
    (128, 5, 64, (64, 2)),                        # 2.5 → 2: half to EVEN
    (128, 7, 64, (64, 4)),                        # 3.5 → 4: half to even
])
def test_the_size_rule_rounds_half_to_even_and_never_enlarges(w, h, side, want):
    assert d.scaled(w, h, side) == want


def test_prepare_hashes_the_pixels_not_the_file_and_is_deterministic():
    a = d.prepare(_jpeg(), max_side=64)
    b = d.prepare(_jpeg(), max_side=64)
    assert a == b and a.size == (64, 32)
    with Image.open(io.BytesIO(a.encoded)) as im:
        assert im.format == "PNG" and im.size == (64, 32)
        assert hashlib.sha256(im.convert("RGB").tobytes()).hexdigest() == a.input_sha256


def test_alpha_is_composited_over_white_and_exif_orientation_applied():
    b = io.BytesIO()
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(b, format="PNG")
    p = d.prepare(b.getvalue(), max_side=64)
    assert p.input_sha256 == hashlib.sha256(b"\xff" * 300).hexdigest()
    im = Image.new("RGB", (20, 10), (1, 2, 3))
    exif = im.getexif()
    exif[0x0112] = 6                              # rotate 90° on display
    b = io.BytesIO()
    im.save(b, format="JPEG", exif=exif)
    assert d.prepare(b.getvalue(), max_side=64).size == (10, 20)


# --- one reading --------------------------------------------------------------

def _answer(content=None, refusal=None):
    return {"choices": [{"message": {"content": content, "refusal": refusal}}]}


def test_a_reading_is_the_text_or_unread_refused_or_empty():
    assert d.reading_of(_answer("A red field.")) == d.Reading("A red field.", None)
    assert d.reading_of(_answer(None, "I can't help with that.")) == d.Reading("", "refused")
    assert d.reading_of(_answer("   ")) == d.Reading("", "empty")
    with pytest.raises(d.DescribeError):
        d.reading_of({"error": "x"})


def test_the_call_is_greedy_seeded_with_the_prompt_cache_off_and_the_image_inline():
    seen = {}

    def post(url, json, timeout):
        seen.update(url=url, body=json)
        return SimpleNamespace(status_code=200, json=lambda: _answer("A red field."))
    r = d.Describer("http://m:8080/", "describer", METHOD, post=post).read(d.prepare(_jpeg(), max_side=64))
    assert r.text == "A red field." and seen["url"] == "http://m:8080/v1/chat/completions"
    b = seen["body"]
    assert (b["temperature"], b["top_k"], b["seed"], b["cache_prompt"]) == (0, 1, 0, False)
    text, image = b["messages"][0]["content"]
    assert text["text"] == PROMPT and image["image_url"]["url"].startswith("data:image/png;base64,")


def test_an_unreachable_describer_is_a_deferral():
    def post(*a, **k):
        raise ConnectionError("down")
    with pytest.raises(d.DescribeError):
        d.Describer("http://m", "x", METHOD, post=post).read(d.prepare(_jpeg(), max_side=64))


# --- the read gate -------------------------------------------------------------

def _set(n=4):
    return [(f"{i:064x}", d.prepare(_jpeg(colour=(i * 40, 0, 0)), max_side=64)) for i in range(n)]


def test_the_gate_reads_in_order_reversed_over_three_loads_and_at_the_slots():
    loads, order = [], []
    figs = _set()

    def read(p):
        order.append(p.input_sha256)
        return d.Reading("same " + p.input_sha256[:4], None)
    v = d.read_gate(figs, read, lambda: loads.append(1), slots=2)
    assert v.passed and len(loads) == 3 and v.readings == 4 * 2 * 3 + 4
    hashes = [p.input_sha256 for _, p in figs]
    assert order[:8] == hashes + hashes[::-1]


def test_one_drifting_reading_fails_the_gate():
    figs = _set()
    calls = {"n": 0}

    def read(p):
        calls["n"] += 1
        return d.Reading("drift" if calls["n"] == 13 else "stable", None)
    v = d.read_gate(figs, read, lambda: None)
    assert not v.passed and len(v.mismatches) == 1 and "load 2" in v.mismatches[0]["how"]


# --- the read run's batch (option B) -----------------------------------------

def _load(run_id="sha256:" + "5" * 64, weights=WEIGHTS, engine=ENGINE):
    return SimpleNamespace(run_id=run_id, weights=weights, engine=engine, driver="d")


def _fig(uid="met:1", data=None, content_hash="e" * 32):
    data = data or _jpeg()
    return d.Figure(uid, content_hash, "sha256:" + "f" * 64, hashlib.sha256(data).hexdigest(),
                    lambda: data), data


def _describer(text="A red field."):
    return d.Describer("http://m", "x", METHOD,
                       post=lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: _answer(text)))


def test_a_batch_is_written_when_the_file_is_the_pin_before_and_after(tmp_path):
    f, data = _fig()
    r = d.read_batch(tmp_path, [f], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    assert (r.written, r.deferred) == (1, 0)
    # and the plugin reads it as 09 §9.5's record
    [ref] = list(step.SOURCE.discover(SimpleNamespace(corpus_root=str(tmp_path))))
    raw = step.SOURCE.fetch(ref)
    doc = step.SOURCE.parse(raw)
    assert doc.sections == [("", "A red field.")]
    assert raw.raw_hash == hashlib.blake2b(data, digest_size=16).hexdigest()
    assert doc.extra["consistency"]["input_sha256"] == d.prepare(data, max_side=64).input_sha256
    # carried, not read again
    again = d.read_batch(tmp_path, [f], _describer("other"), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    assert (again.written, again.carried) == (0, 1)


def test_a_file_moved_before_or_during_the_batch_defers_and_writes_nothing(tmp_path):
    f, _ = _fig()
    moved = "sha256:" + "0" * 64
    r = d.read_batch(tmp_path, [f], _describer(), pin=PIN, config_digest=lambda: moved, load_of=_load)
    assert (r.written, r.deferred) == (0, 1) and "not the pin" in r.why
    seq = iter([PIN, moved])
    r = d.read_batch(tmp_path, [f], _describer(), pin=PIN, config_digest=lambda: next(seq), load_of=_load)
    assert (r.written, r.deferred) == (0, 1) and "moved during the batch" in r.why
    assert not list(tmp_path.rglob("*.json"))


def test_one_missing_and_one_corrupt_figure_never_stall_the_others(tmp_path):
    good, _ = _fig("met:1")
    other, _ = _fig("met:2", data=_jpeg(colour=(1, 200, 3)))
    missing = d.Figure("met:3", "e" * 32, good.snapshot, "a" * 64, lambda: (_ for _ in ()).throw(
        FileNotFoundError("not held yet")))
    corrupt = d.Figure("met:4", "e" * 32, good.snapshot, good.figure_sha256, lambda: b"other bytes")
    errors = tmp_path / "state" / "read-errors.json"
    corpus = tmp_path / "corpus"
    r = d.read_batch(corpus, [good, missing, corrupt, other], _describer(), pin=PIN,
                     config_digest=lambda: PIN, load_of=_load, errors_path=errors, now=lambda: "T")
    assert (r.written, r.waiting, r.errors, r.deferred) == (2, 1, 1, 0)
    recorded = d.read_errors(errors)
    assert list(recorded) == [f"met:4#figure={good.figure_sha256}"]
    assert "not the sha256 its record names" in recorded[f"met:4#figure={good.figure_sha256}"]["error"]
    # the next pass never picks the corrupt figure again; the missing one waits
    calls = []
    desc = d.Describer("http://m", "x", METHOD, post=lambda *a, **k: calls.append(1) or SimpleNamespace(
        status_code=200, json=lambda: _answer("A red field.")))
    again = d.read_batch(corpus, [good, missing, corrupt, other], desc, pin=PIN,
                         config_digest=lambda: PIN, load_of=_load, errors_path=errors)
    assert (again.written, again.carried, again.waiting, again.errors) == (0, 2, 1, 0) and not calls


def test_undecodable_bytes_are_a_fault_too(tmp_path):
    data = b"not an image at all"
    f = d.Figure("met:5", "e" * 32, "sha256:" + "f" * 64, hashlib.sha256(data).hexdigest(), lambda: data)
    errors = tmp_path / "errors.json"
    r = d.read_batch(tmp_path / "c", [f], _describer(), pin=PIN, config_digest=lambda: PIN,
                     load_of=_load, errors_path=errors)
    assert r.errors == 1 and "does not decode" in next(iter(d.read_errors(errors).values()))["error"]


def test_a_reading_cut_at_max_tokens_is_a_fault_never_written(tmp_path):
    """The operator, 2026-11-30: two masterpieces ended mid-sentence at 512."""
    cut = {"choices": [{"message": {"content": "The brushwork is loose and"}, "finish_reason": "length"}]}
    assert d.reading_of(cut).cut and not d.reading_of(_answer("Whole.")).cut
    f, _ = _fig()
    errors = tmp_path / "errors.json"
    desc = d.Describer("http://m", "x", METHOD, post=lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: cut))
    r = d.read_batch(tmp_path / "c", [f], desc, pin=PIN, config_digest=lambda: PIN,
                     load_of=_load, errors_path=errors)
    assert (r.written, r.errors, r.deferred) == (0, 1, 0)
    assert "max_tokens" in next(iter(d.read_errors(errors).values()))["error"]
    assert not list((tmp_path / "c").rglob("*.json"))


def test_a_cut_reading_keeps_what_it_was_a_loop_or_a_long_description():
    """The operator, 2026-12-17: "Check if the result is a long description or an error"."""
    loop = d.fragment_of("A portrait. " + "The sitter wears a dark coat with a white collar. " * 40)
    assert loop["looping"] and "loop" in loop["kind"] and len(loop["tail"]) == d.FRAGMENT_TAIL
    assert loop["loop_from"] == len("A portrait. ") and loop["before_loop"] == "A portrait. "
    digits = d.fragment_of("An inscription reads: " + "\u0660" * 900)
    assert digits["looping"] and digits["loop_from"] == len("An inscription reads: ")
    long_ = d.fragment_of(" ".join(f"word{i}" for i in range(1500)))
    assert not long_["looping"] and long_["words"] == 1500 and "long description" in long_["kind"]


def test_a_cut_fault_records_its_fragment_and_only_reads_it_again(tmp_path):
    cut = {"choices": [{"message": {"content": "The brushwork is loose and"}, "finish_reason": "length"}]}
    answers = [cut]
    f, _ = _fig()
    errors = tmp_path / "errors.json"
    desc = d.Describer("http://m", "x", METHOD, post=lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: answers[0]))
    d.read_batch(tmp_path / "c", [f], desc, pin=PIN, config_digest=lambda: PIN,
                 load_of=_load, errors_path=errors)
    [entry] = d.read_errors(errors).values()
    assert entry["fragment"]["words"] == 5 and not entry["fragment"]["looping"]
    answers[0] = _answer("Whole.")
    skipped = d.read_batch(tmp_path / "c", [f], desc, pin=PIN, config_digest=lambda: PIN,
                           load_of=_load, errors_path=errors)
    assert skipped.written == 0 and d.read_errors(errors)           # a fault stays out of a pass
    again = d.read_batch(tmp_path / "c", [f], desc, pin=PIN, config_digest=lambda: PIN,
                         load_of=_load, errors_path=errors, again=True)
    assert again.written == 1 and d.read_errors(errors) == {}       # read, and its fault cleared


def test_a_cut_of_another_run_is_read_again_and_a_bytes_fault_never():
    """2026-12-17: the engine moved and 3 of 5 cut figures read whole."""
    import tempfile
    tmp = Path(tempfile.mkdtemp())
    f, _ = _fig()
    errors = tmp / "errors.json"
    k = d.figure_key(f)
    cut = "the reading stopped at the method's max_tokens (2048): a fragment, not written"
    d.record_errors(errors, {k: {"source": f.source_uid, "error": cut, "run_id": "sha256:" + "9" * 64}})
    desc = d.Describer("http://m", "x", METHOD, post=lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: _answer("Whole.")))
    r = d.read_batch(tmp / "c", [f], desc, pin=PIN, config_digest=lambda: PIN,
                     load_of=_load, errors_path=errors)
    assert r.written == 1 and d.read_errors(errors) == {}
    assert d.stands({"error": "the figure does not decode: x"}, "sha256:" + "5" * 64)
    assert not d.stands({"error": cut}, "sha256:" + "5" * 64)                # no run recorded: once more


def test_a_refusal_is_written_as_a_result(tmp_path):
    f, _ = _fig()
    desc = d.Describer("http://m", "x", METHOD, post=lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: _answer(None, "no")))
    assert d.read_batch(tmp_path, [f], desc, pin=PIN, config_digest=lambda: PIN, load_of=_load).written == 1
    [p] = list(tmp_path.rglob("*.json"))
    assert json.loads(p.read_bytes())["unread"] == "refused"


# --- the served file (München, 2026-11-29: /api/models/edit) -----------------

def test_the_served_yaml_is_hashed_and_an_answer_without_config_is_refused():
    yaml = "name: describer\nparameters:\n  model: q.gguf\n"
    ok = lambda url, timeout: SimpleNamespace(status_code=200,           # noqa: E731
                                              json=lambda: {"name": "describer", "config": yaml})
    assert d.served_digest("http://m", "describer", get=ok)() == \
        "sha256:" + hashlib.sha256(yaml.encode()).hexdigest()
    changed = lambda url, timeout: SimpleNamespace(status_code=200,      # noqa: E731
                                                   json=lambda: {"name": "describer"})
    with pytest.raises(d.DescribeError, match="no `config`"):
        d.served_digest("http://m", "describer", get=changed)()


def test_another_load_or_a_reload_during_the_batch_defers(tmp_path):
    f, _ = _fig()
    other = lambda: _load(weights="sha256:" + "6" * 64)          # noqa: E731
    r = d.read_batch(tmp_path, [f], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=other)
    assert r.deferred == 1 and "weights" in r.why
    # another ENGINE under the same weights is not refused here (the
    # operator, 2026-12-06 and 2026-12-14): a new engine is a new run, and
    # the run must have passed her read gate (`read_run.gate_passed`)
    assert d._load_matches(_load(engine={"name": "localai/y"}), _describer().method) is None
    loads = iter([_load(), _load(run_id="sha256:" + "7" * 64)])
    r = d.read_batch(tmp_path, [f], _describer(), pin=PIN, config_digest=lambda: PIN,
                     load_of=lambda: next(loads))
    assert r.deferred == 1 and "reloaded" in r.why
    def away():
        raise ConnectionError("vega down")
    r = d.read_batch(tmp_path, [f], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=away)
    assert r.deferred == 1 and not list(tmp_path.rglob("*.json"))


# --- the carry (stage (d); Architecture, 2026-11-29) ----------------------------

def _counting(text="A red field."):
    calls = []
    desc = d.Describer("http://m", "x", METHOD, post=lambda *a, **k: calls.append(1) or SimpleNamespace(
        status_code=200, json=lambda: _answer(text)))
    return desc, calls


def test_a_moved_record_with_the_same_figure_and_prompt_fields_is_carried_not_read(tmp_path):
    f, data = _fig(content_hash="e" * 32)
    d.read_batch(tmp_path, [f], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    moved = d.Figure(f.source_uid, "9" * 32, "sha256:" + "8" * 64, f.figure_sha256, f.load)
    desc, calls = _counting("another text")
    r = d.read_batch(tmp_path, [moved], desc, pin=PIN, config_digest=lambda: PIN, load_of=_load)
    assert (r.carried, r.written) == (1, 0) and not calls, "the prompt reads no field: the figure decides"
    [p] = list(tmp_path.rglob("*.json"))
    got = json.loads(p.read_bytes())
    assert got["text"] == "A red field." and got["source"]["content_hash"] == "9" * 32


def test_a_field_the_prompt_reads_moving_reads_the_figure_again(tmp_path):
    f, data = _fig()
    quoted = d.Figure(f.source_uid, f.content_hash, f.snapshot, f.figure_sha256, f.load,
                      fields=(("title", "Wheat Field"),))
    d.read_batch(tmp_path, [quoted], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    renamed = d.Figure(f.source_uid, "9" * 32, f.snapshot, f.figure_sha256, f.load,
                       fields=(("title", "Wheat Field with Cypresses"),))
    desc, calls = _counting("another text")
    r = d.read_batch(tmp_path, [renamed], desc, pin=PIN, config_digest=lambda: PIN, load_of=_load)
    assert r.written == 1 and calls, "a quoted field moved: read again, never carried"
    # and under the same key nothing is asked, even with the content_hash unchanged
    desc2, calls2 = _counting()
    d.read_batch(tmp_path, [renamed], desc2, pin=PIN, config_digest=lambda: PIN, load_of=_load)
    assert not calls2


def test_another_method_is_never_carried(tmp_path):
    f, _ = _fig()
    d.read_batch(tmp_path, [f], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    other = dict(METHOD, prompt={"text": "Describe.", "sha256": hashlib.sha256(b"Describe.").hexdigest()})
    calls = []
    desc = d.Describer("http://m", "x", other, post=lambda *a, **k: calls.append(1) or SimpleNamespace(
        status_code=200, json=lambda: _answer("x")))
    moved = d.Figure(f.source_uid, "9" * 32, f.snapshot, f.figure_sha256, f.load)
    d.read_batch(tmp_path, [moved], desc, pin=PIN, config_digest=lambda: PIN, load_of=_load)
    assert calls


# --- the describer's load goes through Louise's room (München, 2026-11-30 22:04Z) ---
# Its first request loaded the 35B inside LocalAI beside six resident models: no
# room made, nothing counted against the host, and the card's overflow filled the
# host into the kernel's global OOM.

def test_a_cold_describer_is_loaded_through_the_room_before_its_request():
    from app.engines import model_load
    calls = []

    def post(url, json, timeout):
        calls.append(("post", url, json.get("max_tokens"), "image_url" in str(json)))
        return SimpleNamespace(status_code=200, json=lambda: _answer("A red field."))

    def ensure(server, model, send, *, caller):
        calls.append(("ensure", server, model, caller))
        send(model_load.load_timeout_s(model))
    r = d.Describer("http://m:8080/", "describer", METHOD, post=post, ensure=ensure).read(
        d.prepare(_jpeg(), max_side=64))
    assert r.text == "A red field."
    assert calls == [("ensure", "http://m:8080/", "describer", "describer"),
                     ("post", "http://m:8080/v1/chat/completions", 1, False),   # the warm: one token, no image
                     ("post", "http://m:8080/v1/chat/completions", 256, True)]


def test_a_load_the_room_defers_is_a_deferral_and_the_image_is_never_sent():
    from app.engines import model_load
    sent = []

    def ensure(server, model, send, *, caller):
        raise model_load.LoadDeferred("describer: not loaded now — the 2,926 MiB it is over the card would "
                                      "page to a host with 2,048 MiB available", model=model, bound_s=30.0)
    with pytest.raises(d.DescribeError, match="would page to a host"):
        d.Describer("http://m", "describer", METHOD, post=lambda *a, **k: sent.append(1),
                    ensure=ensure).read(d.prepare(_jpeg(), max_side=64))
    assert sent == []


def test_without_an_injected_post_the_load_hook_is_louise_s(monkeypatch):
    from app.engines import httpc, model_load
    seen = []
    monkeypatch.setattr(model_load, "ensure_loaded", lambda *a, **k: seen.append((a[:2], k)))
    monkeypatch.setattr(httpc, "post", lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: _answer("A red field.")))
    d.Describer("http://m", "describer", METHOD).read(d.prepare(_jpeg(), max_side=64))
    assert seen == [(("http://m", "describer"), {"caller": "describer"})]


def test_a_reading_names_her_slice_and_an_object_going_on_view_is_carried_to_it(tmp_path):
    import dataclasses
    f, _ = _fig()
    off = dataclasses.replace(f, slice="view=off/department=Egyptian_Art/photo=first")
    d.read_batch(tmp_path, [off], _describer(), pin=PIN, config_digest=lambda: PIN, load_of=_load)
    [p] = list(tmp_path.rglob("*.json"))
    assert json.loads(p.read_bytes())["source"]["slice"] == off.slice
    on = dataclasses.replace(f, slice="view=on/photo=first")
    calls = []
    desc = d.Describer("http://m", "x", METHOD, post=lambda *a, **k: calls.append(1) or SimpleNamespace(
        status_code=200, json=lambda: _answer("other")))
    r = d.read_batch(tmp_path, [on], desc, pin=PIN, config_digest=lambda: PIN, load_of=_load)
    assert (r.written, r.carried) == (0, 1) and not calls, "the same figure: carried, the model not asked"
    got = json.loads(p.read_bytes())
    assert got["source"]["slice"] == "view=on/photo=first" and got["text"] == "A red field."
    [ref] = list(step.SOURCE.discover(SimpleNamespace(corpus_root=str(tmp_path))))
    doc = step.SOURCE.parse(step.SOURCE.fetch(ref))
    from app.pack import slicing
    assert slicing.slice_of(slicing.scheme_for("step"), doc, 0) == "view=on/photo=first"


def test_the_pin_reads_the_files_slots_as_one_and_nothing_else_moves():
    """09 §9.3 `step_of.method.config`, amended 2026-12-14
    (docs/notes/describer-slots.md): a held Codex pinned at `parallel:1` stays
    pinned when the file runs 4 slots; any other byte still moves the pin."""
    one = b'{"options": ["use_jinja:true", "parallel:1", "cache_ram:0"]}'
    four = b'{"options": ["use_jinja:true", "parallel:4", "cache_ram:0"]}'
    assert d.slots_neutral(four) == one and d.slots_neutral(one) == one
    assert d.slots_neutral(b'options: [parallel:12, cache_ram:0]') == b'options: [parallel:1, cache_ram:0]'
    assert d.slots_neutral(b'"cache_ram:1"') == b'"cache_ram:1"'
    assert d.slots_neutral(b'"no-parallel:3"') == b'"no-parallel:3"', "only the option itself"

    def get(text):
        return lambda url, timeout: SimpleNamespace(status_code=200, json=lambda: {"config": text})
    assert d.served_digest("http://m", "x", get=get(four.decode()))() == \
        d.served_digest("http://m", "x", get=get(one.decode()))() == \
        "sha256:" + hashlib.sha256(one).hexdigest()
