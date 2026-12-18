"""THE ONE RULE for a collection's model work (operator, 2026-12-18: "Embed
off must shut off the description of the images as well"; "Fix it at
architectural level"): `db.model_work_off`, asked by every model path."""
from __future__ import annotations

import inspect
import sqlite3
from types import SimpleNamespace

import pytest

from app import db


def _with_mode(monkeypatch, mode):
    monkeypatch.setattr(db, "connect", lambda c, shared=False: sqlite3.connect(":memory:"))
    monkeypatch.setattr(db, "get_scope", lambda con: {"embed_mode": mode})


@pytest.mark.parametrize("mode, off", [("off", True), ("all", False), ("lazy", False), ("p2p", False)])
def test_the_embed_mode_decides(monkeypatch, mode, off):
    _with_mode(monkeypatch, mode)
    got = db.model_work_off(SimpleNamespace(name="met"))
    assert (got is not None and 'embed = "off"' in got) if off else got is None


def test_no_manifest_holds_nothing_back(monkeypatch):
    def none(c, shared=False):
        raise db.NoManifest("x")
    monkeypatch.setattr(db, "connect", none)
    assert db.model_work_off(SimpleNamespace(name="met")) is None


def test_every_model_path_asks_it():
    """The guard: the read stage (and so its gate), the image embedding and
    the text embed stage's own mode all go through the one rule; a fourth
    model path must be added here."""
    from app import louise, worker
    assert "db.model_work_off(" in inspect.getsource(worker._reader_stands_down)
    src = inspect.getsource(louise.cmd_figures_embed)
    assert "model_work_off(" in src and "_ModeStop(" in src
    assert "model_work_off(" in inspect.getsource(louise._ModeStop)


def test_a_mode_turned_off_during_the_image_pass_stops_it(monkeypatch):
    from app import louise
    clock = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    state = {"off": None}
    monkeypatch.setattr(db, "model_work_off", lambda c: state["off"])
    stop = louise._ModeStop(SimpleNamespace(name="met"))
    assert not stop.is_set()
    state["off"] = 'met: embed is off (embed = "off"): no model work'
    clock[0] += 1
    assert not stop.is_set(), "asked at most every MODE_EVERY_S"
    clock[0] += louise._ModeStop.MODE_EVERY_S
    assert stop.is_set() and stop.off and 'embed = "off"' in stop.off
    s2 = louise._ModeStop(SimpleNamespace(name="met"))
    s2.set()
    assert s2.is_set() and s2.off is None, "a signal is not the mode"


def test_the_image_pass_is_refused_when_embed_is_off(monkeypatch, capsys):
    from app import louise
    from app.hold import collection as col, figure_embed as fe, records as rec, runs as hold_runs
    codex = SimpleNamespace(space=SimpleNamespace(figures=object()))
    monkeypatch.setattr(col, "resolve", lambda root, c, exact=True: ("met", codex))
    monkeypatch.setattr(fe, "rule_of", lambda c: None)
    monkeypatch.setattr(hold_runs, "applies", lambda c: True)
    monkeypatch.setattr(rec, "local_collection", lambda root, n, c: SimpleNamespace(name="met"))
    monkeypatch.setattr(db, "model_work_off", lambda c: 'met: embed is off (embed = "off"): no model work')
    leased = []
    monkeypatch.setattr(louise, "_take_figures_lease", lambda root, name: leased.append(name))
    a = SimpleNamespace(root="/x", collection="met", dry_run=False)
    assert louise.cmd_figures_embed(a) == 2
    assert "its images are not embedded" in capsys.readouterr().err
    assert leased == [], "refused before the lease"
