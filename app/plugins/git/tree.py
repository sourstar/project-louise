"""A repository as the corpus holds it — git's own objects — and what the
git plugin derives from it: record ids, the tree's module map, and the
resolution of imports and calls to uids (docs/06 §6.8, docs/09 §9.5).

Corpus layout, relative to the corpus root (app/acquire/git.py writes it):

    repo.git/                   a bare repository: git's objects exactly as
                                the forge serves them over its own protocol,
                                every commit reachable from the followed ref
    runs/<commit>.json          THE MARK of a run, landed last, once every
                                object of the commit's history, every tag
                                and every LFS object is held: {"commit",
                                "ref", "tags": {name: object id},
                                "lfs_missing": [oid, …]}
    lfs/objects/<oid[0:2]>/<oid[2:4]>/<oid>
                                a Git LFS object, git-lfs's own layout

No network. A tree's index is built once per process (every `.py` file
parsed by `ast`, in the parse pool), cached on the mark's path and mtime —
physical identity, never a name.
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
REPO = "repo.git"
RUNS = "runs"
_ID_BITS = 63
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
#: git's tree entry modes (git's own, octal): a file, an executable, a
#: symbolic link (its target is the blob), a submodule (a commit of ANOTHER
#: repository, the gitlink), a tree
MODE_FILE, MODE_EXEC, MODE_LINK, MODE_GITLINK, MODE_TREE = 0o100644, 0o100755, 0o120000, 0o160000, 0o040000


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


def commit_native_id(sha: str) -> int:
    """A commit's record (09 §9.5): the same function over `["", <commit
    id>]` — no file's path is empty, so it never meets a file's id."""
    if not is_commit(sha):
        raise ValueError(f"a commit id is 40 lowercase hex, got {sha!r}")
    h = hashlib.blake2b(canonical_json(["", sha]), digest_size=8).digest()
    n = int.from_bytes(h, "big") >> (64 - _ID_BITS)
    if n == 0:
        raise GitIdCollision(f"commit {sha} gives git:0; refused at build")
    return n


def commit_uid(sha: str) -> str:
    return f"{SOURCE_ID}:{commit_native_id(sha)}"


def tag_native_id(name: str) -> int:
    """A tag's record (09 §9.5): the same function over `["", "refs/tags/<name>"]`
    — a ref name is never a commit id, and no entry's path is empty."""
    if not name or "\x00" in name:
        raise ValueError(f"a tag name is a non-empty string without NUL, got {name!r}")
    h = hashlib.blake2b(canonical_json(["", f"refs/tags/{name}"]), digest_size=8).digest()
    n = int.from_bytes(h, "big") >> (64 - _ID_BITS)
    if n == 0:
        raise GitIdCollision(f"tag {name} gives git:0; refused at build")
    return n


def tag_uid(name: str) -> str:
    return f"{SOURCE_ID}:{tag_native_id(name)}"


# ---------------------------------------------------------------------------
# Git LFS (git-lfs's own pointer format and object layout, docs/06 §6.8)

LFS = "lfs/objects"
LFS_VERSION = b"version https://git-lfs.github.com/spec/v1\n"
_LFS_OID = re.compile(rb"^oid sha256:([0-9a-f]{64})$")
_LFS_SIZE = re.compile(rb"^size (\d+)$")


def lfs_pointer(data: bytes) -> dict | None:
    """`{oid, size}` where the blob is a Git LFS pointer file (git-lfs's spec:
    under 1024 bytes, `version` first, then sorted `key value` lines, `oid
    sha256:<hex>` and `size <n>` among them), else None."""
    if len(data) >= 1024 or not data.startswith(LFS_VERSION) or not data.endswith(b"\n"):
        return None
    oid = size = None
    for line in data[len(LFS_VERSION):-1].split(b"\n"):
        if m := _LFS_OID.match(line):
            oid = m.group(1).decode()
        elif m := _LFS_SIZE.match(line):
            size = int(m.group(1))
    return {"oid": oid, "size": size} if oid and size is not None else None


def lfs_path(oid: str) -> str:
    """git-lfs's own layout: `lfs/objects/<oid[0:2]>/<oid[2:4]>/<oid>`."""
    return f"{LFS}/{oid[0:2]}/{oid[2:4]}/{oid}"


def git_blob(data: bytes) -> str:
    """git's object id of a file (06 §6.8, 09 §9.5): SHA-1 over the ASCII
    "blob ", the length in decimal, one NUL byte, then the bytes."""
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\x00" + data).hexdigest()


def is_commit(s: str) -> bool:
    return bool(_COMMIT.match(s or ""))


def repo_dir(root: Path) -> Path:
    return Path(root) / REPO


def mark_path(commit: str) -> str:
    return f"{RUNS}/{commit}.json"


_repos: dict[str, object] = {}


def open_repo(root: Path):
    """The corpus's bare repository (dulwich), one per process per path."""
    from dulwich.repo import Repo
    key = str(repo_dir(root).resolve())
    with _lock:
        got = _repos.get(key)
        if got is None:
            got = _repos[key] = Repo(key)
    return got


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
    if not isinstance(got, dict) or not is_commit(str(got.get("commit"))):
        raise ValueError(f"{mark}: not a git run mark")
    return got


def walk_tree(repo, tree_sha: bytes, prefix: str = ""):
    """`(path, mode, sha hex)` of every entry of a tree, recursively; a
    submodule is an entry (its commit), never entered. A name that is not
    UTF-8 is refused: a path is a record's identity (09 §9.5)."""
    tree = repo[tree_sha]
    for entry in tree.items():
        try:
            name = entry.path.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError(f"{prefix}{entry.path!r}: a path that is not UTF-8") from e
        path = f"{prefix}{name}"
        if entry.mode == MODE_TREE:
            yield from walk_tree(repo, entry.sha, path + "/")
        else:
            yield path, entry.mode, entry.sha.decode("ascii")


def tree_files(repo, commit: str) -> dict[str, dict]:
    """path -> {mode, git_blob, size, lfs} for every entry of the commit's
    tree; `lfs` is the pointer's `{oid, size}` for a Git LFS pointer."""
    c = repo[commit.encode("ascii")]
    files: dict[str, dict] = {}
    for path, mode, sha in walk_tree(repo, c.tree):
        if mode == MODE_GITLINK:
            files[path] = {"mode": mode, "git_blob": sha, "size": None, "lfs": None}
            continue
        data = repo.object_store.get_raw(sha.encode("ascii"))[1]
        files[path] = {"mode": mode, "git_blob": sha, "size": len(data),
                       "lfs": lfs_pointer(data) if mode != MODE_LINK else None}
    return files


def peel(repo, sha: str) -> str | None:
    """The commit a tag's object finally names, or None (a tag of a tree or
    a blob)."""
    from dulwich.objects import Commit, Tag
    obj = repo[sha.encode("ascii")]
    while isinstance(obj, Tag):
        obj = repo[obj.object[1]]
    return obj.id.decode("ascii") if isinstance(obj, Commit) else None


def history(repo, commit: str) -> list[str]:
    """Every commit reachable from `commit` (all parents, merges' too), each
    once, in git's own walk order (newest first by commit time)."""
    return [e.commit.id.decode("ascii") for e in repo.get_walker(include=[commit.encode("ascii")])]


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
    files: dict[str, dict]                         # path -> {mode, git_blob, size}
    modules: dict[str, str] = field(default_factory=dict)   # dotted module -> path
    py: dict[str, FileIndex] = field(default_factory=dict)  # path -> FileIndex
    #: path -> the qualified names of its records ([""] for a file that is one)
    qualnames: dict[str, list[str]] = field(default_factory=dict)

    def text(self, root: Path, path: str) -> bytes:
        """The file's bytes: the blob as git stores it, or for a Git LFS
        pointer the LFS object it names (its sha256 checked when landed)."""
        entry = self.files[path]
        if entry["mode"] == MODE_GITLINK:
            raise ValueError(f"{path}: a submodule, a commit of another repository, has no bytes here")
        lfs = entry.get("lfs")
        if lfs is not None and not lfs.get("missing"):
            return (Path(root) / lfs_path(lfs["oid"])).read_bytes()
        return open_repo(root)[entry["git_blob"].encode("ascii")].as_raw_string()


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


def index_batch(root: str, paths: list[tuple[str, str]]) -> list[tuple[str, FileIndex | None, list[str]]]:
    """One task of the parse pool (module level, its arguments and result
    pickle): each file's index where it is a module, and its records'
    qualified names. `paths` are (path, blob id)."""
    repo = open_repo(Path(root))
    out = []
    for path, blob in paths:
        try:
            data = repo[blob.encode("ascii")].as_raw_string()
        except KeyError:
            out.append((path, None, [""]))
            continue
        fi = index_file(path, data) if pysplit.module_name(path) is not None else None
        out.append((path, fi, _qualnames(path, data)))
    return out


def index(root: Path, commit: str) -> TreeIndex:
    """The tree's index, built once per process per mark (path + mtime):
    every `.py` file parsed once, in the parse pool — the cores the node
    profile allows (CLAUDE.md, multi-threading; app/engines/parallel.py)."""
    mark = Path(root) / mark_path(commit)
    key = (str(mark), mark.stat().st_mtime_ns)
    with _lock:
        got = _cache.get(key)
    if got is not None:
        return got
    meta = read_mark(mark)
    missing = set(meta.get("lfs_missing") or [])
    repo = open_repo(root)
    files = tree_files(repo, commit)
    for entry in files.values():
        if entry.get("lfs") is not None:
            entry["size"] = entry["lfs"]["size"]
            if entry["lfs"]["oid"] in missing:
                entry["lfs"] = {**entry["lfs"], "missing": True}
    ti = TreeIndex(commit=commit, files=files)
    for path in sorted(ti.files):
        mod = pysplit.module_name(path)
        if mod is not None and files[path]["mode"] != MODE_GITLINK:
            ti.modules.setdefault(mod, path)
    py = sorted(p for p, e in files.items() if p.endswith(".py") and e["mode"] != MODE_GITLINK)
    for path in ti.files:
        if path not in py:
            ti.qualnames[path] = [""]
    from app.engines import parallel
    tasks = [(str(root), [(p, files[p]["git_blob"]) for p in py[i:i + BATCH]])
             for i in range(0, len(py), BATCH)]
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
