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

    python -m tools.layout            the check; exit 0 when the layout holds
    python -m tools.layout --upward   today's upward and sideways imports,
                                      as the [debt] block of the table
    python -m tools.layout --config   the contract import-linter is given
"""
from __future__ import annotations

import argparse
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


# ── the imports (grimp) ────────────────────────────────────────────────────
def graph_of(package: str = "app") -> Any:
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
    graph = graph_of(package)
    faults = init_faults(layout, graph, package)
    up, side = breaking_today(layout, graph, package)
    faults += [f"{a} -> {b} is listed as debt and does not break the rule" for a, b in
               sorted((set(layout.upward) - set(up)) | (set(layout.sideways) - set(side)))]
    kept, report = lint(config_text(layout, names, package))
    return faults if kept else faults + [report]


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
    print("the layout holds" if not faults else "THE LAYOUT DOES NOT HOLD")
    return 0 if not faults else 1


if __name__ == "__main__":
    sys.exit(main())
