"""THE LAYOUT OF app/, CHECKED — `python -m tools.layout`.

docs/07 §7.4 (amended 2026-12-18) gives app/ seven layers and one rule: a
module imports its own layer and the layers below it. The table of which
module is in which layer is `app/layout.toml`; this module turns it into a
contract and has the STANDARD TOOL check it (CLAUDE.md, "Do not reinvent
the wheel"; operator, 2026-12-18: "D plus import-linter"):

- **import-linter** (https://import-linter.readthedocs.io, 2.18) and its
  `layers` contract: a module of a lower layer does not import a higher
  one. It reads the imports inside functions too, and names each with its
  line. Its `ignored_imports` is today's debt (`[debt] upward`), and its
  `unmatched_ignored_imports_alerting = error` is what makes that list one
  that only shrinks: an entry whose import is gone fails the check.
- its `forbidden` contract, for two layers that stand BESIDE each other
  (`share` and `ask`: neither imports the other);
- **grimp**, the import graph import-linter is built on, for the three
  things a contract cannot say: that every module has a row, that every
  row names a module, and that the `__init__` of a package split between
  layers imports nothing above its own row.

WHAT IS OURS, and why: the table's own form. import-linter wants one line
of absolute names per layer — 500 names, no comment possible — and cannot
give a package to one layer and three of its modules to another. The table
says `hold` and `hold.codex`; `rows` writes the names out.

A DEVELOPMENT TOOL: import-linter is in requirements-dev.txt (the test
image), never in the app's image, and nothing under app/ imports this.

WHERE THE TWO ARE NOT INSTALLED — the app's own image, a deploy tree checked
before its test image exists — THE RULE IS STILL CHECKED, and the command
says by what. The imports are read from the files with `ast` (`plain_graph`:
every `import` and `from … import`, inside functions too, resolved as grimp
resolves them), and what breaks the rule is this module's own comparison of
each import's two layers (`breaking_today`), held against the debt both
ways. It is the same verdict, not a weaker one: with every module in a row,
a chain from a lower layer to a higher one has a direct upward import in
it, and the `forbidden` contracts are asked of direct imports only. A test
holds the plain reading to grimp's graph, module for module, wherever grimp
is (tests/test_layout.py). The standard tool stays the check where it is
installed: its report names the line of each import, and ours does not.
München, 2026-12-19: `python -m tools.layout` on a deploy tree, in the live
image, ended on `No module named 'grimp'` after being told it needed
nothing installed.

    python -m tools.layout            the check; exit 0 when the layout holds
    python -m tools.layout --upward   today's upward and sideways imports,
                                      as the [debt] block of the table
    python -m tools.layout --config   the contract import-linter is given
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import io
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "app" / "layout.toml"


class LayoutError(ValueError):
    """The table itself is wrong: a name twice, a `beside` that names nothing."""


@dataclass(frozen=True)
class Layer:
    name: str
    what: str
    level: int                    # 0 is the lowest
    members: tuple[str, ...]      # as the table writes them, without the package
    beside: str | None = None


@dataclass(frozen=True)
class Layout:
    layers: tuple[Layer, ...]     # highest first, as the table lists them
    upward: tuple[tuple[str, str], ...]
    sideways: tuple[tuple[str, str], ...]

    def by_member(self) -> dict[str, Layer]:
        return {m: layer for layer in self.layers for m in layer.members}

    def owner(self, name: str) -> Layer | None:
        """The layer of `name` (no package prefix): the row of the name itself,
        or of the nearest package above it that has one."""
        rows = self.by_member()
        parts = name.split(".")
        for n in range(len(parts), 0, -1):
            layer = rows.get(".".join(parts[:n]))
            if layer is not None:
                return layer
        return None


def _pairs(lines: Iterable[str]) -> tuple[tuple[str, str], ...]:
    out = []
    for line in lines:
        a, sep, b = line.partition("->")
        if not sep or not a.strip() or not b.strip():
            raise LayoutError(f"not `a -> b`: {line!r}")
        out.append((a.strip(), b.strip()))
    if len(set(out)) != len(out):
        raise LayoutError("the same import is listed twice")
    return tuple(out)


def load(path: Path = TABLE) -> Layout:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    listed: list[dict[str, Any]] = raw.get("layer", [])
    steps = 0                      # how many layers down from the top
    depth: dict[str, int] = {}
    for i, row in enumerate(listed):
        beside = row.get("beside")
        if beside is not None:
            if i == 0 or listed[i - 1]["name"] != beside:
                raise LayoutError(f"{row['name']}: `beside` names the layer just above it")
            depth[row["name"]] = depth[beside]
        else:
            depth[row["name"]] = steps
            steps += 1
    layers = tuple(Layer(name=row["name"], what=row.get("what", ""),
                         level=steps - 1 - depth[row["name"]],
                         members=tuple(row["members"]), beside=row.get("beside"))
                   for row in listed)
    seen: dict[str, str] = {}
    for layer in layers:
        for m in layer.members:
            if m in seen:
                raise LayoutError(f"{m} has two rows: {seen[m]} and {layer.name}")
            seen[m] = layer.name
    debt = raw.get("debt", {})
    return Layout(layers, _pairs(debt.get("upward", [])), _pairs(debt.get("sideways", [])))


# ── the modules, from the files ────────────────────────────────────────────
def modules(package_dir: Path = ROOT / "app") -> list[str]:
    """Every module of the package, without its prefix: `hold.codex` for
    hold/codex.py, `hold` for hold/__init__.py. Read from the files, so the
    table's own rules are checked where import-linter is not installed."""
    out = []
    for path in package_dir.rglob("*.py"):
        parts = path.relative_to(package_dir).with_suffix("").parts
        if any(not (package_dir.joinpath(*parts[:n]) / "__init__.py").is_file() for n in range(1, len(parts))):
            continue                   # not in a package: nothing imports it by name
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            out.append(".".join(parts))
    return sorted(out)


def without_a_row(layout: Layout, names: Iterable[str]) -> list[str]:
    return [m for m in names if layout.owner(m) is None]


def rows_naming_nothing(layout: Layout, names: Iterable[str]) -> list[str]:
    have = set(names)
    return sorted(m for m in layout.by_member() if m not in have)


def split_packages(layout: Layout) -> list[str]:
    """Packages whose modules are not all in one layer: a row of their own
    and a row for something inside them."""
    table = layout.by_member()
    return sorted(m for m in table if any(o.startswith(m + ".") for o in table))


def rows(layout: Layout, names: Iterable[str], package: str = "app") -> dict[str, list[str]]:
    """The names import-linter is given, by layer: a row as it is where the
    whole package is in one layer, its children one by one where it is split
    (import-linter reads a package's name as the package and all inside)."""
    table = layout.by_member()
    have = sorted(names)
    out: dict[str, list[str]] = {layer.name: [] for layer in layout.layers}

    def emit(name: str, layer: Layer) -> None:
        if not any(o.startswith(name + ".") for o in table):
            out[layer.name].append(f"{package}.{name}")
            return
        for child in have:
            if child.startswith(name + ".") and "." not in child[len(name) + 1:] and child not in table:
                emit(child, layer)

    for name, layer in table.items():
        emit(name, layer)
    return {k: sorted(v) for k, v in out.items()}


# ── the imports (grimp; the files themselves where it is not installed) ────
def installed(name: str) -> bool:
    """Whether `name` imports here: asked by importing it, so that a name
    hidden from this process is absent as an uninstalled one is."""
    try:
        __import__(name)
    except ImportError:
        return False
    return True


class PlainGraph:
    """The three things this module asks of grimp's graph — the modules, what
    one imports directly, what imports it directly — read from the files."""

    def __init__(self, imports: dict[str, set[str]]) -> None:
        self.modules = frozenset(imports)
        self._imports = imports
        self._importers: dict[str, set[str]] = {m: set() for m in imports}
        for module, found in imports.items():
            for other in found:
                self._importers[other].add(module)

    def find_modules_directly_imported_by(self, module: str) -> set[str]:
        return set(self._imports[module])

    def find_modules_that_directly_import(self, module: str) -> set[str]:
        return set(self._importers[module])


def plain_graph(package_dir: Path = ROOT / "app") -> PlainGraph:
    """The package's own imports, by `ast`: every `import` and `from … import`
    of a file, wherever it stands in it. `from a import b` is an import of
    `a.b` where that is a module, of `a` otherwise; what is outside the
    package is left out. grimp's rules, and a test holds the two equal."""
    package = package_dir.name
    paths = {package: package_dir / "__init__.py"}
    for name in modules(package_dir):
        at = package_dir.joinpath(*name.split("."))
        paths[f"{package}.{name}"] = at / "__init__.py" if at.is_dir() else at.with_suffix(".py")
    imports: dict[str, set[str]] = {}
    for module, path in paths.items():
        found: set[str] = set()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    above = module.split(".")
                    if path.name != "__init__.py":
                        above = above[:-1]
                    above = above[:len(above) - (node.level - 1)]
                    base = ".".join(above + ([node.module] if node.module else []))
                for alias in node.names:
                    inside = f"{base}.{alias.name}"
                    found.add(inside if inside in paths else base)
        imports[module] = {m for m in found if m in paths}       # itself too, where it names itself: as grimp
    return PlainGraph(imports)


def graph_of(package: str = "app", package_dir: Path | None = None) -> Any:
    """grimp's graph where grimp is installed, the plain reading where not."""
    if not installed("grimp"):
        return plain_graph(package_dir if package_dir is not None else ROOT / package)
    import grimp
    return grimp.build_graph(package, cache_dir=None)


def _short(package: str, module: str) -> str:
    return module[len(package) + 1:]


def init_faults(layout: Layout, graph: Any, package: str = "app") -> list[str]:
    """The `__init__` of a split package cannot be named in a contract without
    its children, so it is read here: it imports nothing above its own row,
    and nothing below its row imports it."""
    faults = []
    for name in split_packages(layout):
        mine = layout.owner(name)
        full = f"{package}.{name}"
        assert mine is not None
        for other in sorted(graph.find_modules_directly_imported_by(full)):
            theirs = layout.owner(_short(package, other))
            if theirs is not None and theirs.level > mine.level:
                faults.append(f"{name}/__init__ ({mine.name}) imports {_short(package, other)} ({theirs.name})")
        for other in sorted(graph.find_modules_that_directly_import(full)):
            theirs = layout.owner(_short(package, other))
            if theirs is not None and theirs.level < mine.level:
                faults.append(f"{_short(package, other)} ({theirs.name}) imports {name}/__init__ ({mine.name})")
    return faults


def breaking_today(layout: Layout, graph: Any, package: str = "app",
                   ) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(upward, sideways): the imports that break the rule in the code as it
    is — what `[debt]` must list, no more and no less."""
    inits = set(split_packages(layout))
    up, side = [], []
    for mine in sorted(graph.modules):
        a = _short(package, mine)
        la = layout.owner(a) if a else None
        if la is None or a in inits:
            continue
        for full in graph.find_modules_directly_imported_by(mine):
            b = _short(package, full)
            lb = layout.owner(b) if b else None
            if lb is None or b in inits:
                continue
            if lb.level > la.level:
                up.append((a, b))
            elif lb.level == la.level and lb.name != la.name:
                side.append((a, b))
    return sorted(up), sorted(side)


# ── the contract (import-linter) ───────────────────────────────────────────
def _block(lines: Iterable[str]) -> str:
    return "".join(f"\n    {line}" for line in lines)


def config_text(layout: Layout, names: Iterable[str], package: str = "app") -> str:
    names = rows(layout, names, package)
    levels: dict[int, list[str]] = {}
    for layer in layout.layers:
        levels.setdefault(layer.level, []).extend(names[layer.name])
    out = [f"[importlinter]\nroot_package = {package}\n"]
    out.append("[importlinter:contract:layers]\n"
               "name = imports go down (app/layout.toml)\n"
               "type = layers\n"
               "layers =" + _block(" : ".join(sorted(levels[n]))
                                   for n in sorted(levels, reverse=True) if levels[n]) + "\n"
               "ignored_imports =" + _block(f"{package}.{a} -> {package}.{b}" for a, b in layout.upward) + "\n"
               "unmatched_ignored_imports_alerting = error\n")
    for layer in layout.layers:
        if layer.beside is None:
            continue
        for src, dst in ((layer.name, layer.beside), (layer.beside, layer.name)):
            own = [(a, b) for a, b in layout.sideways
                   if getattr(layout.owner(a), "name", None) == src
                   and getattr(layout.owner(b), "name", None) == dst]
            out.append(f"[importlinter:contract:{src}-not-{dst}]\n"
                       f"name = {src} does not import {dst}: they stand beside each other\n"
                       "type = forbidden\n"
                       "source_modules =" + _block(names[src]) + "\n"
                       "forbidden_modules =" + _block(names[dst]) + "\n"
                       "allow_indirect_imports = true\n"
                       "ignored_imports =" + _block(f"{package}.{a} -> {package}.{b}" for a, b in own) + "\n"
                       "unmatched_ignored_imports_alerting = error\n")
    return "\n".join(out)


def lint(text: str) -> tuple[bool, str]:
    """import-linter on a contract: (kept, its report). No cache is written."""
    from importlinter import cli
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "importlinter.ini"
        path.write_text(text, encoding="utf-8")
        seen = io.StringIO()
        with contextlib.redirect_stdout(seen), contextlib.redirect_stderr(seen):
            code = cli.lint_imports(config_filename=str(path), no_cache=True, no_logo=True)
    return code == 0, seen.getvalue()


def table_faults(layout: Layout, names: Iterable[str]) -> list[str]:
    """What is wrong with the table against the files; no tool needed."""
    names = list(names)
    return ([f"{m} has no row in the table" for m in without_a_row(layout, names)]
            + [f"the row {m} names no module" for m in rows_naming_nothing(layout, names)])


def check(layout: Layout, package_dir: Path = ROOT / "app") -> list[str]:
    """Everything wrong with the layout, in words; empty when it holds."""
    package = package_dir.name
    names = modules(package_dir)
    faults = table_faults(layout, names)
    if faults:
        return faults                  # a contract cannot be written from a wrong table
    graph = graph_of(package, package_dir)
    faults = init_faults(layout, graph, package)
    up, side = breaking_today(layout, graph, package)
    faults += [f"{a} -> {b} is listed as debt and does not break the rule" for a, b in
               sorted((set(layout.upward) - set(up)) | (set(layout.sideways) - set(side)))]
    if not by_the_standard_tool():
        return faults + unlisted(layout, up, side, package)
    kept, report = lint(config_text(layout, names, package))
    return faults if kept else faults + [report]


def by_the_standard_tool() -> bool:
    """Whether import-linter gives the verdict here (it needs grimp too)."""
    return installed("grimp") and installed("importlinter")


def unlisted(layout: Layout, up: Iterable[tuple[str, str]], side: Iterable[tuple[str, str]],
             package: str = "app") -> list[str]:
    """The imports that break the rule and are not today's debt: what the
    contracts would name, said by this module where import-linter is not
    installed."""
    out = []
    for a, b in sorted(set(up) - set(layout.upward)):
        la, lb = layout.owner(a), layout.owner(b)
        assert la is not None and lb is not None
        out.append(f"{package}.{a} -> {package}.{b}: {la.name} is below {lb.name}, "
                   "and the import is not listed as debt")
    for a, b in sorted(set(side) - set(layout.sideways)):
        la, lb = layout.owner(a), layout.owner(b)
        assert la is not None and lb is not None
        out.append(f"{package}.{a} -> {package}.{b}: {la.name} and {lb.name} stand beside each other, "
                   "and the import is not listed as debt")
    return out


# ── the command ────────────────────────────────────────────────────────────
def debt_block(layout: Layout, graph: Any, package: str = "app") -> str:
    up, side = breaking_today(layout, graph, package)

    def listed(name: str, pairs: list[tuple[str, str]]) -> list[str]:
        groups: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for a, b in pairs:
            la, lb = layout.owner(a), layout.owner(b)
            assert la is not None and lb is not None
            groups.setdefault((la.name, lb.name), []).append((a, b))
        order = {layer.name: i for i, layer in enumerate(layout.layers)}
        lines = [f"{name} = ["]
        for (src, dst), found in sorted(groups.items(), key=lambda kv: (-order[kv[0][0]], order[kv[0][1]])):
            lines.append(f"    # {src} -> {dst}: {len(found)}")
            lines += [f'    "{a} -> {b}",' for a, b in found]
        return lines + ["]"]

    return "\n".join(["[debt]", f"# {len(up)} upward, {len(side)} sideways"]
                     + listed("upward", up) + listed("sideways", side)) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.layout", description=__doc__.split("\n\n")[0])
    parser.add_argument("--upward", action="store_true", help="print today's [debt] block")
    parser.add_argument("--config", action="store_true", help="print the import-linter contract")
    args = parser.parse_args(argv)
    layout = load()
    if args.upward:
        print(debt_block(layout, graph_of()), end="")
        return 0
    if args.config:
        print(config_text(layout, modules()), end="")
        return 0
    faults = check(layout)
    found = modules()
    for layer in layout.layers:
        print(f"{layer.level} {layer.name:9s} {sum(layout.owner(m) is layer for m in found):4d} modules")
    print(f"{len(layout.upward)} upward and {len(layout.sideways)} sideways imports listed as debt")
    for fault in faults:
        print(fault, file=sys.stderr)
    if not by_the_standard_tool():
        print("checked by this module's own reading of the files: import-linter and grimp "
              "are not installed here (requirements-dev.txt)")
    print("the layout holds" if not faults else "THE LAYOUT DOES NOT HOLD")
    return 0 if not faults else 1


if __name__ == "__main__":
    sys.exit(main())
