"""MOVE DEFINITIONS FROM ONE MODULE TO ANOTHER, WITH WHAT THEY USE, and
re-point everything that named them — by script, and re-runnable
(docs/notes/architecture-layout.md §10: "the large mechanical moves … last
and by re-runnable script, just before the landing, because every one of them
conflicts with whatever `main` changed meanwhile").

    python -m tools.layout_move --list
    python -m tools.layout_move <move> --dry-run    what would move, nothing written
    python -m tools.layout_move <move>              the move, then its own check

A MOVE is a row of tools/layout_moves.toml:

    [[move]]
    name   = "card"
    source = "app/web.py"
    target = "app/collection_card.py"
    roots  = ["_collection_shelf", "_shelves"]     # what must move
    stay   = ["app", "TEMPLATES"]                  # what must not: reached, the move is refused
    doc    = "the target's docstring, when the move creates it"

WHAT MOVES. The roots and everything of the source's top level they use, and
that uses in turn (the closure): functions, classes, constants, the caches and
locks behind them. An IMPORT is not moved, it is carried: the target gets the
ones its new code names. A name of `stay` reached by the closure refuses the
move, so does a function left behind that rebinds a moved name (`global`), and
moved code that names `__file__` or `__name__` (they change meaning). The
result is checked before anything is written: every file parses, and the two
modules name nothing they do not bind — but for a name the source already left
unbound (an annotation never evaluated), which is said and not the move's.

WHAT IS RE-POINTED. In the source, every use left behind: `name` becomes
`<target>.name`, and the target's import stands at the end of the imports the
source opens with (a name used at its top level is bound before it is read).
In every other file under `also` (app, tests, tools, deploy):
`<source>.name`, `setattr(<source>, "name", …)` and its kin, `from <source>
import name`, the dotted string `"app.<source>.name"`, and the same words in
comments and strings — the import of the target added beside the source's, or
in its place where nothing else of the source is used through it, at the top
of a file or inside the one function that made it (an import left unused is
still an import to the layers check). And the three spellings
the tables and the structural tests give a function, in a `.py` or a `.toml`
there: `app/<source>.py:name`, `app.<source>:name` and the bare
`<source>:name` (`exact_forms`). And a
shell script's line that looks for a moved name in the source's FILE — the
deploy's check of the tree it stages, `grep -q "^def name(" "…/app/<source>.py"`
— looks in the target's (`script_checks`).

RE-RUNNABLE. Run on a tree where the move is done, it finds nothing to move.
Run after a merge brought a moved definition back into the source (`main`
changed it there), it moves it again, IN PLACE of the target's copy of that
name — which is then the one from `main`: what the branch had changed in the
target's copy is the merge's to carry, and the run names every definition it
replaced.

THE STANDARD, and why not. A refactoring engine does this: rope's
`MoveGlobal`, or a codemod on LibCST's lossless tree (Bowler, `libcst.codemod`).
Not adopted: each is a new development dependency (the operator's to grant),
rope moves one global at a time, re-reading the project for each of a
closure of a hundred, and neither follows a name through `setattr(module,
"name", …)`, which is how these tests reach the functions being moved.
Adopting LibCST would take one dependency and these edits rewritten as a
`CSTTransformer`; it pays when moves outlive the landing. This one is the
standard library's `ast` for the names and positional edits for the text, so
that nothing but the moved lines and the rewritten names changes.

The scope rules it applies are Python's: a name is the module's unless a
function between it and the module binds it (parameters, assignments, imports,
`for`, `with`, `except`, a comprehension's targets, a match capture), a class
body binds for itself alone, `global` gives it back to the module, `nonlocal`
to an enclosing function."""
from __future__ import annotations

import argparse
import ast
import builtins
import io
import re
import subprocess
import sys
import tokenize
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parent.parent
MOVES = Path(__file__).with_name("layout_moves.toml")
ALSO = ("app", "tests", "tools", "deploy")

_COMPS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: names that change meaning with the module they are read in
_OF_THE_MODULE = ("__file__", "__name__", "__package__", "__spec__", "__loader__")


class Refused(Exception):
    """The move may not be made as asked; the words say why and what to change."""


class ByHand(Refused):
    """ONE FILE the move cannot re-point, and the move goes on without it: the
    file is left as it is and named (`by_hand`)."""


# ---- scopes -------------------------------------------------------------------------------------

def _args(a: ast.arguments) -> list[ast.arg]:
    return [*a.posonlyargs, *a.args, *a.kwonlyargs, *([a.vararg] if a.vararg else []),
            *([a.kwarg] if a.kwarg else [])]


def _bound(nodes: Iterable[ast.AST]) -> tuple[set[str], set[str]]:
    """(the names bound, the names declared `global`) by `nodes` in the scope
    they are in: nested scopes are not entered, but the name of a nested
    function or class is bound here, and so is a walrus inside a comprehension."""
    bound: set[str] = set()
    glob: set[str] = set()
    nonlocal_: set[str] = set()

    def walk(n: ast.AST) -> None:
        if isinstance(n, (*_DEFS, ast.ClassDef)):
            bound.add(n.name)
            return
        if isinstance(n, ast.Lambda):
            return
        if isinstance(n, _COMPS):
            for sub in ast.walk(n):
                if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                    bound.add(sub.target.id)
            return
        if isinstance(n, ast.Name):
            if isinstance(n.ctx, (ast.Store, ast.Del)):
                bound.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            bound.update((al.asname or al.name).split(".")[0] for al in n.names if al.name != "*")
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, ast.Global):
            glob.update(n.names)
        elif isinstance(n, ast.Nonlocal):
            nonlocal_.update(n.names)
        elif isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
            bound.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            bound.add(n.rest)
        for c in ast.iter_child_nodes(n):
            walk(c)

    for n in nodes:
        walk(n)
    return bound - glob - nonlocal_, glob


_Chain = tuple[tuple[str, frozenset[str], frozenset[str]], ...]


def _of_module(name: str, chain: _Chain) -> bool:
    if not chain:
        return True
    _kind, b, g = chain[-1]
    if name in g:
        return True
    if name in b:
        return False
    return not any(kind != "class" and name in b for kind, b, _g in chain[:-1])


@dataclass
class Names:
    """What a tree names OF ITS MODULE: every `Name` node that resolves to the
    module's scope, the `global` statements, and the nodes that open a scope."""
    module: list[ast.Name] = field(default_factory=list)
    globals: list[ast.Global] = field(default_factory=list)


def names_of_module(nodes: Iterable[ast.AST], chain: _Chain = ()) -> Names:
    out = Names()

    def scope(kind: str, body: Iterable[ast.AST], extra: Iterable[str] = ()) -> tuple[str, frozenset[str], frozenset[str]]:
        b, g = _bound(body)
        return kind, frozenset(b | set(extra)), frozenset(g)

    def visit(n: ast.AST, chain: _Chain) -> None:
        if isinstance(n, _DEFS):
            for d in n.decorator_list:
                visit(d, chain)
            for a in _args(n.args):
                if a.annotation:
                    visit(a.annotation, chain)
            for d in (*n.args.defaults, *[d for d in n.args.kw_defaults if d is not None]):
                visit(d, chain)
            if n.returns:
                visit(n.returns, chain)
            inner = chain + (scope("function", n.body, [a.arg for a in _args(n.args)]),)
            for st in n.body:
                visit(st, inner)
        elif isinstance(n, ast.Lambda):
            for d in (*n.args.defaults, *[d for d in n.args.kw_defaults if d is not None]):
                visit(d, chain)
            visit(n.body, chain + (scope("function", [n.body], [a.arg for a in _args(n.args)]),))
        elif isinstance(n, ast.ClassDef):
            for d in (*n.decorator_list, *n.bases, *[k.value for k in n.keywords]):
                visit(d, chain)
            inner = chain + (scope("class", n.body),)
            for st in n.body:
                visit(st, inner)
        elif isinstance(n, _COMPS):
            inner = chain + (scope("function", [g.target for g in n.generators]),)
            visit(n.generators[0].iter, chain)
            for i, g in enumerate(n.generators):
                visit(g.target, inner)
                if i:
                    visit(g.iter, inner)
                for c in g.ifs:
                    visit(c, inner)
            for part in ((n.key, n.value) if isinstance(n, ast.DictComp) else (n.elt,)):
                visit(part, inner)
        elif isinstance(n, ast.Name):
            if _of_module(n.id, chain):
                out.module.append(n)
        else:
            if isinstance(n, ast.Global):
                out.globals.append(n)
            for c in ast.iter_child_nodes(n):
                visit(c, chain)

    for n in nodes:
        visit(n, chain)
    return out


# ---- a module's top level -------------------------------------------------------------------------

@dataclass
class Unit:
    """One statement of a module's top level, with the comment lines directly
    above it: what moves together."""
    node: ast.stmt
    start: int                       # first line, 1-based, the comments above included
    end: int                         # last line
    kind: str                        # "def" | "assign" | "import" | "block" | "other"
    defines: tuple[str, ...]
    uses: frozenset[str] = frozenset()


class Module:
    def __init__(self, path: Path, text: str | None = None) -> None:
        self.path = path
        self.text = path.read_text(encoding="utf-8") if text is None else text
        self.lines = self.text.split("\n")
        self.tree = ast.parse(self.text, filename=str(path))
        self.units = self._units()

    def _first_line(self, node: ast.stmt) -> int:
        first = min([node.lineno, *[d.lineno for d in getattr(node, "decorator_list", [])]])
        while first > 1 and self.lines[first - 2].lstrip().startswith("#") and not self.lines[first - 2].startswith("#!"):
            first -= 1
        return first

    def _units(self) -> list[Unit]:
        out = []
        for node in self.tree.body:
            if isinstance(node, (*_DEFS, ast.ClassDef)):
                kind, defines = "def", (node.name,)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                kind, defines = "import", tuple(sorted(_bound([node])[0]))
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                names = tuple(sorted(_bound([node])[0]))
                kind, defines = ("assign" if names else "other"), names
            elif isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                names = tuple(sorted(_bound([node])[0]))
                kind, defines = ("block" if names else "other"), names
            else:
                kind, defines = "other", ()
            uses = frozenset(n.id for n in names_of_module([node]).module)
            out.append(Unit(node, self._first_line(node), node.end_lineno or node.lineno, kind, defines, uses))
        return out

    def defined(self) -> dict[str, list[Unit]]:
        """{name: the units of the top level that bind it}."""
        out: dict[str, list[Unit]] = {}
        for u in self.units:
            for n in u.defines:
                out.setdefault(n, []).append(u)
        return out

    def body(self, u: Unit) -> str:
        return "\n".join(self.lines[u.start - 1:u.end])

    def package(self, root: Path) -> tuple[str, ...]:
        """The package this module is in, as its dotted parts (`app`, `hold`)."""
        return self.path.resolve().relative_to(root.resolve()).with_suffix("").parts[:-1]

    def dotted(self, root: Path) -> str:
        return ".".join(self.path.resolve().relative_to(root.resolve()).with_suffix("").parts)


# ---- text edits by position -----------------------------------------------------------------------

@dataclass(order=True)
class Edit:
    line: int        # 1-based
    start: int       # byte offset in the line, as `ast` counts
    end: int
    new: str = field(compare=False)


def apply(lines: list[str], edits: Iterable[Edit]) -> list[str]:
    """`lines` with each edit made; offsets are UTF-8 bytes, as `ast` gives them."""
    out = list(lines)
    seen: set[tuple[int, int]] = set()
    for e in sorted(edits, reverse=True):
        if (e.line, e.start) in seen:
            continue
        seen.add((e.line, e.start))
        raw = out[e.line - 1].encode("utf-8")
        out[e.line - 1] = (raw[:e.start] + e.new.encode("utf-8") + raw[e.end:]).decode("utf-8")
    return out


def _name_edit(n: ast.Name, new: str) -> Edit:
    return Edit(n.lineno, n.col_offset, n.end_col_offset or n.col_offset, new)


# ---- the plan ---------------------------------------------------------------------------------------

@dataclass
class Plan:
    name: str
    source: Module
    target_path: Path
    moved: list[Unit]                  # in the source's order
    names: frozenset[str]              # every name the moved units bind
    carried: list[str]                 # the import statements the target needs, as text
    carried_names: frozenset[str]
    doc: str
    root: Path
    lines: list[str] = field(default_factory=list)    # the source's, a moved name of the target made bare

    def body(self, u: Unit) -> str:
        return "\n".join(self.lines[u.start - 1:u.end])

    def says(self) -> str:
        lines = sum(u.end - u.start + 1 for u in self.moved)
        return (f"{self.name}: {len(self.names)} names in {len(self.moved)} statements, {lines} lines, "
                f"{self.source.path.relative_to(self.root)} -> {self.target_path.relative_to(self.root)}")


def _import_text(node: ast.Import | ast.ImportFrom, wanted: set[str], src_pkg: tuple[str, ...],
                 dst_pkg: tuple[str, ...]) -> str | None:
    """`node` reduced to the aliases that bind a name of `wanted`, written for
    a module of package `dst_pkg`: a relative import is kept between modules
    of one package and made absolute otherwise."""
    keep = [al for al in node.names if (al.asname or al.name).split(".")[0] in wanted]
    if not keep:
        return None
    names = ", ".join(al.name + (f" as {al.asname}" if al.asname else "") for al in keep)
    if isinstance(node, ast.Import):
        return f"import {names}"
    if node.level and src_pkg != dst_pkg:
        base = src_pkg[:len(src_pkg) - node.level + 1]
        return f"from {'.'.join((*base, *([node.module] if node.module else [])))} import {names}"
    return f"from {'.' * node.level}{node.module or ''} import {names}"


def plan(row: dict[str, Any], root: Path = ROOT) -> Plan:
    src = Module(root / row["source"])
    target = root / row["target"]
    defined = src.defined()
    own = {n: us for n, us in defined.items() if any(u.kind != "import" for u in us)}
    roots = [r for r in row["roots"] if r in own]
    stay = set(row.get("stay") or ())
    # the closure: what the roots use of the source's top level, and what that uses
    names: set[str] = set()
    todo = list(roots)
    units: dict[int, Unit] = {}
    reached_by: dict[str, str] = {}
    while todo:
        n = todo.pop()
        if n in names:
            continue
        names.add(n)
        for u in own[n]:
            units[id(u)] = u
            for d in (*u.defines, *sorted(u.uses)):
                if d in own and d not in names:
                    reached_by.setdefault(d, n)
                    todo.append(d)
    held = sorted(names & stay)
    if held:
        def path(n: str) -> str:
            out = [n]
            while out[-1] in reached_by:
                out.append(reached_by[out[-1]])
            return " <- ".join(out)
        raise Refused(f"{row['name']}: the closure reaches what must stay in {row['source']}: "
                      + "; ".join(path(n) for n in held)
                      + ". Take the use out by hand first, or change the row")
    moved = sorted(units.values(), key=lambda u: u.start)
    names = set().union(*[u.defines for u in moved]) if moved else set()
    for u in moved:
        if u.kind == "block":
            other = [n for n in u.defines if any(x.kind == "import" for x in defined[n])]
            if other:
                raise Refused(f"{row['name']}: the statement at {row['source']}:{u.node.lineno} binds "
                              f"{', '.join(other)} with an import and moves with {', '.join(u.defines)}: "
                              f"split it by hand first")
        got = sorted({n.id for n in ast.walk(u.node) if isinstance(n, ast.Name) and n.id in _OF_THE_MODULE})
        if got:
            raise Refused(f"{row['name']}: {', '.join(u.defines)} ({row['source']}:{u.node.lineno}) names "
                          f"{', '.join(got)}, which means another thing in {row['target']}: give it the "
                          f"value as an argument first")
    # what stays may not rebind what moves
    moved_ids = {id(u) for u in moved}
    for u in src.units:
        if id(u) in moved_ids:
            continue
        for g in names_of_module([u.node]).globals:
            hit = sorted(set(g.names) & names)
            if hit:
                raise Refused(f"{row['name']}: {', '.join(u.defines) or 'a statement'} "
                              f"({row['source']}:{g.lineno}) rebinds {', '.join(hit)} with `global`, and stays: "
                              f"add it to the roots")
    # the imports the moved code names — but the target's own: a moved definition that came back
    # into the source after the move (a merge) may name the target through the source's import of
    # it, and in the target that name is bare again
    used = set().union(*[u.uses for u in moved]) if moved else set()
    imported = {n for n, us in defined.items() if any(u.kind in ("import", "block") for u in us)} - names
    src_pkg = src.package(root)
    dst = target.resolve().relative_to(root.resolve()).with_suffix("")
    selfs = {local for u in src.units for _al, local in _binds_source(u.node, src_pkg, ".".join(dst.parts))}
    bare: list[Edit] = []
    for u in moved:
        mine = {id(n) for n in names_of_module([u.node]).module if n.id in selfs}
        attrs = {id(n.value): n for n in ast.walk(u.node) if isinstance(n, ast.Attribute)
                 and isinstance(n.value, ast.Name) and id(n.value) in mine}
        if mine - set(attrs):
            raise Refused(f"{row['name']}: {', '.join(u.defines)} ({row['source']}:{u.node.lineno}) names the "
                          f"module {row['target']} itself, not something of it: rewrite it by hand first")
        for n in attrs.values():
            v = n.value
            if (v.end_lineno, n.end_lineno) != (v.lineno, v.lineno):
                raise Refused(f"{row['name']}: {row['source']}:{v.lineno} names {row['target']} over two lines")
            bare.append(Edit(v.lineno, v.col_offset, (v.end_col_offset or 0) + 1, ""))
    used -= selfs
    wanted = used & imported
    carried, carried_names = [], set()
    dst_pkg = dst.parts[:-1]
    for u in src.units:
        if u.kind == "import" and set(u.defines) & wanted:
            text = _import_text(u.node, wanted, src_pkg, dst_pkg)   # type: ignore[arg-type]
            if text and text != "from __future__ import annotations":
                carried.append(text)
                carried_names |= set(u.defines) & wanted
        elif u.kind == "block" and id(u) not in moved_ids and set(u.defines) & wanted:
            carried.append(src.body(u))
            carried_names |= set(u.defines) & wanted
    missing = sorted(n for n in used if n not in names and n not in carried_names and n not in vars(builtins)
                     and n in defined)
    if missing:
        raise Refused(f"{row['name']}: the moved code names {', '.join(missing)}, which stays in {row['source']}")
    return Plan(row["name"], src, target, moved, frozenset(names), carried, frozenset(carried_names),
                str(row.get("doc") or "").strip(), root, apply(src.lines, bare))


# ---- writing the target ---------------------------------------------------------------------------

def _relative_fixed(text: str, src_pkg: tuple[str, ...], dst_pkg: tuple[str, ...]) -> str:
    """A moved statement with its function-local relative imports rewritten for
    the package it now lies in. Between modules of one package: unchanged."""
    if src_pkg == dst_pkg:
        return text
    tree = ast.parse(text)
    lines = text.split("\n")
    for n in sorted((n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level),
                    key=lambda n: -n.lineno):
        base = src_pkg[:len(src_pkg) - n.level + 1]
        mod = ".".join((*base, *([n.module] if n.module else [])))
        names = ", ".join(al.name + (f" as {al.asname}" if al.asname else "") for al in n.names)
        indent = lines[n.lineno - 1][:len(lines[n.lineno - 1]) - len(lines[n.lineno - 1].lstrip())]
        lines[n.lineno - 1:n.end_lineno] = [f"{indent}from {mod} import {names}"]
    return "\n".join(lines)


def _gap(a: Unit, b: Unit, adjacent: bool) -> str:
    if adjacent:
        return "\n"
    return "\n\n\n" if "def" in (a.kind, b.kind) else "\n\n"


def write_target(p: Plan) -> tuple[str, list[str]]:
    """The target's new text, and the names it already had that were replaced."""
    src_pkg = p.source.package(p.root)
    dst_pkg = p.target_path.resolve().relative_to(p.root.resolve()).with_suffix("").parts[:-1]
    bodies = [(u, _relative_fixed(p.body(u), src_pkg, dst_pkg)) for u in p.moved]
    if not p.target_path.exists():
        head = (f'"""{p.doc}"""\n' if p.doc else "") + "from __future__ import annotations\n\n"
        head += "\n".join(p.carried) + ("\n" if p.carried else "")
        text = head
        prev: Unit | None = None
        for u, body in bodies:
            text += ("\n\n" if prev is None else _gap(prev, u, u.start == prev.end + 1)) + body
            prev = u
        return text.rstrip("\n") + "\n", []
    # the target is there: a moved name it already has is REPLACED where it lies
    t = Module(p.target_path)
    have = t.defined()
    replaced: list[str] = []
    lines = list(t.lines)
    cuts: list[tuple[int, int, str]] = []
    new: list[tuple[Unit, str]] = []
    done: set[int] = set()
    for u, body in bodies:
        old = [x for n in u.defines for x in have.get(n, []) if x.kind != "import"]
        if not old:
            new.append((u, body))
            continue
        replaced += [n for n in u.defines if n in have]
        first = min(old, key=lambda x: x.start)
        for x in old:
            if id(x) in done:
                continue
            done.add(id(x))
            cuts.append((x.start, x.end, body if x is first else ""))
    for start, end, body in sorted(cuts, reverse=True):
        lines[start - 1:end] = body.split("\n") if body else []
    text = "\n".join(lines).rstrip("\n") + "\n"
    prev = None
    for u, body in new:
        text += ("\n\n" if prev is None or "def" in (prev.kind, u.kind) else
                 _gap(prev, u, u.start == prev.end + 1)) + body + "\n"
        prev = u
    # the imports it lacks, after its last top-level import
    t2 = Module(p.target_path, text)
    bound = set(t2.defined())
    lacking = [c for c in p.carried if not (set(_bound(ast.parse(c).body)[0]) <= bound)]
    if lacking:
        last = max((u.end for u in t2.units if u.kind == "import"), default=0)
        lines = text.split("\n")
        lines[last:last] = lacking
        text = "\n".join(lines)
    return re.sub(r"\n{4,}", "\n\n\n", text), sorted(set(replaced))


# ---- rewriting the source -------------------------------------------------------------------------

def _free_alias(want: str, tree: ast.AST) -> str:
    """`want`, or `want_mod` where the file already uses that word for something."""
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    used |= {a.arg for n in ast.walk(tree) if isinstance(n, ast.arguments) for a in _args(n)}
    used |= {n.name for n in ast.walk(tree) if isinstance(n, (*_DEFS, ast.ClassDef))}
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            used |= {(al.asname or al.name).split(".")[0] for al in n.names}
    return want if want not in used else want + "_mod"


def _sibling_import(src: Module, target: Path, root: Path, alias: str) -> str:
    """The import of the target as the source would write it."""
    base = target.stem
    as_ = "" if alias == base else f" as {alias}"
    dst_pkg = target.resolve().relative_to(root.resolve()).with_suffix("").parts[:-1]
    if dst_pkg == src.package(root) and any(isinstance(u.node, ast.ImportFrom) and u.node.level == 1
                                            and not u.node.module for u in src.units):
        return f"from . import {base}{as_}"
    return f"from {'.'.join(dst_pkg)} import {base}{as_}"


def orphans(p: Plan, roots: Iterable[str] = ()) -> frozenset[str]:
    """What an earlier run moved: the closure of the row's roots in the TARGET,
    less what the source binds. Whatever still says `<source>.name` for one of
    them — a test `main` added since, a use a merge brought back into the
    source — is re-pointed with the rest. A name the target was GIVEN since
    is not one of them (the card's own `card` and `cards`, written there and
    never the page's): the roots do not reach it, and `web.card` in the text
    of another package's test is not this move's to rewrite — a run again
    over the layout's branch rewrote the mover's own tests that way,
    2026-12-19."""
    if not p.target_path.exists():
        return frozenset()
    own = {n: us for n, us in Module(p.target_path).defined().items() if any(u.kind != "import" for u in us)}
    mine: set[str] = set()
    todo = [r for r in roots if r in own]
    while todo:
        n = todo.pop()
        if n in mine:
            continue
        mine.add(n)
        for u in own[n]:
            todo += [d for d in (*u.defines, *sorted(u.uses)) if d in own and d not in mine]
    moved = {id(u) for u in p.moved}
    stays = {n for u in p.source.units if id(u) not in moved for n in u.defines}
    return frozenset(mine - stays)


def write_source(p: Plan, names: frozenset[str] | None = None) -> str:
    src = p.source
    names = p.names if names is None else names
    dotted = ".".join(p.target_path.resolve().relative_to(p.root.resolve()).with_suffix("").parts)
    has = [local for u in src.units for _al, local in _binds_source(u.node, src.package(p.root), dotted)]
    alias = has[0] if has else _free_alias(p.target_path.stem, src.tree)
    moved_ids = {id(u) for u in p.moved}
    stays = [u for u in src.units if id(u) not in moved_ids]
    edits = [_name_edit(n, f"{alias}.{n.id}") for u in stays for n in names_of_module([u.node]).module
             if n.id in names]
    lines = apply(src.lines, edits)
    # the import of the target: at the end of the imports the module OPENS with — never after a later
    # one. A moved name may be used at the top level (a table of functions, `STAGES = {"rdf": stage_rdf}`)
    # long before an import made late in the file is reached, and the module would not import
    imports = [u for u in stays if u.kind == "import"]
    head: list[Unit] = []
    for u in src.units:
        if u.kind == "import":
            head.append(u)
        elif head or not (isinstance(u.node, ast.Expr) and isinstance(u.node.value, ast.Constant)
                          and isinstance(u.node.value.value, str)):
            break
    at = max((u.end for u in head if id(u) not in moved_ids),
             default=max((u.end for u in imports), default=0))
    add = {at: _sibling_import(src, p.target_path, p.root, alias)} if edits and not has else {}
    out: list[str] = []
    gone = sorted((u.start, u.end) for u in p.moved)
    skip = {i for a, b in gone for i in range(a, b + 1)}
    for i, line in enumerate(lines, 1):
        if i not in skip:
            out.append(line)
        if i in add:
            out.append(add[i])
    return re.sub(r"\n{4,}", "\n\n\n", "\n".join(out))


# ---- rewriting everything else ----------------------------------------------------------------------

def _binds_source(node: ast.AST, here: tuple[str, ...], dotted: str) -> list[tuple[ast.alias, str]]:
    """[(alias, the local name)] for each alias of an import statement that
    binds the source MODULE itself, read from a module of package `here`."""
    pkg, _, mod = dotted.rpartition(".")
    out = []
    if isinstance(node, ast.ImportFrom):
        base = ".".join(here[:len(here) - node.level + 1]) if node.level else ""
        frm = ".".join(x for x in (base, node.module or "") if x)
        if frm == pkg:
            out += [(al, al.asname or al.name) for al in node.names if al.name == mod]
    elif isinstance(node, ast.Import):
        out += [(al, al.asname) for al in node.names if al.name == dotted and al.asname]
    return out


def _from_source(node: ast.AST, here: tuple[str, ...], dotted: str) -> bool:
    if not isinstance(node, ast.ImportFrom):
        return False
    base = ".".join(here[:len(here) - node.level + 1]) if node.level else ""
    return ".".join(x for x in (base, node.module or "") if x) == dotted


def rewrite_other(path: Path, text: str, *, source: str, target: str, names: frozenset[str],
                  root: Path) -> str | None:
    """`text` of another file with what it named of the moved names re-pointed,
    or None where it names none. `source`, `target`: dotted (`app.web`)."""
    src_base, dst_base = source.rpartition(".")[2], target.rpartition(".")[2]
    same_pkg = source.rpartition(".")[0] == target.rpartition(".")[0]
    word = re.compile(rf"(?<![\w.]){re.escape(src_base)}\.({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})\b")
    dotted_word = re.compile(rf"\b{re.escape(source)}\.({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})\b")
    # …or only through `setattr(web, "NAME", …)`: the module's word and the name quoted, apart
    quoted = re.compile(rf"""["']({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})["']""")
    # …or through a RELATIVE import, which says the source's last word and the name bare and nothing
    # else of either (`from ..node.worker import vector_store_contended` inside a function of
    # app/bundles/genesis.py was read past, and the import failed when the function ran, 2026-12-19)
    bare = re.compile(rf"(?<![\w.])({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})\b")
    if not (word.search(text) or dotted_word.search(text) or source in text
            or (re.search(rf"\b{re.escape(src_base)}\b", text) and (quoted.search(text) or bare.search(text)))):
        return _mended(text, names, src_base, dst_base)
    tree = ast.parse(text, filename=str(path))
    lines = text.split("\n")
    here = path.resolve().relative_to(root.resolve()).with_suffix("").parts[:-1]
    binds: list[tuple[ast.stmt, ast.alias, str]] = []
    for n in ast.walk(tree):
        for al, local in _binds_source(n, here, source):
            binds.append((n, al, local))        # type: ignore[arg-type]
    aliases = {local for _n, _al, local in binds}
    alias = _free_alias(dst_base, tree)
    edits: list[Edit] = []
    uses = 0
    # 1. `web.NAME`, in any context
    rewritten: set[tuple[int, int]] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in aliases \
                and n.attr in names:
            edits.append(_name_edit(n.value, alias))
            rewritten.add((n.value.lineno, n.value.col_offset))
        # 2. setattr(web, "NAME", …), monkeypatch.setattr(web, "NAME", …), getattr, delattr, patch.object
        elif isinstance(n, ast.Call) and len(n.args) >= 2 and isinstance(n.args[0], ast.Name) \
                and n.args[0].id in aliases and isinstance(n.args[1], ast.Constant) \
                and isinstance(n.args[1].value, str) and n.args[1].value in names:
            edits.append(_name_edit(n.args[0], alias))
            rewritten.add((n.args[0].lineno, n.args[0].col_offset))
    # 3. from app.web import NAME
    from_edits: list[tuple[int, int, list[str]]] = []
    for n in ast.walk(tree):
        if _from_source(n, here, source):
            assert isinstance(n, ast.ImportFrom)
            go = [al for al in n.names if al.name in names]
            if not go:
                continue
            stay = [al for al in n.names if al.name not in names]
            indent = lines[n.lineno - 1][:len(lines[n.lineno - 1]) - len(lines[n.lineno - 1].lstrip())]
            frm = "." * n.level + ".".join(x for x in ((n.module or "").rpartition(".")[0], dst_base) if x) \
                if n.level and same_pkg else target

            def fmt(als: list[ast.alias]) -> str:
                return ", ".join(al.name + (f" as {al.asname}" if al.asname else "") for al in als)
            new = [f"{indent}from {frm} import {fmt(go)}"]
            if stay:
                new.insert(0, f"{indent}from {'.' * n.level}{n.module or ''} import {fmt(stay)}")
            from_edits.append((n.lineno, n.end_lineno or n.lineno, new))
    if not edits and not from_edits and not word.search(text) and not dotted_word.search(text):
        return _mended(text, names, src_base, dst_base)
    # the import of the target: beside each import of the source that a rewritten use relies on,
    # or in its place where nothing else of the source is used through it
    left = [(n.id, n.lineno) for n in ast.walk(tree)
            if isinstance(n, ast.Name) and n.id in aliases and (n.lineno, n.col_offset) not in rewritten]
    remaining: dict[str, int] = {}
    for a, _ln in left:
        remaining[a] = remaining.get(a, 0) + 1
    added: list[tuple[int, str]] = []
    if edits:
        def holder(stmt: ast.stmt) -> ast.AST | None:
            for f in ast.walk(tree):
                if isinstance(f, (*_DEFS, ast.Lambda)) and f is not stmt and \
                        f.lineno <= stmt.lineno <= (f.end_lineno or f.lineno) and \
                        any(x is stmt for x in ast.walk(f)):
                    return f
            return None
        spans = []
        for stmt, al, local in binds:
            f = holder(stmt)
            lo, hi = (f.lineno, f.end_lineno or f.lineno) if f is not None else (1, len(lines))
            spans.append((stmt, al, local, f is None, lo, hi))
        need_top = False
        for e in edits:
            local_hit = [s for s in spans if not s[3] and s[4] <= e.line <= s[5]]
            if not local_hit:
                need_top = True
        for stmt, al, local, top, lo, hi in spans:
            wanted = need_top if top else any(lo <= e.line <= hi for e in edits)
            if not wanted:
                continue
            indent = lines[stmt.lineno - 1][:len(lines[stmt.lineno - 1]) - len(lines[stmt.lineno - 1].lstrip())]
            as_ = "" if alias == dst_base else f" as {alias}"
            if isinstance(stmt, ast.ImportFrom) and same_pkg:
                sib = f"{indent}from {'.' * stmt.level}{stmt.module or ''} import {dst_base}{as_}"
            elif isinstance(stmt, ast.ImportFrom):
                sib = f"{indent}from {target.rpartition('.')[0]} import {dst_base}{as_}"
            else:
                sib = f"{indent}import {target} as {alias}"
            if any(a == (stmt.end_lineno or stmt.lineno) and s == sib for a, s in added):
                continue
            # NOTHING ELSE OF THE SOURCE IS USED THROUGH THIS IMPORT: the target's takes its place — at
            # the top of the file, or inside the one function that made it (an import left behind unused
            # is still an import: the layers check counts it, and it was the upward one the move is for)
            if top:
                unused = not remaining.get(local) and sum(1 for s in spans if s[2] == local) == 1
            else:
                unused = (not any(a == local and lo <= ln <= hi for a, ln in left)
                          and sum(1 for s in spans if s[2] == local and (s[4], s[5]) == (lo, hi)) == 1)
            others = [x for x in getattr(stmt, "names", []) if x is not al]
            if unused and not others:
                from_edits.append((stmt.lineno, stmt.end_lineno or stmt.lineno, [sib]))
            elif unused:
                kept = ", ".join(x.name + (f" as {x.asname}" if x.asname else "") for x in others)
                head = (f"{indent}from {'.' * stmt.level}{stmt.module or ''} import {kept}"
                        if isinstance(stmt, ast.ImportFrom) else f"{indent}import {kept}")
                from_edits.append((stmt.lineno, stmt.end_lineno or stmt.lineno, [head, sib]))
            else:
                added.append((stmt.end_lineno or stmt.lineno, sib))
        if need_top and not any(s[3] for s in spans):
            # used through an import this file does not make at its top (a star import, a fixture's):
            # nothing to stand beside
            raise ByHand(f"{path.resolve().relative_to(root.resolve()).as_posix()}: names {src_base}.<moved> through a name it "
                         f"does not import at its top (a fixture's value, a star import): left as it is")
    lines = apply(lines, edits)
    out: list[str] = []
    replace = {a: (b, new) for a, b, new in from_edits}
    add_after: dict[int, list[str]] = {}
    for a, s in added:
        add_after.setdefault(a, []).append(s)
    i = 1
    while i <= len(lines):
        if i in replace:
            b, new = replace[i]
            out += new
            for j in range(i, b + 1):
                out += add_after.get(j, [])
            i = b + 1
            continue
        out.append(lines[i - 1])
        out += add_after.get(i, [])
        i += 1
    text = "\n".join(out)
    # 4. the same words in comments and strings (a dotted patch target, a pattern a test greps for)
    return _in_comments_and_strings(text, word, dotted_word, src_base, dst_base, source, target, names)


def _in_comments_and_strings(text: str, word: re.Pattern[str], dotted_word: re.Pattern[str], src_base: str,
                             dst_base: str, source: str, target: str, names: Iterable[str] = ()) -> str:
    lines = text.split("\n")
    edits: list[tuple[int, int, int, str]] = []
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError):
        return text
    for tok in toks:
        if tok.type not in (tokenize.COMMENT, tokenize.STRING) and tok.type != getattr(tokenize, "FSTRING_MIDDLE", -1):
            continue
        new = dotted_word.sub(lambda m: f"{target}.{m.group(1)}", tok.string)
        new = word.sub(lambda m: f"{dst_base}.{m.group(1)}", new)
        if new != tok.string and tok.start[0] == tok.end[0]:
            edits.append((tok.start[0], tok.start[1], tok.end[1], new))
        elif new != tok.string:
            # a string over several lines: line by line, the words never span one
            for ln in range(tok.start[0], tok.end[0] + 1):
                old = lines[ln - 1]
                a = tok.start[1] if ln == tok.start[0] else 0
                b = tok.end[1] if ln == tok.end[0] else len(old)
                part = dotted_word.sub(lambda m: f"{target}.{m.group(1)}", old[a:b])
                part = word.sub(lambda m: f"{dst_base}.{m.group(1)}", part)
                if part != old[a:b]:
                    edits.append((ln, a, b, part))
    for ln, a, b, new in sorted(edits, reverse=True):
        lines[ln - 1] = lines[ln - 1][:a] + new + lines[ln - 1][b:]
    return _code_strings("\n".join(lines), names, src_base, dst_base)


def _mended(text: str, names: Iterable[str], src_base: str, dst_base: str) -> str | None:
    """Nothing of the source to re-point in this file — but a string that is
    code may still import the source for what it now reaches through the
    target (`_code_strings`, asked of the text as it is). None where not."""
    if not re.search(rf"\b{re.escape(src_base)}\b", text):
        return None
    mended = _code_strings(text, names, src_base, dst_base)
    return mended if mended != text else None


def _code_strings(text: str, names: Iterable[str], src_base: str, dst_base: str) -> str:
    """A STRING THAT IS CODE — a script a test writes and runs in a process of
    its own — imports the source by a line of ITS OWN, which no rewrite of the
    file's imports reaches: its words became `<target>.name` and the script
    still said `from app import <source>` (a NameError in the child,
    2026-12-19: tests/test_index_maintainer_priority.py). A string that names a
    moved name through the target, imports the source on a line and the target
    on none has the target added to that line. Asked of the text as it IS, not
    of what this run changed: a run again mends a string an earlier mover left."""
    names = sorted(names, key=len, reverse=True)
    moved = re.compile(rf"(?<![\w.]){re.escape(dst_base)}\.({'|'.join(map(re.escape, names))})\b")
    if not names or not moved.search(text):
        return text
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError):
        return text
    start, end = getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_END", -1)
    spans: list[tuple[int, int]] = []           # (first line, last line) of each string, an f-string whole
    opened: list[int] = []
    for tok in toks:
        if tok.type == start:
            opened.append(tok.start[0])
        elif tok.type == end and opened:
            first = opened.pop()
            if not opened:
                spans.append((first, tok.end[0]))
        elif tok.type == tokenize.STRING and not opened and tok.end[0] > tok.start[0]:
            spans.append((tok.start[0], tok.end[0]))
    lines = text.split("\n")
    line_import = re.compile(rf"^\s*from\s+[\w.]+\s+import\s+([\w ,]*\b{re.escape(src_base)}\b[\w ,]*?)\s*$")
    for first, last in spans:
        body = lines[first - 1:last]
        if not any(moved.search(line) for line in body) \
                or any(re.search(rf"\bimport\b.*\b{re.escape(dst_base)}\b", line) for line in body):
            continue
        for ln, line in enumerate(body, first):
            m = line_import.match(line)
            if m and " as " not in m.group(1):
                lines[ln - 1] = line[:m.end(1)] + f", {dst_base}" + line[m.end(1):]
                break
    return "\n".join(lines)


def exact_forms(row: dict[str, Any], source: str, target: str, names: Iterable[str]) -> Callable[[str], str]:
    """THE TABLES' THREE SPELLINGS of a function, re-pointed wherever they are
    written — a string of a test, a row of a table under app/ — since they
    can be nothing else: `app/web.py:name` (the file, as the structural tests
    and the tables of the doors list a call site), `app.web:name` (the
    module, as the tables of files and references name a function to call)
    and `web:name` (the module under app/, as the tables of the stages and of
    the manifest's queries name a runner or a statement, tools/stages.py).
    What follows the name stays: `app/web.py:name: the call made there`."""
    alt = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    by_path = re.compile(rf"(?<![\w./]){re.escape(row['source'])}:({alt})\b")
    by_module = re.compile(rf"(?<![\w.]){re.escape(source)}:({alt})\b")
    bare_source, bare_target = source.removeprefix("app."), target.removeprefix("app.")
    by_bare = re.compile(rf"(?<![\w./]){re.escape(bare_source)}:({alt})\b")

    def put(text: str) -> str:
        text = by_path.sub(lambda m: f"{row['target']}:{m.group(1)}", text)
        text = by_module.sub(lambda m: f"{target}:{m.group(1)}", text)
        return by_bare.sub(lambda m: f"{bare_target}:{m.group(1)}", text)
    return put


#: one check of a file's text in a script, as the deploy's stage-1 checks are written: `grep -q`, the
#: pattern ONE quoted word that the shell expands nothing in, then the file in double quotes
_GREP = re.compile(r"""grep -q(?P<flag>[EF]?) (?P<pat>"(?:[^"\\$`]|\\[^$`])*"|'[^']*') "(?P<file>[^"]*)\"""")


def _has(check: re.Match[str], body: str) -> bool:
    """Whether the check's own pattern is in `body` — ASKED OF GREP ITSELF: the
    pattern is grep's (a basic expression, an extended one under -E), and
    nothing here reads it another way than the deploy will."""
    made = subprocess.run(["bash", "-c", f"grep -q{check['flag']} -- {check['pat']}"],
                          input=body, text=True, capture_output=True)
    return made.returncode == 0


def script_checks(text: str, source: str, target: str, names: Iterable[str],
                  now: tuple[str, str] | None = None) -> str:
    """A SHELL SCRIPT'S LINE that looks for a moved name in the source's file
    looks in the target's: the deploy checks the tree it stages line by line
    (`grep -q "^def name(" "$ROOT/src.new/app/web.py"`), and a check left on
    the file a definition moved out of stops the deploy at its first stage
    (tests/test_deploy_stage1_checks.py). The name is looked for BEFORE the
    path, where a check has its pattern: a trailing comment that names a moved
    function moves nothing.

    AND A CHECK FOLLOWS ITS TEXT (`now`: the source's text and the target's,
    as the move leaves them): most checks look for no name at all — a
    comment's words, a call made inside a function that moved (five of the
    seven on the worker's file, 2026-12-19). One whose pattern is no longer in
    the source's file and is in the target's looks in the target's. A pattern
    still in the source stays, whatever the target holds; one in neither is
    left for tests/test_deploy_stage1_checks.py to name."""
    alt = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    if not alt:
        return text
    word = re.compile(rf"(?<![\w.])({alt})\b")
    path = re.compile(rf"(?<![\w.-]){re.escape(source)}(?![\w.])")

    def by_text(check: re.Match[str]) -> str:
        at = path.search(check["file"])
        if now is None or at is None or at.end() != len(check["file"]) or _has(check, now[0]) \
                or not _has(check, now[1]):
            return check.group(0)
        return check.group(0)[:check.start("file") - check.start() + at.start()] + target + '"'

    out: list[str] = []
    for line in text.splitlines(keepends=True):
        at = path.search(line)
        if at is not None and word.search(line, 0, at.start()):
            line = line[:at.start()] + target + line[at.end():]
        elif at is not None:
            line = _GREP.sub(by_text, line)
        out.append(line)
    return "".join(out)


# ---- the check ------------------------------------------------------------------------------------

def undefined(path: Path, text: str) -> list[str]:
    """The names a module's code reads of its own top level and nothing binds
    there — what a moved function left behind, or took too little of."""
    tree = ast.parse(text, filename=str(path))
    top, _g = _bound(tree.body)
    star = any(isinstance(n, ast.ImportFrom) and any(al.name == "*" for al in n.names) for n in tree.body)
    if star:
        return []
    known = top | set(vars(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__",
                                           "__builtins__", "__loader__", "__path__", "__debug__"}
    # a name a function binds with `global` is the module's from then on
    for n in ast.walk(tree):
        if isinstance(n, ast.Global):
            known |= set(n.names)
    out = sorted({f"{n.id} (line {n.lineno})" for n in names_of_module(tree.body).module
                  if isinstance(n.ctx, ast.Load) and n.id not in known})
    return out


# ---- the run ----------------------------------------------------------------------------------------

def rows(path: Path = MOVES) -> dict[str, dict[str, Any]]:
    with open(path, "rb") as f:
        return {r["name"]: r for r in tomllib.load(f).get("move", [])}


def here(row: dict[str, Any], root: Path) -> dict[str, Any]:
    """`row` with its two files WHERE THEY ARE on `root`. The table names
    them as they were directly under app/, which is where `main` has them;
    on a tree whose modules are in their packages (tools/layout_modules.py)
    the same row is about the same two modules, where they went."""
    from tools import layout_modules
    moved = layout_modules.table()
    out = dict(row)
    for key in ("source", "target"):
        m = re.fullmatch(r"app/(\w+)\.py", row[key])
        if m and m.group(1) in moved and not (root / row[key]).exists():
            now = f"app/{moved[m.group(1)].replace('.', '/')}.py"
            if (root / now).exists() or key == "target" and out["source"] != row["source"]:
                out[key] = now
    return out


def files(root: Path, also: Iterable[str] = ALSO) -> list[Path]:
    out: list[Path] = []
    for d in also:
        out += sorted(p for p in (root / d).rglob("*.py") if "__pycache__" not in p.parts)
    return out


#: where the prose is: the documents, the rules at the root, and the pages' templates, whose
#: comments say which function gives a value (the page's module and a function of it)
PROSE = (("docs", "*.md"), ("app", "*.html"))
PROSE_FILES = ("CLAUDE.md", "README.md")


def prose(root: Path) -> list[Path]:
    out = [p for d, glob in PROSE if (root / d).is_dir() for p in sorted((root / d).rglob(glob))]
    return out + [root / f for f in PROSE_FILES if (root / f).is_file()]


def run(row: dict[str, Any], root: Path = ROOT, *, dry_run: bool = False, also: Iterable[str] = ALSO
        ) -> dict[str, Any]:
    """The move made (or, `dry_run`, said): {"moved": names, "replaced": names
    the target already had, "rewritten": other files changed, "tables": the
    non-Python files that name a moved name, for a hand}. `Refused` where it
    may not be made, and where the result does not hold together."""
    if row.get("kind") == "modules":
        # the modules directly under app/ into their packages: its own script, the last row
        from tools import layout_modules
        try:
            made = layout_modules.run(root, dry_run=dry_run, also=also)
        except layout_modules.Refused as e:
            raise Refused(str(e)) from None
        return {"replaced": [], "tables": [], "statements": [], **made}
    row = here(row, root)
    p = plan(row, root)
    names = p.names | orphans(p, row["roots"])
    out: dict[str, Any] = {"says": p.says(), "moved": sorted(p.names), "replaced": [], "rewritten": [], "unread": [],
                           "by_hand": [],
                           "tables": [], "statements": [p.source.path.relative_to(root).as_posix() + f":{u.node.lineno}"
                                                        for u in p.moved]}
    nothing = f"{p.name}: nothing to move — {row['source']} defines none of the roots"
    if not names:
        out["says"] = nothing
        return out
    source, target = p.source.dotted(root), ".".join(p.target_path.resolve().relative_to(root.resolve())
                                                     .with_suffix("").parts)
    exact = exact_forms(row, source, target, names)
    texts: dict[Path, str] = {p.source.path: exact(write_source(p, names))}
    if p.moved:
        texts[p.target_path], out["replaced"] = write_target(p)
    else:
        texts[p.target_path] = p.target_path.read_text(encoding="utf-8")
    texts[p.target_path] = exact(texts[p.target_path])
    for f in files(root, also):
        if f.resolve() in (p.source.path.resolve(), p.target_path.resolve()):
            continue
        text = f.read_text(encoding="utf-8")
        try:
            new = exact(rewrite_other(f, text, source=source, target=target, names=names, root=root) or text)
        except SyntaxError:
            # not Python as it stands — a file the merge of two merge bases left with its markers
            # (tools/layout_merge.py `one_base`): as it is, and said
            out["unread"].append(f.relative_to(root).as_posix())
            continue
        except ByHand as e:
            # the module reached through a name this file never imported: nothing to put the target's
            # import beside. Left as it is and SAID — a refusal here would stop the merge of a `main`
            # that wrote such a test, and the file as `main` has it merges under the hand-made one
            out["by_hand"].append(str(e))
            continue
        if new != text:
            texts[f] = new
            out["rewritten"].append(f.relative_to(root).as_posix())
    # a table under the same folders: its two exact spellings re-pointed, the rest named for a hand
    for d in also:
        for f in sorted((root / d).rglob("*.toml")):
            text = f.read_text(encoding="utf-8")
            if exact(text) != text:
                texts[f] = exact(text)
                out["rewritten"].append(f.relative_to(root).as_posix())
    # a script's check of the source's file for a moved name: the target's file
    for d in also:
        for f in sorted((root / d).rglob("*.sh")):
            text = f.read_text(encoding="utf-8")
            new = script_checks(text, row["source"], row["target"], names,
                                (texts[p.source.path], texts[p.target_path]))
            if new != text:
                texts[f] = new
                out["rewritten"].append(f.relative_to(root).as_posix())
    # PROSE that names a moved name through the source's word — a note on what holds the embedding
    # back, a rule of CLAUDE.md that points at the function it is enforced by — says the target's: the documents fix the code's
    # vocabulary (docs/README.md), and a reference left on the module a function was in sends the
    # next reader to a file that no longer has it. Only `<word>.<name>` and `<dotted>.<name>`: a
    # PATH in prose is a module's, and the modules' mover's to follow.
    by_word = re.compile(rf"(?<![\w./]){re.escape(source.rpartition('.')[2])}\."
                         rf"({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})\b")
    by_dotted = re.compile(rf"\b{re.escape(source)}\.({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})\b")
    for f in prose(root):
        text = f.read_text(encoding="utf-8")
        new = by_dotted.sub(lambda m: f"{target}.{m.group(1)}", text)
        new = by_word.sub(lambda m: f"{target.rpartition('.')[2]}.{m.group(1)}", new)
        if new != text:
            texts[f] = new
            out["rewritten"].append(f.relative_to(root).as_posix())
    changed = {f: text for f, text in texts.items()
               if not f.exists() or f.read_text(encoding="utf-8") != text}
    if not changed:
        out["says"] = nothing
        return out
    if not p.moved:
        out["says"] = (f"{p.name}: nothing to move; {len(changed)} files that still named a moved name through "
                       f"{row['source']} re-pointed")
    # what a table says in words is a hand's to change: named, never rewritten
    src_base = source.rpartition(".")[2]
    word = re.compile(rf"(?<![\w.]){re.escape(src_base)}\.({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})\b")
    for d in also:
        for f in sorted((root / d).rglob("*.toml")):
            hits = sorted({m.group(0) for m in word.finditer(f.read_text(encoding="utf-8"))})
            if hits:
                out["tables"].append(f"{f.relative_to(root).as_posix()}: {', '.join(hits)}")
    # the check: every file still parses, and the two modules name nothing they do not bind
    bad: list[str] = []
    for f, text in changed.items():
        try:
            if f.suffix == ".toml":
                tomllib.loads(text)
            elif f.suffix in (".sh", ".md", ".html"):
                continue                    # a path of a line, a word of a sentence: nothing of it to parse
            else:
                compile(text, str(f), "exec", dont_inherit=True)
        except SyntaxError as e:
            bad.append(f"{f.relative_to(root)}: {e.msg} (line {e.lineno})")
        except tomllib.TOMLDecodeError as e:
            bad.append(f"{f.relative_to(root)}: {e}")
    # a name the source left unbound BEFORE the move (an annotation never evaluated, say) is not the
    # move's doing, in the source or carried to the target: said, never a refusal
    before = {u.split(" (line")[0] for u in undefined(p.source.path, p.source.path.read_text(encoding="utf-8"))}
    out["unbound_before"] = sorted(before)
    if not bad:
        for f in (p.source.path, p.target_path):
            bad += [f"{f.relative_to(root)}: names {u}, bound nowhere in it" for u in undefined(f, texts[f])
                    if u.split(" (line")[0] not in before]
    if bad:
        raise Refused(f"{p.name}: the move does not hold together, nothing was written — " + "; ".join(bad[:12]))
    if not dry_run:
        for f, text in changed.items():
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.layout_move", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("move", nargs="?", help="a row's name, or `all`: every row, in the table's order")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--root", default=str(ROOT))
    a = ap.parse_args(argv)
    table = rows()
    if a.list or not a.move:
        for name, r in table.items():
            if r.get("kind") == "modules":
                print(f"{name}: every module directly under app/ into the package of its layer")
                continue
            print(f"{name}: {r['source']} -> {r['target']} ({len(r['roots'])} roots)")
        return 0
    todo = list(table) if a.move == "all" else [a.move]
    if a.move != "all" and a.move not in table:
        print(f"no move called {a.move}; --list names them", file=sys.stderr)
        return 2
    for name in todo:
        try:
            out = run(table[name], Path(a.root), dry_run=a.dry_run)
        except Refused as e:
            print(str(e), file=sys.stderr)
            return 2
        print(out["says"] + (" (dry run: nothing written)" if a.dry_run else ""))
        if out["replaced"]:
            print(f"replaced in the target, review each against the branch's own changes: {', '.join(out['replaced'])}")
        if out["rewritten"]:
            print(f"{len(out['rewritten'])} other files re-pointed")
        for t in out["tables"]:
            print(f"a table names a moved name, change it by hand: {t}")
        for t in out.get("by_hand", []):
            print(f"change it by hand: {t}")
        if out.get("unbound_before"):
            print(f"{table[name]['source']} already named, bound nowhere (not the move's): "
                  f"{', '.join(out['unbound_before'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
