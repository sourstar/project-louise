"""THE RELEVANT TESTS FOR A CHANGE, and why each was picked (operator,
2026-12-01, to München: "only the relevant tests are run before deployment;
in case the deployment has subsequently an issue in an untested area, a
full testing is done. Anyway, you must understand why the faulty area was
kept out of the first test round").

One rule, for every session and for the deploy (TESTS_EXTRA with
ONLY_EXTRA=1, deploy/16f/deploy-louise-madlad-t5.sh). A test file is picked
when:

  1. it is changed itself; a changed conftest.py picks the test files under
     its directory (its fixtures);
  2. it IMPORTS a changed module — any form, anywhere in the file (the code
     imports lazily inside functions): `import app.x`, `from app.x import y`,
     `from app import x` — or THROUGH ONE PACKAGE LEVEL: it imports a
     package whose `__init__.py` imports the changed module, or a module of
     the same SUBPACKAGE that imports it at module level (München,
     2026-12-01: acquire's test_engine and test_common_engine reach
     transport_https through app.acquire.engine, and the direct rule left
     them out; measured: +45 files for transport_https, +1 for hold.runs,
     +20 for share.seeder — and +86 to +236 in the top-level app/ through
     the pages' module and the API's, where the hop is not taken; since stage 6c those
     modules are in their layers' packages, and the hop is still not taken
     from one of them or through one: `_moved`, read off app/_moved.py, so
     the move changed no selection — 323 files for db, 117 for web and 42
     for hold.runs before it and after). A HUB (`HUBS`:
     app/store/config.py, imported by 209 of 924 test files) counts by the NAMES
     the change touched, read off the diff's lines against the file's syntax
     tree: a test is picked when it names one, or imports a module that reads
     one (`config.VECTOR_INDEX_MAX_INDICES`); a change that is not to its
     names (a function), or is not known line by line (`--files`), falls back
     to the import rule;
  3. it names a changed TEMPLATE, a template that includes or extends it, or
     a route that renders one (the path a test requests, `/admin/system/gpu`);
  4. it names any other changed file — a note it reads, a deploy script, a
     model's YAML — by its path or its file name;
  5. the guards (tests/test_invariant_*.py, tests/test_no_hard_links.py), which
     scan the whole tree, for any changed Python file under app/, tools/ or
     deploy/; and with them every test that WALKS app/'s source itself or
     imports a module of tools/ that does (tools/stages.py, tools/layout*.py,
     tools/sql_cost.py, …: `walks_app`; 2026-12-26, test_stage_rules.py was
     left out of two GUI deploys' lists and failed on both);
  6. it reaches a PLUGIN through the registry, for any changed Python file
     under app/plugins/: it names `PLUGIN_REGISTRY` or `plugin_at(`, an
     indirection the import rule cannot follow (2026-12-07: test_quarantine's
     invariant-3 test reaches gutenberg's source by
     `collections.PLUGIN_REGISTRY[codex.plugin]`; de5267fd's gate left it out
     and f78b93c7's deploy failed on it); or it names the plugin by its
     REGISTRY KEY, a string (`create_from_recipe(root, "gutenberg", …)`), and
     pins a digest — a 64-hex literal, the golden bytes or ids the plugin's
     version enters (2026-12-07: test_pair_calibration pins gutenberg's
     collection_id, which parser 13 moved; 18c7df8c's deploy failed on it).
     Narrow on purpose: naming the key alone picks 315 of 986 files for
     gutenberg; with a pinned digest, 2 (at most 3 for any plugin). A
     behaviour reached by the key with no digest pinned is the full suite's;
  7. tests/test_deploy_stage1_checks.py, for any changed file a stage-1 check
     of the deploy script reads (`"$ROOT/src.new/<path>"`): the test runs
     every check against the tree, and a check names a file by a path inside
     the script, which no test names (2026-12-07: #1280 moved
     `REWRITE_WAIT_S = 60.0` in app/store/vector_index.py, the gate left the
     check's test out, and ac9337aa's deploy stopped at staging).

And the FULL SUITE where a change moves every test's ground: the root
conftest.py, requirements*.txt, constraints.txt, the pytest configuration,
and the Dockerfile where the change reaches what the images are built on.

THE DOCKERFILE IS READ STAGE BY STAGE (operator, 2026-12-26: "make the rule
such that this massive fuckup does not repeat again ever", after the web
interface's stage, built apart and copied into the images, made the whole
suite the gate of a deploy). A change is NARROW when every instruction it
adds, removes or alters is in a stage that no stage is built FROM and that
some stage copies from (`COPY --from=<it>`) into a path of its own, or is
such a COPY itself: what reaches the images is then the copied path, and the
tests that name a copied path are picked (with those that name the Dockerfile, rule 4). Anything else
— the global ARGs, a stage another is built FROM, a stage copied into the
root (`native`, whose modules lie beside the sources), a stage nothing copies
from (a target: runtime, dev), any other instruction of a target — moves
every test's ground: the full suite. Comments and blank lines move nothing.
Where the diff is not known (`--files`), the full suite.

It prints each test with the rule that picked it, and each changed file no
rule covered — so a failure in an untested area can be traced to the rule
that left it out, and the rule fixed (`--explain <test>` says why one test
was not picked).

THE STANDARD ALTERNATIVE, written down: test impact analysis from coverage
(pytest-testmon records which tests execute which lines, and selects by the
lines a diff touches). It sees through dynamic imports and indirection this
static rule cannot, at the cost of a coverage run of the whole suite to seed
its database and keeping that database current with the image. Worth it once
the static rule's misses — each one recorded with its reason — show a
pattern the rule cannot follow.

    python -m tools.relevant_tests --base origin/main [--head HEAD] [--out tests-extra]
    # run them: COMMIT FIRST (the range is base...HEAD), and never an empty
    # list — pytest given no path runs the whole tree (2026-12-01, once)
    L=$(sed -e 's/#.*$//' tests-extra | sort -u); [ -n "$L" ] && python -m pytest -q $L
    # a session's review where the full suite is due: --picks (the full suite is the deploy's gate)
    python -m tools.relevant_tests --files app/engines/gpu.py app/templates/_fragments/gpu.html
    python -m tools.relevant_tests --base origin/main --explain tests/test_web_pages.py
"""
from __future__ import annotations

import argparse
import ast
import functools
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: a change to one of these moves every test's ground: the full suite
FULL = re.compile(r"^(tests/conftest\.py|conftest\.py|requirements[^/]*\.txt|constraints\.txt|Dockerfile"
                  r"|pytest\.ini|pyproject\.toml|setup\.cfg|tox\.ini)$")
#: the guards: they scan every module of the tree (the hard-link scan too: the
#: staging of 6d3ab6b4 found the pilot's ("link", "pick", …) the picks had not run)
GUARDS: tuple[str, ...] | str = ("tests/test_invariant_*.py", "tests/test_no_hard_links.py")
#: where a changed Python file wakes the guards
GUARDED = ("app/", "tools/", "deploy/")
#: A FILE THAT WALKS app/'S SOURCE (2026-12-26: tests/test_stage_rules.py reads
#: every module of app/ through tools/stages.py, names no module it reads and is
#: no test_invariant_*; 6a1671b3's and 49cf121b's lists left it out, and it fails
#: on both): a walk of a tree (`.rglob(`, `.glob(`, `.iterdir(`, `os.walk(`,
#: `walk_packages(`) in a file that names app/ (`"app"`, `"app/…"`, `APP…`). Read
#: per file, not per line: a walk and its root are often lines apart. Too wide by
#: design: a test picked for nothing costs seconds, a guard left out costs a deploy
_WALKS = re.compile(r"\.rglob\(|\.glob\(|\.iterdir\(|\bos\.walk\(|\bwalk_packages\(")
_NAMES_APP = re.compile(r"""["']app/?["']|["']app/[^"'\n]*["']|\bAPP\w*\b""")
#: modules nearly everything imports: counted by the names a change touches
HUBS = ("app/store/config.py",)
#: rule 6: a test that reaches a plugin through the registry
_REGISTRY = re.compile(r"\bPLUGIN_REGISTRY\b|\bplugin_at\(")
#: rule 6, by the key: a pinned digest (the golden a plugin's version moves)
_PINNED = re.compile(r"[\"'](?:sha256:)?[0-9a-f]{64}[\"']")
#: rule 7: the deploy script whose stage-1 checks read files of the staged
#: tree, the test that runs them, and a path a check reads
DEPLOY_SCRIPT = "deploy/16f/deploy-louise-madlad-t5.sh"
STAGE1_TEST = "tests/test_deploy_stage1_checks.py"
_STAGED_PATH = re.compile(r'"\$ROOT/src\.new/([^"\s]+)"')
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_INCLUDE = re.compile(r"""{%-?\s*(?:include|extends|import|from)\s+["']([^"']+)["']""")
_ROUTE_DECORATORS = {"get", "post", "put", "delete", "patch", "api_route", "websocket"}


@dataclass
class Selection:
    """What the rule picked: each test with its reasons, the changed files no
    rule covered, and why the full suite is due (None: it is not)."""
    changed: list[str]
    tests: dict[str, list[str]] = field(default_factory=dict)
    uncovered: list[str] = field(default_factory=list)
    full: str | None = None

    def pick(self, test: str, why: str) -> None:
        reasons = self.tests.setdefault(test, [])
        if why not in reasons:
            reasons.append(why)


# ---- the Dockerfile, stage by stage ----------------------------------------------

DOCKERFILE = "Dockerfile"
_FROM = re.compile(r"^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*$", re.I)
_COPY_FROM = re.compile(r"^COPY\s+(?:--\S+\s+)*--from=(\S+)(?:\s+--\S+)*\s+(.+)$", re.I)


def _instructions(text: str) -> list[str]:
    """The Dockerfile's instructions, continuation lines joined, comments and
    blank lines left out, spaces folded."""
    out: list[str] = []
    cur = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not cur and (not line or line.startswith("#")):
            continue
        if cur and line.startswith("#"):
            continue                          # a comment inside a continued instruction
        cur = f"{cur} {line}" if cur else line
        if cur.endswith("\\"):
            cur = cur[:-1].rstrip()
            continue
        out.append(" ".join(cur.split()))
        cur = ""
    if cur:
        out.append(" ".join(cur.split()))
    return out


def _stages(text: str) -> tuple[list[str], dict[str, tuple[str, list[str]]]] | None:
    """(the global instructions before the first FROM, {stage: (what it is
    built FROM, its instructions)}); a stage with no name is named by its
    index, as Docker does. None: not read."""
    head: list[str] = []
    stages: dict[str, tuple[str, list[str]]] = {}
    current: str | None = None
    for ins in _instructions(text):
        m = _FROM.match(ins)
        if m:
            current = m[2] or str(len(stages))
            if current in stages:
                return None
            stages[current] = (m[1], [])
        elif ins.upper().startswith("FROM"):
            return None
        elif current is None:
            head.append(ins)
        else:
            stages[current][1].append(ins)
    return head, stages


def _copies_from(stages: dict[str, tuple[str, list[str]]]) -> dict[str, list[tuple[str, str]]]:
    """{stage: [(the stage copying from it, the instruction)]}."""
    out: dict[str, list[tuple[str, str]]] = {}
    for name, (_parent, body) in stages.items():
        for ins in body:
            m = _COPY_FROM.match(ins)
            if m:
                out.setdefault(m[1], []).append((name, ins))
    return out


def _dest(copy: str) -> str:
    """A COPY's destination, as a path of the tree (`./app/static/gui` → `app/static/gui`)."""
    m = _COPY_FROM.match(copy)
    words = m[2].split() if m else []
    d = words[-1] if words else ""
    return d[2:].rstrip("/") if d.startswith("./") else d.rstrip("/")


def dockerfile_reach(before: str, after: str) -> tuple[set[str], str | None]:
    """What a Dockerfile change reaches (the module's docstring): (the copied
    paths a test must name, None) where the change is narrow, (set(), why)
    where it is the full suite's."""
    a, b = _stages(before), _stages(after)
    if a is None or b is None:
        return set(), "the Dockerfile is not read stage by stage"
    if a[0] != b[0]:
        return set(), "the Dockerfile's global ARGs changed"
    sa, sb = a[1], b[1]
    built_on = {p for p, _ in sa.values()} | {p for p, _ in sb.values()}
    copied = {**_copies_from(sa)}
    for k, v in _copies_from(sb).items():
        copied.setdefault(k, []).extend(v)
    copied_stages = {k for k in copied if k in sa or k in sb}

    def leaf(name: str) -> bool:                  # built apart, reaching the images only by COPY --from
        return name not in built_on and name in copied_stages

    paths: set[str] = set()
    for name in sorted(set(sa) | set(sb)):
        old, new = sa.get(name), sb.get(name)
        if old == new:
            continue
        if name in built_on:
            return set(), f"the Dockerfile's stage {name}, which other stages are built FROM, changed"
        if leaf(name):
            paths.update(_dest(ins) for _who, ins in copied[name])
            continue
        if old is None or new is None or old[0] != new[0]:
            return set(), f"the Dockerfile's stage {name} changed what it is built FROM, or came or went"
        gone, came = list(old[1]), list(new[1])
        for ins in new[1]:
            if ins in gone:
                gone.remove(ins)
                came.remove(ins)
        for ins in gone + came:
            m = _COPY_FROM.match(ins)
            if not (m and leaf(m[1])):
                return set(), f"the Dockerfile's stage {name} changed: {ins[:80]}"
            paths.add(_dest(ins))
    if any(p in ("", ".", "/") for p in paths):
        return set(), "the Dockerfile's changed stage is copied into the root of the tree"
    return paths, None


# ---- what changed -------------------------------------------------------------

def changed_files(base: str, head: str = "HEAD", root: Path = ROOT) -> list[str]:
    """The files `head` changes against its merge base with `base`, a rename
    as both its paths (a test importing the old name is a test of it)."""
    out = subprocess.run(["git", "diff", "--name-only", "--no-renames", f"{base}...{head}"],
                         cwd=root, capture_output=True, text=True, check=True).stdout
    return sorted({line.strip() for line in out.splitlines() if line.strip()})


def _statement_names(source: str, lines: set[int]) -> set[str] | None:
    """The top-level names whose statements hold `lines` (1-based) in
    `source`; None where a line sits in anything but a plain assignment (a
    function, a class, an import: not a change to names alone)."""
    if not lines:
        return set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    names: set[str] = set()
    spans = [(n.lineno, n.end_lineno or n.lineno, n) for n in tree.body]
    text = source.splitlines()
    for line in lines:
        owner = next((n for a, b, n in spans if a <= line <= b), None)
        if owner is None:
            stripped = text[line - 1].strip() if 0 < line <= len(text) else ""
            if stripped and not stripped.startswith("#"):
                return None
            continue                          # a blank or a comment between statements
        if isinstance(owner, ast.Assign) and all(isinstance(t, ast.Name) for t in owner.targets):
            names.update(t.id for t in owner.targets)
        elif isinstance(owner, ast.AnnAssign) and isinstance(owner.target, ast.Name):
            names.add(owner.target.id)
        elif isinstance(owner, ast.Expr) and isinstance(owner.value, ast.Constant):
            continue                          # the module's docstring
        else:
            return None
    return names


def changed_names(path: str, base: str, head: str = "HEAD", root: Path = ROOT) -> set[str] | None:
    """The top-level names a change to `path` touches, from its diff's line
    numbers on both sides; None where it touches more than names."""
    diff = subprocess.run(["git", "diff", "-U0", "--no-renames", f"{base}...{head}", "--", path],
                          cwd=root, capture_output=True, text=True, check=True).stdout
    old_lines: set[int] = set()
    new_lines: set[int] = set()
    for line in diff.splitlines():
        m = _HUNK.match(line)
        if m:
            a, alen, b, blen = int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1)
            old_lines.update(range(a, a + alen))
            new_lines.update(range(b, b + blen))
    base_at = subprocess.run(["git", "merge-base", base, head], cwd=root, capture_output=True,
                             text=True, check=True).stdout.strip()

    def show(rev: str) -> str:
        r = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=root, capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""
    before, after = _statement_names(show(base_at), old_lines), _statement_names(show(head), new_lines)
    if before is None or after is None:
        return None
    return before | after


def file_at(base: str, head: str, path: str, root: Path = ROOT) -> tuple[str, str]:
    """`path` at the merge base of `base` and `head`, and at `head` ("" where absent)."""
    base_at = subprocess.run(["git", "merge-base", base, head], cwd=root, capture_output=True,
                             text=True, check=True).stdout.strip()

    def show(rev: str) -> str:
        r = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=root, capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""
    return show(base_at), show(head)


def _readers(names: set[str], root: Path) -> dict[str, str]:
    """The modules of app/ and tools/ that read one of a hub's `names`:
    dotted module -> the name it reads."""
    pattern = re.compile(r"\b(?:config\.)?(" + "|".join(sorted(map(re.escape, names))) + r")\b")
    out: dict[str, str] = {}
    for py in sorted([*(root / "app").rglob("*.py"), *(root / "tools").rglob("*.py")]):
        if "__pycache__" in py.parts:
            continue
        rel = str(py.relative_to(root))
        if rel in HUBS:
            continue
        m = pattern.search(py.read_text(encoding="utf-8", errors="replace"))
        if m:
            out[module_of(rel) or rel] = m[1]
    return out


def module_of(path: str) -> str | None:
    """`app/hold/runs.py` -> `app.hold.runs`, `app/rage/__init__.py` ->
    `app.rage`; a Python file elsewhere (deploy/vega/vega_wrapper.py) by its
    dotted path; None for anything else."""
    if not path.endswith(".py"):
        return None
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else None


# ---- what a file imports --------------------------------------------------------

def imports_of(path: Path, module: str | None = None, module_level: bool = False) -> set[str]:
    """Every module name a Python file's imports can load, wherever they sit
    (a function's lazy import included): `import a.b` gives a.b; `from a.b
    import c` gives a.b and a.b.c (c may be a module); a relative import is
    resolved against `module`, the file's own dotted name."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError):
        return set()
    package = (module or "").split(".")
    if path.name != "__init__.py":
        package = package[:-1]
    got: set[str] = set()
    for node in (tree.body if module_level else ast.walk(tree)):
        if isinstance(node, ast.Import):
            got.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[:len(package) - (node.level - 1)] if node.level > 1 else package
                head = ".".join(base + ([node.module] if node.module else []))
            else:
                head = node.module or ""
            if head:
                got.add(head)
            got.update(f"{head}.{a.name}" if head else a.name for a in node.names)
    return got


def _loads(imported: set[str], module: str) -> bool:
    """`imported` names `module` itself (an `import a.b.c` loads a.b.c)."""
    return module in imported


def _loads_package(imported: set[str], package: str) -> bool:
    """Importing the package or anything inside it runs its __init__."""
    return any(m == package or m.startswith(package + ".") for m in imported)


# ---- templates and routes ---------------------------------------------------------

@functools.lru_cache(maxsize=4)
def _templates(root: Path) -> dict[str, str]:
    tdir = root / "app" / "templates"
    return {str(p.relative_to(tdir)): p.read_text(encoding="utf-8", errors="replace") for p in tdir.rglob("*.html")}


def _template_names(changed_template: str, root: Path) -> set[str]:
    """The changed template's name as code and other templates write it
    (`_fragments/gpu.html`), and every template that includes or extends it,
    transitively."""
    name = str(Path(changed_template).relative_to("app/templates"))
    texts = _templates(root)
    names, frontier = {name}, [name]
    while frontier:
        current = frontier.pop()
        for other, text in texts.items():
            if other not in names and current in _INCLUDE.findall(text):
                names.add(other)
                frontier.append(other)
    return names


@functools.lru_cache(maxsize=4)
def _handlers(root: Path) -> tuple[tuple[str, frozenset[str]], ...]:
    """Every route under app/ with the string constants its handler holds:
    (path, constants). Read from the decorators (`@app.get("/admin/system/gpu")`).
    The whole tree: the surfaces are a package since stage 6c."""
    out = []
    for py in sorted((root / "app").rglob("*.py")):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            paths = [d.args[0].value for d in fn.decorator_list
                     if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                     and d.func.attr in _ROUTE_DECORATORS and d.args
                     and isinstance(d.args[0], ast.Constant) and isinstance(d.args[0].value, str)]
            if paths:
                consts = frozenset(n.value for n in ast.walk(fn)
                                   if isinstance(n, ast.Constant) and isinstance(n.value, str))
                out.extend((path, consts) for path in paths)
    return tuple(out)


def _routes_rendering(names: set[str], root: Path) -> dict[str, str]:
    """The route paths whose handler names one of the templates: path -> template."""
    routes: dict[str, str] = {}
    for path, consts in _handlers(root):
        hit = next((t for t in sorted(names) if t in consts), None)
        if hit is not None:
            routes[path] = hit
    return routes


def _route_pattern(route: str) -> re.Pattern[str]:
    """A route as a test requests it, the WHOLE path (`/admin/library/{name}`
    matches `/admin/library/gutenberg"`, never `/admin/library/gutenberg/embed-mode`):
    a parameter one segment, the path ending at a quote, `?` or `#`. A prefix
    the router adds (`/admin`) may come before it."""
    body = "".join("[^/\"'?#]+" if part.startswith("{") else re.escape(part)
                   for part in re.split(r"(\{[^}]+\})", route))
    return re.compile(body + r"(?=[\"'?#])")


# ---- the rule ---------------------------------------------------------------------

@functools.lru_cache(maxsize=4)
def _moved(root: Path) -> frozenset[str]:
    """The modules that were directly under app/ before stage 6c, by the name
    they have now (`app.store.db`): the values of app/_moved.py's `MOVED`,
    read as text — this tool imports nothing of the tree it reads. No such
    file (a tree before the move, a test's toy tree): none."""
    path = root / "app" / "_moved.py"
    if not path.exists():
        return frozenset()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0] if isinstance(node, ast.Assign) else None
        if isinstance(target, ast.Name) and target.id == "MOVED" and isinstance(node.value, ast.Dict):
            return frozenset("app." + v.value for v in node.value.values
                             if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return frozenset()


def _siblings_importing(path: str, module: str, root: Path) -> list[str]:
    """The modules beside `path` in its subpackage that import `module` at
    module level (a function's lazy import is not followed a hop). Never from
    a module that was top-level before stage 6c, nor through one (`_moved`):
    the hop was measured too wide there, and a layer's package is the same
    modules under another name."""
    was_top = _moved(root)
    if module in was_top:
        return []
    out = []
    for py in sorted((root / path).parent.glob("*.py")):
        rel = str(py.relative_to(root))
        other = module_of(rel)
        if other in was_top:
            continue
        if rel != path and other and _loads(imports_of(py, other, module_level=True), module):
            out.append(other)
    return out


def walks_app(text: str) -> bool:
    """The file walks a tree and names app/ (`_WALKS`, `_NAMES_APP`)."""
    return bool(_WALKS.search(text) and _NAMES_APP.search(text))


def _scanning_tools(root: Path) -> frozenset[str]:
    """The modules of tools/ that walk app/'s source, themselves or through
    another such module of tools/ (a closure: tools.layout imports
    tools.layout_modules)."""
    files = {module_of(str(p.relative_to(root))): p for p in sorted((root / "tools").rglob("*.py"))
             if "__pycache__" not in p.parts}
    found = {m for m, p in files.items() if m and walks_app(p.read_text(encoding="utf-8", errors="replace"))}
    imports = {m: imports_of(p, m) for m, p in files.items() if m}
    grew = True
    while grew:
        grew = False
        for m, got in imports.items():
            if m not in found and got & found:
                found.add(m)
                grew = True
    return frozenset(found)


def _test_files(root: Path) -> list[Path]:
    return sorted(p for p in (root / "tests").rglob("test_*.py") if "__pycache__" not in p.parts)


def select(changed: list[str], root: Path = ROOT, names: dict[str, set[str] | None] | None = None,
           dockerfile: tuple[str, str] | None = None) -> Selection:
    """THE RULE (the module's docstring), on the files a change touches.
    `names`: a hub's changed names (`changed_names`), where they are known;
    `dockerfile`: the Dockerfile before and after, where it changed and the
    diff is known."""
    names = names or {}
    sel = Selection(changed=sorted(changed))
    reach: set[str] = set()
    for f in sel.changed:
        if f == DOCKERFILE and dockerfile is not None:
            reach, why = dockerfile_reach(*dockerfile)
            if why:
                sel.full = why
        elif FULL.match(f):
            sel.full = f"{f} changes every test's ground"
    tests = _test_files(root)
    rel = {t: str(t.relative_to(root)) for t in tests}
    imports = {t: imports_of(t, module_of(rel[t])) for t in tests}
    texts: dict[Path, str] = {}

    def text(t: Path) -> str:
        if t not in texts:
            texts[t] = t.read_text(encoding="utf-8", errors="replace")
        return texts[t]

    script = root / DEPLOY_SCRIPT
    staged_checked = (set(_STAGED_PATH.findall(script.read_text(encoding="utf-8", errors="replace")))
                      if script.exists() else set())
    covered: set[str] = set()
    scanners: frozenset[str] | None = None
    for f in sel.changed:
        path = root / f
        # 1. a test file itself; a conftest its directory's tests
        if f.startswith("tests/") and Path(f).name.startswith("test_") and f.endswith(".py"):
            if path.exists():
                sel.pick(f, "changed itself")
                covered.add(f)
            continue
        if Path(f).name == "conftest.py" and f != "tests/conftest.py":
            under = Path(f).parent
            for t in tests:
                if Path(rel[t]).is_relative_to(under):
                    sel.pick(rel[t], f"under {f}, whose fixtures changed")
                    covered.add(f)
            continue
        # 2. a module: imported directly, or through its package's __init__ —
        # a hub by the names the change touched
        mod = module_of(f)
        hub = names.get(f) if f in HUBS else None
        if mod is not None and hub is not None:
            readers = _readers(hub, root) if hub else {}
            pattern = re.compile(r"\b(" + "|".join(sorted(map(re.escape, hub))) + r")\b") if hub else None
            for t in tests:
                m = pattern.search(text(t)) if pattern else None
                if m:
                    sel.pick(rel[t], f"names {mod}'s {m[1]} (changed)")
                    covered.add(f)
                    continue
                reader = next((r for r in sorted(readers) if _loads(imports[t], r)), None)
                if reader:
                    sel.pick(rel[t], f"imports {reader}, which reads {readers[reader]} ({mod}, changed)")
                    covered.add(f)
            if not hub:
                covered.add(f)                # comments alone: nothing to run
        elif mod is not None:
            parent = mod.rsplit(".", 1)[0] if "." in mod else None
            init = root / Path(*parent.split(".")) / "__init__.py" if parent else None
            through = (parent if init is not None and init.exists()
                       and _loads(imports_of(init, parent), mod) else None)
            short = mod.rsplit(".", 1)[-1]
            siblings = _siblings_importing(f, mod, root) if parent and parent.count(".") >= 1 else []
            for t in tests:
                if _loads(imports[t], mod):
                    sel.pick(rel[t], f"imports {mod}")
                    covered.add(f)
                elif through and _loads_package(imports[t], through):
                    sel.pick(rel[t], f"imports {through}, whose __init__ imports {mod}")
                    covered.add(f)
                elif (sib := next((x for x in siblings if _loads(imports[t], x)), None)) is not None:
                    sel.pick(rel[t], f"imports {sib}, which imports {mod} (same package)")
                    covered.add(f)
                elif not f.startswith(("app/", "tools/", "tests/")) and _loads(imports[t], short):
                    # deploy/vega/vega_wrapper.py, imported by its file name off sys.path
                    sel.pick(rel[t], f"imports {short} ({f})")
                    covered.add(f)
        # 3. a template: by its name, its includers', or a route rendering one
        elif f.startswith("app/templates/") and f.endswith(".html"):
            names = _template_names(f, root) if path.exists() else {str(Path(f).relative_to("app/templates"))}
            routes = _routes_rendering(names, root)
            for t in tests:
                body = text(t)
                named = next((n for n in sorted(names) if n in body or Path(n).name in body), None)
                if named:
                    sel.pick(rel[t], f"names the template {named}"
                                     + ("" if named == str(Path(f).relative_to("app/templates")) else f", which includes {Path(f).name}"))
                    covered.add(f)
                    continue
                route = next((r for r in sorted(routes) if len(r) > 1 and _route_pattern(r).search(body)), None)
                if route:
                    sel.pick(rel[t], f"requests {route}, rendered with {routes[route]}")
                    covered.add(f)
        # 4. any other file: by its path or its file name
        if mod is None and not (f.startswith("app/templates/") and f.endswith(".html")):
            name = Path(f).name
            distinctive = "." in name and len(name) >= 6
            for t in tests:
                body = text(t)
                if f in body or (distinctive and name in body):
                    sel.pick(rel[t], f"names {f if f in body else name}")
                    covered.add(f)
        # 6. a plugin, through the registry (the module's docstring)
        if f.startswith("app/plugins/") and f.endswith(".py"):
            parts = Path(f).parts
            key = parts[2] if len(parts) > 3 else None
            named = re.compile(r"[\"']" + re.escape(key) + r"[\"']") if key else None
            for t in tests:
                m = _REGISTRY.search(text(t))
                if m:
                    sel.pick(rel[t], f"reaches a plugin through {m[0].rstrip('(')} ({f} changed)")
                    covered.add(f)
                elif named is not None and named.search(text(t)) and _PINNED.search(text(t)):
                    sel.pick(rel[t], f"names the plugin {key!r} and pins a digest ({f} changed)")
                    covered.add(f)
        # 7. a file the deploy's stage-1 checks read
        if f in staged_checked and (root / STAGE1_TEST).exists():
            sel.pick(STAGE1_TEST, f"the deploy's stage-1 checks read {f} (changed)")
            covered.add(f)
        # the Dockerfile, read stage by stage: the paths its narrow change copies into the images
        if f == DOCKERFILE and reach:
            for t in tests:
                body = text(t)
                hit = next((p for p in sorted(reach) if p in body), None)
                if hit:
                    sel.pick(rel[t], f"names {hit}, which the Dockerfile's changed stage builds")
                    covered.add(f)
            covered.add(f)                    # narrow: what it reaches is named, or nothing tests it
        # 5. the guards, and every test that walks app/'s source or imports a
        # module of tools/ that does
        if f.endswith(".py") and f.startswith(GUARDED):
            for pattern in ((GUARDS,) if isinstance(GUARDS, str) else GUARDS):
                for t in sorted(root.glob(pattern)):
                    sel.pick(str(t.relative_to(root)), f"a guard over every module ({f} changed)")
            if scanners is None:
                scanners = _scanning_tools(root)
            for t in tests:
                if walks_app(text(t)):
                    sel.pick(rel[t], f"walks app/'s source ({f} changed)")
                elif hit := next(iter(sorted(imports[t] & scanners)), None):
                    sel.pick(rel[t], f"imports {hit}, which walks app/'s source ({f} changed)")
    sel.uncovered = [f for f in sel.changed
                     if f not in covered and not FULL.match(f) and (root / f).exists()
                     and not (f == DOCKERFILE and dockerfile is not None)
                     and not f.startswith("tests/")]
    return sel


def explain(test: str, changed: list[str], root: Path = ROOT,
            names: dict[str, set[str] | None] | None = None,
            dockerfile: tuple[str, str] | None = None) -> list[str]:
    """Why `test` was or was not picked for `changed`: its imports that
    touch the change, and each rule's verdict."""
    sel = select(changed, root, names, dockerfile)
    if test in sel.tests:
        return [f"{test}: picked — " + "; ".join(sel.tests[test])]
    mods = {module_of(f) for f in changed} - {None}
    got = imports_of(root / test, module_of(test))
    lines = [f"{test}: NOT picked",
             f"  its imports from app/ and tools/: {', '.join(sorted(m for m in got if m.startswith(('app', 'tools')))) or 'none'}",
             f"  changed modules: {', '.join(sorted(mods)) or 'none'}",
             "  none of them is imported by it, nor through a package's __init__;",
             "  it names no changed template, route or file. A failure here is a miss of the",
             "  rule: record why (a dynamic import, an indirection) and widen the rule."]
    return lines


def report(sel: Selection) -> str:
    lines = [f"relevant tests for {len(sel.changed)} changed file(s):"]
    if sel.full:
        lines.append(f"  THE FULL SUITE: {sel.full}")
    width = max((len(t) for t in sel.tests), default=0)
    for t in sorted(sel.tests):
        lines.append(f"  {t:<{width}}  {'; '.join(sel.tests[t])}")
    if sel.uncovered:
        lines.append("no rule covered (no test imports or names it — a deploy failure there is a miss to trace):")
        lines.extend(f"  {f}" for f in sel.uncovered)
    return "\n".join(lines)


def listing(sel: Selection, picks: bool = False) -> str:
    """TESTS_EXTRA's form: one path a line, the reason as a comment; the
    whole tree where the full suite is due — unless `picks`: a session's
    review runs the files the rule picked, and the full suite stays the
    deploy's gate on the real image (2026-12-01: a review of a change to
    requirements.txt ran the whole tree in a session, twice)."""
    if sel.full and not picks:
        return f"tests/   # the full suite: {sel.full}\n"
    return "".join(f"{t}   # {'; '.join(r)}\n" for t, r in sorted(sel.tests.items()))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--base", help="what the change is measured against (the live commit, origin/main)")
    p.add_argument("--head", default="HEAD")
    p.add_argument("--files", nargs="*", help="the changed files, instead of a git range")
    p.add_argument("--out", type=Path, help="write the list in TESTS_EXTRA's form")
    p.add_argument("--explain", metavar="TEST", help="why this test was or was not picked")
    p.add_argument("--picks", action="store_true",
                   help="write the picked files even where the full suite is due (a session's review: "
                        "the full suite is the deploy's gate)")
    a = p.parse_args(argv)
    if a.files is None and not a.base:
        p.error("--base or --files")
    changed = sorted(a.files) if a.files is not None else changed_files(a.base, a.head)
    names = ({f: changed_names(f, a.base, a.head) for f in changed if f in HUBS}
             if a.files is None else {})
    dockerfile = (file_at(a.base, a.head, DOCKERFILE)
                  if a.files is None and DOCKERFILE in changed else None)
    if a.explain:
        print("\n".join(explain(a.explain, changed, names=names, dockerfile=dockerfile)))
        return 0
    sel = select(changed, names=names, dockerfile=dockerfile)
    print(report(sel))
    if a.out:
        a.out.write_text(listing(sel, a.picks), encoding="utf-8")
        whole = sel.full and not a.picks
        print(f"written: {a.out} ({'the full suite' if whole else f'{len(sel.tests)} file(s)'})"
              + ("; the full suite is due at the deploy" if sel.full and a.picks else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
