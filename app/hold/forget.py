"""`hold collection forget` — stop holding a collection on this peer (07 §7.3,
§7.7; 02 §2.9).

What goes: the held file (`collections/<name>.toml`, 07 §7.8 — the node
stops serving the collection at its next round and starts no thread for
it); then, for a never-share collection, every deposit erased leaving no
trace (02 §2.9: "erasing every deposit followed by removing the
collection's directory"); then the directory whole — SHARD, state, indexes,
vector table, origin. With `--kinds vectors` only the vector-side members
of the SHARD and the vector table go, and the collection stays held. The
Codex as published, this peer's attestations as published and what other
peers hold are untouched: a peer may stop holding (01, promise 7 is about
the network). Nothing is announced yet, so nothing is withdrawn.

On a running node this runs IN THE WORKER (app/node/jobs.py, the DEPOSIT kind's
op "forget"): the worker is the one writer of a collection's indexes, and
it retires the collection's threads first (`worker.retire_collection`).
Idempotent: a member is gone entire or still there (07 §7.7), and
forgetting what is not held is nothing to do.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any, Callable

from .codex import CodexError

#: 09 §9.16's vector-side members of a SHARD, by their prefixes
VECTOR_MEMBER_PREFIXES = ("vectors-", "buckets-", "bundle-", "centres-")
#: the `--kinds` taken apart today; everything else goes with the copy whole
KINDS = ("vectors",)
#: A CORPUS IS DELETED ONLY WITH ITS OWN FLAG (the operator, 2026-12-02, "A"):
#: a forget keeps the collection's origin folder — days of fetching at an
#: origin's pace, and runs an origin may no longer serve — unless asked
#: `--with-corpus`, and names it with its size. A deposit's documents are
#: the exception: erased with it, no trace (02 §2.9)
WITH_CORPUS = "--with-corpus"
class CorpusInside(CodexError):
    """The collection's corpus is a directory inside it, nobody else reads it,
    and the forget was not given --with-corpus: refused, nothing removed."""


#: the seconds a forget spends counting a kept corpus's bytes (a walk of
#: /corpora/met's half a million files outlasts minutes): past it, "at least"
CORPUS_SIZE_S = 20.0


#: the vector store renamed aside, under the vector write lock, before it is
#: removed: `lance.forgotten-<ns>` (no `.lance` suffix: never listed as a table)
ASIDE = "lance.forgotten-"


def next_after_vectors(name: str, mode: str | None) -> str:
    """What the worker does with documents whose vectors are gone, under the
    collection's embed setting — the sentence `forget --kinds vectors`
    prints. The command never changes the setting itself: `--kinds vectors`
    says "stop holding vectors here", and only `embed = off` keeps it so."""
    from app.engines import collections as collections_mod
    label = collections_mod.EMBED_MODE_LABELS.get(mode or "", mode or "unknown")
    off = f"`louise hold config apply {name} --set embed=off`"
    if mode == "off":
        return (f"embed is off ({label}): they wait, counted as waiting, not done — peers' bundles "
                f"may still bring vectors in; `louise hold config apply {name} --set embed=all` "
                f"embeds them here again")
    if mode == "all":
        return (f"embed is all ({label}): the worker embeds every one of them again. To stop "
                f"holding vectors here, {off} — then they wait, counted as waiting, not done")
    if mode == "p2p":
        return (f"embed is p2p ({label}): the worker embeds again the parts rendezvous gives this "
                f"node, peers' bundles bring the rest. To stop holding vectors here, {off}")
    if mode == "lazy":
        return (f"embed is lazy ({label}): the worker embeds what a search needs, the rest wait. "
                f"To stop holding vectors here, {off}")
    return (f"embed is {label}: what the worker embeds again is that setting's; to stop holding "
            f"vectors here, {off}")


def _embed_mode(name: str) -> str | None:
    """The collection's embed mode as the worker resolves it (invariant 10:
    `effective_config`, the node's own resolution), None when not loaded."""
    try:
        from app.engines import collections as collections_mod
        from app.hold import effective_config
        c = collections_mod.by_name(name)
        return None if c is None else str(effective_config._embed_mode(c)["value"])
    except Exception:                                   # noqa: BLE001 — the sentence says "unknown"
        return None


def _forget_vectors(root: Path, name: str, codex, base: Path, *, kinds, dry_run: bool) -> dict[str, Any]:
    """`--kinds vectors`: the SHARD's vector-side members and the vector store
    go, and the collection stays held — and EVERY DOCUMENT MARKED EMBEDDED IS
    NOT ANY MORE (2026-11-07): still `embed_done = 1` with its vectors gone it
    would never be embedded again and dense search would miss it without a
    word. So, in order:

    1. the members;
    2. the store renamed aside UNDER THE VECTOR WRITE LOCK (the manifest's,
       with the writer registration, `embeddings._write_lock`): an embed
       commit in flight finishes first and none lands half in a directory
       being removed; removed after, outside the lock (a large store takes
       minutes to delete);
    3. AFTER the store is gone, every document not embedded and version 0
       (`embed_marks.unmark_manifest`, rowid windows) — the declined keep
       theirs. A run stopped before this finishes it: the marks are reset on
       every run, a store already gone or not.

    What the worker does next is the collection's embed setting, which this
    never changes: under `all` it embeds every document again, under `p2p`
    the parts rendezvous gives the node, under `lazy` what a search needs,
    under `off` nothing — the documents wait, counted as waiting, not done.
    The output says which (`embed`, `next`) and the command that keeps the
    collection without vectors. A document the worker embeds while this runs
    may be marked not embedded though it holds rows: embedded again, its
    rows reused — the safe direction."""
    from . import records as rec, shard as shard_mod
    shard_tree = shard_mod.shard_dir(base)
    members = [p for p in (sorted(shard_tree.iterdir()) if shard_tree.is_dir() else [])
               if p.name.startswith(VECTOR_MEMBER_PREFIXES)]
    from app.store import vector_place
    store = vector_place.table_dir(root, name)
    aside = sorted(base.glob(f"{ASIDE}*"))              # an earlier run's, stopped before its removal
    mode = _embed_mode(name)
    manifest = (rec._local_collection(root, name, codex) if codex is not None else None)
    marks = manifest is not None and Path(manifest.manifest_path).is_file()
    if dry_run:
        # a table in the build area goes with its folder there (app/store/vector_place.py)
        stores = [p for p in [store, *aside] if p.exists() or p.is_symlink()]
        behind = [vector_place.physical(p) for p in stores if p.is_symlink()]
        return {"collection": name, "dry_run": True,
                "would_remove": [str(p) for p in members + stores + behind],
                "would_reset": ("every document marked embedded here: embed_done 0, embed_version 0"
                                if marks else "nothing: no state database"),
                "embed": mode, "next": next_after_vectors(name, mode), "removed": []}
    removed: list[str] = []
    for p in members:
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()
        removed.append(str(p))
    con = None
    try:
        if marks:
            from app.store import db
            con = db.connect(manifest)
        if store.exists() or store.is_symlink():
            aside.append(_set_aside(store, manifest, con))
            removed.append(str(store))
        # a move of the table begun and not finished goes with it
        removed += vector_place.discard_move(root, name)
        for p in aside:
            # a link into the build area: its folder there first, then the link
            # (shutil.rmtree refuses a link, and ignoring that left the folder)
            vector_place.remove_table(p)
        reset = 0
        if con is not None:
            from app.store import embed_marks
            reset = embed_marks.unmark_manifest(con)
    finally:
        if con is not None:
            con.close()
    return {"collection": name, "kinds": list(kinds), "removed": removed, "documents_reset": reset,
            "embed": mode, "next": next_after_vectors(name, mode)}


def _set_aside(store: Path, collection, con) -> Path:
    """`store` renamed to `lance.forgotten-<ns>` beside it, under the vector
    write lock when there is a manifest to hold it on, and every cached
    connection and index state of it dropped. Returns the new path."""
    import time
    from contextlib import nullcontext
    target = store.with_name(f"{ASIDE}{time.time_ns()}")
    if collection is None:
        os.replace(store, target)
        return target
    from app.engines import embeddings
    from app.store import vector_index, vector_parts
    parts = vector_parts.views(collection) if vector_parts.is_split(collection) else []
    lock = (embeddings._write_lock(con, collection, parts=parts) if con is not None else nullcontext())
    with lock:
        os.replace(store, target)
    embeddings.forget(collection)
    for c in [collection, *parts]:
        vector_index.forget(c)
    return target


def _linked_by_others(root: Path, name: str, target: Path) -> list[str]:
    from .rename import _origin_shared
    return _origin_shared(Path(root), name, target)


def read_through(root: Path, name: str) -> dict[str, int]:
    """The OTHER held collections whose manifest still stores a path under
    `<root>/<name>/` — they read their corpus through this collection's own
    link, and its forget would cut them off and, nothing else linking the
    origin folder, remove the corpus itself (2026-11-15: a carry left
    Normattiva on parser 10 reading through its source's link, and NeuRIS5
    the same; app/hold/carry.py `share_origin`). Only collections of the same
    plugin can hold this one's records, so only their manifests are read,
    read-only, `LIMIT 1` per column and window (`stores_under`)."""
    from . import collection as col
    from .rename import PATH_COLUMNS
    root = Path(root)
    try:
        plugin = col.read(root, name, exact=True).parser.id
    except (CodexError, FileNotFoundError, OSError, AttributeError):
        # A FORGET CUT SHORT, run again (2026-12-16): its Codex went with its
        # SHARD folder, so its plugin is unknown — every manifest is read,
        # never none (the check returned {} here and the rerun skipped it)
        plugin = None
    prefix = str(root / name) + "/"
    out: dict[str, int] = {}
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        manifest = d / "state" / "manifest.sqlite"
        if d.name == name or not manifest.is_file():
            continue
        if plugin is not None:
            try:
                if col.read(root, d.name, exact=True).parser.id != plugin:
                    continue
            except (CodexError, FileNotFoundError, OSError, AttributeError):
                continue
        hits = sum(1 for t, c in PATH_COLUMNS if stores_under(manifest, t, c, prefix))
        if hits:
            out[d.name] = hits
    return out


#: Rows one query of `stores_under` reads: small enough that a hit stops the
#: others within a window, large enough that a query's cost is the scan
READ_THROUGH_WINDOW = 1_000_000
# Two scalar subqueries, each a SEARCH of the rowid b-tree's end: one
# `SELECT min(rowid), max(rowid)` loses SQLite's min/max shortcut and scans
# the whole table (0.27 s on 4 M rows, minutes on wikipedia.next's 53 M).
BOUNDS_SQL = "SELECT (SELECT min(rowid) FROM {table}), (SELECT max(rowid) FROM {table})"


def stores_under(manifest: Path, table: str, column: str, prefix: str, *,
                 threads: int | None = None, window: int | None = None) -> bool:
    """Whether any row of `table` stores in `column` a path that contains
    `prefix`: the same answer as one `instr(column, prefix) > 0 LIMIT 1`,
    read in rowid windows on the node profile's threads, each on its own
    read-only connection, the first hit ending the pass (München,
    2026-12-16: one thread over wikipedia.next's ~53 M rows took 6 min
    alone and 80+ min inside the worker, wikipedia's forget waiting on it).
    No index answers `instr` (nor `documents.path` at all), so every row is
    read; the windows only read them N at a time. The engineering rule's
    "multi-threading is a must": sqlite3 releases the GIL inside its step,
    and a window is one step. A table without rowid, one query, as before."""
    import sqlite3
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.engines import parallel
    con = sqlite3.connect(f"file:{manifest}?mode=ro", uri=True, timeout=60)
    try:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                           (table,)).fetchone():
            return False
        try:
            lo, hi = con.execute(BOUNDS_SQL.format(table=table)).fetchone()
        except sqlite3.OperationalError:     # WITHOUT ROWID: one query
            return con.execute(f"SELECT 1 FROM {table} WHERE instr({column}, ?) > 0 LIMIT 1",
                               (prefix,)).fetchone() is not None
    finally:
        con.close()
    if lo is None:
        return False
    step = max(1, int(window or READ_THROUGH_WINDOW))
    starts = list(range(int(lo), int(hi) + 1, step))
    found = threading.Event()
    local = threading.local()
    opened: list = []
    lock = threading.Lock()

    def one(start: int) -> bool:
        if found.is_set():
            return False
        c = getattr(local, "con", None)
        if c is None:
            c = local.con = sqlite3.connect(f"file:{manifest}?mode=ro", uri=True, timeout=60,
                                            check_same_thread=False)
            with lock:
                opened.append(c)
        hit = c.execute(f"SELECT 1 FROM {table} WHERE rowid BETWEEN ? AND ? AND instr({column}, ?) > 0 "
                        f"LIMIT 1", (start, start + step - 1, prefix)).fetchone() is not None
        if hit:
            found.set()
        return hit

    n = max(1, min(int(threads or parallel.processes()), len(starts)))
    try:
        with ThreadPoolExecutor(max_workers=n, thread_name_prefix="read-through") as pool:
            return any(list(pool.map(one, starts)))
    finally:
        for c in opened:
            c.close()


def corpus_size(path: Path, budget_s: float = CORPUS_SIZE_S) -> tuple[int, bool]:
    """The regular files' bytes under `path`, and whether the count is whole:
    a walk stopped at `budget_s` says "at least" (False)."""
    import time
    deadline = time.monotonic() + budget_s
    total = 0
    for base, _dirs, names in os.walk(path):
        for nm in names:
            try:
                st = os.lstat(os.path.join(base, nm))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
        if time.monotonic() > deadline:
            return total, False
    return total, True


def _parts_left(root: Path, *, excluding=()) -> dict[str, Any] | None:
    """THE STORED PARTS NO SHARD NAMES (B1, app/hold/part_store.py): a forget
    removes its own links only, so a part only it named stays in the node's
    store, said with its size and deleted only on the operator's yes
    (RULE 1). None when there is none."""
    from . import part_store
    try:
        left = part_store.unreferenced(root, excluding=excluding)
    except OSError:
        return None
    if not left:
        return None
    total = sum(f["bytes"] for f in left)
    from .recreate import human
    return {"parts": len(left), "bytes": total,
            "says": f"{len(left)} stored part(s), {human(total)}, are named by no SHARD any more; they are "
                    f"kept until the operator says yes to deleting them (part_store.delete_unreferenced)"}


def _said_size(n: int, whole: bool) -> str:
    from .recreate import human
    return human(n) + ("" if whole else " at least (counted for 20 s)")


def shared_folders(root: Path, name: str, *, with_corpus: bool = False) -> tuple[list[Path], list[Path]]:
    """`(removed, kept)`: the folders under the shared roots (one mount per
    kind, a folder per collection, 2026-10-12) that `<root>/<name>`'s links
    point at and a forget removes — its SHARD, origin and bundles folders —
    and the origin folders it keeps because another held collection links
    them (both Normattiva collections read /corpora/normattiva) — or, without
    `with_corpus`, because a corpus goes only with its own flag (the
    operator, 2026-12-02). A link to a
    folder not named after the collection (a custom origin, linked by hand)
    is not ours and is in neither list. One list for the forget and its dry
    run, so the two cannot disagree."""
    from . import shard as shard_mod
    base = Path(root) / name
    removed: list[Path] = []
    kept: list[Path] = []
    for link_name, env in ((shard_mod.SHARD_DIR if hasattr(shard_mod, "SHARD_DIR") else "shard",
                            "SHARDS_ROOT"), ("origin", "ORIGINS_ROOT"), ("state/bundles", "BUNDLES_ROOT")):
        link = base / link_name
        shared_root = os.getenv(env, "").strip()
        if not (shared_root and link.is_symlink()):
            continue
        target = Path(os.readlink(link))
        if target.name != name or os.path.normpath(target.parent) != os.path.normpath(shared_root):
            continue                         # a custom origin, linked by hand: not ours
        if link_name == "origin" and (not with_corpus or _linked_by_others(root, name, target)):
            kept.append(target)
            continue
        if target.is_dir():
            removed.append(target)
    # the vector table built in the build area (app/store/vector_place.py): its
    # folder there, and a begun move's, go with the collection
    from app.store import vector_place
    removed += [t for t in vector_place.held_in_area(root, name) if t not in removed]
    # and its searched table's folder in the Lance root (LOUISE_LANCE_ROOT)
    removed += [t for t in vector_place.held_in_hot_root(root, name) if t not in removed]
    # and, SHELVED, its whole folder on the archive root (LOUISE_ARCHIVE_ROOT,
    # app/hold/shelf.py): `<root>/<name>` is a link to it
    from app.hold import shelf
    removed += [t for t in shelf.held_in_archive(root, name) if t not in removed]
    return removed, kept


def _corpus_kept(root: Path, name: str, kept: list[Path]) -> list[dict[str, Any]]:
    """The kept origin folders that ONLY the flag kept (not another
    collection's link), each with its size and how to delete it."""
    out = []
    for t in kept:
        if _linked_by_others(root, name, t) or not Path(t).is_dir():
            continue
        size, whole = corpus_size(Path(t))
        out.append({"path": str(t), "bytes": size, "bytes_complete": whole,
                    "says": f"the corpus {t} ({_said_size(size, whole)}) is kept: a corpus is deleted only "
                            f"with {WITH_CORPUS}"})
    return out


#: a hand-over's half-way name, beside the link it replaces
def _half(link: Path) -> Path:
    return link.with_name(f".{link.name}.handover")


#: kept for a forget cut short by the version before the generic helper
HANDOVER = ".origin.handover"


def _finish_half(link: Path) -> bool:
    """A hand-over cut short between its two renames, finished: True when
    one was."""
    half = _half(link)
    if not (half.exists() and not half.is_symlink()):
        return False
    if link.is_symlink():
        link.unlink()
    os.rename(half, link)
    return True


def _relative_link(target: Path, link: Path) -> None:
    """`link` made a RELATIVE symbolic link to `target`, computed between
    their physical directories (it reaches the same directory wherever the
    root is mounted). Atomic: a hidden name, renamed into place."""
    link.parent.mkdir(parents=True, exist_ok=True)
    rel = os.path.relpath(Path(target).resolve(), link.parent.resolve())
    tmp = link.with_name(f".{link.name}.linking")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(rel, target_is_directory=Path(target).is_dir())
    os.replace(tmp, link)


def _hand_over(target: Path, links: list[Path]) -> None:
    """THE HAND-OVER (never a hard link: operator, 2026-11-27,
    app/format/file_copy.py): `target` — a file or a directory a collection being
    forgotten holds, which others read through symbolic links — MOVED to the
    first of `links` (a rename to a hidden name beside it, the link removed,
    the rename into its place: `_finish_half` completes one cut short), and
    the other links pointed at it there, relative. Nothing is copied or
    removed; the bytes keep one name."""
    first, rest = links[0], links[1:]
    os.rename(target, _half(first))
    if first.is_symlink():
        first.unlink()
    os.rename(_half(first), first)
    for o in rest:
        _relative_link(first, o)


def origin_heirs(root: Path, name: str) -> list[str]:
    """The held collections whose `origin` is a symbolic link to `name`'s
    own origin DIRECTORY (a re-creation or a sister reads it where it lies,
    `recreate.share_origin`), by name."""
    from . import deposit
    root = Path(root)
    own = root / name / "origin"
    if own.is_symlink() or not own.is_dir():
        return []
    target = own.resolve()
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.name == name or d.name.startswith(".") or not d.is_dir():
            continue
        link = d / "origin"
        try:
            held = deposit.held_file(root, d.name).is_file()
        except Exception:   # noqa: BLE001 — not a held collection's directory
            held = False
        if held and link.is_symlink() and link.resolve() == target:
            out.append(d.name)
    return out


#: the origin hand-over's journal, at the collections root: written before
#: its first rename, removed after its last relink
def _journal(root: Path, name: str) -> Path:
    return Path(root) / f".origin-handover.{name}.json"


def _resume_origin(root: Path, journal: Path) -> None:
    """A hand-over the journal names, completed from wherever it was cut:
    the directory into the first heir's place (`_finish_half`, or the whole
    move where nothing moved yet), then every other heir linked to it
    there — each step repeatable — then the journal removed."""
    import json
    j = json.loads(journal.read_text(encoding="utf-8"))
    own, heirs = Path(j["origin"]), [Path(h) for h in j["heirs"]]
    first = heirs[0]
    _finish_half(first)
    if first.is_symlink() and own.is_dir() and not own.is_symlink():
        _hand_over(own, heirs)
    if first.is_dir() and not first.is_symlink():
        for o in heirs[1:]:
            if not (o.is_symlink() and o.resolve() == first.resolve()):
                _relative_link(first, o)
        _move_caches(own, first)
    journal.unlink()


def _move_caches(own: Path, first: Path) -> None:
    """The derived caches keyed on the origin's resolved path (a plugin's
    pack, the files cache: app/store/derived.py) moved to its new place's key, as
    a rename moves them (`rename._cache_moves`): rebuilt never, carried.
    One at both keys is left; a cache is re-creatable, so none stops the
    hand-over."""
    from .rename import _cache_moves, _move
    for a, b in _cache_moves({"origin": [str(own), str(first)]}):
        if a.exists() and b.exists():
            continue
        try:
            _move(a, b)
        except CodexError:
            pass


def _device(path: Path) -> int:
    return os.stat(path).st_dev


def _take_heir_locks(root: Path, name: str) -> list:
    """The write lock of every collection `name`'s origin hand-over moves
    things under, taken now — or Held (exit 3), naming the holder: `louise
    node pause <heir>` first."""
    from . import lock as lock_mod
    locks: list = []
    try:
        for h in origin_heirs(root, name):
            try:
                locks.append(lock_mod.take(lock_mod.state_dir(root, h), h,
                                           f"forget {name}: its origin directory handed over to {h}"))
            except lock_mod.Held as e:
                # the running worker holds a collection it runs: the forget
                # asks for that collection's pause, never works around it
                # (finding 5 of the third read; CLAUDE.md RULE 1)
                err = CodexError(f"forget {name}: its origin directory goes to {h}, whose write lock is "
                                 f"held ({e}). `louise node pause {h}`, run this again, then "
                                 f"`louise node resume {h}`; nothing was removed")
                err.exit_code = 3                       # type: ignore[attr-defined]
                raise err from None
    except BaseException:
        for lk in locks:
            lk.release()
        raise
    return locks


def origin_moves_cross(root: Path, name: str) -> str | None:
    """Why `name`'s origin hand-over cannot be a rename — its directory and
    its first heir's on two filesystems — in words, or None. Asked before
    anything of the forget is done, in its dry run too."""
    heirs = origin_heirs(root, name)
    if not heirs:
        return None
    own, dst = Path(root) / name / "origin", Path(root) / heirs[0]
    if _device(own) != _device(dst):
        return (f"forget {name}: its origin directory {own} is read by {', '.join(heirs)}, and {heirs[0]}'s "
                f"directory {dst} is on another filesystem: the hand-over is a rename and cannot cross "
                f"one (nothing is copied). Nothing was removed; move {own} onto {dst}'s filesystem "
                f"first, or forget {', '.join(heirs)} first")
    return None


def hand_over_origin(root: Path, name: str, *, dry_run: bool = False) -> dict[str, Any] | None:
    """`name`'s origin directory, read by other held collections through
    their links, handed over (`_hand_over`) to the first of them by name —
    never deleted with `name`; the others' links point at it there.
    JOURNALED: the heirs are written down before the first rename, so a
    hand-over cut at any step is completed by the next forget (`_resume_origin`),
    every heir relinked. Journals left by any cut hand-over are completed
    first. None when nobody reads it."""
    import json
    root = Path(root)
    own = root / name / "origin"
    if not dry_run:
        for j in sorted(root.glob(".origin-handover.*.json")):
            _resume_origin(root, j)
        for d in sorted(root.iterdir()) if root.is_dir() else []:
            if d.is_dir() and not d.name.startswith("."):
                _finish_half(d / "origin")           # one cut before journals were written
    heirs = origin_heirs(root, name)
    if not heirs:
        return None
    out = {"origin": str(own), "to": heirs[0], "relinked": heirs[1:], "moved": not dry_run}
    if not dry_run:
        journal = _journal(root, name)
        tmp = journal.with_name(journal.name + ".tmp")
        tmp.write_text(json.dumps({"origin": str(own), "heirs": [str(root / h / "origin") for h in heirs]}),
                       encoding="utf-8")
        os.replace(tmp, journal)
        _resume_origin(root, journal)
    return out


def handed_inodes(root: Path, name: str) -> set[tuple[int, int]]:
    """The files `name`'s forget hands over rather than removes: its origin
    directory's (`forget_plan` counts none of them as freed)."""
    root = Path(root)
    out: set[tuple[int, int]] = set()
    if origin_heirs(root, name):
        for p in (root / name / "origin").rglob("*"):
            if p.is_file() and not p.is_symlink():
                st = os.stat(p)
                out.add((st.st_dev, st.st_ino))
    return out


def ack_heirs(root: Path, name: str, *, dry_run: bool = False) -> list[str]:
    """The held collections that pin the terms `name`'s acknowledgement
    records and hold no record of their own — each given a copy of it
    (`recreate.carry_ack`: the same bytes, the operator's acknowledgement of
    that terms text on this peer), unless `dry_run`. Their names."""
    import json

    from . import collection as col, recreate
    src = Path(root) / name / "state" / "ack.json"
    if not src.is_file():
        return []
    try:
        terms = json.loads(src.read_text(encoding="utf-8")).get("terms_sha256")
    except (OSError, ValueError):
        return []
    out = []
    for d in sorted(p for p in Path(root).iterdir() if p.is_dir() and p.name != name):
        if (d / "state" / "ack.json").is_file():
            continue
        try:
            codex = col.read(root, d.name, exact=True)
        except (CodexError, FileNotFoundError, OSError):
            continue
        if terms and getattr(getattr(codex, "license", None), "terms_sha256", None) == terms:
            if not dry_run:
                recreate.carry_ack(root, name, d.name, codex)
            out.append(d.name)
    return out


def unheld_name(root: Path, ref: str, refusal: Exception) -> str:
    """The local name a forget acts on when `ref` resolves by none of 07
    §7.7's exact forms (`collection.resolve(exact=True)` refused it with
    `refusal`): `ref` itself when something is left under it — the
    directory, a shelved link, its collection file: a forget cut short,
    finished on exactly `<root>/<ref>` — and `ref` itself when nothing is
    and no other collection answers to it (`_forget` says "gone").
    Otherwise the refusal stands: the INCIDENT of 2026-12-16, `forget
    wikipedia --here` after a cut forget had left wikipedia's Codex
    unreadable, resolved by the name a page shows and removed
    wikipedia.next. `ref` must be one plain path component."""
    from . import collection as col, deposit
    if not ref or ref in (".", "..") or ref.startswith(".") or os.sep in ref or (os.altsep and os.altsep in ref):
        raise CodexError(f"forget {ref!r}: not a local name (one plain folder name under {root})")
    base = Path(root) / ref
    if base.exists() or base.is_symlink() or deposit.held_file(root, ref).exists():
        return ref
    held = col._held(root) if Path(root).is_dir() else []
    try:
        other = col.resolve_in(root, held, ref)[0] if held else None
    except Exception:   # noqa: BLE001 — nothing answers to it
        other = None
    if other is not None:
        raise refusal
    return ref


def forget(root: Path, name: str, *, kinds=None, dry_run: bool = False,
           retire: Callable[[str], None] | None = None, with_corpus: bool = False) -> dict[str, Any]:
    """`_forget`, as a plan of THE ONE STEP (app/hold/step.py): refused where
    it would strand another collection, held to what every remake is held to
    at its end, and — whole — holding the write lock of every collection its
    origin hand-over moves things under (finding H of the second read):
    taken before anything is removed — one held refuses (exit 3), nothing
    done — and let go when it ends.

    ONE ACT, for now: `_forget` keeps its own refusals and its own order
    inside it (a forget cut short is finished by running it again: each of
    its steps finds itself done), so it has no journal to open."""
    from . import change, step
    root = Path(root)
    whole = not kinds

    def act(_done: dict[str, Any]) -> dict[str, Any]:
        return _forget(root, name, kinds=kinds, dry_run=False, retire=retire, with_corpus=with_corpus)

    # THE END OF A REMAKE (app/hold/change.py): whoever read something of this
    # one still reads it — handed over, or said — and what is kept of a forget
    # by kind still holds what its marks say; what named it from outside its
    # folder is gone with it, or aside (app/collection_refs.toml: the rows
    # that say `drop`, `aside`, `hand`)
    plan = step.Plan(
        verb="forget", said=f"forget {name}", root=root, start=(name,), end=() if whole else (name,),
        gone=(name,) if whole else (), word="forget", acts=(step.Act("forget", act),),
        # a forget is the way out of a change of this collection alone — never
        # of one that names another (`change.stranded`); by kind, the
        # collection stays and every change left half done refuses
        half_done=(lambda n: change.stranded(root, n)) if whole else None)
    step.refuse(plan)
    if dry_run:
        return _forget(root, name, kinds=kinds, dry_run=True, retire=retire, with_corpus=with_corpus)
    locks = _take_heir_locks(root, name) if whole else []
    try:
        return step.run(plan, asked=True)["forget"]
    finally:
        for lk in locks:
            lk.release()


#: the suffix a forgotten collection's run record is set aside under
RUN_ASIDE = ".forgotten-"


def _run_record(name: str) -> Path | None:
    """The run record of `hold collection new` a forget of `name` ends
    (app/hold/workflow.py `progress_path`), or None.

    An INTERIM (`<p>.next`, case F) was made by the run kept under its
    predecessor's name: forgotten, its calibrate/make/carry name a
    collection that no longer exists, and `new` run again with the same
    inputs resumed them (München, 2026-12-16: met.next forgotten, met.json
    kept, set aside by hand). Any other name's own record goes with it,
    except a case F run's: forgetting the PREDECESSOR is the operator's
    step its swap waits for (`_recreate_swap`), and the run must resume."""
    from . import recreate, workflow
    pred = name[:-len(recreate.INTERIM)] if name.endswith(recreate.INTERIM) else None
    try:
        path = workflow.progress_path(pred or name)
    except Exception:   # noqa: BLE001 — no node root, no record
        return None
    if not path.is_file():
        return None
    if pred is None:
        try:
            held = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            held = None
        if isinstance(held, dict) and held.get("case") == "F":
            return None
    return path


def run_named(root: Path, name: str) -> list[str]:
    """The run record a forget of `name` sets aside (`_run_record`), while it
    is still there: the creation run's reader for app/collection_refs.toml."""
    path = _run_record(name)
    return [str(path)] if path is not None else []


def set_aside_run(name: str) -> Path | None:
    """Rename `_run_record(name)` to `<file>.forgotten-<UTC stamp>` beside
    it: kept, never deleted (a deletion is the operator's), and no longer
    read by `new` (`workflow.Run` reads `<name>.json` alone). Returns where
    it went. Never raises: the removal is done."""
    path = _run_record(name)
    if path is None:
        return None
    to = path.with_name(path.name + RUN_ASIDE + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    try:
        os.replace(path, to)
    except OSError:
        return None
    return to


def _release_name(name: str) -> list[str]:
    """The node's rows kept by `name` that `forget` ends: its pause, its
    freeze, its name in the last question's collections and the publisher's record of its last pass (`publish:<name>`: a
    collection made later under the name was never published, and `node
    show` lists no pass of one that is gone). Never raises: a node whose
    state does not open has none to end."""
    from app.store import node_state
    done = []
    try:
        if name in node_state.paused_collections():
            node_state.set_paused(name, False, by=f"forget {name}")
            done.append("pause")
        if name in node_state.frozen_collections():
            node_state.set_frozen(name, False, by=f"forget {name}")
            done.append("freeze")
        if node_state.drop_publisher_record(name):
            done.append("publisher")
        if node_state.drop_from_last_question_scope(name):
            done.append("last question")
    except Exception:   # noqa: BLE001 — the removal is done; nothing kept to end
        pass
    return done


def _end_by_name(root: Path, name: str) -> list[str]:
    """What the node keeps BY THE NAME goes with the collection: the shelf's
    record of a begun move and its journal, what the worker's mover keeps
    (owed its way back online, its last word — app/hold/shelf_mover.py `forget`:
    left behind, a collection made later under the name read "coming back
    online", not searched and nothing processed for it, until the mover's
    next beat), and the node's rows (`_release_name`; 2026-11-28: the old
    EUR-Lex5's pause of 11-21 held the new EUR-Lex5 made under its name). A
    rename carries them (app/hold/rename.py); a forget ends them. Idempotent;
    what was ended, in words."""
    from app.hold import shelf, shelf_mover
    for f in (shelf._record(root, name), shelf._journal(root, name)):
        f.unlink(missing_ok=True)
    said = shelf_mover.forget(root, name)
    return _release_name(name) + (["shelf"] if said else [])


def _forget(root: Path, name: str, *, kinds=None, dry_run: bool = False,
            retire: Callable[[str], None] | None = None, with_corpus: bool = False) -> dict[str, Any]:
    """Remove the copy at `<root>/<name>` and its held file — or, with
    `kinds`, only those members — and say what went. `retire` is the
    worker's hook that stops the collection's threads before anything under
    its directory is removed; None outside the worker."""
    from . import collection as col, deposit, shard as shard_mod
    root = Path(root)
    base = root / name
    held = deposit.held_file(root, name)
    kinds = tuple(kinds or ())
    unknown = sorted(set(kinds) - set(KINDS))
    if unknown:
        raise CodexError(f"--kinds {','.join(unknown)}: forget removes the copy whole, or "
                         f"its vectors (`--kinds vectors`); no other member is taken "
                         f"apart yet (07 §7.3)")
    if not base.exists() and not held.exists():
        if kinds or dry_run:
            return {"collection": name, "gone": True, "removed": []}
        aside = set_aside_run(name)
        # a forget cut short once the folder went finds nothing to remove on
        # its rerun, and what the node keeps by the name still to end
        released = _end_by_name(root, name)
        return {"collection": name, "gone": True, "removed": [],
                **({"run_set_aside": str(aside)} if aside else {}),
                **({"released": released} if released else {})}
    try:
        codex = col.read(root, name, exact=True)
    except (CodexError, FileNotFoundError, OSError):
        codex = None                        # half gone already: finish the job
    if kinds:
        return _forget_vectors(root, name, codex, base, kinds=kinds, dry_run=dry_run)
    # a deposit's documents go with it, no trace (02 §2.9): never kept as a corpus
    with_corpus = with_corpus or (codex is not None and deposit.is_deposit(codex))
    # A CORPUS INSIDE THE COLLECTION, nobody else reading it: a directory that
    # cannot be kept once its collection goes, so without the flag the forget
    # is refused, before a byte moves (the dry run says the same)
    own = base / "origin"
    if (not with_corpus and own.is_dir() and not own.is_symlink() and any(own.iterdir())
            and not origin_heirs(root, name)):
        size, whole = corpus_size(own)
        raise CorpusInside(
            f"forget {name}: its corpus is the directory {own}, inside the collection "
            f"({_said_size(size, whole)}). A corpus is deleted only with {WITH_CORPUS} (the operator, "
            f"2026-12-02), and one inside the collection cannot be kept once it goes. Nothing was removed. "
            f"Move it under the origins root and link it there, or forget with {WITH_CORPUS} to delete it too")
    crossing = origin_moves_cross(root, name)          # before step 1, the dry run too
    if crossing:
        raise CodexError(crossing)
    # A FETCH STILL RUNNING for it in another process (München, 2026-12-02:
    # met's fetch went on after its forget, made <root>/met/origin again and
    # wrote 1,013 objects there; the re-creation's swap then found "met"
    # taken): refused before a byte moves, the dry run too. The worker's own
    # fetch is stopped by `retire` below, as before
    from app.acquire import claim as claim_mod
    fetching = claim_mod.held_elsewhere(base / "state" / "manifest.sqlite")
    if fetching:
        raise CodexError(
            f"forget {name}: a fetch for it is running ({fetching}): forgetting it now would leave that fetch "
            f"writing a corpus nobody holds. Nothing was removed. Stop the fetch first (`louise node pause "
            f"{name}`, or end its pass), then forget")
    plan = [p for p in (held, base) if p.exists()]
    readers = read_through(root, name)
    if readers:
        raise CodexError(
            f"forget {name}: " + ", ".join(sorted(readers)) + f" still read their corpus through "
            f"{root / name}/ (their manifests store paths under it); forgetting it would cut them "
            f"off, and remove the corpus with it. Nothing was removed. First, for each: "
            + "; ".join(f"`louise dev carry {name} {r} --share-origin --yes`" for r in sorted(readers)))
    from app.hold import chunk_text, text_index
    # A SISTER READING HER CHUNK TEXTS FROM ITS TABLE (B2, app/hold/chunk_text.py):
    # refused until each has her texts back — never a NULL text left without
    # the table it is read from
    why = chunk_text.depends(root, name, "forget")
    if why:
        raise CodexError(why)
    # A SISTER READING ITS TEXT INDEX (app/hold/text_index.py, the static share):
    # one whose placement holds gets the folder by rename at step 2c; more
    # than one, or one withheld, and nothing is removed
    text_index.invalidate()
    sisters = text_index.readers(root, name)
    # a forget cut short, re-run after a boot: this one no longer held, her
    # placement withheld for that reason alone — the hand-over completes
    if len(sisters) > 1 or any(text_index.withheld_at(root, r) and not (
            not held.exists() and text_index.not_held(text_index.withheld_at(root, r), name)) for r in sisters):
        raise CodexError(f"forget {name}: {', '.join(sisters)} read its text index ({name}/index), and "
                         f"only one sister whose index identity still matches can be handed it. Nothing "
                         f"was removed. First, for each: " + "; ".join(
                             f"`louise hold collection unshare {r}`" for r in sisters))
    # THE ACKNOWLEDGEMENT OUTLIVES THE FORGET (2026-11-19, München): a held
    # collection pinning the same terms text with no record of its own was
    # acknowledged through this one's (04 §4.4, licensing.state_for's peer
    # rule) — EUR-Lex5 through EUR-Lex4's, which the operator was forgetting.
    # Each such collection is given the record first, as a re-creation
    # carries it (`recreate.carry_ack`), so nothing is left unacknowledged
    # by a forget (invariant 9)
    handed = ack_heirs(root, name, dry_run=dry_run)
    # an origin DIRECTORY another held collection reads through its link
    # goes to it, never with this one (`hand_over_origin`, after its threads
    # stopped; a forget cut short finishes it when run again)
    origin_to = hand_over_origin(root, name, dry_run=True) if dry_run else None
    if dry_run:
        out: dict[str, Any] = {"collection": name, "dry_run": True,
                               "would_remove": [str(p) for p in plan], "removed": [],
                               **({"ack_carried_to": handed} if handed else {}),
                               **({"origin_handed_to": origin_to} if origin_to else {})}
        # its text index, to the one sister that reads it (step 2c)
        shared = text_index.hand_over(root, name, dry_run=True)
        if shared is not None:
            out["text_index"] = shared
        run = _run_record(name)
        if run is not None:
            out["run_set_aside"] = str(run)
        if not kinds:
            # the folders under the shared roots too (step 4 below): a dry run
            # naming the directory alone under-said what goes, the SHARD,
            # origin and bundles folders its links point at (2026-11-07,
            # found sizing normattiva's forget for its re-creation)
            gone, kept = shared_folders(root, name, with_corpus=with_corpus)
            out["would_remove"] += [str(p) for p in gone]
            out["kept"] = [str(p) for p in kept]
            corpus = _corpus_kept(root, name, kept)
            if corpus:
                out["corpus_kept"] = corpus
            left = _parts_left(root, excluding=[col.shard_dir_of(root, name)])
            if left:
                out["parts_unreferenced"] = left
        return out
    removed: list[str] = []
    # 1. the held file: not held from here on, and no round starts a thread
    #    for it (07 §7.8)
    if held.exists():
        held.unlink()
        removed.append(str(held))
    # 2. its threads, when this runs in the worker
    if retire is not None:
        retire(name)
    # 2b. its origin directory, to the collection that reads it through a
    #     link (`_hand_over`): never removed with it
    origin_to = hand_over_origin(root, name)
    # 2c. its text index, to the one sister that reads it: renamed into hers,
    #     who writes it from now on (app/hold/text_index.py `hand_over`)
    if text_index.readers(root, name):
        # the rename follows: this process's writers on the folder let go
        # first (the worker's, for a routed forget; the tantivy lock with them)
        from app.store import fts
        fts.release_under(Path(root) / name / "index")
    shared = text_index.hand_over(root, name)
    # 3. a never-share collection: every deposit erased, no trace (02 §2.9)
    erased = 0
    if codex is not None and deposit.is_deposit(codex) and base.exists():
        erased = deposit.erase_all(root, name, codex)
    # 4. its folders under the shared roots (one mount per kind, a folder per
    #    collection, 2026-10-12): the directory's links name them and rmtree
    #    removes only the links, so the SHARD folder was left behind under
    #    the name — and a collection renamed to that name found it taken
    #    (2026-10-13). The SHARD folder is this collection's copy and goes;
    #    an origin folder goes too unless another held collection links it
    #    (both Normattiva collections read /corpora/normattiva)
    gone, kept = shared_folders(root, name, with_corpus=with_corpus)
    corpus = _corpus_kept(root, name, kept)
    for target in gone:
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        removed.append(str(target))
    # 5. the directory, whole — a shelved one is a link (its folder on the
    #    archive root went with step 4): the link itself, and a begun
    #    shelving's link or copy beside it
    from app.hold import shelf
    side = base.with_name(name + shelf.SIDE)
    if side.is_symlink():
        side.unlink()
    elif side.is_dir():
        shutil.rmtree(side)
    if base.is_symlink():
        base.unlink()
        removed.append(str(base))
    elif base.exists():
        shutil.rmtree(base)
        removed.append(str(base))
    text_index.invalidate()
    # 6. what the node keeps BY THE NAME — a begun move's record, the mover's
    #    word, a per-collection pause, a freeze — goes with the collection
    released = _end_by_name(root, name)
    # 7. the run of `new` that made it (state/new/<name>.json, the
    #    predecessor's for an interim): its kept steps name what was just
    #    removed, and a re-run of the same inputs would resume them
    aside = set_aside_run(name)
    out = {"collection": name, "erased_deposits": erased, "removed": removed}
    left = _parts_left(root)
    if left:
        out["parts_unreferenced"] = left
    if aside:
        out["run_set_aside"] = str(aside)
    if corpus:
        out["corpus_kept"] = corpus
    if released:
        out["released"] = released
    if handed:
        out["ack_carried_to"] = handed
    if origin_to:
        out["origin_handed_to"] = origin_to
    if shared is not None:
        out["text_index"] = shared
    return out
