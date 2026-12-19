"""THE MODULES DIRECTLY UNDER app/, EACH INTO THE PACKAGE OF ITS LAYER, and
everything that named one re-pointed — by script, and re-runnable
(docs/notes/architecture-layout.md §10, stage 6c; docs/07 §7.4: "the modules
directly under `app/` move into their packages as the last stage").

    python -m tools.layout_modules --dry-run    what would move, nothing written
    python -m tools.layout_modules              the move, then what still says an old name
    python -m tools.layout_modules --check      only that: an old name left, an import that resolves to nothing

It is the last row of tools/layout_moves.toml (`kind = "modules"`), so
`python -m tools.layout_move all` and the merge of `main` across the moves
(tools/layout_merge.py) make it with the others.

WHERE A MODULE GOES. `app/<name>.py` whose row in app/layout.toml is in
layer L goes to `app/<L>/<name>.py`: `db` to `app/store/db.py`, `worker` to
`app/node/worker.py`, `retrieval` to `app/ask/retrieval.py`. The table of
what moved is `app/_moved.py` (old name -> new), WRITTEN HERE and read here:
on another tree — `main`, at a merge — the moves made are this checkout's
table, so both sides of the merge are in the same coordinates. A module
`main` added since has no row yet: it stays where it is until the merge
gives it one, and the next run moves it.

WHAT IS RE-POINTED, in every `.py` under app, tests, tools and deploy:
  - `from app import db`, `from app.db import connect`, `import app.db`, and
    the relative spellings (`from . import db`, `from .. import db`, `from
    ..db import connect`), an import of several names split by where each
    went; a moved module's own relative imports are spelled again from the
    package it is in now;
  - `app.db` in a string or a comment (`monkeypatch.setattr("app.db.connect",
    …)`, a docstring) and `app/db.py` anywhere, `"app" / "db.py"` in code;
  - a folder reached from a moved module's file: `Path(db.__file__).parent`
    meant app/ and becomes `.parents[1]`, `.parents[1]` becomes
    `.parents[2]` — only in a file whose import of `db` this run re-points,
    so a run again changes nothing.
In the tables (`.toml` under app and tools): `app.db:name`, `app/db.py`, the
bare `db:name` two of them use, and the value of a key that names a module
(`MODULE_KEYS`: the files table's `writer = "db"`). In prose and scripts (docs, CLAUDE.md,
`.md`, `.sh`, `.yaml`, the Dockerfile): the FILE's path only.

WHAT IS NOT: A COMMAND. `python -m app.louise` and `app.api:app` are what
the node's containers, its cron lines and the runbooks say; "it changes no
command" (the note, §8). A name after `-m`, the web server's target
(`app.<module>:app`, wherever it is written: the code that starts the web
and the code that knows its process by it say what the container says), and
every dotted name outside a `.py` or a table, stays, and `app/__init__.py`
makes the old name give the module (one object, never a copy). The old names
are for the outside: `--check` fails on one inside the tree.

WHAT IS NOT: ANOTHER PROGRAM'S NAME. `app.config` is also a METHOD OF THE
TRUENAS MIDDLEWARE (`c.call("app.config", APP)`, `midclt call app.update`):
its `app.` is the apps service of the host, not this package. A file that
speaks to the middleware (`MIDDLEWARE`: it names the client or `midclt`)
has its imports and the paths it names re-pointed, and no dotted name in
its strings or comments — the test that plays the middleware to a script
is such a file. The first run did not know this and wrote
`c.call("app.store.config", APP)` into five deploy scripts — the node's
deploy of 2026-12-19 stopped on it and rolled back — and tests/
test_deploy_middleware.py holds the methods the deploy calls to the ones
the middleware has.

WHAT IS NOT: BYTES THAT ARE AN IDENTITY, OR A MODEL FILE (`BYTES_STAY`).
The wrapper's code and a backend's tree are an engine's `image`, hashed at
every load (deploy/vega/vega_wrapper.py: "an upgrade is therefore a new
run"), and a model file changes on the operator's word alone. A comment
there that names a module's file keeps the path it had: nothing in those
files is read or written here, and `--check` asks only that their imports
resolve. The path is corrected when the file next changes for its own
reason.

RE-RUNNABLE. On a tree where the move is made it finds nothing to move and
nothing to re-point. After a merge brought an old name back (`main` wrote a
new `from app import db`), it re-points it.

THE STANDARD, and why not (CLAUDE.md, "do not reinvent the wheel"). rope's
`MoveModule` and LibCST's rename codemod do this; each is a development
dependency the operator has not granted, and neither rewrites the strings
the tests reach modules by, the tables or the documents. The names are read
with the standard library's `ast`, the strings with `tokenize`, and the
edits are positional, so nothing but an import statement or an old name
changes. The merge itself is git's (rename detection, `merge-tree`).
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
import tomllib
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parent.parent
#: where Python names a module
ALSO = ("app", "tests", "tools", "deploy")
#: where prose names a module's file
PROSE = ("docs",)
ROOT_FILES = ("CLAUDE.md", "README.md", "Dockerfile", "docker-compose.yaml", "pytest.ini")
#: `.jsonl`: a judged set that names the code's files (tools/measure/code_questions/louise.jsonl, held
#: to the tree by tests/tools/test_code_encoder_ab.py)
TEXT = {".md", ".toml", ".sh", ".yaml", ".yml", ".txt", ".ini", ".cfg", ".jsonl"}
#: files that say an old name ON PURPOSE: the two movers' own words and the
#: toy tree of this one's test are about a tree where nothing has moved yet
#: (the first run on the real tree rewrote them: the toy began half moved)
#: … and the package root, whose words are the old names it answers to
SAYS_OLD = ("tools/layout_modules.py", "tools/layout_move.py", "tests/test_layout_modules.py", "app/__init__.py")
#: files whose STRINGS are about another tree — a toy repository a test builds, whose `app/db.py` is
#: not ours: the imports follow, the strings and comments stay
STRINGS_STAY = ("tests/test_git_plugin.py", "tests/tools/test_code_encoder_ab.py")
#: what a file that speaks to the TrueNAS middleware names: there `app.config` is a method of the
#: host's apps service, so no dotted name of its strings and comments is a module of ours. The test
#: that plays the middleware to a deploy script names the client too (`if method == "app.config"`)
MIDDLEWARE = ("truenas_api_client", "midclt")
#: never read, never written: an engine's `image` is these bytes (the wrapper's code, a backend's
#: tree: deploy/vega/vega_wrapper.py `engine_manifest`), and a model file is the operator's to change
BYTES_STAY = ("deploy/vega/vega_wrapper.py", "deploy/vega/run.sh", "deploy/vega/stage/models/", "deploy/localai/",
              "deploy/madlad-translate/", "deploy/medcpt-rerank/", "deploy/dar-legal-it/")
#: tests that key a function as the tables do, `"db:connect"`, a whole string: re-pointed there and
#: nowhere else — `"fts:en"` is a leg and `"archive:arc"` a layer's rule in forty other files
BARE_STRINGS = ("tests/test_stage_rules.py", "tests/test_manifest_queries.py", "tests/hold/test_aspects.py")
#: a table's keys whose VALUE is a module of app/, bare (`writer = "text_index"`); every other key of
#: a table holds words, and some of them are spelled like a module (`kind = "derived"`, `name = "jobs"`)
MODULE_KEYS = {"app/collection_files.toml": ("writer",)}
#: never rewritten: the definitions' manifest stays in the coordinates of a
#: tree where nothing moved (tools/layout_move.py resolves it), the table, and
#: what says an old name on purpose
KEEP = ("tools/layout_moves.toml", "app/_moved.py", *SAYS_OLD)
#: flat modules that are not moved: the table the package root reads
STAY = ("_moved",)
#: the packages a layer's flat modules go to, and the ones made here
NEW_PACKAGES = ("format", "store", "engines", "node", "surfaces")
WIDTH = 118
#: the names code gives the package's folder, which a file is joined to
_APP_DIRS = ("APP", "APP_DIR", "app_dir")


def bytes_stay(rel: str) -> bool:
    """`rel` is a file of `BYTES_STAY`: not this move's to re-word."""
    return any(rel == b or (b.endswith("/") and rel.startswith(b)) for b in BYTES_STAY)


def speaks_middleware(text: str) -> bool:
    """The file talks to the TrueNAS middleware (`MIDDLEWARE`)."""
    return any(word in text for word in MIDDLEWARE)


class Refused(Exception):
    """The move may not be made as asked; the words say why."""


# ---- the table --------------------------------------------------------------------------------------

def table(root: Path = ROOT) -> dict[str, str]:
    """`app/_moved.py`'s MOVED, read without importing it."""
    path = root / "app" / "_moved.py"
    if not path.is_file():
        return {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        target = node.target if isinstance(node, ast.AnnAssign) else \
            node.targets[0] if isinstance(node, ast.Assign) else None
        if isinstance(target, ast.Name) and target.id == "MOVED" and node.value is not None:
            return dict(ast.literal_eval(node.value))
    return {}


def planned(root: Path = ROOT) -> dict[str, str]:
    """The modules still directly under `root/app` that have a row in its
    layout table: each to the package of its layer."""
    path = root / "app" / "layout.toml"
    if not path.is_file():
        return {}
    layer_of = {m: row["name"] for row in tomllib.loads(path.read_text(encoding="utf-8")).get("layer", [])
                for m in row["members"]}
    out = {}
    for f in sorted((root / "app").glob("*.py")):
        name = f.stem
        if name != "__init__" and name not in STAY and name in layer_of:
            out[name] = f"{layer_of[name]}.{name}"
    return out


def table_text(moved: dict[str, str], head: str) -> str:
    rows = "".join(f"    {old!r}: {new!r},\n" for old, new in sorted(moved.items())).replace("'", '"')
    return head[:head.index("MOVED: dict[str, str] = {")] + "MOVED: dict[str, str] = {\n" + rows + "}\n"


# ---- the names --------------------------------------------------------------------------------------

class Names:
    """The old names of a table, as the patterns that find them."""

    def __init__(self, moved: dict[str, str]) -> None:
        self.moved = moved
        keys = "|".join(sorted(map(re.escape, moved), key=len, reverse=True)) or r"(?!x)x"
        #: `app.db` — never after `-m `: that is a command, and so is `app.api:app`, the target the web
        #: server is given (uvicorn's `module:attribute`; the attribute is the application, `app`)
        self.dotted = re.compile(rf"""(?<![\w./-])(?<!-m )(?<!-m", ")(?<!-m', ')app\.({keys})(?![\w])(?!:app(?![\w]))""")
        #: `app/db.py`
        self.path = re.compile(rf"(?<![\w.-])app/({keys})\.py(?![\w])")
        #: `db:name`, the spelling two tables give a function
        self.bare = re.compile(rf"(?<![\w./-])({keys}):(?=[A-Za-z_])")
        #: `"db.py"`, a whole string
        self.file = re.compile(rf"^([rRuU]?)(['\"])({keys})\.py\2$")
        #: `"db:connect"`, `"db:Conn.execute:result"`, a whole string
        self.keyed = re.compile(rf"^([rRuU]?)(['\"])({keys})(:[A-Za-z_][\w.]*(?::[\w.]+)*)\2$")

    def new_path(self, old: str) -> str:
        return self.moved[old].replace(".", "/")

    def text(self, s: str, *, dotted: bool = True, bare: bool = False) -> str:
        s = self.path.sub(lambda m: f"app/{self.new_path(m.group(1))}.py", s)
        if dotted:
            s = self.dotted.sub(lambda m: f"app.{self.moved[m.group(1)]}", s)
        if bare:
            s = self.bare.sub(lambda m: f"{self.moved[m.group(1)]}:", s)
        return s


def _relative(pkg: str, base: str) -> str:
    """`base` as a module of package `pkg` spells it: `.`, `..store`, `...store.db`."""
    here, there = pkg.split("."), base.split(".")
    common = 0
    while common < min(len(here), len(there)) and here[common] == there[common]:
        common += 1
    return "." * (len(here) - common + 1) + ".".join(there[common:])


def _absolute(pkg: str, level: int, module: str | None) -> str | None:
    """What `from <level dots><module>` names, read in package `pkg`."""
    parts = pkg.split(".")
    if level - 1 > len(parts) - 1:
        return None
    return ".".join(parts[:len(parts) - (level - 1)] + (module.split(".") if module else []))


def _wrapped(head: str, names: list[str], indent: str) -> str:
    line = head + ", ".join(names)
    if len(indent) + len(line) <= WIDTH:
        return line
    rows, cur = [], ""
    for name in names:
        if cur and len(indent) + 4 + len(cur) + len(name) + 1 > WIDTH:
            rows.append(cur.rstrip())
            cur = ""
        cur += name + ", "
    rows.append(cur.rstrip().rstrip(","))
    return head + "(\n" + "".join(f"{indent}    {r}\n" for r in rows[:-1]) + f"{indent}    {rows[-1]})"


# ---- a Python file ----------------------------------------------------------------------------------

def rewrite_py(text: str, names: Names, *, old_pkg: str | None = None, new_pkg: str | None = None,
               strings: bool = True, keyed: bool = False, dotted: bool = True) -> str:
    """`text` with every old name re-pointed. `old_pkg`: the package the file
    was in (None outside app/: its relative imports are not app's); `new_pkg`:
    the one it is in after this run. `strings` False: its imports only — the
    strings and comments are about another tree (`STRINGS_STAY`). `keyed`:
    a whole string `"db:connect"` is the tables' spelling (`BARE_STRINGS`).
    `dotted` False: in its strings and comments a file's PATH follows and a
    dotted name does not — `app.config` there is another program's name
    (`MIDDLEWARE`)."""
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    src = text[len(bom):]
    moved = names.moved
    tree = ast.parse(src)
    lines = src.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    def at(lineno: int, col: int) -> int:       # ast counts columns in UTF-8 bytes
        return starts[lineno - 1] + len(lines[lineno - 1].encode("utf-8")[:col].decode("utf-8"))

    toks = list(tokenize.generate_tokens(io.StringIO(src).readline))

    def span(t: tokenize.TokenInfo) -> tuple[int, int]:
        return starts[t.start[0] - 1] + t.start[1], starts[t.end[0] - 1] + t.end[1]

    edits: list[tuple[int, int, str]] = []
    statements: list[tuple[int, int]] = []
    new_pkg = new_pkg or old_pkg
    file_moved = old_pkg is not None and new_pkg != old_pkg
    package_named = False                       # `import app…` binds the name `app` to the package here
    deeper: dict[str, int] = {}                 # a local name this run re-points to a module: how much deeper it lies

    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            if n.level and old_pkg is None:
                continue
            base = _absolute(old_pkg, n.level, n.module) if n.level else n.module   # type: ignore[arg-type]
            if not base or (base != "app" and not base.startswith("app.")):
                continue
            groups: list[tuple[str, list[ast.alias]]] = []

            def add(to: str, alias: ast.alias) -> None:
                for g in groups:
                    if g[0] == to:
                        g[1].append(alias)
                        return
                groups.append((to, [alias]))

            for alias in n.names:
                if base == "app":
                    add("app." + moved[alias.name].rpartition(".")[0] if alias.name in moved else "app", alias)
                    if alias.name in moved:
                        deeper[alias.asname or alias.name] = moved[alias.name].count(".")
                else:
                    add("app." + moved[base[4:]] if base[4:] in moved else base, alias)
            if all(to == base for to, _ in groups) and not (n.level and file_moved):
                continue
            s, e = at(n.lineno, n.col_offset), at(n.end_lineno, n.end_col_offset)     # type: ignore[arg-type]
            before = src[starts[n.lineno - 1]:s]
            indent = before if not before.strip() else None
            comments = [t.string for t in toks if t.type == tokenize.COMMENT and s <= span(t)[0] < e]
            out = []
            for to, aliases in groups:
                spelled = _relative(new_pkg, to) if n.level else to                   # type: ignore[arg-type]
                listed = [a.name + (f" as {a.asname}" if a.asname else "") for a in aliases]
                out.append(_wrapped(f"from {spelled} import ", listed, indent or ""))
            new = "; ".join(out) if indent is None else ("\n" + indent).join([*comments, *out])
            if new != src[s:e]:
                edits.append((s, e, new))
                statements.append((s, e))
        elif isinstance(n, ast.Import):
            package_named = package_named or any(
                a.asname is None and (a.name == "app" or a.name.startswith("app.")) for a in n.names)
            if not any(a.name.startswith("app.") and a.name[4:] in moved for a in n.names):
                continue
            s, e = at(n.lineno, n.col_offset), at(n.end_lineno, n.end_col_offset)     # type: ignore[arg-type]
            listed = [("app." + moved[a.name[4:]] if a.name.startswith("app.") and a.name[4:] in moved else a.name)
                      + (f" as {a.asname}" if a.asname else "") for a in n.names]
            edits.append((s, e, "import " + ", ".join(listed)))
            statements.append((s, e))
            deeper.update({a.asname: moved[a.name[4:]].count(".") for a in n.names
                           if a.asname and a.name.startswith("app.") and a.name[4:] in moved})
    if package_named:
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "app" \
                    and n.attr in moved:
                e = at(n.end_lineno, n.end_col_offset)                               # type: ignore[arg-type]
                edits.append((e - len(n.attr), e, moved[n.attr]))

    # A FOLDER REACHED FROM A MOVED MODULE'S FILE: `Path(web.__file__).parent / "static"` meant app/,
    # and the module now lies one folder further down. Only where THIS run re-points the name's
    # import — a file that already names the module where it is said what it means.
    if deeper:
        parent_of = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Attribute) and n.attr == "__file__" and isinstance(n.value, ast.Name)
                    and n.value.id in deeper):
                continue
            cur: ast.AST | None = parent_of.get(n)
            if not (isinstance(cur, ast.Call) and n in cur.args):
                continue
            up = parent_of.get(cur)
            if isinstance(up, ast.Attribute) and up.attr == "resolve" and isinstance(parent_of.get(up), ast.Call):
                cur = parent_of[up]
                up = parent_of.get(cur)
            if not (isinstance(up, ast.Attribute) and up.value is cur):
                continue
            k = deeper[n.value.id]
            e = at(up.end_lineno, up.end_col_offset)                                 # type: ignore[arg-type]
            index = parent_of.get(up)
            if up.attr == "parent":
                edits.append((e - len("parent"), e, f"parents[{k}]"))
            elif up.attr == "parents" and isinstance(index, ast.Subscript) and index.value is up \
                    and isinstance(index.slice, ast.Constant) and isinstance(index.slice.value, int):
                c = index.slice
                edits.append((at(c.lineno, c.col_offset), at(c.end_lineno, c.end_col_offset),   # type: ignore[arg-type]
                              str(c.value + k)))

    # strings and comments; an f-string as one piece, whatever is inside it
    sig = [t for t in toks if t.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT,
                                              tokenize.INDENT, tokenize.DEDENT)]
    fstart = getattr(tokenize, "FSTRING_START", -1)
    fend = getattr(tokenize, "FSTRING_END", -1)
    depth, opened = 0, 0
    pieces: list[tuple[int, int]] = []
    for t in toks:
        if t.type == fstart:
            if depth == 0:
                opened = span(t)[0]
            depth += 1
        elif t.type == fend:
            depth -= 1
            if depth == 0:
                pieces.append((opened, span(t)[1]))
        elif depth == 0 and t.type in (tokenize.STRING, tokenize.COMMENT):
            pieces.append(span(t))
    joined: set[int] = set()
    for i, t in enumerate(sig):
        # `"app" / "db.py"`, `APP / "db.py"`, `os.path.join(root, "app", "db.py")`
        m = names.file.match(t.string) if t.type == tokenize.STRING and strings else None
        if not m or i < 2 or sig[i - 1].string not in ("/", ","):
            continue
        left = sig[i - 2]
        if (left.type == tokenize.STRING and left.string.strip("rRuU")[1:-1] == "app") or \
                (left.type == tokenize.NAME and left.string in _APP_DIRS and sig[i - 1].string == "/"):
            q, op = m.group(2), sig[i - 1].string
            parts = names.moved[m.group(3)].split(".")
            sep = " / " if op == "/" else ", "
            s, e = span(t)
            edits.append((s, e, sep.join(f"{q}{p}{q}" for p in parts[:-1]) + f"{sep}{m.group(1)}{q}{parts[-1]}.py{q}"))
            joined.add(s)
    for i, t in enumerate(sig):
        # a name after `-m` is a command: it stays — and so does the same name said beside it, on the
        # line of the command (`label(["python3", "-m", "app.worker"]) == "app.worker"`)
        if t.type == tokenize.STRING and i >= 2 and sig[i - 1].string == "," \
                and sig[i - 2].type == tokenize.STRING and sig[i - 2].string.strip("rRuUbB")[1:-1] == "-m":
            joined.add(span(t)[0])
            joined.update(span(o)[0] for o in sig if o.type == tokenize.STRING and o.start[0] == t.start[0]
                          and o.string.strip("rRuUbB")[1:-1] == t.string.strip("rRuUbB")[1:-1])
    for s, e in pieces:
        if s in joined or any(a <= s < b for a, b in statements) or not strings:
            continue
        new = names.text(src[s:e], dotted=dotted)
        k = names.keyed.match(new) if keyed else None
        if k:
            new = f"{k.group(1)}{k.group(2)}{names.moved[k.group(3)]}{k.group(4)}{k.group(2)}"
        if new != src[s:e]:
            edits.append((s, e, new))

    edits.sort()
    for (_, e1, _), (s2, _, _) in zip(edits, edits[1:]):
        if s2 < e1:
            raise Refused("two edits of the same text")
    out_text = src
    for s, e, new in reversed(edits):
        out_text = out_text[:s] + new + out_text[e:]
    return bom + out_text


# ---- the layout table -------------------------------------------------------------------------------

def rewrite_layout(text: str, names: Names) -> str:
    """app/layout.toml: a member and a side of a debt's pair by its new name,
    and a row for each package made."""
    moved = names.moved
    keys = "|".join(sorted(map(re.escape, moved), key=len, reverse=True)) or r"(?!x)x"
    member = re.compile(rf'"({keys})"')
    side = re.compile(rf"(?<![\w.])({keys})(?![\w.])")
    made = sorted({new.split(".")[0] for new in moved.values()} & set(NEW_PACKAGES))
    out, block, layer = [], None, None
    for line in text.splitlines(keepends=True):
        s = line.strip()
        m = re.match(r'name = "(\w+)"', s)
        if m:
            layer = m.group(1)
        opens = None
        if s.startswith("members = ["):
            block, opens = "members", layer
        elif s.startswith(("upward = [", "sideways = [")):
            block = "debt"
        if not s.startswith("#"):
            if block == "members":
                line = member.sub(lambda k: f'"{moved[k.group(1)]}"', line)
            elif block == "debt" and "->" in line:
                line = side.sub(lambda k: moved[k.group(1)], line)
        out.append(line)
        if opens in made and f'"{opens}"' not in text.split(f'name = "{opens}"', 1)[1].split("[[layer]]", 1)[0] \
                and s == "members = [":
            out.append(f'    # the package the layer\'s modules are in (tools/layout_modules.py)\n    "{opens}",\n')
        if block and s.endswith("]") and not s.startswith("#"):
            block = None
    return "".join(out)


# ---- the files --------------------------------------------------------------------------------------

def _py(root: Path, also: Iterable[str]) -> list[Path]:
    return [p for d in also for p in sorted((root / d).rglob("*.py")) if "__pycache__" not in p.parts]


def _texts(root: Path, also: Iterable[str]) -> list[Path]:
    out = [p for d in (*also, *PROSE) if (root / d).is_dir()
           for p in sorted((root / d).rglob("*")) if p.is_file() and (p.suffix in TEXT or p.name.startswith("Dockerfile"))]
    return out + [root / f for f in ROOT_FILES if (root / f).is_file()]


def _is_table(rel: str) -> bool:
    return rel.endswith(".toml") and rel.split("/")[0] in ("app", "tools")


def _init_text(package: str) -> str:
    return (f'"""The `{package}` layer\'s modules (docs/07 §7.4; `app/layout.toml` is the table of what is in '
            f'which layer)."""\n')


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def run(root: Path = ROOT, *, dry_run: bool = False, moved: dict[str, str] | None = None,
        also: Iterable[str] = ALSO) -> dict[str, Any]:
    """The move made on `root` (or, `dry_run`, said): {"says", "moved": the
    modules moved, "rewritten": the other files changed, "left": what still
    says an old name or imports nothing}. `Refused` where a module is at
    both places, and where a file would no longer parse."""
    root = Path(root)
    also = tuple(also)
    grown = moved is None
    if moved is None:
        moved = {**table(), **table(root), **planned(root)}
    names = Names(moved)
    going = {old: new for old, new in moved.items() if (root / "app" / f"{old}.py").is_file()}
    for old, new in going.items():
        if (root / "app" / (new.replace(".", "/") + ".py")).exists():
            raise Refused(f"app/{old}.py is back beside app/{new.replace('.', '/')}.py: one of them is the module — "
                          "merge them by hand, then run again")
    texts: dict[Path, str] = {}
    gone: list[Path] = []
    unread: set[Path] = set()
    out: dict[str, Any] = {"moved": sorted(going), "rewritten": [], "left": [], "unread": []}
    for f in _py(root, also):
        rel = f.relative_to(root).as_posix()
        text = _read(f)
        if rel in KEEP or text is None or bytes_stay(rel):
            continue
        in_app = rel.startswith("app/")
        old_pkg = ".".join(Path(rel).parent.parts) if in_app else None
        dest, new_pkg = f, old_pkg
        if in_app and Path(rel).parent.as_posix() == "app" and f.stem in going:
            dest = root / "app" / (going[f.stem].replace(".", "/") + ".py")
            new_pkg = "app." + going[f.stem].rpartition(".")[0]
        try:
            new = rewrite_py(text, names, old_pkg=old_pkg, new_pkg=new_pkg, strings=rel not in STRINGS_STAY,
                             keyed=rel in BARE_STRINGS, dotted=not speaks_middleware(text))
        except SyntaxError:
            out["unread"].append(rel)       # a fixture that is not Python on purpose, or a merge's markers
            if dest == f:
                continue
            new = text                      # a module a merge left with its markers: it goes as it is
            unread.add(dest)
        if dest != f:
            texts[dest] = new
            gone.append(f)
        elif new != text:
            texts[f] = new
            out["rewritten"].append(rel)
    for f in _texts(root, also):
        rel = f.relative_to(root).as_posix()
        text = _read(f)
        if rel in KEEP or text is None or bytes_stay(rel):
            continue
        if rel == "app/layout.toml":
            new = rewrite_layout(text, names)
        else:
            new = names.text(text, dotted=_is_table(rel), bare=_is_table(rel))
            for key in MODULE_KEYS.get(rel, ()):
                new = re.sub(rf'^({key}\s*=\s*")([\w.]+)(")', lambda m: m.group(1) + names.moved.get(
                    m.group(2), m.group(2)) + m.group(3), new, flags=re.M)
        if new != text:
            texts[f] = new
            out["rewritten"].append(rel)
    for package in sorted({new.split(".")[0] for new in going.values()}):
        init = root / "app" / package / "__init__.py"
        if not init.exists():
            texts[init] = _init_text(package)
    mine = root / "app" / "_moved.py"
    if grown and mine.is_file() and table(root) != moved:
        texts[mine] = table_text(moved, mine.read_text(encoding="utf-8"))
    bad = []
    for f, text in texts.items():
        try:
            if f in unread:
                continue
            if f.suffix == ".py":
                compile(text.lstrip("\ufeff"), str(f), "exec", dont_inherit=True)
            elif f.suffix == ".toml":
                tomllib.loads(text)
        except (SyntaxError, tomllib.TOMLDecodeError) as e:
            bad.append(f"{f.relative_to(root)}: {e}")
    if bad:
        raise Refused("the move does not hold together, nothing was written — " + "; ".join(bad[:12]))
    out["says"] = (f"packages: {len(going)} modules into their packages, {len(out['rewritten'])} other files re-pointed"
                   if going or out["rewritten"] else "packages: nothing to move — no module of the table is under app/")
    if dry_run:
        return out
    for f, text in texts.items():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    for f in gone:
        f.unlink()
    out["left"] = left(root, moved, also)
    return out


# ---- the check --------------------------------------------------------------------------------------



def _exists(root: Path, dotted: str) -> bool:
    p = root.joinpath(*dotted.split("."))
    return p.with_suffix(".py").is_file() or (p / "__init__.py").is_file()


def left(root: Path = ROOT, moved: dict[str, str] | None = None, also: Iterable[str] = ALSO) -> list[str]:
    """What in the tree still says an old name, and every import of `app`
    that resolves to nothing: "file:line: what"."""
    root = Path(root)
    moved = table(root) if moved is None else moved
    names = Names(moved)
    bound: dict[str, set[str]] = {}

    def binds(package: str) -> set[str]:
        if package not in bound:
            init = root.joinpath(*package.split(".")) / "__init__.py"
            tree = ast.parse(init.read_text(encoding="utf-8"))
            bound[package] = {t.id for n in tree.body for t in ast.walk(n)
                              if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)} | \
                {(a.asname or a.name).split(".")[0] for n in ast.walk(tree)
                 if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names} | \
                {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
        return bound[package]

    out: list[str] = []
    for f in _py(root, also):
        rel = f.relative_to(root).as_posix()
        text = _read(f)
        if text is None or rel in KEEP or rel in SAYS_OLD:
            continue
        try:
            tree = ast.parse(text.lstrip("\ufeff"))
        except SyntaxError:
            continue
        pkg = ".".join(Path(rel).parent.parts) if rel.startswith("app/") else None
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                if n.level and pkg is None:
                    continue
                base = _absolute(pkg, n.level, n.module) if n.level else n.module    # type: ignore[arg-type]
                if not base or (base != "app" and not base.startswith("app.")):
                    continue
                if not _exists(root, base):
                    out.append(f"{rel}:{n.lineno}: `{base}` is no module")
                elif (root.joinpath(*base.split(".")) / "__init__.py").is_file():
                    for a in n.names:
                        if a.name != "*" and not _exists(root, f"{base}.{a.name}") and a.name not in binds(base):
                            out.append(f"{rel}:{n.lineno}: `{base}` has no `{a.name}`")
            elif isinstance(n, ast.Import):
                for a in n.names:
                    if a.name.startswith("app.") and not _exists(root, a.name):
                        out.append(f"{rel}:{n.lineno}: `{a.name}` is no module")
        if rel in STRINGS_STAY or bytes_stay(rel):
            continue
        foreign = speaks_middleware(text)
        for i, line in enumerate(text.splitlines(), 1):
            if names.path.search(line) or (not foreign and names.dotted.search(line)
                                           and '"-m"' not in line and "'-m'" not in line):
                out.append(f"{rel}:{i}: {line.strip()[:120]}")
    for f in _texts(root, also):
        rel = f.relative_to(root).as_posix()
        text = _read(f)
        if text is None or rel in KEEP or bytes_stay(rel):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if names.path.search(line) or (_is_table(rel) and rel != "app/layout.toml"
                                           and (names.dotted.search(line) or names.bare.search(line))):
                out.append(f"{rel}:{i}: {line.strip()[:120]}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.layout_modules", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--root", default=str(ROOT))
    a = ap.parse_args(argv)
    if a.check:
        found = left(Path(a.root))
    else:
        try:
            out = run(Path(a.root), dry_run=a.dry_run)
        except Refused as e:
            print(str(e), file=sys.stderr)
            return 2
        print(out["says"] + (" (dry run: nothing written)" if a.dry_run else ""))
        found = out["left"]
    for line in found[:60]:
        print(line)
    if found:
        print(f"{len(found)} places still say an old name, or import nothing")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
