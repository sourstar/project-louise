"""THE ONE RULE for a collection's model work (operator, 2026-12-18: "Embed
off must shut off the description of the images as well"; "Fix it at
architectural level"): `db.model_work_off`, asked by every model path."""
from __future__ import annotations

import inspect
import sqlite3
from types import SimpleNamespace

import pytest

from app.store import db


def _with_mode(monkeypatch, mode):
    monkeypatch.setattr(db, "read_only_connect", lambda c: sqlite3.connect(":memory:"))
    monkeypatch.setattr(db, "get_scope", lambda con: {"embed_mode": mode})


@pytest.mark.parametrize("mode, off", [("off", True), ("all", False), ("lazy", False), ("p2p", False)])
def test_the_embed_mode_decides(monkeypatch, mode, off):
    _with_mode(monkeypatch, mode)
    got = db.model_work_off(SimpleNamespace(name="met"))
    assert (got is not None and 'embed = "off"' in got) if off else got is None


def test_no_manifest_holds_nothing_back_and_none_is_made(tmp_path):
    """Asked in the worker and the hold tools, where `connect` MAKES a
    missing manifest: the rule reads as a poll and never makes one
    (`never_make_manifests`' defect, `worker._unborn_paused`)."""
    c = SimpleNamespace(name="met-described.next", manifest_path=tmp_path / "state" / "manifest.sqlite")
    assert db.makes_manifests()
    assert db.model_work_off(c) is None
    assert not c.manifest_path.exists() and not (tmp_path / "state").exists()


def _manifest(path, scope):
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE control(key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO control VALUES('scope', ?)", (json.dumps(scope),))
    con.commit()
    con.close()


def test_a_real_manifest_is_read_and_left_as_it_was(tmp_path):
    """No schema script, no migration, no write: a manifest with only its
    control table keeps only that table (a poll every turn and every 30 s)."""
    c = SimpleNamespace(name="met", manifest_path=tmp_path / "manifest.sqlite")
    _manifest(c.manifest_path, {"embed_mode": "off"})
    assert 'embed = "off"' in db.model_work_off(c)
    _manifest(tmp_path / "other.sqlite", {"embed_mode": "all"})
    assert db.model_work_off(SimpleNamespace(name="o", manifest_path=tmp_path / "other.sqlite")) is None
    con = sqlite3.connect(c.manifest_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert tables == {"control"}, "the rule ran DDL on the manifest"


def test_a_mode_that_cannot_be_read_fails_closed(monkeypatch):
    """Off must mean off: unread, nothing goes to a model this turn — a
    deferral, by its opening; a pass already admitted reads it as no change."""
    def locked(c):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(db, "read_only_connect", locked)
    got = db.model_work_off(SimpleNamespace(name="met"))
    assert got and db.MODE_UNREAD in got
    assert db.model_work_off(SimpleNamespace(name="met"), unread_is_off=False) is None


def test_every_model_path_asks_it():
    """The guard: the read stage (and so its gate), the image embedding and
    the text embed stage's own mode all go through the one rule; a fourth
    model path must be added here."""
    from app.surfaces import louise
    from app.node import worker_models
    assert "db.model_work_off(" in inspect.getsource(worker_models._reader_stands_down)
    # the image embedding asks it through the Images box's rule, which asks
    # the mode FIRST (operator, 2026-12-24: "Embedding mode rules any kind of
    # embedding"): the command, its stop, and the worker's figures keeper
    from app.hold import figure_embed as fe
    from app.node import worker_figures
    assert "db.model_work_off(" in inspect.getsource(fe.figures_work_off)
    src = inspect.getsource(louise.cmd_figures_embed)
    assert "figures_work_off(" in src and "_ModeStop(" in src
    assert "figures_work_off(" in inspect.getsource(louise._ModeStop)
    assert "figures_work_off(" in inspect.getsource(worker_figures._stands_down)


def test_a_mode_turned_off_during_the_image_pass_stops_it(monkeypatch):
    from app.surfaces import louise
    clock = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    state = {"off": None}
    asked = []
    monkeypatch.setattr(db, "model_work_off", lambda c, **k: asked.append(k) or state["off"])
    stop = louise._ModeStop(SimpleNamespace(name="met"))
    assert not stop.is_set()
    state["off"] = 'met: embed is off (embed = "off"): no model work'
    clock[0] += 1
    assert not stop.is_set(), "asked at most every MODE_EVERY_S"
    clock[0] += louise._ModeStop.MODE_EVERY_S
    assert stop.is_set() and stop.off and 'embed = "off"' in stop.off
    assert asked and all(k == {"unread_is_off": False} for k in asked), \
        "mid-pass, a mode that cannot be read is no change"
    s2 = louise._ModeStop(SimpleNamespace(name="met"))
    s2.set()
    assert s2.is_set() and s2.off is None, "a signal is not the mode"


def test_the_image_pass_is_refused_when_embed_is_off(monkeypatch, capsys):
    from app.surfaces import louise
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
    # a mode that cannot be read now DEFERS the pass (07 §7.7: exit 3), it is not refused
    monkeypatch.setattr(db, "model_work_off",
                        lambda c: f"met: {db.MODE_UNREAD} (OperationalError: database is locked): no model work")
    assert louise.cmd_figures_embed(a) == 3
    assert leased == []
