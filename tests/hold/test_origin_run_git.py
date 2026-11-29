"""A git origin's run (app/hold/origin_run.py, 09 §9.17 `git-commits`): the
Codex names the first commit, the run held now is the newest landed run that
DESCENDS from the last snapshot's, and a rewritten history is refused."""
import os
import shutil
from types import SimpleNamespace

import pytest

from app.acquire import git as acquire_git
from app.acquire.spec import RemoteFile
from app.hold import origin_run
from app.hold.codex import CodexError
from app.plugins.git import tree
from tests.test_git_plugin import _commit, _landed, _Server


def _codex(first: str):
    spec = {"delta": {"mode": "git-commits", "subdir": None},
            "files": [{"rel_path": first, "size": None, "checksum": None}]}
    return SimpleNamespace(plugin="git", origin=SimpleNamespace(spec=spec))


def _layout(tmp_path):
    """<root>/<name>/origin is the corpus, as collections.origin_dir lays it."""
    corpus, commits = _landed(tmp_path)
    root = tmp_path / "collections"
    (root / "c").mkdir(parents=True)
    shutil.move(str(corpus), str(root / "c" / "origin"))
    return root, commits


def _land(tmp_path, root, sha):
    server = _Server(tmp_path / "origin")
    acquire_git.GitUnits(client_factory=server.factory).fetch(
        None, RemoteFile(rel_path=tree.mark_path(sha), remote="https://github.com/o/r#master"),
        root / "c" / "origin" / tree.mark_path(sha))
    server.httpd.shutdown()


def test_a_git_codex_is_git_and_names_its_first_commit(tmp_path):
    c = _codex("a" * 40)
    assert origin_run.is_git(c) and not origin_run.is_dated(c)
    assert origin_run.git_codex_run(c) == "a" * 40
    assert origin_run.run_of(c, None) == "a" * 40
    assert origin_run.run_of(c, SimpleNamespace(origin_run="b" * 40)) == "b" * 40


def test_the_run_held_is_the_newest_landed_descendant(tmp_path):
    root, commits = _layout(tmp_path)
    assert origin_run.current_run(root, "c", _codex(commits[-1])) == commits[-1]
    third = _commit(tmp_path / "origin", {"NEWS.md": "# News\n"}, "News\n", 1_700_172_800)
    _land(tmp_path, root, third)
    os.utime(root / "c" / "origin" / tree.mark_path(third), ns=(2**62, 2**62))
    assert origin_run.current_run(root, "c", _codex(commits[-1])) == third


def test_a_landed_run_off_the_history_is_refused(tmp_path, monkeypatch):
    root, commits = _layout(tmp_path)
    # the snapshot's run is the second commit; the newest landed is the first
    # (an older commit: not a descendant), as after a force-push
    mark = root / "c" / "origin" / tree.mark_path(commits[0])
    mark.write_text('{"commit":"%s","ref":"master","tags":{},"lfs_missing":[]}' % commits[0])
    os.utime(mark, ns=(2**62, 2**62))
    with pytest.raises(CodexError, match="does not descend"):
        origin_run.current_run(root, "c", _codex(commits[-1]))


def test_the_newest_snapshots_run_is_the_base(tmp_path, monkeypatch):
    root, commits = _layout(tmp_path)
    (root / "c" / "shard" / "snapshots").mkdir(parents=True)
    snap = root / "c" / "shard" / "snapshots" / "2026-11.json"
    snap.write_text("{}")
    monkeypatch.setattr(origin_run, "snapshot_run", lambda p: commits[-1])
    assert origin_run.current_run(root, "c", _codex(commits[0])) == commits[-1]


def test_the_louise_recipe_gives_a_git_codex_naming_its_first_commit():
    """docs/notes/louise-git-recipe.toml.txt, its two values filled, makes an
    origin block whose first run is the commit (template._origin)."""
    import tomllib
    from pathlib import Path

    from app.hold import template
    from app.plugins.git import SOURCE
    text = (Path(__file__).resolve().parents[2] / "docs/notes/louise-git-recipe.toml.txt").read_text()
    recipe = tomllib.loads(text.replace("<FIRST_COMMIT>", "c" * 40).replace("<TERMS_SHA256>", "0" * 64))
    origin = template._origin(SOURCE, recipe)
    c = SimpleNamespace(plugin="git", origin=origin)
    assert origin_run.is_git(c) and origin_run.git_codex_run(c) == "c" * 40
    assert origin.spec["url"] == "https://github.com/sourstar/project-louise"
    assert recipe["license"]["class"] == "yellow" and "space" not in recipe
