"""THE LAYOUT OF app/ (docs/07 §7.4, amended 2026-12-18; docs/notes/
architecture-layout.md §4, §6): seven layers, and imports go down.

Operator, 2026-12-18, on that note's choices: "D plus import-linter".
`app/layout.toml` is the table, `tools/layout.py` gives it to
import-linter's `layers` contract, and this file is where it fails a build:

- every module under app/ has exactly one row, and every row names a
  module — read from the files, so it holds where the tool is absent;
- no import points upward, and `share` and `ask` do not import each other,
  but for the imports listed as today's debt;
- the debt only shrinks: an entry whose import is gone, or no longer breaks
  the rule, fails; and the two counts below are written here a second time,
  so that a longer list is a change a reviewer sees.

A check that cannot fail has cost thirteen incidents (the note's §2): the
second half runs the same code over a package made here, with each fault
put in.

THE RULE IS CHECKED WHERE THE TOOL IS NOT. import-linter is a development
dependency (requirements-dev.txt), and the app's own image has neither it
nor grimp: there `tools.layout` reads the imports from the files and gives
the verdict itself (München, 2026-12-19: the command ended on `No module
named 'grimp'` in the live image). Every test of the rule runs BOTH ways
(`by`): by the standard tool, skipped where it is not installed, and by the
files, with the two hidden from the process — which runs everywhere. One
test holds the plain reading to grimp's graph, module for module.
"""
import importlib.util
import itertools
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tools import layout as L

# TODAY'S DEBT. These two numbers only go down. Raising one is adding an
# import against the layout, and needs the operator.
UPWARD_TODAY = 142
SIDEWAYS_TODAY = 15

LAYERS = ["surfaces", "node", "share", "ask", "hold", "engines", "store", "format"]

TOOLS = ("importlinter", "grimp")
HAS_TOOLS = all(importlib.util.find_spec(m) for m in TOOLS)
needs_tool = pytest.mark.skipif(
    not HAS_TOOLS, reason="import-linter is a development dependency (requirements-dev.txt)")


@pytest.fixture(params=["import-linter", "the files"])
def by(request, monkeypatch) -> str:
    """Both ways the rule is checked: by the standard tool where it is
    installed, and by `tools.layout`'s own reading of the files, as in an
    image that has neither tool — made so here by hiding both from the
    process, which is how an uninstalled package answers an import."""
    if request.param == "import-linter":
        if not HAS_TOOLS:
            pytest.skip("import-linter is a development dependency (requirements-dev.txt)")
    else:
        for name in TOOLS:
            monkeypatch.setitem(sys.modules, name, None)
    assert L.by_the_standard_tool() == (request.param == "import-linter")
    return request.param


# ── the table, against the files ───────────────────────────────────────────
def test_the_table_is_the_seven_layers_of_07():
    layout = L.load()
    assert [layer.name for layer in layout.layers] == LAYERS
    levels = {layer.name: layer.level for layer in layout.layers}
    assert levels == {"surfaces": 6, "node": 5, "share": 4, "ask": 4,
                      "hold": 3, "engines": 2, "store": 1, "format": 0}
    assert all(layer.what for layer in layout.layers)


def test_every_module_has_a_row_and_every_row_names_a_module():
    layout, names = L.load(), L.modules()
    assert len(names) > 500, "the walk found app/"
    assert L.table_faults(layout, names) == []


def test_a_package_row_gives_way_to_the_rows_inside_it():
    layout = L.load()
    assert layout.owner("hold.rename").name == "hold"
    assert layout.owner("hold.codex").name == "format"
    assert layout.owner("hold.embedder").name == "engines"
    assert layout.owner("plugins.wikipedia.source").name == "engines"
    assert layout.owner("plugins.base").name == "format"
    assert layout.owner("no_such_module") is None


def test_the_debt_is_no_longer_than_it_was():
    layout = L.load()
    assert len(layout.upward) == UPWARD_TODAY
    assert len(layout.sideways) == SIDEWAYS_TODAY


# ── the imports, by import-linter and by the files ─────────────────────────
def test_imports_go_down(by):
    faults = L.check(L.load())
    assert faults == [], "\n".join(faults)


def test_the_debt_is_exactly_the_imports_that_break_the_rule(by):
    layout = L.load()
    graph = L.graph_of()
    assert isinstance(graph, L.PlainGraph) == (by == "the files")
    up, side = L.breaking_today(layout, graph)
    assert sorted(layout.upward) == up
    assert sorted(layout.sideways) == side


def _same_graph(plain: L.PlainGraph, theirs) -> list[str]:
    """Where the plain reading and grimp's graph differ, in words."""
    out = [f"{m}: a module to one of them only" for m in sorted(set(plain.modules) ^ set(theirs.modules))]
    for m in sorted(set(plain.modules) & set(theirs.modules)):
        for mine, others, what in (
                (plain.find_modules_directly_imported_by(m), theirs.find_modules_directly_imported_by(m), "imports"),
                (plain.find_modules_that_directly_import(m), theirs.find_modules_that_directly_import(m), "is imported by")):
            if mine != set(others):
                out.append(f"{m} {what} {sorted(mine ^ set(others))} to one of them only")
    return out


@needs_tool
def test_the_plain_reading_of_the_imports_is_grimp_s_graph():
    """What stands in for the standard tool is held to it: the same modules,
    and for each one the same imports and the same importers — on app/ as it
    is, every day the suite runs where grimp is installed."""
    import grimp
    plain = L.plain_graph()
    assert len(plain.modules) > 500, "the walk found app/"
    assert sum(len(plain.find_modules_directly_imported_by(m)) for m in plain.modules) > 3000
    assert _same_graph(plain, grimp.build_graph("app", cache_dir=None)) == []


def test_the_command_says_by_what_it_checked(by, capsys):
    assert L.main([]) == 0
    said = capsys.readouterr().out
    assert said.rstrip().endswith("the layout holds")
    assert ("own reading of the files" in said) == (by == "the files")


def test_the_command_runs_in_an_interpreter_that_has_neither_tool():
    """München, 2026-12-19: `python -m tools.layout` in the live image ended
    on `ModuleNotFoundError: No module named 'grimp'`. `-S`: no site
    directory, so nothing installed is there to import — the app's image as
    far as this command goes."""
    done = subprocess.run([sys.executable, "-S", "-m", "tools.layout"], cwd=L.ROOT,
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "own reading of the files" in done.stdout
    assert done.stdout.rstrip().endswith("the layout holds")
    assert f"{UPWARD_TODAY} upward and {SIDEWAYS_TODAY} sideways imports listed as debt" in done.stdout


def test_the_contract_names_every_module_once():
    layout, names = L.load(), L.modules()
    given = list(itertools.chain.from_iterable(L.rows(layout, names).values()))
    assert len(given) == len(set(given))
    covered = {m for m in names if any(("app." + m + ".").startswith(g + ".") for g in given)}
    assert set(names) - covered == set(L.split_packages(layout)), \
        "only a split package's __init__ is outside the contract, and init_faults reads it"


# ── the check can fail: the same code over a package made here ─────────────
TABLE = """
    [[layer]]
    name = "top"
    members = ["top"]

    [[layer]]
    name = "left"
    members = ["left"]

    [[layer]]
    name = "right"
    beside = "left"
    members = ["right"]

    [[layer]]
    name = "low"
    members = ["low", "left.fmt"]

    [debt]
    upward = [{upward}]
    sideways = [{sideways}]
"""
FILES = {
    "__init__.py": "",
    "top.py": "from . import left, right, low\n",
    "left/__init__.py": "",
    "left/a.py": "from .. import low\nfrom . import fmt\n",
    "left/fmt.py": "",
    "right.py": "from . import low\n",
    "low.py": "",
}
_n = itertools.count()


@pytest.fixture
def probe(tmp_path, monkeypatch, by):
    """`make(files, upward, sideways, table)` -> the faults `check` finds in
    a small package: FILES with `files` over them, under TABLE. Each fault
    is put in twice: for the standard tool, and for the reading of the files
    that stands in for it (`by`)."""
    monkeypatch.syspath_prepend(str(tmp_path))

    def make(files=None, upward="", sideways="", table=TABLE) -> list[str]:
        root = tmp_path / f"layoutprobe{next(_n)}"
        for name, text in {**FILES, **(files or {})}.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        toml = tmp_path / f"{root.name}.toml"
        toml.write_text(textwrap.dedent(table).format(upward=upward, sideways=sideways))
        return L.check(L.load(toml), root)
    return make


def test_probe_a_layout_that_holds(probe):
    assert probe() == []


def test_probe_an_upward_import_inside_a_function_fails(probe):
    faults = probe({"low.py": "def f():\n    from . import top\n"})
    assert len(faults) == 1 and ".low -> " in faults[0] and ".top" in faults[0]


def test_probe_an_upward_import_listed_as_debt_passes(probe):
    assert probe({"low.py": "def f():\n    from . import top\n"}, upward='"low -> top"') == []


def test_probe_a_debt_whose_import_is_gone_fails(probe):
    faults = probe(upward='"low -> top"')
    assert faults and "low -> top" in "\n".join(faults)


def test_probe_a_debt_that_no_longer_breaks_the_rule_fails(probe):
    faults = probe(upward='"top -> low"')          # a real import, and it goes down
    assert "top -> low is listed as debt and does not break the rule" in faults


def test_probe_two_layers_beside_each_other(probe):
    for files in ({"left/a.py": "from .. import right\n"}, {"right.py": "from .left import a\n"}):
        faults = probe(files)
        assert len(faults) == 1 and "beside each other" in faults[0]
    assert probe({"left/a.py": "from .. import right\n"}, sideways='"left.a -> right"') == []


def test_probe_a_module_of_a_split_package_is_in_its_own_layer(probe):
    faults = probe({"left/fmt.py": "from . import a\n", "left/a.py": ""})
    assert len(faults) == 1 and ".left.fmt -> " in faults[0]


def test_probe_the_init_of_a_split_package_is_read(probe):
    faults = probe({"left/__init__.py": "from .. import top\n"})
    assert faults == ["left/__init__ (left) imports top (top)"]
    faults = probe({"low.py": "from . import left\n"})
    assert faults == ["low (low) imports left/__init__ (left)"]


@needs_tool
def test_probe_the_plain_reading_is_grimp_s_graph_on_every_form_of_import(tmp_path, monkeypatch):
    """Each form an import takes, in one package: absolute and relative, a
    name that is a module and one that is not, two dots, a star, an import
    inside a function and under an `if`, a module that names itself."""
    import grimp
    root = tmp_path / "formsprobe"
    files = {
        "__init__.py": "",
        "a.py": "import formsprobe.pkg.b\nfrom formsprobe import c\nfrom formsprobe.c import name\n",
        "c.py": "name = 1\nfrom . import c\nimport os\n",
        "pkg/__init__.py": "from .b import thing\nfrom . import d\n",
        "pkg/b.py": "thing = 1\nfrom .. import a\nfrom ..c import *\ndef f():\n    from . import d\n",
        "pkg/d.py": "import typing\nif typing.TYPE_CHECKING:\n    from formsprobe.pkg import b\n",
        "pkg/deep/__init__.py": "",
        "pkg/deep/e.py": "from ... import a\nfrom ..b import thing\nfrom .. import deep\n",
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    monkeypatch.syspath_prepend(str(tmp_path))
    plain = L.plain_graph(root)
    assert plain.find_modules_directly_imported_by("formsprobe.pkg.deep.e") == {
        "formsprobe.a", "formsprobe.pkg.b", "formsprobe.pkg.deep"}
    assert plain.find_modules_directly_imported_by("formsprobe.c") == {"formsprobe.c"}
    assert _same_graph(plain, grimp.build_graph("formsprobe", cache_dir=None)) == []


def test_probe_a_module_with_no_row_and_a_row_with_no_module(tmp_path):
    root = tmp_path / "layoutprobe"
    for name, text in {**FILES, "stray.py": "", "left/deep/__init__.py": "", "left/deep/x.py": ""}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    toml = tmp_path / "t.toml"
    toml.write_text(textwrap.dedent(TABLE).format(upward="", sideways="").replace('"low", "left.fmt"', '"low", "left.fmt", "gone"'))
    layout = L.load(toml)
    assert layout.owner("left.deep.x").name == "left"
    assert L.table_faults(layout, L.modules(root)) == [
        "stray has no row in the table", "the row gone names no module"]


def test_the_table_refuses_a_name_with_two_rows(tmp_path):
    toml = tmp_path / "t.toml"
    toml.write_text('[[layer]]\nname = "a"\nmembers = ["x"]\n[[layer]]\nname = "b"\nmembers = ["x"]\n')
    with pytest.raises(L.LayoutError, match="two rows"):
        L.load(toml)
    toml.write_text('[[layer]]\nname = "a"\nmembers = ["x"]\n[[layer]]\nname = "b"\nbeside = "z"\nmembers = ["y"]\n')
    with pytest.raises(L.LayoutError, match="beside"):
        L.load(toml)


def test_rage_names_every_one_of_its_parts():
    """app/rage/__init__.py listed five parts when the package had eighteen
    (the note's §3): the list is read against the directory."""
    import ast
    package = L.ROOT / "app" / "rage"
    says = ast.get_docstring(ast.parse((package / "__init__.py").read_text(encoding="utf-8")))
    missing = [p.stem for p in sorted(package.glob("*.py"))
               if p.stem != "__init__" and f"`{p.stem}`" not in says]
    assert missing == []


def test_07_states_the_same_table():
    """07 §7.4 is the specification and app/layout.toml the table it names:
    the same layers, in the same order, and the same debt."""
    text = (L.ROOT / "docs" / "07-commands.md").read_text(encoding="utf-8")
    start = text.index("**The layers** (*amended 2026-12-18*")
    section = text[start:text.index("`hold.records.build(collection, snapshot)`", start)]
    named = [w for line in section.splitlines() if line.startswith("| ") and line[2].isdigit()
             for w in line.split("|")[2].replace("*", "").replace(",", " ").split()]
    assert named == LAYERS
    said = " ".join(section.split())
    assert f"{UPWARD_TODAY} upward, and {SIDEWAYS_TODAY} between `share` and `ask`" in said


def test_nothing_under_app_imports_the_tool():
    """A development tool: the app's image carries neither it nor import-linter."""
    for path in (L.ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "importlinter" not in text and "grimp" not in text and "tools.layout" not in text, path
    runtime = (L.ROOT / "requirements.txt").read_text()
    assert "import-linter" not in runtime and "grimp" not in runtime
    assert "import-linter==" in (L.ROOT / "requirements-dev.txt").read_text()
