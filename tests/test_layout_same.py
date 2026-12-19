"""A MOVE CHANGES NO STATEMENT, counted (tools/layout_same.py;
docs/notes/architecture-layout.md, stage 6c). Held on the mover's own toy
package, moved by the mover itself: what the source held is what the source
and its target hold, the same syntax but for the module a name is reached
through and how an import is spelled — and a body changed on the way, a
statement lost, one added and a use re-pointed to a module that binds no such
name are each named."""
from __future__ import annotations

import pytest

from tests.test_layout_move import ROW, WEB, tree  # noqa: F401 — the toy package, as the mover's tests make it
from tools import layout_merge as mg
from tools import layout_move as lm
from tools import layout_same as same

ALSO = ("pkg", "tests")


@pytest.fixture
def moved(tree):  # noqa: F811
    assert lm.run(ROW, root=tree, also=ALSO)["moved"]
    return {p: (tree / p).read_text() for p in (ROW["source"], ROW["target"])}


def test_the_mover_s_own_move_changes_no_statement(moved):
    r = same.compare((ROW["source"], WEB), moved)
    assert r.holds, (r.changed, r.added, r.unbound)
    assert r.before == r.same > 5
    # and it had something to fold: what the source left behind reaches the card through the target
    assert r.reached >= 2 and "target." in moved[ROW["source"]]


def test_a_body_that_changed_on_the_way_is_named(moved):
    moved[ROW["target"]] = moved[ROW["target"]].replace("json.dumps(x) + str(_TTL)", "json.dumps(x) + str(_TTL + 1)")
    r = same.compare((ROW["source"], WEB), moved)
    assert not r.holds and r.changed == ["_helper"] and r.added == [f"{ROW['target']}:_helper"]


def test_a_statement_lost_and_one_added_are_named(moved):
    moved[ROW["source"]] = moved[ROW["source"]].replace("app_card = target.card\n", "")
    moved[ROW["target"]] += "\n\ndef extra():\n    return 1\n"
    r = same.compare((ROW["source"], WEB), moved)
    assert r.changed == ["app_card"] and r.added == [f"{ROW['target']}:extra"]


def test_a_use_re_pointed_to_a_module_that_binds_no_such_name_is_named(moved):
    """Two statements that read the same, and an AttributeError the first
    time the line runs: the fold alone would call them equal."""
    assert "target.card(name)" in moved[ROW["source"]]
    moved[ROW["target"]] = moved[ROW["target"]].replace("def card(", "def card_(")
    r = same.compare((ROW["source"], WEB), moved)
    assert "pkg.target.card" in r.unbound and not r.holds


def test_an_import_spelled_the_other_way_is_the_same_statement():
    before = "def f():\n    from ..store import db\n    return db.X\n"
    after = "def f():\n    from app.store import db\n    return db.X\n"
    assert same.compare(("app/node/w.py", before), {"app/node/w.py": after}).holds
    elsewhere = "def f():\n    from app.format import db\n    return db.X\n"
    assert same.compare(("app/node/w.py", before), {"app/node/w.py": elsewhere}).changed == ["f"]


def test_a_name_reached_through_a_module_that_is_not_of_the_move_is_not_folded():
    """`json.dumps` is not `dumps`: only the source and its targets fold."""
    before = "import json\n\ndef f():\n    return dumps(1)\n"
    after = "import json\n\ndef f():\n    return json.dumps(1)\n"
    assert not same.compare(("pkg/a.py", before), {"pkg/a.py": after}).holds


def test_the_command_reads_two_commits_and_the_rows(tree, moved, capsys):  # noqa: F811
    """`moved` is the tree after the move; the commit before it is made from
    the toy's own text, the targets come from the tree's rows."""
    source, target = tree / ROW["source"], tree / ROW["target"]
    after_source, after_target = source.read_text(), target.read_text()
    (tree / "tools").mkdir()
    (tree / "tools" / "layout_moves.toml").write_text(
        f'[[move]]\nname = "toy"\nsource = "{ROW["source"]}"\ntarget = "{ROW["target"]}"\nroots = ["card"]\n')
    mg.git("init", "-q", "-b", "main", cwd=tree)
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "t")):
        mg.git("config", key, value, cwd=tree)
    target.unlink()
    source.write_text(WEB)
    mg.git("add", "-A", cwd=tree)
    mg.git("commit", "-q", "-m", "before", cwd=tree)
    source.write_text(after_source)
    target.write_text(after_target)
    mg.git("add", "-A", cwd=tree)
    mg.git("commit", "-q", "-m", "after", cwd=tree)
    assert same.targets(ROW["source"], tree) == [ROW["target"]]
    assert same.main(["HEAD~1", "HEAD", ROW["source"]], root=tree) == 0
    assert "the same" in capsys.readouterr().out
    target.write_text(after_target.replace("str(_TTL)", "str(_TTL * 2)"))
    mg.git("commit", "-q", "-am", "a hand", cwd=tree)
    assert same.main(["HEAD~2", "HEAD", ROW["source"]], root=tree) == 1
    assert "not the statement it was" in capsys.readouterr().out


def test_the_worker_s_targets_are_its_ten_parts():
    parts = same.targets("app/node/worker.py")
    assert len(parts) >= 10 and all(p.startswith("app/node/worker_") for p in parts)
