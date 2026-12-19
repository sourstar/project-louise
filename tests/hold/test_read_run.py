"""The read gate and the read run on a node (app/hold/read_run.py), the node faked."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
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
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None, slices=None: iter(figs))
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
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None, slices=None: iter(figs))
    _gate(node)
    out = read_run.read(node["root"], "met-described", corpus_root=tmp_path / "c", server="http://m",
                        model="describer", vega_url="http://v", get=node["get"], post=node["post"])
    assert (out["written"], out["errors"], out["deferred"]) == (1, 1, 0)
    [err] = read_run.status(node["root"], "met-described")["figure_errors"]
    assert err["figure"] == "met:2#figure=" + "b" * 64 and err["source"] == "met:2"


def test_the_read_run_reads_each_picture_once_skipping_a_smaller_rendition(monkeypatch, tmp_path):
    from app.hold import seed
    from app.pack import records
    from app.engines.collections import PLUGIN_REGISTRY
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
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None, slices=None: iter(state["figs"]))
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
    n = step_source.native_id("met:2", figs[2].figure_sha256)
    assert not (corpus / step_source.reading_path(n)).exists()
    # ... leaving its mark: discovery yields it as a DELETION, so it leaves
    # her indexes (27 of met-described's stayed as "origin missing")
    assert (corpus / step_source.gone_path(n)).exists()
    from types import SimpleNamespace as NS
    refs = {r.native_id: r for r in step_source.StepSource().discover(NS(corpus_root=corpus))}
    assert refs[str(n)].deleted and refs[str(n)].error == step_source.GONE_ERROR
    assert sum(1 for r in refs.values() if not r.error) == 2


def test_a_deferred_pass_prunes_nothing(node, monkeypatch, tmp_path):
    data = [_jpeg(i * 40) for i in range(2)]
    figs = [dsc.Figure(f"met:{i}", "e" * 32, "2026-12", hashlib.sha256(b).hexdigest(), (lambda b=b: b))
            for i, b in enumerate(data)]
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None, slices=None: iter(figs))
    corpus = tmp_path / "c"
    _gate(node)
    read_run.read(node["root"], "met-described", corpus_root=corpus, server="http://m", model="describer",
                  vega_url="http://v", get=node["get"], post=node["post"], snapshot="2026-12")
    node["loads"] = [_load(node["codex"])] + [_load(node["codex"], run_id="sha256:" + "7" * 64)] * 9
    out = read_run.read(node["root"], "met-described", corpus_root=corpus, server="http://m",
                        model="describer", vega_url="http://v", get=node["get"], post=node["post"],
                        snapshot="2026-12")
    assert out["removed"] == 0


def _met_rec(uid, gallery, department, n=3):
    urls = [f"https://images.metmuseum.org/CRDImages/x/original/{uid}-{i}.jpg" for i in range(n)]
    return {"uid": uid, "content_hash": "e" * 32,
            "extra": {"primaryImage": urls[0], "additionalImages": urls[1:],
                      "primaryImageSmall": f"https://images.metmuseum.org/CRDImages/x/web-large/{uid}.jpg",
                      "GalleryNumber": gallery, "department": department},
            "figures": [{"hash": "sha256:" + f"{uid[-1]}{i}".ljust(64, "0"), "seq": i, "carried": True}
                        for i in range(n + 1)]}


def test_her_slices_are_view_department_and_photo_and_the_read_takes_only_those_held(monkeypatch, tmp_path):
    """The operator, 2026-11-30: met-described grows by objects on view or
    not (by department), one photo each or all of them."""
    from app.hold import seed
    from app.pack import records
    shard = SimpleNamespace(slice="all", n=1, path="shards/all/00001.jsonl.zst")
    monkeypatch.setattr(seed, "latest_snapshot", lambda root, name, snap: SimpleNamespace(shards=[shard]))
    monkeypatch.setattr(read_run.col, "shard_dir_of", lambda root, name: tmp_path)
    monkeypatch.setattr(read_run.col, "read", lambda root, name: SimpleNamespace(plugin="met"))
    recs = [_met_rec("met:1", "822", "European Paintings"),
            _met_rec("met:2", "", "Arts of Africa, Oceania, and the Americas"),
            _met_rec("met:3", "", "")]
    monkeypatch.setattr(records, "iter_records", lambda path: iter(recs))

    def got(slices):
        return [(f.source_uid, f.slice) for f in read_run.source_figures(tmp_path, "met", "s", slices=slices)]
    every = got(None)
    assert len(every) == 9, "three photos each, the small rendition never read"
    assert every[:3] == [("met:1", "view=on/photo=first"), ("met:1", "view=on/photo=more"),
                         ("met:1", "view=on/photo=more")]
    assert ("met:2", "view=off/department=Arts_of_Africa_Oceania_and_the_Americas/photo=first") in every
    assert ("met:3", "view=off/department=unknown/photo=first") in every
    assert got(("view=on/photo=first",)) == [("met:1", "view=on/photo=first")]
    assert len(got(("view=on",))) == 3, "all photos is the slice above the first"
    assert got(("view=off/department=unknown/photo=first",)) == [("met:3", "view=off/department=unknown/photo=first")]
    assert got(()) == []


def test_the_gate_opens_only_for_a_pass_over_the_slices_held_now(node, monkeypatch):
    root = node["root"]
    p = read_run.progress_path(root, "met-described")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"source": "met", "snapshot": "s", "complete": True,
                             "slices": ["view=on/photo=first"]}))
    monkeypatch.setattr(read_run, "held_slices", lambda name: ("view=on/photo=first",))
    assert read_run.ready_to_snapshot(root, "met-described")[0]
    monkeypatch.setattr(read_run, "held_slices", lambda name: ("view=on",))
    ok, why = read_run.ready_to_snapshot(root, "met-described")
    assert not ok and "reads what was added" in why


def test_her_slices_are_counted_in_processes_and_offered_on_view_first_then_by_department(monkeypatch, tmp_path):
    """Counted part by part through `parallel.each_part_unordered`, a
    module-level task that resolves the plugin itself (Architecture's B3):
    one process here, so the fakes below reach it."""
    from app.engines import parallel
    from app.hold import seed
    from app.pack import records
    parts = [SimpleNamespace(slice="all", n=i, path=f"shards/all/{i:05d}.jsonl.zst") for i in (1, 2)]
    by_part = {"shards/all/00001.jsonl.zst": [_met_rec("met:1", "822", "European Paintings"),
                                               _met_rec("met:2", "", "Egyptian Art")],
               "shards/all/00002.jsonl.zst": [_met_rec("met:3", "", "Egyptian Art", n=1),
                                               _met_rec("met:4", "", "Musical Instruments", n=2)]}
    monkeypatch.setattr(seed, "latest_snapshot", lambda root, name, snap: SimpleNamespace(shards=parts))
    monkeypatch.setattr(seed, "snapshot_ids", lambda root, name: ["2026-12"])
    monkeypatch.setattr(read_run.col, "shard_dir_of", lambda root, name: tmp_path)
    monkeypatch.setattr(read_run.col, "name_of", lambda root, cid: "met")
    monkeypatch.setattr(read_run.col, "read", lambda root, name: SimpleNamespace(
        plugin="met" if name == "met" else "step", step_of={"collection_id": "x", "snapshot": "2026-11"}))
    monkeypatch.setattr(records, "iter_records", lambda path: iter(by_part[str(path).split(str(tmp_path) + "/")[1]]))
    monkeypatch.setattr(parallel, "processes", lambda: 1)
    used = []
    real = parallel.each_part_unordered
    monkeypatch.setattr(parallel, "each_part_unordered",
                        lambda fn, tasks, **k: (used.append((fn, len(tasks))), real(fn, tasks, **k))[1])
    got = read_run.count_slices(tmp_path, "met-described")
    assert used == [(read_run._count_part, 2)]
    assert got["snapshot"] == "2026-12" and read_run.counted_slices(tmp_path, "met-described") == got
    eg = got["slices"]["view=off/department=Egyptian_Art/photo=first"]
    assert (eg["figures"], eg["records"], eg["label"]) == (2, 2, "Egyptian Art")
    # an on-view slice spans departments: no department names it
    assert {got["slices"][k]["label"] for k in got["slices"] if k.startswith("view=on")} == {None}
    opts = read_run.grow_options(got)
    assert [o["label"] for o in opts] == [
        "On view — 1 photo each", "On view — all photos",
        "Not on view: Egyptian Art — 1 photo each", "Not on view: Egyptian Art — all photos",
        "Not on view: Musical Instruments — 1 photo each", "Not on view: Musical Instruments — all photos"]
    assert (opts[0]["name"], opts[0]["figures"], opts[1]["name"], opts[1]["figures"]) == (
        "view=on/photo=first", 1, "view=on", 3)
    assert opts[3]["figures"] == 4 and opts[3]["records"] == 2
    assert [o["name"] for o in read_run.grow_options(None)] == ["view=on/photo=first", "view=on"]
    # the card's totals (RAGE's read progress): every slice, or those held
    assert got["version"] == read_run.COUNT_VERSION and read_run.count_is_current(got, "2026-12")
    assert not read_run.count_is_current({**got, "version": 1}, "2026-12"), "an older count is made again"
    figs = sum(v["figures"] for v in got["slices"].values())
    assert read_run.held_totals(got, "all") == (figs, 4), "each object once, with its pictures"
    assert read_run.held_totals(got, ["view=on"]) == (3, 1)


def test_a_source_naming_no_slices_counts_each_object_once(monkeypatch, tmp_path):
    """The Louvre names no slices: version 1 counted 0 objects (only a
    "/photo=first" slice counted one)."""
    from app.hold import seed
    from app.pack import records
    from app.engines import parallel
    from app.engines.collections import PLUGIN_REGISTRY
    parts = [SimpleNamespace(slice="all", n=1, path="shards/all/00001.jsonl.zst")]
    recs = [_met_rec("lv:1", "822", "x", n=2), _met_rec("lv:2", "", "y", n=1)]
    monkeypatch.setattr(seed, "latest_snapshot", lambda root, name, snap: SimpleNamespace(shards=parts))
    monkeypatch.setattr(seed, "snapshot_ids", lambda root, name: ["s1"])
    monkeypatch.setattr(read_run.col, "shard_dir_of", lambda root, name: tmp_path)
    monkeypatch.setattr(read_run.col, "name_of", lambda root, cid: "louvre")
    monkeypatch.setattr(read_run.col, "read", lambda root, name: SimpleNamespace(
        plugin="nothing-registered", step_of={"collection_id": "x", "snapshot": "s0"}))
    assert "nothing-registered" not in PLUGIN_REGISTRY
    monkeypatch.setattr(records, "iter_records", lambda path: iter(recs))
    monkeypatch.setattr(parallel, "processes", lambda: 1)
    got = read_run.count_slices(tmp_path, "louvre-described")
    figs, objs = read_run.held_totals(got, "all")
    assert objs == 2 and figs >= 2


def test_her_slices_come_from_her_own_file_and_its_fault_raises(monkeypatch):
    """Architecture's B1: `collections.by_name` is the resolution; her own
    file's fault, or a load that fails, raises — never a guess."""
    from app.engines import collections as collections_mod
    monkeypatch.setattr(collections_mod, "by_name", lambda name: SimpleNamespace(slices=["view=on"]))
    assert read_run.held_slices("met-described") == ("view=on",)
    monkeypatch.setattr(collections_mod, "by_name", lambda name: SimpleNamespace(slices="all"))
    assert read_run.held_slices("met-described") is None
    monkeypatch.setattr(collections_mod, "by_name", lambda name: None)
    assert read_run.held_slices("met-described") is None, "no file names her: a hand-read corpus"

    def broken(name):
        raise ValueError("met-described.toml: bad TOML")
    monkeypatch.setattr(collections_mod, "by_name", broken)
    with pytest.raises(read_run.SlicesUnreadable, match="could not be read"):
        read_run.held_slices("met-described")


def test_an_unreadable_collection_file_refuses_the_hand_read_and_prunes_nothing(node, monkeypatch, tmp_path):
    data = [_jpeg(i * 40) for i in range(2)]
    figs = [dsc.Figure(f"met:{i}", "e" * 32, "2026-12", hashlib.sha256(b).hexdigest(), (lambda b=b: b))
            for i, b in enumerate(data)]
    monkeypatch.setattr(read_run, "source_figures", lambda root, src, snap, fields=None, slices=None: iter(figs))
    monkeypatch.setattr(read_run, "held_slices", lambda name: None)
    corpus = tmp_path / "c"
    kw = dict(corpus_root=corpus, server="http://m", model="describer", vega_url="http://v",
              get=node["get"], post=node["post"])
    _gate(node)
    read_run.read(node["root"], "met-described", **kw)
    held = sorted(corpus.rglob("*.json"))
    assert len(held) == 2

    def broken(name):
        raise read_run.SlicesUnreadable("met-described's collection file could not be read: bad TOML")
    monkeypatch.setattr(read_run, "held_slices", broken)
    with pytest.raises(read_run.SlicesUnreadable):
        read_run.read(node["root"], "met-described", **kw)
    assert sorted(corpus.rglob("*.json")) == held


def test_only_reads_the_listed_records_writes_no_progress_and_the_whole_pass_carries_them(
        node, monkeypatch, tmp_path):
    data = [_jpeg(i * 40) for i in range(4)]
    figs = [dsc.Figure(f"met:{i}", "e" * 32, "2026-12", hashlib.sha256(b).hexdigest(), (lambda b=b: b))
            for i, b in enumerate(data)]
    asked = []

    def source_figures(root, src, snap, fields=None, slices=None, only=None):
        asked.append((only, slices))
        return iter([f for f in figs if only is None or f.source_uid in only])
    monkeypatch.setattr(read_run, "source_figures", source_figures)
    corpus = tmp_path / "c"
    kw = dict(corpus_root=corpus, server="http://m", model="describer", vega_url="http://v",
              get=node["get"], post=node["post"], snapshot="2026-12")
    _gate(node)
    # a new step-sister holds no slice: the list is read all the same
    out = read_run.read(node["root"], "met-described", only=frozenset({"met:1", "met:3", "met:9"}),
                        slices=(), **kw)
    assert (out["written"], out["removed"]) == (2, 0)
    # a listed record the snapshot does not hold is named, never passed over in silence
    assert (out["listed"], out["unread"]) == (3, ["met:9"])
    assert read_run.progress(node["root"], "met-described") is None, "a listed pass is not a pass"
    assert not read_run.ready_to_snapshot(node["root"], "met-described")[0]
    out = read_run.read(node["root"], "met-described", slices=None, **kw)
    assert (out["written"], out["carried"]) == (2, 2)
    assert asked[0] == (frozenset({"met:1", "met:3", "met:9"}), None)


def test_the_only_walk_yields_the_listed_records_and_stops_once_each_is_met(monkeypatch, tmp_path):
    from app.hold import seed
    from app.pack import records
    shards = [SimpleNamespace(slice="all", n=i, path=f"shards/all/{i:05}.jsonl.zst") for i in (1, 2, 3)]
    monkeypatch.setattr(seed, "latest_snapshot", lambda root, name, snap: SimpleNamespace(shards=shards))
    monkeypatch.setattr(read_run.col, "shard_dir_of", lambda root, name: tmp_path)
    monkeypatch.setattr(read_run.col, "read", lambda root, name: SimpleNamespace(plugin="met"))

    def rec(uid, h):
        return {"uid": uid, "content_hash": "e" * 32, "extra": {},
                "figures": [{"hash": f"sha256:{h * 64}", "seq": 0, "carried": True}]}
    parts = {"00001": [rec("met:1", "1"), rec("met:2", "2")], "00002": [rec("met:3", "3")],
             "00003": [rec("met:4", "4")]}
    opened = []

    def iter_records(path):
        key = path.name.split(".")[0]
        opened.append(key)
        return iter(parts[key])
    monkeypatch.setattr(records, "iter_records", iter_records)
    got = [f.source_uid for f in read_run.source_figures(tmp_path, "met", "2026-12",
                                                         only=frozenset({"met:2", "met:3"}))]
    assert got == ["met:2", "met:3"]
    assert opened == ["00001", "00002"], "the part after the last listed record is never read"


def test_the_only_list_takes_uids_or_bare_ids_and_refuses_an_empty_one():
    assert read_run.only_uids("436535\nmet:12  # a comment\n\n# none\n", "met") == frozenset(
        {"met:436535", "met:12"})
    with pytest.raises(CodexError, match="names no record"):
        read_run.only_uids("# nothing\n\n", "met")
