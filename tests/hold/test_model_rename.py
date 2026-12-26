"""`louise dev model-rename` (docs/notes/nemotron-served-names.md; the operator, 2026-12-26:
Nemotron's served names say 3.5.1). A served name is in no run id: what names it is the
desired-state files and three records keyed by `server|model`."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.hold import model_rename as mr

OLD, NEW = "vega-nemotron-3-embed-1b", "vega-nemotron-3.5.1-embed-1b"
FIG_OLD, FIG_NEW = OLD + "-figures", NEW + "-figures"
SERVER = "http://192.168.178.10:30286"
COLLECTION = (b'# gutenberg-nemo: vega-nemotron-3-embed-1b, its comment kept\r\n'
              b'[encoder]\r\nurl = "http://192.168.178.10:30286"\r\n'
              b'model = "vega-nemotron-3-embed-1b"\r\ncpu_model = \'vega-nemotron-3-embed-1b-cpu\'\r\n'
              b'label = "Nemotron 3.5.1 Embed 1B (f16; vega-nemotron-3-embed-1b)"\r\n')


def _node(tmp_path: Path) -> tuple[Path, Path]:
    cfg, root = tmp_path / "config", tmp_path / "data"
    (cfg / "collections").mkdir(parents=True)
    (cfg / "recipes").mkdir()
    (cfg / "collections" / "gutenberg-nemo.toml").write_bytes(COLLECTION)
    (cfg / "collections" / "bge.toml").write_bytes(b'[encoder]\nmodel = "vega-bge-m3"\n')
    (cfg / "platform.toml").write_bytes(b'[models]\nchat = "louise-chat"\n')
    (root / "state" / "gate-twin").mkdir(parents=True)
    (root / "state" / "gate-twin" / "loads.json").write_text(json.dumps(
        {f"{SERVER}|{FIG_OLD}": {"run": "sha256:r1"}, f"{SERVER}|vega-bge-m3": {"run": "sha256:r2"}}))
    (root / "state" / "model-pins.json").write_text(json.dumps(
        {"pins": {f"{SERVER}|{OLD}": {"pinned": True}},
         "failures": {"count": 1, "recent": [{"model": OLD}]}}))
    (root / "state" / "elsewhere.json").write_text(json.dumps({"last": f"{SERVER}|{OLD}"}))
    (root / "state" / "resident-budget.json").write_text(json.dumps(
        {"margin_peaks": {"1766750400": 1 << 30}, "sizes": {f"{SERVER}|{FIG_OLD}": 6 << 30},
         "rest": {f"{SERVER}|{FIG_OLD}": 5 << 30, f"{SERVER}|vega-bge-m3": 1 << 30},
         "elsewhere": [f"{SERVER}|{OLD}-cpu"], "history": [f"{SERVER}|{OLD}"]}))
    return cfg, root


def _pairs():
    return mr.pairs_of([f"{OLD}={NEW}", f"{FIG_OLD}={FIG_NEW}", f"{OLD}-cpu={NEW}-cpu"])


def test_a_dry_plan_writes_nothing_and_names_what_it_leaves(tmp_path):
    cfg, root = _node(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    plan = mr.plan(_pairs(), config_dir=cfg, louise_root=root)
    assert {e.path.name for e in plan.edits} == {"gutenberg-nemo.toml", "loads.json", "model-pins.json",
                                                 "resident-budget.json"}
    assert plan.mentions == [root / "state" / "elsewhere.json"], "named, left alone"
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_apply_renames_the_quoted_values_and_the_keys_and_nothing_else(tmp_path):
    cfg, root = _node(tmp_path)
    mr.apply(mr.plan(_pairs(), config_dir=cfg, louise_root=root))
    toml = (cfg / "collections" / "gutenberg-nemo.toml").read_bytes()
    assert toml == (COLLECTION.replace(b'"vega-nemotron-3-embed-1b"\r', b'"vega-nemotron-3.5.1-embed-1b"\r')
                    .replace(b"'vega-nemotron-3-embed-1b-cpu'", b"'vega-nemotron-3.5.1-embed-1b-cpu'")), \
        "comments, a longer string (the Codex label), line ends: byte for byte"
    loads = json.loads((root / "state" / "gate-twin" / "loads.json").read_text())
    assert loads == {f"{SERVER}|{FIG_NEW}": {"run": "sha256:r1"}, f"{SERVER}|vega-bge-m3": {"run": "sha256:r2"}}
    pins = json.loads((root / "state" / "model-pins.json").read_text())
    assert list(pins["pins"]) == [f"{SERVER}|{NEW}"]
    assert pins["failures"]["recent"] == [{"model": OLD}], "history keeps the name it was written under"
    budget = json.loads((root / "state" / "resident-budget.json").read_text())
    assert budget["sizes"] == {f"{SERVER}|{FIG_NEW}": 6 << 30}, "measured on the same weights and engine"
    assert budget["rest"] == {f"{SERVER}|{FIG_NEW}": 5 << 30, f"{SERVER}|vega-bge-m3": 1 << 30}
    assert budget["elsewhere"] == [f"{SERVER}|{NEW}-cpu"]
    assert budget["history"] == [f"{SERVER}|{OLD}"], "only the budget's set of loads is a list carried"
    assert (cfg / "collections" / "bge.toml").read_bytes() == b'[encoder]\nmodel = "vega-bge-m3"\n'
    assert mr.plan(_pairs(), config_dir=cfg, louise_root=root).edits == [], "a second run finds nothing"


def test_a_new_key_already_held_refuses_before_anything_is_written(tmp_path):
    cfg, root = _node(tmp_path)
    p = root / "state" / "gate-twin" / "loads.json"
    got = json.loads(p.read_text()) | {f"{SERVER}|{FIG_NEW}": {"run": "sha256:other"}}
    p.write_text(json.dumps(got))
    with pytest.raises(mr.RenameError, match="both"):
        mr.plan(_pairs(), config_dir=cfg, louise_root=root)


def test_a_file_changed_since_the_plan_is_refused(tmp_path):
    cfg, root = _node(tmp_path)
    plan = mr.plan(_pairs(), config_dir=cfg, louise_root=root)
    first = plan.edits[0].path
    first.write_bytes(first.read_bytes() + b"\n")
    with pytest.raises(mr.RenameError, match="changed since"):
        mr.apply(plan)


@pytest.mark.parametrize("bad", [["x"], ["a=a"], ["a=b", "a=c"], ["a=b", "b=c"], ["a b=c"]])
def test_pairs_are_two_different_served_names(bad):
    with pytest.raises(mr.RenameError):
        mr.pairs_of(bad)


def test_the_command_writes_only_under_the_worker_lock(tmp_path, monkeypatch, capsys):
    from app.engines import collections as collections_mod
    from app.hold import lock as lock_mod
    from app.store import config
    from app.surfaces import louise
    cfg, root = _node(tmp_path)
    monkeypatch.setattr(collections_mod, "_config_dir", lambda: cfg)
    monkeypatch.setattr(config, "louise_root", lambda: root)
    a = SimpleNamespace(pairs=[f"{OLD}={NEW}"], apply=False)
    assert louise.cmd_dev_model_rename(a) == 0
    assert "would write" in capsys.readouterr().out
    assert b'"vega-nemotron-3-embed-1b"' in (cfg / "collections" / "gutenberg-nemo.toml").read_bytes()
    held = lock_mod.take_worker(root / "collections", lock_mod.WORKER)
    try:
        assert louise.cmd_dev_model_rename(SimpleNamespace(pairs=a.pairs, apply=True)) == 3
        assert "stop the node first" in capsys.readouterr().err
    finally:
        held.release()
    assert louise.cmd_dev_model_rename(SimpleNamespace(pairs=a.pairs, apply=True)) == 0
    assert b'"vega-nemotron-3.5.1-embed-1b"' in (cfg / "collections" / "gutenberg-nemo.toml").read_bytes()


def test_a_served_name_is_in_no_run_id():
    """Why nothing is re-gated (the note, §2): the run is driver, engine and weights."""
    import inspect
    from app.vega import runs
    assert set(inspect.signature(runs.run_object).parameters) == {"driver", "engine", "weights"}
    src = inspect.getsource(__import__("deploy.vega.vega_wrapper", fromlist=["x"]))
    engine = src[src.index('engine = {"name": f"localai/{backend.name}"'):]
    engine = engine[:engine.index("}", engine.index('"options"')) + 1]
    assert "MODEL_NAME_ENV" not in engine and "model_name" not in engine
