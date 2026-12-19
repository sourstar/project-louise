"""Which switch holds which fetch: the door (app/fetch_switches.toml;
docs/notes/architecture-layout.md §5.8, "starting or continuing a fetch").

    switches() / fetchers()         the table
    before(f) / in_flight(f)        the switches fetcher `f` heeds, in its row's order
    mode_fetches(state)             does the node, in this mode, fetch at all?
    read(node_con)                  the node's switches, read once: a Reading
    held(f, name, at=…)             the switch that holds `f` for collection `name` now, or None
    holding(f, at)                  the names `f`'s row lets the pause and the freeze hold

WHAT IS ASKED HERE AND WHAT IS NOT. Three of the six switches are the node's
store's (the mode, a collection's pause, its freeze: app/store/node_state.py), one
is the collection's file's (`acquire_enabled`, which the caller holds and
passes as `origin_on`), and two are events only the running process has (its
stop, a collection's retirement). `held` answers for the first four. The
worker turns ALL SIX into the events a fetch in flight polls, from the same
row (`worker_acquire._fetch_stop`) — it reads the store once a round and a fetch's
stop is asked thousands of times a second.

`node_state.FETCH` is named here and nowhere else in app/ but where the
node's vector leg settles (tests/test_fetch_switches.py): a fetcher that
asks whether the mode fetches asks with its own name, and a name has a row.

THE STANDARD ALTERNATIVE (CLAUDE.md, "do not reinvent the wheel"): a table
of conditions against outcomes is a decision table, and its standard is the
OMG's DMN (Decision Model and Notation), with engines that evaluate one.
Adopting it means an engine as a dependency and the table in its XML, for
forty-odd cells that a TOML file and a loop state; it would pay if every
gate of the node (what a mode runs, a stage's rules, these) were one model
an operator edits and a tool checks for gaps and overlaps.
"""
from __future__ import annotations

import sqlite3
import tomllib
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache

from app import APP_DIR
from app.store import node_state

TABLE = APP_DIR / "fetch_switches.toml"

STOP, PAUSE, GONE, MODE, FREEZE, ORIGIN_OFF = "stop", "pause", "gone", "mode", "freeze", "origin-off"
#: the node's switches could not be read: a deferral, asked again — never a
#: licence to fetch ("a freeze is never lifted by a read that failed")
UNREAD = "unread"

CORPUS, ARCHIVE, INTAKE, UPDATE = "corpus", "archive", "intake", "update"
HISTORY, SOURCE_REFRESH, SOURCE_FIRST, ANCHOR = "history", "source-refresh", "source-first", "anchor"

BEFORE, IN_FLIGHT = "before", "in_flight"
PHASES = (BEFORE, IN_FLIGHT)
#: how an unheeded cell begins (the table's header says what each means)
UNHEEDED = ("through", "not", "reading", "open")


@dataclass(frozen=True)
class Switch:
    name: str
    what: str
    says: str
    #: it ends what runs and holds nothing back: there is no cell for it BEFORE a fetch
    ends_only: bool
    #: it says the collection is LEAVING the node's hands, not only "not now"
    leaves: bool


@dataclass(frozen=True)
class Fetcher:
    name: str
    what: str
    unit: str
    before: tuple[str, ...]
    before_at: str
    in_flight: tuple[str, ...]
    in_flight_at: str
    #: "<phase>.<switch>" -> "<path>:<function>: <spelling>", where the function reads the switch itself
    reads: dict[str, str]
    #: "<phase>.<switch>" -> "<kind>: <why>", for each switch the row does not heed
    unheeded: dict[str, str]

    def heeds(self, phase: str) -> tuple[str, ...]:
        return self.before if phase == BEFORE else self.in_flight


@lru_cache(maxsize=None)
def _table() -> tuple[tuple[Switch, ...], tuple[Fetcher, ...]]:
    data = tomllib.loads(TABLE.read_text(encoding="utf-8"))
    switches = tuple(Switch(name=s["name"], what=s["what"], says=s["says"],
                            ends_only=bool(s.get("ends_only", False)),
                            leaves=bool(s.get("leaves", False))) for s in data["switch"])
    fetchers = tuple(Fetcher(name=f["name"], what=f["what"], unit=f["unit"],
                             before=tuple(f["before"]), before_at=f["before_at"],
                             in_flight=tuple(f["in_flight"]), in_flight_at=f["in_flight_at"],
                             reads=dict(f.get("reads") or {}), unheeded=dict(f.get("unheeded") or {}))
                     for f in data["fetcher"])
    return switches, fetchers


def switches() -> tuple[Switch, ...]:
    return _table()[0]


def fetchers() -> tuple[Fetcher, ...]:
    return _table()[1]


def row(fetcher: str) -> Fetcher:
    """The fetcher's row. One with no row is refused: a download nobody
    answered the six switches for is what this table is against."""
    for f in fetchers():
        if f.name == fetcher:
            return f
    raise KeyError(f"{fetcher!r} is not a fetcher of {TABLE.name}: "
                   f"{', '.join(f.name for f in fetchers())}")


def before(fetcher: str) -> tuple[str, ...]:
    return row(fetcher).before


def in_flight(fetcher: str) -> tuple[str, ...]:
    return row(fetcher).in_flight


def leaving() -> tuple[str, ...]:
    """The switches that say a collection is leaving the node's hands — its
    pause, its retirement — in the table's order. A unit that BEGINS
    something for a collection asks these apart from the rest of its row: a
    freeze holds a fetch and begins nothing less."""
    return tuple(s.name for s in switches() if s.leaves)


def mode_fetches(state: str) -> bool:
    """Does the node — its mode, its network choice and the profile in force
    (`node_state.runs`: the strictest wins) — fetch anything now?"""
    return node_state.runs(state, node_state.FETCH)


@dataclass(frozen=True)
class Reading:
    """The node's switches as they were at one read."""
    state: str
    paused: frozenset[str]
    frozen: frozenset[str]


def read(node_con: sqlite3.Connection | None = None, *, state: str | None = None) -> Reading:
    """The mode, the paused and the frozen collections, in one opening of
    the node's store (`node_con`: one a long-lived thread holds). `state`:
    the mode the caller already read. Raises what the store raises: what an
    unreadable store means is the caller's to say, and `held` says UNREAD."""
    def of(con: sqlite3.Connection) -> Reading:
        return Reading(state=state if state is not None else node_state.worker_state(con),
                       paused=frozenset(node_state.paused_collections(con)),
                       frozen=frozenset(node_state.frozen_collections(con)))
    if node_con is not None:
        return of(node_con)
    with closing(node_state.connect()) as con:
        return of(con)


def held(fetcher: str, name: str, *, at: Reading | None = None, origin_on: bool = True,
         phase: str = BEFORE) -> str | None:
    """THE SWITCH THAT HOLDS `fetcher` FOR COLLECTION `name` NOW — the first
    thrown of those its row heeds in `phase`, in the row's order — or None:
    it may fetch. `at`: a `read()` the caller made for a whole beat (one
    read, asked per collection); without it the store is read now, and one
    that cannot be read answers UNREAD. `origin_on`: the collection's
    `acquire_enabled`, for a row that heeds it."""
    heeds = row(fetcher).heeds(phase)
    if at is None:
        try:
            at = read()
        except Exception:   # noqa: BLE001 — unread: nothing is fetched, asked again
            return UNREAD
    for switch in heeds:
        if switch == MODE and not mode_fetches(at.state):
            return MODE
        if switch == PAUSE and name in at.paused:
            return PAUSE
        if switch == FREEZE and name in at.frozen:
            return FREEZE
        if switch == ORIGIN_OFF and not origin_on:
            return ORIGIN_OFF
    return None


def holding(fetcher: str, at: Reading, *, phase: str = BEFORE) -> tuple[frozenset[str], frozenset[str]]:
    """`(paused, frozen)`: the collections the pause holds for this fetcher
    and those the freeze does — each empty where its row does not heed the
    switch. For a beat that treats the two differently (the intake from
    peers still reads a frozen collection's newer snapshot aside)."""
    heeds = row(fetcher).heeds(phase)
    return (at.paused if PAUSE in heeds else frozenset(),
            at.frozen if FREEZE in heeds else frozenset())
