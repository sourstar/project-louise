"""app/archive.py — THE ARCHIVE TAB (operator, 2026-12-07, verbatim: "Make an
archive tab with the offline collections, shelved and archived. The online
collections shall have an "shelf" button moving the collection in shelved
state. The collection is not visible anymore in library but in archive. There
the collection has "unshelf" and "box" buttons in shelved state, and unbox
only in boxed state. Both unshelf and unbox bring the collection back to the
online state and the library tab. Any change of state must be confirmed.").

THE FOUR ACTS are 07 §7.8 `state` written by its one writer,
`collection_lock.set_state` — what `louise hold collection state <c> <state>`
writes without `--apply` — so a button and the command line follow one rule
and refuse alike (a sister reading its text index, one acquirer a folder:
`collection_lock.why_not_lock`, `why_not_unlock`). A confirmation shows what
the act does from `plan`, which asks the same refusals with nothing written
(`set_state(..., dry_run=True)`).

THE BYTES follow as they do from the command line: the folder's move to and
from the archive root and a box's deleted indexes are the OFFLINE PASS,
`hold collection state <c> <state> --apply` (app/shelf.py), which moves a
manifest and so needs the node stopped (RULE 1). The card and the
confirmation say when one is owed; nothing here moves or deletes a byte.

ONLINE is the state its vector table is in now (RULE 2: the system
determines it): `lazy` where the table is the directory beside it on a node
with a Lance root, `ready` otherwise — so a shelf and an unshelf with nothing
moved between leave it as it was. A folder on the archive root comes back
`ready`, the state of a searched collection.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import collections as collections_mod
from . import shelf
from . import vector_place as vp

ONLINE = "online"
#: the acts offered, by the state a collection leaves from: (act, to)
ACTS: dict[str, tuple[tuple[str, str], ...]] = {
    ONLINE: (("shelf", "shelved"),),
    "shelved": (("unshelf", ONLINE), ("box", "boxed")),
    "boxed": (("unbox", ONLINE),),
}
#: each act's button, as the confirmation's go button names it
GO = {"shelf": "Shelf", "unshelf": "Unshelf", "box": "Box", "unbox": "Unbox"}


class Refused(ValueError):
    """An act not offered from the state the collection is in (400)."""


def held_root() -> Path:
    return collections_mod.louise_root() / "collections"


def side_of(name: str) -> str:
    """`shelved` or `boxed` as its file says, else ONLINE."""
    state = collections_mod.state_in_file(name)
    return state if state in collections_mod.OFFLINE_STATES else ONLINE


def act_of(name: str, to: str) -> str:
    """The act taking `name` to `to` (`shelved`, `boxed` or ONLINE) from the
    state it is in, or Refused naming the acts it has."""
    frm = side_of(name)
    for act, dest in ACTS[frm]:
        if dest == to:
            return act
    offered = ", ".join(a for a, _ in ACTS[frm])
    raise Refused(f"{name} is {frm}: from there it can be {offered}, not taken to {to}")


def online_state(root, name: str) -> str:
    """`ready` or `lazy`: where its vector table is now (module docstring)."""
    if not vp.hot_applies(root) or shelf.where(root, name) == shelf.ARCHIVE:
        return "ready"
    link = vp.table_dir(root, name)
    if not (link.exists() or link.is_symlink()):
        return "ready"
    return "lazy" if vp.tier(link) == vp.LAZY else "ready"


def target_of(root, name: str, to: str) -> str:
    return online_state(root, name) if to == ONLINE else to


def _bytes(top: Path) -> int:
    """The bytes of the files under `top`, links not followed (what
    `shelf.prune` deletes: it unlinks a link and never what it points to)."""
    total = 0
    if not top.is_dir() or top.is_symlink():
        return 0
    for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
        for f in filenames:
            try:
                st = os.lstat(os.path.join(dirpath, f))
            except OSError:
                continue
            if not os.path.islink(os.path.join(dirpath, f)):
                total += st.st_size
    return total


def indexes(root, name: str) -> dict[str, int]:
    """The bytes a box deletes (app/shelf.py `prune`): its own text index
    (`<name>/index`: language groups, catalogue, facets) and the indexes of
    its vector table (each table's `_indices`)."""
    from . import embeddings, spaces
    base = Path(root) / name
    text = _bytes(base / "index")
    lance = 0
    table = base / vp.TABLE_DIR
    if table.is_dir():
        for d in spaces._table_dirs(table):
            lance += _bytes(d / f"{embeddings.TABLE}.lance" / "_indices")
    return {"text": text, "lance": lance}


def pass_command(name: str, state: str) -> str:
    """The offline pass that moves its bytes where its state says."""
    return f"louise hold collection state {name} {state} --apply"


def _pass(name: str, state: str) -> str:
    return f"{pass_command(name, state)}, with the node stopped"


def _folder_out(root, name: str, state: str) -> str:
    """Where the folder goes when it leaves for the archive, in a line."""
    if shelf.archive_root() is None:
        return "This node names no archive root (LOUISE_ARCHIVE_ROOT): its folder stays where it is."
    try:
        p = shelf.plan(root, name, shelf.ARCHIVE)
    except vp.PlaceError as e:
        return f"Its folder cannot go to the archive root now: {e}."
    if p.get("nothing"):
        return "Its folder is already on the archive root."
    line = (f"Its folder, {vp._human(p['bytes'])}, moves to the archive root ({p['to']['path']}) at the "
            f"offline pass ({_pass(name, state)}); {vp._human(p['room']['free'])} free there.")
    return line + (f" {p['refusal']}" if p.get("refusal") else "")


def _folder_back(root, name: str, state: str) -> str | None:
    """Where the folder is when it comes back online, in a line, or None:
    on the data pool, where it belongs."""
    begun = shelf.begun(root, name)
    if begun:
        return (f"A move of its folder to the {begun.get('to')} began {begun.get('began')}: the offline pass "
                f"({_pass(name, state)}) finishes it.")
    if shelf.where(root, name) != shelf.ARCHIVE:
        return None
    return (f"Its folder is on the archive root ({vp.physical(Path(root) / name)}): it is searched from there "
            f"until the offline pass ({_pass(name, state)}) brings it back to the data pool.")


def plan(root, name: str, to: str) -> dict[str, Any]:
    """What the act taking `name` to `to` does, in plain words, for its
    confirmation — nothing written. `refusal`: why it would be refused now
    (the lock's own refusals, asked by the file's writer)."""
    from . import collection_lock, display_names
    act = act_of(name, to)
    state = target_of(root, name, to)
    try:
        collection_lock.set_state(name, state, dry_run=True)
        refusal = None
    except collection_lock.LockRefused as e:
        refusal = str(e)
    lines: list[str] = []
    if act == "shelf":
        lines.append("It goes offline: nobody searches it, the admin included; nothing is fetched or "
                     "processed for it and its models are not loaded for it. It still seeds. It leaves "
                     "the Library for the Archive.")
        lines.append(_folder_out(root, name, state))
    elif act == "box":
        ix = indexes(root, name)
        total = ix["text"] + ix["lance"]
        if total:
            lines.append(f"Its indexes are DELETED, {vp._human(total)}: its text index "
                         f"({vp._human(ix['text'])}: language groups, catalogue, facets) and the indexes of "
                         f"its vector table ({vp._human(ix['lance'])}). Its records, its vectors and its "
                         f"corpus are kept.")
            lines.append("The worker builds them again when it comes back online, which takes long for a "
                         "large collection (PubMed's text index: days); meanwhile its searches miss what "
                         "is not rebuilt.")
            lines.append(f"They are deleted at the offline pass ({_pass(name, state)}), before its folder "
                         f"moves, so what is deleted is never copied.")
        else:
            lines.append("It holds no index to delete: its records, its vectors and its corpus are kept.")
        lines.append(_folder_out(root, name, state))
    else:
        lines.append(f"It comes back online ({state}): searched, fetched for and processed from the worker's "
                     f"next round, and back in the Library.")
        if act == "unbox":
            ix = indexes(root, name)
            if ix["text"] or ix["lance"]:
                lines.append("Its indexes were never deleted (the offline pass did not run): nothing is "
                             "rebuilt.")
            else:
                lines.append("Its indexes were deleted when it was boxed: the worker builds them again, which "
                             "takes long for a large collection; meanwhile its searches miss what is not "
                             "rebuilt.")
        back = _folder_back(root, name, state)
        if back:
            lines.append(back)
        if collections_mod.has_lock(name):
            lines.append("It is locked as well: it goes to the Library's locked cards, kept as it is.")
    return {"collection": name, "act": act, "from": side_of(name), "to": state,
            "title": f"{GO[act]} {display_names.label(name)}?", "lines": [x for x in lines if x],
            "go": GO[act], "refusal": refusal}


def apply(root, name: str, to: str) -> dict[str, Any]:
    """The act taking `name` to `to`, written: `collection_lock.set_state`
    (LockRefused, nothing written, as from the command line)."""
    from . import collection_lock
    act = act_of(name, to)
    state = target_of(root, name, to)
    out = collection_lock.set_state(name, state)
    owed = (state in collections_mod.OFFLINE_STATES and shelf.archive_root() is not None
            and shelf.where(root, name) != shelf.ARCHIVE) or (
        state not in collections_mod.OFFLINE_STATES and _folder_back(root, name, state) is not None) or (
        state == "boxed" and any(indexes(root, name).values()))
    said = {"shelf": "shelved — offline, in the Archive",
            "box": "boxed — offline, in the Archive",
            "unshelf": f"back online ({state}), in the Library",
            "unbox": f"back online ({state}), in the Library"}[act]
    return {**out, "act": act,
            "says": f"{name}: {said}" + (f"; the offline pass is owed ({_pass(name, state)})" if owed else "")}


def cards(root=None) -> list[dict[str, Any]]:
    """The Archive tab: one card per offline collection held here, with what
    the offline pass still owes it and the acts it has."""
    root = Path(root) if root is not None else held_root()
    out: list[dict[str, Any]] = []
    archive = shelf.archive_root()
    for c in collections_mod.load_offline():
        name, state = c.name, c.state
        where = shelf.where(root, name)
        begun = shelf.begun(root, name)
        owed: list[str] = []
        if begun:
            owed.append(f"a move of its folder to the {begun.get('to')}, begun {begun.get('began')}, to finish")
        elif archive is not None and where != shelf.ARCHIVE:
            owed.append("its folder to move to the archive root")
        if state == "boxed":
            ix = indexes(root, name)
            if ix["text"] or ix["lance"]:
                owed.append(f"its indexes to delete, {vp._human(ix['text'] + ix['lance'])}")
        out.append({"name": name, "source": getattr(c, "source", None), "state": state,
                    "locked": collections_mod.has_lock(name),
                    "annotations": collections_mod.is_annotations(c),
                    "where": "the archive root" if where == shelf.ARCHIVE else "the data pool",
                    "owed": owed, "pass": pass_command(name, state) if owed else None,
                    "acts": [{"act": a, "to": t, "label": GO[a]} for a, t in ACTS[state]]})
    return out
