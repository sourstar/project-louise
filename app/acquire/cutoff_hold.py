"""THE FETCH HOLD AT A PERIOD'S CUTOFF (06 §6.2 record-date, 09 §9.4;
operator, 2026-12-12: "B, build the fixes and the weekly snapshots").

An origin that REPLACES a record in place and dates it by its LAST CHANGE
(the Met's `metadataDate`, the Louvre's `modified`; app/pack/cutoff.py
`REFUSES_PAST_CUTOFF`) leaves no way to set aside a record changed after a
period's cutoff. Its state at the cutoff is gone. So a build to that period
refuses such a record (app/pack/build.py), and this module keeps one from
landing.

From a period's cutoff until that period's snapshot is held, the
collection's fetch is HELD:
- a pass that would start is not started (`CutoffHold`);
- a pass running at the cutoff ends at its unit (`deadline`).
Deferral is not failure. `CutoffHold` is a `ListingDeferred`: the worker asks
again in `RETRY_S`, and `louise` exits 3, so supervise-pass waits. The
update pass's live chain (app/hold/update.py `live_target`, run at night by
the worker's update keeper) makes the period's snapshot after the cutoff,
and then the fetch goes on.

The hold starts `MARGIN_S` before the cutoff by our clock, because the
origin's clock and ours differ. A unit's record is dated when its answer is
read, and that happens at the start of the unit.

BOUNDED: a hold never lasts more than `HOLD_MAX_S` past its cutoff — a
week, the cadence of the snapshots within a period, so a hold delays no
record longer than the next snapshot would have. The keeper builds at
night only (`update.window_open`), and the Met's cutoff, 00:00 in New York,
is 06:00 on the node, the night's end: its build starts the next night and
may need several. A period whose snapshot was not made by then is made
when no record past its cutoff landed meanwhile; where one did, its build
refuses it (`PastCutoff`), the period is recorded MISSED, and the next
period's snapshot follows. The fetch is not held for a snapshot nothing
will make, and the keeper says so each time.

NOT HELD: a collection that holds no snapshot yet (its first takes the id it
is given, 09 §9.4), and every collection whose records are cut by what was
FETCHED rather than per record (a dump, update files) or that an origin dates
by when the record entered (Gutenberg's `issued`, whose late records a build
simply leaves out).

THE STANDARD ALTERNATIVE: a copy-on-write snapshot of the corpus directory
at the cutoff (ZFS `zfs snapshot`, which the node's pools already are) would
let the fetch go on while the build reads the frozen view. Adopting it means
putting a pool name into the app and knowing the dataset of every corpus. It
would pay once a hold costs real fetch time, measured against the Met's
build length. Until then, a hold of a few hours at a month's turn is cheaper
than that coupling."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .engine import ListingDeferred

#: how often a held fetch is asked again
RETRY_S = 1800.0
#: the most a hold lasts past its cutoff (see the docstring: BOUNDED)
HOLD_MAX_S = 7 * 24 * 3600.0
#: how far ahead of the cutoff, by our clock, a hold begins
MARGIN_S = 120.0
#: the result's `restart` for a pass the cutoff ended (app/node/worker.py arms
#: the fetch again, which is held until the snapshot is made)
CUTOFF_RESTART = "the period's cutoff"


class CutoffHold(ListingDeferred):
    """A fetch held at a period's cutoff until its snapshot is made: a
    deferral (app/node/worker.py, app/surfaces/louise.py `_is_deferral`), never a failure."""

    def __init__(self, message: str, retry_in: float, period: str) -> None:
        super().__init__(message, retry_in)
        self.period = period


@dataclass(frozen=True)
class Hold:
    """What the cutoff says of a collection's fetch now. `period` is the
    period whose snapshot the fetch waits for (None: not held), with its
    `cutoff`; `ends` is the instant a pass started now must end at: the next
    hold's start, or, while held, its bound."""

    period: str | None
    cutoff: datetime | None
    ends: datetime

    @property
    def held(self) -> bool:
        return self.period is not None

    def words(self, name: str) -> str:
        return (f"{name}: the fetch waits for snapshot {self.period}: its period closed at "
                f"{self.cutoff.isoformat()} and its origin replaces a record in place, so nothing "
                f"may land before that period's snapshot is made (app/acquire/cutoff_hold.py; the "
                f"snapshot keeper makes it; held at most until {self.ends.isoformat()})")


def subject(codex) -> bool:
    """Whether a collection's fetch is held at its cutoffs: its Codex cuts by
    record date and its plugin's records are dated by their last change."""
    if codex is None:
        return False
    if getattr(getattr(codex, "origin", None), "cutoff_rule", None) != "record-date":
        return False
    from app.pack import cutoff as cutoff_mod
    return cutoff_mod.refuses(getattr(codex, "plugin", None))


def _cutoff(codex, period: str) -> datetime:
    from app.hold import snapshot as sn
    return sn.cutoff_instant(period, cadence=codex.update.cadence, day=codex.update.day,
                             clock=codex.origin.clock)


def closed_period(codex, at: datetime) -> str:
    """The newest period whose cutoff is at or before `at`. It follows
    `update.day` (`snapshot_id_for` reads the calendar alone)."""
    from zoneinfo import ZoneInfo

    from app.hold import snapshot as sn
    at = at.astimezone(ZoneInfo(codex.origin.clock))
    period = sn.snapshot_id_for(at, codex.update.cadence)
    while _cutoff(codex, period) > at:
        period = sn.previous_candidates(period)[0]
    return period


def hold_of(shard_dir, codex, *, now: datetime | None = None) -> Hold | None:
    """The hold of the collection whose SHARD is `shard_dir`; None where it
    is not a subject or holds no snapshot."""
    from zoneinfo import ZoneInfo

    from app.hold import snapshot as sn
    if not subject(codex):
        return None
    held = sn.held_ids(shard_dir)
    if not held:
        return None
    clock = ZoneInfo(codex.origin.clock)
    now = (now or datetime.now(clock)).astimezone(clock)
    ahead = now + timedelta(seconds=MARGIN_S)
    closed = closed_period(codex, ahead)
    cut = _cutoff(codex, closed)
    bound = cut + timedelta(seconds=HOLD_MAX_S)
    following = _cutoff(codex, sn.next_snapshot_id(closed)) - timedelta(seconds=MARGIN_S)
    if sn.period_of(held[-1]) < closed and now < bound:
        return Hold(closed, cut, min(bound, following))
    return Hold(None, None, following)


def hold(collection, *, now: datetime | None = None) -> Hold | None:
    """`hold_of` for a collection (its Codex and its SHARD under
    `<LOUISE_ROOT>/collections`)."""
    codex = getattr(collection, "codex", None)
    if collection is None or not subject(codex):
        return None
    from app.engines import collections as collections_mod
    from app.hold import collection as col
    shard = col.shard_dir_of(collections_mod.louise_root() / "collections", collection.name)
    return hold_of(Path(shard), codex, now=now)


def check(collection, *, now: datetime | None = None) -> Hold | None:
    """Raises `CutoffHold` where the collection's fetch is held now; else the
    hold (its `ends` bounds a pass started now) or None."""
    h = hold(collection, now=now)
    if h is not None and h.held:
        raise CutoffHold(h.words(collection.name), RETRY_S, h.period)
    return h


class StopAt:
    """is_set() when the caller's stop is, or once `at` (an epoch) passed: a
    pass running at the next cutoff ends at its unit. `passed` says which."""

    def __init__(self, stop, at: float) -> None:
        self._stop, self._at = stop, at

    @property
    def passed(self) -> bool:
        return time.time() >= self._at

    def is_set(self) -> bool:
        return (self._stop is not None and self._stop.is_set()) or self.passed
