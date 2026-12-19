"""A MOVE CHANGES NO STATEMENT — COUNTED, not read off a diff
(docs/notes/architecture-layout.md, stage 6c).

    python -m tools.layout_same <before> <after> app/node/worker.py
    python -m tools.layout_same <before> <after> <its path before>=<its path after>

The def mover (tools/layout_move.py) takes statements out of a module and
re-points what names them. Its own check is that everything still parses and
binds. This asks the other half, of the real tree and after the fact: is every
top-level statement the source held at <before> a statement of the source or
of one of its targets at <after>, THE SAME SYNTAX TREE — but for what a move
must change:

  - the module a name is reached through: `worker_embed.name` is `name`,
    read off each file's own imports of the source and its targets (so an
    alias the mover had to choose is followed);
  - how an import is spelled: `from ..store import db` and `from app.store
    import db` are one statement, and so is one inside a function;
  - the imports at a module's top and a new module's docstring, which are
    not moved but carried.

And of every `worker_embed.name` it folded: that `name` is bound at the top
of THAT module — a use re-pointed to the wrong target is two statements that
read the same and an AttributeError the first time the line runs.

A diff of ten thousand moved lines is read by nobody. Two multisets of
`ast.dump` are equal or they are not, and what differs is named.

The targets are the rows of tools/layout_moves.toml whose source is the
module (`layout_move.here` gives where each is now). The second form names a
source whose path changed between the two commits (the module move).

THE STANDARD, and why not: a refactoring engine's own guarantee (rope's
`MoveGlobal` is behaviour-preserving by construction) needs the engine, a
dependency not granted; `git diff --color-moved` shows moved LINES and cannot
fold the prefix every use of a moved name gained.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from tools import layout_move

ROOT = Path(__file__).resolve().parents[1]


def _dotted(path: str) -> tuple[str, ...]:
    return tuple(Path(path).with_suffix("").parts)


def _absolute(node: ast.ImportFrom, package: tuple[str, ...]) -> str:
    """The module an import names, absolute: `from ..store import db` in
    app/node/x.py is `app.store`."""
    if not node.level:
        return node.module or ""
    base = package[:len(package) - (node.level - 1)]
    return ".".join([*base, *((node.module or "").split(".") if node.module else [])])


def _aliases(tree: ast.Module, package: tuple[str, ...], modules: frozenset[str]) -> dict[str, str]:
    """`{name: module}`: the names this file reaches the source or a target through."""
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            base = _absolute(node, package)
            for a in node.names:
                if f"{base}.{a.name}" in modules:
                    found[a.asname or a.name] = f"{base}.{a.name}"
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name in modules and a.asname:
                    found[a.asname] = a.name
    return found


class _Fold(ast.NodeTransformer):
    def __init__(self, aliases: dict[str, str], package: tuple[str, ...]) -> None:
        self.aliases, self.package = aliases, package
        self.reached: set[tuple[str, str]] = set()       # (module, name) of every use folded

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.value, ast.Name) and node.value.id in self.aliases:
            self.reached.add((self.aliases[node.value.id], node.attr))
            return ast.Name(id=node.attr, ctx=node.ctx)
        return node

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST:
        return ast.ImportFrom(module=_absolute(node, self.package), names=node.names, level=0)


def _label(node: ast.stmt) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    stored = [t.id for t in ast.walk(node) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)]
    return stored[0] if stored else f"<{type(node).__name__.lower()} at line {node.lineno}>"


def statements(text: str, path: str, modules: Iterable[str],
               reached: set[tuple[str, str]] | None = None) -> dict[str, list[str]]:
    """`{dump: [label, …]}` of a file's top-level statements, folded. Its
    opening docstring and its top-level imports are not statements here.
    `reached` takes the (module, name) of every use that was folded."""
    package = _dotted(path)[:-1]
    tree = ast.parse(text)
    fold = _Fold(_aliases(tree, package, frozenset(modules)), package)
    if reached is not None:
        fold.reached = reached
    out: dict[str, list[str]] = {}
    for i, node in enumerate(tree.body):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if i == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        label = _label(node)
        out.setdefault(ast.dump(fold.visit(node)), []).append(label)
    return out


@dataclass
class Report:
    before: int = 0
    same: int = 0
    changed: list[str] = field(default_factory=list)   # a statement of <before> that is nowhere at <after>
    added: list[str] = field(default_factory=list)     # one at <after> the source never held
    unbound: list[str] = field(default_factory=list)   # `module.name` used, and the module binds no such name
    reached: int = 0                                   # the distinct `module.name` that were folded

    @property
    def holds(self) -> bool:
        return not self.changed and not self.added and not self.unbound


def compare(before: tuple[str, str], after: dict[str, str]) -> Report:
    """`before` is (path, text) of the source; `after` is {path: text} of the
    source and its targets."""
    modules = {".".join(_dotted(p)) for p in (before[0], *after)}
    old = Counter({d: len(v) for d, v in statements(before[1], before[0], modules).items()})
    old_labels = statements(before[1], before[0], modules)
    new: Counter[str] = Counter()
    new_labels: dict[str, list[str]] = {}
    reached: set[tuple[str, str]] = set()
    for path, text in after.items():
        for dump, labels in statements(text, path, modules, reached).items():
            new[dump] += len(labels)
            new_labels.setdefault(dump, []).extend(f"{path}:{label}" for label in labels)
    r = Report(before=sum(old.values()), same=sum((old & new).values()), reached=len(reached))
    r.changed = sorted(label for dump in (old - new) for label in old_labels[dump])
    r.added = sorted(label for dump in (new - old) for label in new_labels[dump])
    binds = {".".join(_dotted(path)): layout_move._bound(ast.parse(text).body)[0] for path, text in after.items()}
    r.unbound = sorted(f"{module}.{name}" for module, name in reached if name not in binds.get(module, ()))
    return r


def _show(root: Path, commit: str, path: str) -> str:
    return subprocess.run(["git", "-C", str(root), "show", f"{commit}:{path}"], check=True,
                          capture_output=True, text=True).stdout


def targets(source: str, root: Path = ROOT) -> list[str]:
    """Where the rows whose source is this module put what they took."""
    out: list[str] = []
    for row in layout_move.rows(root / "tools" / "layout_moves.toml").values():
        if row.get("kind") == "modules":
            continue
        at = layout_move.here(row, root)
        if at["source"] == source and at["target"] not in out:
            out.append(at["target"])
    return out


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    before, after, source = args
    was, _, now = source.partition("=")
    now = now or was
    parts = targets(now, root)
    r = compare((was, _show(root, before, was)), {p: _show(root, after, p) for p in (now, *parts)})
    print(f"{was} at {before[:12]}: {r.before} statements; at {after[:12]} in {now} and {len(parts)} "
          f"target(s): {r.same} the same; {r.reached} names reached through another of them, "
          f"{r.reached - len(r.unbound)} bound there")
    for label in r.changed:
        print(f"   not the statement it was, or gone: {label}")
    for label in r.added:
        print(f"   not of the source: {label}")
    for label in r.unbound:
        print(f"   names nothing: {label}")
    return 0 if r.holds else 1


if __name__ == "__main__":
    raise SystemExit(main())
