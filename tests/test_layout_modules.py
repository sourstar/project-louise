"""THE MODULES DIRECTLY UNDER app/ INTO THEIR PACKAGES (tools/layout_modules.py;
docs/notes/architecture-layout.md, stage 6c) — the mover on a toy tree, with
each spelling an import has in this code, and the real tree held to its table.

What the move must keep, and each has a test: an import of several names is
split by where each went; a moved module's own relative imports are spelled
from the package it is in now; a string the tests reach a module by follows;
a COMMAND does not (`python -m app.worker` is what the node's containers and
its cron lines say), and the old name still gives the module — one object,
its own spec, and `-m` running it as `__main__`.

And what the move must NOT take for a module (2026-12-19, the node's deploy
stopped on the first): a method of the TrueNAS middleware that is spelled
like one (`c.call("app.config", APP)`), the web server's target
(`app.api:app`), and the files whose bytes are an engine's identity or a
model file."""
from __future__ import annotations

import ast
import io
import re
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

from tools import layout_modules as lm

REPO = Path(__file__).resolve().parents[1]
MOVED = {"db": "store.db", "config": "store.config", "worker": "node.worker", "reading": "ask.reading"}

LAYOUT = '''[[layer]]
name = "node"
members = [
    "worker",
]

[[layer]]
name = "ask"
members = ["ask", "reading"]

[[layer]]
name = "hold"
members = ["hold"]

[[layer]]
name = "store"
members = [
    # the manifest
    "db", "config",
]

[debt]
upward = [
    # store -> hold: 1
    "db -> hold.codex",
    "hold.codex -> worker",
]
'''

FILES = {
    "app/db.py": ("from . import config\nfrom .hold import codex\n\n\ndef connect():\n"
                  "    return config.ROOT, codex.ID\n"),
    "app/config.py": 'ROOT = "r"\n',
    "app/worker.py": ('"""The rounds. See app/db.py and app.db.connect."""\n'
                      "import sys\n\nfrom . import db, config, hold\nfrom .db import connect as c\n"
                      "from .hold.codex import ID\n\n\n"
                      "def main():\n    from app import reading\n"
                      "    print('worker', c(), ID, reading.WHAT, sys.argv[1:], __name__)\n\n\n"
                      'if __name__ == "__main__":\n    main()\n'),
    "app/reading.py": "from . import (db,  # the manifest\n               config)\nWHAT = 'reads'\n",
    "app/hold/__init__.py": "",
    "app/hold/codex.py": "from .. import config\nID = 'id' if config.ROOT else ''\n",
    "app/hold/check.py": "from .. import config\nfrom ..db import connect  # noqa: F401\n",
    "app/ask/__init__.py": "",
    "app/layout.toml": LAYOUT,
    "app/table.toml": ('runs = "worker:main"\ncalls = "app.db:connect"\nfile = "app/db.py:connect: the call"\n'
                       '[a]\nwriter = "db"\nkind = "config"\n[b]\nwriter = "hold.codex"\n'),
    "tests/test_x.py": ("import app.config\nfrom pathlib import Path\n\nfrom app import db, hold, worker\n"
                        "from app.db import connect\n\nROOT = Path(__file__).parent.parent\nAPP = ROOT / 'app'\n\n\n"
                        "def test_it(monkeypatch):\n"
                        '    monkeypatch.setattr("app.db.connect", lambda: 1)\n'
                        '    assert (ROOT / "app" / "db.py").is_file() and (APP / "worker.py").is_file()\n'
                        "    assert app.config.ROOT == 'r' and hold and worker and connect and db\n"
                        '    cmd = [sys.executable, "-m", "app.worker"]\n'
                        '    assert label(["python3", "-m", "app.worker"]) == "app.worker"\n'
                        '    said = f"run python -m app.worker, see {db.__name__} in app/db.py"\n'
                        '    static = Path(db.__file__).parent / "static"\n'
                        "    root = Path(worker.__file__).resolve().parents[1]\n"
                        "    mine = Path(hold.__file__).parent, Path(db.__file__).read_text()\n"
                        '    target = ("uvicorn", "app.reading:app")\n'),
    # a script that speaks to the TrueNAS middleware, and the test that plays the middleware to it:
    # `app.config` is the apps service's method there
    "deploy/set_x.py": ('"""Sets a limit (app/config.py names it)."""\n'
                        "from truenas_api_client import Client\n\nAPP = 'x'\n"
                        "with Client() as c:\n"
                        '    cfg = c.call("app.config", APP)     # app.config: the method\n'
                        '    c.call("app.update", APP, cfg)\n'),
    "tests/test_set_x.py": ("import sys\nimport types\n\nfrom app import config\n\n\n"
                            "def test_it(monkeypatch):\n    calls = []\n"
                            "    monkeypatch.setitem(sys.modules, 'truenas_api_client', types.SimpleNamespace())\n"
                            '    assert config and calls in ([], ["app.config", "app.update"])\n'),
    # bytes that are an engine's identity, and a model file
    "deploy/vega/vega_wrapper.py": ('"""Reads the card as app/db.py does (app.db.connect)."""\n'
                                    "from app.hold import codex\n"),
    "deploy/vega/stage/models/m.yaml": "# its budget: app/config.py\nname: m\n",
    "docs/n.md": "`app/db.py` holds it; run `python -m app.worker`, or `app.worker.main`.\n",
    "deploy/x.sh": 'grep -q "^def connect(" "$SRC/app/db.py"\ndocker exec w python -m app.worker\n',
}


@pytest.fixture
def tree(tmp_path):
    for name, text in FILES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (tmp_path / "tools").mkdir()
    # the package root is the real one: the finder under test
    (tmp_path / "app" / "__init__.py").write_text((REPO / "app" / "__init__.py").read_text(encoding="utf-8"))
    (tmp_path / "app" / "_moved.py").write_text(
        lm.table_text({}, (REPO / "app" / "_moved.py").read_text(encoding="utf-8")))
    return tmp_path


def _moved(tree):
    out = lm.run(tree, moved=dict(MOVED))
    (tree / "app" / "_moved.py").write_text(
        lm.table_text(MOVED, (tree / "app" / "_moved.py").read_text(encoding="utf-8")))
    return out


def _python(tree, *args):
    return subprocess.run([sys.executable, *args], cwd=tree, capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": str(tree), "PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"})


def test_each_module_goes_to_the_package_of_its_layer(tree):
    out = _moved(tree)
    assert out["moved"] == ["config", "db", "reading", "worker"]
    for old, new in MOVED.items():
        assert not (tree / "app" / f"{old}.py").exists()
        assert (tree / "app" / (new.replace(".", "/") + ".py")).is_file()
    assert (tree / "app/store/__init__.py").is_file() and (tree / "app/node/__init__.py").is_file()
    assert (tree / "app/ask/__init__.py").read_text() == "", "a package that was there keeps its own"
    assert out["left"] == []


def test_a_moved_modules_own_imports_are_spelled_from_where_it_is_now(tree):
    _moved(tree)
    assert (tree / "app/store/db.py").read_text().startswith("from . import config\nfrom ..hold import codex\n")
    worker = (tree / "app/node/worker.py").read_text()
    assert "from ..store import db, config\nfrom .. import hold\nfrom ..store.db import connect as c\n" in worker
    assert "from ..hold.codex import ID\n" in worker
    assert "    from app.ask import reading\n" in worker, "an import inside a function, at its indentation"
    assert worker.startswith('"""The rounds. See app/store/db.py and app.store.db.connect."""')
    # a comment inside the statement is kept, above it
    assert (tree / "app/ask/reading.py").read_text().startswith(
        "# the manifest\nfrom ..store import db, config\nWHAT = 'reads'\n")


def test_what_named_a_moved_module_from_a_package_follows(tree):
    _moved(tree)
    assert (tree / "app/hold/check.py").read_text() == (
        "from ..store import config\nfrom ..store.db import connect  # noqa: F401\n")
    assert (tree / "app/hold/codex.py").read_text().startswith("from ..store import config\n")


def test_a_test_follows_by_import_by_string_and_by_path_and_a_command_stays(tree):
    _moved(tree)
    text = (tree / "tests/test_x.py").read_text()
    assert text.startswith("import app.store.config\n")
    assert "from app.store import db\nfrom app import hold\nfrom app.node import worker\n" in text
    assert "from app.store.db import connect\n" in text
    assert 'monkeypatch.setattr("app.store.db.connect", lambda: 1)' in text
    assert '(ROOT / "app" / "store" / "db.py").is_file() and (APP / "node" / "worker.py").is_file()' in text
    assert "app.store.config.ROOT == 'r'" in text
    assert '[sys.executable, "-m", "app.worker"]' in text, "a name after -m is a command"
    assert 'label(["python3", "-m", "app.worker"]) == "app.worker"' in text, "and the same name said beside it"
    assert 'f"run python -m app.worker, see {db.__name__} in app/store/db.py"' in text


def test_a_folder_reached_from_a_moved_modules_file_is_still_that_folder(tree):
    """`Path(web.__file__).parent / "static"` meant app/ (the suite's first
    run on the moved tree: tests/test_library_compact_card.py looked for
    app/surfaces/static). One step further up, once: a run again leaves it."""
    _moved(tree)
    text = (tree / "tests/test_x.py").read_text()
    assert '    static = Path(db.__file__).parents[1] / "static"\n' in text
    assert "    root = Path(worker.__file__).resolve().parents[2]\n" in text
    assert "    mine = Path(hold.__file__).parent, Path(db.__file__).read_text()\n" in text, \
        "a package that did not move, and the module's own file"
    lm.run(tree, moved=dict(MOVED))
    assert (tree / "tests/test_x.py").read_text() == text


def test_a_function_keyed_as_the_tables_key_it_follows_in_the_tests_that_do(tree, monkeypatch):
    """`"db:connect"` in a test of the tables; in any other file the same
    shape is a leg's name or a layer's rule (`"fts:en"`), and stays."""
    (tree / "tests/test_keys.py").write_text('KEYS = {"db:connect": 1, "worker:Loop.run:result": 2, "db:x-y": 3}\n')
    (tree / "tests/test_legs.py").write_text('LEG = "db:connect"\n')
    monkeypatch.setattr(lm, "BARE_STRINGS", ("tests/test_keys.py",))
    _moved(tree)
    assert (tree / "tests/test_keys.py").read_text() == (
        'KEYS = {"store.db:connect": 1, "node.worker:Loop.run:result": 2, "db:x-y": 3}\n')
    assert (tree / "tests/test_legs.py").read_text() == 'LEG = "db:connect"\n'
    lm.run(tree, moved=dict(MOVED))
    assert '"store.db:connect"' in (tree / "tests/test_keys.py").read_text()


def test_a_file_whose_strings_are_about_another_tree_keeps_them(tree, monkeypatch):
    """tests/test_git_plugin.py builds a toy repository with an `app/db.py`
    of its own: its imports follow, its strings and comments do not."""
    monkeypatch.setattr(lm, "STRINGS_STAY", ("tests/test_x.py",))
    _moved(tree)
    text = (tree / "tests/test_x.py").read_text()
    assert "from app.store.db import connect\n" in text
    assert 'monkeypatch.setattr("app.db.connect", lambda: 1)' in text and '(ROOT / "app" / "db.py")' in text
    assert lm.left(tree, MOVED) == []


def test_a_method_of_the_middleware_spelled_like_a_module_stays(tree):
    """`c.call("app.config", APP)`: the host's apps service. A file that
    names the middleware's client has its imports and the files it names
    re-pointed, and no dotted name of its strings or comments."""
    _moved(tree)
    script = (tree / "deploy/set_x.py").read_text()
    assert script.startswith('"""Sets a limit (app/store/config.py names it)."""\n'), "the file's path follows"
    assert 'cfg = c.call("app.config", APP)     # app.config: the method\n' in script
    double = (tree / "tests/test_set_x.py").read_text()
    assert "from app.store import config\n" in double, "its imports follow"
    assert 'calls in ([], ["app.config", "app.update"])' in double
    assert lm.left(tree, MOVED) == []
    assert lm.run(tree, moved=dict(MOVED))["rewritten"] == []


def test_without_the_client_named_the_same_string_is_a_module(tree):
    """The rule is the file's, not the string's: what tells the two apart is
    that the file speaks to the middleware."""
    (tree / "tests/test_set_x.py").write_text(
        (tree / "tests/test_set_x.py").read_text().replace("truenas_api_client", "another_client"))
    _moved(tree)
    assert 'calls in ([], ["app.store.config", "app.update"])' in (tree / "tests/test_set_x.py").read_text()


def test_the_web_servers_target_is_a_command_and_stays(tree):
    """`app.api:app` is what the web container's command says, the code that
    starts the web says and the code that knows its process by: uvicorn's
    `module:attribute`. A table's `app.db:connect` is a function, and follows."""
    _moved(tree)
    assert 'target = ("uvicorn", "app.reading:app")\n' in (tree / "tests/test_x.py").read_text()
    assert 'calls = "app.store.db:connect"' in (tree / "app/table.toml").read_text()
    assert lm.left(tree, MOVED) == []


def test_bytes_that_are_an_identity_and_a_model_file_are_not_touched(tree):
    """The wrapper's code is an engine's `image`, hashed at every load, and a
    model file is the operator's to change: a path a comment names there
    keeps its old spelling, and the check still asks that the imports resolve."""
    stays = ("deploy/vega/vega_wrapper.py", "deploy/vega/stage/models/m.yaml")
    assert all(lm.bytes_stay(name) for name in stays) and not lm.bytes_stay("deploy/vega/stage/build.sh")
    before = {name: (tree / name).read_bytes() for name in stays}
    out = _moved(tree)
    assert {name: (tree / name).read_bytes() for name in stays} == before
    assert not set(out["rewritten"]) & set(stays) and lm.left(tree, MOVED) == []
    (tree / "deploy/vega/vega_wrapper.py").write_text("from app import db\n")
    assert lm.left(tree, MOVED) == ["deploy/vega/vega_wrapper.py:1: `app` has no `db`"]


def test_prose_and_scripts_follow_the_file_and_keep_the_command(tree):
    _moved(tree)
    assert (tree / "docs/n.md").read_text() == (
        "`app/store/db.py` holds it; run `python -m app.worker`, or `app.worker.main`.\n")
    assert (tree / "deploy/x.sh").read_text() == (
        'grep -q "^def connect(" "$SRC/app/store/db.py"\ndocker exec w python -m app.worker\n')


def test_the_tables_follow_in_their_three_spellings_and_a_key_that_names_a_module(tree, monkeypatch):
    monkeypatch.setattr(lm, "MODULE_KEYS", {"app/table.toml": ("writer",)})
    _moved(tree)
    assert (tree / "app/table.toml").read_text() == (
        'runs = "node.worker:main"\ncalls = "app.store.db:connect"\nfile = "app/store/db.py:connect: the call"\n'
        '[a]\nwriter = "store.db"\nkind = "config"\n[b]\nwriter = "hold.codex"\n'), "`kind` holds a word, not a module"


def test_the_layout_table_names_each_module_where_it_is_and_the_packages_made(tree):
    _moved(tree)
    text = (tree / "app/layout.toml").read_text()
    assert '    "node.worker",\n' in text and 'members = ["ask", "ask.reading"]' in text
    assert '    "store.db", "store.config",\n' in text
    assert '    "store.db -> hold.codex",\n    "hold.codex -> node.worker",\n' in text
    assert text.count('    "store",\n') == 1 and text.count('    "node",\n') == 1
    assert "# store -> hold: 1" in text, "a comment is not a pair"
    import tomllib
    rows = {r["name"]: r["members"] for r in tomllib.loads(text)["layer"]}
    assert rows["store"][0] == "store" and rows["hold"] == ["hold"]


def test_run_again_it_finds_nothing(tree):
    _moved(tree)
    before = {p: p.read_bytes() for p in tree.rglob("*") if p.is_file()}
    out = lm.run(tree, moved=dict(MOVED))
    assert out["moved"] == [] and out["rewritten"] == [] and "nothing to move" in out["says"]
    assert {p: p.read_bytes() for p in tree.rglob("*") if p.is_file()} == before


def test_an_old_name_a_merge_brought_back_is_repointed_and_one_left_is_said(tree):
    _moved(tree)
    late = tree / "app/hold/late.py"
    late.write_text("from .. import db\nfrom app.config import ROOT\n")
    found = lm.left(tree, MOVED)
    assert any("app/hold/late.py:1: `app` has no `db`" in line for line in found)
    assert any("app/hold/late.py:2: `app.config` is no module" in line for line in found)
    lm.run(tree, moved=dict(MOVED))
    assert late.read_text() == "from ..store import db\nfrom app.store.config import ROOT\n"
    assert lm.left(tree, MOVED) == []


def test_a_module_back_beside_its_moved_self_is_refused(tree):
    _moved(tree)
    (tree / "app/db.py").write_text("X = 1\n")
    with pytest.raises(lm.Refused, match="app/db.py is back beside app/store/db.py"):
        lm.run(tree, moved=dict(MOVED))


def test_an_old_name_gives_the_module_itself_with_its_own_spec(tree):
    _moved(tree)
    r = _python(tree, "-c", (
        "import importlib, sys\n"
        "from app import db\nimport app.config as old\nfrom app.db import connect\n"
        "from app.store import db as real, config\n"
        "assert db is real and old is config and connect is real.connect\n"
        "assert real.__spec__.name == 'app.store.db' and real.__name__ == 'app.store.db'\n"
        "assert sys.modules['app.db'] is real\n"
        "config.ROOT = 'changed'\nimportlib.reload(config)\nassert config.ROOT == 'r', 'a reload reloads'\n"
        "print(connect())\n"))
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "('r', 'id')"


def test_a_command_by_its_old_name_runs_the_module_as_main(tree):
    _moved(tree)
    old = _python(tree, "-m", "app.worker", "a", "b")
    new = _python(tree, "-m", "app.node.worker", "a", "b")
    assert old.returncode == 0, old.stderr
    assert old.stdout == new.stdout == "worker ('r', 'id') id reads ['a', 'b'] __main__\n"


def test_a_name_that_never_moved_is_still_no_module(tree):
    _moved(tree)
    r = _python(tree, "-c", "import app.nothing_here")
    assert r.returncode != 0 and "No module named 'app.nothing_here'" in r.stderr


# ── the real tree ──────────────────────────────────────────────────────────
#: said before the move and no part of it: a dead script that imports two
#: modules the tree has not held for months (a finding for the operator)
KNOWN_BEFORE = ["tests/capture_golden.py:45: `app` has no `pg_text`",
                "tests/capture_golden.py:45: `app` has no `rdf`"]


def test_nothing_in_the_tree_says_an_old_name_and_every_import_of_app_resolves():
    assert lm.left(REPO) == KNOWN_BEFORE


#: OUTSIDE THE TESTS, every string that says a moved module by its dotted name, and what reads it. A
#: string is not an import: the move re-words it on sight, and on 2026-12-19 seven of them were a
#: method of the TrueNAS middleware and two the web server's target. One more here is a decision —
#: what reads the string? — taken by whoever adds it.
#: room_timings.TIMINGS and NOT_THE_ROOMS name the module whose constant is a `[room]` key's default
ROOM_DEFAULT = ("importlib.import_module: room_timings.default reads the constant there; "
                "tests/test_room_timings.py imports every one")
SAID_IN_A_STRING = {
    ("app/format/memory_trace.py", "app.engines.parallel"): "sys.modules: the pool's module, if this process has it",
    ("app/engines/room_timings.py", "app.ask.question_card"): ROOM_DEFAULT,
    ("app/engines/room_timings.py", "app.ask.question_chain"): ROOM_DEFAULT,
    ("app/engines/room_timings.py", "app.engines.gate_twin"): ROOM_DEFAULT,
    ("app/engines/room_timings.py", "app.engines.model_evict"): ROOM_DEFAULT,
    ("app/engines/room_timings.py", "app.engines.model_load"): ROOM_DEFAULT,
    ("app/engines/room_timings.py", "app.engines.resident"): ROOM_DEFAULT,
    ("app/engines/room_timings.py", "app.engines.run_check"): ROOM_DEFAULT,
    ("app/engines/room_timings.py", "app.node.worker_models"): ROOM_DEFAULT,
    ("app/engines/room_timings.py", "app.node.worker_shared"): ROOM_DEFAULT,
}


def _strings_saying_a_moved_module(root: Path) -> set[tuple[str, str]]:
    new = sorted(lm.table(root).values(), key=len, reverse=True)
    said = re.compile(r"(?<![\w./-])app\.(" + "|".join(map(re.escape, new)) + r")(?![\w])")
    middle = getattr(tokenize, "FSTRING_MIDDLE", -1)
    out: set[tuple[str, str]] = set()
    for top in ("app", "tools", "deploy"):
        for f in sorted((root / top).rglob("*.py")):
            rel = f.relative_to(root).as_posix()
            if rel in lm.KEEP or lm.bytes_stay(rel):
                continue
            text = f.read_text(encoding="utf-8").lstrip("\ufeff")
            docs = {n.body[0].value.lineno for n in ast.walk(ast.parse(text))
                    if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body
                    and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)
                    and isinstance(n.body[0].value.value, str)}
            for t in tokenize.generate_tokens(io.StringIO(text).readline):
                if (t.type == tokenize.STRING and t.start[0] not in docs) or t.type == middle:
                    out.update((rel, "app." + m.group(1)) for m in said.finditer(t.string))
    return out


def test_outside_the_tests_a_string_says_a_moved_module_only_where_named_here():
    found = _strings_saying_a_moved_module(REPO)
    assert found == set(SAID_IN_A_STRING), (
        f"not named here: {sorted(found - set(SAID_IN_A_STRING))}; named and gone: "
        f"{sorted(set(SAID_IN_A_STRING) - found)} — a string that says a module is read by something: say by what "
        "(a method of the TrueNAS middleware and a container's command are not modules)")


def test_the_commands_and_the_methods_the_first_run_reworded_say_what_they_said():
    """What the containers run and the host's middleware answers, where the
    code says it: the web's target in the command `node start` gives and in
    the list a node's processes are known by, and the method the deploy's
    scripts read the app's configuration with (tests/test_deploy_middleware.py
    holds every one of those)."""
    louise = (REPO / "app/surfaces/louise.py").read_text(encoding="utf-8")
    assert 'WEB_COMMAND = ("-m", "app.web_main", "app.api:app", "--host", "0.0.0.0")' in louise
    assert '("app.api:app",)' in (REPO / "app/node/dev_processes.py").read_text(encoding="utf-8")
    for rel in ("Dockerfile", "deploy/truenas-app.yaml", "deploy/docker/compose.yaml"):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "app.surfaces." not in text and "app.node." not in text, rel


def test_the_files_whose_bytes_stay_are_the_ones_built_into_an_engine_or_given_to_a_model_server():
    """`BYTES_STAY` against the scripts that build them: what the wrapper's
    package copies beside its own code, what a backend is built from, and the
    model files."""
    assert lm.bytes_stay("deploy/vega/vega_wrapper.py") and lm.bytes_stay("deploy/vega/run.sh")
    build = (REPO / "deploy/vega/stage/stage_src.sh").read_text(encoding="utf-8")
    for rel in re.findall(r"deploy/(?:localai/backends|madlad-translate|medcpt-rerank|dar-legal-it)/[\w./-]+", build):
        assert lm.bytes_stay(rel), rel
    models = sorted((REPO / "deploy/vega/stage/models").glob("*.yaml"))
    assert models and all(lm.bytes_stay(m.relative_to(REPO).as_posix()) for m in models)


def test_every_module_of_the_table_is_where_the_table_says_and_nowhere_else():
    for old, new in lm.table(REPO).items():
        assert (REPO / "app" / (new.replace(".", "/") + ".py")).is_file(), new
        assert not (REPO / "app" / f"{old}.py").exists(), old
    assert lm.planned(REPO) == {}, "a module directly under app/ with a row in the layout: run tools.layout_modules"


def test_the_files_about_an_unmoved_tree_still_say_it():
    """The movers and this file describe a tree before the move — their toy
    trees, their examples. The move that ran over the real tree left them as
    they were (`SAYS_OLD`), or the toy tests above would be testing nothing."""
    assert set(lm.SAYS_OLD) <= set(lm.KEEP)
    assert '"app/db.py"' in (REPO / "tests" / "test_layout_modules.py").read_text(encoding="utf-8")
    assert "app/db.py" in (REPO / "tools" / "layout_modules.py").read_text(encoding="utf-8")
