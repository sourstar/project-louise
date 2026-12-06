"""The read gate and the read run on a node (app/hold/read_run.py), the node faked."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json as json_mod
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


class SSE:
    """A streamed chat answer as LocalAI sends it: `data:` lines, `[DONE]` last."""

    def __init__(self, text: str, *, finish: str = "stop", status: int = 200, pieces: int = 3,
                 before=None):
        self.status_code = status
        self.text = "" if status == 200 else text
        self.closed = False
        step = max(1, len(text) // pieces)
        chunks = [text[i:i + step] for i in range(0, len(text), step)] or [""]
        self._lines = [f"data: {json_mod.dumps({'choices': [{'delta': {'content': c}}]})}" for c in chunks]
        self._lines += [f"data: {json_mod.dumps({'choices': [{'delta': {}, 'finish_reason': finish}]})}",
                        "", "data: [DONE]"]
        self._before = before

    def read(self) -> bytes:
        return self.text.encode()

    def json(self):
        return json_mod.loads(self.text)

    def close(self) -> None:
        self.closed = True

    def iter_lines(self):
        for i, line in enumerate(self._lines):
            if self._before is not None:
                self._before(i, self)
            if self.closed:
                raise RuntimeError("the stream was closed")
            yield line


def sse_stream(text_of, *, sent=None, **kw):
    """`Describer.stream` over `text_of(body)`."""
    @contextlib.contextmanager
    def stream(url, body, timeout):
        assert body["stream"] is True
        if sent is not None:
            sent.append(body)
        yield SSE(text_of(body), **kw)
    return stream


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
    state.update(get=served, post=post, root=tmp_path,
                 stream=sse_stream(lambda body: state["text"](body)))
    return state


def _gate(node, **k):
    return read_run.gate(node["root"], "met-described", server="http://m", model="describer",
                         vega_url="http://v", get=node["get"], post=node["post"],
                         reload=lambda: None, stream=node["stream"], **k)


def test_the_gate_passes_on_stable_bytes_and_is_recorded_for_its_run_and_file(node):
    body = _gate(node)
    # streamed, as the stage reads, and one unstreamed reading held to the same bytes
    assert body["passed"] and body["figures"] == 16 and body["readings"] == 16 * 2 * 3 + 1
    assert body["stream"] is True
    assert read_run.gate_passed(node["root"], "met-described", "sha256:" + "5" * 64, CONFIG, stream=True)
    assert not read_run.gate_passed(node["root"], "met-described", "sha256:" + "6" * 64, CONFIG)


def test_a_gate_measured_unstreamed_does_not_open_the_stage(node):
    _gate(node)
    p = read_run._gate_path(node["root"], "met-described")
    g = json_mod.loads(p.read_text())
    g.pop("stream")
    p.write_text(json_mod.dumps(g))
    assert read_run.gate_passed(node["root"], "met-described", "sha256:" + "5" * 64, CONFIG)
    assert not read_run.gate_passed(node["root"], "met-described", "sha256:" + "5" * 64, CONFIG,
                                    stream=True)


def test_a_stream_whose_bytes_differ_from_the_unstreamed_answer_fails_the_gate(node):
    node["stream"] = sse_stream(lambda body: "streamed words")
    node["text"] = lambda body: "other words"
    body = _gate(node)
    assert not body["passed"]
    assert [m["how"] for m in body["mismatches"]] == ["once unstreamed"]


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
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None: iter(figs))
    corpus = tmp_path / "corpus"
    kw = dict(corpus_root=corpus, server="http://m", model="describer", vega_url="http://v",
              get=node["get"], post=node["post"], batch=2)
    with pytest.raises(CodexError, match="no passing read gate"):
        read_run.read(node["root"], "met-described", **kw)
    _gate(node)
    assert read_run.read(node["root"], "met-described", **kw) == {
        "written": 5, "carried": 0, "deferred": 0, "waiting": 0, "errors": 0, "removed": 0, "why": None}
    shown = read_run.status(node["root"], "met-described")
    assert shown["read_gate"]["passed"] and shown["figure_errors"] == []
    assert len(list(corpus.rglob("*.json"))) == 5
    again = read_run.read(node["root"], "met-described", **kw)
    assert (again["written"], again["carried"]) == (0, 5)


def test_a_corrupt_figure_is_named_by_show_and_the_rest_are_read(node, monkeypatch, tmp_path):
    good = _jpeg(10)
    figs = [dsc.Figure("met:1", "e" * 32, "2026-11", hashlib.sha256(good).hexdigest(), lambda: good),
            dsc.Figure("met:2", "e" * 32, "2026-11", "b" * 64, lambda: b"corrupt")]
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None: iter(figs))
    _gate(node)
    out = read_run.read(node["root"], "met-described", corpus_root=tmp_path / "c", server="http://m",
                        model="describer", vega_url="http://v", get=node["get"], post=node["post"])
    assert (out["written"], out["errors"], out["deferred"]) == (1, 1, 0)
    [err] = read_run.status(node["root"], "met-described")["figure_errors"]
    assert err["figure"] == "met:2#figure=" + "b" * 64 and err["source"] == "met:2"


def test_the_read_run_reads_each_picture_once_skipping_a_smaller_rendition(monkeypatch, tmp_path):
    from app.hold import seed
    from app.pack import records
    from app.collections import PLUGIN_REGISTRY
    shard = SimpleNamespace(slice="all", n=1, path="shards/all/00001.jsonl.zst")
    monkeypatch.setattr(seed, "latest_snapshot", lambda root, name, snap: SimpleNamespace(shards=[shard]))
    monkeypatch.setattr(read_run.col, "shard_dir_of", lambda root, name: tmp_path)
    monkeypatch.setattr(read_run.col, "read", lambda root, name: SimpleNamespace(plugin="met"))
    full, extra, small = "1" * 64, "2" * 64, "3" * 64
    rec = {"uid": "met:9", "content_hash": "e" * 32,
           "extra": {"primaryImage": "https://images.metmuseum.org/CRDImages/x/original/a.jpg",
                     "additionalImages": ["https://images.metmuseum.org/CRDImages/x/original/b.jpg"],
                     "primaryImageSmall": "https://images.metmuseum.org/CRDImages/x/web-large/a.jpg"},
           "figures": [{"hash": f"sha256:{h}", "seq": i, "carried": True}
                       for i, h in enumerate((full, extra, small))]}
    monkeypatch.setattr(records, "iter_records", lambda path: iter([rec]))
    assert "met" in PLUGIN_REGISTRY
    got = [f.figure_sha256 for f in read_run.source_figures(tmp_path, "met", "2026-11")]
    assert got == [full, extra], "the small rendition of the primary image is not read again"


def test_a_whole_pass_prunes_what_the_source_dropped_and_opens_the_gate(node, monkeypatch, tmp_path):
    from app.plugins.step import source as step_source
    data = [_jpeg(i * 40) for i in range(3)]
    figs = [dsc.Figure(f"met:{i}", "e" * 32, "2026-12", hashlib.sha256(b).hexdigest(), (lambda b=b: b))
            for i, b in enumerate(data)]
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None: iter(state["figs"]))
    state = {"figs": figs}
    corpus = tmp_path / "c"
    kw = dict(corpus_root=corpus, server="http://m", model="describer", vega_url="http://v",
              get=node["get"], post=node["post"], snapshot="2026-12")
    _gate(node)
    ok, says = read_run.ready_to_snapshot(node["root"], "met-described")
    assert not ok and "read no source snapshot" in says
    read_run.read(node["root"], "met-described", limit=2, **kw)
    ok, says = read_run.ready_to_snapshot(node["root"], "met-described")
    assert not ok, "a pass cut short is never a whole reading"
    read_run.read(node["root"], "met-described", **kw)
    assert read_run.ready_to_snapshot(node["root"], "met-described")[0]
    # the source drops met:2: her next whole pass removes its reading
    state["figs"] = figs[:2]
    out = read_run.read(node["root"], "met-described", **kw)
    assert out["removed"] == 1 and out["carried"] == 2
    gone = step_source.reading_path(step_source.native_id("met:2", figs[2].figure_sha256))
    assert not (corpus / gone).exists()


def test_a_deferred_pass_prunes_nothing(node, monkeypatch, tmp_path):
    data = [_jpeg(i * 40) for i in range(2)]
    figs = [dsc.Figure(f"met:{i}", "e" * 32, "2026-12", hashlib.sha256(b).hexdigest(), (lambda b=b: b))
            for i, b in enumerate(data)]
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None: iter(figs))
    corpus = tmp_path / "c"
    _gate(node)
    read_run.read(node["root"], "met-described", corpus_root=corpus, server="http://m", model="describer",
                  vega_url="http://v", get=node["get"], post=node["post"], snapshot="2026-12")
    node["loads"] = [_load(node["codex"])] + [_load(node["codex"], run_id="sha256:" + "7" * 64)] * 9
    out = read_run.read(node["root"], "met-described", corpus_root=corpus, server="http://m",
                        model="describer", vega_url="http://v", get=node["get"], post=node["post"],
                        snapshot="2026-12")
    assert out["removed"] == 0
