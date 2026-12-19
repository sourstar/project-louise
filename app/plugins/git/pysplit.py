"""A Python file cut into its records (docs/06 §6.8, docs/09 §9.5 "A git
collection's record"): one for the module, one per top-level function and
class, one per method — EACH LINE OF THE FILE IN EXACTLY ONE OF THEM, so
the file is reproducible from its records and nothing is embedded twice.

The parser is Python's own `ast` (stdlib: the interpreter's grammar, exact,
no new dependency). *Standard alternative, written down:* tree-sitter, one
grammar per language, when a second language matters (06 §6.8); adopting
it is a new parser version.

Pure: text in, units out. No I/O.

Assignment of lines:
  - a top-level `def`/`async def` owns its span — first decorator to last
    line — with every comment inside it; a nested function or class stays
    in it;
  - a top-level `class` owns its span except the spans of its methods (the
    `def`s directly in its body, decorators included); a class nested in a
    class stays in it, methods and all;
  - the module owns every other line: its docstring, imports, constants,
    module-level code, and the comments and blank lines between symbols.
"""
from __future__ import annotations

import ast
import builtins
import re
from dataclasses import dataclass, field

KIND_MODULE, KIND_CLASS, KIND_FUNCTION, KIND_METHOD = "module", "class", "function", "method"
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BUILTINS = frozenset(dir(builtins))


@dataclass
class Unit:
    """One record's share of a Python file."""
    qualname: str                       # "" for the module's own record
    kind: str
    lines: list[int]                    # the 1-based line numbers this unit owns, ascending
    decorators: list[str] = field(default_factory=list)
    bases: list[str] = field(default_factory=list)
    signature: str | None = None
    all: list[str] | None = None
    node: ast.AST | None = None         # the def/class (None for the module)

    @property
    def span(self) -> list[int]:
        """`extra.lines`: [first, last] of the record's own lines; for the
        module, the file's span (09 §9.5)."""
        return [self.lines[0], self.lines[-1]] if self.lines else [1, 1]


def module_name(path: str) -> str | None:
    """`app/store/db.py` -> `app.store.db`, `app/hold/__init__.py` -> `app.hold`; None
    where a component is not an identifier (a script, `tools/foo-bar.py`)."""
    if not path.endswith(".py"):
        return None
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts or not all(_IDENT.match(p) for p in parts):
        return None
    return ".".join(parts)


def _start(node: ast.AST) -> int:
    decos = getattr(node, "decorator_list", None) or []
    return min([node.lineno] + [d.lineno for d in decos])


def _src(lines: list[str], node: ast.AST) -> str:
    seg = ast.get_source_segment("\n".join(lines), node)
    return seg if seg is not None else ast.unparse(node)


def _signature(lines: list[str], node) -> str:
    """The `def` line through its colon, as written (may span lines)."""
    first = node.lineno
    last = max(first, node.body[0].lineno) if node.body else node.end_lineno
    text = "\n".join(lines[first - 1:last])
    start = text.find("def ")
    depth, head, quote = 0, text, None
    for i in range(max(start, 0), len(text)):
        ch = text[i]
        if quote:                       # a string default: its colons are not the header's
            if ch == quote and text[i - 1] != "\\":
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == ":" and depth == 0:
            head = text[:i + 1]
            break
    return "\n".join(line.rstrip() for line in head.split("\n")).strip()


def _all_of(tree: ast.Module) -> list[str] | None:
    """A module's `__all__` where it is a literal list or tuple of strings."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__"
                                                for t in node.targets):
            v = node.value
            if isinstance(v, (ast.List, ast.Tuple)) and all(
                    isinstance(e, ast.Constant) and isinstance(e.value, str) for e in v.elts):
                return [e.value for e in v.elts]
            return None
    return None


def _dedupe(name: str, seen: dict[str, int]) -> str:
    """09 §9.5: a name defined twice in one file takes `~<n>` from its
    second definition on, in file order."""
    n = seen.get(name, 0) + 1
    seen[name] = n
    return name if n == 1 else f"{name}~{n}"


def split(text: str) -> list[Unit]:
    """The file's units, module first, then in file order. Raises
    SyntaxError where `ast` refuses the file (06 §6.8: it is then one
    record, the whole file)."""
    tree = ast.parse(text)
    lines = text.split("\n")
    n_lines = len(lines) if not text.endswith("\n") else len(lines) - 1
    n_lines = max(n_lines, 1)
    owned: set[int] = set()
    units: list[Unit] = []
    seen: dict[str, int] = {}
    for node in tree.body:
        if isinstance(node, _FUNCS):
            span = set(range(_start(node), node.end_lineno + 1))
            owned |= span
            units.append(Unit(_dedupe(node.name, seen), KIND_FUNCTION, sorted(span),
                              decorators=[_src(lines, d) for d in node.decorator_list],
                              signature=_signature(lines, node), node=node))
        elif isinstance(node, ast.ClassDef):
            span = set(range(_start(node), node.end_lineno + 1))
            owned |= span
            cls = Unit(_dedupe(node.name, seen), KIND_CLASS, [],
                       decorators=[_src(lines, d) for d in node.decorator_list],
                       bases=[_src(lines, b) for b in node.bases]
                       + [f"{k.arg}={_src(lines, k.value)}" if k.arg else f"**{_src(lines, k.value)}"
                          for k in node.keywords],
                       node=node)
            methods: list[Unit] = []
            mseen: dict[str, int] = {}
            for sub in node.body:
                if isinstance(sub, _FUNCS):
                    mspan = set(range(_start(sub), sub.end_lineno + 1))
                    span -= mspan
                    methods.append(Unit(f"{cls.qualname}.{_dedupe(sub.name, mseen)}", KIND_METHOD,
                                        sorted(mspan),
                                        decorators=[_src(lines, d) for d in sub.decorator_list],
                                        signature=_signature(lines, sub), node=sub))
            cls.lines = sorted(span)
            units.append(cls)
            units.extend(methods)
    module = Unit("", KIND_MODULE, [i for i in range(1, n_lines + 1) if i not in owned],
                  all=_all_of(tree))
    return [module] + units


def text_of(text: str, unit: Unit) -> str:
    """The unit's lines, in file order, joined by LF: its record's text
    before §9.5's cleaning."""
    lines = text.split("\n")
    return "\n".join(lines[i - 1] for i in unit.lines if i - 1 < len(lines))


# ---------------------------------------------------------------------------
# what the source states about other code: imports and calls, AS WRITTEN

def _dotted(node: ast.AST) -> str | None:
    """`a.b.c` for a Name/Attribute chain, else None (a call on a call's
    result, a subscript: dynamic, no edge)."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _resolve_relative(package: str | None, module: str | None, level: int) -> str | None:
    """`from ..x import y` in package `a.b.c` -> `a.b.x`; None if it climbs
    past the top."""
    if level == 0:
        return module
    if not package:
        return None
    parts = package.split(".")
    if level - 1 >= len(parts):
        return None
    head = ".".join(parts[:len(parts) - (level - 1)])
    return f"{head}.{module}" if module else head


def imports_of(tree: ast.Module, package: str | None) -> list[tuple[str, str | None, str]]:
    """Every module-level import statement's bindings, in file order:
    `(module, name or None, bound name)` with relative imports made
    absolute against `package`. Imports inside a function are that
    function's (`calls_of` reads its own)."""
    out: list[tuple[str, str | None, str]] = []
    for node in tree.body:
        out.extend(_import_bindings(node, package))
    return out


def _import_bindings(node, package):
    out = []
    if isinstance(node, ast.Import):
        for a in node.names:
            out.append((a.name, None, a.asname or a.name.split(".")[0]))
    elif isinstance(node, ast.ImportFrom):
        mod = _resolve_relative(package, node.module, node.level or 0)
        if mod is None:
            return out
        for a in node.names:
            if a.name == "*":
                continue
            out.append((mod, a.name, a.asname or a.name))
    elif isinstance(node, (ast.If, ast.Try)):
        for sub in getattr(node, "body", []) + getattr(node, "orelse", []) + \
                [h for h in getattr(node, "handlers", [])] + getattr(node, "finalbody", []):
            if isinstance(sub, ast.ExceptHandler):
                for s in sub.body:
                    out.extend(_import_bindings(s, package))
            else:
                out.extend(_import_bindings(sub, package))
    return out


def calls_of(node: ast.AST) -> list[str]:
    """The callees a function or method body names, AS WRITTEN, in first
    appearance order, once each. A nested def's calls are its parent's (it
    is in the parent's record)."""
    seen: dict[str, None] = {}
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            name = _dotted(sub.func)
            if name is not None:
                seen.setdefault(name, None)
    # ast.walk is breadth-first; order by position for a stable, readable list
    pos: dict[str, tuple[int, int]] = {}
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            name = _dotted(sub.func)
            if name is not None:
                p = (sub.lineno, sub.col_offset)
                if name not in pos or p < pos[name]:
                    pos[name] = p
    return sorted(seen, key=lambda n: pos[n])


def local_imports(node: ast.AST, package: str | None) -> list[tuple[str, str | None, str]]:
    """Imports written inside a function body, bound for its own calls."""
    out = []
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Import, ast.ImportFrom)):
            out.extend(_import_bindings(sub, package))
    return out


def is_builtin(name: str) -> bool:
    return name in _BUILTINS
