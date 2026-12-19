"""A gate's own fault is an ERROR, never a deferral (2026-12-16: Met's figures
side raised `TypeError: 'Image' object is not iterable` in the kept-answers
key, was read as "the encoder was unreachable", exited 3 and was retried for
ever by supervise-pass). Only the endpoint's state defers (03 §3.1)."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.engines import embeddings, run_check
from app.hold import embedder as emb
from app.hold import gate_answers as ga
from app.vega.tag import Image
from tests.hold.test_codex_exactness import _v10
from app.hold import codex as cx

RUN = "sha256:" + "ab" * 32


def _gate(monkeypatch, raised: BaseException) -> None:
    monkeypatch.setattr(run_check, "reference", lambda *a, **k: [[1.0]] * 4)
    monkeypatch.setattr(run_check, "stated_run", lambda *a, **k: SimpleNamespace(
        weights="w", run_id=RUN, driver="cpu"))
    monkeypatch.setattr(run_check, "calibration_items", lambda *a, **k: [])
    monkeypatch.setattr(run_check, "fresh_contexts", lambda *a, **k: None)
    from app.rage import reference as rage_reference
    monkeypatch.setattr(rage_reference, "resolve", lambda *a, **k: None)

    def measure(*a, **k):
        raise raised
    monkeypatch.setattr(run_check.runs_mod, "validate", measure)


def _run(tmp_path):
    recipe = SimpleNamespace(exactness="exact", api="openai", url="http://e", model="m")
    return run_check._validate(tmp_path, "met", cx.from_dict(_v10()), recipe, key=object(), carry=False)


def test_a_fault_in_the_gate_s_own_code_is_an_error_not_a_deferral(monkeypatch, tmp_path):
    _gate(monkeypatch, TypeError("'Image' object is not iterable"))
    with pytest.raises(emb.GateError) as got:
        _run(tmp_path)
    assert not isinstance(got.value, emb.GateDeferred), "retrying cannot heal a code fault"
    assert "TypeError" in str(got.value)


@pytest.mark.parametrize("exc", [
    httpx.ConnectError("refused"),
    httpx.ReadTimeout("slow"),
    embeddings.EndpointBusy("503", status=503),
    ConnectionRefusedError(),
    TimeoutError(),
])
def test_the_endpoint_s_state_still_defers(monkeypatch, tmp_path, exc):
    _gate(monkeypatch, exc)
    with pytest.raises(emb.GateDeferred):
        _run(tmp_path)


def test_a_wrapped_endpoint_failure_still_defers(monkeypatch, tmp_path):
    try:
        try:
            raise httpx.ConnectError("refused")
        except httpx.ConnectError as inner:
            raise RuntimeError("the batch failed") from inner
    except RuntimeError as outer:
        wrapped = outer
    _gate(monkeypatch, wrapped)
    with pytest.raises(emb.GateDeferred):
        _run(tmp_path)


# ---- the kept-answers key for a figure ---------------------------------------------

def test_a_figure_has_a_key_named_by_its_text_and_its_png_s_digest():
    a = Image(text="figure", png=b"\x89PNG one")
    k = ga.request_key([a], api="vega", window=None, model="m")
    assert k == ga.request_key([Image(text="figure", png=b"\x89PNG one")], api="vega", window=None, model="m")
    assert k != ga.request_key([Image(text="figure", png=b"\x89PNG two")], api="vega", window=None, model="m")
    assert k != ga.request_key([Image(text="other", png=b"\x89PNG one")], api="vega", window=None, model="m")
    assert k != ga.request_key(["figure"], api="vega", window=None, model="m")


def test_texts_and_pairs_keep_the_keys_they_had():
    """Golden: kept answers recorded before figures stay valid."""
    import hashlib, json

    def before(inputs, api, window, model):
        body = {"api": api, "window": window, "model": model,
                "inputs": [t if isinstance(t, str) else list(t) for t in inputs]}
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    for inputs in (["è un testo"], [("q", "d")], ["a", ("b", "c")]):
        assert ga.request_key(inputs, api="vega", window=1024, model="m") == before(inputs, "vega", 1024, "m")


def test_a_figure_answer_is_kept_and_served(tmp_path):
    fig = Image(text="figure", png=b"\x89PNG")
    with ga.session(tmp_path, RUN, serve=False) as first:
        first.record([fig], [[0.5, 0.5]], {RUN}, api="vega", window=None, model="m")
    with ga.session(tmp_path, RUN, serve=True) as second:
        assert second.lookup([fig], api="vega", window=None, model="m") == [[0.5, 0.5]]
