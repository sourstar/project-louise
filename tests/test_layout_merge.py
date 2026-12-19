"""MERGING MAIN ACROSS A MOVE (tools/layout_merge.py;
docs/notes/architecture-layout.md §10): main goes on editing a function
where it was, this branch moved it. Held here on a small repository: git's
own merge conflicts and carries nothing to the function's new file; the
merge through the mover lands main's edit there, the history says main was
merged, and what truly conflicts — two edits of the same lines — is named."""
from __future__ import annotations

import subprocess
import sys

import pytest

from tests.test_layout_move import ROW, tree  # noqa: F401 — the toy package, as the mover's tests make it
from tools import layout_merge as mg
from tools import layout_move as lm

ALSO = ("pkg", "tests")
NEW_USE = '''\
from pkg import web


def test_new():
    assert web.card("n")
'''


def _git(repo, *args, ok=(0,)):
    return mg.git(*args, cwd=repo, ok=ok)[1]


def _commit(repo, said: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", said)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tree):  # noqa: F811
    """main: the package. layout: main with the move made. Then main edits
    the moved function where it was, and names it from a new file."""
    _git(tree, "init", "-q", "-b", "main")
    _commit(tree, "the package")
    _git(tree, "checkout", "-q", "-b", "layout")
    lm.run(ROW, tree, also=ALSO)
    _commit(tree, "the move")
    _git(tree, "checkout", "-q", "main")
    web = tree / "pkg" / "web.py"
    web.write_text(web.read_text().replace("    said = _helper(name)\n",
                                           "    said = _helper(name) + '!'          # main's edit\n"))
    (tree / "tests" / "test_new.py").write_text(NEW_USE)
    _commit(tree, "main edits the card where it was")
    _git(tree, "checkout", "-q", "layout")
    return tree


def _answer(repo) -> str:
    got = subprocess.run([sys.executable, "-c", "from pkg import web, target; print(target.card('q'))"], cwd=repo,
                         capture_output=True, text=True)
    assert got.returncode == 0, got.stderr
    return got.stdout.strip()


def test_gits_own_merge_conflicts_and_carries_nothing_to_the_new_file(repo):
    """What the helper is for: the plain merge, measured."""
    code, _ = mg.git("merge", "--no-commit", "main", cwd=repo, ok=(0, 1))
    assert code == 1
    assert "pkg/web.py" in _git(repo, "diff", "--name-only", "--diff-filter=U")
    assert "main's edit" not in (repo / "pkg" / "target.py").read_text()


def test_the_merge_through_the_mover_lands_mains_edit_in_the_moved_function(repo):
    head, main = _git(repo, "rev-parse", "HEAD"), _git(repo, "rev-parse", "main")
    got = mg.merge(repo, "main", rows=[ROW], also=ALSO)
    assert got["conflicts"] == [] and got["theirs"] == main
    assert "main's edit" in (repo / "pkg" / "target.py").read_text()
    assert "main's edit" not in (repo / "pkg" / "web.py").read_text()
    assert "target.card(" in (repo / "tests" / "test_new.py").read_text(), "main's new file names the new place"
    assert _answer(repo).endswith("!")
    assert _git(repo, "rev-parse", "MERGE_HEAD") == main, "the history says main was merged"
    assert _git(repo, "diff", "--name-only") == "", "everything is staged"
    merged = _commit(repo, "main merged across the move")
    assert _git(repo, "rev-list", "--parents", "-n", "1", merged).split() == [merged, head, main]
    assert lm.run(ROW, repo, also=ALSO)["says"].startswith("toy: nothing to move")
    assert _git(repo, "worktree", "list").count("\n") == 0, "the throwaway worktrees are gone"


def test_a_file_of_mains_the_mover_cannot_follow_is_merged_as_it_is_and_said(repo):
    """main wrote a test that takes the module from a fixture's value and
    calls a moved name through it. The mover leaves such a file and says so
    (tools/layout_move.py `ByHand`); the merge must not stop on it, and must
    not keep it to itself: the line is in what the merge says of main."""
    _git(repo, "checkout", "-q", "main")
    (repo / "tests" / "test_fixture.py").write_text(
        "def events():\n    from pkg import web\n    return web, 'n'\n\n\n"
        "def test_it():\n    web, name = events()\n    assert web.card(name)\n")
    main = _commit(repo, "main reaches the card through a fixture")
    _git(repo, "checkout", "-q", "layout")
    got = mg.merge(repo, "main", rows=[ROW], also=ALSO)
    assert got["conflicts"] == [] and got["theirs"] == main
    said = [line for side in got["said"].values() for line in side]
    assert any(line.startswith("change it by hand: tests/test_fixture.py") for line in said), said
    assert "web.card(name)" in (repo / "tests" / "test_fixture.py").read_text(), "as main has it"


def test_a_dry_run_changes_nothing(repo):
    head = _git(repo, "rev-parse", "HEAD")
    got = mg.merge(repo, "main", rows=[ROW], also=ALSO, dry_run=True)
    assert got["conflicts"] == [] and got["tree"]
    assert _git(repo, "rev-parse", "HEAD") == head and _git(repo, "status", "--porcelain") == ""
    assert mg.git("rev-parse", "-q", "--verify", "MERGE_HEAD", cwd=repo, ok=(0, 1))[0] == 1


def test_two_edits_of_the_same_lines_conflict_where_the_function_is_now(repo):
    target = repo / "pkg" / "target.py"
    target.write_text(target.read_text().replace("    said = _helper(name)\n", "    said = _helper(name) + '?'\n"))
    _commit(repo, "this branch edits the same line")
    got = mg.merge(repo, "main", rows=[ROW], also=ALSO)
    assert got["conflicts"] == ["pkg/target.py"]
    assert "<<<<<<<" in target.read_text() and "main's edit" in target.read_text()
    assert mg.main(["main", "--repo", str(repo), "--dry-run"]) == 2, "a merge is under way: not clean"


def test_main_merged_what_this_branch_had_merged_and_the_bases_are_merged_first(repo):
    """A criss-cross: two fixes cut from main, each merged here and then by
    main — two merge bases. Over either one alone the other fix reads as
    made by both sides, and where this branch went on changing its lines
    that is a conflict; over the two merged, git's own virtual ancestor,
    nothing is."""
    mg.merge(repo, "main", rows=[ROW], also=ALSO)
    _commit(repo, "main merged across the move")
    heads = {}
    for name, path, old, new in (("fix-a", "pkg/web.py", "cfg.X\n", "cfg.X and 'a'\n"),
                                 ("fix-b", "pkg/db.py", '"db"', '"db-b"')):
        _git(repo, "checkout", "-q", "-b", name, "main")
        f = repo / path
        assert old in f.read_text()
        f.write_text(f.read_text().replace(old, new))
        heads[name] = _commit(repo, name)
    _git(repo, "checkout", "-q", "layout")
    for name in heads:
        assert mg.merge(repo, name, rows=[ROW], also=ALSO)["conflicts"] == []
        _commit(repo, f"{name} merged here")
    for path, old, new in (("pkg/web.py", "'a'", "'a2'"), ("pkg/db.py", "db-b", "db-b-here")):
        f = repo / path
        assert old in f.read_text()
        f.write_text(f.read_text().replace(old, new))
    _commit(repo, "this branch goes on changing the lines of both fixes")
    _git(repo, "checkout", "-q", "main")
    for name in heads:
        _git(repo, "merge", "-q", "--no-ff", "-m", f"main merges {name}", name)
    (repo / "pkg" / "config.py").write_text("X = 2\n")
    main = _commit(repo, "main, after")
    _git(repo, "checkout", "-q", "layout")

    assert sorted(_git(repo, "merge-base", "--all", "HEAD", "main").split()) == sorted(heads.values())
    for name, path in (("fix-a", "pkg/db.py"), ("fix-b", "pkg/web.py")):
        over_one = mg.merge(repo, "main", rows=[ROW], also=ALSO, dry_run=True, base=heads[name])
        assert over_one["conflicts"] == [path] and over_one["bases"] == [heads[name]]
    got = mg.merge(repo, "main", rows=[ROW], also=ALSO)
    assert got["conflicts"] == [] and got["base_conflicts"] == []
    assert sorted(got["bases"]) == sorted(heads.values()) and got["base"] not in heads.values()
    assert "'a2'" in (repo / "pkg" / "web.py").read_text() and "db-b-here" in (repo / "pkg" / "db.py").read_text()
    assert (repo / "pkg" / "config.py").read_text() == "X = 2\n", "what main did since is merged"
    assert _git(repo, "rev-parse", "MERGE_HEAD") == main
    assert mg.git("branch", "--contains", got["base"], cwd=repo)[1] == "", "the merged bases are on no branch"
    _commit(repo, "main merged")
    assert mg.main(["main", "--repo", str(repo)]) == 2, "merged already"


def test_it_refuses_a_checkout_with_changes_and_a_branch_merged_already(repo):
    (repo / "pkg" / "db.py").write_text('NAME = "other"\n')
    with pytest.raises(mg.Refused, match="not committed"):
        mg.merge(repo, "main", rows=[ROW], also=ALSO)
    _git(repo, "checkout", "-q", "--", "pkg/db.py")
    mg.merge(repo, "main", rows=[ROW], also=ALSO)
    _commit(repo, "merged")
    with pytest.raises(mg.Refused, match="merged already"):
        mg.merge(repo, "main", rows=[ROW], also=ALSO)


def test_a_move_that_does_not_hold_on_main_stops_the_merge_in_words(repo):
    """main made the moved function reach a name that stays: the mover
    refuses there, and nothing is changed here."""
    _git(repo, "checkout", "-q", "main")
    web = repo / "pkg" / "web.py"
    web.write_text(web.read_text().replace("    said = _helper(name) + '!'", "    said = _helper(name) + str(app)"))
    _commit(repo, "main: the card reaches the app")
    _git(repo, "checkout", "-q", "layout")
    head = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(mg.Refused, match="may not be made on"):
        mg.merge(repo, "main", rows=[{**ROW, "stay": ["app"]}], also=ALSO)
    assert _git(repo, "rev-parse", "HEAD") == head and _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "worktree", "list").count("\n") == 0


def test_a_manifest_that_gained_a_root_re_makes_the_move_as_one_run_would(repo):
    """The mover alone appends a definition moved later at the end of the
    target; one run puts it in the source's order — and one run is what a
    merge makes on main. Re-made, this checkout is what one run gives."""
    wider = {**ROW, "roots": ["card", "unrelated"]}
    got = mg.remade(repo, "main~1", old_rows=[ROW], new_rows=[wider], also=ALSO)
    assert got["conflicts"] == []
    base = _git(repo, "rev-parse", "main~1")
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as t:
        once, _ = mg.moved(repo, base, [wider], Path(t), ALSO)
    assert _git(repo, "write-tree") == _git(repo, "rev-parse", once + "^{tree}"), "one run's tree, byte for byte"
    target = (repo / "pkg" / "target.py").read_text()
    assert target.index("def card(") < target.index("def unrelated("), "in the source's order"
    assert "def unrelated(" not in (repo / "pkg" / "web.py").read_text()
    assert mg.git("rev-parse", "-q", "--verify", "MERGE_HEAD", cwd=repo, ok=(0, 1))[0] == 1, "no merge: its own change"
