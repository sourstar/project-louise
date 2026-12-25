"""A LOCKED collection (operator, 2026-11-27; 07 §7.8 `locked`;
docs/notes/collection-lock.md).

The operator, verbatim: "add a "lock" checkbox per collection, with it the
collection is not searchable or shareable, no processing or fetching. It
simply stays frozen as it is. Its embedders/reranker are not loaded (unless
there are other collections using them). It is to keep an unused collection
for whatever reason. It can only be renamed, exported or removed."

THE ONE RULE: `locked = true` in the collection's file is desired state
(invariant 10), and `collections.load_all` refuses a locked file as it
refuses one that names no encoder. Every reader of that listing — the
worker's rounds, a search, sharing, the model keeper — leaves it out by that
one line, and a reader added tomorrow does too; `collections.load_locked`
lists what is held so, for the Library's card and "does this node hold it".

This module is the lock's two writes and the refusals around them:

  * `lock` refuses a collection whose text index a sister READS
    (docs/notes/sister-shared-index.md): the writer locked, her index stops
    following her records, and her text leg misses what she takes in. She
    is unshared first (`hold collection unshare <sister>`), or locked too.
  * `refusal(name, what)` is what every other act on a locked collection
    says — a command (`louise.py`), a value set in its file
    (`collection_file.set_values`) — and None where the act is allowed.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..engines import collections as collections_mod

#: what a locked collection still allows, by what it is (operator: "It can
#: only be renamed, exported or removed"), the lock's own two writes, and its
#: state (07 §7.8 `state`: an offline collection is kept the same way)
ALLOWED = ("rename", "export", "remove", "lock", "unlock", "state", "read")


class LockRefused(ValueError):
    """The lock could not be taken, or an act refused on a locked collection.
    Nothing was written (07 §7.7: exit 2)."""


def refusal(name: str, what: str) -> str | None:
    """Why `what` — a few words naming the act — may not be done to `name`
    now, or None: it is not locked."""
    if not collections_mod.is_locked(name):
        return None
    state = collections_mod.state_in_file(name)
    if state in collections_mod.OFFLINE_STATES and not collections_mod.has_lock(name):
        return (f"{name} is offline ({state}), so it is not {what}: an offline collection is kept as "
                f"it is and can only be renamed, exported or removed. Run `louise hold collection "
                f"state {name} ready` (or lazy) first")
    return (f"{name} is locked, so it is not {what}: a locked collection is kept as it is and "
            f"can only be renamed, exported or removed. Untick its lock box in the Library, or "
            f"run `louise hold collection unlock {name}`, first")


def act_of(c) -> tuple[str, str]:
    """How a refusal names keeping `c`: ("Locked", "lock X as well"), or
    ("Offline", "take X offline as well")."""
    if collections_mod.is_offline_collection(c) and not getattr(c, "locked", False):
        return "Offline", "take {who} offline as well"
    return "Locked", "lock {who} as well"


def _held_root() -> Path:
    return collections_mod.louise_root() / "collections"


def sisters_reading(name: str, root: Path | None = None) -> list[str]:
    """The held collections that read `name`'s own text index and are not
    locked themselves, by name."""
    from . import text_index
    root = Path(root) if root is not None else _held_root()
    try:
        readers = text_index.readers(root, name)
    except OSError:
        return []
    return [r for r in readers if r != name and not collections_mod.is_locked(r)]


def sisters_fetched_for(name: str) -> list[str]:
    """The served collections that read the origin folder `name` fetches and
    do not fetch it themselves — the one acquirer a folder
    (`collections._one_acquirer`), whichever of them the rule or a file
    made it: locked, `name` would stop fetching for them, and nothing would
    say why. Its folder by physical identity, never a name."""
    try:
        served = collections_mod.load_all(skip_unreadable=True)[0]
    except Exception:                                   # noqa: BLE001 — another file's fault
        return []
    me = next((c for c in served if c.name == name), None)
    if me is None or not getattr(me, "acquire_enabled", False):
        return []
    return [c.name for c in served if c.name != name and not getattr(c, "acquire_enabled", False)
            and collections_mod._same_folder(c.corpus_dir, me.corpus_dir)]


def why_not_lock(name: str, root: Path | None = None, *,
                 act: tuple[str, str] = ("Locked", "lock {who} as well")) -> str | None:
    """Why `name` may not be KEPT now — locked, or taken offline (`act`
    names which, `act_of`) — for keeping it must change nothing for a
    collection still served; or None."""
    kept_as, also = act
    offline = kept_as == "Offline"
    readers = sisters_reading(name, root)
    if offline and len(readers) == 1:
        # HANDED OVER AT SHELVING (operator, 2026-12-25, "A"; architecture's
        # verdict the same day): her index is renamed to her by the worker's
        # mover before the folder moves (app/hold/shelf_mover.py `_hand_index`),
        # and she writes it from then on. A LOCK keeps the refusal below: it
        # does not take the writer away (architecture, (b)). Two readers are
        # refused, as a forget refuses them: one would be left with no writer
        readers = []
    if readers:
        who = ", ".join(readers)
        return (f"{name}'s text index is read by {who} (one index for sisters with the same "
                f"documents, docs/notes/sister-shared-index.md). {kept_as}, {name} would stop indexing "
                f"for {'them' if len(readers) > 1 else 'her'} too, and the text leg would miss every "
                f"document taken in {'after the lock' if kept_as == 'Locked' else 'while it is offline'}. "
                f"`louise hold collection unshare {readers[0]}` first "
                f"(an index of her own, built again by the worker), or {also.format(who=who)}")
    fetched = sisters_fetched_for(name)
    if fetched and offline and _fetch_taken_over(name):
        # an offline ancestor no longer holds her folder (`collections._one_acquirer`):
        # a served sister stating no `acquire_enabled` fetches it meanwhile
        fetched = []
    if fetched:
        who = ", ".join(fetched)
        return (f"{name} fetches the origin folder {who} {'read' if len(fetched) > 1 else 'reads'} "
                f"(one acquirer a folder, 02 §2.7). {kept_as}, {name} would stop fetching for "
                f"{'them' if len(fetched) > 1 else 'her'} too. {_first_up(also.format(who=who))}")
    return None


def _fetch_taken_over(name: str) -> bool:
    """With `name` offline, does a served sister of its origin folder fetch
    it — the one-acquirer rule judged again with `name` out? Refused
    otherwise: a folder is never left to nobody (a sister whose file states
    `acquire_enabled = false`)."""
    import dataclasses
    try:
        served = collections_mod.load_all(skip_unreadable=True)[0]
        me = next((c for c in served if c.name == name), None)
        if me is None:
            return False
        out = dataclasses.replace(me, state="shelved")
        judged = collections_mod._one_acquirer(
            [*(c for c in served if c.name != name), *collections_mod.load_locked(), out])
    except Exception:                                   # noqa: BLE001 — unsure: refused, as before
        return False
    return any(c.name != name and not collections_mod.kept(c) and getattr(c, "acquire_enabled", False)
               and collections_mod._same_folder(c.corpus_dir, me.corpus_dir) for c in judged)


def _first_up(text: str) -> str:
    return text[:1].upper() + text[1:]


def why_not_unlock(name: str, root: Path | None = None, *, after=None) -> str | None:
    """Why `name` may not be served again now — unlocked, or brought online
    (`after`: the collection as it would be) — since served it would read an
    index or an origin folder a kept collection keeps; or None."""
    writer = index_writer(name, root)
    if writer is not None and collections_mod.is_locked(writer):
        # served, she would search an index nobody writes: the worker's settle
        # withholds her text leg (text_index.settle), and the reason stays in
        # her placement until the next boot
        how = _serve_again(writer)
        return (f"{name} reads {writer}'s text index, and {writer} is kept as it is: {how} "
                f"first, then {name}")
    me = collections_mod.locked_by_name(name)
    if me is not None:
        import dataclasses
        try:
            served_me = after if after is not None else dataclasses.replace(me, locked=False)
            held = [*collections_mod.load_all(skip_unreadable=True)[0],
                    *(c for c in collections_mod.load_locked() if c.name != name),
                    served_me]
            judged = collections_mod._one_acquirer(held)
            after = next(c for c in judged if c.name == name)
        except Exception:                               # noqa: BLE001 — unsure: the file says it
            judged, after = [], None
        if after is not None and not getattr(after, "acquire_enabled", False):
            # served, she would fetch nothing: the folder's acquirer, AS THE
            # ONE-ACQUIRER RULE JUDGES IT (never a file's raw value — a sister
            # stating nothing reads true there), is one that is locked
            by = next((c.name for c in judged
                       if c.name != name and collections_mod.kept(c)
                       and getattr(c, "acquire_enabled", False)
                       and collections_mod._same_folder(c.corpus_dir, after.corpus_dir)), None)
            if by:
                return (f"{name} reads {by}'s origin folder, which {by} fetches, and {by} is kept as "
                        f"it is: {_serve_again(by)} first, then {name}")
    return None


def _serve_again(name: str) -> str:
    """The act that serves kept collection `name` again, in a command's words."""
    if collections_mod.state_in_file(name) in collections_mod.OFFLINE_STATES \
            and not collections_mod.has_lock(name):
        return f"bring {name} online (`louise hold collection state {name} ready`)"
    return f"unlock {name}"


def lock(name: str) -> dict[str, Any]:
    """Lock collection `name`: its file says `locked = true`. The worker lets
    it go at its next round (its current unit finished and committed,
    invariant 2), a search and sharing leave it out at once, the keeper
    unloads what only it used. LockRefused, nothing written, where the lock
    would change something for a collection still served (`why_not_lock`,
    asked by the file's writer, so `--set locked=true` asks it too)."""
    from ..engines import collection_file
    if collections_mod.has_lock(name):
        return {"collection": name, "locked": True, "says": f"{name} was already locked"}
    try:
        written = collection_file.set_values(name, {"locked": "true"})
    except collection_file.SetRefused as e:
        raise LockRefused(str(e)) from None
    return {"collection": name, "locked": True, "file": written["file"],
            "says": collections_mod.locked_says(name)}


def index_writer(name: str, root: Path | None = None) -> str | None:
    """The sister whose text index `name` reads, or None: her own."""
    from . import text_index
    root = Path(root) if root is not None else _held_root()
    try:
        rel = (text_index.placement(root, name) or {}).get("dir") or ""
    except (OSError, ValueError):
        return None
    parts = Path(rel).parts
    w = parts[0] if len(parts) == 2 and parts[1] == "index" else None
    return w if w and w != name else None


def unlock(name: str) -> dict[str, Any]:
    """Unlock collection `name`: the line removed from its file. Served again
    at the worker's next round, as at a boot — its statements are kept, so a
    run already gated is not gated again. LockRefused where it would read
    what a locked collection keeps (`why_not_unlock`)."""
    from ..engines import collection_file
    if not collections_mod.config_toml_path(name).is_file():
        raise LockRefused(f"{name}: no such collection on this node "
                          f"({collections_mod.config_toml_path(name)} does not exist)")
    if not collections_mod.has_lock(name):
        return {"collection": name, "locked": False, "says": f"{name} was not locked"}
    try:
        written = collection_file.set_values(name, {"locked": "false"})
    except collection_file.SetRefused as e:
        raise LockRefused(str(e)) from None
    if collections_mod.is_locked(name):
        return {"collection": name, "locked": False, "file": written["file"],
                "says": f"{name} is unlocked, and still offline: {collections_mod.locked_says(name)}"}
    return {"collection": name, "locked": False, "file": written["file"],
            "says": f"{name} is served again from the worker's next round: searched, shared as "
                    f"its file says, fetched for and processed, its models loaded when it needs them"}


def set_state(name: str, state: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Collection `name`'s 07 §7.8 `state` (operator, 2026-11-29;
    docs/notes/collection-states.md): `ready` or `lazy`, online; `shelved`
    or `boxed`, offline — the worker lets it go at its next round as for a
    lock (its unit committed first, invariant 2), a search leaves it out at
    once, the keeper unloads what only it used, and it still seeds. The
    bytes do not move yet (the note's §5, steps 2–4). LockRefused, nothing
    written, where it would change something for a collection still served
    (`why_not_lock`, `why_not_unlock`: the file's writer asks them).
    `dry_run`: the same refusals asked, nothing written (a confirmation's
    preview, app/hold/archive.py)."""
    from ..engines import collection_file
    if not collections_mod.config_toml_path(name).is_file():
        raise LockRefused(f"{name}: no such collection on this node "
                          f"({collections_mod.config_toml_path(name)} does not exist)")
    if state not in collections_mod.STATES:
        raise LockRefused(f"state is one of {', '.join(collections_mod.STATES)} (07 §7.8), got {state!r}")
    if collections_mod.state_in_file(name) == state:
        return {"collection": name, "state": state, "says": f"{name} was already {state}"}
    try:
        written = collection_file.set_values(name, {"state": state}, dry_run=dry_run)
    except collection_file.SetRefused as e:
        raise LockRefused(str(e)) from None
    if dry_run:
        return {"collection": name, "state": state, "dry_run": True}
    if collections_mod.is_locked(name):
        says = collections_mod.locked_says(name)
    else:
        says = (f"{name} is {state}, online: searched, shared as its file says, fetched for and "
                f"processed from the worker's next round")
    return {"collection": name, "state": state, "file": written["file"], "says": says}
