"""THE FIGURES KEEPER (app/node/worker_figures.py; operator, 2026-12-24: "also
make the image embedding checkable in the grow profile and embedded via a
worker as the text"; docs/notes/figures-embed-stage.md).

It runs `hold figures embed` as a child, one collection at a time, only where
the latest snapshot has images no whole pass embedded (the cost rule), stands
down as the text stage does, and holds a memory kill until it is released."""
from __future__ import annotations

import json
import signal
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.hold import figure_embed as fe
from app.node import worker_figures as wf, worker_shared
from app.store import config


@pytest.fixture
def keeper(tmp_path, monkeypatch):
    root = tmp_path / "collections"
    (root / "met" / "state").mkdir(parents=True)
    snaps = root / "met" / "shard" / "snapshots"
    snaps.mkdir(parents=True)
    from app.hold import collection as col
    monkeypatch.setattr(col, "shard_dir_of", lambda r, name: Path(r) / name / "shard")
    c = SimpleNamespace(name="met", codex=SimpleNamespace(space=SimpleNamespace(figures=SimpleNamespace())))
    wf._sync_figures_keeper([c, SimpleNamespace(name="wiki", codex=SimpleNamespace(
        space=SimpleNamespace(figures=None)))])
    monkeypatch.setattr(wf, "_stands_down", lambda col: None)
    from app.engines import parallel
    monkeypatch.setattr(parallel, "reserve", lambda *a, **kw: (lambda: None))
    wf._retry_at.clear()
    wf._said.clear()
    yield SimpleNamespace(root=root, snaps=snaps, c=c)
    wf._sync_figures_keeper([])
    wf._retry_at.clear()


def _snapshot(k, sid: str) -> None:
    (k.snaps / f"{sid}.json").write_text("{}")
    (k.snaps / f"{sid}.sig.json").write_text("{}")


class _Child:
    def __init__(self, *codes):
        self.codes, self.calls = list(codes), []

    def __call__(self, name, *, stop, grace_s, on_poll, cmd, what):
        self.calls.append((name, cmd, what))
        return self.codes.pop(0), None


def test_only_a_collection_with_a_figures_side_is_offered(keeper):
    assert set(wf.offered()) == {"met"}


def test_no_snapshot_no_pass(keeper):
    child = _Child()
    assert wf._figures_beat(run_child=child, root=keeper.root) == []
    assert child.calls == []


def test_a_pass_runs_the_operators_command_until_a_whole_pass_embedded_the_latest_snapshot(keeper):
    _snapshot(keeper, "2026-12.01")
    child = _Child(0)
    got = wf._figures_beat(run_child=child, root=keeper.root)
    assert [g["exit"] for g in got] == [0]
    name, cmd, what = child.calls[0]
    assert cmd[-4:] == ["hold", "figures", "embed", "met"] and what == "met's figures pass"
    # the command wrote what it embedded (as `cmd_figures_embed` does on a whole pass)
    fe.write_passed(keeper.root, "met", snapshot_id="2026-12.01", at=0.0)
    assert wf._figures_beat(run_child=child, root=keeper.root) == []
    # a newer snapshot: work again
    _snapshot(keeper, "2026-12.02")
    child.codes.append(0)
    assert [g["exit"] for g in wf._figures_beat(run_child=child, root=keeper.root)] == [0]


def test_a_collection_whose_images_are_embedded_costs_one_listing_and_one_small_file(keeper, monkeypatch):
    """THE COST TEST (scheduling.md §6, 7): at its target, its snapshot
    unchanged, no child is started and no part is opened — the beat reads the
    snapshots' names and the progress file, nothing else."""
    _snapshot(keeper, "2026-12.01")
    fe.write_passed(keeper.root, "met", snapshot_id="2026-12.01", at=0.0)
    opened: list[str] = []
    real_open = Path.read_text

    def spy(self, *a, **kw):
        opened.append(self.name)
        return real_open(self, *a, **kw)
    monkeypatch.setattr(Path, "read_text", spy)
    child = _Child()
    for _ in range(5):
        assert wf._figures_beat(run_child=child, root=keeper.root) == []
    assert child.calls == []
    assert set(opened) <= {fe.PROGRESS_FILE}


def test_what_stops_a_pass_is_asked_before_it_starts(keeper, monkeypatch):
    _snapshot(keeper, "2026-12.01")
    monkeypatch.setattr(wf, "_stands_down", lambda col: "met: embed is off")
    child = _Child()
    assert wf._figures_beat(run_child=child, root=keeper.root) == []
    assert child.calls == [] and wf._said["met"] == "met: embed is off"


def test_a_deferred_pass_waits_its_time_and_a_refused_one_longer(keeper, monkeypatch):
    _snapshot(keeper, "2026-12.01")
    monkeypatch.setattr(config, "FIGURES_DEFER_S", 300.0)
    monkeypatch.setattr(config, "FIGURES_RULE_RECHECK_S", 3600.0)
    child = _Child(3)
    wf._figures_beat(run_child=child, root=keeper.root)
    assert wf._figures_beat(run_child=child, root=keeper.root) == []        # not asked again yet
    assert len(child.calls) == 1
    wf._retry_at.clear()
    child.codes.append(2)
    wf._figures_beat(run_child=child, root=keeper.root)
    import time
    assert wf._retry_at["met"] - time.monotonic() > 3000


def test_a_memory_kill_holds_until_released_and_nothing_relaunches_it(keeper):
    """CLAUDE.md: an OOM kill is not relaunched until its cause is known."""
    _snapshot(keeper, "2026-12.01")
    child = _Child(-signal.SIGKILL)
    got = wf._figures_beat(run_child=child, root=keeper.root)
    assert "held for memory" in got[0]["says"]
    held = fe.memory_hold(keeper.root, "met")
    assert held and held["code"] == -signal.SIGKILL
    wf._retry_at.clear()
    assert wf._figures_beat(run_child=child, root=keeper.root) == []         # not run again
    assert len(child.calls) == 1
    with pytest.raises(ValueError):
        fe.release_memory_hold(keeper.root, "met")
    entry = fe.release_memory_hold(keeper.root, "met", cause="a 900 MP TIFF decoded whole")
    assert entry["cause"].startswith("a 900 MP") and fe.memory_hold(keeper.root, "met") is None
    log = (keeper.root / "met" / "state" / "oom-holds.log").read_text().splitlines()
    assert json.loads(log[-1])["pass"] == "figures"
    child.codes.append(0)
    assert [g["exit"] for g in wf._figures_beat(run_child=child, root=keeper.root)] == [0]


def test_the_keepers_own_kill_after_its_grace_is_a_stop_not_a_memory_kill(keeper):
    assert "held" not in wf._outcome(keeper.root, "met", -signal.SIGKILL, 0, keeper_killed=True)
    assert fe.memory_hold(keeper.root, "met") is None
    assert "held for memory" in wf._outcome(keeper.root, "met", 1, 0, rose=True)


def test_the_child_is_admitted_at_its_largest_measured_peak(keeper):
    assert fe.child_expected(keeper.root, "met", 7) == 7
    fe.note_peak(keeper.root, "met", 3 * 2 ** 30)
    fe.note_peak(keeper.root, "met", 2 ** 30)
    assert fe.child_expected(keeper.root, "met", 7) == 3 * 2 ** 30


def test_the_worker_stops_the_keeper_between_collections(keeper, monkeypatch):
    _snapshot(keeper, "2026-12.01")
    monkeypatch.setattr(worker_shared._stop, "is_set", lambda: True)
    child = _Child(0)
    assert wf._figures_beat(run_child=child, root=keeper.root) == []
    assert child.calls == []


def test_a_dry_run_or_a_partial_pass_never_counts_as_embedded(tmp_path):
    """`due` asks the `passed` key, which only a whole pass that wrote writes
    (`cmd_figures_embed`); a dry run's target alone leaves the work due."""
    (tmp_path / "met" / "state").mkdir(parents=True)
    fe.write_progress(tmp_path, "met", target=10, faulted=0, at=0.0)
    assert fe.due(tmp_path, "met", "2026-12.01") is not None
