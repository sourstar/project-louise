"""THE MOVER (tools/layout_move.py; docs/notes/architecture-layout.md §10):
definitions moved from one module to another with what they use, every use
re-pointed, and the whole thing re-runnable. Held here on a small package:
the scope rules it applies are Python's, the moved package still answers
what it answered, and a run after a merge replaces in place."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import textwrap

import pytest

from tools import layout_move as lm

WEB = '''\
"""The page."""
from __future__ import annotations

import json
import os
from . import db, config as cfg

app = object()

#: how long a card is kept
_TTL = 30
_cache: dict = {}


def _helper(x):
    from . import db as local_db
    return json.dumps(x) + str(_TTL) + local_db.NAME


# what the card says
def card(name, _TTL=1):
    said = _helper(name)
    return _cache.setdefault(name, said)


def unrelated():
    return os.getcwd() and cfg.X


def page(name):
    _TTL = 5                                    # a local of the same name
    return card(name), _helper(name), _TTL


def other_page():
    return [card(n) for n in ("a",)], (lambda _helper: _helper)(1), [_cache for _cache in (1, 2)]


app_card = card
'''

OTHER = '''\
from . import web


def both():
    return web.card("b"), web.unrelated()
'''

DEEP = '''\
def deep():
    from .. import web
    return web.card("d")
'''

TEST = '''\
from pkg import web
from pkg.web import card, unrelated
import pkg.web as web_again


def test_it(monkeypatch):
    monkeypatch.setattr(web, "_helper", lambda x: "h")      # web._helper is what the card calls
    monkeypatch.setattr("pkg.web._TTL", 1)
    web._cache.clear()
    assert web.card("x") == "h" and card and unrelated and web.unrelated() and web_again.card
    assert getattr(web, "card") and "web.card(" in "a pattern: web.card("


def local():
    from pkg import web as w
    return w.card("l")
'''

ONLY = '''\
from pkg import web


def target():
    return web.card("o")
'''

ROW = {"name": "toy", "source": "pkg/web.py", "target": "pkg/target.py", "roots": ["card"],
       "doc": "What a card says."}


@pytest.fixture
def tree(tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "sub").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "sub" / "__init__.py").write_text("")
    (pkg / "db.py").write_text('NAME = "db"\n')
    (pkg / "config.py").write_text("X = 1\n")
    (pkg / "web.py").write_text(WEB)
    (pkg / "other.py").write_text(OTHER)
    (pkg / "sub" / "deep.py").write_text(DEEP)
    (tmp_path / "tests" / "test_toy.py").write_text(TEST)
    (tmp_path / "tests" / "test_only.py").write_text(ONLY)
    return tmp_path


def _run(tree, row=None, **more):
    return lm.run(row or ROW, tree, also=("pkg", "tests"), **more)


def _answers(tree) -> str:
    code = ("from pkg import web, other; from pkg.sub import deep; "
            "print(web.page('a'), web.other_page(), other.both()[0], deep.deep(), web.app_card('z'))")
    got = subprocess.run([sys.executable, "-c", code], cwd=tree, capture_output=True, text=True)
    assert got.returncode == 0, got.stderr
    return got.stdout


def test_the_moved_package_answers_what_it_answered(tree):
    before = _answers(tree)
    out = _run(tree)
    assert out["moved"] == ["_TTL", "_cache", "_helper", "card"], "the root and what it uses, nothing else"
    assert _answers(tree) == before
    target = (tree / "pkg" / "target.py").read_text()
    assert target.startswith('"""What a card says."""\nfrom __future__ import annotations\n\nimport json\n')
    assert "import os" not in target and "config" not in target, "an import is carried only where the moved code names it"
    assert "#: how long a card is kept\n_TTL = 30\n_cache: dict = {}\n" in target, "the comment above, and what stood together"
    assert "# what the card says\ndef card(name, _TTL=1):" in target
    web = (tree / "pkg" / "web.py").read_text()
    assert "def card" not in web and "_TTL = 30" not in web and "from . import target\n" in web
    assert "    _TTL = 5 " in web and "return target.card(name), target._helper(name), _TTL" in web, \
        "a local of the same name is the function's"
    assert "(lambda _helper: _helper)(1), [_cache for _cache in (1, 2)]" in web, "a parameter and a comprehension's own"
    assert "app_card = target.card" in web


def test_every_other_file_is_re_pointed(tree):
    _run(tree)
    other = (tree / "pkg" / "other.py").read_text()
    assert other.startswith("from . import web\nfrom . import target\n") and "target.card(\"b\"), web.unrelated()" in other
    deep = (tree / "pkg" / "sub" / "deep.py").read_text()
    assert deep == "def deep():\n    from .. import target\n    return target.card(\"d\")\n", \
        "inside the one function that imported the source for it: the target's import in its place"
    t = (tree / "tests" / "test_toy.py").read_text()
    assert "from pkg import web\nfrom pkg import target\n" in t
    assert "from pkg.web import unrelated\nfrom pkg.target import card\n" in t
    assert 'monkeypatch.setattr(target, "_helper", lambda x: "h")      # target._helper is what the card calls' in t
    assert 'monkeypatch.setattr("pkg.target._TTL", 1)' in t and "target._cache.clear()" in t
    assert 'target.card("x") == "h"' in t and "web.unrelated()" in t and "web_again.card" not in t
    assert 'getattr(target, "card") and "target.card(" in "a pattern: target.card("' in t
    assert "def local():\n    from pkg import target\n    return target.card(\"l\")" in t
    only = (tree / "tests" / "test_only.py").read_text()
    assert only.startswith("from pkg import target as target_mod\n") and "from pkg import web" not in only, \
        "in the source's place where nothing else of it is used — and under another word where the file has that one"
    assert "return target_mod.card(\"o\")" in only
    for f in ("pkg/other.py", "pkg/sub/deep.py", "tests/test_toy.py", "tests/test_only.py"):
        ast.parse((tree / f).read_text())


def test_a_file_that_names_a_moved_name_only_to_patch_it_is_re_pointed(tree):
    """`monkeypatch.setattr(web, "_helper", …)` and no `web._helper` anywhere
    in the file: the test that replaced the function the card calls would go
    on replacing a name the source no longer has (found on the creation
    helpers: an AttributeError in six tests)."""
    (tree / "tests" / "test_patch.py").write_text(textwrap.dedent('''\
        from pkg import web


        def test_it(monkeypatch):
            monkeypatch.setattr(web, "_helper", lambda x: "h")
            assert web.unrelated()
        '''))
    _run(tree)
    got = (tree / "tests" / "test_patch.py").read_text()
    assert 'monkeypatch.setattr(target, "_helper", lambda x: "h")' in got
    assert "from pkg import web\nfrom pkg import target\n" in got and "web.unrelated()" in got


def test_an_import_of_the_source_nothing_uses_any_more_goes(tree):
    """An import left behind unused is still an import — the layers check
    counts it, and it was the upward one the move was for. One name of
    several is taken out of its statement; where the function still uses the
    source for something else, the import stays and the target's stands
    beside it."""
    (tree / "pkg" / "jobs.py").write_text(textwrap.dedent('''\
        def one():
            from . import db, web
            return web.card("a") + db.NAME


        def two():
            from . import web
            return web.card("b"), web.unrelated()


        def three():
            import pkg.web as w
            return w.card("c")
        '''))
    _run(tree)
    jobs = (tree / "pkg" / "jobs.py").read_text()
    assert "def one():\n    from . import db\n    from . import target\n    return target.card(\"a\") + db.NAME" in jobs
    assert ("def two():\n    from . import web\n    from . import target\n"
            "    return target.card(\"b\"), web.unrelated()") in jobs
    assert "def three():\n    import pkg.target as target\n    return target.card(\"c\")" in jobs
    got = subprocess.run([sys.executable, "-c", "from pkg import jobs; print(jobs.one(), jobs.two()[0], jobs.three())"],
                         cwd=tree, capture_output=True, text=True)
    assert got.returncode == 0 and got.stdout.count("db") >= 3, got.stderr


def test_a_name_the_source_already_left_unbound_is_said_and_a_new_one_refuses(tree):
    """An annotation never evaluated names a word the module never imported:
    it was so before the move, in the source or carried with a moved
    function, and is not the move's doing. A name the MOVE leaves unbound
    still refuses (`test_what_does_not_hold_together_is_not_written`)."""
    web = tree / "pkg" / "web.py"
    web.write_text(web.read_text().replace("def unrelated():", "def unrelated() -> Any:")
                   .replace("def _helper(x):", "def _helper(x: Mapping):"))
    out = _run(tree)
    assert out["unbound_before"] == ["Any", "Mapping"]
    assert "def _helper(x: Mapping):" in (tree / "pkg" / "target.py").read_text()
    assert _answers(tree)


def test_run_again_it_moves_nothing(tree):
    _run(tree)
    before = {p: p.read_text() for p in tree.rglob("*.py")}
    out = _run(tree)
    assert out["moved"] == [] and "nothing to move" in out["says"]
    assert {p: p.read_text() for p in tree.rglob("*.py")} == before


def test_after_a_merge_brought_one_back_it_replaces_it_where_it_lies(tree):
    """`main` changed a moved function in the source: the merge puts it back
    there. The run moves it again, in the place of the target's copy, and
    says which it replaced."""
    _run(tree)
    web = tree / "pkg" / "web.py"
    web.write_text(web.read_text() + textwrap.dedent('''

        def card(name, _TTL=1):
            return "from main: " + _helper(name)


        def card_too(name):
            return card(name) + target._helper(name)
        '''))
    out = _run(tree, {**ROW, "roots": ["card", "card_too"]})
    assert out["replaced"] == ["card"] and out["moved"] == ["card", "card_too"]
    target = (tree / "pkg" / "target.py").read_text()
    assert target.count("def card(") == 1 and 'return "from main: " + _helper(name)' in target
    assert "return card(name) + _helper(name)" in target and "import target" not in target, \
        "inside the target a moved name is its own again"
    assert target.index("def _helper") < target.index("def card(") < target.index("def card_too"), \
        "replaced where it lay, the new one after"
    assert "def card" not in web.read_text()
    assert "from main: " in _answers(tree)


def test_what_named_a_moved_name_through_the_source_since_is_re_pointed_by_a_run_again(tree):
    """After the move `main` adds a test that says `web.card`, and a function
    to the source that calls `card`: merged, both name what the source no
    longer has. A run again moves nothing and re-points them."""
    _run(tree)
    (tree / "tests" / "test_since.py").write_text("from pkg import web\n\n\ndef test_since():\n    assert web.card('s')\n")
    web = tree / "pkg" / "web.py"
    web.write_text(web.read_text() + "\n\ndef since(name):\n    return card(name)\n")
    out = _run(tree)
    assert out["moved"] == [] and "re-pointed" in out["says"] and out["rewritten"] == ["tests/test_since.py"]
    assert "from pkg import target\n\n\ndef test_since():\n    assert target.card('s')" in \
        (tree / "tests" / "test_since.py").read_text()
    text = web.read_text()
    assert "def since(name):\n    return target.card(name)" in text and text.count("from . import target\n") == 1
    assert "nothing to move —" in _run(tree)["says"]


def test_what_the_target_was_given_since_is_not_a_moved_name(tree):
    """After the move the target gains a function of its own, never the
    source's (the card's `card`, written in app/node/collection_card.py). A run
    again re-points what the roots reach, as before, and leaves alone a text
    that says `web.<that name>`: it never meant the target's."""
    _run(tree)
    target = tree / "pkg" / "target.py"
    target.write_text(target.read_text() + "\n\ndef whole(key):\n    return card(key)\n")
    told = tree / "tests" / "test_told.py"
    told.write_text('SAID = "a toy of another package: web.whole(1), and web.card(2)"\n')
    again = _run(tree)
    assert told.read_text() == 'SAID = "a toy of another package: web.whole(1), and target.card(2)"\n'
    assert again["rewritten"] == ["tests/test_told.py"]


def test_the_tables_two_spellings_of_a_function_are_re_pointed_and_nothing_else_of_them(tree):
    """`pkg/web.py:name` (a call site, as the doors' tables and the structural
    tests list one) and `pkg.web:name` (a function to call, as the tables of
    files and references name one): of a moved name they follow it, in a table
    and in a test's list; of a name that stays, and a path alone, nothing."""
    table = tree / "pkg" / "table.toml"
    table.write_text('at = ["pkg/web.py:card", "pkg/web.py:page", "pkg/web.py:_helper: json.dumps(x)"]\n'
                     'how = "pkg.web:card"\nfile = "pkg/web.py"\nwords = "what web.card says"\n')
    listed = tree / "tests" / "test_listed.py"
    listed.write_text('ASKED = {"pkg/web.py:card", "pkg/web.py:unrelated", "subpkg/web.py:card"}\n')
    got = _run(tree)
    assert table.read_text() == ('at = ["pkg/target.py:card", "pkg/web.py:page", "pkg/target.py:_helper: json.dumps(x)"]\n'
                                 'how = "pkg.target:card"\nfile = "pkg/web.py"\nwords = "what web.card says"\n')
    assert listed.read_text() == 'ASKED = {"pkg/target.py:card", "pkg/web.py:unrelated", "subpkg/web.py:card"}\n'
    assert {"pkg/table.toml", "tests/test_listed.py"} <= set(got["rewritten"])
    assert got["tables"] == ["pkg/table.toml: web.card"], "its words are a hand's: named"
    # written since, by a merge: a run again re-points them
    listed.write_text('ASKED = {"pkg/web.py:card"}\n')
    again = _run(tree)
    assert again["rewritten"] == ["tests/test_listed.py"] and "target.py:card" in listed.read_text()


def test_the_bare_spelling_of_the_stage_tables_follows_too(tree):
    """`web:name`, the module under its package: how the tables of the stages
    and of the manifest's queries name a runner or a statement
    (tools/stages.py). Of a moved name it follows; `sub.web:card` is another
    module's, and `pkg.web:card` is the dotted spelling, re-pointed once."""
    top = "app"                 # the bare spelling is the module's name under THIS package: the toy is renamed to it
    row = {**ROW, "source": f"{top}/web.py", "target": f"{top}/target.py"}
    (tree / "pkg").rename(tree / top)
    for f in (tree / "tests").glob("*.py"):
        f.write_text(f.read_text().replace("pkg", top))
    table = tree / top / "stages.toml"
    table.write_text('runs = "web:card"\nclear = ["unit web:card handed", "follows web:page"]\n'
                     f'other = "sub.web:card"\nhow = "{top}.web:card"\n')
    got = lm.run(row, tree, also=(top, "tests"))
    assert table.read_text() == ('runs = "target:card"\nclear = ["unit target:card handed", "follows web:page"]\n'
                                 f'other = "sub.web:card"\nhow = "{top}.target:card"\n')
    assert f"{top}/stages.toml" in got["rewritten"]


def test_the_targets_import_stands_where_the_source_opens_not_after_a_late_one(tree):
    """A source with an import made late in the file, and a moved name used at
    its top level before it (the worker's `STAGES = {"rdf": stage_rdf, …}`,
    two thousand lines above its last import): the target's import goes with
    the imports the module opens with, or the module does not import."""
    web = tree / "pkg" / "web.py"
    web.write_text(web.read_text() + "\n\nTABLE = {\"card\": card}\n\nfrom . import config as late  # noqa: E402\n")
    _run(tree)
    text = web.read_text()
    assert text.index("from . import target") < text.index("TABLE = {\"card\": target.card}") < text.index("as late")
    assert "page('a')" not in _answers(tree) and _answers(tree)        # it imports, and answers


def test_a_file_that_reaches_the_source_through_a_name_it_never_imported_is_left_and_said(tree):
    """A test that takes the module from a fixture (`web, name = events`) and
    calls a moved name through it: there is no import to put the target's
    beside. The move goes on — a refusal would stop every merge of a `main`
    that holds such a file — and the file is named for a hand."""
    odd = tree / "tests" / "test_fixture.py"
    odd.write_text("def events():\n    from pkg import web\n    return web, 'n'\n\n\n"
                   "def test_it():\n    web, name = events()\n    assert web.card(name)\n")
    before = odd.read_text()
    got = _run(tree)
    assert got["by_hand"] and got["by_hand"][0].startswith("tests/test_fixture.py: names web.<moved> through a name")
    assert odd.read_text() == before, "left as it is"
    assert "target.card" in (tree / "tests" / "test_toy.py").read_text(), "and the rest of the move is made"


def test_a_script_s_check_of_the_source_s_file_follows_the_name(tree):
    """The deploy checks the tree it stages, one `grep -q` a line, and a check
    left on the file a definition moved out of stops it (the card's move left
    `_profile_held` looked for in app/surfaces/web.py, 2026-12-19). The line that looks
    for a moved name in the source's file looks in the target's; a name that
    stays, a moved name only in the line's comment, another file of that name
    and a path alone are left as they were — and a run again finds it done."""
    sh = tree / "pkg" / "deploy.sh"
    lines = ['grep -q "^def card(" "$ROOT/src.new/pkg/web.py"   # the card',
             'grep -q "^def page(" "$ROOT/src.new/pkg/web.py"   # what calls card',
             '! grep -q "_helper = None" "$ROOT/src.new/pkg/web.py"',
             'grep -q "^def card(" "$ROOT/src.new/subpkg/web.py"',
             'test -s "$ROOT/src.new/pkg/web.py"']
    sh.write_text("\n".join(lines) + "\n")
    got = _run(tree)
    assert sh.read_text().splitlines() == [
        'grep -q "^def card(" "$ROOT/src.new/pkg/target.py"   # the card',
        lines[1],
        '! grep -q "_helper = None" "$ROOT/src.new/pkg/target.py"',
        lines[3], lines[4]]
    assert "pkg/deploy.sh" in got["rewritten"]
    for n, line in enumerate(sh.read_text().splitlines()[:2]):
        check = line.replace('"$ROOT/src.new/', f'"{tree}/')
        assert subprocess.run(["bash", "-c", check]).returncode == 0, line
    assert _run(tree)["rewritten"] == []
    # written since, by a merge: a run again re-points it
    sh.write_text(lines[0] + "\n")
    assert _run(tree)["rewritten"] == ["pkg/deploy.sh"] and "pkg/target.py" in sh.read_text()


def test_a_script_s_check_follows_its_text_where_it_looks_for_no_name(tree):
    """Most of the deploy's checks look for words, not for a name: a comment's,
    a call made inside a function (five of the seven on the worker's file,
    2026-12-19 — the deploy would have stopped at its first stage). A check
    whose pattern is no longer in the source's file and is in the target's
    looks in the target's — asked of grep itself, as the deploy will ask. One
    still in the source stays, one in neither is left for the deploy's own
    test to name, and a pattern the shell would expand is not asked."""
    sh = tree / "pkg" / "deploy.sh"
    lines = ['grep -q "# what the card says" "$ROOT/src.new/pkg/web.py"   # a comment that went with it',
             "grep -q 'setdefault(name, said)' \"$ROOT/src.new/pkg/web.py\"",
             'grep -q "os.getcwd() and" "$ROOT/src.new/pkg/web.py"',
             'grep -q "in neither of the two" "$ROOT/src.new/pkg/web.py"',
             'test -s "$ROOT/src.new/pkg/db.py" && grep -qE "said = .helper\\(name\\)" "$ROOT/src.new/pkg/web.py"',
             'grep -q "said = .helper(name)$" "$ROOT/src.new/pkg/web.py"',
             'grep -q "setdefault(name, said)" "$ROOT/src.new/pkg/web.py.bak"']
    sh.write_text("\n".join(lines) + "\n")
    got = _run(tree)
    there = '"$ROOT/src.new/pkg/target.py"'
    assert sh.read_text().splitlines() == [
        f'grep -q "# what the card says" {there}   # a comment that went with it',
        f"grep -q 'setdefault(name, said)' {there}",
        lines[2], lines[3],
        f'test -s "$ROOT/src.new/pkg/db.py" && grep -qE "said = .helper\\(name\\)" {there}',
        lines[5], lines[6]]
    assert "pkg/deploy.sh" in got["rewritten"]
    for line in (sh.read_text().splitlines()[i] for i in (0, 1, 2, 4)):
        check = line.replace('"$ROOT/src.new/', f'"{tree}/')
        assert subprocess.run(["bash", "-c", check]).returncode == 0, line
    assert _run(tree)["rewritten"] == [], "a run again finds it done"
    # written since, by a merge, for the file the function was in: a run again re-points it
    sh.write_text(lines[1] + "\n")
    assert _run(tree)["rewritten"] == ["pkg/deploy.sh"] and there in sh.read_text()


def test_a_relative_import_of_the_name_alone_is_followed(tree):
    """`from ..web import card` inside a function, and nothing else of the
    page in the file: it says neither `web.card` nor `pkg.web`, and the
    reading that decides whether a file is worth parsing passed it by —
    app/bundles/genesis.py kept `from ..node.worker import
    vector_store_contended` after the classifiers left the worker, and the
    import failed when the function ran (2026-12-19)."""
    lazy = tree / "pkg" / "sub" / "lazy.py"
    lazy.write_text("def lazy():\n    from ..web import card\n    return card('z')\n")
    got = _run(tree)
    assert lazy.read_text() == "def lazy():\n    from ..target import card\n    return card('z')\n"
    assert "pkg/sub/lazy.py" in got["rewritten"]
    code = "from pkg.sub import lazy; print(lazy.lazy())"
    made = subprocess.run([sys.executable, "-c", code], cwd=tree, capture_output=True, text=True)
    assert made.returncode == 0, made.stderr


def test_prose_that_names_a_moved_name_says_where_it_is(tree):
    """The documents fix the code's vocabulary, and a note says `web.card`
    the way the code does. After the move it says `target.card` — in the
    documents and in the rules at the root; a name that stayed, a path (the
    modules' mover's) and another module's word are left."""
    (tree / "docs" / "notes").mkdir(parents=True)
    note = tree / "docs" / "notes" / "cards.md"
    note.write_text("The card is `web.card` (pkg/web.py), cached by `web._helper`; `pkg.web.card` to an\n"
                    "importer. `web.unrelated` reads the configuration, and `cobweb.card` is not ours.\n")
    rules = tree / "CLAUDE.md"
    rules.write_text("- the card comes from one function (`web.card`).\n")
    got = _run(tree)
    assert note.read_text() == (
        "The card is `target.card` (pkg/web.py), cached by `target._helper`; `pkg.target.card` to an\n"
        "importer. `web.unrelated` reads the configuration, and `cobweb.card` is not ours.\n")
    assert rules.read_text() == "- the card comes from one function (`target.card`).\n"
    assert {"docs/notes/cards.md", "CLAUDE.md"} <= set(got["rewritten"])
    assert _run(tree)["rewritten"] == [], "a run again finds it done"


CHILD = '''\
import subprocess, sys, textwrap


def script(path, arg):
    path.write_text(textwrap.dedent(f"""
        import json
        from pkg import web
        print(json.dumps({arg!r}), web.card({arg!r}), web.unrelated())
    """))
    return subprocess.run([sys.executable, str(path)], capture_output=True, text=True)


PLAIN = """
from pkg import web
print(web._helper("p"))
"""
NOT_CODE = "the card is web.card, cached"
ITS_OWN = """
from pkg import web, target
print(target.card("q"), web.card("q"))
"""
'''


def test_a_string_that_is_code_imports_what_its_words_now_name(tree):
    """A test writes a script and runs it in a process of its own. The words
    in the string follow the move like any string's; the script's own import
    is a line of the STRING, which no rewrite of the file's imports reaches —
    the child said `target.card` and had imported only `web` (a NameError in
    a thread of the child, and a test that failed on what it never reached:
    tests/test_index_maintainer_priority.py, 2026-12-19). In an f-string the
    import and the word lie in two pieces of it; in a plain one, in one."""
    (tree / "tests" / "test_child.py").write_text(CHILD)
    _run(tree)
    text = (tree / "tests" / "test_child.py").read_text()
    assert ("        from pkg import web, target\n"
            "        print(json.dumps({arg!r}), target.card({arg!r}), web.unrelated())") in text
    assert 'PLAIN = """\nfrom pkg import web, target\nprint(target._helper("p"))\n"""' in text
    assert 'NOT_CODE = "the card is target.card, cached"' in text
    assert 'from pkg import web, target\nprint(target.card("q"), target.card("q"))' in text, "one import, not two"
    # and the child runs: what the string says is what the package answers
    probe = ("import pathlib, sys; sys.path.insert(0, 'tests'); import test_child; "
             "got = test_child.script(pathlib.Path('child.py'), 'x'); print(got.returncode, got.stdout, got.stderr)")
    got = subprocess.run([sys.executable, "-c", probe], cwd=tree, capture_output=True, text=True,
                         env=dict(os.environ, PYTHONPATH=str(tree)))
    assert got.returncode == 0 and got.stdout.startswith('0 "x" '), (got.stdout, got.stderr)
    assert _run(tree)["rewritten"] == [], "a run again finds it done"
    # a string an earlier mover left half done — its words moved, its import not — is mended by a run again
    (tree / "tests" / "test_child.py").write_text(text.replace("from pkg import web, target\nprint(target._helper", "from pkg import web\nprint(target._helper"))
    assert _run(tree)["rewritten"] == ["tests/test_child.py"]
    assert (tree / "tests" / "test_child.py").read_text() == text


def test_a_template_s_comment_is_prose(tree, monkeypatch):
    """A page's template says in a comment which function gives a value
    (its module, a dot, a function); it follows like a note's sentence, and what is not
    the module's word is left."""
    monkeypatch.setattr(lm, "PROSE", (("docs", "*.md"), ("pkg", "*.html")))
    page = tree / "pkg" / "templates" / "card.html"
    page.parent.mkdir()
    page.write_text("{# the card's words (web.card), cached by web._helper; cobweb.card is another's #}\n<p>{{ card }}</p>\n")
    got = _run(tree)
    assert page.read_text() == ("{# the card's words (target.card), cached by target._helper; cobweb.card is another's #}\n"
                                "<p>{{ card }}</p>\n")
    assert "pkg/templates/card.html" in got["rewritten"]


def test_a_dry_run_writes_nothing(tree):
    before = {p: p.read_text() for p in tree.rglob("*.py")}
    out = _run(tree, dry_run=True)
    assert out["moved"] and len(out["rewritten"]) == 4
    assert {p: p.read_text() for p in tree.rglob("*.py")} == before and not (tree / "pkg" / "target.py").exists()


def test_into_another_package_the_relative_imports_are_written_for_it(tree):
    before = _answers(tree)
    _run(tree, {**ROW, "target": "pkg/sub/target.py"})
    target = (tree / "pkg" / "sub" / "target.py").read_text()
    assert "    from pkg import db as local_db\n" in target, "a function's own relative import"
    assert "from pkg.sub import target\n" in (tree / "pkg" / "web.py").read_text()
    assert _answers(tree) == before


@pytest.mark.parametrize("change, says", [
    (lambda w: w, "the closure reaches what must stay in pkg/web.py: _cache <- card"),
    (lambda w: w + "\n\ndef reset():\n    global _cache\n    _cache = {}\n",
     "reset .* rebinds _cache with `global`, and stays: add it to the roots"),
    (lambda w: w.replace("said = _helper(name)", "said = _helper(name) + __name__"),
     "card .* names __name__, which means another thing in pkg/target.py"),
])
def test_a_move_that_may_not_be_made_is_refused_and_nothing_is_written(tree, change, says):
    web = tree / "pkg" / "web.py"
    web.write_text(change(web.read_text()))
    before = {p: p.read_text() for p in tree.rglob("*.py")}
    row = {**ROW, "stay": ["_cache"]} if "closure" in says else ROW
    with pytest.raises(lm.Refused, match=says):
        _run(tree, row)
    assert {p: p.read_text() for p in tree.rglob("*.py")} == before


def test_what_does_not_hold_together_is_not_written(tree, monkeypatch):
    """The run's own check: a module that would name what nothing binds in it."""
    monkeypatch.setattr(lm, "write_source", lambda p, names=None: p.source.text.replace("import os\n", ""))
    before = {p: p.read_text() for p in tree.rglob("*.py")}
    with pytest.raises(lm.Refused, match=r"pkg/web.py: names os \(line \d+\), bound nowhere in it"):
        _run(tree)
    assert {p: p.read_text() for p in tree.rglob("*.py")} == before


SCOPES = '''\
import m
G = 1
H = 2


def f(a, G=G, *rest, **more):          # the default is the module's, the parameter the function's
    for H in a: pass
    with m.x() as K: pass
    try: pass
    except Exception as E: pass
    return G, H, K, E, rest, more


def g():
    global G
    G = 3
    def inner():
        return G, H                     # the module's: g gave G back with `global`
    return inner


def h():
    H = 0
    def inner():
        nonlocal H
        H = 1
        return [G for G in (1,)], (W := H), {K: H for K in ()}
    return inner, W if False else None


class C:
    G = 5
    def meth(self):
        return G                        # a class body binds for itself alone
    def other(self, H): return H


def k(x):
    match x:
        case {"a": G, **H}: return G, H
        case [G, *H]: return G, H
    import m as G
    return G
'''


def test_a_name_is_the_module_s_as_python_says():
    tree = ast.parse(SCOPES)
    got = sorted({(n.id, n.lineno) for n in lm.names_of_module(tree.body).module if n.id in ("G", "H", "K", "E", "W")})
    src = SCOPES.split("\n")

    def line(text: str) -> int:
        return next(i for i, s in enumerate(src, 1) if text in s)
    assert got == sorted([
        ("G", 2), ("H", 3),                                            # their own definitions
        ("G", line("def f(a, G=G")),                                    # the default
        ("G", line("    G = 3")),                                       # rebound by `global`
        ("G", line("return G, H                     # the module's")),
        ("H", line("return G, H                     # the module's")),
        ("W", line("return inner, W if False")),                        # bound in inner, read in h: the module's
        ("G", line("return G                        # a class body")),
    ])


def test_the_moves_of_the_layout_read_and_name_what_is_there():
    """tools/layout_moves.toml: every row names a source that exists and a
    root the source or the target defines — a root that is nowhere is a
    move that silently does nothing."""
    rows = lm.rows()
    assert rows, "no move is declared"
    assert list(rows)[-1] == "packages" and rows["packages"]["kind"] == "modules", (
        "the modules into their packages is the last row: the rows before it name files as `main` has them")
    for name, r in rows.items():
        if r.get("kind") == "modules":
            continue
        r = lm.here(r, lm.ROOT)                 # where the two files are on this tree
        src = lm.Module(lm.ROOT / r["source"])
        target = lm.ROOT / r["target"]
        there = set(src.defined()) | (set(lm.Module(target).defined()) if target.exists() else set())
        assert not [x for x in r["roots"] if x not in there], name
