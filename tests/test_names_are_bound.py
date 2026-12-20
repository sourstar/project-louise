"""EVERY NAME A MODULE READS IS ONE IT BINDS (2026-12-20).

`app/hold/template.py` read `json` and never imported it: a step-sister's
recipe through `template.from_recipe` ended on `NameError: name 'json' is
not defined`. It had stood since 2026-12-16 because her own verb builds her
Codex another way (app/hold/step_create.py) and no test took the template's
branch. Python finds such a name only when the line runs.

Beside it, names read only by annotations (`Any`, `Path`, `threading`,
`deque`, `_AnyStop` in six modules — two of them left by the layout's move
of the worker's stages, which took a class and left its bare name in a
return annotation). Under `from __future__ import annotations` those never
run, so nothing fails until someone asks for the hints
(`typing.get_type_hints`) or checks the types.

WHAT READS THE CODE. The standard tool is pyflakes (its F821, "undefined
name"; ruff carries the same rule): it found every case here. It is not a
dependency of this project, and adding one is the operator's word
(CLAUDE.md), so the check uses what Python ships: the compiler's own symbol
tables (`symtable`) for the names code reads, and the syntax tree (`ast`)
for the names annotations read, which the compiler does not enter where
annotations are deferred. Adopting pyflakes would take one pinned line in
requirements-dev.txt and would replace `unbound` and `unbound_in_annotations`
below with one call; it would pay the day a second kind of static fault
(an unused import, a redefinition) is worth a test.

NOT COVERED, and said: tools/measure/ — measurement scripts run with names
prepended to them (`K`, `OUT`, `DATA`), not product code.
"""
from __future__ import annotations

import ast
import builtins
import symtable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECKED = ("app", "deploy", "tools")
LEFT_OUT = ("tools/measure/",)

#: what a module has without binding it
GIVEN = frozenset(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__",
    "__builtins__", "__path__", "__annotations__", "__debug__"}


def modules() -> list[Path]:
    out = []
    for top in CHECKED:
        for p in sorted((ROOT / top).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if not rel.startswith(LEFT_OUT):
                out.append(p)
    return out


def _tables(table: symtable.SymbolTable):
    yield table
    for child in table.get_children():
        yield from _tables(child)


def bound_at_module_level(source: str, name: str = "<module>") -> set[str]:
    """The names a module binds: what it assigns, imports, defines, and what
    a function binds there by `global`."""
    top = symtable.symtable(source, name, "exec")
    have = {s.get_name() for s in top.get_symbols()
            if s.is_assigned() or s.is_imported() or s.is_namespace()}
    for table in _tables(top):
        have |= {s.get_name() for s in table.get_symbols()
                 if s.is_declared_global() and (s.is_assigned() or s.is_imported())}
    return have


def unbound(source: str, name: str = "<module>") -> list[str]:
    """The names the module's code reads as globals and nothing binds.

    `is_global() and not is_local()`: `symtable` takes any scope NAMED `top`
    for the module's (a method called `top` has one in app/), and reads its
    locals as globals; a local is never asked about here.
    """
    top = symtable.symtable(source, name, "exec")
    have = bound_at_module_level(source, name) | GIVEN
    out = set()
    for table in _tables(top):
        for s in table.get_symbols():
            if (s.is_referenced() and s.is_global() and not s.is_local()
                    and s.get_name() not in have):
                out.add(s.get_name())
    return sorted(out)


def _annotations(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
                if arg is not None and arg.annotation is not None:
                    yield arg.annotation
            if node.returns is not None:
                yield node.returns
        elif isinstance(node, ast.AnnAssign):
            yield node.annotation


def _names(expr: ast.AST):
    """The names an annotation reads, a quoted one's included; the strings
    of a `Literal[...]` are values, not names."""
    values = {id(inner) for node in ast.walk(expr) if isinstance(node, ast.Subscript)
              and getattr(node.value, "id", getattr(node.value, "attr", None)) == "Literal"
              for inner in ast.walk(node.slice)}
    for node in ast.walk(expr):
        if id(node) in values:
            continue
        if isinstance(node, ast.Name):
            yield node.id, node.lineno
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                quoted = ast.parse(node.value, mode="eval")
            except SyntaxError:
                continue
            for inner in ast.walk(quoted):
                if isinstance(inner, ast.Name):
                    yield inner.id, node.lineno


def unbound_in_annotations(source: str) -> list[tuple[int, str]]:
    """(line, name) of every name an annotation reads that the module binds
    nowhere — at any depth, so a function's own names count as bound."""
    tree = ast.parse(source)
    have = set(GIVEN)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            have |= {(a.asname or a.name).split(".")[0] for a in node.names}
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            have.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            have.add(node.id)
        elif isinstance(node, ast.arg):
            have.add(node.arg)
        elif isinstance(node, (ast.TypeVar, ast.ParamSpec, ast.TypeVarTuple, ast.TypeAlias)):
            have.add(node.name if isinstance(node.name, str) else node.name.id)
    return sorted({(line, n) for expr in _annotations(tree) for n, line in _names(expr)
                   if n not in have})


# ---- the tree

def test_no_module_takes_names_by_a_star():
    """`from x import *` binds names no reading of the file can list: the two
    checks below would be blind in such a module."""
    stars = [p.relative_to(ROOT).as_posix() for p in modules()
             if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)
                    for n in ast.walk(ast.parse(p.read_text())))]
    assert stars == []


def test_every_name_the_code_reads_is_bound():
    found = {p.relative_to(ROOT).as_posix(): names for p in modules()
             if (names := unbound(p.read_text(), str(p)))}
    assert found == {}, f"read and bound nowhere in the module: {found}"


def test_every_name_an_annotation_reads_is_bound():
    found = {p.relative_to(ROOT).as_posix(): names for p in modules()
             if (names := unbound_in_annotations(p.read_text()))}
    assert found == {}, f"named by an annotation and bound nowhere in the module: {found}"


def test_the_tree_is_read():
    """The checks above read the product's modules, not an empty list."""
    rels = {p.relative_to(ROOT).as_posix() for p in modules()}
    assert {"app/hold/template.py", "app/node/worker.py", "tools/layout.py"} <= rels
    assert not any(r.startswith("tools/measure/") for r in rels)
    assert len(rels) > 300


# ---- the checks fail on what they are for

@pytest.mark.parametrize("source, names", [
    # the fault itself: read in a function, imported nowhere
    ("def f(x):\n    return json.dumps(x)\n", ["json"]),
    ("X = undefined_thing\n", ["undefined_thing"]),
    ("class C:\n    y = missing\n", ["missing"]),
    ("def f():\n    def g():\n        return nowhere\n    return g\n", ["nowhere"]),
    ("def f():\n    global late\n    return late\n", ["late"]),
])
def test_a_name_read_and_never_bound_is_found(source, names):
    assert unbound(source) == names


@pytest.mark.parametrize("source", [
    "import json\ndef f(x):\n    return json.dumps(x)\n",
    "def f(x):\n    import json\n    return json.dumps(x)\n",
    "def f():\n    return g()\ndef g():\n    return 1\n",
    "try:\n    import fast\nexcept ImportError:\n    fast = None\ndef f():\n    return fast\n",
    # bound at module level from inside a function
    "def start():\n    global state\n    state = 1\ndef read():\n    return state\n",
    # an enclosing function's local is not a global
    "def f():\n    n = 1\n    def g():\n        return n\n    return g\n",
    # symtable's quirk: a scope named `top` is not the module
    "class C:\n    def top(self):\n        return self.n\n",
    "def top(a):\n    b = a\n    return b\n",
    "print(__file__, __name__, len([]))\n",
    "for i in range(3):\n    pass\nwith open(__file__) as fh:\n    pass\nprint(i, fh)\n",
    "def f():\n    return [x for x in range(3)]\n",
    "class C:\n    def m(self):\n        return __class__\n",
])
def test_a_bound_name_is_not_reported(source):
    assert unbound(source) == []


@pytest.mark.parametrize("source, names", [
    ("from __future__ import annotations\ndef f(x: Any) -> dict[str, Any]: ...\n", ["Any"]),
    ("def f(x) -> 'Path | None': ...\n", ["Path"]),
    ("held: dict[str, 'deque[int]'] = {}\n", ["deque"]),
    ("from __future__ import annotations\ndef f() -> _AnyStop: ...\n", ["_AnyStop"]),
    ("locks: dict[str, 'threading.Lock'] = {}\n", ["threading"]),
    ("from __future__ import annotations\ndef f(*a: Missing, **k: Gone): ...\n", ["Gone", "Missing"]),
])
def test_an_annotations_unbound_name_is_found(source, names):
    assert sorted({n for _, n in unbound_in_annotations(source)}) == names


@pytest.mark.parametrize("source", [
    "from typing import Any\ndef f(x: Any) -> dict[str, Any]: ...\n",
    "from pathlib import Path\ndef f(x) -> 'Path | None': ...\n",
    "import threading\nlocks: dict[str, 'threading.Lock'] = {}\n",
    "from typing import Literal\ndef f(mode: Literal['fast', 'not a name']) -> None: ...\n",
    "import typing\ndef f(mode: typing.Literal['fast']) -> None: ...\n",
    "from __future__ import annotations\nclass C:\n    def also(self) -> C: ...\n",
    "from __future__ import annotations\ndef f() -> Later: ...\nclass Later: ...\n",
    "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from x import T\ndef f(a: 'T') -> None: ...\n",
    "def f[T](a: T) -> T:\n    return a\n",
    "def f(x: 'not valid python (') -> None: ...\n",
])
def test_an_annotations_bound_name_is_not_reported(source):
    assert unbound_in_annotations(source) == []


# ---- the fault that was found

def test_a_step_sisters_recipe_gives_her_step_of_as_a_copy():
    """`template._step_of` on her plugin's recipe: what it names, as a copy —
    a later change of the recipe does not reach the Codex made from it."""
    from app.hold import codex, template
    given = {"collection_id": "c" * 64, "snapshot": "s" * 64,
             "method": {"id": "describe", "version": 1, "params": {"grid": [2, 2]}}}
    recipe = {"step_of": given}
    out = template._step_of(codex.STEP_PLUGIN, recipe)
    assert out == given and out is not given
    assert out["method"] is not given["method"]
    given["method"]["params"]["grid"].append(3)
    assert out["method"]["params"]["grid"] == [2, 2]


def test_step_of_is_hers_alone():
    from app.hold import codex, template
    with pytest.raises(codex.CodexError, match="names her source and method"):
        template._step_of(codex.STEP_PLUGIN, {})
    with pytest.raises(codex.CodexError, match="belongs to a step-sister's recipe"):
        template._step_of("gutenberg", {"step_of": {"collection_id": "x"}})
    assert template._step_of("gutenberg", {}) is None
