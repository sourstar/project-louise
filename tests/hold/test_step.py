"""THE ONE STEP every verb that changes what a collection is hands a plan to
(app/hold/step.py; docs/notes/architecture-layout.md §5.2, stage 4).

The frame, on a plan of its own: the refusals come before the first write,
another change left half done refuses every verb but its own, the journal
is opened before the first act and closed only by a verb that is whole, an
act the journal marks done is not done again, and the same post-conditions
are asked whatever the acts were — in the folder and outside it, by id and
by name. Then the verbs that are on it, each on the same collection.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.store import node_state
from app.hold import change, rename as rn, step
from app.hold.codex import CodexError
from tests.hold.test_rename import _published, node  # noqa: F401

OTHER = "sha256:" + "b" * 64


class FileJournal:
    """A journal as a verb keeps one: a file in the collection's state."""

    def __init__(self, at: Path) -> None:
        self.at = at
        self.opened = 0

    def _read(self) -> dict:
        return json.loads(self.at.read_text()) if self.at.is_file() else {}

    def open(self) -> None:
        self.opened += 1
        if not self.at.is_file():
            self.at.write_text(json.dumps({}))

    def done(self, key):
        return self._read().get(key)

    def mark(self, key, result) -> None:
        self.at.write_text(json.dumps({**self._read(), key: result}))

    def close(self) -> None:
        self.at.unlink()


def a_plan(root, **more) -> step.Plan:
    return step.Plan(**{"verb": "toy", "said": "toy old", "root": root, "start": ("old",), "end": ("old",), **more})


# ---- the frame -----------------------------------------------------------------------------

def test_a_refusal_comes_before_the_first_write(node):  # noqa: F811
    _tmp, root, _cfg, _codex = node
    ran: list[str] = []
    j = FileJournal(root / "old" / "state" / "toy.json")
    plan = a_plan(root, journal=j, acts=(step.Act("a", lambda d: ran.append("a")),),
                  refusals=(lambda: None, lambda: "toy old: not today; nothing was changed", lambda: ran.append("asked")))
    assert step.refusal(plan) == "toy old: not today; nothing was changed"
    with pytest.raises(CodexError, match="toy old: not today; nothing was changed"):
        step.run(plan)
    assert ran == [] and j.opened == 0 and not j.at.exists(), "the first refusal ends it: nothing after it is asked"


@pytest.mark.own_files("state/toy.json")
@pytest.mark.parametrize("journal, body, says", [
    ("refit.json", {"to": OTHER, "steps": {}}, "a refit is under way"),
    ("refit-target.json", {}, "the refit of the collection it annotates is under way"),
    ("refit-family.json", {"now": OTHER}, "a weights refit is under way"),
    ("pin-run.json", {"step": "codex", "from": OTHER, "to": OTHER}, "a pinned run is under way"),
    ("rename.json", {"from": "x", "to": "old"}, "a rename is under way"),
])
def test_another_change_left_half_done_refuses_every_verb_but_its_own(node, journal, body, says):  # noqa: F811
    """Two changes at once are each other's unknown state. The three verbs
    that change an id asked this of each other (283ce7e); the frame asks it
    for every verb, of every collection of its plan."""
    _tmp, root, _cfg, _codex = node
    (root / "old" / "state" / journal).write_text(json.dumps(body))
    ran: list[str] = []
    # the target's marker is nobody's own here; a re-creation's swap renames,
    # and a rename it began is its own to finish
    own = {"refit.json": ("refit",), "refit-family.json": ("refit-weights",), "pin-run.json": ("pin-run",),
           "rename.json": ("rename", "swap")}.get(journal, ())
    for verb in ("rename", "forget", "refit", "refit-weights", "pin-run", "swap", "replace"):
        plan = a_plan(root, verb=verb, said=f"{verb} old", acts=(step.Act("a", lambda d: ran.append("a")),))
        if verb in own:
            assert step.refusal(plan) is None, f"{verb}: its own journal is its to resume"
            continue
        why = step.refusal(plan)
        assert why and why.startswith(f"{verb} old: old: {says}") and why.endswith("nothing was changed"), why
        with pytest.raises(CodexError, match=says):
            step.run(plan)
    assert ran == []


@pytest.mark.own_files("state/toy.json")
def test_the_journal_is_opened_before_the_first_act_and_a_rerun_does_what_is_left(node):  # noqa: F811
    _tmp, root, _cfg, _codex = node
    j = FileJournal(root / "old" / "state" / "toy.json")
    ran: list[str] = []
    fail = [True]

    def a(done):
        assert j.at.is_file(), "written down before anything is done"
        ran.append("a")
        return "did a"

    def b(done):
        assert done == {"a": "did a"}, "an act is given what the acts before it did"
        if fail.pop() if fail else False:
            raise CodexError("b: stopped")
        ran.append("b")
        return {"n": 2}

    plan = a_plan(root, journal=j, acts=(step.Act("a", a), step.Act("b", b)))
    with pytest.raises(CodexError, match="b: stopped"):
        step.run(plan)
    assert j.at.is_file() and j.done("a") == "did a" and j.done("b") is None, "kept, with what was done"
    assert step.run(plan) == {"a": "did a", "b": {"n": 2}}
    assert ran == ["a", "b"], "the act the journal marks done is not done again"
    assert not j.at.exists(), "closed by the frame, once the verb is whole"


@pytest.mark.own_files("state/toy.json")
def test_a_verb_that_leaves_an_old_id_named_in_the_folder_ends_in_words_with_its_journal(node):  # noqa: F811
    """INSIDE, BY ID (`change.whole`): the plan says the collection no longer
    has an id; a carry's journal in its state still names it. Every act
    "succeeded"."""
    _tmp, root, _cfg, codex = node
    (root / "old" / "state" / "carry.json").write_text(json.dumps({"from": codex.collection_id}))
    j = FileJournal(root / "old" / "state" / "toy.json")
    plan = a_plan(root, journal=j, acts=(step.Act("a", lambda d: "did a"),),
                  was=(step.Was("old", old_id=codex.collection_id),))
    with pytest.raises(CodexError, match=r"toy old: every act is done, and old: state/carry.json still names "
                                         + codex.collection_id[:23] + r"…\. Nothing is undone and the journal "
                                         r"is kept"):
        step.run(plan)
    assert j.at.is_file() and j.done("a") == "did a"
    assert step.unmet(a_plan(root)) == [], "a plan that changes no identity is asked nothing by identity"


@pytest.mark.own_files("state/toy.json")
def test_a_verb_that_leaves_an_old_id_named_outside_ends_in_words_with_its_journal(node):  # noqa: F811
    """OUTSIDE, BY ID (`change.outside_left`; app/collection_refs.toml): the
    collection file's `codex` line still names the id the plan says is gone."""
    _tmp, root, _cfg, codex = node
    j = FileJournal(root / "old" / "state" / "toy.json")
    plan = a_plan(root, journal=j, acts=(step.Act("a", lambda d: "did a"),), ids={codex.collection_id: OTHER})
    with pytest.raises(CodexError, match=r"toy old: every act is done, and outside the collections' folders the "
                                         r"old id is still named — .*\(collection file\): old"):
        step.run(plan)
    assert j.at.is_file()


@pytest.mark.own_files("state/toy.json")
def test_a_verb_that_leaves_an_old_name_named_outside_ends_in_words_with_its_journal(node):  # noqa: F811
    """OUTSIDE, BY NAME (`change.outside_named`): the plan says nothing is
    called `old` any more, and its collection file is."""
    _tmp, root, _cfg, _codex = node
    j = FileJournal(root / "old" / "state" / "toy.json")
    plan = a_plan(root, journal=j, acts=(step.Act("a", lambda d: "did a"),), gone=("old",), word="rename")
    with pytest.raises(CodexError, match=r"toy old: done, and outside the collection's folder something still "
                                         r"names what it was called — old: collection file"):
        step.run(plan)
    assert j.at.is_file()


def test_a_verb_s_own_kind_of_refusal_is_the_kind_it_raises(node):  # noqa: F811
    class Mine(CodexError):
        pass
    _tmp, root, _cfg, codex = node
    with pytest.raises(Mine, match="no"):
        step.run(a_plan(root, error=Mine, refusals=(lambda: "no",)))
    with pytest.raises(Mine, match="every act is done"):
        step.run(a_plan(root, error=Mine, ids={codex.collection_id: OTHER}))
    with pytest.raises(Mine, match="still names what it was called"):
        step.run(a_plan(root, error=Mine, gone=("old",), word="rename"))


# ---- the rename, on it ---------------------------------------------------------------------

@pytest.mark.parametrize("journal, body, says", [
    ("refit.json", {"to": OTHER, "steps": {}}, "a refit is under way"),
    ("refit-target.json", {}, "the refit of the collection it annotates is under way"),
    ("pin-run.json", {"step": "codex", "from": OTHER, "to": OTHER}, "a pinned run is under way"),
])
def test_a_rename_refuses_a_refit_or_a_pinned_run_left_half_done(node, journal, body, says):  # noqa: F811
    """A refit's journal names the annotations collections it re-targets BY
    NAME: one renamed between a stopped refit and its rerun leaves the rerun
    without a collection, and the renamed one refused at every boot for a
    refit nobody can finish. The dry run says the same."""
    _tmp, root, cfg, _codex = node
    (root / "old" / "state" / journal).write_text(json.dumps(body))
    for dry in (True, False):
        with pytest.raises(CodexError, match=f"rename old → new: old: {says}.*nothing was changed"):
            rn.rename(root, "old", "new", dry_run=dry)
    assert (root / "old").is_dir() and not (root / "new").exists() and (cfg / "collections" / "old.toml").is_file()
    assert not (root / "old" / "state" / rn.MARKER).exists(), "refused before its plan is written"


def test_a_rename_that_ends_in_words_keeps_its_plan_and_a_rerun_ends_it_without_the_walk(node, monkeypatch):  # noqa: F811
    """The rename removed its plan and was asked afterwards whether the
    collection is whole: one that ended in words left nothing to say it was
    not finished. The plan stays until the renamed collection is whole — every
    other verb is told a rename is under way — and the rerun does not read
    every row of the manifest again (44 min on wikipedia, 2026-12-16)."""
    _tmp, root, cfg, _codex = node
    _published("old")
    walks: list[str] = []
    real = rn._rewrite_paths
    monkeypatch.setattr(rn, "_rewrite_paths", lambda *a, **k: walks.append("walk") or real(*a, **k))
    with monkeypatch.context() as m:
        m.setattr(node_state, "move_publisher_record", lambda old, new: False)
        with pytest.raises(CodexError, match="outside the collection's folder something still names what it was "
                                             "called — old: publisher's record"):
            rn.rename(root, "old", "new")
    plan = root / "new" / "state" / rn.MARKER
    assert plan.is_file() and json.loads(plan.read_text())["done"]["paths"] == {"documents.path": 2,
                                                                                "fetch_files.local_path": 1}
    assert [w for w in change.under_way(root, "new") if "a rename is under way" in w], "said to every other verb"
    assert walks == ["walk"]
    out = rn.rename(root, "old", "new")                 # the mover is itself again: the rerun mends and ends
    assert out["done"]["directory"] == "already" and out["done"]["publisher"] is True
    assert out["done"]["paths"] == {"documents.path": 2, "fetch_files.local_path": 1}, "what the walk did, kept"
    assert walks == ["walk"], "not walked again"
    assert not plan.exists() and change.under_way(root, "new") == []
    assert (cfg / "collections" / "new.toml").is_file()


def test_a_name_a_cut_rename_moved_away_starts_no_verb_but_that_rename(node):  # noqa: F811
    """A rename cut after its folder moved has the collection half under
    each name. `refusal` asked what is half done of the folder AT a name,
    and the old name has none: every verb passed (a forget of it removed the
    file the rename had still to move, measured on main 2026-12-19). The
    rename run again is the one plan that may start from it."""
    _tmp, root, _cfg, _codex = node
    os.rename(root / "old", root / "new")
    (root / "new" / "state" / "rename.json").write_text(json.dumps({"from": "old", "to": "new"}))
    ran: list[str] = []
    plan = a_plan(root, end=(), acts=(step.Act("a", lambda d: ran.append("a")),))
    said = "toy old: old: a rename to new is under way .*run `louise hold collection rename old new` again"
    with pytest.raises(CodexError, match=said):
        step.run(plan)
    assert ran == []
    assert step.refusal(a_plan(root, verb="rename", said="rename old → other", end=("other",))), "another rename too"
    assert step.refusal(a_plan(root, verb="rename", said="rename old → new", end=("new",))) is None, "its own rerun"


# ---- the forget, on it ---------------------------------------------------------------------

@pytest.mark.parametrize("journal, body, says", [
    ("refit-target.json", {}, "the refit of the collection it annotates is under way"),
    ("refit-family.json", {"now": OTHER}, "a weights refit is under way"),
    ("refit.json", {"to": OTHER, "steps": {}, "others": ["notes"]}, "a refit is under way.*it re-targets notes"),
    ("rename.json", {"from": "x", "to": "old"}, "a rename is under way"),
])
def test_a_forget_refuses_where_it_would_strand_another_collection(node, journal, body, says):  # noqa: F811
    """A refit's journal names the annotations collections it re-targets BY
    NAME, and each of them carries its marker: one forgotten between a stopped
    refit and its rerun left the rerun without a collection (rc 2, "No such
    file … shard/codex.json", measured on main 2026-12-19) and a target whose
    refit never ends; the target forgotten left them refused at every boot.
    The dry run says the same, and nothing is removed."""
    _tmp, root, cfg, _codex = node
    from app.hold import forget as fg
    (root / "old" / "state" / journal).write_text(json.dumps(body))
    for dry in (True, False):
        with pytest.raises(CodexError, match=f"forget old: old: {says}.*finish it first. Nothing was changed"):
            fg.forget(root, "old", dry_run=dry, with_corpus=True)
    assert (root / "old" / "state" / journal).is_file() and (cfg / "collections" / "old.toml").is_file()


@pytest.mark.parametrize("journal, body", [
    ("refit.json", {"to": OTHER, "steps": {}, "others": []}),
    ("pin-run.json", {"step": "codex", "from": OTHER, "to": OTHER}),
])
def test_a_forget_is_the_way_out_of_a_change_of_that_collection_alone(node, journal, body):  # noqa: F811
    """What is half done goes with the folder: no other collection waits on
    it. By KIND the collection stays, and it is two changes at once."""
    _tmp, root, cfg, _codex = node
    from app.hold import forget as fg
    (root / "old" / "state" / journal).write_text(json.dumps(body))
    with pytest.raises(CodexError, match="forget old: old: .*Two changes at once.*nothing was changed"):
        fg.forget(root, "old", kinds=("vectors",))
    out = fg.forget(root, "old", with_corpus=True)
    assert out["collection"] == "old" and not (root / "old").exists()
    assert not (cfg / "collections" / "old.toml").exists()
