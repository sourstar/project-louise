"""THE DISCOVERY SCAN, ONCE PER ORIGIN FOLDER (W1 of
docs/notes/sisters-share-the-work.md; operator, 2026-12-20: "le sorelle
condividono tutto il materiale che possono condividere, e se ci sono lavori in
corso da fare, questo viene fatto una sola volta"; 02 §2.7).

WHO SHARES: the collections held here that read ONE PHYSICAL ORIGIN FOLDER
with one plugin at one parser (`key`): sisters linked by
`recreate.share_origin`, or reading the folder `collections._one_acquirer`
leaves to one acquirer. Keyed on the folder's resolved path, never on a name
(CLAUDE.md). A parse group (app/hold/parse_share.py) over two DIFFERENT
folders shares nothing here: a hash is the hash of one file's bytes.

THREE PARTS.

1. ONE SCAN OF A FOLDER AT A TIME (`turn`), across processes: a flock on
   the folder's lock file. A scan waits while a sister's scan of the same
   folder runs, then runs and takes what that scan hashed. Two scans at once
   would each hash the same moved units on the one parse pool: the work
   twice, and neither finishing sooner. Whoever scans first hashes; nobody
   is the fixed writer, so a paused sister never holds another's scan back.
   Only the scan thread and an operator pass wait (bounded, `stop` heard
   every TURN_POLL_S); the main loop and a request never do: they defer,
   as from a locked manifest, and the scan is owed.

2. THE HASH TAKEN (`taken`). A ref whose stamp moved needs its unit's hash
   (`discovery._hashes`). Her sister's row for the same uid gives it when, and
   only when, discovery's OWN gate would trust that row's stored hash for
   this ref: the row names the same unit in the same physical folder, and
   `discovery._looks` is false for it (the same stamp, which the row holds
   only once SETTLED — `scan.recorded`, git's racily-clean rule —, the same
   unit by the origin's order, no word from the cursor that the bytes moved).
   That is the rule by which a scan keeps its own row's hash for an unchanged
   unit, applied to the sister's row, never a weaker one: a racy unit (its
   stamp NULL in her row) is hashed again; a unit rewritten at the same size
   in the same second is racy for both; a ref with no stamp is hashed. The
   row must hold a hash, no error and no degraded scope. A sister's manifest
   that cannot be read gives nothing: the unit is hashed here.

3. THE HELD UNIT'S HASH (`held_hash`): the old run's unit a row still names,
   hashed where the row never recorded one (`discovery._held_hash`,
   ORIGIN_MOVES_ALONE). No row records it, so a DERIVED ledger does
   (invariant 6), keyed on the unit's files' stat, taken under the same rule.

NOT SHARED: THE WALK. Each sister walks with her own scan cursor (beside her
manifest): her refs carry the cursor's word (`DocRef.look`), her deletions
and container reports, which are the plugin's protocol with her manifest.
Making her refs from a sister's rows would be a second discovery. The bytes
a scan READS are in the hashing — a dated dump's next run is all hashing
(`discovery._hashes`) — and the walk of an unchanged corpus is a stat scan
the cursor mostly skips.

STANDARD, named: git's index (Documentation/technical/racy-git.txt) — the
stat as a cache that says when to hash, the racy rule — read across two
indexes of one work tree, as `git worktree`s share one object store. The
turn is flock(2), POSIX advisory locking, through `derived.writing`, the
one-writer lock every long pass here takes (W7's figures lock is the same).
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from ..rage import rows as _rows
from ..store import db
from ..rage import scan

#: how often a scan waiting for its turn hears `stop`
TURN_POLL_S = 1.0
#: the longest a scan waits for a sister's scan of its folder (a scan of a
#: whole wikipedia run is hours; past this it runs beside it, and takes what
#: is there)
TURN_WAIT_S = 6 * 3600.0
#: how long the held collections stay cached (their files change rarely)
SISTERS_TTL_S = 10.0
#: the columns of a sister's row the rule reads
COLS = ("path", "mtime", "size", "txt_hash", "error", "in_scope")


@dataclasses.dataclass(frozen=True)
class Sister:
    name: str
    manifest: Path


@dataclasses.dataclass(frozen=True)
class Share:
    #: the other collections over the same folder, by name
    sisters: tuple[Sister, ...] = ()
    #: every member's root, as its locators start (all resolve to one folder)
    roots: tuple[str, ...] = ()


ALONE = Share()


def key(collection) -> tuple | None:
    """What makes two scans the same work: the origin folder's RESOLVED path,
    the plugin, the parser its Codex pins, and the source (an origin or a
    SHARD). None when there is no folder."""
    root = getattr(collection, "corpus_dir", None)
    if root is None:
        return None
    try:
        resolved = Path(root).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    parser = getattr(getattr(getattr(collection, "codex", None), "parser", None), "version", None)
    return (str(resolved), getattr(collection, "plugin", None), parser,
            getattr(collection, "source", "origin"))


def _held() -> list:
    from . import collections
    return list(collections.load_all(skip_unreadable=True)[0])


_cache: dict[str, tuple[float, Share]] = {}
_cache_lock = threading.Lock()


def invalidate() -> None:
    with _cache_lock:
        _cache.clear()


def _compute(collection) -> Share:
    mine = key(collection)
    if mine is None:
        return ALONE
    me = str(getattr(collection, "manifest_path", "") or "")
    sisters, roots = [], [str(collection.corpus_dir), mine[0]]
    for c in _held():
        manifest = str(getattr(c, "manifest_path", "") or "")
        if not manifest or manifest == me or key(c) != mine or not Path(manifest).is_file():
            continue
        sisters.append(Sister(c.name, Path(manifest)))
        roots.append(str(c.corpus_dir))
    if not sisters:
        return ALONE
    return Share(tuple(sorted(sisters, key=lambda s: s.name)),
                 tuple(dict.fromkeys(r.rstrip(os.sep) for r in roots if r)))


def share(collection) -> Share:
    """`collection`'s sisters over its origin folder, cached SISTERS_TTL_S
    by her manifest (a path, never a name). A doubt is ALONE: she hashes."""
    k = str(getattr(collection, "manifest_path", "") or "")
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(k)
        if hit is not None and now - hit[0] < SISTERS_TTL_S:
            return hit[1]
    try:
        s = _compute(collection)
    except Exception:   # noqa: BLE001 — a doubt hashes on her own
        s = ALONE
    with _cache_lock:
        _cache[k] = (now, s)
    return s


def _rel(path: Any, roots: tuple[str, ...]) -> str | None:
    """`path` under one of the folder's roots, as the part after it; None
    for a locator that is not a path under the folder."""
    if not path:
        return None
    path = str(path)
    for r in roots:
        if path.startswith(r + os.sep):
            return path[len(r):]
    return None


def taken(collection, need: list, now: int, *,
          looks: Callable[[Any, Any], bool]) -> dict[str, str]:
    """`uid -> hash` for the refs of `need` (`(uid, ref, row)`, discovery's)
    whose hash a sister's row gives under discovery's own gate (`looks`,
    `discovery._looks` with the plugin's order): her row for the uid names
    the same unit of the same physical folder, holds a hash, no error, and
    `looks(ref at her locator, her row)` is false. Reads her manifest
    read-only, by primary key, only for the refs that need a hash — a cost
    per moved ref, never per corpus."""
    if not need:
        return {}
    s = share(collection)
    if not s.sisters:
        return {}
    wanted: dict[str, tuple[str, Any]] = {}
    for uid, ref, _row in need:
        if ref.look or ref.mtime is None or ref.size is None or not scan.settled(ref.mtime, now):
            continue            # nothing a stored hash can be trusted for: hashed here
        rel = _rel(ref.locator, s.roots)
        if rel is not None:
            wanted[uid] = (rel, ref)
    out: dict[str, str] = {}
    for sister in s.sisters:
        todo = [u for u in wanted if u not in out]
        if not todo:
            break
        try:
            con = sqlite3.connect(f"file:{sister.manifest}?mode=ro", uri=True, timeout=5)
            try:
                con.row_factory = sqlite3.Row
                rows = _rows.by_key(con, "documents", "uid", COLS, todo)
            finally:
                con.close()
        except sqlite3.Error:
            continue            # unreadable now: these are hashed here (deferral, not failure)
        for uid in todo:
            row = rows.get(uid)
            if row is None or not row["txt_hash"] or row["error"] is not None:
                continue
            if db.is_degraded(row):
                continue
            rel, ref = wanted[uid]
            if _rel(row["path"], s.roots) != rel:
                continue        # another unit, or a path outside the folder
            if looks(dataclasses.replace(ref, locator=row["path"]), row):
                continue        # her own gate would look: her hash proves nothing for this ref
            out[uid] = row["txt_hash"]
    return out


# ---- the held unit's hash, in a derived ledger ----------------------------

#: the derived kind (app/store/derived.py): `<cache>/scan-held/<tag of the
#: folder>/<plugin>-<parser>-<source>.sqlite`, beside the origin under
#: `.pack/` when no cache is named. Re-creatable: lost, it is hashed again
LEDGER_KIND = "scan-held"


def held_context(collection) -> dict | None:
    """What a held-hash task carries to its process (`discovery._hashes`):
    the ledger file, the folder's roots, the resolved folder. None alone:
    a collection with no sister over her folder keeps no ledger."""
    s = share(collection)
    k = key(collection)
    if not s.sisters or k is None:
        return None
    from ..store import derived
    folder, plugin, parser, source = k
    place = derived.place(LEDGER_KIND, Path(folder)) or Path(folder) / derived.BESIDE / LEDGER_KIND
    return {"ledger": str(place / f"{plugin}-{parser}-{source}.sqlite"), "roots": list(s.roots),
            "folder": folder}


def _unit(locator: str, roots: list[str], folder: str) -> str:
    """The unit's locator with every root of the folder written as the
    resolved folder: one key for every sister, whichever root she names."""
    for r in sorted(roots, key=len, reverse=True):
        if r != folder:
            locator = locator.replace(r + os.sep, folder + os.sep)
    return locator


def _stat(files: list[str]) -> list[list]:
    """`(resolved path, size, mtime_ns)` of each file, in order."""
    out = []
    for f in files:
        p = Path(f).resolve(strict=True)
        st = p.stat()
        out.append([str(p), st.st_size, st.st_mtime_ns])
    return out


_ledgers = threading.local()


def _ledger(path: str) -> sqlite3.Connection:
    """The ledger, one connection per process and thread (a pool child forks:
    a parent's connection is never used across it)."""
    got = getattr(_ledgers, "by", None)
    if got is None:
        got = _ledgers.by = {}
    k = (os.getpid(), path)
    con = got.get(k)
    if con is None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=5)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=OFF")          # derived: lost, it is hashed again
        con.execute("CREATE TABLE IF NOT EXISTS held(unit TEXT PRIMARY KEY, stat TEXT NOT NULL, "
                    "settled INTEGER NOT NULL, hash TEXT NOT NULL, at INTEGER NOT NULL)")
        con.commit()
        got[k] = con
    return con


def held_hash(plugin, unit_ref, ctx: dict | None, fetch: Callable[[], str]) -> str:
    """THE HELD UNIT'S HASH, ONCE (`discovery._held_hash`): the old run's
    unit a row still names, hashed where the row never recorded one. No row
    records it, so a DERIVED ledger does (invariant 6): `(the unit, the
    resolved path, size and mtime_ns of every file it is read from, whether
    that stamp was SETTLED when hashed) -> hash`. A sister takes it only
    under the rule discovery applies to its own rows (git's racily-clean
    rule, `scan.settled`): recorded settled, and every file's stat identical
    now; else she hashes (`fetch`) and records. The stat is taken before the
    read and again after it; a file that moved between them is recorded
    unsettled. A plugin that cannot name a unit's files (`unit_files`), a
    missing or unreadable ledger: hashed, never an error."""
    files_of = getattr(plugin, "unit_files", None)
    files = files_of(unit_ref.locator) if ctx and files_of is not None else None
    if not files:
        return fetch()
    try:
        before = _stat(files)
    except (OSError, RuntimeError):
        return fetch()                                  # gone: the fetch says so, as before
    stat = json.dumps(before)
    unit = _unit(str(unit_ref.locator), ctx["roots"], ctx["folder"])
    now = int(time.time())
    settled = scan.settled(max(m for _p, _s, m in before) // 1_000_000_000, now)
    if settled:
        try:
            hit = _ledger(ctx["ledger"]).execute(
                "SELECT stat, settled, hash FROM held WHERE unit=?", (unit,)).fetchone()
        except (sqlite3.Error, OSError):
            hit = None
        if hit is not None and hit[1] and hit[0] == stat:
            return hit[2]
    h = fetch()
    try:
        after = _stat(files)
    except (OSError, RuntimeError):
        return h
    try:
        con = _ledger(ctx["ledger"])
        con.execute("INSERT INTO held(unit,stat,settled,hash,at) VALUES(?,?,?,?,?) ON CONFLICT(unit) DO "
                    "UPDATE SET stat=excluded.stat,settled=excluded.settled,hash=excluded.hash,at=excluded.at",
                    (unit, stat, int(settled and after == before), h, now))
        con.commit()
    except (sqlite3.Error, OSError):
        pass                                            # not recorded: a sister hashes it herself
    return h


# ---- one scan of a folder at a time -------------------------------------

#: beside the collections, one lock file per folder, named for its physical
#: identity (W7's `read_run.figures_lock` keeps its own there)
LOCKS_DIR = ".locks"

_local = threading.local()


@contextlib.contextmanager
def waiting() -> Iterator[None]:
    """This thread may wait for its folder's turn: the scan thread
    (app/node/worker_scan.py), never a round of the main loop or a request."""
    before = getattr(_local, "wait", False)
    _local.wait = True
    try:
        yield
    finally:
        _local.wait = before


def may_wait() -> bool:
    return bool(getattr(_local, "wait", False))


def lock_file(collection) -> Path | None:
    """The folder's turn: `<LOUISE_ROOT>/collections/.locks/scan-<tag>-….lock`,
    keyed on the resolved folder (`derived.key`) and the rest of `key`."""
    k = key(collection)
    home = _collections_dir(collection)
    if k is None or home is None:
        return None
    from ..store import derived
    folder, plugin, parser, source = k
    return (home / LOCKS_DIR
            / f"scan-{derived.key(Path(folder))}-{plugin}-{parser}-{source}.lock")


def _collections_dir(collection) -> Path | None:
    """`<LOUISE_ROOT>/collections`, read off where the collection was loaded
    (its manifest is `<root>/collections/<name>/state/manifest.sqlite`): a
    function below the node layer takes the root, it never reads the
    environment's (architecture-layout.md §5.4). None for a collection not
    held in a node's folder — it has no sister to share a turn with."""
    m = getattr(collection, "manifest_path", None)
    if m is None:
        return None
    m = Path(m)
    if m.name != "manifest.sqlite" or m.parent.name != "state" or len(m.parents) < 3:
        return None
    return m.parents[2]


@dataclasses.dataclass(frozen=True)
class Turn:
    #: this scan may run now
    ours: bool
    #: who holds the folder's scan, where it is not ours (or ran beside it)
    holder: str | None = None
    #: `stop` came while it waited
    stopped: bool = False


@contextlib.contextmanager
def turn(collection, stop=None, say: Callable[[str], None] | None = None, *,
         wait: bool = True) -> Iterator[Turn]:
    """The folder's turn, ACROSS PROCESSES AND THREADS: an exclusive flock
    (POSIX advisory locking, flock(2)) on the folder's lock file, through
    `derived.writing` — the one-writer lock of every long pass here, dropped
    by the kernel with its holder. Taken without blocking and asked again
    every TURN_POLL_S, so `stop` is heard (`wait`); bounded by TURN_WAIT_S,
    past which the scan runs beside the holder. Without `wait` (the main
    loop, a request) a held turn is answered at once, `ours` False: the
    caller defers, as from a locked manifest. A lock file that cannot be made
    gives the turn: the scan runs, and takes what rows give."""
    from ..store import derived
    try:
        lock = lock_file(collection)
    except Exception:   # noqa: BLE001 — no turn to take: the scan runs
        lock = None
    if lock is None:
        yield Turn(True)
        return
    name = getattr(collection, "name", "?")
    t0 = time.monotonic()
    said = False
    while True:
        cm = derived.writing(lock, f"{name}'s corpus scan")
        try:
            cm.__enter__()
        except derived.Busy as e:
            holder = str(e.holder.get("what") or "a sister's corpus scan")
            if not wait:
                yield Turn(False, holder)
                return
            if stop is not None and stop.is_set():
                yield Turn(False, holder, stopped=True)
                return
            if time.monotonic() - t0 > TURN_WAIT_S:
                _say(say, f"waited {TURN_WAIT_S / 3600:.0f} h for {holder} of the same origin folder; "
                          f"scanning beside it, taking the hashes it has written (app/engines/scan_share.py)")
                yield Turn(True, holder)
                return
            if not said:
                _say(say, f"waits for {holder} of the same origin folder, then takes the hashes it "
                          f"wrote instead of reading the bytes again (app/engines/scan_share.py)")
                said = True
            time.sleep(TURN_POLL_S)
            continue
        except OSError:
            yield Turn(True)          # the lock file cannot be made: no turn, the scan runs
            return
        try:
            yield Turn(True)
        finally:
            cm.__exit__(None, None, None)
        return


def _say(say: Callable[[str], None] | None, line: str) -> None:
    if say is not None:
        with contextlib.suppress(Exception):     # the line never stops the scan
            say(line)
