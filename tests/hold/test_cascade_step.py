"""The cascade on `step_of` (stage (d); 02 §2.7): her source's published
snapshot wakes a step-sister; her read pass, run by the worker's read stage,
settles the wake once it reads that snapshot whole."""
from __future__ import annotations

import json
from types import SimpleNamespace

from app.hold import cascade, cascade_keeper, read_run
from app.hold import collection as col


def _held():
    met = SimpleNamespace(collection_id="sha256:" + "a" * 64, plugin="met", step_of=None, annotates=None)
    her = SimpleNamespace(collection_id="sha256:" + "b" * 64, plugin="step", annotates=None,
                          step_of={"collection_id": met.collection_id, "snapshot": "2026-11", "method": {}})
    return {"met": met, "met-described": her}


def test_step_of_is_an_edge_of_the_cascades_graph(monkeypatch, tmp_path):
    monkeypatch.setattr(col, "_held", lambda root: list(_held().items()))
    cascade.reset()
    decl = cascade.declarations(tmp_path, methods={}, sources=None)
    assert decl.sources["met-described"] == {"met": "step_of"}
    order, cycles = decl.order()
    assert order.index("met") < order.index("met-described") and cycles == []
    assert decl.dependents("met") == ["met-described"]


def test_a_published_source_snapshot_wakes_her_and_a_whole_pass_settles_it(monkeypatch, tmp_path):
    held = _held()
    decl = SimpleNamespace(sources={"met-described": {"met": "step_of"}}, held=held)
    monkeypatch.setattr(col, "shard_dir_of", lambda root, name: tmp_path / name / "shard")
    monkeypatch.setattr(cascade, "listing", lambda shard: SimpleNamespace(newest="2026-12"))
    monkeypatch.setattr(cascade, "published", lambda shard, sid: True)
    (tmp_path / "met-described").mkdir()         # held: her folder is there (`cascade.write_woken`)
    said = []
    cascade_keeper._one_step(tmp_path, "met-described", decl, log=said.append)
    w = cascade.woken(tmp_path, "met-described")
    assert w["state"] == "waiting" and w["sources"] == {held["met"].collection_id: "2026-12"}
    assert "her read stage" in w["says"] and len(said) == 1
    cascade_keeper._one_step(tmp_path, "met-described", decl, log=said.append)
    assert len(said) == 1, "said once"
    p = read_run.progress_path(tmp_path, "met-described")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"source": "met", "snapshot": "2026-12", "complete": True, "at": "T"}))
    cascade_keeper._one_step(tmp_path, "met-described", decl, log=said.append)
    w = cascade.woken(tmp_path, "met-described")
    assert w["state"] == "done" and w["finished"] == "T"
    assert cascade.started(tmp_path, "met-described", held["met"].collection_id, "2026-12")


def test_an_unpublished_source_snapshot_wakes_nothing(monkeypatch, tmp_path):
    decl = SimpleNamespace(sources={"met-described": {"met": "step_of"}}, held=_held())
    monkeypatch.setattr(col, "shard_dir_of", lambda root, name: tmp_path / name / "shard")
    monkeypatch.setattr(cascade, "listing", lambda shard: SimpleNamespace(newest="2026-12"))
    monkeypatch.setattr(cascade, "published", lambda shard, sid: False)
    cascade_keeper._one_step(tmp_path, "met-described", decl, log=print)
    assert cascade.woken(tmp_path, "met-described") is None


def test_her_snapshot_is_refused_until_a_pass_read_her_source_whole(monkeypatch, tmp_path):
    import pytest
    from app.hold import snapshot as sn
    from app.hold.codex import CodexError
    her = _held()["met-described"]
    monkeypatch.setattr(col, "resolve", lambda root, ref: ("met-described", her))
    monkeypatch.setattr("app.hold.origin_run.refuse_without_run", lambda codex, where: None)
    with pytest.raises(CodexError, match="read no source snapshot"):
        sn.create(tmp_path, "met-described")
    p = read_run.progress_path(tmp_path, "met-described")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"source": "met", "snapshot": "2026-12", "complete": False, "deferred": 3}))
    with pytest.raises(CodexError, match="did not finish"):
        sn.create(tmp_path, "met-described")
