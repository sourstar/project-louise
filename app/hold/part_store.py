"""app/hold/part_store.py — SHARD PARTS HELD ONCE PER FILESYSTEM (B1; operator,
2026-12-20, choice A; docs/notes/sisters-share-the-work.md).

Sisters hold byte-identical parts: wikipedia/-nemo 81.6 GB, gutenberg/-nemo
111 GB, EUR-Lex5/eurlex5-nemo-1024 99.7 GB on tank (München, 2026-12-20).
One node-local store per filesystem, `<store>/<pieces root hex><suffix>`,
holds each part ONCE, named by its content address: the BitTorrent v2 pieces
root 09 §9.5 already gives every part and figures container (`root`). A
SHARD tree names a stored part by a SYMBOLIC LINK, relative, so it resolves
from the host as from the container (never a hard link: operator,
2026-11-27, app/format/file_copy.py).

A REST FORM ONLY. Nothing hashed, signed or moved changes: a part's bytes,
its path in the tree (02 §2.6), its root and the torrents made from it are
what they were; every reader opens the path it always has, and the kernel
follows the link.

THE RULES
- Nothing is ever written INTO the store but a whole file whose root was
  computed from its own bytes here (`store`) or by the caller's check of
  the same bytes (`place_new`, a fetched part `holdings.promote` hashed).
  A stored file never changes: every writer of a SHARD replaces the PATH
  (`os.replace`, `shard.promote`), which replaces the link, never the bytes
  behind it.
- A part named by one tree may stay a plain file: it is stored when a
  second tree needs the same bytes (a seed, `migrate`), at no cost but a
  rename on the same filesystem.
- A forget removes the trees' links (`shutil.rmtree` never follows one); a
  stored part no tree names any more is REPORTED with its size
  (`unreferenced`) and deleted only on the operator's yes
  (`delete_unreferenced(root, yes=True)`; RULE 1: a deletion needs the
  operator's own yes, with its size).
- Crash-safe: the link is made first at a hidden name beside the part
  (`.<name>.storing`), then the file renamed into the store, then the link
  renamed over the path. A stop between leaves the hidden link, which
  `heal` finishes (or drops, when nothing moved).

THE STANDARD: content-addressed storage, as git's object store names an
object by its hash (seed.py's note "C"). Not adopted whole: a stored file
is not reference-counted on every write; `unreferenced` is a sweep of every
tree's links (git's `gc` reachability walk), run when asked.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable, Iterator

from app.pack.records import PART_STORE

#: the store's directory, one per filesystem (`store_of`); the records reader
#: keys its caches on a link into it (app/pack/records.py `content_key`)
STORE = PART_STORE
#: the suffixes a stored file keeps (09 §9.5: record parts, figures containers;
#: 09 §9.14: relations parts), longest first
SUFFIXES = (".jsonl.zst", ".fig.zst", ".parquet")
#: a stored file's name: 64 hex of its pieces root, then its suffix
_STORED = re.compile(r"^([0-9a-f]{64})(\.[A-Za-z0-9.]+)$")
#: the hidden link a store-and-link leaves until it completes (`heal`)
HIDDEN = ".storing"
#: the migration's journal, in the store (one line a step, appended)
JOURNAL = "migrate.journal.jsonl"
#: a collection's SHARD tree, `<root>/<name>/shard` (app/hold/shard.py SHARD_DIR)
SHARD_DIR = "shard"
#: the SHARD tree's top-level directories whose files are parts (02 §2.6)
PART_DIRS = ("records", "relations", "figures")


class StoreError(OSError):
    """A part that cannot be stored or linked as asked: nothing changed."""


# ---- where ----------------------------------------------------------------

def _dev(p: Path) -> int:
    while not p.exists() and p != p.parent:
        p = p.parent
    return os.stat(p).st_dev


def store_of(tree: Path) -> Path:
    """The store for the SHARD tree `tree`: beside every collection's tree on
    its filesystem — `<SHARDS_ROOT>/.parts` where the tree is a folder there
    (the node: one mount per kind, `/shards/<name>`), else `<root>/.parts`
    for `<root>/<name>/shard`. Whether a rename reaches it from the tree is
    `reachable`'s question: a tree on a filesystem of its own (a dataset of
    its own) shares with nobody and keeps its parts as plain files."""
    t = Path(tree).resolve()
    shards = os.getenv("SHARDS_ROOT", "").strip()
    base: Path
    if shards and t.parent == Path(shards).resolve():
        base = t.parent
    elif t.name == SHARD_DIR:
        base = t.parent.parent
    else:
        base = t.parent
    return base / STORE


def reachable(tree: Path) -> bool:
    """The tree's store is on the tree's filesystem: a rename moves a part
    into it, and no byte is copied."""
    try:
        return _dev(store_of(tree)) == os.stat(Path(tree).resolve()).st_dev
    except OSError:
        return False


def shares_store(a: Path, b: Path) -> bool:
    """The two trees name parts in one store, on its filesystem: a part one
    holds is given to the other by a link, never by a copy."""
    return store_of(a) == store_of(b) and reachable(a) and reachable(b)


def is_part_name(name: str) -> bool:
    """A record part, a relations part or a figures container by its name
    (`SUFFIXES`): what the store holds. A snapshot's other files (its
    `validation.json`, small) stay plain files in each tree."""
    return any(name.endswith(s) for s in SUFFIXES)


def suffix_of(name: str) -> str:
    """`.jsonl.zst`, `.fig.zst`, `.parquet` — what a stored file keeps of its
    path's name (a superseded version's snapshot id is not part of it)."""
    for s in SUFFIXES:
        if name.endswith(s):
            return s
    return "".join(Path(name).suffixes[-1:]) or ".bin"


def stored_file(store: Path, root: str, name: str) -> Path:
    """`<store>/<64 hex of root><suffix>`."""
    hexed = str(root).split(":", 1)[-1]
    if not re.fullmatch(r"[0-9a-f]{64}", hexed):
        raise StoreError(f"{root!r} is not a pieces root (09 §9.5)")
    return Path(store) / f"{hexed}{suffix_of(name)}"


def root_of_stored(p: Path) -> str | None:
    """The pieces root a stored file's name gives, or None for any other file."""
    m = _STORED.match(Path(p).name)
    return f"sha256:{m.group(1)}" if m else None


def stored_target(path: Path) -> Path | None:
    """The stored file `path` links to, or None where `path` is not a link
    into a store (a plain file, a link elsewhere, a dangling link)."""
    p = Path(path)
    if not p.is_symlink():
        return None
    try:
        t = p.resolve(strict=True)
    except OSError:
        return None
    return t if t.parent.name == STORE and root_of_stored(t) else None


def physical(path: Path) -> Path:
    """The file a path reaches: a stored part's one name, whichever tree's
    link named it (CLAUDE.md: caches key on physical identity)."""
    return Path(os.path.realpath(path))


# ---- the moves ------------------------------------------------------------

def _hidden(path: Path) -> Path:
    return path.with_name(f".{path.name}{HIDDEN}")


@contextlib.contextmanager
def _locked(store: Path) -> Iterator[None]:
    """One mover of the store at a time, across processes: a link made while
    `delete_unreferenced` sweeps would name a file it deletes."""
    store.mkdir(parents=True, exist_ok=True)
    with open(store / ".lock", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _symlink(path: Path, stored: Path, at: Path) -> None:
    """`at` made a RELATIVE link to `stored`, computed between the physical
    directories (forget._relative_link's rule: it reaches the same file
    wherever the root is mounted)."""
    rel = os.path.relpath(Path(stored).resolve(), path.parent.resolve())
    if at.is_symlink() or at.exists():
        at.unlink()
    at.symlink_to(rel)


def heal(path: Path) -> str | None:
    """A store-and-link of `path` cut short, finished: "linked" where the
    file had moved into the store (the hidden link renamed over the path),
    "dropped" where nothing had moved (the hidden link removed); None when
    there was nothing to finish."""
    path = Path(path)
    hidden = _hidden(path)
    if not hidden.is_symlink():
        return None
    if hidden.exists() and not path.exists() and not path.is_symlink():
        os.replace(hidden, path)
        return "linked"
    hidden.unlink()
    return "dropped"


def link(path: Path, stored: Path) -> None:
    """`path` made a link to the stored file, atomically (a hidden name
    renamed over it). The caller has verified that `path`, where it exists,
    holds the same bytes: whatever it was is replaced by the name."""
    path = Path(path)
    if not Path(stored).is_file() or root_of_stored(stored) is None:
        raise StoreError(f"{stored}: not a stored part")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.linking")
    _symlink(path, stored, tmp)
    os.replace(tmp, path)


def store(path: Path, tree: Path, root: str | None = None, *, hashed: str | None = None) -> Path:
    """THE PART AT `path` (in the SHARD tree `tree`) HELD BY THE STORE, and
    `path` a link to it; the stored file. Already a link into the store: its
    target, unchanged. A plain file: its pieces root computed from its bytes
    (or `hashed`, this very pass's computation over them), held to `root`
    when one is given; then renamed into the store — or, where the store
    holds these bytes already (its name IS their root, computed when it was
    stored), replaced by the link, which frees its bytes."""
    from . import shard as shard_mod
    path, tree = Path(path), Path(tree)
    heal(path)
    held = stored_target(path)
    if held is not None:
        if root and root_of_stored(held) != root:
            raise StoreError(f"{path} links to the stored {held.name}, not to {root[:23]}…")
        return held
    if not path.is_file() or path.is_symlink():
        raise StoreError(f"{path}: not a part this tree holds")
    got = hashed or shard_mod.pieces_root_of(path)
    if root and got != root:
        raise StoreError(f"{path}: its pieces root is {got[:23]}…, not {root[:23]}…; nothing is stored")
    st = os.stat(path)
    s = store_of(tree)
    if not reachable(tree):
        raise StoreError(f"{tree} is on another filesystem than the store {s}: nothing is stored")
    dest = stored_file(s, got, path.name)
    with _locked(s):
        now = os.stat(path)
        if (now.st_ino, now.st_size, now.st_mtime_ns) != (st.st_ino, st.st_size, st.st_mtime_ns):
            raise StoreError(f"{path} changed while it was hashed; nothing is stored — run it again")
        hidden = _hidden(path)
        _symlink(path, dest, hidden)
        if not dest.exists():
            os.rename(path, dest)            # same filesystem: no byte moves
        os.replace(hidden, path)             # the plain copy, where it stayed, goes here
    return dest


def place_new(src: Path, target: Path, tree: Path, root: str) -> bool:
    """A NEW part (`src`, whose root the caller computed from these very
    bytes) put at `target` through the store: linked to the stored file
    where the store holds it already — a sister's — and `src` removed; else,
    where `src` is on the store's filesystem, renamed into it and linked.
    False, nothing changed, otherwise (the caller moves it as before: the
    first holder of a part fetched onto another filesystem keeps it plain)."""
    src, target, tree = Path(src), Path(target), Path(tree)
    if not reachable(tree):
        return False                          # a tree on a filesystem of its own
    s = store_of(tree)
    dest = stored_file(s, root, target.name)
    with _locked(s):
        if dest.is_file():
            link(target, dest)
            src.unlink()
            return True
        try:
            if _dev(s) != os.stat(src).st_dev:
                return False
        except OSError:
            return False
        os.rename(src, dest)
        link(target, dest)
    return True


# ---- what the trees name ----------------------------------------------------

def trees(root: Path) -> list[Path]:
    """Every SHARD tree that can name a part in the stores of `root`'s
    collections: each collection's `shard`, and every folder under
    SHARDS_ROOT (a tree whose collection went keeps its links until its
    folder goes)."""
    from . import shard as shard_mod
    root = Path(root)
    out: list[Path] = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        t = shard_mod.shard_dir(d)
        if not d.name.startswith(".") and t.is_dir():
            out.append(t)
    shards = os.getenv("SHARDS_ROOT", "").strip()
    if shards and Path(shards).is_dir():
        seen = {t.resolve() for t in out}
        out += [d for d in sorted(Path(shards).iterdir())
                if d.is_dir() and not d.is_symlink() and not d.name.startswith(".") and d.resolve() not in seen]
    return out


def _links(tree: Path) -> Iterator[Path]:
    """Every link under the tree's part directories, hidden ones included."""
    for top in PART_DIRS:
        for base, _dirs, names in os.walk(Path(tree) / top):
            for nm in names:
                p = Path(base) / nm
                if p.is_symlink():
                    yield p


def stores(root: Path) -> list[Path]:
    """The stores `root`'s trees use, each once."""
    return sorted({store_of(t) for t in trees(root) if reachable(t)})


def unreferenced(root: Path, *, excluding: Iterable[Path] = ()) -> list[dict[str, Any]]:
    """EVERY STORED PART NO TREE NAMES: `{"path", "root", "bytes"}`, the
    stores of `root`'s trees swept against every link those trees hold —
    but the trees `excluding` names (a forget's dry run: what its links
    alone keep). Read only; nothing is deleted here (RULE 1: a deletion is
    the operator's yes, with its size — `delete_unreferenced`)."""
    all_trees = trees(root)
    held = sorted({store_of(t) for t in all_trees if reachable(t)})
    held = [s for s in held if s.is_dir()]
    if not held:
        return []                            # no store: nothing to sweep
    named: set[Path] = set()
    left_out = {Path(t).resolve() for t in excluding}
    for t in all_trees:
        if t.resolve() in left_out:
            continue
        for p in _links(t):
            try:
                named.add(p.resolve(strict=True))
            except OSError:
                continue
    out = []
    for s in held:
        for f in sorted(s.iterdir()):
            if root_of_stored(f) is None or not f.is_file() or f.is_symlink():
                continue
            if f.resolve() not in named:
                out.append({"path": str(f), "root": root_of_stored(f), "bytes": f.stat().st_size})
    return out


def delete_unreferenced(root: Path, *, yes: bool = False) -> dict[str, Any]:
    """The stored parts no tree names, deleted — ONLY with `yes`, the
    operator's (RULE 1); without it, what would go and its size, and
    nothing deleted. Swept again under each store's lock, so a link made
    meanwhile keeps its part."""
    found = unreferenced(root)
    total = sum(f["bytes"] for f in found)
    if not yes:
        return {"would_delete": found, "bytes": total, "deleted": [], "yes": False}
    deleted: list[dict[str, Any]] = []
    for s in stores(root):
        if not s.is_dir():
            continue
        with _locked(s):
            for f in unreferenced(root):
                if Path(f["path"]).parent == s:
                    Path(f["path"]).unlink(missing_ok=True)
                    deleted.append(f)
    return {"deleted": deleted, "bytes": sum(f["bytes"] for f in deleted), "yes": True}


# ---- the migration ------------------------------------------------------------

def _journal(store: Path, entry: dict[str, Any]) -> None:
    store.mkdir(parents=True, exist_ok=True)
    with open(store / JOURNAL, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": round(time.time(), 3), **entry}, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _plain_parts(tree: Path) -> Iterator[Path]:
    """The tree's parts held as plain files (not yet links): every file
    under its part directories whose name a stored file could take."""
    for top in PART_DIRS:
        for base, _dirs, names in os.walk(Path(tree) / top):
            for nm in names:
                p = Path(base) / nm
                if nm.startswith(".") or p.is_symlink() or not p.is_file():
                    continue
                if any(nm.endswith(s) for s in SUFFIXES):
                    yield p


PROGRESS_STEP = 0.05


def _hashed_groups(groups: list[list[Path]], *, log=lambda m: None, label: str = ""
                   ) -> Iterator[tuple[int, dict[Path, str]]]:
    """Each group's pieces roots, yielded (its index, path -> root) the moment
    its last member is hashed, while the pool goes on with the others — so
    what is stored from a group never waits for the whole pass (the node,
    2026-12-21: ~1 TB hashed before the first part was stored, and a stop
    would have hashed it all again). The node profile's cores at once
    (CLAUDE.md: multi-threading is a must; hashlib lets go of the GIL over a
    block); a line every `PROGRESS_STEP` of the bytes, with its rate. A part
    that cannot be hashed keeps its group plain and is raised after the
    others are yielded — one unreadable file costs no other group its store.
    The standard form: `concurrent.futures.as_completed` over the pool."""
    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from app.engines import parallel
    from . import shard as shard_mod
    paths = [p for g in groups for p in g]
    if not paths:
        return
    size = {p: p.stat().st_size for p in paths}
    total = sum(size.values()) or 1
    left = [len(g) for g in groups]
    got: list[dict[Path, str]] = [{} for _ in groups]
    done = 0
    next_line = PROGRESS_STEP
    t0 = time.monotonic()
    n = max(1, min(parallel.processes(), len(paths)))
    with ThreadPoolExecutor(max_workers=n, thread_name_prefix="part-store-hash") as pool:
        futures = {pool.submit(shard_mod.pieces_root_of, p): (i, p)
                   for i, g in enumerate(groups) for p in g}
        failed: BaseException | None = None
        try:
            for fut in as_completed(futures):
                i, p = futures[fut]
                done += size[p]
                try:
                    got[i][p] = fut.result()
                except Exception as e:           # this group is not stored; the others still are
                    failed = failed or e
                    left[i] = -1
                    continue
                if done / total >= next_line or done == total:
                    dt = max(time.monotonic() - t0, 1e-9)
                    log(f"[part store] {label}hashed {done / 2**30:.1f} of {total / 2**30:.1f} GiB "
                        f"({100 * done / total:.0f} %), {done / dt / 2**20:.0f} MiB/s")
                    while next_line <= done / total:
                        next_line += PROGRESS_STEP
                if left[i] < 0:
                    continue
                left[i] -= 1
                if not left[i]:
                    yield i, got[i]
                    got[i] = {}
        finally:
            for fut in futures:
                fut.cancel()
        if failed is not None:
            raise failed


def migrate(root: Path, names: Iterable[str], *, dry_run: bool = True, every_part: bool = True,
            log=print) -> dict[str, Any]:
    """SISTERS' IDENTICAL PARTS HELD ONCE (B1's migration; the node STOPPED).

    Over the SHARD trees of `names` (a sister group: the pair, or a
    collection and its sisters), every part held as a plain file whose size
    another part of the group (or a stored file) shares is hashed; parts of
    one pieces root are then held once: the first renamed into the store
    (same filesystem: no extra space), each other copy replaced by a link —
    only after ITS OWN bytes hashed to that root, never by a same name or
    size alone. With `every_part` (the default) a part no other holds is
    stored too — renamed in, a link left — so every part of the trees is
    named by its content, what the record caches key on (W5,
    app/pack/records.py `content_key`: a plain part's cached reads are
    checked against its bytes at every look); without it, it stays plain.

    The dry run hashes nothing: it reports, per collection, the bytes of its
    plain parts that share a SIZE with another's — what at most is freed;
    the run says what was. Resumable and journaled: each step is appended
    to the store's journal before it acts, a part already a link is passed,
    and a step a stop cut short is finished by `heal` when run again."""
    from . import collection as col
    root = Path(root)
    names = list(dict.fromkeys(names))
    tree_of = {n: col.shard_dir_of(root, n) for n in names}
    groups: dict[Path, list[str]] = {}
    apart: list[str] = []
    for n, t in tree_of.items():
        if t.exists():
            if reachable(t):
                groups.setdefault(store_of(t), []).append(n)
            else:
                apart.append(n)
    out: dict[str, Any] = {"dry_run": dry_run, "collections": {n: {"parts": 0, "bytes": 0} for n in names},
                           "stores": [str(s) for s in groups], "freed": 0, "stored": 0, "linked": 0,
                           "to_store": {"parts": 0, "bytes": 0},
                           # a tree a rename cannot take into the store (a filesystem of its own):
                           # its parts stay plain, and the operator hears of it
                           "apart": apart}
    for s, members in groups.items():
        # a step a stop cut short, finished before anything is read
        if not dry_run:
            for n in members:
                for top in PART_DIRS:
                    for base, _d, nms in os.walk(tree_of[n] / top):
                        for nm in nms:
                            if nm.startswith(".") and nm.endswith(HIDDEN):
                                heal(Path(base) / nm[1:-len(HIDDEN)])
        # a stored file keeps its suffix: parts meet by (size, suffix)
        by_size: dict[tuple[int, str], list[tuple[str, Path]]] = {}
        for n in members:
            for p in _plain_parts(tree_of[n]):
                by_size.setdefault((p.stat().st_size, suffix_of(p.name)), []).append((n, p))
        in_store: dict[tuple[int, str], list[Path]] = {}
        if s.is_dir():
            for f in s.iterdir():
                if root_of_stored(f) is not None and f.is_file():
                    in_store.setdefault((f.stat().st_size, suffix_of(f.name)), []).append(f)
        shared = {size: held for size, held in by_size.items()
                  if every_part or len(held) + len(in_store.get(size, ())) >= 2}
        if dry_run:
            if every_part:
                alone = [(sz, h) for sz, h in shared.items() if len(h) + len(in_store.get(sz, ())) < 2]
                out["to_store"]["parts"] += len(alone)
                out["to_store"]["bytes"] += sum(sz for (sz, _x), _h in alone)
                shared = {sz: h for sz, h in shared.items() if len(h) + len(in_store.get(sz, ())) >= 2}
            for (size, sfx), held in shared.items():
                # the first plain copy of a size is renamed in, unless the store has one
                for n, _p in held[0 if in_store.get((size, sfx)) else 1:]:
                    out["collections"][n]["parts"] += 1
                    out["collections"][n]["bytes"] += size
                    out["freed"] += size
            continue
        # one group per (size, suffix): parts of one root share both, so a group is
        # stored the moment its own members are hashed — a stop loses at most the
        # groups in flight, and the run after it hashes only what is still plain
        size_groups = [[p for _n, p in held] for held in shared.values()]
        candidates = [p for g in size_groups for p in g]
        log(f"[part store] {s}: hashing {len(candidates)} part(s) of {', '.join(members)} "
            f"({sum(p.stat().st_size for p in candidates) / 2**30:.1f} GiB), each size group "
            f"stored as soon as it is hashed")
        owner = {p: n for held in shared.values() for n, p in held}
        pos = {p: i for i, p in enumerate(candidates)}
        for _i, roots in _hashed_groups(size_groups, log=log, label=f"{s}: "):
            by_root: dict[tuple[str, str], list[Path]] = {}
            for p, r in roots.items():
                by_root.setdefault((r, suffix_of(p.name)), []).append(p)
            for (r, _sfx), held in sorted(by_root.items()):
                held.sort(key=pos.__getitem__)       # the first found is the one renamed in, as before
                dest = stored_file(s, r, held[0].name)
                if len(held) < 2 and not dest.exists() and not every_part:
                    continue                         # no other holds it: a plain file it stays
                for p in held:
                    size = p.stat().st_size
                    existed = dest.exists()
                    _journal(s, {"op": "store", "path": str(p), "root": r, "bytes": size})
                    store(p, tree_of[owner[p]], r, hashed=r)
                    _journal(s, {"op": "done", "path": str(p), "root": r,
                                 "how": "linked" if existed else "stored"})
                    if existed:
                        out["linked"] += 1
                        out["freed"] += size
                        out["collections"][owner[p]]["parts"] += 1
                        out["collections"][owner[p]]["bytes"] += size
                    else:
                        out["stored"] += 1
    log(f"[part store] {'would free at most' if dry_run else 'freed'} {out['freed'] / 2**30:.2f} GiB: "
        + ", ".join(f"{n} {v['bytes'] / 2**30:.2f} GiB ({v['parts']} part(s))"
                    for n, v in out["collections"].items()))
    return out
