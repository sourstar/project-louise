"""A repository's tree at one commit, as the corpus holds it, and what the
git plugin derives from it: record ids, the module map, and the
resolution of imports and calls to uids (docs/06 §6.8, docs/09 §9.5).

Corpus layout, relative to the corpus root (app/acquire/git.py writes it):

    trees/<commit>/files/<path>     every file of the commit, byte-exact
                                    (a symlink: its target's bytes, as git
                                    stores it)
    trees/<commit>/tree.json        THE MARK, landed last: {"commit",
                                    "files": [{"path", "size", "git_blob",
                                    "mode"}]} sorted by path bytes

No network. The index of a tree is built once per process (every `.py` file
parsed by `ast`), cached on the mark's path and mtime — physical identity,
never a name.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from app.hold.codex import canonical_json

from . import pysplit

SOURCE_ID = "git"
TREES = "trees"
FILES = "files"
MARK = "tree.json"
_ID_BITS = 63
_COMMIT = re.compile(r"^[0-9a-f]{40}$")


class GitIdCollision(ValueError):
    """Two identities gave one native id: refused at build, never resolved
    by renumbering (09 §9.5)."""


def native_id(path: str, qualname: str) -> int:
    """09 §9.5 byte for byte: BLAKE2b, digest_size 8, no key, no salt, over
    the canonical JSON of `[<path>, <qualname>]`; the 8 bytes as an unsigned
    big-endian integer shifted right by one bit. A 0 is refused."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ValueError(f"a path is a non-empty string without NUL, got {path!r}")
    h = hashlib.blake2b(canonical_json([path, qualname]), digest_size=8).digest()
    n = int.from_bytes(h, "big") >> (64 - _ID_BITS)
    if n == 0:
        raise GitIdCollision(f"({path!r}, {qualname!r}) gives git:0; refused at build")
    return n


def uid(path: str, qualname: str) -> str:
    return f"{SOURCE_ID}:{native_id(path, qualname)}"


def git_blob(data: bytes) -> str:
    """git's object id of a file (06 §6.8, 09 §9.5): SHA-1 over the ASCII
    "blob ", the length in decimal, one NUL byte, then the bytes."""
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\x00" + data).hexdigest()


def is_commit(s: str) -> bool:
    return bool(_COMMIT.match(s or ""))


def tree_dir(commit: str) -> str:
    return f"{TREES}/{commit}"


def mark_path(commit: str) -> str:
    return f"{tree_dir(commit)}/{MARK}"


def file_path(commit: str, path: str) -> str:
    return f"{tree_dir(commit)}/{FILES}/{path}"


def is_binary(data: bytes) -> bool:
    """06 §6.8: not valid UTF-8, or holding a NUL byte."""
    if b"\x00" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def read_mark(mark: Path) -> dict:
    got = json.loads(Path(mark).read_bytes())
    if not isinstance(got, dict) or not is_commit(str(got.get("commit"))) \
            or not isinstance(got.get("files"), list):
        raise ValueError(f"{mark}: not a git tree mark")
    return got


# ---------------------------------------------------------------------------
# the tree's index

@dataclass
class FileIndex:
    path: str
    module: str | None
    #: top-level names this module defines: name -> kind ("function"/"class")
    defs: dict[str, str] = field(default_factory=dict)
    #: class name -> its methods' names
    methods: dict[str, set[str]] = field(default_factory=dict)
    #: module-level import bindings: bound name -> (module, name or None)
    binds: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    parsed: bool = False


@dataclass
class TreeIndex:
    commit: str
    files: dict[str, dict]                         # path -> its mark entry
    modules: dict[str, str] = field(default_factory=dict)   # dotted module -> path
    py: dict[str, FileIndex] = field(default_factory=dict)  # path -> FileIndex
    #: path -> the qualified names of its records ([""] for a file that is one)
    qualnames: dict[str, list[str]] = field(default_factory=dict)

    def text(self, root: Path, path: str) -> bytes:
        return (Path(root) / file_path(self.commit, path)).read_bytes()


def _package_of(path: str, module: str | None) -> str | None:
    if module is None:
        return None
    return module if path.endswith("/__init__.py") or path == "__init__.py" \
        else (module.rpartition(".")[0] or None)


def index_file(path: str, data: bytes) -> FileIndex:
    module = pysplit.module_name(path)
    fi = FileIndex(path=path, module=module)
    try:
        tree = ast.parse(data.decode("utf-8"))
    except (SyntaxError, UnicodeDecodeError, ValueError):
        return fi
    fi.parsed = True
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fi.defs.setdefault(node.name, "function")
        elif isinstance(node, ast.ClassDef):
            fi.defs.setdefault(node.name, "class")
            fi.methods.setdefault(node.name, set()).update(
                s.name for s in node.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)))
    for mod, name, bound in pysplit.imports_of(tree, _package_of(path, module)):
        fi.binds[bound] = (mod, name)
    return fi


_cache: dict[tuple[str, int], TreeIndex] = {}
_lock = threading.Lock()
#: files per task of the parse pool: enough to amortise a task's pickling
BATCH = 64


def _qualnames(path: str, data: bytes) -> list[str]:
    if not path.endswith(".py") or is_binary(data):
        return [""]
    try:
        return [u.qualname for u in pysplit.split(data.decode("utf-8").removeprefix("\ufeff"))]
    except (SyntaxError, ValueError):
        return [""]


def index_batch(root: str, commit: str, paths: list[str]) -> list[tuple[str, FileIndex | None, list[str]]]:
    """One task of the parse pool (module level, its arguments and result
    pickle): each file's index where it is a module, and its records'
    qualified names."""
    out = []
    for path in paths:
        try:
            data = (Path(root) / file_path(commit, path)).read_bytes()
        except OSError:
            out.append((path, None, [""]))
            continue
        fi = index_file(path, data) if pysplit.module_name(path) is not None else None
        out.append((path, fi, _qualnames(path, data)))
    return out


def index(root: Path, commit: str) -> TreeIndex:
    """The tree's index, built once per process per mark (path + mtime):
    every `.py` file parsed once, in the parse pool — the cores the node
    profile allows (CLAUDE.md, multi-threading; app/parallel.py)."""
    mark = Path(root) / mark_path(commit)
    key = (str(mark), mark.stat().st_mtime_ns)
    with _lock:
        got = _cache.get(key)
    if got is not None:
        return got
    meta = read_mark(mark)
    ti = TreeIndex(commit=commit, files={f["path"]: f for f in meta["files"]})
    for path in sorted(ti.files):
        mod = pysplit.module_name(path)
        if mod is not None:
            ti.modules.setdefault(mod, path)
    py = sorted(p for p in ti.files if p.endswith(".py"))
    for path in ti.files:
        if not path.endswith(".py"):
            ti.qualnames[path] = [""]
    from app import parallel
    tasks = [(str(root), commit, py[i:i + BATCH]) for i in range(0, len(py), BATCH)]
    for batch in parallel.each_part(index_batch, tasks):
        for path, fi, names in batch:
            ti.qualnames[path] = names
            if fi is not None and ti.modules.get(fi.module) == path:
                ti.py[path] = fi
    with _lock:
        _cache.clear()                 # one tree at a time: a new commit replaces the old
        _cache[key] = ti
    return ti


# ---------------------------------------------------------------------------
# resolution: an edge's `to` (06 §6.8, 09 §9.14)

def resolve_dotted(ti: TreeIndex, dotted: str) -> str:
    """A dotted name as the tree can place it: the uid of a module of the
    tree, of a top-level symbol of one, or of a method of one of its
    classes; `py:<dotted>` where the tree does not place it exactly."""
    parts = dotted.split(".")
    for k in range(len(parts), 0, -1):
        prefix = ".".join(parts[:k])
        path = ti.modules.get(prefix)
        if path is None:
            continue
        rest = parts[k:]
        if not rest:
            return uid(path, "")
        fi = ti.py.get(path)
        if fi is None or rest[0] not in fi.defs:
            break
        if len(rest) == 1:
            return uid(path, rest[0])
        if len(rest) == 2 and rest[1] in fi.methods.get(rest[0], ()):
            return uid(path, f"{rest[0]}.{rest[1]}")
        break
    return f"py:{dotted}"


def resolve_import(ti: TreeIndex, module: str, name: str | None) -> str:
    if name is None:
        return resolve_dotted(ti, module)
    whole = f"{module}.{name}"
    if whole in ti.modules:
        return uid(ti.modules[whole], "")
    return resolve_dotted(ti, whole)


def resolve_call(ti: TreeIndex, fi: FileIndex, written: str, *, cls: str | None,
                 local: dict[str, tuple[str, str | None]]) -> str | None:
    """The callee's `to`, or None for a call that makes no edge — a call on
    a local value or an argument (dynamic, 06 §6.8)."""
    parts = written.split(".")
    head, rest = parts[0], parts[1:]
    if head in ("self", "cls") and cls is not None:
        if len(rest) == 1 and rest[0] in fi.methods.get(cls, ()):
            return uid(fi.path, f"{cls}.{rest[0]}")
        return None
    bound = local.get(head) or fi.binds.get(head)
    if bound is not None:
        mod, name = bound
        target = mod if name is None else f"{mod}.{name}"
        if name is None and head != mod.split(".")[0]:
            target = mod                     # `import a.b as c`: c is a.b
        elif name is None:
            target = head                    # `import a.b`: `a` is bound, the call names the rest
        return resolve_dotted(ti, ".".join([target] + rest))
    if head in fi.defs:
        if not rest:
            return uid(fi.path, head)
        if len(rest) == 1 and rest[0] in fi.methods.get(head, ()):
            return uid(fi.path, f"{head}.{rest[0]}")
        return None                          # an attribute of it: not a call the tree places
    if pysplit.is_builtin(head):
        return f"py:builtins.{written}"
    return None
