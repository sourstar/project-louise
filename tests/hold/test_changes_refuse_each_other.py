"""A change of a collection left half done, and the verbs that would run
over it or strand it (app/hold/change.py `under_way`, `stranded`; asked by
THE ONE STEP, app/hold/step.py — on `main`, app/hold/refit.py
`other_change_under_way`, `stranded`: the words differ by a prefix, and the
patterns below take both).

The refit, the weights refit and the pinned run refuse each other's journal
(tests/hold/test_refit_offline.py, test_reweigh.py, test_pin_run.py). A
rename and a forget asked nothing: measured 2026-12-19, an annotations
collection renamed or forgotten between its target's stopped refit and the
rerun leaves the rerun ending rc 2 — "No such file … shard/codex.json" — for
good.
"""
from __future__ import annotations

import json

import pytest

from app.hold import forget as fg, rename as rn
from app.hold.codex import CodexError
from tests.hold.test_rename import node  # noqa: F401

OTHER = "sha256:" + "b" * 64
PIN = {"step": "codex", "from": OTHER, "to": OTHER}


@pytest.mark.parametrize("journal, body, says", [
    ("refit.json", {"to": OTHER, "steps": {}}, "a refit is under way"),
    ("refit-target.json", {}, "the refit of the collection it annotates is under way"),
    ("refit-family.json", {"now": OTHER}, "a weights refit is under way"),
    ("pin-run.json", PIN, "a pinned run is under way"),
])
def test_a_rename_refuses_a_refit_or_a_pinned_run_left_half_done(node, journal, body, says):  # noqa: F811
    """The dry run says the same, and nothing moves: not its plan either."""
    _tmp, root, cfg, _codex = node
    (root / "old" / "state" / journal).write_text(json.dumps(body))
    for dry in (True, False):
        with pytest.raises(CodexError, match=f"rename old.*: {says}.*nothing was changed"):
            rn.rename(root, "old", "new", dry_run=dry)
    assert (root / "old").is_dir() and not (root / "new").exists() and (cfg / "collections" / "old.toml").is_file()
    assert not (root / "old" / "state" / rn.MARKER).exists(), "refused before its plan is written"


def test_a_rename_s_own_plan_is_its_to_resume_and_a_refit_that_ended_refuses_nothing(node):  # noqa: F811
    _tmp, root, _cfg, _codex = node
    (root / "old" / "state" / "refit.json").write_text(json.dumps({"to": OTHER, "steps": {}, "done": True}))
    (root / "old" / "state" / "refit-family.json").write_text(json.dumps({"now": OTHER, "done": True}))
    assert rn.rename(root, "old", "new")["done"]["directory"] == "moved"
    assert (root / "new").is_dir() and not (root / "old").exists()


@pytest.mark.parametrize("journal, body, says", [
    ("refit-target.json", {}, "the refit of the collection it annotates is under way"),
    ("refit-family.json", {"now": OTHER}, "a weights refit is under way"),
    ("refit.json", {"to": OTHER, "steps": {}, "others": ["notes"]}, "a refit is under way.*it re-targets notes"),
    ("rename.json", {"from": "x", "to": "old"}, "a rename is under way"),
])
def test_a_forget_refuses_where_it_would_strand_another_collection(node, journal, body, says):  # noqa: F811
    """A refit's journal names the annotations collections it re-targets BY
    NAME, and each carries its marker: the annotations collection forgotten
    leaves the rerun without a collection, the target forgotten leaves them
    refused at every boot. The dry run says the same; nothing is removed."""
    _tmp, root, cfg, _codex = node
    (root / "old" / "state" / journal).write_text(json.dumps(body))
    for dry in (True, False):
        with pytest.raises(CodexError, match=f"forget old: .*{says}.*finish it first. Nothing was (removed|changed)"):
            fg.forget(root, "old", dry_run=dry, with_corpus=True)
    assert (root / "old" / "state" / journal).is_file() and (cfg / "collections" / "old.toml").is_file()


@pytest.mark.parametrize("journal, body", [
    ("refit.json", {"to": OTHER, "steps": {}, "others": []}),
    ("pin-run.json", PIN),
])
def test_a_forget_is_the_way_out_of_a_change_of_that_collection_alone(node, journal, body):  # noqa: F811
    """What is half done goes with the folder: no other collection waits on
    it. By KIND the collection stays held, and it is two changes at once."""
    _tmp, root, cfg, _codex = node
    (root / "old" / "state" / journal).write_text(json.dumps(body))
    with pytest.raises(CodexError, match="forget old: .*Two changes at once.*nothing was changed"):
        fg.forget(root, "old", kinds=("vectors",))
    out = fg.forget(root, "old", with_corpus=True)
    assert out["collection"] == "old" and not (root / "old").exists()
    assert not (cfg / "collections" / "old.toml").exists()
