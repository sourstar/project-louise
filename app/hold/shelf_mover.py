"""app/hold/shelf_mover.py — THE SHELF MOVER: the running worker moves an offline
collection's folder (operator, 2026-12-07, "C", the row chosen: "The running
worker moves an offline collection's folder in the background", "One click,
nothing stops"; docs/notes/collection-states.md §5 step 5).

Each beat (BEAT_S) it brings every collection's BYTES where the state its
file says puts them (07 §7.8 `state`; invariant 10: the file is desired
state, the worker converges), one collection at a time, by app/hold/shelf.py's own
move — copy, verify, one atomic exchange, the source removed, resumable from
its journal:
- SHELVED: its folder to the archive root (`LOUISE_ARCHIVE_ROOT`) where one
  is named; where none is, it stays where it is.
- BOXED: its derived indexes pruned where the folder is (`shelf.prune`), then
  the folder to the archive root as shelved — what is pruned is never copied.
- ONLINE AGAIN with its folder on the archive root, or a move of it begun:
  the folder back to the data pool, then its vector table where `ready` puts
  it (the Lance root, `vector_place.move` HOT). KEPT until both are done
  (`coming_back`, a cause of `collections.kept`): nobody searches it and the
  worker runs nothing for it, so nothing opens its manifest while it moves,
  and its first load after is from its place — invariant 1's space check
  then, as at a boot.

PROOF THAT NOTHING HAS IT OPEN, before a byte moves:
- the worker runs nothing for an offline or coming-back collection (kept:
  out of `load_all`, its threads retired and its lock released by the
  worker's `_hold_locks`); the mover takes the collection's OWN lock
  (app/hold/lock.py `take`), so no `hold` command (rename, forget, export)
  runs on it meanwhile — and the command line's own `--apply` takes the
  node-wide worker lock, so it never runs beside a running worker;
- the one reader of an offline collection is the SEEDER (07 §7.8: an offline
  collection still seeds): while its folder moves it is listed WITHOUT a
  manifest connection (`share.seeder.with_annotations`) — its torrents go on,
  reading, never writing — and the mover waits, bounded, for the seeder's
  thread to close the one it held (`share.seeder.holds`);
- then this process's own file table (`/proc/self/fd`, `open_here`): no
  SQLite file of the folder open in the worker — a cached handle the rules
  above missed defers the move and is named;
- the web reads no offline or coming-back collection's files: search, the
  Library and the model keeper read `load_all` (docs/notes/collection-lock.md
  §1); the Archive tab stats the folder and reads the mover's record.

A STOP — SIGTERM, or the collection's file turned the other way (a shelf
undone while it moves, `_Until`) — ends the copy within one block
(`vector_place._copy_one`); the next beat resumes it from its journal, or
gives up a begun move not yet switched (`shelf.abort`) when the file now
wants the folder where it was.

A DEFERRAL IS NOT A FAILURE (CLAUDE.md): the lock held by a command, the
seeder's handle, no room on the archive root — said once on the log and in
the mover's word beside its record (`said`), which the Archive tab shows, and
asked again at the next beat. An error (a copy that still differs after its
rounds) is said the same way and asked again after ERROR_RETRY_S, never in a
loop.

THE STANDARD ALTERNATIVE (CLAUDE.md, do not reinvent the wheel): ZFS's own
`zfs send | zfs receive` of a dataset per collection would move it with its
snapshots and checksums, but needs a dataset per collection and the host's
zfs tools inside the container; `rsync` verifies less than the journal's
hashes. The copy here is app/store/vector_place.py's, already used for every table
move.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import shelf
from ..store import vector_place as vp

#: how often the mover looks (seconds): a click is acted on within a beat
BEAT_S = 60.0
#: the bounded wait for the seeder's thread to close the manifest it holds
LET_GO_S = 120.0
#: how long an error waits before the collection is tried again
ERROR_RETRY_S = 3600.0
#: how often a move reads its collection's file for a turn the other way
TURN_CHECK_S = 5.0
#: written into the collection's lock while the mover holds it
MOVER = "the node (shelf mover)"
#: SQLite's files, by suffix: what a handle left open could write
SQLITE = (".sqlite", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal", ".db", ".db-wal", ".db-shm")

_guard = threading.Lock()
#: names whose folder the mover is moving now (`moving`)
_moving: set[str] = set()
#: boxed folders pruned in this process's life, by physical path: pruned once
_pruned: set[str] = set()
#: name -> when an error last ended its move (monotonic)
_errors: dict[str, float] = {}
#: name -> the last word said, so a deferral is logged once
_last: dict[str, str] = {}


def moving(name: str) -> bool:
    """Is the mover moving `name`'s folder now? (The seeder lists it without
    a manifest connection meanwhile.)"""
    with _guard:
        return name in _moving


@contextlib.contextmanager
def still(name: str) -> Iterator[bool]:
    """True while `name` is not moving, the mover kept from marking it
    until the block ends: the seeder's look and connect as one step."""
    with _guard:
        yield name not in _moving


def _back(root, name: str) -> Path:
    """The mover's record of a collection coming back online: written before
    its folder's move back, removed once its vector table is in place."""
    return shelf._state_dir(root) / f"{name}.back"


def _said_path(root, name: str) -> Path:
    return shelf._state_dir(root) / f"{name}.said"


def _handed(root, name: str) -> Path:
    """The mover's journal of a TEXT INDEX HANDED OVER at shelving (operator,
    2026-12-25, "A"; architecture's verdict the same day): written durable
    before the first group is renamed, `done` once the sister writes it, and
    removed once the collection, back online, reads hers (`_take_back_index`).
    While it stands with the file saying an online state, the collection is
    coming back (`coming_back`): served before it reads her index, it would
    show marks for an index it no longer holds."""
    return shelf._state_dir(root) / f"{name}.handed"


def said(root, name: str) -> dict[str, Any] | None:
    """The mover's last word on `name` — a deferral or an error — while it
    stands: `{"at", "says"}`, or None."""
    try:
        got = json.loads(_said_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _say(root, name: str, words: str, log: Callable[[str], None]) -> None:
    if _last.get(name) != words:
        _last[name] = words
        log(f"[shelf] {name}: {words}")
    p = _said_path(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "says": words},
                              sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def _unsay(root, name: str) -> None:
    _last.pop(name, None)
    _said_path(root, name).unlink(missing_ok=True)


def named(root, name: str) -> list[str]:
    """What the mover keeps by the name `name`, while it is there — this
    row's reader for app/collection_refs.toml."""
    return [str(p) for p in (_back(root, name), _said_path(root, name), _handed(root, name)) if p.exists()]


def forget(root, name: str) -> list[str]:
    """What the mover keeps BY A COLLECTION'S NAME ends with the collection:
    the record that it is owed its way back online (`_back`), the mover's
    last word on it (`said`), and what this process remembers of it. Left
    behind by a forget, a collection made later under the name read "coming
    back online" — not searched, nothing fetched or processed for it
    (`collections.kept`) — until the mover's next beat, and carried the old
    one's word; its error held the new one's move back for an hour. The
    files removed. Never raises on a file that is not there."""
    out = []
    for p in (_back(root, name), _said_path(root, name), _handed(root, name)):
        if p.exists():
            p.unlink(missing_ok=True)
            out.append(str(p))
    _last.pop(name, None)
    _errors.pop(name, None)
    return out


def renamed(root, old: str, new: str) -> list[str]:
    """The same two files under the new name: a renamed collection is still
    owed its way back, and what was said of it is still said. Left under the
    old name, the renamed one read online with its vector table not yet in
    its place, and the old name's record waited for a collection made later
    under it. Idempotent: a rerun finds them moved. The files moved."""
    out = []
    for was, now in ((_back(root, old), _back(root, new)), (_said_path(root, old), _said_path(root, new)),
                     (_handed(root, old), _handed(root, new))):
        if was.exists():
            os.replace(was, now)
            out.append(str(now))
    if old in _last:
        _last[new] = _last.pop(old)
    if old in _errors:
        _errors[new] = _errors.pop(old)
    return out


def coming_back(root, name: str) -> bool:
    """Is `name`, its file saying an online state, still on its way back —
    its folder on the archive root, a move of it begun, its vector table
    owed its place (`_back`), or the text index it handed over at shelving
    not yet read again (`_handed`)? Four stats; the caller reads the state."""
    return (_back(root, name).exists() or _handed(root, name).exists()
            or shelf.begun(root, name) is not None or shelf.where(root, name) == shelf.ARCHIVE)


def _prune_owed(root, name: str) -> bool:
    from . import archive
    if str(vp.physical(Path(root) / name)) in _pruned:
        return False
    return any(archive.indexes(root, name).values())


def needs(root, name: str, state: str | None) -> bool:
    """Does `name` at `state` owe the mover anything? Stats only: what every
    beat pays per collection file when nothing is to move."""
    from ..engines import collections as collections_mod
    base = Path(root) / name
    if not (base.exists() or base.is_symlink()):
        return False
    if state not in collections_mod.OFFLINE_STATES:
        return coming_back(root, name)
    if shelf.begun(root, name) is not None or _back(root, name).exists() or _index_owed(root, name):
        return True
    if state == "boxed" and _prune_owed(root, name):
        return True
    return shelf.archive_root() is not None and shelf.where(root, name) != shelf.ARCHIVE


def _index_owed(root, name: str) -> bool:
    """Does offline `name` still owe its text index to the sister who reads
    it — a hand-over not begun with a reader there, or one begun and not
    done?"""
    from . import text_index
    rec = _read_handed(root, name)
    if rec is not None:
        return not rec.get("done")
    # ONE reader: two are refused before the state is written
    # (`collection_lock.why_not_lock`), and an index handed to one of them
    # would leave the other reading a folder nobody writes; offline by
    # another way, they read it where it is, through its link
    return len(text_index.readers(root, name)) == 1


def _read_handed(root, name: str) -> dict[str, Any] | None:
    try:
        got = json.loads(_handed(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _write_handed(root, name: str, rec: dict[str, Any]) -> None:
    """Durable: written, fsynced, renamed, its directory fsynced — so a crash
    after it finds the journal (architecture's condition 1)."""
    p = _handed(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".handed-tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(rec, sort_keys=True))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)
    fd = os.open(p.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _hand_index(root: Path, name: str, say) -> dict[str, Any]:
    """`name`, going offline, HANDS ITS TEXT INDEX to the one sister who
    reads it (operator, 2026-12-25, "A"): its language groups RENAMED into
    `<her>/index` and her placement dropped — she writes it from now on, her
    marks already its writer's (`text_index.hand_over`, the forget's own act;
    nothing copied, nothing indexed again: RULE 1). Journalled: the record
    durable before the first rename, `done` after the last; a run cut at any
    point does it again from the record (hand_over skips a group already
    moved). Two readers are refused before the state is written
    (`collection_lock.why_not_lock`)."""
    from . import text_index
    from ..store import collection_files as cf, fts
    own = cf.at(root / name, "index")
    rec = _read_handed(root, name)
    if rec is None:
        rs = text_index.readers(root, name)
        rec = {"to": rs[0] if rs else None, "groups": [g.name for g in text_index.group_dirs(own)],
               "began": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "done": False}
        _write_handed(root, name, rec)
    fts.release_under(own)                      # this process's writers let go first (the tantivy lock)
    got = text_index.hand_over(root, name) or {}
    rec = {**rec, "done": True, "reset": got.get("reset", 0)}
    _write_handed(root, name, rec)
    fts.forget_missing()
    text_index.invalidate()
    say(f"[shelf] {name}: its text index ({len(rec['groups'])} language group(s)) handed to {rec['to']}, who "
        f"writes it from now on" + (f"; {got['says']}" if got.get("says") else ""))
    return rec


def _served_or_kept(name: str):
    from ..engines import collections as collections_mod
    served = collections_mod.load_all(skip_unreadable=True)[0]
    me = next((c for c in [*served, *collections_mod.load_locked()] if c.name == name), None)
    return served, me


def _take_back_index(root: Path, name: str, say) -> dict[str, Any]:
    """`name`, back online, READS the index it handed over: the sister it
    went to, while she is served with the same index identity (else any
    served sister with that identity whose index holds groups,
    `text_index.same_index_held`: a rename of her meanwhile does not lose
    it), by the static share's own act (`text_index.share`: her marks
    reconciled — only the documents that differ are reset — and the
    placement written). THE WRITER STAYS WITH HER (architecture, 2026-12-25,
    "sticky"): handing it back would rename the groups again for nothing.
    With no such sister: an index of its own, empty, every mark reset, said —
    the worker indexes it again. Repeatable: the record is removed last."""
    from . import text_index
    rec = _read_handed(root, name) or {}
    served, me = _served_or_kept(name)
    ident = text_index.identity(me) if me is not None else None
    by_name = {c.name: c for c in served}
    to = rec.get("to")
    sister = to if (to in by_name and ident is not None and text_index.identity(by_name[to]) == ident) else None
    if sister is None and me is not None and ident is not None:
        others = text_index.same_index_held(me, served)
        sister = others[0] if others else None
    if sister is not None:
        rel = text_index.share(root, sister, name, ident, log=lambda m: say(f"[shelf] {name}: {m}"))
        out = {"reads": rel}
    else:
        out = text_index.unshare_to_own(root, name, log=lambda m: say(f"[shelf] {name}: {m}"))
    _handed(root, name).unlink(missing_ok=True)
    text_index.invalidate()
    return out


def open_here(folder: Path) -> list[str]:
    """The SQLite files under `folder` this process holds open, by path
    (`/proc/self/fd`; nothing where there is none)."""
    top = os.path.realpath(folder)
    out: set[str] = set()
    try:
        fds = os.listdir("/proc/self/fd")
    except OSError:
        return []
    for fd in fds:
        try:
            t = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        t = t.removesuffix(" (deleted)")
        if t.startswith(top + os.sep) and t.endswith(SQLITE):
            out.add(t)
    return sorted(out)


def _cannot_go(root, name: str) -> str | None:
    """Why the folder cannot go to the archive root now — not mounted, not
    room enough — or None. Reads only."""
    try:
        shelf.archive_mounted()
        plan = shelf.plan(root, name, shelf.ARCHIVE)
    except vp.PlaceError as e:
        return str(e)
    return plan.get("refusal")


def _let_go(manifest: Path, stop: threading.Event) -> bool:
    """The seeder's thread closed the connection it held on `manifest`,
    within LET_GO_S (it does at its next beat once `moving`)."""
    from ..share import seeder
    deadline = time.monotonic() + LET_GO_S
    while seeder.holds(manifest):
        if stop.is_set() or time.monotonic() >= deadline:
            return False
        stop.wait(1.0)
    return True


class _Until:
    """The stop of one move: the worker's SIGTERM, or the collection's file
    turned the other way (offline to online or back) — read at most every
    TURN_CHECK_S, from the threads of the copy."""

    def __init__(self, stop: threading.Event, name: str, offline: bool) -> None:
        self._stop, self._name, self._offline = stop, name, offline
        self._t = time.monotonic()
        self.turned = False

    def is_set(self) -> bool:
        if self._stop.is_set():
            return True
        now = time.monotonic()
        if not self.turned and now - self._t >= TURN_CHECK_S:
            self._t = now
            from ..engines import collections as collections_mod
            self.turned = (collections_mod.state_in_file(self._name)
                           in collections_mod.OFFLINE_STATES) != self._offline
        return self.turned

    def wait(self, timeout: float) -> bool:
        return self._stop.wait(timeout) or self.is_set()


def states() -> list[tuple[str, str | None]]:
    """Every collection file's `(name, state)`, its state None where it
    names none: one read of each file."""
    from ..engines import collections as collections_mod
    d = collections_mod.collections_dir()
    out: list[tuple[str, str | None]] = []
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.toml")):
        try:
            with open(p, "rb") as f:
                raw = tomllib.load(f)
        except (OSError, ValueError):
            continue
        st = raw.get("state")
        out.append((p.stem, st if st in collections_mod.STATES else None))
    return out


def beat(root, *, stop: threading.Event, log: Callable[[str], None],
         threads: int | None = None) -> list[dict[str, Any]]:
    """One look: every collection that owes the mover a move, moved, one at a
    time; the first SIGTERM ends it. Never raises."""
    root = Path(root)
    out: list[dict[str, Any]] = []
    for name, state in states():
        if stop.is_set():
            break
        t = _errors.get(name)
        if t is not None and said(root, name) is None:
            # the word went with the collection it was said of — a forget or a
            # rename run from another process (`forget`, `renamed`) — and the
            # back-off with it: this is another collection under the name
            _errors.pop(name, None)
            t = None
        if t is not None and time.monotonic() - t < ERROR_RETRY_S:
            continue
        try:
            if not needs(root, name, state):
                if said(root, name) is not None:
                    _unsay(root, name)
                continue
            got = converge(root, name, state, stop=stop, log=log, threads=threads)
            if got.get("turned") and not stop.is_set():
                from ..engines import collections as collections_mod
                got = converge(root, name, collections_mod.state_in_file(name), stop=stop, log=log,
                               threads=threads)
        except Exception as e:   # noqa: BLE001 — one collection, never the beat
            _errors[name] = time.monotonic()
            _say(root, name, f"its folder's move failed: {type(e).__name__}: {e} — asked again in "
                             f"{ERROR_RETRY_S / 60:.0f} min", log)
            got = {"collection": name, "error": f"{type(e).__name__}: {e}"}
        out.append(got)
    return out


def converge(root, name: str, state: str | None, *, stop: threading.Event, log: Callable[[str], None],
             threads: int | None = None) -> dict[str, Any]:
    """`name`'s folder (and, coming back, its vector table) moved where
    `state` puts it, under its own lock, nothing holding it open (module
    docstring). `{"deferred": why}` when it cannot be now."""
    from ..engines import collections as collections_mod
    from . import lock as lock_mod
    root = Path(root)
    base = root / name
    if not (base.exists() or base.is_symlink()):
        return {"collection": name, "nothing": "no folder"}
    offline = state in collections_mod.OFFLINE_STATES
    if offline and not (shelf.begun(root, name) or _back(root, name).exists() or _index_owed(root, name)
                        or (state == "boxed" and _prune_owed(root, name))):
        # only the move out is owed: asked first with nothing taken, so a
        # missing mount or a full archive root costs a listing a beat, never
        # the seeder its connection
        why = _cannot_go(root, name)
        if why:
            _say(root, name, f"its folder's move to the archive root waits: {why}", log)
            return {"collection": name, "deferred": why}
    try:
        lk = lock_mod.take(lock_mod.state_dir(root, name), name, MOVER)
    except lock_mod.Gone:
        # forgotten between the look above and the take: the take made its
        # `state/` again and left it (2026-12-19); now it makes nothing, and
        # nothing is said under a name no longer held
        return {"collection": name, "nothing": "forgotten meanwhile"}
    except lock_mod.Held as e:
        _say(root, name, f"its folder's move waits: {e}", log)
        return {"collection": name, "deferred": str(e)}
    with _guard:
        _moving.add(name)
    try:
        if not collections_mod.config_toml_path(name).is_file():
            return {"collection": name, "nothing": "forgotten meanwhile"}
        manifest = base / "state" / "manifest.sqlite"
        if not _let_go(manifest, stop):
            if stop.is_set():
                return {"collection": name, "interrupted": True}
            _say(root, name, f"its folder's move waits: the seeder still holds its manifest after "
                             f"{LET_GO_S:.0f} s", log)
            return {"collection": name, "deferred": "the seeder holds its manifest"}
        held = open_here(base)
        if held:
            from . import text_index
            text_index.invalidate()
            held = open_here(base)
        if held:
            _say(root, name, f"its folder's move waits: this process holds {len(held)} of its SQLite "
                             f"file(s) open ({', '.join(held[:3])})", log)
            return {"collection": name, "deferred": "open here", "open": held}
        until = _Until(stop, name, offline)
        say = (lambda m: log(m))
        got = (_out if offline else _in)(root, name, state, until, say, threads)
        if got.get("interrupted") and until.turned:
            got["turned"] = True
        if not got.get("deferred"):
            _unsay(root, name)
        _errors.pop(name, None)
        return got
    finally:
        with _guard:
            _moving.discard(name)
        lk.release()


def _out(root: Path, name: str, state: str, until: _Until, say, threads) -> dict[str, Any]:
    """Offline: a begun move back given up or finished, a box's prune, the
    folder to the archive root."""
    out: dict[str, Any] = {"collection": name, "state": state}
    if _index_owed(root, name):
        # THE TEXT INDEX FIRST, before a prune or a byte copied: her index is
        # never pruned with a box nor copied to the archive root
        out["text_index"] = _hand_index(root, name, say)
        held = open_here(root / name)
        if held:
            # a unit of her reading that opened this manifest before the
            # hand-over ends within the unit (`text_index.writer_reading`):
            # the move goes on at the next beat, said
            _say(root, name, f"its text index is handed to {out['text_index'].get('to')}; its folder's "
                             f"move waits for a unit of hers still reading its manifest", say)
            return {**out, "deferred": "open here", "open": held}
    b = shelf.begun(root, name)
    if b and b.get("to") == shelf.DATA:
        if shelf.switched(root, name):
            got = shelf.move(root, name, shelf.DATA, stop=until, log=say, threads=threads)
            if got.get("interrupted"):
                return {**out, "interrupted": True, "stage": "back, finishing"}
        else:
            out["aborted"] = shelf.abort(root, name, log=say)
    _back(root, name).unlink(missing_ok=True)
    if state == "boxed" and _prune_owed(root, name):
        out["pruned"] = shelf.prune(root, name, log=say)
        _pruned.add(str(vp.physical(root / name)))
    if shelf.archive_root() is None:
        return out
    b = shelf.begun(root, name)
    if shelf.where(root, name) == shelf.ARCHIVE and not b:
        return out
    if not b:
        why = _cannot_go(root, name)
        if why:
            _say(root, name, f"its folder's move to the archive root waits: {why}", say)
            return {**out, "deferred": why}
    got = shelf.move(root, name, shelf.ARCHIVE, stop=until, log=say, threads=threads)
    out["folder"] = got
    if got.get("interrupted"):
        out["interrupted"] = True
    return out


def _in(root: Path, name: str, state: str | None, until: _Until, say, threads) -> dict[str, Any]:
    """Online again: a begun shelving given up or finished, the folder back
    to the data pool, the vector table where `ready` puts it, then served."""
    out: dict[str, Any] = {"collection": name, "state": state}
    bp = _back(root, name)
    if not bp.exists():
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(json.dumps({"state": state, "began": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                                 sort_keys=True), encoding="utf-8")
    b = shelf.begun(root, name)
    if b and b.get("to") == shelf.ARCHIVE:
        if shelf.switched(root, name):
            got = shelf.move(root, name, shelf.ARCHIVE, stop=until, log=say, threads=threads)
            if got.get("interrupted"):
                return {**out, "interrupted": True, "stage": "out, finishing"}
        else:
            out["aborted"] = shelf.abort(root, name, log=say)
    if shelf.where(root, name) == shelf.ARCHIVE or shelf.begun(root, name):
        got = shelf.move(root, name, shelf.DATA, stop=until, log=say, threads=threads)
        out["folder"] = got
        if got.get("interrupted"):
            return {**out, "interrupted": True}
    link = vp.table_dir(root, name)
    now = vp.tier(link) if (link.exists() or link.is_symlink()) else None
    if state == "ready" and now == vp.LAZY and vp.hot_applies(root):
        from . import collection as col, records as rec
        _, codex = col.resolve(root, name)
        got = vp.move(root, name, vp.HOT, stop=until, collection=rec._local_collection(root, name, codex),
                      log=say)
        out["table"] = got
        if got.get("interrupted"):
            return {**out, "interrupted": True}
    if _handed(root, name).exists():
        out["text_index"] = _take_back_index(root, name, say)
    bp.unlink(missing_ok=True)
    say(f"[shelf] {name}: back online ({state or 'ready'}), served from the worker's next round")
    return out


def loop(stop: threading.Event, log: Callable[[str], None], root=None) -> None:
    """The worker's thread: a beat every BEAT_S until SIGTERM. It says once
    that it runs, on which root, and where an offline folder goes; a beat that
    fails is said, never swallowed, so a mover with nothing to do and one that
    is dead never read the same in the log (2026-12-07, the first deploy: no
    line at all, and DAR's indexes read on the host to know which)."""
    from ..engines import collections as collections_mod
    where = root if root is not None else collections_mod.louise_root() / "collections"
    archive = shelf.archive_root()
    log(f"[shelf] the mover runs: every {BEAT_S:.0f} s over {where}; "
        + (f"an offline folder goes to {archive}" if archive is not None
           else "no archive root (LOUISE_ARCHIVE_ROOT): offline folders stay where they are, "
                "a box's indexes are still pruned"))
    failed: str | None = None
    while not stop.wait(BEAT_S):
        try:
            beat(root if root is not None else collections_mod.louise_root() / "collections",
                 stop=stop, log=log)
            failed = None
        except Exception as e:   # noqa: BLE001 — never the thread
            why = f"{type(e).__name__}: {e}"
            if why != failed:    # said once per cause, not every minute
                log(f"[shelf] a beat failed: {why} — tried again in {BEAT_S:.0f} s")
            failed = why
