"""The worker's half of the read stage (app/worker.py `_sync_model_pass`,
`_reader_stands_down`, `_say_read`; docs/notes/step-read-stage.md): a
step-sister the node runs is offered to the model pass, one that leaves is
taken out, and what holds her reading is said once."""
from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar

import pytest

from app import licensing, node_state, worker
from app.hold import codex as cx
from app.hold import model_pass, read_stage


class FakePass:
    made: ClassVar[list[FakePass]] = []

    def __init__(self, *, question, stop, say, **kw):
        self.question, self.stop, self.say = question, stop, say
        self.offered: list[list] = []
        self.ran = 0
        FakePass.made.append(self)

    def offer(self, producers):
        self.offered.append(list(producers))

    def run(self, *, sleep=None):
        self.ran += 1


@pytest.fixture
def wired(monkeypatch, tmp_path):
    FakePass.made.clear()
    monkeypatch.setattr(worker, "_model_pass", None)
    monkeypatch.setattr(worker, "_model_pass_thread", None)
    monkeypatch.setattr(worker, "_readers", {})
    monkeypatch.setattr(worker, "_read_said", {})
    monkeypatch.setattr(worker, "_read_logs", {})
    monkeypatch.setattr(model_pass, "Pass", FakePass)
    monkeypatch.setattr(worker.config, "image_to_text_model", lambda: "describer")
    monkeypatch.setattr(worker, "_identity", lambda c: (c.name, str(c.corpus_dir)))
    lines: list[tuple[str, str, str]] = []
    monkeypatch.setattr(worker, "_read_log",
                        lambda c: (lambda level, msg: lines.append((c.name, level, msg))))
    return lines


def _c(name, plugin, tmp_path):
    return SimpleNamespace(name=name, plugin=plugin, corpus_dir=tmp_path / name)


def test_a_step_sister_is_offered_kept_and_taken_out(wired, tmp_path):
    met = _c("met-described", cx.STEP_PLUGIN, tmp_path)
    other = _c("gutenberg", "gutenberg", tmp_path)
    worker._sync_model_pass([other])
    assert FakePass.made == [], "no step-sister, no pass"
    worker._sync_model_pass([met, other])
    [p] = FakePass.made
    [[prod]] = p.offered
    assert isinstance(prod, read_stage.ReadProducer) and prod.name == "met-described"
    assert prod.model == "describer" and prod.corpus_root == tmp_path / "met-described"
    worker._model_pass_thread.join(5)
    assert p.ran == 1
    worker._sync_model_pass([met, other])
    assert p.offered[-1][0] is prod, "the same producer across rounds: its cursor and turn state kept"
    worker._sync_model_pass([other])                    # paused, or no longer held
    assert p.offered[-1] == [] and worker._readers == {}


def test_the_pass_and_the_reader_stand_aside_for_a_search_not_only_a_claim(wired, tmp_path):
    """München, 2026-12-15: an API search holds a claim only while a model call
    runs, and the read gate loaded the 35B in its gaps. Both the pass and the
    reader's gate read `question_held` (the claim, or a search within its
    linger)."""
    from app.rage import dispatch
    worker._sync_model_pass([_c("met-described", cx.STEP_PLUGIN, tmp_path)])
    [p] = FakePass.made
    [[prod]] = p.offered
    assert p.question is dispatch.question_held and prod.question is dispatch.question_held
    worker._model_pass_thread.join(5)


def test_no_describer_named_is_said_and_offers_nothing(wired, monkeypatch, tmp_path):
    monkeypatch.setattr(worker.config, "image_to_text_model", lambda: None)
    worker._sync_model_pass([_c("met-described", cx.STEP_PLUGIN, tmp_path)])
    assert FakePass.made[0].offered == [[]]
    assert worker._read_said["met-described"].startswith("no describer is named")


def test_a_reason_is_said_once_per_change(wired, tmp_path):
    worker._sync_model_pass([_c("met-described", cx.STEP_PLUGIN, tmp_path)])
    for why in ("waits for query mode", "waits for query mode", None, None, "x"):
        worker._say_read("met-described", why)
    assert [m for _, _, m in wired] == ["reader idle: waits for query mode", "reader reads again",
                                        "reader idle: x"]


@pytest.mark.parametrize("state, runs, lic, says", [
    ("running", True, "ok", None),
    ("acquire-only", True, "ok", None),            # query mode's run mode: its chat is resident
    ("paused", True, "ok", "run mode is paused"),
    ("seed-only", True, "ok", "run mode is seed-only"),
    ("running", False, "ok", "node profile"),
    ("running", True, licensing.MISSING, "licence"),
])
def test_what_holds_her_reading_beside_the_mode_rule(monkeypatch, state, runs, lic, says):
    monkeypatch.setattr(node_state, "worker_state", lambda: state)
    monkeypatch.setattr(node_state, "profile_runs", lambda activity: runs)
    monkeypatch.setattr(licensing, "state_for", lambda c, spec=None: lic)
    monkeypatch.setattr(worker, "_embed_mode_of", lambda c: "all")
    got = worker._reader_stands_down(SimpleNamespace(name="met-described"))
    assert got is None if says is None else (got is not None and says in got)


@pytest.mark.parametrize("mode, stands_down", [("off", True), ("all", False), ("lazy", False),
                                                ("p2p", False), (None, False)])
def test_embed_off_describes_no_image(monkeypatch, mode, stands_down):
    """Operator, 2026-12-18: "Embed off must shut off the description of the
    images as well"."""
    monkeypatch.setattr(node_state, "worker_state", lambda: "running")
    monkeypatch.setattr(node_state, "profile_runs", lambda activity: True)
    monkeypatch.setattr(licensing, "state_for", lambda c, spec=None: "ok")
    monkeypatch.setattr(worker, "_embed_mode_of", lambda c: mode)
    got = worker._reader_stands_down(SimpleNamespace(name="met-described"))
    assert (got is not None and 'embed = "off"' in got) if stands_down else got is None


def test_the_embed_mode_is_the_manifests(monkeypatch, tmp_path):
    """The embed stage's own resolution (`db.get_scope`), the manifest opened
    and closed; a manifest not made yet stands nothing down."""
    import sqlite3
    from app import db
    monkeypatch.setattr(db, "connect", lambda c, shared=False: sqlite3.connect(":memory:"))
    monkeypatch.setattr(db, "get_scope", lambda c: {"embed_mode": "off"})
    assert worker._embed_mode_of(_c("met-described", cx.STEP_PLUGIN, tmp_path)) == "off"

    def none(c, shared=False):
        raise db.NoManifest("x")
    monkeypatch.setattr(db, "connect", none)
    assert worker._embed_mode_of(_c("met-described", cx.STEP_PLUGIN, tmp_path)) is None
