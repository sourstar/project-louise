"""Snapshots — a collection's records at one cutoff, content-addressed.
docs/02-collections.md §2.2; docs/09-formats.md §9.4 fixes the bytes.

A snapshot's *id* is computable from the Codex and a clock ("2026-09",
"2026-W36"); its *hash* is computable from its content. Two honest peers
that build the same period produce the same hash. Pure functions, no I/O.

The snapshot is RECORDS ONLY: no field of it depends on vectors, on centres
or on coverage (02 §2.2). `chunks` and `chunks_root` are here because both
are functions of the records and the Codex's layers — the same reason they
are not in a member that depends on an encoder.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

from .codex import SNAPSHOT_ID_FORM, canonical_json, digest, CodexError

SNAPSHOT_KIND = "louise-snapshot"
#: 09 §9.4: "version 1 is this object without `figures`. A platform writing
#: this document's format writes 2 for every collection, with `figures: []`
#: where there are none; snapshots already written stay 1, and a chain
#: links by `previous` hash rather than by version, so nothing is
#: re-issued." So: 2 is written, 1 and 2 are both read.
SNAPSHOT_VERSION = 2
SNAPSHOT_VERSIONS_READ = (1, 2)
SIG_KIND = "louise-snapshot-sig"


@dataclass(frozen=True)
class Shard:
    """One record shard, as 09 §9.4's shard entry."""
    slice: str                 # "year=1975-1979"
    n: int                     # shard number within the slice, from 1
    root: str                  # BitTorrent v2 pieces root of the stored file
    records_root: str          # SHA-256 over the content_hash digests, in record order
    first_id: str              # the native_id of the first record
    last_id: str               # …and of the last
    records: int
    chunks: int                # chunks over all its records under the Codex's layers
    chunks_root: str           # §9.4: over each chunk's id and the hash of its text
    tokens: int                # chunks × space.ctx — the upper bound §4.5 uses
    bytes: int                 # size of the stored file
    toolchain: str = "own"     # "own" | "mother" (a daughter's inherited shards)
    #: the zstd that compressed the file (09 §9.4, `records.WRITER`); ""
    #: — the key absent — in snapshots written before 2026-10-12
    writer: str = ""
    #: NOT IN THE ENTRY (09 §9.4 carries no such key): the record parts'
    #: container, the Codex's `slicing.container` (version 9, 09 §9.5), which
    #: decides the part's suffix and so its member name. Set by whoever
    #: builds the entry from a Codex, and by `load` from the `codex.json`
    #: beside the snapshot; "jsonl" for every Codex below version 9.
    container: str = field(default="jsonl", compare=False)

    @property
    def path(self) -> str:
        from . import shard as shard_mod
        return shard_mod.shard_path(self.slice, self.n, container=self.container)

    def to_dict(self) -> dict[str, Any]:
        out = {"slice": self.slice, "n": self.n, "root": self.root,
               "records_root": self.records_root, "first_id": self.first_id,
               "last_id": self.last_id, "records": self.records,
               "chunks": self.chunks, "chunks_root": self.chunks_root,
               "tokens": self.tokens, "bytes": self.bytes,
               "toolchain": self.toolchain}
        if self.writer:
            out["writer"] = self.writer
        return out


@dataclass(frozen=True)
class RelationShard:
    """One relations shard (09 §9.14): `slice`, `n`, `root`, `edges`,
    `bytes`. It sits beside the record shard of the same slice and number."""
    slice: str
    n: int
    root: str
    edges: int
    bytes: int

    @property
    def path(self) -> str:
        return f"relations/{self.slice}/{self.n:05d}.jsonl.zst"

    def to_dict(self) -> dict[str, Any]:
        return {"slice": self.slice, "n": self.n, "root": self.root,
                "edges": self.edges, "bytes": self.bytes}


@dataclass(frozen=True)
class FiguresShard:
    """One figures container (09 §9.4, §9.5): `slice`, `n`, `root`,
    `figures`, `bytes`. It sits beside the record shard of the same slice
    and number and holds every plate that shard's records name.

    NO digest over the figure hashes. They are on the record lines, whose
    shard `root` this same snapshot fixes and a certifier already signs; a
    second digest over them would be a second answer to a question that
    has one.
    """
    slice: str
    n: int
    root: str
    figures: int               # DISTINCT plates stored, not appearances
    bytes: int

    @property
    def path(self) -> str:
        return f"figures/{self.slice}/{self.n:05d}.fig.zst"

    def to_dict(self) -> dict[str, Any]:
        return {"slice": self.slice, "n": self.n, "root": self.root,
                "figures": self.figures, "bytes": self.bytes}


@dataclass(frozen=True)
class Tombstone:
    """A uid no longer present, with the reason (09 §9.4). `"retracted"` —
    the origin says the record should not have existed; `"withdrawn"` — the
    origin no longer supplies it; `"pruned"` — the origin still supplies it,
    and a pruning rule the collection's guidelines write now leaves it out
    (operator, 2026-12-18)."""
    uid: str
    reason: str                # "retracted" | "withdrawn" | "pruned"

    def to_dict(self) -> dict[str, Any]:
        return {"uid": self.uid, "reason": self.reason}


REASONS = ("retracted", "withdrawn", "pruned")


@dataclass(frozen=True)
class Delta:
    """What changed since `previous`, BY CONTENT HASH — never by the origin's
    own revision fields, and never because a parser changed (02 §2.7: that is
    a daughter or a corrective sister, not a delta)."""
    added: tuple[str, ...]              # record uids new in this snapshot
    changed: tuple[str, ...]            # uids whose content_hash differs
    tombstoned: tuple[Tombstone, ...]   # uids no longer present, with a reason

    def to_dict(self) -> dict[str, Any]:
        return {"added": sorted(self.added), "changed": sorted(self.changed),
                "tombstoned": [t.to_dict() for t in
                               sorted(self.tombstoned, key=lambda t: t.uid)]}


class LazyDelta:
    """A loaded snapshot's `delta`, read from its file only when asked.

    A first snapshot's delta lists every record as added — pubmed's 2026-08
    names 39,994,988 uids, 709 MB of JSON and about 4.3 GB as Python strings
    — and nearly every reader (the checks, the seeder, search, the worker's
    every evaluation of the copy) needs its shards and never its delta.
    Loaded whole, every one of them paid the 4.3 GB (measured on the node,
    2026-10-08). The file is immutable once written (02 §2.2), so where the
    delta sits in it is enough; the first access parses that span alone."""

    __slots__ = ("_path", "_start", "_end", "_delta")

    def __init__(self, path, start: int, end: int) -> None:
        self._path, self._start, self._end, self._delta = path, start, end, None

    def _load(self) -> "Delta":
        if self._delta is None:
            import json
            with open(self._path, "rb") as f:
                f.seek(self._start)
                d = json.loads(f.read(self._end - self._start))
            self._delta = Delta(tuple(d["added"]), tuple(d["changed"]),
                                tuple(Tombstone(**t) for t in d["tombstoned"]))
        return self._delta

    
    @property
    def added(self) -> tuple[str, ...]:
        return self._load().added

    
    @property
    def changed(self) -> tuple[str, ...]:
        return self._load().changed

    
    @property
    def tombstoned(self) -> tuple["Tombstone", ...]:
        return self._load().tombstoned

    def to_dict(self) -> dict[str, Any]:
        return self._load().to_dict()

    def __eq__(self, other) -> bool:
        return self._load() == (other._load() if isinstance(other, LazyDelta) else other)

    def __hash__(self) -> int:
        return hash(self._load())

    def __repr__(self) -> str:
        return f"LazyDelta({self._path!s}, {self._end - self._start} bytes)"

    def fresh(self) -> "LazyDelta":
        """The same span, not read yet: what a caller holding a SHARED
        snapshot gets, so a delta it reads is its own and leaves with it
        (app/share/seeder.py `current_snapshot`)."""
        return LazyDelta(self._path, self._start, self._end)


@dataclass(frozen=True)
class Snapshot:
    collection_id: str
    snapshot_id: str                    # "YYYY-MM" or "YYYY-Www", by the cadence
    previous: str | None                # hash of the prior snapshot; None on the first
    shards: tuple[Shard, ...]
    delta: Delta
    relations: tuple[RelationShard, ...] = ()
    figures: tuple[FiguresShard, ...] = ()
    files: dict[str, Any] = field(default_factory=dict)
    #: THE VERSION THIS SNAPSHOT WAS WRITTEN AT, not the one this build
    #: writes. 09 §9.4: "snapshots already written stay 1, and a chain
    #: links by `previous` hash rather than by version, so nothing is
    #: re-issued". A Snapshot is content-addressed — `hash` is over
    #: `canonical()` — so re-serialising a loaded v1 document at v2 gives
    #: it a hash its own file does not have, which invalidates every
    #: signature over it and breaks every `previous` link to it.
    #:
    #: Caught on pubmed the day the version moved: the sidecar covered
    #: sha256:3bfe1d1d… (the file's real bytes, version 1, no `figures`
    #: key) and the loaded object hashed to sha256:47df84a7…. The
    #: `signature` check was right and the loader was wrong.
    version: int = SNAPSHOT_VERSION
    #: 09 §9.4 `origin_run` (*amended 2026-11-17*, operator: B): for an origin
    #: of dated dumps, the run this snapshot's records were built from
    #: (Wikimedia's "20261101"). OPTIONAL AND ADDITIVE, within version 2: the
    #: key is written only where there is a run, absent everywhere else —
    #: never null, a third shape — and a snapshot made before the field reads
    #: the Codex's `files` run (app/hold/origin_run.py)
    origin_run: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out = {
            "kind": SNAPSHOT_KIND, "version": self.version,
            "collection_id": self.collection_id,
            "snapshot_id": self.snapshot_id,
            "previous": self.previous,
            "shards": [s.to_dict() for s in
                       sorted(self.shards, key=lambda s: (s.slice.encode(), s.n))],
            "relations": [r.to_dict() for r in
                          sorted(self.relations, key=lambda r: (r.slice.encode(), r.n))],
            "files": self.files,
            "delta": self.delta.to_dict(),
        }
        if self.origin_run is not None:
            out["origin_run"] = _checked_run(self.origin_run, self.snapshot_id)
        if self.version >= 2:
            # "version 1 is this object WITHOUT `figures`" — so v1 omits the
            # key entirely rather than writing an empty list, which would be
            # a third shape the format does not have.
            out["figures"] = [f.to_dict() for f in
                              sorted(self.figures,
                                     key=lambda f: (f.slice.encode(), f.n))]
        elif self.figures:
            raise CodexError(
                f"{self.snapshot_id}: a version 1 snapshot carries no "
                f"`figures` and this one names {len(self.figures)} (09 §9.4)")
        return out

    def canonical(self) -> bytes:
        return canonical_json(self.to_dict())

    @property
    def hash(self) -> str:
        # a snapshot loaded from its file knows its hash from the file's own
        # bytes (they ARE the canonical form); anything built or replaced
        # in memory computes it
        raw = self.__dict__.get("_raw_hash")
        return raw if raw is not None else digest(self.canonical())

    @property
    def slices(self) -> list[str]:
        return sorted({s.slice for s in self.shards})

    @property
    def records(self) -> int:
        return sum(s.records for s in self.shards)

    @property
    def chunks(self) -> int:
        return sum(s.chunks for s in self.shards)

    @property
    def tokens(self) -> int:
        """The work this snapshot represents, as 04 §4.5 and §4.7 read it."""
        return sum(s.tokens for s in self.shards)

    def members(self, space: str | None = None) -> list[str]:
        """What a peer can fetch or share: slice × kind (02 §2.6). `space` is
        the 16-hex `<space>` segment, not the whole `space_id`."""
        from . import shard as shard_mod
        out = [shard_mod.records_member(sl) for sl in self.slices]
        out += [shard_mod.relations_member(sl)
                for sl in sorted({r.slice for r in self.relations})]
        if space:
            out += [shard_mod.vectors_member(space, sl) for sl in self.slices]
        return out

    def shards_of(self, native_id: str, order: str = "bytes") -> list[Shard]:
        """Every shard whose id range contains this native_id (05 §5.5),
        compared in the collection's id order (09 §9.3 `slicing.order`).

        A SLICE's ranges are a partition — `hold records build` refuses a
        record that sorts before the open shard's `first_id` (02 §2.2) — so
        at most one shard per slice; a collection of several slices holds an
        id range in each, and which slice a record is in is its record's to
        say, not the snapshot's. Until 2026-10-07 this compared the ids as
        text, so in a numeric collection "1000" fell in the shard ending at
        "999", and it returned the first slice's shard whatever the record's.
        """
        return [s for _w, _i, s in self._containing(native_id, order)]

    def lookup_order(self, native_id: str, order: str = "bytes") -> list[Shard]:
        """`shards_of`, NARROWEST RANGE FIRST: the order to LOOK for a
        record in, by a caller that stops at the first part holding it.

        A range claims an id; only the part's index says whether it holds
        it, and reading an index is the cost. A slice whose records sit in
        two id spaces has one part straddling the gap, and its range claims
        nearly every id: wikipedia's layer 1 (wikivec ids, ~10^10) and
        layer 2 (dump ids, ~10^12) give each of its 188 slices such a part,
        so 166 parts claimed every id and the true part was tried somewhere
        among them — 166 index decodes a document with a cache of 64
        (measured live 2026-11-06: 166 ms a lookup; the pool's children
        spent ~70 % of their time in `read_index`). The true part's range is
        tight, so trying the narrowest first finds it first. The width is
        measured in RANKS among all the snapshot's bounds, so it means the
        same in either order (09 §9.3). Same set as `shards_of`: a uid is in
        one part only, so the record found is the same; only the reads
        before it change."""
        return [s for _w, _i, s in sorted(self._containing(native_id, order))]

    def _containing(self, native_id: str, order: str) -> list[tuple[int, int, Shard]]:
        """(width, position, shard) of every shard whose range contains the
        id, in snapshot order. The bounds are keyed once per snapshot and
        order (26,551 parts re-keyed per document cost more than the lookup)."""
        from .records import RecordsError, order_key
        keyed = self._keyed(order)
        if keyed is None:
            return []                       # a bound this order cannot place (as before: no shard)
        try:
            k = order_key(native_id, order)
        except RecordsError:
            return []                       # an id this order cannot place: no shard holds it
        return [(w, i, s) for i, (f, l, w, s) in enumerate(keyed) if f <= k <= l]

    def _keyed(self, order: str) -> list[tuple[Any, Any, int, Shard]] | None:
        # a cache beside the fields, not one of them: the dataclass compares
        # and serialises its declared fields only (`canonical`, `hash`)
        cache = self.__dict__.setdefault("_keyed_cache", {})
        if order in cache:
            return cache[order]
        from bisect import bisect_left
        from .records import RecordsError, order_key
        try:
            bounds = [(order_key(s.first_id, order), order_key(s.last_id, order), s)
                      for s in self.shards]
        except RecordsError:
            cache[order] = None
            return None
        points = sorted({b for f, l, _s in bounds for b in (f, l)})
        cache[order] = [(f, l, bisect_left(points, l) - bisect_left(points, f), s)
                        for f, l, s in bounds]
        return cache[order]

    def shard_of(self, native_id: str, order: str = "bytes") -> Shard | None:
        """The ONE shard that can hold this native_id; None when none can,
        or when shards of several slices can and only the record knows which."""
        got = self.shards_of(native_id, order)
        return got[0] if len(got) == 1 else None


# --------------------------------------------------------------------------
# ids: the period that CLOSED at the cutoff

def snapshot_id_for(instant: datetime, cadence: str = "monthly") -> str:
    """The id of the snapshot whose cutoff is at or before `instant`.

    09 §9.4: a snapshot is named for the period of the collection's cadence
    that CLOSED at its cutoff, and the cutoff is 00:00:00 on `update.day` of
    the period that follows. `instant` must already be expressed in the
    origin's clock.
    """
    if instant.tzinfo is None:
        raise CodexError("instant must be timezone-aware, in the origin's clock")
    if cadence == "monthly":
        y, m = instant.year, instant.month
        return f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"
    if cadence == "weekly":
        y, w, _ = instant.isocalendar()
        return _iso_week_id(y, w, -1)
    raise CodexError(f"cadence must be monthly|weekly, got {cadence!r}")


def _iso_week_id(year: int, week: int, offset: int) -> str:
    """`offset` weeks from ISO (year, week), as `YYYY-Www`. Computed through
    a real date so that a 52- or 53-week year is never guessed at."""
    monday = date.fromisocalendar(year, week, 1).toordinal() + 7 * offset
    y, w, _ = date.fromordinal(monday).isocalendar()
    return f"{y:04d}-W{w:02d}"


def cutoff_instant(snapshot_id: str, *, cadence: str, day: int, clock: str) -> datetime:
    """The cutoff of snapshot `snapshot_id`: 00:00:00 in the origin's clock
    on `update.day` of the period after the one the id names (09 §9.4) — the
    inverse of `snapshot_id_for`. Refused for an id not of the cadence's
    form (`2026-09` monthly, `2026-W36` weekly; 07 §7.7)."""
    from zoneinfo import ZoneInfo
    import re
    form = {"monthly": r"^\d{4}-(0[1-9]|1[0-2])$", "weekly": r"^\d{4}-W\d{2}$"}.get(cadence)
    if form is None:
        raise CodexError(f"cadence must be monthly|weekly, got {cadence!r}")
    if is_within(snapshot_id or ""):
        raise CodexError(f"snapshot {snapshot_id!r} is made within a period: its cutoff is the instant it "
                         f"was made, not one an id names (09 §9.4, amended 2026-12-08)")
    if not re.match(form, snapshot_id or ""):
        raise CodexError(f"snapshot {snapshot_id!r} is not a {cadence} snapshot id "
                         f"({'2026-09' if cadence == 'monthly' else '2026-W36'}; 07 §7.7)")
    try:
        nxt = next_snapshot_id(snapshot_id)
        if cadence == "monthly":
            y, m = (int(x) for x in nxt.split("-"))
            on = date(y, m, day)
        else:
            y, w = nxt.split("-W")
            on = date.fromisocalendar(int(y), int(w), day)
    except ValueError as e:
        raise CodexError(f"snapshot {snapshot_id!r}: {e}") from None
    return datetime(on.year, on.month, on.day, tzinfo=ZoneInfo(clock))


def next_snapshot_id(snapshot_id: str) -> str:
    """The next period of the same cadence, read off the id's own form. For
    a snapshot made within a period (`2026-11.01`), the next period of the
    one it extends: `2026-12`."""
    snapshot_id = period_of(snapshot_id)
    if "-W" in snapshot_id:
        y, w = snapshot_id.split("-W")
        return _iso_week_id(int(y), int(w), +1)
    y, m = (int(x) for x in snapshot_id.split("-"))
    return f"{y + 1:04d}-01" if m == 12 else f"{y:04d}-{m + 1:02d}"


# SNAPSHOTS WITHIN A PERIOD (09 §9.4, amended 2026-12-08; the operator, via
# München: the Met's 174 objects fetched after 2026-11's cutoff, which a
# step-sister reads only from a snapshot). `2026-11.01` is made after
# 2026-11, while 2026-12 is still open; `2026-11.02` follows it; 2026-12
# follows the last of them. The ids sort as text in chain order, which is
# all a path, a DHT key or a "newest" needs of them.

#: a snapshot id: a period of either cadence, or a period and `.NN` (01–99)
ID_FORM = SNAPSHOT_ID_FORM
WITHIN_MAX = 99


def is_within(snapshot_id: str) -> bool:
    """A snapshot made within the period after the one its id names."""
    return "." in snapshot_id


def period_of(snapshot_id: str) -> str:
    """The period an id names: itself, or the one a snapshot within extends."""
    return snapshot_id.split(".", 1)[0]


def within_number(snapshot_id: str) -> int:
    """`.NN` of a snapshot within a period; 0 for a period's own."""
    return int(snapshot_id.split(".", 1)[1]) if is_within(snapshot_id) else 0


def next_within_id(snapshot_id: str) -> str:
    """The id of the next snapshot within the same period: `2026-11` and
    `2026-11.01` are followed within it by `2026-11.01` and `2026-11.02`."""
    n = within_number(snapshot_id) + 1
    if n > WITHIN_MAX:
        raise CodexError(f"{snapshot_id}: {WITHIN_MAX} snapshots within one period are the most an id "
                         f"holds (09 §9.4)")
    return f"{period_of(snapshot_id)}.{n:02d}"


def follows(previous_id: str, snapshot_id: str) -> bool:
    """Whether `snapshot_id` may come right after `previous_id` in a chain:
    the next snapshot within the period, or the next period (09 §9.4)."""
    if snapshot_id == next_snapshot_id(previous_id):
        return True
    return is_within(snapshot_id) and within_number(snapshot_id) == within_number(previous_id) + 1 \
        and period_of(snapshot_id) == period_of(previous_id)


def next_in_chain(previous_id: str, held) -> str:
    """The id after `previous_id` in a chain, `held(id)` saying which ids a
    peer holds: the next snapshot within the period where it is held, the
    next period otherwise. A within snapshot not held reads as the next
    period's, whose `previous` hash then names the gap (`chain.walk`)."""
    try:
        within = next_within_id(previous_id)
    except CodexError:
        within = None
    return within if within is not None and held(within) else next_snapshot_id(previous_id)


def previous_candidates(snapshot_id: str) -> list[str]:
    """The ids that may come right before `snapshot_id`, most likely first:
    for `2026-11.02` only `2026-11.01`, for `2026-11.01` only `2026-11`; for
    a period, the period before — or the last snapshot made within that
    period, which only a listing or a probe can name (`share fetch`)."""
    if is_within(snapshot_id):
        n = within_number(snapshot_id)
        return [period_of(snapshot_id) if n == 1 else f"{period_of(snapshot_id)}.{n - 1:02d}"]
    if "-W" in snapshot_id:
        y, w = snapshot_id.split("-W")
        return [_iso_week_id(int(y), int(w), -1)]
    y, m = (int(x) for x in snapshot_id.split("-"))
    return [f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"]


def cadence_of(snapshot_id: str) -> str:
    return "weekly" if "-W" in snapshot_id else "monthly"


# --------------------------------------------------------------------------

def compute_delta(previous: dict[str, str] | None, current: dict[str, str], *,
                  reasons: dict[str, str] | None = None) -> Delta:
    """`previous` and `current` map record uid → content_hash.

    `reasons` gives the tombstone reason per uid; a uid the origin simply
    stopped supplying is `"withdrawn"`, which is the honest default — only
    the origin can say a record should never have existed.
    """
    prev, reasons = previous or {}, reasons or {}
    added = tuple(sorted(u for u in current if u not in prev))
    changed = tuple(sorted(u for u in current
                           if u in prev and prev[u] != current[u]))
    gone = sorted(u for u in prev if u not in current)
    for uid, why in reasons.items():
        if why not in REASONS:
            raise CodexError(f"tombstone reason for {uid} must be "
                             f"{', '.join(REASONS)}, got {why!r}")
    tombstoned = tuple(Tombstone(u, reasons.get(u, "withdrawn")) for u in gone)
    return Delta(added, changed, tombstoned)


def verify_chain(snapshots: Iterable[Snapshot]) -> None:
    """Oldest first: each names the hash of the one before, ids are
    consecutive periods of one cadence — or consecutive snapshots within a
    period (`follows`) — and all belong to one collection."""
    prev: Snapshot | None = None
    for s in snapshots:
        if prev is None:
            if s.previous is not None:
                raise CodexError(f"{s.snapshot_id}: first snapshot names a predecessor")
        else:
            if s.previous != prev.hash:
                raise CodexError(f"{s.snapshot_id}: previous does not match "
                                 f"{prev.snapshot_id}")
            if cadence_of(s.snapshot_id) != cadence_of(prev.snapshot_id):
                raise CodexError(f"{s.snapshot_id}: the cadence changes mid-chain; "
                                 f"a chain is one cadence and only a sister, who "
                                 f"begins her own, may change it (09 §9.3)")
            if not follows(prev.snapshot_id, s.snapshot_id):
                raise CodexError(f"{s.snapshot_id}: not the period after "
                                 f"{prev.snapshot_id}, nor the next snapshot within it")
            if s.collection_id != prev.collection_id:
                raise CodexError(f"{s.snapshot_id}: collection changes mid-chain")
        prev = s


def reissued(previous: Snapshot | None, current: Snapshot) -> list[Shard]:
    """The shards this snapshot re-issued: those whose `root` differs from the
    same `(slice, n)` in `previous`. 09 §9.4 — "nothing lists it separately",
    so it is derived here rather than stored."""
    if previous is None:
        return sorted(current.shards, key=lambda s: (s.slice, s.n))
    before = {(s.slice, s.n): s.root for s in previous.shards}
    return sorted((s for s in current.shards
                   if before.get((s.slice, s.n)) not in (None, s.root)),
                  key=lambda s: (s.slice, s.n))


# --------------------------------------------------------------------------
# creating one from a build (07 §7.4: `hold.snapshot.create`)

def create(root, ref: str, *, snapshot_id: str | None = None, log=print,
           writers_from: "Snapshot | None" = None, stated=None, stop=None) -> Snapshot:
    """`louise hold snapshot create <collection>` — freeze the records the
    SHARD now holds as this period's snapshot.

    The shard entries come from the staging build database, where step 2c's
    `close_shard` put them: `root`, `records_root`, `chunks_root` and the
    native-id range are computed where the shards are cut, because two of
    the three cannot be recomputed from the SHARD alone without re-chunking
    the corpus.

    Re-running for an id that exists: identical bytes is nothing to do and
    exits 0; different bytes is refused (07 §7.3), because a snapshot is
    content-addressed and two different ones under one id is the dispute
    04 §4.3 exists to resolve, not something to create locally.
    """
    import json
    import sqlite3
    from datetime import datetime
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from . import collection as col, shard as shard_mod, records as rec

    name, codex = col.resolve(Path(root), ref)
    # A SNAPSHOT WHOSE RECORDS NAME A KEYED UNIT NAMES THE RUN THEY ARE READ
    # IN (09 §9.4 `origin_run`, §9.5): refused before anything is read where
    # neither it nor its Codex could (München, 2026-11-17: wikidata's
    # parser-3 snapshot named none, and records-vs-origin could not run)
    from . import origin_run as origin_run_mod
    origin_run_mod.refuse_without_run(codex, f"{name}: snapshot create (nothing was written)")
    # A STEP-SISTER'S SNAPSHOT ONLY FROM A WHOLE READING (stage (d);
    # derived-reading-amendment.md §5): never a partial reading presented as
    # whole — every figure of her source's snapshot read, unread or a named
    # figure error, by the last pass (app/hold/read_run.py `ready_to_snapshot`)
    from .codex import is_step
    if is_step(codex):
        from . import read_run
        ready, says = read_run.ready_to_snapshot(Path(root), name)
        if not ready:
            raise CodexError(f"{name}: snapshot create refused (nothing was written): {says}")
    # invariant 9: a snapshot is signed and published with the SHARD. Its
    # input exists only after a gated build, but the terms can change in
    # between — built through the gate like every other stage (audit)
    rec.local_collection(Path(root), name, codex)
    base = Path(root) / name
    shard_dir, staging = base / "shard", base / rec.STATE / rec.BUILD

    db_path = staging / ".build" / "build.db"
    if not db_path.is_file():
        raise CodexError(f"{name}: no build to freeze; `hold records build` "
                         f"first (07 §7.3)")

    if snapshot_id is None:
        clock = ZoneInfo(codex.origin.clock)
        snapshot_id = snapshot_id_for(datetime.now(clock), codex.update.cadence)
    # 09 §9.4's form, and a snapshot within a period only where the chain can
    # take it: refused before a part is read (amended 2026-12-08)
    check_id(shard_dir, codex, name, snapshot_id)
    # A PERIOD OF A RECORD-DATE ORIGIN IS FROZEN FROM A BUILD CUT AT ITS
    # CUTOFF (06 §6.2): until 2026-12-12 the build applied none, and a Met
    # snapshot held whatever the corpus held when it was built
    want = rec.build_until(codex, snapshot_id)
    from app.pack import build as pack_build
    from app.pack import cutoff as cutoff_mod
    cut = pack_build.staged_until(staging) or ""
    if cut and cut != (want or ""):
        # A BUILD CUT AT ANOTHER INSTANT left out records this snapshot holds
        # (a within-period snapshot holds every record at the instant it is
        # made; another period's, those before its own cutoff)
        raise CodexError(
            f"{name}: the staged build was cut at {cut}, and snapshot {snapshot_id} is cut "
            f"{'at ' + want if want else 'at the instant it is made'} — `louise hold records build "
            f"{name} --snapshot {snapshot_id}` builds to it (06 §6.2 record-date; nothing was written)")
    if want is not None:
        newest = pack_build.staged_newest(staging)
        undated = pack_build.staged_undated(staging)
        if newest is None or undated is None:
            raise CodexError(
                f"{name}: snapshot {snapshot_id} is cut at {want} ({cutoff_mod.rule_for(codex.plugin)}), "
                f"and the staged build does not say how new its records are (built before "
                f"2026-12-12) — `louise hold records build {name} --snapshot {snapshot_id}` builds to "
                f"it (06 §6.2 record-date; nothing was written)")
        if newest > want:
            how = ("its origin replaces a record in place, so one dated past the cutoff is not "
                   "the record at it: the period's snapshot is made before the fetch lands "
                   "anything past its cutoff (app/acquire/cutoff_hold.py)"
                   if cutoff_mod.refuses(codex.plugin) else
                   f"`louise hold records build {name} --snapshot {snapshot_id}` leaves them out, "
                   f"each named")
            raise CodexError(
                f"{name}: snapshot {snapshot_id} is cut at {want} ({cutoff_mod.rule_for(codex.plugin)}), "
                f"but the staged build holds a record dated {newest}, after it — {how} "
                f"(06 §6.2 record-date; nothing was written)")
        if undated:
            raise CodexError(
                f"{name}: snapshot {snapshot_id} is cut at {want} ({cutoff_mod.rule_for(codex.plugin)}), "
                f"but the staged build was made without a cutoff and kept {undated}, which has no "
                f"cutoff date ({cutoff_mod.KEY_OF[codex.plugin]}) — a cut leaves it out, named "
                f"`cutoff-undated`: `louise hold records build {name} --snapshot {snapshot_id}` builds "
                f"to it (06 §6.2 record-date; nothing was written)")

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM shards ORDER BY slice, n")]
    finally:
        con.close()
    if not rows:
        raise CodexError(f"{name}: the build wrote no shards")

    missing = [r["path"] for r in rows if not r.get("chunks_root")]
    if missing:
        raise CodexError(
            f"{name}: {len(missing)} shard(s) were built before the roots of "
            f"09 §9.4 were computed — rebuild them; a snapshot may not carry "
            f"a root it did not compute (first: {missing[0]})")

    # THE MEMBERS FIRST: they are a few small files, and a missing one is a
    # refusal. Checked after the delta, wikipedia-v8's first snapshot read
    # its whole 102 GB SHARD for 43 minutes and was then refused for a
    # validation.json nobody had written (München, 2026-10-28).
    files = _files(shard_dir, codex, snapshot_id)
    previous = _previous(shard_dir, snapshot_id)
    # `writer`: a part whose bytes the previous snapshot already listed was
    # compressed by whoever wrote it then; a new version by this platform
    from app.pack import records as pack_records
    from .codex import container_of
    before = {(s.slice, s.n, s.root): s.writer for s in previous.shards} if previous else {}
    # a refit's first snapshot over the same parts keeps each part's writer
    # (app/hold/refit.py): the writer is who compressed those bytes
    if previous is None and writers_from is not None:
        before = {(s.slice, s.n, s.root): s.writer for s in writers_from.shards}
    shards = tuple(
        Shard(slice=r["slice"], n=r["n"], root=r["root"], container=container_of(codex),
              records_root=r["records_root"],
              first_id=r["first_native_id"], last_id=r["last_native_id"],
              records=r["records"], chunks=r["chunks"],
              chunks_root=r["chunks_root"],
              tokens=r["chunks"] * codex.space.ctx,
              bytes=r["bytes"], toolchain="own",
              writer=before.get((r["slice"], r["n"], r["root"]), pack_records.WRITER))
        for r in rows)
    # EVERY PART IT LISTS IS IN THE SHARD, at its path and its size (München,
    # 2026-11-16, NeuRIS5: a discard had moved the build's parts aside, and a
    # FIRST snapshot — no previous to compare its parts with — froze 161 the
    # SHARD did not hold; the reconcile found them missing). A stat a part,
    # before anything is read or written
    absent = [s.path for s in shards if not (shard_dir / s.path).is_file()
              or (shard_dir / s.path).stat().st_size != int(s.bytes)]
    if absent:
        raise CodexError(f"{name}: {len(absent)} of the {len(shards)} part(s) the build lists are not in "
                         f"the SHARD at their path and size (first: {absent[0]}); a snapshot names only "
                         f"parts it holds, so nothing was written. A discard made before 2026-11-16 may "
                         f"have moved them: `hold snapshot discard {name} <id> --repair`")
    # THE FIGURES CONTAINERS TOO, before the delta and the relations: a
    # missing one is a refusal known from a stat (`_figures_held`)
    held_figures = _figures_first(shard_dir, codex, shards)

    # A FIRST snapshot's delta is every record added: it needs the uids and
    # never a content hash, and the map of both was wikipedia-v8's peak
    # (74.8 M records: ~22 GB measured by extrapolation, on a 61 GB node with
    # 18 GB available, 2026-10-28) where the uids alone take ~11 GB. The same
    # bytes: compute_delta(None, current) is the sorted keys.
    out = shard_dir / shard_mod.snapshot_path(snapshot_id)
    # A RE-RUN for an id that exists takes that file's delta: the delta is a
    # function of the previous snapshot and the parts' contents, both fixed
    # in the bytes compared below (`previous`, every root) — so if those are
    # identical the delta is too, and if they are not the run is refused
    # whatever the delta says. Recomputed, a first snapshot's re-read the
    # whole SHARD, and a later one's needed versions dropped at its freezing.
    try:
        existing = load(out) if out.is_file() else None
    except Exception:   # noqa: BLE001 — unreadable: compared as bytes below, and refused
        existing = None
    delta = (existing.delta if existing is not None else
             _first_delta(shard_dir, shards) if previous is None else
             _later_delta(shard_dir, previous, shards, name=name, snapshot_id=snapshot_id,
                          reasons=build_tombstone_reasons(db_path), log=log, stated=stated, stop=stop))
    # AFTER THE MEMBERS AND THE DELTA (each can refuse before a part is
    # read; the relations come last): the relations parts' edges name the snapshot that first lists them
    # (09 §9.14). A build cannot know the id this create is given (no
    # --snapshot, or another one), so parts written for another id, or left
    # unfinished, are WRITTEN AGAIN for this id here — what the old refusal
    # told the operator to run (RULE 2), and only the parts not already
    # written for it; an edge an earlier snapshot listed keeps that id
    from . import relations as relations_mod
    if relations_mod.written_for(db_path) not in (None, snapshot_id):
        relations_mod.write(codex, staging=staging, shard_dir=shard_dir, snapshot_id=snapshot_id,
                            promote=True, log=log, name=name)
    relations_mod.require_for(db_path, snapshot_id, name)
    # 09 §9.4 `origin_run`: the run of a dated-dump origin whose files the
    # records were built from — the collection's CURRENT run, the one
    # answer discovery read them by (app/hold/origin_run.py); absent for any
    # other origin. A re-run for an id that exists keeps that file's, as it
    # keeps its delta: an older snapshot made before the field stays itself
    run = (existing.origin_run if existing is not None
           else origin_run_mod.current_run(Path(root), name, codex))
    snap = Snapshot(
        collection_id=codex.collection_id, snapshot_id=snapshot_id,
        previous=previous.hash if previous else None,
        shards=shards,
        delta=delta,
        relations=_relation_shards(shard_dir, shards),
        figures=_figures_shards(shard_dir, codex, shards, held=held_figures),
        files=files,
        origin_run=run,
    )

    out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_file():
        if out.read_bytes() == snap.canonical():
            log(f"[snapshot create] {name}: {snapshot_id} already frozen, "
                f"identical bytes")
            mark_frozen(db_path, snapshot_id)
            _count_images(root, name, codex, snap, log)
            drop_replaced(shard_dir, previous, snap)
            _say_past_baseline(name, drop_past_baseline(shard_dir, previous, snap), log)
            return snap
        within = within_hint(shard_dir, codex, snapshot_id)
        raise CodexError(
            f"{name}: {snapshot_id} exists with different bytes. A snapshot is "
            f"content-addressed and is written once; two under one id is a "
            f"dispute between peers (04 §4.3), not something to overwrite here"
            + (f". What the build holds beyond it is a snapshot within the period: "
               f"`--snapshot {within}` (09 §9.4)" if within else ""))
    # ATOMIC: a snapshot killed while its file was being written (wikipedia-
    # v8's is ~2 GB) left a truncated file, and the re-run was then refused
    # as "two different snapshots under one id". Written beside, then renamed.
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_bytes(snap.canonical())
    os.replace(tmp, out)
    mark_frozen(db_path, snapshot_id)
    _count_images(root, name, codex, snap, log)
    dropped = drop_replaced(shard_dir, previous, snap)
    if dropped:
        log(f"[snapshot create] {name}: {dropped} replaced version(s) of {previous.snapshot_id} "
            f"dropped (the origin replaces in place, 01 promise 7)")
    _say_past_baseline(name, drop_past_baseline(shard_dir, previous, snap), log)
    log(f"[snapshot create] {name}: {snapshot_id} — {snap.records} records, "
        f"{snap.chunks} chunks, {len(shards)} shard(s), hash {snap.hash[:23]}…")
    return snap


def _count_images(root, name: str, codex, snap: "Snapshot", log) -> None:
    """THE IMAGES A SNAPSHOT HOLDS, for the card (operator, 2026-12-17: "It
    must be an architectural requirement"): every snapshot of a collection
    whose records carry figures writes its distinct images with the time that
    count was true (app/hold/figure_embed.py `write_held`), figures side or
    none, so the card never reads a snapshot. A count that cannot be written
    is said, never the snapshot's failure: the snapshot is already frozen."""
    import time as _time
    from pathlib import Path
    from .codex import FIGURES_FROM_LINE
    from . import figure_embed as fe
    try:
        if int(getattr(codex, "record_line", None) or 1) < FIGURES_FROM_LINE:
            return
        fe.write_held(Path(root), name, plates=fe.plates_of(snap), snapshot_id=snap.snapshot_id,
                      at=_time.time())
    except Exception as e:  # noqa: BLE001 — a card's count, never the snapshot's
        log(f"[snapshot create] {name}: its images were not counted for the card: "
            f"{type(e).__name__}: {e}")


FROZEN_KEY = "frozen_into"


def mark_frozen(db_path, snapshot_id: str) -> None:
    """The build this snapshot froze is done: the next `records build`
    plans afresh (records.build). Without the mark, nothing ever cleared a
    finished build's plan, and every later build resumed it — re-promoting
    the same parts, so no revised or new record reached a later snapshot
    (found 2026-10-12)."""
    import sqlite3
    con = sqlite3.connect(db_path)
    try:
        con.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (FROZEN_KEY, snapshot_id))
        con.commit()
    finally:
        con.close()


# --------------------------------------------------------------------------
# the sidecar (09 §9.4)

SIDECAR_KIND = "louise-snapshot-sig"


def sig_message(snapshot_hash: str) -> bytes:
    """§9.4: `sig` is over `"louise/snapshot/v1" ‖ 0x00 ‖ <the 32 raw bytes
    of snapshot>`.

    NOT §9.2's envelope construction, which hashes a canonical-JSON body.
    The sidecar is the one signed object in the design that is not an
    envelope — because it is a SET that two peers merge by union, and a
    body signed whole could not gain a signature without invalidating the
    ones already there.
    """
    from . import envelope as env
    raw = snapshot_hash.split(":", 1)[-1]
    return env.SNAPSHOT.encode("ascii") + b"\x00" + bytes.fromhex(raw)


def sidecar_add(existing: dict | None, snapshot_hash: str, key, *,
                now: str) -> dict:
    """This key's signature, merged into the sidecar by UNION.

    "Two peers merge sidecars by union; a signature whose `snapshot` does
    not equal the file's hash is dropped." So a sidecar that names another
    snapshot is not merged into — it is replaced, having nothing to say
    about this one.
    """
    from . import envelope as env
    doc = existing if isinstance(existing, dict) and \
        existing.get("snapshot") == snapshot_hash else \
        {"kind": SIDECAR_KIND, "version": 1, "snapshot": snapshot_hash,
         "signatures": []}
    mine = {"key": env.key_text(key.verify_key), "time": now,
            "sig": key.sign(sig_message(snapshot_hash)).signature.hex()}
    others = [s for s in doc.get("signatures") or []
              if (s.get("key"), s.get("time")) != (mine["key"], mine["time"])]
    return {"kind": SIDECAR_KIND, "version": 1, "snapshot": snapshot_hash,
            "signatures": sorted(others + [mine],
                                 key=lambda s: (s["key"], s["time"]))}


def sidecar_keys(doc: dict, snapshot_hash: str) -> tuple[list[str], list[str]]:
    """`(verified keys, complaints)` — every signature §9.4 keeps.

    A signature whose `snapshot` is not this file's hash is DROPPED rather
    than failed: it is a signature about another snapshot that landed in
    the wrong file, and calling it a forgery would be a verdict the bytes
    do not support.
    """
    from nacl import signing as nacl_signing
    from nacl.exceptions import BadSignatureError

    from . import envelope as env
    bad: list[str] = []
    if not isinstance(doc, dict) or doc.get("kind") != SIDECAR_KIND:
        return [], [f"not a {SIDECAR_KIND} (09 §9.4)"]
    if doc.get("snapshot") != snapshot_hash:
        return [], [f"the sidecar covers {str(doc.get('snapshot'))[:23]}… and "
                    f"this snapshot is {snapshot_hash[:23]}…"]
    msg = sig_message(snapshot_hash)
    ok: list[str] = []
    for s in doc.get("signatures") or []:
        try:
            vk = nacl_signing.VerifyKey(env.key_bytes(s["key"]))
            vk.verify(msg, bytes.fromhex(s["sig"]))
            ok.append(s["key"])
        except (BadSignatureError, KeyError, ValueError, TypeError) as e:
            bad.append(f"{str(s.get('key'))[:23]}…: {e or 'bad signature'}")
    return ok, bad


def sign_snapshot(root, name: str, snapshot: "Snapshot", key, *,
                  now: str) -> dict:
    """Write this peer's signature into the snapshot's sidecar.

    "A signature says *I computed this too* (02 §2.2)" — so it is written
    where the snapshot was computed, and merged rather than replaced,
    because a sidecar is a set.
    """
    import json
    from pathlib import Path

    from . import shard as shard_mod
    from .codex import canonical_json
    p = Path(root) / name / "shard" / shard_mod.snapshot_sig_path(snapshot.snapshot_id)
    existing = None
    if p.is_file():
        try:
            existing = json.loads(p.read_bytes())
        except Exception:                               # noqa: BLE001
            existing = None
    doc = sidecar_add(existing, snapshot.hash, key, now=now)
    # whole or not at all (a temporary, fsync, rename): a sidecar cut short
    # parsed as none and was replaced, losing the signatures merged into it
    from .update_state import write_text_atomic
    write_text_atomic(p, canonical_json(doc))
    # THE PUBLISHED MARKER (docs/notes/collection-updates.md §4), here —
    # the one place a snapshot is signed, whoever publishes it — after the
    # signature's durable write: what wakes the annotations that declare
    # this collection (app/hold/cascade.py). A marker not written is
    # backfilled from the signature by the cascade's keeper
    from . import cascade
    try:
        cascade.note_published(root, name, snapshot, now=now)
    except OSError as e:
        import sys
        print(f"note: {name}: snapshot {snapshot.snapshot_id} is signed, and its published marker was not "
              f"written ({e}); the cascade's keeper writes it from the signature", file=sys.stderr)
    return doc


def held_ids(shard_dir) -> list[str]:
    """The ids of the snapshots the SHARD holds, in chain order (the ids sort
    as text in it, 09 §9.4): their files' names, nothing read."""
    import re
    from pathlib import Path
    d = Path(shard_dir) / "snapshots"
    if not d.is_dir():
        return []
    return sorted(p.name[:-len(".json")] for p in d.glob("*.json")
                  if not p.name.endswith(".sig.json") and re.fullmatch(ID_FORM, p.name[:-len(".json")]))


def check_id(shard_dir, codex, name: str, snapshot_id: str, *, now: datetime | None = None) -> None:
    """Whether `create` may write `snapshot_id` (09 §9.4, amended 2026-12-08).

    Any id of 09 §9.4's form. One WITHIN a period (`2026-11.01`), only where
    it is new to the chain and the chain can take it: the collection is not
    an annotations collection (it writes its open period during it, so it
    never needs one); nothing after it is held; and where it extends a chain
    — the collection holds a snapshot before it — the one right before it is
    held (`2026-11` for `.01`, `2026-11.01` for `.02`) and the next period's
    cutoff has not passed: once it has, the next period's own snapshot is the
    one to make. A FIRST snapshot takes the id it is given, as a period's
    does: a carry or a re-creation names its predecessor's (line_carry,
    recreate, refit). An id already written is not asked again: its re-run
    compares bytes, as every re-run does."""
    import re
    from pathlib import Path
    from zoneinfo import ZoneInfo
    from .codex import is_annotations
    if not re.fullmatch(ID_FORM, snapshot_id or ""):
        raise CodexError(f"{name}: {snapshot_id!r} is not a snapshot id: 2026-11, 2026-W48, or 2026-11.01 "
                         f"for one made within the next period (09 §9.4; nothing was written)")
    if not is_within(snapshot_id):
        return
    if (Path(shard_dir) / "snapshots" / f"{snapshot_id}.json").is_file():
        return
    refused = f"{name}: snapshot {snapshot_id} refused (nothing was written)"
    if is_annotations(codex):
        raise CodexError(f"{refused}: an annotations collection writes the period that is open, during it "
                         f"(`hold annotations update`), so it never makes a snapshot within one (09 §9.4)")
    held = held_ids(shard_dir)
    before = previous_candidates(snapshot_id)[0]
    after = [i for i in held if i > snapshot_id]
    if after:
        raise CodexError(f"{refused}: {after[0]} is held already, and a snapshot within "
                         f"{period_of(snapshot_id)} comes before it in the chain (09 §9.4)")
    have = [i for i in held if i < snapshot_id]
    if not have:
        return                                   # a first snapshot: its predecessor's id, or the one given
    if have[-1] != before:
        raise CodexError(f"{refused}: the snapshot before it is {before}, and the newest this collection "
                         f"holds is {have[-1]} — a chain has no gap (09 §9.4)")
    nxt = next_snapshot_id(snapshot_id)
    closes = cutoff_instant(nxt, cadence=codex.update.cadence, day=codex.update.day, clock=codex.origin.clock)
    at = now or datetime.now(ZoneInfo(codex.origin.clock))
    if at >= closes:
        raise CodexError(f"{refused}: {nxt} closed at {closes.isoformat()}, so what was added since "
                         f"{before} is {nxt}'s own snapshot: `hold snapshot create {name}` (09 §9.4)")


def within_hint(shard_dir, codex, snapshot_id: str, *, now: datetime | None = None) -> str | None:
    """The id a snapshot within the period would take after `snapshot_id`,
    where `check_id` would accept it — for a refusal to name; None where it
    would not."""
    try:
        held = held_ids(shard_dir)
        if not held or held[-1] < snapshot_id or period_of(held[-1]) != period_of(snapshot_id):
            return None
        sid = next_within_id(held[-1])
        check_id(shard_dir, codex, "", sid, now=now)
        return sid
    except (CodexError, ValueError, AttributeError):
        return None


def _previous(shard_dir, snapshot_id: str) -> "Snapshot | None":
    """The snapshot before this one in the chain; `None` when this is the
    first. Loaded with its parts' container (`load`): read as JSONL, a
    Parquet collection's parts had paths that did not exist."""
    from pathlib import Path
    d = Path(shard_dir) / "snapshots"
    if not d.is_dir():
        return None
    ids = sorted(p.name[:-len(".json")] for p in d.glob("*.json")
                 if not p.name.endswith(".sig.json") and p.name[:-len(".json")] < snapshot_id)
    if not ids:
        return None
    return load(d / f"{ids[-1]}.json")


def build_tombstone_reasons(db_path) -> dict[str, str]:
    """uid -> 09 §9.4 tombstone reason, for the documents the build found
    the origin RETRACTED (app/pack/build.py records them in its `skipped`
    table: 06 §6.1's deletion signal as the manifest holds it). A uid gone
    from the parts and not named here was merely not supplied: `withdrawn`."""
    import sqlite3
    from pathlib import Path
    from app.pack.build import TOMBSTONE_PREFIX
    if not Path(db_path).is_file():
        return {}
    con = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)   # a read
    try:
        rows = con.execute("SELECT uid, reason FROM skipped WHERE reason LIKE ?",
                           (TOMBSTONE_PREFIX + "%",)).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        con.close()
    out = {uid: reason[len(TOMBSTONE_PREFIX):] for uid, reason in rows}
    return {uid: why for uid, why in out.items() if why in REASONS}


def _later_delta(shard_dir, previous: "Snapshot", shards, *, name: str,
                 snapshot_id: str, reasons: dict[str, str] | None = None,
                 log=None, stated=None, stop=None) -> Delta:
    """A later snapshot's delta: `compute_delta` over the previous
    snapshot's records and this one's — computed from the parts whose bytes
    changed alone, each side as an Arrow table, by Arrow's hash join.

    WHY (2026-10-28). It read the previous snapshot's parts at their paths,
    after the build had promoted the new versions over them: both sides were
    the new bytes, and every later snapshot would have said that nothing
    changed, nothing was withdrawn, and nothing was added to a part that
    already existed — an artefact that passes every check. The previous
    version is read where it is held — its superseded name (02 §2.3; kept
    until this snapshot is frozen where the origin replaces in place,
    `shard.keep_superseded`) or its path when no new version replaced it —
    and is that version only if its `records_root` is the one the previous
    snapshot lists. Not held: refused, before any part is read.

    THE SAME RESULT, LESS READ AND HELD. A part listed by both snapshots
    under one `root` holds the same bytes, so the same uids and hashes on
    both sides: it is not read. A uid is in one part of a snapshot (the
    build's plan is keyed on it), so it cannot sit in such a part on one
    side and in a changed part on the other. The two dicts of the old way
    held ~0.29 GB per million records each in Python (~43 GB for
    wikipedia-v8's 74.8 M); a side here is the uid and its 16 hash bytes,
    ~45 bytes a record, and only for the parts that changed."""
    from pathlib import Path
    from . import shard as shard_mod

    shard_dir = Path(shard_dir)
    before = {(s.slice, s.n): s for s in previous.shards}
    now = {(s.slice, s.n): s for s in shards}
    gone_or_reissued = [(s, now.get(k)) for k, s in sorted(before.items())
                        if k not in now or now[k].root != s.root]
    new_or_reissued = [c for k, c in sorted(now.items())
                       if k not in before or before[k].root != c.root]

    # WHERE EACH PREVIOUS VERSION IS, by its listed size, before anything is
    # read: a missing one is a refusal, not an hour of reading first
    where: list[tuple[Shard, tuple[Path, ...]]] = []
    missing: list[str] = []
    for s, c in gone_or_reissued:
        here = shard_dir / s.path
        kept = shard_mod.superseded_name(here, previous.snapshot_id)
        cands = tuple(p for p in ((kept, here) if c is not None else (here, kept))
                      if p.is_file() and p.stat().st_size == s.bytes)
        if not cands:
            missing.append(s.path)
        where.append((s, cands))
    if missing:
        raise CodexError(
            f"{name}: {len(missing)} part version(s) that snapshot {previous.snapshot_id} lists are "
            f"not held — neither at their path nor under their superseded name (first: "
            f"{missing[0]}). The delta of {snapshot_id} is computed against them (02 §2.3), and a "
            f"delta that guessed would pass every check while saying the wrong records changed. "
            f"A peer holding {previous.snapshot_id} has them")
    for c in new_or_reissued:
        p = shard_dir / c.path
        if not p.is_file():
            raise CodexError(f"{name}: {c.path}, listed by the build, is not in the SHARD")

    rows = sum(int(s.records) for s, _c in where) + sum(int(c.records) for c in new_or_reissued)
    buckets = delta_buckets(rows)
    if buckets > 1:
        return _bucketed_delta(shard_dir, where, new_or_reissued, buckets, rows, name=name,
                               reasons=reasons, log=log, stated=stated, stop=stop)
    # every part decoded in the pool's processes, old and new versions alike:
    # in one thread a re-issued wikipedia-v8 would be ~2 × 89 GB decoded
    # serially (docs/notes/multicore-audit.md)
    from app.engines import parallel
    old = []
    for (s, _cands), got in zip(where, parallel.each_part(
            _first_pairs, [([str(p) for p in cands], s.records_root) for s, cands in where])):
        if got is None:
            raise CodexError(
                f"{name}: {s.path}: no held copy has the records_root snapshot "
                f"{previous.snapshot_id} lists ({s.records_root[:16]}…)")
        old.append(got)
    new = []
    for c, got in zip(new_or_reissued, parallel.each_part(
            _first_pairs, [([str(shard_dir / c.path)], c.records_root) for c in new_or_reissued])):
        if got is None:
            raise CodexError(f"{name}: {c.path}: its records_root is not the build's "
                             f"({c.records_root[:16]}…)")
        new.append(got)
    return _join_delta(old, new, name=name, reasons=reasons)


# ---- the delta in buckets: a Grace hash join (2026-12-10 04:08Z) --------------------------
#
# wikidata's 2026-11 snapshot: every changed part of both snapshots as one
# Arrow (uid, 16-byte hash) table a side, ~2 × 76 M rows at ~45 bytes, then
# one full outer hash join — 7.6 GB in the update child, in the worker's
# cgroup, until the kernel's kill. Architecture's D2: the peak bounded by a
# slice of work. GRACE HASH JOIN (Kitsuregawa et al., 1983; DeWitt's hybrid
# variant): each part's pairs are partitioned by a hash of the uid into B
# buckets, written as one Arrow IPC file per part with B record batches
# (derived scratch); bucket b of every part of both sides is then joined by
# itself in the pool. A uid hashes to one bucket, so the join, the duplicate
# check (a uid in two parts) and the three lists are exactly the one-table
# join's, bucket by bucket; the lists are merged in uid order. NOT by the
# parts' id ranges: ranges overlap across slices (`shards_of`).
# The standard alternative, not taken: an out-of-core engine (DuckDB's or
# DataFusion's spilling join) — a new dependency for one join.

#: the bytes a record costs a side of the delta (a uid and its 16 hash bytes)
DELTA_ROW_BYTES = 45
#: a bucket's join holds its two sides, Acero's hash table and the result:
#: about this many times its rows' bytes
DELTA_JOIN_FACTOR = 4
#: what one bucket's join may hold
DELTA_BUCKET_BYTES = 512 * 2 ** 20
#: the most buckets joined at once: their peaks add up in the pass
DELTA_JOINS_AT_ONCE = 4
#: a pool child's own interpreter with pyarrow and numpy imported (24 MiB
#: anon measured, 2026-12-10), rounded up
DELTA_CHILD_BASE_BYTES = 48 * 2 ** 20
#: a record of the part a child partitions: `_pairs`' uid and hex lists,
#: its Arrow table, the bucket array, the sorted copy (~250 B measured on
#: 200 k wikidata uids), rounded up
DELTA_PARTITION_ROW_BYTES = 320
#: the pass's own bookkeeping: its tasks, file names and the parts' entries
DELTA_FIXED_BYTES = 2 ** 20


def delta_buckets(rows: int) -> int:
    """How many buckets the delta of `rows` records (both sides) is cut into:
    1 — the one-table join — while it fits one bucket's bytes."""
    need = rows * DELTA_ROW_BYTES * DELTA_JOIN_FACTOR
    return max(1, -(-need // DELTA_BUCKET_BYTES))


def _bucket_of(uids: list[str], buckets: int):
    """Each uid's bucket: crc32 of its UTF-8 bytes (zlib's, stable across
    processes and platforms — Python's own `hash` is salted)."""
    import zlib
    import numpy as np
    return np.fromiter((zlib.crc32(u.encode()) % buckets for u in uids), dtype=np.int64, count=len(uids))


def _partition_part(paths: list[str], records_root: str, out: str, buckets: int) -> int | None:
    """The part's pairs (`_first_pairs`) cut into `buckets` record batches,
    batch b holding the uids of bucket b, written to `out` (Arrow IPC file).
    Its row count, or None where no copy is that version."""
    import numpy as np
    import pyarrow as pa
    t = _first_pairs(paths, records_root)
    if t is None:
        return None
    b = _bucket_of(t["uid"].to_pylist(), buckets)
    order = np.argsort(b, kind="stable")
    t = t.take(pa.array(order))
    bounds = np.searchsorted(b[order], np.arange(buckets + 1))
    with pa.OSFile(out, "wb") as sink, pa.ipc.new_file(sink, t.schema) as w:
        for i in range(buckets):
            w.write_batch(t.slice(int(bounds[i]), int(bounds[i + 1] - bounds[i])).combine_chunks()
                          .to_batches(max_chunksize=None)[0] if bounds[i + 1] > bounds[i]
                          else pa.record_batch([pa.array([], pa.string()), pa.array([], pa.binary(16))],
                                               schema=t.schema))
    return t.num_rows


def _bucket_side(files: list[str], b: int):
    """Bucket b of every part file of one side, READ (copied into the
    budgeted anon), one file open at a time: a memory map kept per file
    until the join ended was ~53 k maps for wikipedia's 26,551 parts on a
    full reissue, against vm.max_map_count's 65,530 (architecture, F1)."""
    import pyarrow as pa
    empty = pa.table({"uid": pa.array([], pa.string()), "h": pa.array([], pa.binary(16))})
    parts = []
    for f in files:
        with pa.OSFile(f, "rb") as src:
            parts.append(pa.Table.from_batches([pa.ipc.open_file(src).get_batch(b)]))
    return pa.concat_tables(parts) if parts else empty


def _join_bucket(old_files: list[str], new_files: list[str], b: int, name: str):
    """Bucket b of both sides joined (`_join_delta`'s rules, its lists
    sorted): (added, changed, gone uids)."""
    d = _join_delta([_bucket_side(old_files, b)], [_bucket_side(new_files, b)], name=name)
    return list(d.added), list(d.changed), [t.uid for t in d.tombstoned]


class Stopped(Exception):
    """A stop asked of a snapshot's delta, honoured between two parts or two
    buckets (invariant 2's unit; the update's `_Stopped`)."""


#: a uid named in a delta list, beyond the str itself, at create's
#: serialization: its tuple slot, the sorted copy's (`to_dict`) and the JSON
#: chunk json.dumps makes of it — plus 2 x its bytes in the text and the
#: bytes it is encoded to. Measured with tracemalloc on 200 k wikidata uids:
#: 50 B a uid of 18 characters on a list (here 16 + 2 x 22 = 60)
DELTA_LISTED_BYTES = 16
#: a tombstone, beyond the uid: its object, its `to_dict` dict and its JSON
#: chunks — measured 292 B a tombstone of an 18-character uid (here 320 + 44)
DELTA_TOMBSTONE_BYTES = 320


def delta_bytes(delta: "Delta") -> int:
    """What `delta` costs held and serialized at once (create's to_dict and
    canonical JSON, after the delta): the strings and tuples it holds, and
    the serialization's copies (DELTA_LISTED_BYTES, DELTA_TOMBSTONE_BYTES)."""
    import sys
    n = 0
    for u in (*delta.added, *delta.changed):
        n += sys.getsizeof(u) + 8 + DELTA_LISTED_BYTES + 2 * (len(u) + 4)
    for t in delta.tombstoned:
        n += sys.getsizeof(t.uid) + 8 + DELTA_TOMBSTONE_BYTES + 2 * (len(t.uid) + 4) + sys.getsizeof(t)
    return n


def delta_scratch(shard_dir, name: str):
    """THE delta's scratch for the SHARD at `shard_dir` — one stable path a
    collection, so a pass killed with ~7 GB in it (wikidata) leaves nothing
    that the next delta does not clear first (architecture, F2). Keyed on
    the SHARD's PHYSICAL identity (`derived.place`: the tag of its resolved
    path), never the collection's name: the cache is node-wide, and two
    roots holding a same-named collection would clear each other's files
    mid-pass (architecture, N1). Under the derived cache where the node names
    one (invariant 6), else beside the SHARD's state. `name` is unused."""
    from pathlib import Path
    from app.store import derived
    return derived.place("snapshot-delta", Path(shard_dir)) or \
        Path(shard_dir).parent / "state" / "snapshot-delta"


def _bucketed_delta(shard_dir, where, new_or_reissued, buckets: int, rows: int, *, name: str,
                    reasons: dict[str, str] | None, log, stated, stop=None) -> Delta:
    """`_later_delta`'s join, bucket by bucket (the Grace hash join above):
    the same Delta, a peak of DELTA_JOINS_AT_ONCE buckets' joins plus the
    lists themselves, said before it starts (`stated`) and as it goes."""
    import heapq
    import shutil
    import sys
    import time
    from pathlib import Path
    from app.engines import parallel
    say = log or (lambda m: None)
    halt = stop or (lambda: False)
    # cleared at the start: what a killed pass left (the caller holds the
    # collection's lock — the update's, or `hold snapshot create`'s)
    scratch = delta_scratch(shard_dir, name)
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)
    # THE PEAK, STATED (D3): the joins at once, and the lists. Before the
    # first bucket the lists are guessed at one row's bytes a record; as the
    # buckets end, restated from what their lists measure, projected to all
    # buckets (a uid is held twice at the end: its bucket's list, the tuple)
    at_once = max(1, min(DELTA_JOINS_AT_ONCE, parallel.processes()))
    largest = max([int(s.records) for s, _c in where] + [int(c.records) for c in new_or_reissued] or [0])
    floor = (DELTA_FIXED_BYTES + parallel.processes() * (DELTA_CHILD_BASE_BYTES + largest * DELTA_PARTITION_ROW_BYTES)
             + at_once * DELTA_BUCKET_BYTES)
    peak = floor + rows * DELTA_ROW_BYTES
    if stated is not None:
        stated(peak)
    say(f"[snapshot create] {name}: the delta of {rows:,} records in {buckets} buckets "
        f"(a Grace hash join; ~{peak / 2 ** 30:.1f} GiB at most)")
    try:
        t0 = said_at = time.monotonic()
        old_files, new_files = [], []
        tasks = ([(list(map(str, cands)), s.records_root, str(scratch / f"o{i}.arrow"), buckets)
                  for i, (s, cands) in enumerate(where)]
                 + [([str(Path(shard_dir) / c.path)], c.records_root, str(scratch / f"n{i}.arrow"), buckets)
                    for i, c in enumerate(new_or_reissued)])
        sides = [("previous", s) for s, _c in where] + [("current", c) for c in new_or_reissued]
        for k, ((side, entry), task, got) in enumerate(zip(sides, tasks, parallel.each_part(_partition_part, tasks))):
            if halt():
                raise Stopped(f"{name}: the delta stopped after {k} of {len(tasks)} part(s) partitioned")
            if got is None:
                raise CodexError(f"{name}: {entry.path}: no held copy has the records_root the "
                                 f"{side} snapshot lists ({entry.records_root[:16]}…)")
            (old_files if side == "previous" else new_files).append(task[2])
            if time.monotonic() - said_at >= 60:
                said_at = time.monotonic()
                say(f"[snapshot create] {name}: delta: {k + 1} of {len(tasks)} part(s) partitioned "
                    f"({parallel.rss_said()})")
        added, changed, gone = [], [], []
        listed = 0
        for b, (a, c, g) in enumerate(parallel.each_part(
                _join_bucket, [(old_files, new_files, b, name) for b in range(buckets)], limit=at_once)):
            if halt():
                raise Stopped(f"{name}: the delta stopped after {b} of {buckets} bucket(s) joined")
            added.append(a)
            changed.append(c)
            gone.append(g)
            # held now, and what create's serialization will add (`delta_bytes`)
            listed += sum(2 * sys.getsizeof(u) + 16 + DELTA_LISTED_BYTES + 2 * (len(u) + 4) for u in (*a, *c))
            listed += sum(2 * sys.getsizeof(u) + 16 + DELTA_TOMBSTONE_BYTES + 2 * (len(u) + 4) + 56
                          for u in g)
            if stated is not None and (b + 1) % max(1, buckets // 16) == 0:
                stated(floor + listed * buckets // (b + 1))
            if time.monotonic() - said_at >= 60:
                said_at = time.monotonic()
                say(f"[snapshot create] {name}: delta: {b + 1} of {buckets} bucket(s) joined "
                    f"({parallel.rss_said()})")
        say(f"[snapshot create] {name}: delta joined in {time.monotonic() - t0:.0f} s")
        delta = Delta(tuple(heapq.merge(*added)), tuple(heapq.merge(*changed)),
                      tuple(Tombstone(u, (reasons or {}).get(u, "withdrawn")) for u in heapq.merge(*gone)))
        del added, changed, gone
        if stated is not None:
            # THE SERIALIZATION AFTER IT (architecture, F3): to_dict's sorted
            # copies, the tombstones' dicts, the canonical JSON and its bytes
            stated(DELTA_FIXED_BYTES + delta_bytes(delta))
        return delta
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _first_pairs(paths: list[str], records_root: str):
    """`_pairs` of the first of `paths` that is that version, or None."""
    from pathlib import Path
    return next((t for t in (_pairs(Path(p), records_root) for p in paths) if t is not None), None)


def _pairs(path, records_root: str):
    """The part at `path` as an Arrow table of (uid, content hash as 16
    bytes) in record order — or None when its `records_root` is not the one
    given, i.e. it is not that version."""
    import pyarrow as pa
    from app.pack import records as pack_records
    from . import records as rec
    uids: list[str] = []
    hashes: list[str] = []
    for r in pack_records.iter_records(path):
        uids.append(r["uid"])
        hashes.append(r["content_hash"])
    if rec.records_root(hashes) != records_root:
        return None
    return pa.table({"uid": pa.array(uids, pa.string()),
                     "h": pa.array([bytes.fromhex(h) for h in hashes], pa.binary(16))})


def _join_delta(old: list, new: list, *, name: str, reasons: dict[str, str] | None = None) -> Delta:
    """`compute_delta` over two Arrow sides: a full outer hash join on the
    uid (Arrow's Acero join — the named, proven algorithm, no Python object
    per record until the lists of what changed are made)."""
    import pyarrow as pa
    import pyarrow.compute as pc
    empty = pa.table({"uid": pa.array([], pa.string()), "h": pa.array([], pa.binary(16))})
    prev = pa.concat_tables(old) if old else empty
    cur = pa.concat_tables(new) if new else empty
    for side, t in (("previous", prev), ("current", cur)):
        if t.num_rows and pc.count_distinct(t["uid"]).as_py() != t.num_rows:
            raise CodexError(f"{name}: a uid stands in two parts of the {side} snapshot; "
                             f"a record has one identity (09 §9.5)")
    j = cur.rename_columns(["uid", "new"]).join(
        prev.rename_columns(["uid", "old"]), keys="uid", join_type="full outer")
    added = j.filter(pc.is_null(j["old"]))["uid"].to_pylist()
    gone = j.filter(pc.is_null(j["new"]))["uid"].to_pylist()
    both = j.filter(pc.and_(pc.is_valid(j["old"]), pc.is_valid(j["new"])))
    changed = both.filter(pc.not_equal(both["old"], both["new"]))["uid"].to_pylist()
    del j, both
    return Delta(tuple(sorted(added)), tuple(sorted(changed)),
                 tuple(Tombstone(u, (reasons or {}).get(u, "withdrawn")) for u in sorted(gone)))


def drop_replaced(shard_dir, previous: "Snapshot | None", current: "Snapshot") -> int:
    """Where the origin REPLACES IN PLACE, the previous snapshot's versions
    the build kept for this snapshot's delta (`shard.keep_superseded(...,
    until_next_snapshot=True)`) go once this snapshot is frozen: they can no
    longer be checked against the source (01 promise 7, 02 §2.3). Where the
    origin keeps its history they are kept. The number dropped."""
    from pathlib import Path
    from . import shard as shard_mod
    shard_dir = Path(shard_dir)
    if previous is None or shard_mod.origin_keeps_history(shard_dir):
        return 0
    now = {e.path: e.root for e in (*current.shards, *current.relations, *current.figures)}
    n = 0
    for e in (*previous.shards, *previous.relations, *previous.figures):
        if now.get(e.path) == e.root:
            continue
        kept = shard_mod.superseded_name(shard_dir / e.path, previous.snapshot_id)
        if kept.is_file():
            kept.unlink()
            n += 1
    return n


def drop_past_baseline(shard_dir, previous: "Snapshot | None", current: "Snapshot") -> int:
    """Where the origin keeps its history until its next period
    (`history-until-baseline`, 06 §6.2, amended 2026-11-07, operator: C —
    PubMed's baseline year), the superseded versions every record of which
    names a period before the current version's go once this snapshot is
    frozen: the origin removed the files that verified them
    (`shard.drop_past_period`, 01 promise 7, 02 §2.3). Only the parts this
    snapshot re-issued are judged: a part it did not re-issue has the same
    current version as at the last freeze, which judged it, so the cost
    follows the work. Run again on an identical re-freeze, which finishes a
    stopped one; the parts in the parse pool, one task each. The files
    dropped (relations and figures with their parts)."""
    from pathlib import Path
    from app.engines import parallel
    from . import shard as shard_mod
    shard_dir = Path(shard_dir)
    if previous is None or shard_mod.period_rule(shard_dir) is None:
        return 0
    before = {e.path: e.root for e in previous.shards}
    tasks = [(str(shard_dir / e.path), str(shard_dir)) for e in current.shards
             if before.get(e.path) != e.root]
    return sum(parallel.each_part(_drop_past_period_at, tasks))


def _drop_past_period_at(target: str, shard_dir: str) -> int:
    """One part of `drop_past_baseline`, in a child of the parse pool."""
    from pathlib import Path
    from . import shard as shard_mod
    rule = shard_mod.period_rule(Path(shard_dir))
    if rule is None:
        return 0
    return len(shard_mod.drop_past_period(Path(target), Path(shard_dir), rule))


def _say_past_baseline(name: str, dropped: int, log) -> None:
    if dropped:
        log(f"[snapshot create] {name}: {dropped} superseded version file(s) of an earlier origin "
            f"period dropped (the origin removed the files that verified them, 06 §6.2 "
            f"history-until-baseline)")


#: codex.json path -> (mtime_ns, container): the container read beside a
#: snapshot, once per Codex file (keyed on the path, CLAUDE.md)
_containers: dict[str, tuple[int, str]] = {}


def container_beside(snapshot_path) -> str:
    """The record parts' container of the collection whose SHARD holds this
    snapshot file (`<shard>/snapshots/<id>.json` → `<shard>/codex.json`,
    09 §9.3 `slicing.container`); "jsonl" where there is no Codex beside it
    or it declares none. The Codex is the first file a SHARD holds and the
    first a fetcher lands, so a snapshot read from a tree always finds it."""
    import json
    from pathlib import Path
    p = Path(snapshot_path)
    codex = p.parent.parent / "codex.json"
    try:
        mtime = codex.stat().st_mtime_ns
    except OSError:
        return "jsonl"
    hit = _containers.get(str(codex))
    if hit is not None and hit[0] == mtime:
        return hit[1]
    try:
        slicing = json.loads(codex.read_bytes()).get("slicing") or {}
        container = str(slicing.get("container") or "jsonl") if isinstance(slicing, dict) else "jsonl"
    except (OSError, ValueError, AttributeError):
        container = "jsonl"
    _containers[str(codex)] = (mtime, container)
    return container


#: 09 §9.4's top-level keys, by version; `origin_run` optional in both (an
#: older snapshot never carries it, and a reader of either may meet it)
_KEYS = {1: frozenset({"kind", "version", "collection_id", "snapshot_id", "previous", "shards",
                       "relations", "files", "delta"})}
_KEYS[2] = _KEYS[1] | {"figures"}
_OPTIONAL = frozenset({"origin_run"})


def _checked_run(run: Any, snapshot_id: Any) -> str:
    """09 §9.4 `origin_run`: a string naming the origin's run. Refused
    otherwise — null included, which is a third shape the format does not
    have (the key is absent where there is no run)."""
    if not isinstance(run, str) or not run or run != run.strip():
        raise CodexError(f"snapshot {snapshot_id!r}: origin_run is the origin's run as a string "
                         f"(09 §9.4, \"20261101\"), got {run!r}")
    return run


def _known_keys(d: dict) -> None:
    """09 §9.18: "in a hashed or signed object an unknown key is refused,
    both on write and on read". The loader used to DROP one — so a snapshot
    with a key this build does not know was re-serialised without it and
    hashed otherwise than its file, and `share fetch` called its producer a
    liar (the chain "does not link") instead of saying what it met."""
    allowed = _KEYS.get(d.get("version"), _KEYS[2]) | _OPTIONAL
    unknown = sorted(set(d) - allowed)
    if unknown:
        raise CodexError(f"snapshot {d.get('snapshot_id')!r}: unknown field(s) "
                         f"{', '.join(unknown)} (09 §9.18: refused, never skipped)")
    if "origin_run" in d:
        _checked_run(d["origin_run"], d.get("snapshot_id"))


def _load(raw: bytes, container: str = "jsonl") -> Snapshot:
    import json
    d = json.loads(raw)
    if d.get("kind") != SNAPSHOT_KIND:
        raise CodexError(f"not a snapshot: kind={d.get('kind')!r}")
    if d.get("version") not in SNAPSHOT_VERSIONS_READ:
        raise CodexError(f"unsupported snapshot version {d.get('version')!r}")
    _known_keys(d)
    return Snapshot(
        collection_id=d["collection_id"], snapshot_id=d["snapshot_id"],
        previous=d["previous"],
        shards=tuple(Shard(**s, container=container) for s in d["shards"]),
        delta=Delta(tuple(d["delta"]["added"]), tuple(d["delta"]["changed"]),
                    tuple(Tombstone(**t) for t in d["delta"]["tombstoned"])),
        relations=tuple(RelationShard(**r) for r in d["relations"]),
        # absent in version 1, which IS version 1 — never null, never a
        # missing key to be guessed at
        figures=tuple(FiguresShard(**f) for f in d.get("figures") or ()),
        files=d["files"],
        version=int(d["version"]),
        origin_run=d.get("origin_run"))


#: (file, container) -> (its full stat when read, the header: the delta
#: never read in it); a few files, the last used kept
_LOADED: "dict[tuple[str, str], tuple[tuple[int, int, int, int], Snapshot]]" = {}
_LOADED_MAX = 8
_loaded_lock = threading.Lock()
#: (file, container, full stat) -> the lock its one reader holds (single flight)
_reading: dict[tuple, threading.Lock] = {}


def _full_stat(p) -> tuple[int, int, int, int]:
    """(inode, size, mtime_ns, ctime_ns) — `cursor.full_stat`'s key, git's
    index fields: a rename brings another inode, and ctime cannot be set
    back by utime()."""
    st = os.stat(p)
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _view(snap: Snapshot) -> Snapshot:
    """A caller's own view of a SHARED header: the immutable lists shared,
    the delta a fresh `LazyDelta` (a delta it reads is parsed into its view
    and leaves with it, never held by the cache)."""
    import copy
    view = copy.copy(snap)
    object.__setattr__(view, "delta", snap.delta.fresh())   # type: ignore[union-attr]
    return view


def load(path, container: str | None = None) -> Snapshot:
    """A snapshot from its file. A file in canonical form (every file this
    platform writes) is read with its delta left in the file (`LazyDelta`)
    and its hash taken from its bytes; anything else is parsed whole. The
    parts' container is the Codex's beside the file (`container_beside`)
    unless the caller says.

    ONE READ PER FILE IDENTITY, SHARED (München and architecture,
    2026-12-09: 30 callers each loaded and hashed the file anew — the
    promotion of wikipedia's 26,776 parts read its 1.32 GB 2026-10.json once
    a part, the stats-publisher the newest snapshot once a beat). A canonical
    file's header is kept by its full stat (`_full_stat`) and read by one
    caller at a time (single flight); every caller gets its own VIEW
    (`_view`): the frozen lists and `files` shared — no caller writes them —
    the delta its own. A file parsed whole (not canonical) holds its delta
    in memory and is never kept. A file that changed while it was read is
    not kept either."""
    from pathlib import Path
    p = Path(path)
    if container is None:
        container = container_beside(p)
    try:
        ident = _full_stat(p)
    except OSError:
        return _read(p, container)                      # its own error, as before
    key = (str(p), container)
    with _loaded_lock:
        hit = _LOADED.get(key)
        if hit is not None and hit[0] == ident:
            _LOADED[key] = _LOADED.pop(key)              # the last used
            return _view(hit[1])
        flight = (*key, ident)
        lock = _reading.setdefault(flight, threading.Lock())
    try:
        with lock:
            with _loaded_lock:
                hit = _LOADED.get(key)
            if hit is not None and hit[0] == ident:
                return _view(hit[1])
            snap = _read(p, container)
            if not isinstance(snap.delta, LazyDelta):
                return snap
            try:
                same = _full_stat(p) == ident
            except OSError:
                same = False
            if same:
                with _loaded_lock:
                    _LOADED.pop(key, None)
                    _LOADED[key] = (ident, snap)
                    while len(_LOADED) > _LOADED_MAX:
                        _LOADED.pop(next(iter(_LOADED)))
            return _view(snap)
    finally:
        with _loaded_lock:
            if _reading.get(flight) is lock:
                del _reading[flight]


def _read(p, container: str) -> Snapshot:
    """`load`'s read of the file itself."""
    import mmap
    with open(p, "rb") as f:
        if p.stat().st_size == 0:
            return _load(b"", container)
        # mapped, not read: the file's pages are the page cache's, hashed
        # and searched in place, so a 709 MB snapshot costs no 709 MB copy
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as raw:
            lazy = _load_lazy(p, raw, container)
            if lazy is not None:
                return lazy
            return _load(raw[:], container)


def _load_lazy(path, raw, container: str = "jsonl") -> Snapshot | None:
    """Canonical JSON sorts its keys, so `delta` follows `collection_id`
    and is followed by `figures` (version 2) or `files` (version 1); its
    span is found by those two markers, which no uid or reason can hold.
    None when the bytes are not canonical — then the caller parses whole."""
    import json
    import hashlib
    head = b'{"collection_id":'
    if raw[:len(head)] != head or raw[-1:] != b"}" or b"\n" in raw[:4096]:
        return None
    i = raw.find(b',"delta":')
    if i < 0:
        return None
    start = i + len(b',"delta":')
    end = -1
    for marker in (b',"figures":', b',"files":'):
        end = raw.find(marker, start)
        if end >= 0:
            break
    if end < 0 or raw[start:start + 1] != b"{" or raw[end - 1:end] != b"}":
        return None
    try:
        d = json.loads(raw[:start] + b"{}" + raw[end:])
    except ValueError:
        return None
    if d.get("kind") != SNAPSHOT_KIND:
        raise CodexError(f"not a snapshot: kind={d.get('kind')!r}")
    if d.get("version") not in SNAPSHOT_VERSIONS_READ:
        raise CodexError(f"unsupported snapshot version {d.get('version')!r}")
    _known_keys(d)
    snap = Snapshot(
        collection_id=d["collection_id"], snapshot_id=d["snapshot_id"], previous=d["previous"],
        shards=tuple(Shard(**s, container=container) for s in d["shards"]),
        delta=LazyDelta(path, start, end),             # type: ignore[arg-type]
        relations=tuple(RelationShard(**r) for r in d["relations"]),
        figures=tuple(FiguresShard(**f) for f in d.get("figures") or ()),
        files=d["files"], version=int(d["version"]), origin_run=d.get("origin_run"))
    h = hashlib.sha256()
    for at in range(0, len(raw), 1 << 22):
        h.update(raw[at:at + (1 << 22)])
    object.__setattr__(snap, "_raw_hash", "sha256:" + h.hexdigest())
    return snap


#: threads reading the parts' indexes for a first snapshot's delta
FIRST_DELTA_READERS = 8


def _first_delta(shard_dir, shards) -> Delta:
    """A first snapshot's delta — every record added, nothing changed or
    tombstoned — from the uids alone: what `compute_delta(None,
    _content_hashes(...))` gives, without holding a content hash per record.
    A uid read twice counts once, as the map's key did.

    FROM EACH PART'S OWN INDEX, by threads (operator, 2026-10-30:
    "multi threading is a must"): the trailing index lists every uid the
    part holds (a part with a uid twice is refused when written), so no
    record is decoded. Decoding every record in one thread was the whole
    cost of wikipedia-v8's first snapshot: 52.9 M records, 43-57 min."""
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from app.pack import records as pack_records
    paths = [Path(shard_dir) / s.path for s in shards]
    paths = [p for p in paths if p.is_file()]
    uids: list[str] = []
    with ThreadPoolExecutor(max_workers=FIRST_DELTA_READERS, thread_name_prefix="first-delta") as ex:
        for got in ex.map(lambda p: list(pack_records.read_index(p).uids), paths):
            uids.extend(got)
    uids.sort()
    added = tuple(u for k, u in enumerate(uids) if k == 0 or uids[k - 1] != u)
    del uids
    return Delta(added, (), ())


def _content_hashes(shard_dir, shards) -> dict[str, str]:
    """uid → content_hash over the shards named, read from the SHARD."""
    from pathlib import Path
    from app.pack import records as pack_records
    out = {}
    for s in shards:
        p = Path(shard_dir) / s.path
        if not p.is_file():
            continue
        for r in pack_records.iter_records(p):
            out[r["uid"]] = r["content_hash"]
    return out


def _relation_shards(shard_dir, shards) -> tuple[RelationShard, ...]:
    """One beside each record shard of the same slice and number, where the
    plugin wrote any (09 §9.14). `()` when the collection has none."""
    from pathlib import Path
    from . import shard as shard_mod
    out = []
    for s in shards:
        p = Path(shard_dir) / shard_mod.relations_path(s.slice, s.n)
        if not p.is_file():
            continue
        root, size = shard_mod.file_root(p)
        out.append(RelationShard(slice=s.slice, n=s.n, root=root,
                                 edges=_count_edges(p), bytes=size))
    return tuple(out)


def _count_edges(path) -> int:
    from app.pack import records as pack_records
    return sum(1 for _ in pack_records.iter_records(path))


def _figures_shards(shard_dir, codex, shards, *, held=None) -> tuple[FiguresShard, ...]:
    """One beside each record shard of the same slice and number (09 §9.5).
    `()` for a `record_line` 1 collection, which has no plates by
    definition and must not be made to look as though it might.

    A MISSING container is refused, not skipped. The build writes shard and
    container together, so a shard whose records name plates and whose
    container is absent means the two came apart — and a snapshot that
    quietly omitted it would publish records naming plates no peer could
    ever fetch, which is exactly what §9.4's "a file no snapshot lists is
    not served" makes unrecoverable.
    """
    from pathlib import Path
    from . import shard as shard_mod, figures as figures_mod

    # every line that carries `figures` (09 §9.5: 2, and 3 — 2 with
    # `origin_gaps`); until 2026-12-11 `!= 2`, so a line-3 collection (the
    # Met) published snapshots listing no container and no peer could fetch
    # a plate its records name
    if int(getattr(codex, "record_line", 1) or 1) < 2:
        return ()
    # ORIGIN-ONLY figures (04 §4.4, 09 §9.3): RAGE's line, never decided here
    # (operator, 2026-12-11: "This must be enforced by RAGE")
    from app.rage import origin_only as rage_origin_only
    line = rage_origin_only.figures_line(shard_dir, codex, shards, _names_no_figures)
    if line is not None:
        return line
    # `held`: what `create` already found, before anything was written
    held = _figures_held(shard_dir, shards) if held is None else held

    # A CONTAINER IS NEVER READ WHOLE (2026-12-11: the Met's twelve run to
    # 4-53 GB, 280 GB in all; `read_bytes` here killed the snapshot at its
    # 16 GiB cap the first time it ran for a line-3 collection). Its root is
    # `pieces_root_of`, a block at a time, its size `stat`; the index is read
    # from the footer. The containers are hashed side by side: hashlib leaves
    # the GIL, so threads use the cores (CLAUDE.md, "multi-threading is a must").
    def one(sp):
        s, p = sp
        root, size = shard_mod.file_root(p)
        return FiguresShard(slice=s.slice, n=s.n, root=root,
                            figures=len(figures_mod.read_index(p)), bytes=size)
    if len(held) <= 1:
        return tuple(one(sp) for sp in held)
    from concurrent.futures import ThreadPoolExecutor
    from app.store import config
    # the cores this process may use, not the host's (config.available_cpus)
    with ThreadPoolExecutor(max_workers=min(len(held), config.available_cpus(), 8),
                            thread_name_prefix="figures-root") as pool:
        return tuple(pool.map(one, held))


def _figures_first(shard_dir, codex, shards) -> list | None:
    """`_figures_held` where the snapshot will list containers (a line that
    carries figures, not origin-only: `_figures_shards`'s own two tests);
    None where it lists none. Presence alone: the containers are hashed
    last, by `_figures_shards`, as before."""
    if int(getattr(codex, "record_line", 1) or 1) < 2:
        return None
    from app.rage import origin_only as rage_origin_only
    if rage_origin_only.figures_line(shard_dir, codex, shards, _names_no_figures) is not None:
        return None
    return _figures_held(shard_dir, shards)


def _figures_held(shard_dir, shards) -> list:
    """(shard, container path) for every part whose figures container the
    SHARD holds; a part with none and records that name plates is REFUSED.

    A stat a part; a part's records are read only where its container is
    missing — and then only until the first that names a plate. `create`
    asks it BEFORE the delta and the relations (München, 2026-12-17:
    eurlex5-nemo-1024's snapshot wrote 4,510,774 relation edges in 26,177
    parts over 25 minutes and was then refused for a missing container,
    known from a stat). The refusal counts the parts with no container, so
    the scale of the hole is said at once."""
    from pathlib import Path
    from . import shard as shard_mod
    held, without = [], []
    for s in shards:
        p = Path(shard_dir) / shard_mod.figures_path(s.slice, s.n)
        (held if p.is_file() else without).append((s, p))
    for s, p in without:
        # A shard whose every record has `figures: []` — a slice of
        # books published without plates — writes no container, and
        # that is the one absence that is not a fault.
        if _names_no_figures(Path(shard_dir) / s.path):
            continue
        raise CodexError(
            f"{s.slice}/{s.n:05d}: the shard's records name plates and "
            f"{shard_mod.figures_path(s.slice, s.n)} is missing "
            f"({len(without)} of the {len(shards)} part(s) have no figures container; "
            f"a part whose records name no plate needs none). A container is "
            f"written with its shard (09 §9.5): rebuild rather than publish records "
            f"naming plates nothing holds — or, for parts seeded from another "
            f"collection before eb6fd088 (2026-12-17), seed again from it: a seed "
            f"carries the containers it holds and its snapshot did not list")
    return held


def _names_no_figures(shard_path) -> bool:
    from pathlib import Path
    from app.pack import records as pack_records
    if not Path(shard_path).is_file():
        return True
    return all(not r.get("figures") for r in pack_records.iter_records(shard_path))


#: the commit from which every line that carries figures lists its
#: containers (`_figures_shards`); a snapshot made before it at
#: `record_line` 3 lists none
FIGURES_LISTED_FROM = "32fd6019 (2026-12-11)"


def figures_unlisted(shard_dir, codex, snap: "Snapshot") -> list[str]:
    """The parts of `snap` whose figures container this SHARD holds and the
    snapshot does not list (`slice/NNNNN`): `[]` for a snapshot that lists
    what it should, a `record_line` 1 collection, and one whose figures
    RAGE keeps origin-only (no snapshot of it lists any).

    THE OLDER SNAPSHOT'S HOLE (EUR-Lex5 and eurlex5-nemo-1024, 2026-12-17:
    "0 distinct image(s)"): until FIGURES_LISTED_FROM a `record_line` 3
    snapshot listed no container, so its images were counted as none, no
    peer could fetch one, and the figures check passed. A stat a part,
    nothing read; the remedy is a new snapshot, which lists them."""
    from pathlib import Path
    from app.rage import origin_only as rage_origin_only
    from . import shard as shard_mod
    from .codex import FIGURES_FROM_LINE
    if int(getattr(codex, "record_line", 1) or 1) < FIGURES_FROM_LINE:
        return []
    # all or none: `_figures_shards` lists every container the SHARD holds
    # or refuses, so a snapshot listing any is whole; only one made before
    # FIGURES_LISTED_FROM lists none while its SHARD holds some
    if snap.figures or not rage_origin_only.figures_listed(codex):
        return []
    return [f"{s.slice}/{s.n:05d}" for s in snap.shards
            if (Path(shard_dir) / shard_mod.figures_path(s.slice, s.n)).is_file()]


def unlisted_said(name: str, shard_dir, codex, snap: "Snapshot", parts: list[str]) -> str:
    """The plain words for `figures_unlisted`'s parts, with the command that
    makes the snapshot which lists them (RULE 2: what would supply it)."""
    sid = within_hint(shard_dir, codex, snap.snapshot_id)
    make = (f"`louise hold snapshot create {name} --snapshot {sid}`" if sid
            else f"`louise hold snapshot create {name}` (the next period's)")
    return (f"{name}: snapshot {snap.snapshot_id} lists no figures container for {len(parts)} part(s) "
            f"whose container the SHARD holds (first: {parts[0]}): a record_line "
            f"{getattr(codex, 'record_line', None)} snapshot made before {FIGURES_LISTED_FROM} listed "
            f"none, so its images count as 0 and no peer can fetch one. A new snapshot lists them, "
            f"its records unchanged: {make}")


def _seal_lists(shard_dir, snapshot_id: str) -> list[str]:
    """The trusted lists the snapshot's seals name (`seals/lists/<sha256>.xml`):
    they travel in its seals member, so a peer can judge the seals offline
    (09 §9.15, §9.16, amended 2026-10-08). Required once the seals file
    names them — a seals member without its lists is unverifiable."""
    import json
    from . import shard as shard_mod
    p = shard_dir / shard_mod.seals_path(snapshot_id)
    if not p.is_file():
        return []
    try:
        doc = json.loads(p.read_bytes())
    except ValueError:
        return []                       # the seals check reports a member that does not read
    out = set()
    for e in doc.get("entries") or []:
        tl = e.get("trusted_list") or {}
        for k in ("tl_sha256", "lotl_sha256"):
            if isinstance(tl.get(k), str) and tl[k].startswith("sha256:"):
                out.add(shard_mod.trusted_list_path(tl[k]))
    return sorted(out)


def _files(shard_dir, codex, snapshot_id: str | None = None) -> dict:
    """Every whole-collection member with its transport root (09 §9.4).

    ALL FIVE of §9.4's entries, and the reason is 07 §7.8: "`share` refuses
    a SHARD directory holding a file that neither the Codex names, nor a
    snapshot of the chain lists — as a shard or in its `files` (09 §9.4)".
    So a member left out here does not merely go unserved; it makes the
    whole SHARD unshareable. That became live the day `create` started
    writing `calibration/<set>.safetensors`, which is why the two
    calibration entries are here and are not nullable — §9.4 gives "or
    null" to LICENSE-TERMS and to seals, and to nothing else.
    """
    from pathlib import Path
    from . import shard as shard_mod

    member, sig = shard_mod.calibration_paths(codex.space.calibration.set)
    required = [shard_mod.VALIDATION_PATH, member, sig]
    # the family map a slicing names (09 §9.4, amended 2026-10-24): required
    # where the Codex names one — its records' slices are read through it
    from app.pack import slicing as slicing_mod
    named = slicing_mod.family_map_of(getattr(codex, "slicing", None))
    if named is not None:
        required.append(slicing_mod.map_member(named))
    # `LICENSE-TERMS`, and a step-sister's `LICENSE-TERMS-OWN` beside it (09
    # §9.4, §9.13, amended 2026-12-06): null where green, absent elsewhere
    nullable = [path for path, _pin in shard_mod.terms_members(codex)]
    if snapshot_id is not None:
        nullable.append(shard_mod.seals_path(snapshot_id))
        required += _seal_lists(Path(shard_dir), snapshot_id)

    hint = {shard_mod.VALIDATION_PATH: " — run `hold records validation`"}

    out: dict = {}
    for name in required + nullable:
        p = Path(shard_dir) / name
        if p.is_file():
            root, size = shard_mod.file_root(p)
            out[name] = {"root": root, "bytes": size}
        elif name in nullable:
            out[name] = None            # green: no terms; unsealed: no seal
        else:
            raise CodexError(
                f"{name} is missing from the SHARD and 09 §9.4 lists it in "
                f"every snapshot's `files` without allowing null"
                f"{hint.get(name, '')}. A snapshot that omits it makes the "
                f"SHARD unshareable (07 §7.8), and one that named a file that "
                f"is not there would be worse")
    return out


def closed_parts(snap: "Snapshot | None", records_per_shard: int) -> dict[str, dict[int, tuple[str, str]]]:
    """{slice: {n: (first_id, last_id)}} — the parts `snap` lists that are
    CLOSED (02 §2.2): every part of a slice but its last, and the last too
    when it holds `records_per_shard` records. The next build cuts these
    where they ended (app/pack/build.py `pack_slices`)."""
    out: dict[str, dict[int, tuple[str, str]]] = {}
    if snap is None:
        return out
    by_slice: dict[str, list[Shard]] = {}
    for s in snap.shards:
        by_slice.setdefault(s.slice, []).append(s)
    for slice_, parts in by_slice.items():
        parts.sort(key=lambda s: s.n)
        last = parts[-1]
        for s in parts:
            if s is not last or s.records >= records_per_shard:
                out.setdefault(slice_, {})[s.n] = (s.first_id, s.last_id)
    return out
