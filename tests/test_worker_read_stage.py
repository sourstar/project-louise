"""The worker's half of the read stage (app/node/worker.py `_sync_model_pass`,
`_reader_stands_down`, `_say_read`; docs/notes/step-read-stage.md): a
step-sister the node runs is offered to the model pass, one that leaves is
taken out, and what holds her reading is said once."""
from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar

import pytest

from app.engines import licensing
from app.store import node_state
from app.node import worker
from app.node import worker_models
from app.node import worker_shared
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
    monkeypatch.setattr(worker_models, "_model_pass", None)
    monkeypatch.setattr(worker_models, "_model_pass_thread", None)
    monkeypatch.setattr(worker_models, "_readers", {})
    monkeypatch.setattr(worker_models, "_read_said", {})
    monkeypatch.setattr(worker_models, "_read_logs", {})
    monkeypatch.setattr(model_pass, "Pass", FakePass)
    monkeypatch.setattr(worker.config, "image_to_text_model", lambda: "describer")
    monkeypatch.setattr(worker_shared, "_identity", lambda c: (c.name, str(c.corpus_dir)))
    lines: list[tuple[str, str, str]] = []
    monkeypatch.setattr(worker_models, "_read_log",
                        lambda c: (lambda level, msg: lines.append((c.name, level, msg))))
    return lines


def _c(name, plugin, tmp_path):
    return SimpleNamespace(name=name, plugin=plugin, corpus_dir=tmp_path / name)


def test_a_step_sister_is_offered_kept_and_taken_out(wired, tmp_path):
    met = _c("met-described", cx.STEP_PLUGIN, tmp_path)
    other = _c("gutenberg", "gutenberg", tmp_path)
    worker_models._sync_model_pass([other])
    assert FakePass.made == [], "no step-sister, no pass"
    worker_models._sync_model_pass([met, other])
    [p] = FakePass.made
    [[prod]] = p.offered
    assert isinstance(prod, read_stage.ReadProducer) and prod.name == "met-described"
    assert prod.model == "describer" and prod.corpus_root == tmp_path / "met-described"
    worker_models._model_pass_thread.join(5)
    assert p.ran == 1
    worker_models._sync_model_pass([met, other])
    assert p.offered[-1][0] is prod, "the same producer across rounds: its cursor and turn state kept"
    worker_models._sync_model_pass([other])                    # paused, or no longer held
    assert p.offered[-1] == [] and worker_models._readers == {}


def test_the_pass_and_the_reader_stand_aside_for_a_search_not_only_a_claim(wired, tmp_path):
    """München, 2026-12-15: an API search holds a claim only while a model call
    runs, and the read gate loaded the 35B in its gaps. Both the pass and the
    reader's gate read `question_held` (the claim, or a search within its
    linger)."""
    from app.rage import dispatch
    worker_models._sync_model_pass([_c("met-described", cx.STEP_PLUGIN, tmp_path)])
    [p] = FakePass.made
    [[prod]] = p.offered
    assert p.question is dispatch.question_held and prod.question is dispatch.question_held
    worker_models._model_pass_thread.join(5)


def test_no_describer_named_is_said_and_offers_nothing(wired, monkeypatch, tmp_path):
    monkeypatch.setattr(worker.config, "image_to_text_model", lambda: None)
    worker_models._sync_model_pass([_c("met-described", cx.STEP_PLUGIN, tmp_path)])
    assert FakePass.made[0].offered == [[]]
    assert worker_models._read_said["met-described"].startswith("no describer is named")


def test_a_reason_is_said_once_per_change(wired, tmp_path):
    worker_models._sync_model_pass([_c("met-described", cx.STEP_PLUGIN, tmp_path)])
    for why in ("waits for query mode", "waits for query mode", None, None, "x"):
        worker_models._say_read("met-described", why)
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
    monkeypatch.setattr(worker.db, "model_work_off", lambda c: None)
    got = worker_models._reader_stands_down(SimpleNamespace(name="met-described"))
    assert got is None if says is None else (got is not None and says in got)


@pytest.mark.parametrize("off, stands_down", [('met-described: embed is off (embed = "off"): no model work', True),
                                               (None, False)])
def test_embed_off_describes_no_image(monkeypatch, off, stands_down):
    """Operator, 2026-12-18: "Embed off must shut off the description of the
    images as well" — the read stage AND its read gate (`_blocked` asks the
    stand-down before the gate)."""
    monkeypatch.setattr(node_state, "worker_state", lambda: "running")
    monkeypatch.setattr(node_state, "profile_runs", lambda activity: True)
    monkeypatch.setattr(licensing, "state_for", lambda c, spec=None: "ok")
    monkeypatch.setattr(worker.db, "model_work_off", lambda c: off)
    got = worker_models._reader_stands_down(SimpleNamespace(name="met-described"))
    assert (got is not None and 'embed = "off"' in got and "no image is described" in got) \
        if stands_down else got is None


def test_the_read_gate_is_not_run_when_she_stands_down():
    """The gate (`_gate_itself`, the 35B's load) comes after the stand-down
    in `_blocked`: an embed-off collection never loads the describer."""
    import inspect
    src = inspect.getsource(read_stage.ReadProducer._blocked)
    assert src.index("self.stands_down()") < src.index("self._gate_itself(")
