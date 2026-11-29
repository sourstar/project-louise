"""The read gate and the read run on a node (app/hold/read_run.py), the node faked."""
from __future__ import annotations

import hashlib
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from app.hold import codex as cx, describer as dsc, read_run, read_set
from app.hold.codex import CodexError
from tests.hold.test_codex_step import _step

YAML = b"name: describer\n"
CONFIG = "sha256:" + hashlib.sha256(YAML).hexdigest()


def _codex(engine):
    d = _step(set=read_set.set_id(), config=CONFIG, engine=engine,
              input={"max_side": 64, "format": "png", "resizer": dsc.resizer_name()})
    return cx.from_dict(d)


def _load(codex, run_id="sha256:" + "5" * 64):
    m = codex.step_of["method"]
    return SimpleNamespace(run_id=run_id, weights=m["model"]["weights"], engine=m["engine"], driver="d")


@pytest.fixture
def node(monkeypatch, tmp_path):
    base = _codex(_step()["step_of"]["method"]["engine"])
    state = {"codex": base, "loads": [], "text": lambda body: "A described figure."}
    monkeypatch.setattr(read_run.col, "read", lambda root, name: state["codex"])
    monkeypatch.setattr(read_run.col, "name_of", lambda root, cid: "met")

    def load_in_force(server, model, vega_url, get=None):
        return state["loads"].pop(0) if state["loads"] else _load(state["codex"])
    monkeypatch.setattr(read_run.step_create, "load_in_force", load_in_force)
    served = lambda url, timeout: SimpleNamespace(status_code=200,          # noqa: E731
                                                  json=lambda: {"config": YAML.decode()})

    def post(url, json, timeout):
        return SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {
            "content": state["text"](json)}}]})
    state.update(get=served, post=post, root=tmp_path)
    return state


def _gate(node, **k):
    return read_run.gate(node["root"], "met-described", server="http://m", model="describer",
                         vega_url="http://v", get=node["get"], post=node["post"],
                         reload=lambda: None, **k)


def test_the_gate_passes_on_stable_bytes_and_is_recorded_for_its_run_and_file(node):
    body = _gate(node)
    assert body["passed"] and body["figures"] == 16 and body["readings"] == 16 * 2 * 3
    assert read_run.gate_passed(node["root"], "met-described", "sha256:" + "5" * 64, CONFIG)
    assert not read_run.gate_passed(node["root"], "met-described", "sha256:" + "6" * 64, CONFIG)


def test_a_drifting_describer_fails_the_gate(node):
    n = {"i": 0}

    def text(body):
        n["i"] += 1
        return "drift" if n["i"] == 40 else "stable"
    node["text"] = text
    assert not _gate(node)["passed"]


def test_the_gate_refuses_another_load_or_file_than_the_codex(node):
    node["loads"] = [SimpleNamespace(run_id="sha256:" + "5" * 64, weights="sha256:" + "9" * 64,
                                     engine={}, driver="d")]
    with pytest.raises(CodexError, match="weights"):
        _gate(node)
    node["get"] = lambda url, timeout: SimpleNamespace(status_code=200, json=lambda: {"config": "other"})
    with pytest.raises(CodexError, match="model file"):
        _gate(node)


def _jpeg(c):
    b = io.BytesIO()
    Image.new("RGB", (80, 40), (c, 0, 0)).save(b, format="JPEG")
    return b.getvalue()


def test_the_read_needs_a_passing_gate_and_writes_each_figure_once(node, monkeypatch, tmp_path):
    figs = []
    for i in range(5):
        data = _jpeg(i * 30)
        figs.append(dsc.Figure(f"met:{i}", "e" * 32, "2026-11", hashlib.sha256(data).hexdigest(),
                               (lambda b=data: b)))
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap: iter(figs))
    corpus = tmp_path / "corpus"
    kw = dict(corpus_root=corpus, server="http://m", model="describer", vega_url="http://v",
              get=node["get"], post=node["post"], batch=2)
    with pytest.raises(CodexError, match="no passing read gate"):
        read_run.read(node["root"], "met-described", **kw)
    _gate(node)
    assert read_run.read(node["root"], "met-described", **kw) == {
        "written": 5, "carried": 0, "deferred": 0, "why": None}
    assert len(list(corpus.rglob("*.json"))) == 5
    again = read_run.read(node["root"], "met-described", **kw)
    assert (again["written"], again["carried"]) == (0, 5)
