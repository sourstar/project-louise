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

TWO PARTS.

1. ONE SCAN OF A FOLDER AT A TIME (`turn`). A scan waits while a sister's
   scan of the same folder runs in this process, then runs and takes what
   that scan hashed. Two scans at once would each hash the same moved units
   on the one parse pool: the work twice, and neither finishing sooner.
   Whoever scans first hashes; nobody is the fixed writer, so a paused
   sister never holds another's scan back. The wait hears `stop` every
   TURN_POLL_S and is bounded (TURN_WAIT_S): past it the scan runs anyway,
   and takes what is there — deferral, never an error.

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

NOT SHARED: THE WALK. Each sister walks with her own scan cursor (beside her
manifest): her refs carry the cursor's word (`DocRef.look`), her deletions
and container reports, which are the plugin's protocol with her manifest.
Making her refs from a sister's rows would be a second discovery. The bytes
a scan READS are in the hashing — a dated dump's next run is all hashing
(`discovery._hashes`) — and the walk of an unchanged corpus is a stat scan
the cursor mostly skips. Only the held unit's hash (`discovery._held_hash`,
a row that never recorded one, ORIGIN_MOVES_ALONE) is still taken by each
sister: it is the old unit's, which no row records with a stamp.

STANDARD, named: git's index (Documentation/technical/racy-git.txt) — the
stat as a cache that says when to hash, the racy rule — read across two
indexes of one work tree, as `git worktree`s share one object store. The
turn is a mutual exclusion per folder (a lock keyed on the resolved path,
in-process). A scan from another process (an operator pass) takes no turn:
it hashes what no row gives it. Adopting a cross-process lock (`flock` on a
file keyed on the folder, as acquire/claim.py does beside a manifest) pays
when operator passes scan beside the worker, which they do not today.
"""
from __future__ import annotations

import contextlib
import dataclasses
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


# ---- one scan of a folder at a time -------------------------------------

_turns: dict[tuple, threading.RLock] = {}
_holders: dict[tuple, str] = {}
_turns_lock = threading.Lock()


@contextlib.contextmanager
def turn(collection, stop=None, say: Callable[[str], None] | None = None) -> Iterator[bool]:
    """Wait while a sister's scan of the same folder runs here; yields True
    when this scan may run, False when `stop` came while it waited (nothing
    scanned, nothing written). Past TURN_WAIT_S it runs anyway (True)."""
    k = key(collection)
    if k is None:
        yield True
        return
    with _turns_lock:
        lock = _turns.setdefault(k, threading.RLock())
    t0 = time.monotonic()
    said = False
    got = lock.acquire(blocking=False)
    while not got:
        if stop is not None and stop.is_set():
            yield False
            return
        if time.monotonic() - t0 > TURN_WAIT_S:
            with contextlib.suppress(Exception):     # the line never stops the scan
                if say is not None:
                    say(f"waited {TURN_WAIT_S / 3600:.0f} h for {_holders.get(k, 'a sister')}'s scan of the "
                        f"same origin folder; scanning beside it, taking the hashes it has written "
                        f"(app/engines/scan_share.py)")
            break
        if not said and say is not None:
            with contextlib.suppress(Exception):
                say(f"waits for {_holders.get(k, 'a sister')}'s scan of the same origin folder, then takes "
                    f"the hashes it wrote instead of reading the bytes again (app/engines/scan_share.py)")
            said = True
        got = lock.acquire(timeout=TURN_POLL_S)
    if got:
        with _turns_lock:
            _holders[k] = getattr(collection, "name", "?")
    try:
        yield True
    finally:
        if got:
            with _turns_lock:
                _holders.pop(k, None)
            lock.release()
