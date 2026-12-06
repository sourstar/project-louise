"""The read run on a node (app/hold/read_run.py), the node faked: each
description written under the author in force, its two tags taken from the
load (VeGa's `/vega/loads`) and the model file's label (the operator,
2026-12-06, docs/notes/step-sister-authors-amendment.md). The read gate is
gone, and with it the tests of it."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json as json_mod
from types import SimpleNamespace

import pytest
from PIL import Image

from app.hold import codex as cx
from app.hold import describer as dsc
from app.hold import model_pass, read_run, step_create
from app.plugins.step import source as step_source
from tests.hold.test_codex_step import _step

LABEL = "Qwen4-35B-A3B-Q4_K_M"
WEIGHTS = "sha256:" + "4" * 64


def _yaml(label: str = LABEL) -> str:
    return (f"name: describer\nmmproj: p.gguf\nparameters:\n"
            f"  model: llama-cpp/models/x/{label}.gguf\n")


def _load(run_id="sha256:" + "5" * 64, weights=WEIGHTS):
    return SimpleNamespace(run_id=run_id, weights=weights, engine={}, driver="d")


def _tags(label: str = LABEL, weights: str = WEIGHTS) -> dict:
    return step_source.model_method(label, weights, step_create.defaults()["prompt"])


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
    state = {"codex": cx.from_dict(_step()), "loads": [], "default": _load(), "yaml": _yaml(),
             "text": lambda body: "A described figure."}
    monkeypatch.setattr(read_run.col, "read", lambda root, name: state["codex"])
    monkeypatch.setattr(read_run.col, "name_of", lambda root, cid: "met")

    def load_in_force(server, model, vega_url, *, get=None, post=None, warm_up=True):
        return state["loads"].pop(0) if state["loads"] else state["default"]
    monkeypatch.setattr(read_run.step_create, "load_in_force", load_in_force)

    def served(url, timeout=None, params=None):
        assert url == "http://m/api/models/edit/describer"
        return SimpleNamespace(status_code=200, json=lambda: {"config": state["yaml"]})

    def post(url, json, timeout):
        return SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {
            "content": state["text"](json)}}]})
    state.update(get=served, post=post, root=tmp_path,
                 stream=sse_stream(lambda body: state["text"](body)))
    model_pass.forget_model_files()
    yield state
    model_pass.forget_model_files()


def _jpeg(c):
    b = io.BytesIO()
    Image.new("RGB", (80, 40), (c, 0, 0)).save(b, format="JPEG")
    return b.getvalue()


def _figs(n, snapshot="2026-11", shade=30):
    out = []
    for i in range(n):
        data = _jpeg(i * shade)
        out.append(dsc.Figure(f"met:{i}", "e" * 32, snapshot, hashlib.sha256(data).hexdigest(),
                              (lambda b=data: b)))
    return out


def _readings(corpus):
    return [json_mod.loads(f.read_text()) for f in sorted(corpus.rglob("*.json"))]


def test_the_read_writes_each_figure_once_under_the_author_in_force(node, monkeypatch, tmp_path):
    figs = _figs(5)
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap: iter(figs))
    corpus = tmp_path / "corpus"
    kw = dict(corpus_root=corpus, server="http://m", model="describer", vega_url="http://v",
              get=node["get"], post=node["post"], batch=2)
    # no read gate first (2026-12-06): her gate is her embedder's
    assert read_run.read(node["root"], "met-described", **kw) == {
        "written": 5, "carried": 0, "deferred": 0, "waiting": 0, "errors": 0, "removed": 0, "why": None}
    shown = read_run.status(node["root"], "met-described")
    assert shown == {"figure_errors": []}, "no read gate to show"
    assert len(list(corpus.rglob("*.json"))) == 5
    for f, r in zip(figs, _readings(corpus)):
        assert r["method"] == _tags() and "consistency" not in r
    for f in figs:
        assert (corpus / step_source.reading_path(step_source.native_id(f.source_uid, f.figure_sha256,
                                                                        _tags()))).is_file()
    assert read_run.progress(node["root"], "met-described")["method"] == _tags()
    again = read_run.read(node["root"], "met-described", **kw)
    assert (again["written"], again["carried"]) == (0, 5)


def test_extra_method_is_taken_from_the_load_and_the_model_file(node, monkeypatch, tmp_path):
    """The two tags of a model-made description: the load in force's weights
    digest (`/vega/loads`), the model file's label, the prompt's sha256. Another
    load, another file or another prompt is ANOTHER AUTHOR: its descriptions
    are written beside the last one's, which stay."""
    figs = _figs(2)
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap: iter(figs))
    corpus = tmp_path / "corpus"
    kw = {"corpus_root": corpus, "server": "http://m", "model": "describer", "vega_url": "http://v",
          "get": node["get"], "post": node["post"]}
    read_run.read(node["root"], "met-described", **kw)
    other = "sha256:" + "9" * 64
    node["default"] = _load(run_id="sha256:" + "6" * 64, weights=other)
    assert read_run.read(node["root"], "met-described", **kw)["written"] == 2
    node["yaml"] = _yaml("Qwen3.5-9B-Q8_0")
    model_pass.forget_model_files()
    assert read_run.read(node["root"], "met-described", **kw)["written"] == 2
    settings = dict(step_create.defaults(), prompt="Say what you see.")
    assert read_run.read(node["root"], "met-described", settings=settings, **kw)["written"] == 2
    got = {json_mod.dumps(r["method"], sort_keys=True) for r in _readings(corpus)}
    want = [_tags(), _tags(weights=other), _tags("Qwen3.5-9B-Q8_0", other),
            step_source.model_method("Qwen3.5-9B-Q8_0", other, "Say what you see.")]
    assert got == {json_mod.dumps(m, sort_keys=True) for m in want}
    assert len(_readings(corpus)) == 8, "one description per figure per author"


def test_a_load_whose_weights_are_not_the_authors_defers_the_batch(node, monkeypatch, tmp_path):
    figs = _figs(2)
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap: iter(figs))
    # the pass's author is read from the first load; the batch's own check
    # finds another describer loaded meanwhile: nothing is written under the
    # first's tags
    node["loads"] = [_load(), _load(run_id="sha256:" + "6" * 64, weights="sha256:" + "9" * 64)]
    out = read_run.read(node["root"], "met-described", corpus_root=tmp_path / "c", server="http://m",
                        model="describer", vega_url="http://v", get=node["get"], post=node["post"])
    assert (out["written"], out["deferred"]) == (0, 2) and "weights" in out["why"]
    assert not list((tmp_path / "c").rglob("*.json"))


def test_a_corrupt_figure_is_named_by_show_and_the_rest_are_read(node, monkeypatch, tmp_path):
    good = _jpeg(10)
    figs = [dsc.Figure("met:1", "e" * 32, "2026-11", hashlib.sha256(good).hexdigest(), lambda: good),
            dsc.Figure("met:2", "e" * 32, "2026-11", "b" * 64, lambda: b"corrupt")]
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap: iter(figs))
    out = read_run.read(node["root"], "met-described", corpus_root=tmp_path / "c", server="http://m",
                        model="describer", vega_url="http://v", get=node["get"], post=node["post"])
    assert (out["written"], out["errors"], out["deferred"]) == (1, 1, 0)
    [err] = read_run.status(node["root"], "met-described")["figure_errors"]
    assert err["figure"] == "met:2#figure=" + "b" * 64 and err["source"] == "met:2"


def test_the_read_run_reads_each_picture_once_skipping_a_smaller_rendition(monkeypatch, tmp_path):
    from app.collections import PLUGIN_REGISTRY
    from app.hold import seed
    from app.pack import records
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
    data = [_jpeg(i * 40) for i in range(3)]
    figs = [dsc.Figure(f"met:{i}", "e" * 32, "2026-12", hashlib.sha256(b).hexdigest(), (lambda b=b: b))
            for i, b in enumerate(data)]
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap: iter(state["figs"]))
    state = {"figs": figs}
    corpus = tmp_path / "c"
    kw = dict(corpus_root=corpus, server="http://m", model="describer", vega_url="http://v",
              get=node["get"], post=node["post"], snapshot="2026-12")
    ok, says = read_run.ready_to_snapshot(node["root"], "met-described")
    assert not ok and "read no source snapshot" in says
    read_run.read(node["root"], "met-described", limit=2, **kw)
    ok, says = read_run.ready_to_snapshot(node["root"], "met-described")
    assert not ok, "a pass cut short is never a whole reading"
    read_run.read(node["root"], "met-described", **kw)
    assert read_run.ready_to_snapshot(node["root"], "met-described")[0]
    # a person's description of met:2 and of met:0, beside the model's
    person = step_source.human_method("Anna")
    for f in (figs[0], figs[2]):
        n = step_source.native_id(f.source_uid, f.figure_sha256, person)
        dsc._write(corpus / step_source.reading_path(n), json_mod.dumps(
            {"source": {"uid": f.source_uid, "content_hash": f.content_hash, "snapshot": "x"},
             "figure_sha256": f.figure_sha256, "figure_origin_hash": "1" * 32, "method": person,
             "text": "A red field.", "unread": None}).encode())
    # the source drops met:2: her next whole pass removes its readings, BY
    # EVERY AUTHOR; met:0 keeps both of its own
    state["figs"] = figs[:2]
    out = read_run.read(node["root"], "met-described", **kw)
    assert out["removed"] == 2 and out["carried"] == 2
    for m in (_tags(), person):
        gone = step_source.reading_path(step_source.native_id("met:2", figs[2].figure_sha256, m))
        assert not (corpus / gone).exists()
        kept = step_source.reading_path(step_source.native_id("met:0", figs[0].figure_sha256, m))
        assert (corpus / kept).is_file()


def test_a_deferred_pass_prunes_nothing(node, monkeypatch, tmp_path):
    data = [_jpeg(i * 40) for i in range(2)]
    figs = [dsc.Figure(f"met:{i}", "e" * 32, "2026-12", hashlib.sha256(b).hexdigest(), (lambda b=b: b))
            for i, b in enumerate(data)]
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap: iter(figs))
    corpus = tmp_path / "c"
    read_run.read(node["root"], "met-described", corpus_root=corpus, server="http://m", model="describer",
                  vega_url="http://v", get=node["get"], post=node["post"], snapshot="2026-12")
    dropped = figs[1]
    figs[1] = _figs(3, snapshot="2026-12", shade=70)[2]       # met:1 dropped, met:2 added
    # the author read, the batch begun on run 5, the describer reloaded (run 7) before it ended
    node["loads"] = [_load(), _load(), _load(run_id="sha256:" + "7" * 64)]
    out = read_run.read(node["root"], "met-described", corpus_root=corpus, server="http://m",
                        model="describer", vega_url="http://v", get=node["get"], post=node["post"],
                        snapshot="2026-12")
    assert out["removed"] == 0 and out["deferred"] == 1 and "reloaded" in out["why"]
    kept = step_source.reading_path(step_source.native_id("met:1", dropped.figure_sha256, _tags()))
    assert (corpus / kept).is_file(), "a pass cut short never prunes"
