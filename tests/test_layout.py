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

import-linter is a development dependency (requirements-dev.txt): the
tests that need it are skipped where it is not installed.
"""
import importlib.util
import itertools
import textwrap
from pathlib import Path

import pytest

from tools import layout as L

# TODAY'S DEBT. These two numbers only go down. Raising one is adding an
# import against the layout, and needs the operator.
UPWARD_TODAY = 142
SIDEWAYS_TODAY = 15

LAYERS = ["surfaces", "node", "share", "ask", "hold", "engines", "store", "format"]

needs_tool = pytest.mark.skipif(
    not all(importlib.util.find_spec(m) for m in ("importlinter", "grimp")),
    reason="import-linter is a development dependency (requirements-dev.txt)")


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


# ── the imports, by import-linter ──────────────────────────────────────────
@needs_tool
def test_imports_go_down():
    faults = L.check(L.load())
    assert faults == [], "\n".join(faults)


@needs_tool
def test_the_debt_is_exactly_the_imports_that_break_the_rule():
    layout = L.load()
    up, side = L.breaking_today(layout, L.graph_of())
    assert sorted(layout.upward) == up
    assert sorted(layout.sideways) == side


@needs_tool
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
def probe(tmp_path, monkeypatch):
    """`make(files, upward, sideways, table)` -> the faults `check` finds in
    a small package: FILES with `files` over them, under TABLE."""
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


@needs_tool
def test_probe_a_layout_that_holds(probe):
    assert probe() == []


@needs_tool
def test_probe_an_upward_import_inside_a_function_fails(probe):
    faults = probe({"low.py": "def f():\n    from . import top\n"})
    assert len(faults) == 1 and ".low -> " in faults[0] and ".top" in faults[0]


@needs_tool
def test_probe_an_upward_import_listed_as_debt_passes(probe):
    assert probe({"low.py": "def f():\n    from . import top\n"}, upward='"low -> top"') == []


@needs_tool
def test_probe_a_debt_whose_import_is_gone_fails(probe):
    faults = probe(upward='"low -> top"')
    assert faults and "low -> top" in "\n".join(faults)


@needs_tool
def test_probe_a_debt_that_no_longer_breaks_the_rule_fails(probe):
    faults = probe(upward='"top -> low"')          # a real import, and it goes down
    assert "top -> low is listed as debt and does not break the rule" in faults


@needs_tool
def test_probe_two_layers_beside_each_other(probe):
    for files in ({"left/a.py": "from .. import right\n"}, {"right.py": "from .left import a\n"}):
        faults = probe(files)
        assert len(faults) == 1 and "beside each other" in faults[0]
    assert probe({"left/a.py": "from .. import right\n"}, sideways='"left.a -> right"') == []


@needs_tool
def test_probe_a_module_of_a_split_package_is_in_its_own_layer(probe):
    faults = probe({"left/fmt.py": "from . import a\n", "left/a.py": ""})
    assert len(faults) == 1 and ".left.fmt -> " in faults[0]


@needs_tool
def test_probe_the_init_of_a_split_package_is_read(probe):
    faults = probe({"left/__init__.py": "from .. import top\n"})
    assert faults == ["left/__init__ (left) imports top (top)"]
    faults = probe({"low.py": "from . import left\n"})
    assert faults == ["low (low) imports left/__init__ (left)"]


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
