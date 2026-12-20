"""THE PARSE, ONCE PER CORPUS ON THE NODE (operator, 2026-12-20: "le sorelle
condividono tutto il materiale che possono condividere, e se ci sono lavori in
corso da fare, questo viene fatto una sola volta"; 02 §2.7; CLAUDE.md).

Who parses, and who copies the parse, among the collections held here.
Sharing a text index is not needed for this (W3 of
docs/notes/sisters-share-the-work.md): two collections that read one corpus
with one parser parse every record alike, whatever their layers, their
encoders or their indexes.

THE PARSE KEY decides it: the record's lineage, with no index or space
input — plugin, origin, platform image, parser, cleaning, slicing, the
validity declaration and the dated run held. It has neither the layers nor
`update`, the slices held or the names (those decide the index or which
documents are held, never how one is parsed). Each document is still copied
only where the source holds the SAME record version (`text_index.same_record`):
the key says that the parse of one record is the same, the row says that the
record is.

THE WRITER: the sister that parses for the group. A collection that reads a
sister's text index has that sister as its writer (the index's writer parses
already). Otherwise it is the first by name of the group's members that are
not paused and do not read a sister's index. A paused writer leaves the
parse to the next one, so a sister is never left waiting on a pause. When the
pause ends, the writer's own copy round takes back what her sister parsed
meanwhile: every member copies from every other before parsing
(`worker_rdf.copy_round`).

THE SISTERS OF AN UPDATE (W6 of docs/notes/sisters-share-the-work.md):
`update_group`. While an update runs, each sister moves to the new run on her
own pass, so the run held is what differs between them for a while: the
update's group is keyed on the LINEAGE (the parse key without the run held),
and each records build takes the sisters' records only where they were read
in the very run it builds (app/hold/update.py `_records_from`). Its writer is
chosen as the parse's, among the sisters whose update runs (not frozen, not
paused by the operator, acquiring, updated by the pass); the update keeper's
own pause is how her locked steps run and leaves her the writer.

Standardized alternative: none fits a node-local choice of one worker among
peers that share an input; this is a deterministic leader by name, the
simplest form of a leader election (no election is needed: one process
decides it for all).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: how long a group stays cached (the collections' files and pauses change rarely)
GROUP_TTL_S = 10.0

#: the identity fields that decide how a record is parsed
PARSE_FIELDS = ("plugin", "origin", "platform_image", "parser", "cleaning_version", "slicing",
                "validity", "run")
#: the parse key without the run held: an update's sisters (`update_group`)
LINEAGE_FIELDS = tuple(f for f in PARSE_FIELDS if f != "run")


@dataclass(frozen=True)
class Group:
    #: the sister that parses for the group, by name; None when alone
    writer: str | None = None
    #: the other members' manifests, the writer's first: where a parse is copied from
    sources: tuple[Path, ...] = ()
    #: their names, in the same order
    names: tuple[str, ...] = ()
    #: this collection reads a sister's text index (no group deletes are hers)
    index_reader: bool = False

    @property
    def alone(self) -> bool:
        return not self.sources


ALONE = Group()

_cache: dict[str, tuple[float, Group]] = {}
_lock = threading.Lock()


def invalidate() -> None:
    with _lock:
        _cache.clear()
        _snap.clear()


def parse_key(collection, fields: tuple[str, ...] = PARSE_FIELDS) -> str | None:
    """BLAKE2b-128 over what decides a record's parse, or None when no Codex
    says it (a test's, an annotations collection: nothing to share).
    `fields`: LINEAGE_FIELDS for the key of an update's sisters."""
    from . import text_index
    body = text_index._identity_body(collection)
    if body is None:
        return None
    return text_index._digest({k: body.get(k) for k in fields})


def lineage_key(collection) -> str | None:
    """The parse key without the run held (`update_group`)."""
    return parse_key(collection, LINEAGE_FIELDS)


def _reads_index(c) -> bool:
    """`c` reads a sister's text index (a writer is chosen among the others
    first: the index's writer parses already)."""
    from . import text_index
    try:
        ro = text_index.role(c)
    except Exception:   # noqa: BLE001
        return False
    return bool(ro.reader and not ro.withheld)


def _first_writer(members, off: set[str]) -> str | None:
    """THE WRITER, deterministic: the first by name of the members that are
    not `off` and do not read a sister's index (those after)."""
    free = sorted((_reads_index(c), c.name) for c in members if c.name not in off)
    return free[0][1] if free else None


def _held() -> list:
    from ..engines import collections
    return list(collections.load_all(skip_unreadable=True)[0])


def _paused() -> set[str]:
    from ..store import node_state
    try:
        return node_state.paused_collections()
    except Exception:   # noqa: BLE001 — unreadable: nobody is taken for paused
        return set()


#: (when, the held collections with their parse keys, the paused names): ONE
#: listing a TTL for every collection's group — a round asks each collection's
#: group, and a listing reads every collection's file
_snap: list = []


def _snapshot() -> tuple[list[tuple[Any, str | None]], set[str]]:
    now = time.monotonic()
    with _lock:
        if _snap and now - _snap[0] < GROUP_TTL_S:
            return _snap[1], _snap[2]
    held = [(c, parse_key(c)) for c in _held()]
    paused = _paused()
    with _lock:
        _snap[:] = [now, held, paused]
    return held, paused


def _compute(collection, held: list | None = None, paused: set[str] | None = None) -> Group:
    from . import text_index
    name = collection.name
    r = text_index.role(collection)
    reads_index = bool(r.reader and not r.withheld and r.writer_manifest is not None)
    key = parse_key(collection)
    sisters = []
    if key is not None:
        if held is None:
            keyed, snap_paused = _snapshot()
            paused = snap_paused if paused is None else paused
        else:
            keyed = [(s, parse_key(s)) for s in held]
        sisters = [s for s, k in keyed if s.name != name and k == key]
    if reads_index and not any(s.name == r.writer for s in sisters):
        # her index writer is her sister by a stronger identity, held or not
        # in this listing (a test's): the writer is the index's
        return Group(writer=r.writer, sources=(Path(r.writer_manifest),), names=(r.writer,),
                     index_reader=True)
    if not sisters:
        return ALONE
    members = [collection, *sisters]

    if reads_index:
        writer = r.writer
    else:
        paused = _paused() if paused is None else paused
        writer = _first_writer(members, paused)
    order = sorted(sisters, key=lambda s: (s.name != writer, s.name))
    return Group(writer=writer, sources=tuple(Path(s.manifest_path) for s in order),
                 names=tuple(s.name for s in order), index_reader=reads_index)


def group(collection) -> Group:
    """`collection`'s parse group, cached GROUP_TTL_S by its manifest (a
    path, never a name). A doubt is ALONE: she parses on her own."""
    key = str(getattr(collection, "manifest_path", "") or "")
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] < GROUP_TTL_S:
            return hit[1]
    try:
        g = _compute(collection)
    except Exception:   # noqa: BLE001 — a doubt parses on her own
        g = ALONE
    with _lock:
        _cache[key] = (now, g)
    return g


def copies(collection) -> bool:
    """Her rdf stage copies a sister's parse and never parses: a group
    whose writer is someone else."""
    g = group(collection)
    return not g.alone and g.writer is not None and g.writer != collection.name


def sisters(collection) -> list:
    """The other members of her parse group held here, as collections, in
    the group's order (the writer first): where a maintainer pass looks for
    what a sister already computed (app/hold/maintain_share.py). A member
    this listing does not hold (an index writer a test names) is left out."""
    g = group(collection)
    if g.alone:
        return []
    try:
        held, _paused_now = _snapshot()
    except Exception:   # noqa: BLE001 — a doubt: no sister to read
        return []
    by = {c.name: c for c, _k in held}
    return [by[n] for n in g.names if n in by]


def describe(collection) -> dict[str, Any]:
    """What `hold collection show` and the tests read."""
    g = group(collection)
    return {"writer": g.writer, "sisters": list(g.names), "copies": copies(collection),
            "index_reader": g.index_reader}


# ---- the sisters of an update (W6) -----------------------------------------

def _update_off(c) -> str | None:
    """Why `c`'s update does not run now, in words, or None: frozen (07
    §7.3: only its updates stop), paused by the operator (the update
    keeper's own pause is how her locked steps run, and ends nothing),
    acquisition off, a copy held from peers, or not updated by the pass.
    A store that cannot be read takes no one off."""
    from ..store import node_state
    from . import update
    if getattr(c, "source", "origin") == "shard":
        return "a copy held from peers"
    if not getattr(c, "acquire_enabled", True):
        return "its file turned acquisition off"
    codex = getattr(c, "codex", None)
    if codex is None or update.not_updated(codex) is not None:
        return "not updated by the pass"
    try:
        if c.name in node_state.frozen_collections():
            return "frozen"
        pause = node_state.pause_of(c.name)
    except Exception:   # noqa: BLE001 — unreadable: nobody is taken off
        return None
    if pause is not None and update.KEEPER_PAUSE_BY not in str(pause.get("by") or ""):
        return f'paused by "{pause.get("by") or "unnamed"}"'
    return None


def update_group(collection, held: list | None = None) -> Group:
    """`collection`'s sisters for an UPDATE (module docstring): the held
    collections with her lineage key, the writer — chosen as the parse's,
    among those whose update runs — first. ALONE where she has none, or on
    any doubt (she then builds her own, as before)."""
    try:
        key = lineage_key(collection)
        if key is None:
            return ALONE
        held = _held() if held is None else held
        sisters = [s for s in held if s.name != collection.name and lineage_key(s) == key]
        if not sisters:
            return ALONE
        off = {c.name for c in [collection, *sisters] if _update_off(c) is not None}
        off.discard(collection.name)        # she runs her update now
        writer = _first_writer([collection, *sisters], off)
    except Exception:   # noqa: BLE001 — a doubt builds her own
        return ALONE
    order = sorted(sisters, key=lambda s: (s.name != writer, s.name))
    return Group(writer=writer, sources=tuple(Path(s.manifest_path) for s in order),
                 names=tuple(s.name for s in order))
