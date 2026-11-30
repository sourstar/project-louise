"""`create step` determined by the node (RULE 2; app/hold/step_create.py)."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from app.hold import codex as cx, read_set, step_create as sc
from app.hold.codex import CodexError, canonical_json
from tests.hold.conftest import pubmed

GOOD_ENGINE = {"device": "Intel(R) Arc(TM) Pro B70 Graphics",
               "env": {"GGML_SYCL_ENABLE_DNN": "0"},
               "options": {"Options": ["use_jinja:true", "parallel:1", "cache_ram:0"]}}


def _source():
    d = json.loads(pubmed(version=5).canonical())
    d.update(version=11)
    d["slicing"] = dict(d["slicing"], container="jsonl")
    d["space"] = dict(d["space"], exactness="exact", document={"instruction": "passage: "})
    return cx.from_dict(d)


def test_the_binding_settings_are_read_from_the_stated_run():
    assert sc.binding_settings_missing(GOOD_ENGINE) == [] and sc.slots_of(GOOD_ENGINE) == 1
    bad = dict(GOOD_ENGINE, env={}, options={"Options": ["parallel:4"]})
    words = " ".join(sc.binding_settings_missing(bad))
    assert "parallel:1" in words and "cache_ram:0" in words and "GGML_SYCL_ENABLE_DNN" in words


def test_her_codex_is_her_sources_space_and_validates_at_13():
    src = _source()
    run = SimpleNamespace(weights="sha256:" + "4" * 64,
                          engine=json.loads(src.canonical())["space"]["encoder"]["engine"])
    settings = sc.defaults()
    m = sc.method(run, config="sha256:" + "3" * 64, label=settings["label"], set_id=read_set.set_id(),
                  precision=settings["precision"], settings=settings)
    assert "projector" not in m["model"] and m["decoding"]["temperature"] == 0
    assert m["prompt"]["sha256"] == hashlib.sha256(settings["prompt"].encode()).hexdigest()
    her = cx.from_dict(sc.codex_dict(src, "2026-11", m, label=settings["label"], nonce="0" * 32))
    cx.validate(her)
    assert her.version == cx.STEP_VERSION and her.plugin == "step" and her.space_id == src.space_id
    assert her.step_of["collection_id"] == src.collection_id and her.step_of["snapshot"] == "2026-11"
    # the stricter of the two classes; the source's terms carried, the method's (Apache-2.0) none
    lic = her.license.to_dict()
    assert lic["class"] == src.license.cls
    assert lic["terms"] == [{"of": "source", "sha256": src.license.terms_sha256},
                            {"of": "method", "sha256": None}]


class _R:
    def __init__(self, code, body=None, text=""):
        self.status_code, self._b, self.text = code, body, text

    def json(self):
        return self._b

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_the_load_in_force_is_asked_of_vega_and_verified_and_refused_until_vega_answers():
    run = {"driver": "d", "engine": GOOD_ENGINE, "weights": "sha256:" + "4" * 64}
    rid = "sha256:" + hashlib.sha256(canonical_json(run)).hexdigest()
    seen = {}

    def get(url, timeout=None, params=None):
        seen.setdefault("urls", []).append((url, params))
        if url.endswith("/vega/loads"):
            return _R(200, {"run_id": rid})
        if url.endswith(f"/vega/runs/{rid}"):
            return _R(200, run)
        return _R(404)
    got = sc.load_in_force("http://m", "describer", "http://v", get=get, warm_up=False)
    assert got.run_id == rid and got.weights == run["weights"]
    # keyed by the LocalAI model NAME, never the .gguf the chat model shares
    assert seen["urls"][0] == ("http://v/vega/loads", {"model": "describer"})

    def no_route(url, timeout=None, params=None):
        return _R(404)
    warmed = []
    with pytest.raises(CodexError, match="no load of describer"):
        sc.load_in_force("http://m", "describer", "http://v", get=no_route,
                         post=lambda url, **k: warmed.append((url, k["json"]["max_tokens"])))
    assert warmed == [("http://m/v1/chat/completions", 1)], "a 404 wakes the describer once"


def test_an_idle_describer_is_woken_and_then_named():
    run = {"driver": "d", "engine": GOOD_ENGINE, "weights": "sha256:" + "4" * 64}
    rid = "sha256:" + hashlib.sha256(canonical_json(run)).hexdigest()
    state = {"loaded": False}

    def get(url, timeout=None, params=None):
        if url.endswith("/vega/loads"):
            return _R(200, {"model": "describer", "run_id": rid, "pid": 1, "since": "x"}) \
                if state["loaded"] else _R(404)
        return _R(200, run)
    got = sc.load_in_force("http://m", "describer", "http://v", get=get,
                           post=lambda url, **k: state.update(loaded=True))
    assert got.run_id == rid


def test_the_wake_goes_through_louise_s_room_and_a_deferred_load_is_said_never_sent(monkeypatch):
    """München, 2026-11-30 22:04Z: a plain request loaded the 35B beside six
    resident models, nothing counted against the host, and the node met the
    kernel's global OOM. The wake loads through `model_load.ensure_loaded`; a
    load deferred there is refused in its words and nothing is sent."""
    from app import httpc, model_load
    sent, asked = [], []
    monkeypatch.setattr(httpc, "post", lambda url, **k: sent.append(url))

    def deferred(server, model, send, *, caller):
        asked.append((server, model, caller))
        raise model_load.LoadDeferred(f"{model}: not loaded now — vega-bge-m3 works on the card",
                                      model=model, bound_s=30.0)
    monkeypatch.setattr(model_load, "ensure_loaded", deferred)
    with pytest.raises(CodexError, match="not loaded now — vega-bge-m3 works on the card"):
        sc.warm("http://m", "describer")
    assert asked == [("http://m", "describer", "describer")] and sent == []
    monkeypatch.setattr(model_load, "ensure_loaded", lambda *a, **k: asked.append("loaded"))
    sc.warm("http://m", "describer")
    assert asked[-1] == "loaded" and sent == ["http://m/v1/chat/completions"], "then the one-token request, as before"
