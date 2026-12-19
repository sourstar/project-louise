"""Reading app/ for the rule tests of the stages (docs/notes/architecture-layout.md
§5.6; tests/test_stage_rules.py): where something is started that runs on its
own, where something is waited for, and how a runner's loop learns of a stop.

All of it is `ast` over the files: nothing of app/ is imported, so it reads a
tree that does not import, and costs under two seconds for the 521 modules.
`python -m tools.stages` prints what it finds.
"""
from __future__ import annotations

import ast
import sys
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "app"
TABLE = APP / "stages.toml"

#: what starts something that runs on its own, and as what
STARTERS = {"Thread": "thread", "Timer": "thread", "ThreadPoolExecutor": "threads",
            "ProcessPoolExecutor": "processes", "Popen": "child", "Process": "process",
            "Pool": "processes"}
#: `X.Process` and `X.Pool` are multiprocessing's only under one of these
_MP = ("multiprocessing", "mp", "ctx")


@dataclass(frozen=True)
class Start:
    module: str             # under app/: "worker", "hold.snapshot"
    line: int
    within: str             # the function it is started in, dotted through its closures
    kind: str               # thread | threads | processes | child | process
    name: str               # the thread's name as written ("pipeline-{name}"), "" where none
    target: str             # what a thread runs, as written
    daemon: str             # as written: "True", "False", ""


@dataclass(frozen=True)
class Wait:
    module: str
    line: int
    within: str
    kind: str               # result | wait | get | join | acquire | communicate | run | as_completed
    text: str


def _path(module: str, package_dir: Path) -> Path:
    base = package_dir.joinpath(*module.split("."))
    path = base.with_suffix(".py")
    return path if path.exists() else base / "__init__.py"


@lru_cache(maxsize=None)
def source_of(module: str, package_dir: Path = APP) -> str:
    return _path(module, package_dir).read_text(encoding="utf-8")


@lru_cache(maxsize=None)
def tree_of(module: str, package_dir: Path = APP) -> ast.Module:
    return ast.parse(source_of(module, package_dir))


@lru_cache(maxsize=None)
def module_names(package_dir: Path = APP) -> tuple[str, ...]:
    out = []
    for p in sorted(package_dir.rglob("*.py")):
        parts = p.relative_to(package_dir).with_suffix("").parts
        out.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return tuple(m for m in out if m)


@lru_cache(maxsize=None)
def _nodes(module: str, package_dir: Path = APP) -> tuple[tuple[ast.AST, ...], dict[ast.AST, ast.AST]]:
    """Every node of a module and each one's parent, in ONE walk: a walk of
    all of app/ is 4.5 s, and each question below would otherwise make its own."""
    nodes: list[ast.AST] = []
    parents: dict[ast.AST, ast.AST] = {}
    todo: list[ast.AST] = [tree_of(module, package_dir)]
    while todo:
        node = todo.pop()
        nodes.append(node)
        for child in ast.iter_child_nodes(node):
            parents[child] = node
            todo.append(child)
    return tuple(nodes), parents


def _modules_saying(words: tuple[str, ...], package_dir: Path) -> list[str]:
    """The modules whose text has one of the words: only they are parsed."""
    return [m for m in module_names(package_dir) if any(w in source_of(m, package_dir) for w in words)]


def _within(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    names = []
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
    return ".".join(reversed(names)) or "<module>"


def _literal(node: ast.AST | None) -> str:
    """A thread's name as written: 'commands', or f'pipeline-{name}' as pipeline-{name}."""
    if node is None:
        return ""
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "{" + ast.unparse(v.value) + "}"
                       for v in node.values)
    return "{" + ast.unparse(node) + "}"


WORKER = "node.worker"


@lru_cache(maxsize=None)
def worker_modules(package_dir: Path = APP) -> tuple[str, ...]:
    """THE MODULES THE WORKER IS: `node.worker` — the loop, the pipeline, the
    producers, the stop — and the parts its one module was divided into by
    script (tools/layout_moves.toml, the rows whose source is the worker;
    stage 6c): `node.worker_embed`, `node.worker_acquire`, … A rule that was
    read off the worker's file is read off all of them, or it stops being
    held to the code that moved. Never `node.worker_guard`, which is the
    process that watches the worker and was never part of it."""
    from tools import layout_move
    own = f"app/{WORKER.replace('.', '/')}.py"
    # a row names its two files as they were before the modules went to their packages: `here` says
    # where each is on this tree
    rows = [layout_move.here(r, REPO) for r in layout_move.rows().values() if "source" in r]
    out = [WORKER] + [r["target"].removeprefix("app/").removesuffix(".py").replace("/", ".")
                      for r in rows if r["source"] == own]
    return tuple(m for m in out if _path(m, package_dir).exists())


def worker_source(package_dir: Path = APP) -> str:
    """The text of every module of `worker_modules`, one after the other: for
    a test that asks whether the worker SAYS something, wherever."""
    return "\n".join(source_of(m, package_dir) for m in worker_modules(package_dir))


@lru_cache(maxsize=None)
def starts(package_dir: Path = APP) -> tuple[Start, ...]:
    """Every place something is started that runs on its own."""
    out: list[Start] = []
    for module in _modules_saying(tuple(f"{name}(" for name in STARTERS), package_dir):
        nodes, parents = _nodes(module, package_dir)
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            called = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if called not in STARTERS:
                continue
            base = ast.unparse(f.value) if isinstance(f, ast.Attribute) else ""
            if called in ("Pool", "Process") and not any(s in base for s in _MP):
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            out.append(Start(module, node.lineno, _within(node, parents), STARTERS[called],
                             _literal(kw.get("name", kw.get("thread_name_prefix"))),
                             ast.unparse(kw["target"]) if "target" in kw else "",
                             ast.unparse(kw["daemon"]) if "daemon" in kw else ""))
    return tuple(sorted(out, key=lambda x: (x.module, x.line)))


# ---- waits -------------------------------------------------------------------

#: a call of one of these names WAITS; with none of the arguments that bound
#: it, it waits for as long as the other side takes
_WAITS = {"result": ("timeout",), "wait": ("timeout",), "join": ("timeout",), "get": ("timeout",),
          "acquire": ("timeout", "blocking"), "communicate": ("timeout",), "as_completed": ("timeout",),
          "run": ("timeout",)}
#: what the text of a module with such a wait has (the others are not parsed)
_WAIT_WORDS = (".result()", ".wait()", ".join()", ".get()", ".acquire()", ".communicate()",
               "subprocess.run(", "concurrent.futures")

#: `x.get()` with no argument is a wait on a queue; on anything else of app/
#: (a context variable, a holder of a value) it returns at once
_QUEUE_NAMES = ("q", "queue", "inbox", "outbox")


def _is_queue(base: str) -> bool:
    last = base.rsplit(".", 1)[-1].lower().lstrip("_")
    return last in _QUEUE_NAMES or last.endswith(("_q", "_queue"))


def _futures_wait(nodes: tuple[ast.AST, ...]) -> bool:
    """`wait` is concurrent.futures' in this module (`wait(fs, timeout)`)."""
    return any(isinstance(n, ast.ImportFrom) and n.module == "concurrent.futures"
               and any(a.name == "wait" and a.asname is None for a in n.names) for n in nodes)


@lru_cache(maxsize=None)
def waits(package_dir: Path = APP) -> tuple[Wait, ...]:
    """Every wait written without a bound: `future.result()`, `event.wait()`,
    `thread.join()`, `queue.get()`, `lock.acquire()`, `proc.communicate()`,
    `proc.wait()`, `subprocess.run(...)`, and concurrent.futures' `wait(fs)`
    and `as_completed(fs)` with no timeout.

    By NAME, so it is over-inclusive on purpose and the table of
    tests/test_stage_rules.py says of each what it is; `with lock:` and a
    library's own blocking call are not seen."""
    out: list[Wait] = []
    for module in _modules_saying(_WAIT_WORDS, package_dir):
        nodes, parents = _nodes(module, package_dir)
        futures_wait = _futures_wait(nodes)
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name not in _WAITS:
                continue
            base = ast.unparse(f.value) if isinstance(f, ast.Attribute) else ""
            kws = {k.arg for k in node.keywords}
            if any(k in kws for k in _WAITS[name]) or None in kws:
                continue
            if isinstance(f, ast.Name):
                # concurrent.futures' own: the futures first, the bound second
                if name not in ("wait", "as_completed") or len(node.args) != 1:
                    continue
                if name == "wait" and not futures_wait:
                    continue
            elif name == "run":
                if base != "subprocess":
                    continue
            elif name == "as_completed":
                if len(node.args) != 1:
                    continue
            else:
                if node.args:
                    continue            # a positional argument is the bound (or a key, or a path)
                if name == "get" and not _is_queue(base):
                    continue
                if name == "join" and (base.startswith(("'", '"')) or "path" in base.lower()):
                    continue
            out.append(Wait(module, node.lineno, _within(node, parents), name,
                            ast.unparse(node)[:80]))
    return tuple(sorted(out, key=lambda x: (x.module, x.line)))


# ---- a runner's function -----------------------------------------------------

def function(spec: str, package_dir: Path = APP) -> ast.FunctionDef:
    """`worker:_pipeline_worker`, `shelf_mover:loop`, `hold.model_pass:ModelPass.run`."""
    module, _, qual = spec.partition(":")
    node: ast.AST = tree_of(module, package_dir)
    for part in qual.split("."):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                    and child.name == part:
                node = child
                break
        else:
            raise LookupError(f"{spec}: no {part!r} in app/{module.replace('.', '/')}.py")
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise LookupError(f"{spec} is not a function")
    return node


def calls(fn: ast.AST) -> set[str]:
    """The names a function calls or hands on: `f(...)`, `m.f(...)`, `target=f`."""
    out: set[str] = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


# ---- what a runner's code reaches (stage 6a: tests/test_stage_rules.py) --------
#
# A static approximation, on purpose: a function is reached where it is
# called by a plain name, through an imported module's name or through
# `self`, where a module's function is named without being called
# (`run = run or update.run_child`), and where it is handed to a call by its
# name (`partial(run_one, …)`, `Thread(target=f)`). A call through a table
# of functions or a callback handed in from elsewhere is not followed. It
# is used two ways: a DOOR a row names must be reached (a miss fails the
# test, and the row then names the hop that is reached), and a row that says
# it writes nothing must reach no opening of a manifest. What is not followed
# is not vouched for: the row's other half is the net in tests/conftest.py,
# which looks at what a test left on disk.

def dotted(node: ast.AST) -> str:
    """`a.b.c` as written, "" for anything that is not a dotted name."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else ""
    return ""


def dotted_calls(fn: ast.AST) -> set[str]:
    """Every call of a function's body as written: `at_work.unit`, `_door`."""
    return {d for n in ast.walk(fn) if isinstance(n, ast.Call) and (d := dotted(n.func))}


@lru_cache(maxsize=None)
def _defs(module: str, package_dir: Path = APP) -> dict[str, ast.AST]:
    """Every function of a module by its bare name — a method too; the first of a name wins."""
    out: dict[str, ast.AST] = {}
    for node in ast.walk(tree_of(module, package_dir)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.setdefault(node.name, node)
    return out


def _is_module(module: str, package_dir: Path) -> bool:
    base = package_dir.joinpath(*module.split("."))
    return base.with_suffix(".py").exists() or (base / "__init__.py").exists()


@lru_cache(maxsize=None)
def _written_in(module: str, package_dir: Path = APP) -> dict[int, int]:
    """id(a function of the module) -> id(the top-level statement it is written
    in): itself for a function at the module's top, its class for a method,
    the outermost function for a nested one. (`tree_of` is cached: a node's
    id is its identity for the life of the process.)"""
    out: dict[int, int] = {}
    for top in tree_of(module, package_dir).body:
        for node in ast.walk(top):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out[id(node)] = id(top)
    return out


@lru_cache(maxsize=None)
def _aliases(module: str, package_dir: Path = APP) -> dict[str, tuple[str, str]]:
    """What each imported name of a module stands for, wherever the import is
    written (top of the file or inside a function): name -> (module under
    app/, "") for a module, (module, function) for a function of one."""
    package = module.split(".")[:-1]
    out: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree_of(module, package_dir)):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("app.") and a.asname:
                    out[a.asname] = (a.name[4:], "")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[:len(package) - (node.level - 1)] + (node.module.split(".") if node.module else [])
            elif node.module == "app" or (node.module or "").startswith("app."):
                base = node.module.split(".")[1:]
            else:
                continue
            for a in node.names:
                as_module = ".".join([*base, a.name])
                if _is_module(as_module, package_dir):
                    out[a.asname or a.name] = (as_module, "")
                elif base and _is_module(".".join(base), package_dir):
                    out[a.asname or a.name] = (".".join(base), a.name)
    return out


def reach(spec: str, depth: int = 4, package_dir: Path = APP) -> dict[str, str]:
    """The functions of app/ a runner's function reaches within `depth` calls,
    each with the one it was reached from: {"share.seeder:sync": "worker:_stats_publisher"}."""
    module, _, qual = spec.partition(":")
    start = (module, qual.split(".")[-1])
    out: dict[str, str] = {}
    todo = [(start, 0, "")]
    while todo:
        (mod, name), d, via = todo.pop()
        key = f"{mod}:{name}"
        if key in out:
            continue
        fn = function(spec, package_dir) if (mod, name) == start else _defs(mod, package_dir).get(name)
        if fn is None:
            continue
        out[key] = via
        if d >= depth:
            continue
        aliases, here = _aliases(mod, package_dir), _defs(mod, package_dir)
        # every call, and every `module.function` named without being called
        # (a bare name is followed only where it is called: a local variable
        # often has a function's name)
        named = dotted_calls(fn) | {text for n in ast.walk(fn) if isinstance(n, ast.Attribute)
                                    for text in (dotted(n),) if text.count(".") == 1}
        # ...and a function handed to a call by its name: `partial(run_one, …)`, `Thread(target=f)`
        local = {a.arg for a in ast.walk(fn) if isinstance(a, ast.arg)} | {
            n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        named |= {v.id for n in ast.walk(fn) if isinstance(n, ast.Call)
                  for v in [*n.args, *(k.value for k in n.keywords)]
                  if isinstance(v, ast.Name) and v.id not in local}
        # A BARE NAME IS A FUNCTION THE CALLER CAN SEE: one at the module's top, or one written in the
        # same top-level statement as the caller (its own nested function, its encloser's). A function
        # nested in ANOTHER is reached through that other, which is walked with what is inside it —
        # never by its bare name from elsewhere. `_mode_models` says its lines through a local `log`,
        # and the module's first `log` is the one inside `_read_log`, which opens a collection: read as
        # called by the mode's runner once the worker's parts made it the first of its name (2026-12-19).
        within = _written_in(mod, package_dir)
        for name_ in named:
            head, _, rest = name_.partition(".")
            if not rest:
                if head in here and within[id(here[head])] not in (id(here[head]), within.get(id(fn))):
                    continue
                if head in here:
                    todo.append(((mod, head), d + 1, key))
                elif head in aliases and aliases[head][1]:
                    todo.append((aliases[head], d + 1, key))
            elif "." not in rest:
                if head == "self" and rest in here:
                    todo.append(((mod, rest), d + 1, key))
                elif head in aliases and not aliases[head][1]:
                    todo.append(((aliases[head][0], rest), d + 1, key))
    return out


def stop_in_loop(fn: ast.FunctionDef) -> str:
    """How the loops of a runner learn of a stop:

    "wait"  every `while` of it waits ON an event for a bounded time
            (`stop.wait(n)`): it wakes the moment the event is set;
    "poll"  a `while` asks for the stop (`x.is_set()`, a `stop()` it was
            handed) and sleeps a bounded time between two looks;
    "none"  a `while` of it neither waits on an event nor asks;
    "ends"  it has no `while`: it ends with its work.
    Its own closures are part of it; a function it calls is not."""
    loops = [n for n in ast.walk(fn) if isinstance(n, ast.While)]
    if not loops:
        return "ends"
    verdicts = []
    for loop in loops:
        waits_on = asks = sleeps = False
        for n in ast.walk(loop):
            if not isinstance(n, ast.Call):
                continue
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            bounded = bool(n.args) or any(k.arg == "timeout" for k in n.keywords)
            if name == "wait" and bounded and isinstance(n.func, ast.Attribute):
                waits_on = True
            elif name == "is_set" or (not n.args and not n.keywords and "stop" in name.lower()):
                asks = True
            elif name in ("sleep", "wait") and bounded:
                sleeps = True
            elif name in ("get", "join", "acquire") and any(k.arg == "timeout" for k in n.keywords):
                sleeps = True
        verdicts.append("poll" if asks and (sleeps or waits_on) else "wait" if waits_on else "none")
    for worst in ("none", "poll", "wait"):
        if worst in verdicts:
            return worst
    return "ends"


# ---- the table ---------------------------------------------------------------

def table(path: Path = TABLE) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def main(argv: list[str] | None = None) -> int:
    found = starts()
    kinds: dict[str, int] = {}
    for s in found:
        kinds[s.kind] = kinds.get(s.kind, 0) + 1
    print(f"{len(found)} starts in {len({s.module for s in found})} modules: "
          + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())))
    w = waits()
    by: dict[str, int] = {}
    for x in w:
        by[x.kind] = by.get(x.kind, 0) + 1
    print(f"{len(w)} waits written without a bound: " + ", ".join(f"{n} {k}" for k, n in sorted(by.items())))
    if argv and "--waits" in argv:
        for x in w:
            print(f"  {x.module}:{x.within}  {x.kind}  l.{x.line}  {x.text}")
    if argv and "--starts" in argv:
        for s in found:
            print(f"  {s.module}:{s.within}  {s.kind}  {s.name or '-'}  {s.target or '-'}  l.{s.line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
