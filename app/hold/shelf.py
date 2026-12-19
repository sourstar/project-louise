"""app/hold/shelf.py — A SHELVED COLLECTION: its whole folder on the archive root.

07 §7.8 `state = "shelved"` (operator, 2026-11-29; docs/notes/collection-
states.md): offline, and "vectors, indexes and corpus moved to the archive
persistent storage; easy to roll back". The archive root is
`LOUISE_ARCHIVE_ROOT` (config.ARCHIVE_ROOT, identity tier), the node's
archive pool — tank1. The corpora already live there behind their links
(ORIGINS_ROOT, SHARDS_ROOT); what moves is the collection's own folder,
`<root>/<name>`: its manifest, text index, state and vector table.

THE MECHANISM, A SYMBOLIC LINK, as app/store/vector_place.py's: every reader and
writer opens the paths it always has, `<root>/<name>/…` — the manifest's
stored paths included (app/hold/rename.py) — and `<root>/<name>` is made a
link to `<LOUISE_ARCHIVE_ROOT>/<name>`. The links inside the folder are
absolute (app/hold/collection.py `link_shared_roots`), so they resolve from
there as from here.

THE MOVE is vector_place's, for a folder: the vector table first taken into
the folder (`vector_place.move` to the directory beside it, where it was a
link into the Lance root or the build area), then a COPY into the
destination, a file a unit, each hashed as it is read and journalled; a
VERIFICATION, every copied file read back and hashed — the tree digest of
both sides and the rows Lance counts on the table inside; then an ATOMIC
SWITCH, one `renameat2(RENAME_EXCHANGE)` of `<name>` and a link (or a
directory) beside it; then the SOURCE REMOVED. Its record and journal are
in the node's state (`<LOUISE_ROOT>/state/shelf/`), never inside the folder
being copied. Resumable at every step: a stop leaves one valid folder under
the name, and a run again goes on from the journal.

WHO MOVES IT. It moves a manifest, so nothing may hold one open. Two
callers, never at once:
- the RUNNING WORKER's mover (app/hold/shelf_mover.py; operator, 2026-12-07,
  "C": "the running worker moves an offline collection's folder in the
  background, no node stop"), under the collection's own lock, the seeder
  let go of its manifest and no SQLite file of the folder open in the
  worker — an offline collection is otherwise touched by nothing;
- `hold collection state <c> <state> --apply`, the command line, an
  OFFLINE pass: it takes the node-wide worker lock (app/hold/lock.py
  `take_worker`), which a running worker holds — a stopped node.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..store import config
from ..store import vector_place as vp

#: where the folder goes and comes back to
ARCHIVE, DATA = "archive", "data"
#: beside `<name>`: the link being switched in (to the archive), or the
#: directory being copied back (to the data pool); after the switch, what
#: the switch let go of
SIDE = ".shelf"


class ShelfError(vp.PlaceError):
    """A shelving that cannot be done now, said and nothing moved (exit 2)."""


def archive_root() -> Path | None:
    return Path(config.ARCHIVE_ROOT) if config.ARCHIVE_ROOT is not None else None


def archive_mounted() -> Path:
    r = archive_root()
    if r is None:
        raise ShelfError("LOUISE_ARCHIVE_ROOT is not set: this node names no archive root, so nothing is "
                         "shelved (07 §7.8)")
    if not r.is_dir():
        raise ShelfError(f"LOUISE_ARCHIVE_ROOT {r} is not a directory — is its storage mounted? Nothing is "
                         f"shelved into a container's own storage (07 §7.8)")
    return r


def where(root, name: str) -> str:
    """`archive` when the collection's folder is a link into the archive
    root, else `data`."""
    base = Path(root) / name
    r = archive_root()
    if base.is_symlink() and r is not None and os.path.normpath(os.path.dirname(vp.physical(base))) \
            == os.path.normpath(r):
        return ARCHIVE
    return DATA


def _state_dir(root) -> Path:
    return Path(root).parent / "state" / "shelf"


def _record(root, name: str) -> Path:
    return _state_dir(root) / f"{name}.json"


def _journal(root, name: str) -> Path:
    return _state_dir(root) / f"{name}.journal"


def named(root, name: str) -> list[str]:
    """What of a begun move still names the collection called `name`: its
    record and its journal, while they are there — this row's reader for
    app/collection_refs.toml."""
    return [str(p) for p in (_record(root, name), _journal(root, name)) if p.exists()]


def begun(root, name: str) -> dict | None:
    p = _record(root, name)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save(root, name: str, state: dict) -> None:
    p = _record(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def _clear(root, name: str) -> None:
    _record(root, name).unlink(missing_ok=True)
    _journal(root, name).unlink(missing_ok=True)


def _settle(root, name: str) -> bool:
    """A three-rename exchange of `<name>` and `<name>.shelf` a stop cut,
    finished (vp.exchange's fallback through `lance.xchg-<name>.shelf`)."""
    root = Path(root)
    a, b = root / (name + SIDE), root / name
    mid = root / (vp.XCHG + a.name)
    if not (mid.exists() or mid.is_symlink()):
        return False
    if vp._gone(b):
        os.rename(a, b)
    os.rename(mid, a)
    return True


def _ends(root, name: str, to: str) -> tuple[Path, Path, Path]:
    """`(name, source, staging)` of a move of the folder to `to`."""
    base = Path(root) / name
    if to == ARCHIVE:
        return base, base, archive_mounted() / name
    return base, vp.physical(base), base.with_name(name + SIDE)


def plan(root, name: str, to: str) -> dict[str, Any]:
    """What `move` would do, reading only: the bytes, the room, the time."""
    if to not in (ARCHIVE, DATA):
        raise ShelfError(f"a folder goes to {ARCHIVE} or {DATA}, got {to!r}")
    base = Path(root) / name
    now = where(root, name)
    state = begun(root, name)
    out: dict[str, Any] = {"collection": name, "dry_run": True, "where": now, "begun": state}
    if now == to and not state:
        out["nothing"] = "the folder is already there"
        return out
    if not (base.exists() or base.is_symlink()):
        raise ShelfError(f"{name}: no folder at {base}")
    _base, src, stage = _ends(root, name, to)
    files, _links, _dirs = vp._listing(src)
    total = sum(s for s, _ in files.values())
    lance = base / vp.TABLE_DIR
    table_out = lance.is_symlink() and vp.tier(lance) != vp.LAZY and to == ARCHIVE
    free, floor = vp._free(stage)
    out.update({"from": {"where": now, "path": str(src)}, "to": {"where": to, "path": str(stage)},
                "files": len(files), "bytes": total, "vector_table_first": table_out,
                "room": {"free": free, "floor": floor, "enough": free - total >= floor}})
    if not out["room"]["enough"]:
        out["refusal"] = vp.no_room(name, to, total, free, floor, stage)
    out["say"] = (f"{name}: its folder, {vp._human(total)} in {len(files)} file(s), from {now} ({src}) to "
                  f"{to} ({stage})" + ("; its vector table first taken into the folder from the Lance "
                                      "root" if table_out else "")
                  + f"; {vp._human(free)} free there, floor {vp._human(floor)}: "
                  + ("enough" if out["room"]["enough"] else "SHORT"))
    return out


def move(root, name: str, to: str, *, stop: threading.Event | None = None,
         log: Callable[[str], None] | None = None, threads: int | None = None) -> dict[str, Any]:
    """`name`'s folder moved to `to` (ARCHIVE or DATA), from wherever a
    stopped run left it. The caller holds the node-wide worker lock, or is
    the worker's mover under the collection's own (module docstring)."""
    say = log or (lambda _m: None)
    root = Path(root)
    if to not in (ARCHIVE, DATA):
        raise ShelfError(f"a folder goes to {ARCHIVE} or {DATA}, got {to!r}")
    t0 = time.monotonic()
    _settle(root, name)
    base = root / name
    state = begun(root, name)
    if state and state.get("to") != to:
        raise ShelfError(f"{name}: a move of its folder to {state.get('to')} is begun: finish it first")
    if where(root, name) == to:
        if not state:
            return {"collection": name, "nothing": "the folder is already there", "where": to}
        return _finish(root, name, to, state, say, t0)
    if not (base.exists() or base.is_symlink()):
        raise ShelfError(f"{name}: no folder at {base}")
    if to == DATA and not base.is_symlink():
        raise ShelfError(f"{name}: its folder is not a link into the archive root: nothing to bring back")
    # the vector table into the folder first, where it is a link elsewhere
    # (the Lance root, the build area): the folder then holds every byte
    lance = base / vp.TABLE_DIR
    if to == ARCHIVE and lance.is_symlink() and not state:
        say(f"[shelf] {name}: its vector table first, into the folder")
        got = vp.move(root, name, vp.LAZY, stop=stop, log=say, threads=threads)
        if got.get("interrupted"):
            return {"collection": name, "interrupted": True, "stage": "vector table"}
    _base, src, stage = _ends(root, name, to)
    side = base.with_name(name + SIDE)
    if not state:
        if not vp._gone(side):
            raise ShelfError(f"{side} is there and no shelving is recorded: remove it, then run this again")
        if not vp._gone(stage) and not vp._empty_dir(stage):
            raise ShelfError(f"{stage} already holds files and no shelving of {name} is recorded: remove "
                             f"it, then run this again")
    files, _links, _dirs = vp._listing(src)
    journal = vp._read_journal(_journal(root, name)) if state else {}
    left = sum(s for r, (s, m) in files.items() if journal.get(r, (None, None, None))[:2] != (s, m))
    free, floor = vp._free(stage)
    if free - left < floor:
        raise ShelfError(vp.no_room(name, to, left, free, floor, stage))
    if not state:
        state = {"to": to, "began": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "stage": "copy"}
        _save(root, name, state)
    jpath = _journal(root, name)
    for rnd in range(vp.ROUNDS):
        copied = vp._copy(src, stage, jpath, name=name, stop=stop, say=say, threads=threads)
        if copied.get("interrupted") or (stop is not None and stop.is_set()):
            return {"collection": name, "interrupted": True, "stage": "copy"}
        checked = vp._verify(src, stage, jpath, stop=stop, threads=threads, table=vp.TABLE_DIR)
        if checked.get("interrupted"):
            return {"collection": name, "interrupted": True, "stage": "verify"}
        if checked["bad"]:
            say(f"[shelf] {name}: {len(checked['bad'])} file(s) differ after the copy (round {rnd + 1}): "
                f"copied again")
            continue
        vp._at("shelf-verified")
        vp._sync(stage)
        # the source re-read as stat against the journal: a write since → copy again
        now_files, _l, _d = vp._listing(src)
        if {r: e[:2] for r, e in vp._read_journal(jpath).items()} != now_files:
            say(f"[shelf] {name}: the folder changed since it was copied: copied again")
            continue
        if to == ARCHIVE:
            if side.is_symlink() and vp.physical(side) != stage:
                side.unlink()
            if not side.is_symlink():
                side.symlink_to(stage, target_is_directory=True)
            vp._at("shelf-linked")
            how = vp.exchange(side, base)        # the link takes the name; the old folder is `.shelf`
        else:
            how = vp.exchange(stage, base)       # the copy takes the name; the old link is `.shelf`
        vp._at("shelf-exchanged")
        state = {**state, "stage": "switched", "switch": how, "digest": checked["digest"],
                 "rows": checked["rows"]}
        _save(root, name, state)
        vp._at("shelf-recorded")
        return _finish(root, name, to, state, say, t0, copied=copied)
    raise vp.MoveMismatch(f"{name}: after {vp.ROUNDS} rounds the copy still differs from the folder: nothing "
                          f"was switched; the folder stays at {src}. Stop the node and run this again")


def _finish(root, name: str, to: str, state: dict, say, t0: float, copied: dict | None = None) -> dict[str, Any]:
    """After the switch: what the switch let go of removed — the old folder
    (to the archive), or the old link and the archive's folder behind it
    (back to the data pool) — and the record cleared."""
    root = Path(root)
    side = root / (name + SIDE)
    freed, at = 0, None
    if side.is_symlink():
        target = vp.physical(side)
        at = str(target)
        files, _l, _d = vp._listing(target)
        freed = sum(s for s, _ in files.values())
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        side.unlink()
    elif side.is_dir():
        at = str(side)
        files, _l, _d = vp._listing(side)
        freed = sum(s for s, _ in files.values())
        shutil.rmtree(side)
    vp._at("shelf-removed")
    _clear(root, name)
    out = {"collection": name, "moved": True, "where": to, "path": str(vp.physical(root / name)),
           "digest": state.get("digest"), "rows": state.get("rows"), "switch": state.get("switch"),
           "freed": freed, "freed_at": at, "seconds": round(time.monotonic() - t0, 1)}
    if copied:
        out["copied"] = copied
    say(f"[shelf] {name}: its folder is on the {to} now ({out['path']}), {state.get('rows')} rows in its "
        f"table, {str((state.get('digest') or {}).get('sha256'))[:23]}… both sides; the source removed, "
        f"{vp._human(freed)} freed" + (f" at {at}" if at else ""))
    return out


def switched(root, name: str) -> bool:
    """Has a begun move's switch happened — the name already where the
    record says the folder goes? (A stop between the exchange and the
    record's `switched` leaves the record saying `copy`: the name is the
    truth.)"""
    state = begun(root, name)
    return bool(state) and (state.get("stage") == "switched" or where(root, name) == state.get("to"))


def abort(root, name: str, *, log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """A BEGUN MOVE GIVEN UP before its switch (operator, 2026-12-07, "C":
    a shelf undone while the worker moves its folder): the copy it staged
    removed — the partial `<archive>/<name>` and the link beside the name,
    or the partial `<name>.shelf` on the data pool — and its record
    cleared. The folder stays under its name where it was, untouched: the
    source of a move is never written before the switch. After the switch,
    ShelfError: the move is finished, then made the other way."""
    say = log or (lambda _m: None)
    root = Path(root)
    _settle(root, name)
    state = begun(root, name)
    if not state:
        return {"collection": name, "nothing": "no move of its folder is begun"}
    if switched(root, name):
        raise ShelfError(f"{name}: the move of its folder to the {state.get('to')} is past its switch: it is "
                         f"finished, not given up")
    to = state.get("to")
    side = root / (name + SIDE)
    if to == ARCHIVE:
        stage = archive_mounted() / name
        if side.is_symlink():
            side.unlink()
    else:
        stage = side
    removed = 0
    if stage.is_dir() and not stage.is_symlink():
        files, _l, _d = vp._listing(stage)
        removed = sum(s for s, _ in files.values())
        shutil.rmtree(stage)
    _clear(root, name)
    say(f"[shelf] {name}: the move of its folder to the {to} given up before its switch; the partial copy "
        f"removed ({vp._human(removed)} at {stage}); the folder stays at {vp.physical(root / name)}")
    return {"collection": name, "aborted": to, "removed": removed, "at": str(stage)}


def held_in_archive(root, name: str) -> list[Path]:
    """The archive root's folder that is this collection's and goes with a
    forget: the target of `<root>/<name>` and of a begun shelving's link."""
    out: list[Path] = []
    r = archive_root()
    if r is None:
        return out
    for link in (Path(root) / name, Path(root) / (name + SIDE)):
        if link.is_symlink():
            t = vp.physical(link)
            if os.path.normpath(os.path.dirname(t)) == os.path.normpath(r) and t not in out:
                out.append(t)
    h = r / name
    if (h.exists() or h.is_symlink()) and h not in out:
        out.append(h)
    return out


# ---- boxed: every derived index pruned (07 §7.8 `state = "boxed"`) ----------------

def prune(root, name: str, *, log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """BOXED (operator, 2026-11-29, Q2 "B": "every derived index, rebuilt on
    the way back"): the collection's DERIVED indexes removed — never its
    records, its vectors or its corpus:

    - its text index: the collection's own `index/` emptied — its language
      groups, its catalogue (`_catalog`), its facets — and its index marks
      reset (`fts_done = 0`, app/hold/text_index.py `_reset_all`), so the worker
      indexes it again; a collection that reads a sister's index
      (docs/notes/sister-shared-index.md) keeps her groups and its marks,
      and loses only what is its own;
    - every Lance index on its vector table — the vector index, book_id's
      BTREE, lang's BITMAP — by Lance's own `drop_index`, the bytes freed by
      Lance's own `cleanup_old_versions` (safe here: the collection is
      offline, so no reader holds an old version). The worker builds what a table lacks
      once it is online (app/store/vector_index.py `ensure`).

    The caller holds the node-wide worker lock, or is the worker's mover
    under the collection's own lock with nothing reading it (module
    docstring). Idempotent: a run again finds nothing to remove."""
    from ..engines import spaces
    from . import text_index
    say = log or (lambda _m: None)
    root = Path(root)
    base = root / name
    out: dict[str, Any] = {"collection": name, "text": {}, "lance": []}
    idx = base / "index"
    reads_other = text_index.placement(root, name) is not None
    freed = 0
    if idx.is_dir():
        for p in list(idx.iterdir()):
            if p.is_dir() and not p.is_symlink():
                freed += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                shutil.rmtree(p)
            else:
                freed += p.stat().st_size if p.is_file() else 0
                p.unlink()
    reset = 0
    manifest = base / "state" / "manifest.sqlite"
    if not reads_other and manifest.is_file():
        reset = text_index._reset_all(manifest)
    text_index.invalidate()
    out["text"] = {"freed": freed, "reset": reset, "reads_a_sister": reads_other}
    lance = base / vp.TABLE_DIR
    if lance.is_dir():
        # Lance is opened by its one layer (tests/test_invariant_guards.py)
        from ..store import vector_index
        for d in spaces._table_dirs(lance):
            names = vector_index.drop_every_index(d)
            if names is not None:
                out["lance"].append({"table": str(d), "dropped": names})
    dropped = sum(len(t["dropped"]) for t in out["lance"])
    out["says"] = (f"{name}: boxed — its text index emptied ({vp._human(freed)}"
                   + (f", {reset} document(s) to index again" if reset else "")
                   + f") and {dropped} Lance index(es) dropped; the records, the vectors and the corpus "
                     f"kept. Each index is rebuilt by the worker once it is online")
    say(f"[shelf] {out['says']}")
    return out
