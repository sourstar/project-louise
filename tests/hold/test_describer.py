"""The describer, stage (c): the resize, one reading, and the read run's
batch: each description written under its author's two tags (`extra.method`)
while the load in force is that author's, before and after the batch, and
carried by (figure sha256, `extra.method`). The read gate and option B's
model-file pin are gone (the operator, 2026-12-06,
docs/notes/step-sister-authors-amendment.md §3, §5): their tests with them."""
from __future__ import annotations

import hashlib
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from app.hold import describer as d
from app.plugins import step

PROMPT = "Describe what is visible in this image."
WEIGHTS = "sha256:" + "4" * 64
#: the platform describer's settings (describe/method.json's shape): defaults, unchecked
SETTINGS = {"prompt": PROMPT, "decoding": {"seed": 0, "max_tokens": 256},
            "input": {"max_side": 64, "format": "png"}}
#: the author her pass writes under: the label, the load's weights, the prompt's sha256
AUTHOR = step.model_method("x", WEIGHTS, PROMPT)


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
    r = d.Describer("http://m:8080/", "describer", SETTINGS, post=post).read(d.prepare(_jpeg(), max_side=64))
    assert r.text == "A red field." and seen["url"] == "http://m:8080/v1/chat/completions"
    b = seen["body"]
    assert (b["temperature"], b["top_k"], b["seed"], b["cache_prompt"]) == (0, 1, 0, False)
    text, image = b["messages"][0]["content"]
    assert text["text"] == PROMPT and image["image_url"]["url"].startswith("data:image/png;base64,")


def test_an_unreachable_describer_is_a_deferral():
    def post(*a, **k):
        raise ConnectionError("down")
    with pytest.raises(d.DescribeError):
        d.Describer("http://m", "x", SETTINGS, post=post).read(d.prepare(_jpeg(), max_side=64))


# --- the read run's batch: the author's load before and after ------------------

def _load(run_id="sha256:" + "5" * 64, weights=WEIGHTS):
    return SimpleNamespace(run_id=run_id, weights=weights, engine={}, driver="d")


def _fig(uid="met:1", data=None, content_hash="e" * 32):
    data = data or _jpeg()
    return d.Figure(uid, content_hash, "sha256:" + "f" * 64, hashlib.sha256(data).hexdigest(),
                    lambda: data), data


def _describer(text="A red field."):
    return d.Describer("http://m", "x", SETTINGS,
                       post=lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: _answer(text)))


def test_a_batch_is_written_under_its_author_when_the_load_is_theirs_before_and_after(tmp_path):
    f, data = _fig()
    r = d.read_batch(tmp_path, [f], _describer(), method=AUTHOR, load_of=_load)
    assert (r.written, r.deferred) == (1, 0)
    # and the plugin reads it as 09 §9.5's record
    [ref] = list(step.SOURCE.discover(SimpleNamespace(corpus_root=str(tmp_path))))
    raw = step.SOURCE.fetch(ref)
    doc = step.SOURCE.parse(raw)
    assert doc.sections == [("", "A red field.")]
    assert raw.raw_hash == hashlib.blake2b(data, digest_size=16).hexdigest()
    assert doc.extra["method"] == AUTHOR and "consistency" not in doc.extra
    assert doc.uid == step.uid(f.source_uid, f.figure_sha256, AUTHOR)
    # carried, not read again
    again = d.read_batch(tmp_path, [f], _describer("other"), method=AUTHOR, load_of=_load)
    assert (again.written, again.carried) == (0, 1)


def test_one_missing_and_one_corrupt_figure_never_stall_the_others(tmp_path):
    good, _ = _fig("met:1")
    other, _ = _fig("met:2", data=_jpeg(colour=(1, 200, 3)))
    missing = d.Figure("met:3", "e" * 32, good.snapshot, "a" * 64, lambda: (_ for _ in ()).throw(
        FileNotFoundError("not held yet")))
    corrupt = d.Figure("met:4", "e" * 32, good.snapshot, good.figure_sha256, lambda: b"other bytes")
    errors = tmp_path / "state" / "read-errors.json"
    corpus = tmp_path / "corpus"
    r = d.read_batch(corpus, [good, missing, corrupt, other], _describer(), method=AUTHOR, load_of=_load, errors_path=errors, now=lambda: "T")
    assert (r.written, r.waiting, r.errors, r.deferred) == (2, 1, 1, 0)
    recorded = d.read_errors(errors)
    assert list(recorded) == [f"met:4#figure={good.figure_sha256}"]
    assert "not the sha256 its record names" in recorded[f"met:4#figure={good.figure_sha256}"]["error"]
    # the next pass never picks the corrupt figure again; the missing one waits
    calls = []
    desc = d.Describer("http://m", "x", SETTINGS, post=lambda *a, **k: calls.append(1) or SimpleNamespace(
        status_code=200, json=lambda: _answer("A red field.")))
    again = d.read_batch(corpus, [good, missing, corrupt, other], desc, method=AUTHOR, load_of=_load, errors_path=errors)
    assert (again.written, again.carried, again.waiting, again.errors) == (0, 2, 1, 0) and not calls


def test_undecodable_bytes_are_a_fault_too(tmp_path):
    data = b"not an image at all"
    f = d.Figure("met:5", "e" * 32, "sha256:" + "f" * 64, hashlib.sha256(data).hexdigest(), lambda: data)
    errors = tmp_path / "errors.json"
    r = d.read_batch(tmp_path / "c", [f], _describer(), method=AUTHOR, load_of=_load, errors_path=errors)
    assert r.errors == 1 and "does not decode" in next(iter(d.read_errors(errors).values()))["error"]


def test_a_reading_cut_at_max_tokens_is_a_fault_never_written(tmp_path):
    """The operator, 2026-11-30: two masterpieces ended mid-sentence at 512."""
    cut = {"choices": [{"message": {"content": "The brushwork is loose and"}, "finish_reason": "length"}]}
    assert d.reading_of(cut).cut and not d.reading_of(_answer("Whole.")).cut
    f, _ = _fig()
    errors = tmp_path / "errors.json"
    desc = d.Describer("http://m", "x", SETTINGS, post=lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: cut))
    r = d.read_batch(tmp_path / "c", [f], desc, method=AUTHOR, load_of=_load, errors_path=errors)
    assert (r.written, r.errors, r.deferred) == (0, 1, 0)
    assert "max_tokens" in next(iter(d.read_errors(errors).values()))["error"]
    assert not list((tmp_path / "c").rglob("*.json"))


def test_a_refusal_is_written_as_a_result(tmp_path):
    f, _ = _fig()
    desc = d.Describer("http://m", "x", SETTINGS, post=lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: _answer(None, "no")))
    assert d.read_batch(tmp_path, [f], desc, method=AUTHOR, load_of=_load).written == 1
    [p] = list(tmp_path.rglob("*.json"))
    assert json.loads(p.read_bytes())["unread"] == "refused"


# --- the served file (München, 2026-11-29: /api/models/edit) -----------------

def test_the_served_yaml_is_read_byte_for_byte_and_an_answer_without_config_is_refused():
    yaml = "name: describer\nparameters:\n  model: q.gguf\n"
    assert d.served_yaml({"name": "describer", "config": yaml}) == yaml.encode()
    with pytest.raises(d.DescribeError, match="no `config`"):
        d.served_yaml({"name": "describer"})


def test_another_load_or_a_reload_during_the_batch_defers(tmp_path):
    f, _ = _fig()
    other = lambda: _load(weights="sha256:" + "6" * 64)          # noqa: E731
    r = d.read_batch(tmp_path, [f], _describer(), method=AUTHOR, load_of=other)
    assert r.deferred == 1 and "weights" in r.why
    loads = iter([_load(), _load(run_id="sha256:" + "7" * 64)])
    r = d.read_batch(tmp_path, [f], _describer(), method=AUTHOR, load_of=lambda: next(loads))
    assert r.deferred == 1 and "reloaded" in r.why
    def away():
        raise ConnectionError("vega down")
    r = d.read_batch(tmp_path, [f], _describer(), method=AUTHOR, load_of=away)
    assert r.deferred == 1 and not list(tmp_path.rglob("*.json"))


# --- the carry (stage (d); Architecture, 2026-11-29) ----------------------------

def _counting(text="A red field."):
    calls = []
    desc = d.Describer("http://m", "x", SETTINGS, post=lambda *a, **k: calls.append(1) or SimpleNamespace(
        status_code=200, json=lambda: _answer(text)))
    return desc, calls


def test_the_carry_key_is_the_figure_and_the_author():
    """§5 of step-sister-authors-amendment.md: (figure sha256, `extra.method`)."""
    from app.hold.codex import canonical_json
    fig = "c" * 64
    assert d.carry_key(fig, AUTHOR) == (fig, canonical_json(AUTHOR).decode("utf-8"))
    assert d.carry_key(fig, dict(reversed(list(AUTHOR.items())))) == d.carry_key(fig, AUTHOR)
    others = [step.human_method("Anna"), step.model_method("x", WEIGHTS, "Describe."),
              step.model_method("y", WEIGHTS, PROMPT), step.model_method("x", "sha256:" + "6" * 64, PROMPT)]
    assert len({d.carry_key(fig, m) for m in [AUTHOR, *others]}) == 5
    assert d.carry_key("d" * 64, AUTHOR) != d.carry_key(fig, AUTHOR)


def test_a_moved_record_with_the_same_figure_by_the_same_author_is_carried_not_read(tmp_path):
    f, data = _fig(content_hash="e" * 32)
    d.read_batch(tmp_path, [f], _describer(), method=AUTHOR, load_of=_load)
    moved = d.Figure(f.source_uid, "9" * 32, "sha256:" + "8" * 64, f.figure_sha256, f.load)
    desc, calls = _counting("another text")
    r = d.read_batch(tmp_path, [moved], desc, method=AUTHOR, load_of=_load)
    assert (r.carried, r.written) == (1, 0) and not calls, "the figure and its author decide"
    [p] = list(tmp_path.rglob("*.json"))
    got = json.loads(p.read_bytes())
    assert got["text"] == "A red field." and got["source"]["content_hash"] == "9" * 32


def test_another_author_is_never_carried_and_replaces_nothing(tmp_path):
    f, _ = _fig()
    d.read_batch(tmp_path, [f], _describer(), method=AUTHOR, load_of=_load)
    other = dict(SETTINGS, prompt="Describe.")
    author = step.model_method("x", WEIGHTS, "Describe.")
    calls = []
    desc = d.Describer("http://m", "x", other, post=lambda *a, **k: calls.append(1) or SimpleNamespace(
        status_code=200, json=lambda: _answer("x")))
    moved = d.Figure(f.source_uid, "9" * 32, f.snapshot, f.figure_sha256, f.load)
    r = d.read_batch(tmp_path, [moved], desc, method=author, load_of=_load)
    assert calls and (r.written, r.carried) == (1, 0)
    got = {json.dumps(json.loads(p.read_bytes())["method"], sort_keys=True) for p in tmp_path.rglob("*.json")}
    assert got == {json.dumps(m, sort_keys=True) for m in (AUTHOR, author)}, "the first author's stays"
    # and a person's description of the figure is carried by nothing a model reads
    assert not d.held(tmp_path, f, step.human_method("Anna"))
    assert not d.carry(tmp_path, f, step.human_method("Anna"))


# --- the describer's load goes through Louise's room (München, 2026-11-30 22:04Z) ---
# Its first request loaded the 35B inside LocalAI beside six resident models: no
# room made, nothing counted against the host, and the card's overflow filled the
# host into the kernel's global OOM.

def test_a_cold_describer_is_loaded_through_the_room_before_its_request():
    from app import model_load
    calls = []

    def post(url, json, timeout):
        calls.append(("post", url, json.get("max_tokens"), "image_url" in str(json)))
        return SimpleNamespace(status_code=200, json=lambda: _answer("A red field."))

    def ensure(server, model, send, *, caller):
        calls.append(("ensure", server, model, caller))
        send(model_load.load_timeout_s(model))
    r = d.Describer("http://m:8080/", "describer", SETTINGS, post=post, ensure=ensure).read(
        d.prepare(_jpeg(), max_side=64))
    assert r.text == "A red field."
    assert calls == [("ensure", "http://m:8080/", "describer", "describer"),
                     ("post", "http://m:8080/v1/chat/completions", 1, False),   # the warm: one token, no image
                     ("post", "http://m:8080/v1/chat/completions", 256, True)]


def test_a_load_the_room_defers_is_a_deferral_and_the_image_is_never_sent():
    from app import model_load
    sent = []

    def ensure(server, model, send, *, caller):
        raise model_load.LoadDeferred("describer: not loaded now — the 2,926 MiB it is over the card would "
                                      "page to a host with 2,048 MiB available", model=model, bound_s=30.0)
    with pytest.raises(d.DescribeError, match="would page to a host"):
        d.Describer("http://m", "describer", SETTINGS, post=lambda *a, **k: sent.append(1),
                    ensure=ensure).read(d.prepare(_jpeg(), max_side=64))
    assert sent == []


def test_without_an_injected_post_the_load_hook_is_louise_s(monkeypatch):
    from app import httpc, model_load
    seen = []
    monkeypatch.setattr(model_load, "ensure_loaded", lambda *a, **k: seen.append((a[:2], k)))
    monkeypatch.setattr(httpc, "post", lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: _answer("A red field.")))
    d.Describer("http://m", "describer", SETTINGS).read(d.prepare(_jpeg(), max_side=64))
    assert seen == [(("http://m", "describer"), {"caller": "describer"})]
