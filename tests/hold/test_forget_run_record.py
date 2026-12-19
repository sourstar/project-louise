"""A FORGET ENDS THE RUN THAT MADE WHAT IT REMOVED (München, 2026-12-16):
met.next forgotten, state/new/met.json kept, and `new` run again with the
same inputs would have resumed calibrate/make/carry for a collection that
no longer existed — set aside by hand. `forget` now sets the record aside
(renamed, never deleted); a case F run waiting at its swap keeps it, since
forgetting the predecessor is the step it waits for."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.store import display_names as dn
from app.surfaces import louise
from app.hold import deposit, forget as forget_mod, workflow


@pytest.fixture
def node(tmp_path, monkeypatch):
    from tests.hold.test_annotations import a_target
    root = tmp_path / "louise" / "collections"
    root.mkdir(parents=True)
    (tmp_path / "config" / "collections").mkdir(parents=True)
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path / "louise"))
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    a_target(root, "met")
    a_target(root, "met.next", cleaning_version=2)
    dn.invalidate()
    yield root
    dn.invalidate()


def _record(name: str, case: str) -> Path:
    p = workflow.progress_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"case": case, "name": name, "inputs": "sha256:x",
                             "steps": {"make": {"result": {}}}}), encoding="utf-8")
    return p


def _aside(p):
    return sorted(p.parent.glob(p.name + forget_mod.RUN_ASIDE + "*"))


def _forget(root, name, *extra):
    return louise.main(["hold", "collection", "forget", name, "--yes", "--here", "--root", str(root), *extra])


def test_forgetting_the_interim_sets_its_predecessors_run_aside(node):
    rec = _record("met", "F")
    assert _forget(node, "met.next") == 0
    assert not rec.exists(), "a re-run would resume steps naming the forgotten interim"
    kept = _aside(rec)
    assert len(kept) == 1 and json.loads(kept[0].read_text())["case"] == "F", "renamed, never deleted"
    assert (node / "met").is_dir(), "the predecessor untouched"


def test_a_new_run_after_it_starts_afresh(node):
    rec = _record("met", "F")
    assert _forget(node, "met.next") == 0
    run = workflow.Run(workflow.case("F"), "met", {"x": 1}, say=lambda s: None)
    assert run.kept == {} and not run.restarted


def test_forgetting_the_predecessor_keeps_the_run_its_swap_waits_for(node):
    rec = _record("met", "F")
    assert _forget(node, "met") == 0
    assert rec.is_file() and not _aside(rec)


def test_forgetting_a_case_a_collection_sets_its_own_run_aside(node):
    rec = _record("met", "A")
    assert _forget(node, "met") == 0
    assert not rec.exists() and len(_aside(rec)) == 1


def test_a_forget_finishing_a_gone_collection_still_sets_it_aside(node):
    rec = _record("met", "F")
    shutil.rmtree(node / "met.next")
    deposit.held_file(node, "met.next").unlink(missing_ok=True)
    out = forget_mod.forget(node, "met.next")
    assert out.get("gone") and out.get("run_set_aside")
    assert not rec.exists()


def test_the_dry_run_names_it_and_moves_nothing(node):
    rec = _record("met", "F")
    out = forget_mod.forget(node, "met.next", dry_run=True)
    assert out["run_set_aside"] == str(rec)
    assert rec.is_file() and not _aside(rec)


def test_no_record_no_key(node):
    out = forget_mod.forget(node, "met.next")
    assert "run_set_aside" not in out
