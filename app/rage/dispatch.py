"""Model work by priority — docs/notes/scheduling.md §12.

THE LEVELS. Every request to a model server carries one, lowest first:
corpus embedding, then a query's steps IN THEIR ORDER — its translation, its
embedding, its rerank, its answer — so a query further along goes first
(operator, 2026-10-25: "Embedding shall have the lower priority and query
processing the highest; the subsequent steps of a query in process shall be
processed first to avoid wasting the effort spent for the previous steps";
the 2026-09-19 order put query embedding on top and chat below it). The
worker runs at CORPUS; the web process declares each call's
level with `interactive()`.

ONE GATE PER ENDPOINT. Every request to one model server passes that
server's gate, which admits at most the server's capacity at a time and
chooses who goes next: strictly by level, then — within a level — the
plugin that has had the least service time at this gate, then arrival. A
plugin that returns from idle starts level with whoever is active and
banks nothing while away (§10: idle costs neither the entitlement nor
earns credit). An unbounded gate (capacity None) admits at once: it orders
nothing, and exists so that bounding an endpoint is configuration, not code.

LEVELS ORDER WHERE REQUESTS MEET, AT A SHARED GATE: a query's steps among
themselves, and before corpus work, on one endpoint. AND CORPUS WORK STANDS
ASIDE FROM THE WHOLE CARD while any step of a person's query is live on the
node (operator, 2026-10-25): its next request waits while the claim below
is held, bounded by its own timeout (a deferral), and wakes on stop. A
request already sent finishes; a GPU request is not pre-empted. The night of
2026-10-24 showed what sharing the card cost a query: 130 of 5,792 reranks
refused with HTTP 500 and a person's rerank took 42.6 s, both beside
normattiva's re-embed (scheduling-log.md). This was tried once and removed
on 2026-09-20: alone on the card, token-by-token decoding let the Arc drop
its clock, so chat took 87-92 s at 990 MHz against 65-72 s beside corpus
work. What answers that is the GPU governor, which holds the clock at its
maximum for the claim's lifetime (64.2 s standing aside with the clock
pinned, docs/notes/scheduling.md §12).

THE CLAIM. The web process still holds a claim in `state/node.sqlite` while
any interactive call runs (`interactive()`). It is what the GPU governor
reads (app/engines/gpu_governor.py): the card's clock is pinned at its maximum for
the claim's lifetime, which is where chat's speed actually comes from.

BOUNDED. A wait at a gate ends at the request's own timeout, or when the
process stops (`stop_all`), with `GateTimeout` — an `httpx.ConnectTimeout`,
so every caller already treats it as the endpoint being busy: a deferral,
never an error written onto a document (CLAUDE.md: a pipeline thread never
waits without a bound).
"""
from __future__ import annotations

import contextvars
import itertools
import math
import os
import sqlite3
import threading
import time
import uuid
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from enum import IntEnum

import httpx

from ..store import config
from ..engines import room_timings


class Level(IntEnum):
    CORPUS = 0
    # A SEARCH MADE AHEAD of a question nobody has asked yet — a suggested
    # follow-up's pre-run (docs/notes/hands-free-voice.md §10.2; operator,
    # 2026-12-09, Q1 A): above the corpus, so the corpus's stand-aside for a
    # person's linger does not hold it back, and below every step of a
    # person's question, so at a shared gate any person goes first (`ahead`)
    AHEAD = 1
    # a query's steps, in order: the later step goes first
    TRANSLATE = 2
    QUERY = 3
    RERANK = 4
    CHAT = 5


class GateTimeout(httpx.ConnectTimeout):
    """Not admitted in time, or the process is stopping. The endpoint is
    busy with higher-priority work: a deferral for every caller."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class StoodAside(GateTimeout):
    """Corpus work stood aside for a person's query for its whole bound
    (`_stand_aside`): A WAIT FOR A PERSON, which ends with the node's claim —
    never the encoder's slowness or absence. Still a GateTimeout, so every
    caller that defers on one defers on it; the gate's look tells it apart
    (app/engines/run_check.py `for_a_person`) and backs nothing off for it (the node,
    2026-12-11: booked as a slow look, normattiva-nemo-1024's gate was asked
    again 4 min 43 s after the question's linger had ended)."""


# ---- the caller's level ----------------------------------------------------

_default_level = Level.QUERY
_ctx: contextvars.ContextVar[tuple[Level, str] | None] = \
    contextvars.ContextVar("louise_dispatch", default=None)


def set_default_level(level: Level) -> None:
    """The level of a request that declares none: CORPUS in the worker,
    whose unmarked calls are background work (sample proofs, checks);
    QUERY in the web, whose unmarked calls have a person waiting."""
    global _default_level
    _default_level = level


def current() -> tuple[Level, str]:
    got = _ctx.get()
    level, plugin = got if got is not None else (_default_level, "")
    return declared(level), plugin


def declared(level: Level) -> Level:
    """`level` as this caller declares it: AHEAD for every step of a
    person's question made inside `ahead()` (until a person picks it,
    `Ahead.promote`); the corpus stays the corpus."""
    a = _ahead.get()
    if a is not None and not a.promoted and level > Level.CORPUS:
        return Level.AHEAD
    return Level(level)


def header_for(level: Level) -> dict[str, str]:
    """The `Louise-Level` header of a request at `level` made outside the
    caller's declaration (a load's warm request), as this caller declares it."""
    return {LEVEL_HEADER: declared(level).name.lower()}


#: docs/09-formats.md §9.12, *the request's level*
LEVEL_HEADER = "Louise-Level"


def level_headers() -> dict[str, str]:
    """The header every request to a model endpoint carries: this caller's
    level, by name (`corpus`, `ahead`, `translate`, `query`, `rerank`, `chat`).

    ADVISORY, as the spec says: a model container may hold the card's clock
    while a request at `translate` or above is in flight (the model pool's front did,
    model-pool.md@c572c3b §11, until it retired on 2026-10-09), and no answer
    depends on it — an endpoint that ignores the header, as LocalAI does,
    loses nothing but speed. The GPU governor follows the node store's
    claim instead."""
    return {LEVEL_HEADER: current()[0].name.lower()}


@contextmanager
def working_as(level: Level, plugin: str = ""):
    """Declare the level and plugin of the requests made inside the block,
    on this thread (and on the threads the block hands context to — see
    `embeddings._embed_texts`)."""
    token = _ctx.set((Level(level), plugin))
    try:
        yield
    finally:
        try:
            _ctx.reset(token)
        except ValueError:
            # ENTERED IN ONE CONTEXT, LEFT IN ANOTHER. A block that spans the
            # `yield`s of a generator (llm.chat_stream) is stepped by
            # Starlette in its threadpool, and every step runs in a FRESH
            # COPY of the request's context. The value was set in the first
            # step's copy, which went with that step; in this one the
            # variable is what the request had, so there is nothing to put
            # back — and `reset` refuses a token from another Context.
            # Left to raise, it ended every streamed answer on the Ask page
            # with "[error: <Token … was created in a different Context]"
            # (operator, 2026-09-19), AFTER the gate and the claim had been
            # released correctly: only the message was wrong.
            pass


# ---- stopping --------------------------------------------------------------

_stopping = threading.Event()


def stop_all() -> None:
    """Wake every waiter with GateTimeout: the process is stopping, and a
    request not yet admitted is not a unit in flight (invariant 2)."""
    _stopping.set()
    for g in list(_gates.values()):
        with g._cv:
            g._cv.notify_all()


def reset() -> None:
    """Tests: forget every gate, the claim memo, the question's pending
    linger, the stand-aside counts, the stop, the default and the harness mark."""
    global _default_level, _harness
    _harness = False
    _stopping.clear()
    _gates.clear()
    _claim_seen.clear()
    with _board.lock:
        _board.until = 0.0
        _board.idle_since = float("-inf")
        _searches.update(live=0, ended=float("-inf"))
    with _stood_lock:
        _stood.clear()
    _default_level = Level.QUERY


# ---- the gates -------------------------------------------------------------

@dataclass
class _Waiter:
    level: Level
    plugin: str
    seq: int


@dataclass
class _LevelStats:
    admitted: int = 0
    waited_s: float = 0.0
    served_s: float = 0.0


@dataclass
class Gate:
    name: str
    capacity: int | None
    _cv: threading.Condition = field(default_factory=threading.Condition)
    _busy: int = 0
    _waiting: list = field(default_factory=list)
    _served: dict = field(default_factory=dict)      # plugin -> seconds
    _active: Counter = field(default_factory=Counter)
    _seq: itertools.count = field(default_factory=itertools.count)
    stats: dict = field(default_factory=dict)          # Level -> _LevelStats
    # WHAT EACH PLUGIN REALLY HELD THE SERVER FOR, seconds, never adjusted:
    # `_served` is the fair-share account, which `_join` raises to the
    # least-served present plugin, so it is no measurement. The card
    # recorder (app/rage/card_record.py, I2 of gpu-saturation-plan.md) reads
    # this, the requests still running included, so a 30 s request shows
    # second by second, not all at its end.
    _held: dict = field(default_factory=dict)        # plugin -> seconds, finished requests
    _running: dict = field(default_factory=dict)     # seq -> (plugin, began)
    # THE CAPACITY EACH PLUGIN'S CALLER DECLARED (its recipe's concurrency).
    # The gate admits the largest declared by the plugins using it NOW —
    # running or waiting — and `capacity` only when none of them declared.
    # Until 2026-11-01 `gate()` set `capacity` to whatever the latest caller
    # passed, so two collections with different concurrency on one URL
    # flipped it back and forth by arrival order (gpu-saturation-plan.md,
    # the survey's defect).
    _declared: dict = field(default_factory=dict)    # plugin -> capacity

    def _join(self, plugin: str) -> None:
        """A plugin with nothing waiting or running here starts level with
        the least-served plugin that is: it banks nothing while away."""
        if self._active[plugin] or any(w.plugin == plugin for w in self._waiting):
            return
        present = [self._served.get(p, 0.0) for p in
                   {w.plugin for w in self._waiting} | {p for p, n in self._active.items() if n}]
        if present:
            self._served[plugin] = max(self._served.get(plugin, 0.0), min(present))

    def _head(self) -> _Waiter:
        return min(self._waiting,
                   key=lambda w: (-w.level, self._served.get(w.plugin, 0.0), w.seq))

    def declare(self, plugin: str, capacity: int | None) -> None:
        """What `plugin`'s caller says this server takes at once; None
        withdraws it. A named plugin's latest declaration stands (its file
        changed). The unnamed one ("" — a person's query in the web, which
        works for no collection in particular) keeps the LARGEST it was ever
        given: several collections declare through it, and taking the latest
        would be the very flip by arrival order this replaces."""
        capacity = None if capacity is None else max(1, int(capacity))
        with self._cv:
            was = self._declared.get(plugin)
            if capacity is None:
                if was is None:
                    return
                del self._declared[plugin]
            else:
                want = max(capacity, was or 0) if plugin == "" else capacity
                if want == was:
                    return
                self._declared[plugin] = want
            self._cv.notify_all()

    def _limit(self) -> int | None:
        """The largest capacity declared by a plugin running or waiting here;
        `capacity` when none of them declared one. Independent of the order
        the callers came in."""
        present = {w.plugin for w in self._waiting} | {p for p, n in self._active.items() if n}
        declared = [self._declared[p] for p in present if p in self._declared]
        return max(declared) if declared else self.capacity

    def _may_go(self, w: _Waiter) -> bool:
        limit = self._limit()
        if limit is None:
            return True
        return self._busy < limit and self._head() is w

    @contextmanager
    def admit(self, level: Level | None = None, plugin: str | None = None, *,
              timeout: float | None = None):
        lvl, plg = current()
        lvl = declared(level) if level is not None else lvl
        plg = plugin if plugin is not None else plg
        w = _Waiter(lvl, plg, next(self._seq))
        started = time.monotonic()
        deadline = None if timeout is None else started + timeout
        if lvl == Level.CORPUS:
            _stand_aside(self.name, deadline, timeout, plg)
        with self._cv:
            self._join(plg)
            before = self._limit()
            self._waiting.append(w)
            if self._limit() != before:
                self._cv.notify_all()     # a larger limit: those waiting may go now
            try:
                while not self._may_go(w):
                    if _stopping.is_set():
                        raise GateTimeout(f"{self.name}: the process is stopping")
                    now = time.monotonic()
                    if deadline is not None and now >= deadline:
                        raise GateTimeout(f"{self.name}: not admitted within {timeout:.0f}s "
                                          f"(level {lvl.name.lower()})")
                    self._cv.wait(timeout=None if deadline is None else deadline - now)
            except BaseException:
                self._waiting.remove(w)
                self._cv.notify_all()
                raise
            self._waiting.remove(w)
            self._busy += 1
            self._active[plg] += 1
            limit = self._limit()
            if self._waiting and (limit is None or self._busy < limit):
                self._cv.notify_all()     # room left: the next head may go too
            s = self.stats.setdefault(lvl, _LevelStats())
            s.admitted += 1
            s.waited_s += time.monotonic() - started
            began = time.monotonic()
            self._running[w.seq] = (plg, began)
        try:
            yield
        finally:
            spent = time.monotonic() - began
            with self._cv:
                self._busy -= 1
                self._active[plg] -= 1
                self._running.pop(w.seq, None)
                self._held[plg] = self._held.get(plg, 0.0) + spent
                self._served[plg] = self._served.get(plg, 0.0) + spent
                self.stats.setdefault(lvl, _LevelStats()).served_s += spent
                self._cv.notify_all()

    def snapshot(self) -> dict:
        """The gate now: its capacity, requests running and waiting, the
        per-level totals, and per plugin (`plugins`) what it holds running
        (`running`), how many wait (`waiting`, and `corpus` of them at the
        corpus level) and the seconds it has held the server since start
        (`held_s`, its running requests' time so far included)."""
        now = time.monotonic()
        with self._cv:
            plugins: dict[str, dict] = {}

            def of(plg: str) -> dict:
                return plugins.setdefault(plg, {"running": 0, "waiting": 0, "corpus": 0,
                                                "held_s": self._held.get(plg, 0.0)})
            for plg, n in self._active.items():
                if n:
                    of(plg)["running"] = n
            for w in self._waiting:
                entry = of(w.plugin)
                entry["waiting"] += 1
                entry["corpus"] += int(w.level == Level.CORPUS)
            for plg in self._held:
                of(plg)
            for plg, began in self._running.values():
                of(plg)["held_s"] += now - began
            return {"capacity": self._limit(), "declared": dict(self._declared),
                    "busy": self._busy, "waiting": len(self._waiting),
                    "levels": {lvl.name.lower(): vars(s).copy()
                               for lvl, s in sorted(self.stats.items())},
                    "plugins": plugins}


_gates: dict[str, Gate] = {}
_gates_lock = threading.Lock()


def gate(url: str, capacity: int | None = None) -> Gate:
    """The gate of the server at `url` — one per server per process, keyed
    on the URL (the physical endpoint, never a collection name). A caller
    that gives a capacity declares it for the plugin it works for
    (`Gate.declare`): the gate admits the largest declared by the plugins
    using it at the time, never simply the latest caller's. The first
    capacity given is the fallback for plugins that declare none."""
    key = url.rstrip("/")
    with _gates_lock:
        g = _gates.get(key)
        if g is None:
            g = _gates[key] = Gate(name=key, capacity=capacity)
    if capacity is not None:
        g.declare(current()[1], capacity)
    return g


def configured_capacity(url: str) -> int | None:
    """An interactive endpoint's capacity from GATE_CAPACITY
    (`url=n,url=n`), or None — unbounded. Nothing measured says interactive
    endpoints contend (docs/notes/scheduling.md §12), and bounding one
    without a measurement would slow what it serves; so bounding is the
    operator's line of configuration, not a default."""
    for part in (config.GATE_CAPACITY or "").split(","):
        name, sep, n = part.strip().rpartition("=")
        if sep and name.rstrip("/") == url.rstrip("/") and n.strip().isdigit():
            return max(1, int(n))
    return None


def snapshot() -> dict:
    with _gates_lock:
        gates = dict(_gates)
    return {name: g.snapshot() for name, g in sorted(gates.items())}


# ---- the interactive claim (crosses processes) -----------------------------

CLAIM_KEY = "interactive_until"


def _node_con() -> sqlite3.Connection | None:
    """The node store, with a ONE-second busy wait rather than the store's
    usual sixty: the claim is written on the path of a person's request,
    and a claim that cannot be had quickly is better lost than waited for.

    None when the store does not exist: the claim never CREATES it. The
    worker makes it at boot, so on a node it is always there, and a
    process with no store has no worker to stand aside (and a test that
    made one would have written a node's live state, conftest)."""
    from ..store import node_state
    p = node_state.path()
    if not p.is_file():
        return None
    return sqlite3.connect(p, timeout=1.0, isolation_level=None)


def _claim_key() -> str:
    """THIS PROCESS'S claim row: `interactive_until:<pid>@<pid namespace>`. One
    row a process (2026-11-26, the mode switch's reads, run): written by every
    process, one row let a keeper's warm in the worker write 0 over the web's
    question still running, and the web's linger hide the worker's call —
    every reader of the claim was wrong for up to half a TTL. Readers take
    every process's row (`claims`). Where the pid namespace cannot be read,
    a token drawn once for the process stands for it: two containers' pid 7
    (`init: true`) must never share a row (the sixth read)."""
    try:
        ns = str(os.stat("/proc/self/ns/pid").st_ino)
    except OSError:
        ns = _PROCESS_TOKEN
    return f"{CLAIM_KEY}:{os.getpid()}@{ns}"


_PROCESS_TOKEN = "t" + uuid.uuid4().hex[:12]

#: a row of a process gone this long is removed by a writer; each process
#: prunes at its first write and then at most this often, so a person's
#: request pays one write and not two (the sixth read)
CLAIM_ROW_GONE_S = 3600.0
_pruned_at: list[float] = []

#: the per-process rows, as a range on the key — `key` is BINARY, and LIKE
#: (case-insensitive, `_` a wildcard) matched other keys and used no index
#: (the sixth read, run: `SCAN control`); ';' follows ':' in every collation
_ROWS = "(key >= ? AND key < ?)"
_ROW_BOUNDS = (CLAIM_KEY + ":", CLAIM_KEY + ";")


def _write_claim(until: float) -> None:
    """THIS PROCESS's claim (`_claim_key`). Never raises: an interactive
    request is answered even when the node store cannot be written — losing a
    claim costs one request's wait."""
    try:
        con = _node_con()
        if con is None:
            return
        with closing(con):
            key = _claim_key()
            # ...AND THE ROW OF BEFORE, in the same statement, for a reader of the
            # code before (the GPU governor until its container is made again:
            # deploy stage 8; the seventh read, run — it saw no claim, and held
            # no clock for chat). Every reader of this code reads it too, as one
            # more process's row: it says nothing a process's own row does not
            con.execute("INSERT INTO control(key, value) VALUES(?, ?), (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, repr(until), CLAIM_KEY, repr(until)))
            now = time.time()
            if not _pruned_at or now - _pruned_at[0] >= CLAIM_ROW_GONE_S:
                # rows of processes gone, and the one row of before (expired
                # an hour: no process of the old code still writes it)
                con.execute(f"DELETE FROM control WHERE ({_ROWS} OR key = ?) AND key != ? "
                            "AND CAST(value AS REAL) < ?",
                            (*_ROW_BOUNDS, CLAIM_KEY, key, now - CLAIM_ROW_GONE_S))
                _pruned_at[:] = [now]
    except Exception:   # noqa: BLE001
        pass


def _claims_of(con) -> list[float]:
    out: list[float] = []
    for (value,) in con.execute(f"SELECT value FROM control WHERE key = ? OR {_ROWS}",
                                (CLAIM_KEY, *_ROW_BOUNDS)).fetchall():
        try:
            out.append(float(value))
        except (TypeError, ValueError):
            continue
    return out


def claims() -> list[float]:
    """Every process's claim as written — until when each holds (epoch s) —
    read now, not memoised (the one row of before, a process not yet
    restarted, among them); [] where none or unreadable. A process's value
    is refreshed to at most INTERACTIVE_CLAIM_TTL_S ahead while a call runs
    in it, and written further ahead for a question's linger."""
    try:
        con = _node_con()
        if con is None:
            return []
        with closing(con):
            return _claims_of(con)
    except Exception:   # noqa: BLE001 — unread: no claim
        return []


_claim_seen: dict[str, tuple[float, bool]] = {}
_claim_lock = threading.Lock()


def interactive_active() -> bool:
    """Is an interactive request live anywhere on the node? Memoised for
    GATE_POLL_S per process: the governor asks this every poll, and the
    rollback rotation between documents."""
    now = time.monotonic()
    with _claim_lock:
        seen = _claim_seen.get("claim")
        if seen is not None and now - seen[0] < config.GATE_POLL_S:
            return seen[1]
    active = False
    try:
        con = _node_con()
        if con is not None:
            with closing(con):
                at = time.time()
                active = any(v > at for v in _claims_of(con))      # any process's (`_claim_key`)
    except Exception:   # noqa: BLE001 — an unreadable claim holds nothing back
        active = False
    with _claim_lock:
        _claim_seen["claim"] = (now, active)
    return active


def stand_aside(name: str, timeout: float | None) -> None:
    """`_stand_aside` for a caller about to do corpus work outside a gate
    (the warm that loads a corpus encoder): nothing at any other level."""
    if current()[0] == Level.CORPUS:
        _stand_aside(name, None if timeout is None else time.monotonic() + timeout, timeout,
                     current()[1])


@dataclass
class _Stood:
    waits: int = 0          # corpus requests that stood aside at all
    seconds: float = 0.0    # the time they stood
    deferred: int = 0       # of them, the ones their own deadline ended (a deferral)


#: WHAT STANDING ASIDE COST CORPUS WORK, per plugin, since the process
#: started. Counted here, by the waiting thread; published by the worker's
#: stats beat (`stood_aside`, worker_publish._log_shares), never logged from here —
#: telemetry is published by someone other than the thread doing the work.
#: Until 2026-11-07 nothing counted it: München found no line saying whether
#: wikidata's embedding stood aside at all while a person searched.
_stood: dict[str, _Stood] = {}
_stood_lock = threading.Lock()


def stood_aside() -> dict[str, dict]:
    """Per plugin, since start: `waits` (corpus requests that stood aside
    for a person's query), `seconds` (the time they stood) and `deferred`
    (those whose own deadline ended the wait). A request that found no
    claim is not counted."""
    with _stood_lock:
        return {p: vars(s).copy() for p, s in sorted(_stood.items())}


def _stand_aside(name: str, deadline: float | None, timeout: float | None,
                 plugin: str = "") -> None:
    """Corpus work's next request waits while a person's query holds the
    node's claim (any of its steps, on any model of the card): bounded by the
    request's own deadline — then `GateTimeout`, a deferral — and woken by
    stop. The claim is read memoised (`interactive_active`), so the wait
    costs one store read per GATE_POLL_S, not per request. A wait is counted
    for `plugin` (`stood_aside`)."""
    began: float | None = None
    deferred = False
    try:
        while interactive_active():
            if began is None:
                began = time.monotonic()
                _run_aside_hooks()
            if _stopping.is_set():
                raise GateTimeout(f"{name}: the process is stopping")
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                deferred = True
                raise StoodAside(f"{name}: stood aside for a person's query for the whole "
                                  f"{timeout:.0f}s (level corpus)")
            _stopping.wait(config.GATE_POLL_S if deadline is None
                           else max(0.0, min(config.GATE_POLL_S, deadline - now)))
    finally:
        if began is not None:
            with _stood_lock:
                s = _stood.setdefault(plugin, _Stood())
                s.waits += 1
                s.seconds += time.monotonic() - began
                s.deferred += int(deferred)
    if began is not None:
        _run_end_hooks()                  # the query is over: before this request goes


class _Board:
    """This process's live interactive calls. The claim is written when the
    first one starts, refreshed while any runs (a chat stream can outlast
    the TTL), and cleared when the last one ends — so the governor lets the
    card's clock go the moment nothing interactive is left, not a TTL
    later."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.live = 0
        self.refresher: threading.Thread | None = None
        #: the latest linger a question asked for (epoch s): a call that ends
        #: after it never shortens it (the warms behind a search ran past the
        #: question and wrote 0, erasing its 5 minutes)
        self.until = 0.0
        #: when the last live call of this process ended (monotonic s;
        #: -inf: none has run yet) — `quiet_s`
        self.idle_since = float("-inf")

    def enter(self) -> None:
        with self.lock:
            self.live += 1
            first = self.live == 1
            if first:
                _write_claim(time.time() + config.INTERACTIVE_CLAIM_TTL_S)
            if self.refresher is None or not self.refresher.is_alive():
                self.refresher = threading.Thread(target=self._refresh,
                                                  name="interactive-claim", daemon=True)
                self.refresher.start()

    def leave(self, linger: float = 0.0) -> None:
        with self.lock:
            self.live -= 1
            now = time.time()
            if linger > 0:
                self.until = max(self.until, now + linger)
            if self.live == 0:
                self.idle_since = time.monotonic()
                _write_claim(self.until if self.until > now else 0.0)

    def _refresh(self) -> None:
        while True:
            time.sleep(config.INTERACTIVE_CLAIM_TTL_S / 2)
            with self.lock:
                if self.live == 0:
                    self.refresher = None
                    return
                _write_claim(time.time() + config.INTERACTIVE_CLAIM_TTL_S)


_board = _Board()


#: this process's searches in flight (`searching`), and when the last ended
_searches = {"live": 0, "ended": float("-inf")}


#: A PERSON'S SEARCH HOLDS THE MODEL PASS (2026-12-15, München's 14:09–14:13Z
#: rows): an API search — /api/search, /v1/chat/completions, LocalAGI's, the
#: MCP's — holds no question, only each model call's claim, so between its
#: calls nothing said a search ran, and the step-sisters' read gate loaded the
#: 35B describer (24 GB, cold 37–85 s) in those gaps, evicting the search's
#: reranker and translator: 3 of 4 reranks missed their 13.76 s budget. A row
#: a process, `search_held:<pid>@<ns>` = until when (epoch s): written
#: QUESTION_LINGER_S ahead when a search starts and again when it ends, read
#: by `question_held` alone — never by the claim's readers (`claims`,
#: `interactive_active`, `live_anywhere`, the GPU governor): corpus embedding
#: still fills a search's gaps (operator, 2026-10-25). A search longer than
#: the linger loses the hold for its tail, as a dead process's row expires.
#: A QUESTION'S END WRITES IT TOO (2026-12-15, `question`): the row then says
#: when a person last asked anything, node-wide — `question_quiet_s` — which
#: the claim cannot (a later call in the process writes 0 over it once its
#: linger is past).
SEARCH_KEY = "search_held"
_SEARCH_ROW_BOUNDS = (SEARCH_KEY + ":", SEARCH_KEY + ";")
_search_pruned_at: list[float] = []


def _search_key() -> str:
    """THIS PROCESS'S search row: `_claim_key`'s pid and namespace."""
    return SEARCH_KEY + _claim_key()[len(CLAIM_KEY):]


def _write_search_hold(until: float) -> None:
    """THIS PROCESS's search row (`SEARCH_KEY`). Never raises: a search is
    answered even when the node store cannot be written — a hold lost costs
    a reload, never the search. Rows of processes gone an hour are pruned,
    at a process's first write and then hourly (`_write_claim`'s rule)."""
    try:
        con = _node_con()
        if con is None:
            return
        with closing(con):
            key = _search_key()
            con.execute("INSERT INTO control(key, value) VALUES(?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, repr(until)))
            now = time.time()
            if not _search_pruned_at or now - _search_pruned_at[0] >= CLAIM_ROW_GONE_S:
                con.execute("DELETE FROM control WHERE (key >= ? AND key < ?) AND key != ? "
                            "AND CAST(value AS REAL) < ?",
                            (*_SEARCH_ROW_BOUNDS, key, now - CLAIM_ROW_GONE_S))
                _search_pruned_at[:] = [now]
    except Exception:   # noqa: BLE001
        pass


def _search_holds_of(con) -> list[float]:
    out: list[float] = []
    for (value,) in con.execute("SELECT value FROM control WHERE key >= ? AND key < ?",
                                _SEARCH_ROW_BOUNDS).fetchall():
        try:
            out.append(float(value))
        except (TypeError, ValueError):
            continue
    return out


def question_held() -> bool:
    """MAY A HEAVY MODEL BE LOADED NOW, OR DOES A PERSON HOLD THE CARD? True
    while the claim holds (`interactive_active`: a call running, an Ask
    question's linger) or a person's search ran in any process within
    QUESTION_LINGER_S (`SEARCH_KEY`). Read by the model pass and the read
    stage (worker.py), whose 35B describer would take the card from the
    search's own models; corpus embedding reads the claim alone. Memoised
    GATE_POLL_S, as the claim is; an unreadable store holds nothing back."""
    if interactive_active():
        return True
    now = time.monotonic()
    with _claim_lock:
        seen = _claim_seen.get("search")
        if seen is not None and now - seen[0] < config.GATE_POLL_S:
            return bool(seen[1])
    held = False
    try:
        con = _node_con()
        if con is not None:
            with closing(con):
                at = time.time()
                held = any(v > at for v in _search_holds_of(con))
    except Exception:   # noqa: BLE001 — an unreadable store holds nothing back
        held = False
    with _claim_lock:
        _claim_seen["search"] = (now, held)
    return held


def question_quiet_s() -> float:
    """HOW LONG SINCE A PERSON'S LAST QUESTION OR SEARCH ENDED, ANYWHERE ON THE
    NODE (seconds): the newest search row (`SEARCH_KEY`, written
    QUESTION_LINGER_S ahead at a search's start and end and at a question's
    end) less its linger. 0.0 while one is held (`question_held`) and when the
    store cannot be read — on doubt, a person is here; inf when no row says
    one ran (none since its process's row was pruned, CLAIM_ROW_GONE_S, or no
    store). A harness's searches and questions write no row. Read now, never
    memoised beyond `question_held`'s own GATE_POLL_S. Read by the step-
    sisters' reader before it wakes the describer, which unloads the chat
    model a person would ask next (app/hold/read_stage.py `WAKE_QUIET_S`)."""
    if question_held():
        return 0.0
    try:
        con = _node_con()
        if con is None:
            return math.inf
        with closing(con):
            rows = _search_holds_of(con)
    except Exception:   # noqa: BLE001 — unread: taken as a person here, never as quiet
        return 0.0
    if not rows:
        return math.inf
    return max(0.0, time.time() - (max(rows) - room_timings.get("question_linger_s")))


@contextmanager
def searching():
    """A PERSON'S SEARCH IN FLIGHT: every search goes through
    app/ask/query_service.py `run_search` — the Ask page's, /api/search,
    /v1/chat/completions, LocalAGI's, the MCP's — and most hold no question
    (only the Ask page's relay does), so between their model calls nothing
    else says one runs. Takes NO claim and declares no level: it changes
    nothing a search waits for, nor corpus embedding, which fills its gaps
    (scheduling.md §12); it is read by `quiet_s`, and holds the model pass
    from its start to QUESTION_LINGER_S after its end (`question_held`). A
    harness's searches count for `quiet_s` and hold nothing; a search made
    `ahead` does neither until a person picks it: it is nobody's yet."""
    if _unclaimed():
        yield
        return
    with _board.lock:
        _searches["live"] += 1
    # outside the board's lock: a store slow to write never delays another
    # call's claim; two searches' writes crossing differ by their moments, ms
    if not _harness:
        _write_search_hold(time.time() + room_timings.get("question_linger_s"))
    try:
        yield
    finally:
        with _board.lock:
            _searches["live"] -= 1
            if _searches["live"] == 0:
                _searches["ended"] = time.monotonic()
        if not _harness:
            _write_search_hold(time.time() + room_timings.get("question_linger_s"))


def searching_now() -> bool:
    """Whether a person's SEARCH runs in this process now (`searching`): not
    a sentence read aloud, which holds a question too (`question(voice=True)`).
    A reading yields to it (app/ask/speech.py `pinned`, `yields`)."""
    with _board.lock:
        return _searches["live"] > 0


def asking_here() -> bool:
    """Whether a person's question or search runs in THIS process now
    (`question`, `interactive`, `searching`). Not the node's claim
    (`interactive_active`): another process's load while a person asks is
    still that process's work (the room it may take, model_evict
    `room_before_load`)."""
    with _board.lock:
        return _board.live > 0 or _searches["live"] > 0


def quiet_s() -> float:
    """HOW LONG THIS PROCESS HAS RUN NO STEP OF A QUESTION: no search
    (`searching`), no answer being written, no sentence read aloud, no
    interactive model call (`question`, `interactive`) — 0.0 while one runs,
    inf when none has run. NOT THE CLAIM: the claim lingers
    QUESTION_LINGER_S after a question's last step so the corpus stays aside
    (`interactive_active`); work made for the NEXT question — the phrases
    that cover the wait (app/ask/fillers.py) — asks only that none is running
    now, and has run for a moment. A harness (`as_harness`) enters no
    question, so only its searches are seen here."""
    with _board.lock:
        if _board.live > 0 or _searches["live"] > 0:
            return 0.0
        return max(0.0, time.monotonic() - max(_board.idle_since, _searches["ended"]))


def live_anywhere(now: float | None = None) -> bool:
    """IS AN INTERACTIVE CALL LIVE IN ANY PROCESS OF THE NODE, now: a process's
    claim row (`claims`) is written INTERACTIVE_CLAIM_TTL_S ahead and
    refreshed while a call runs, and further ahead — QUESTION_LINGER_S — for
    a question's linger once it ends; a row at most the TTL ahead (a second's
    slack for the refresh) is a call running. The last TTL of a linger reads
    the same: a caller that waits on this waits those seconds more, never
    less. Read now, never memoised. A STORE THAT EXISTS AND CANNOT BE READ
    (locked past its one-second wait, broken) is True — on doubt, a call
    runs; no store at all (no worker made one) is no call."""
    at = time.time() if now is None else now
    try:
        con = _node_con()
        if con is None:
            return False
        with closing(con):
            rows = _claims_of(con)
    except Exception:   # noqa: BLE001 — unread: taken as busy, never as free
        return True
    return any(at < v <= at + config.INTERACTIVE_CLAIM_TTL_S + 1.0 for v in rows)


#: how long a question's claim outlasts its last step — the search, the
#: answer, the results' translation, a sentence read aloud, the page's
#: activity ping (`/ask/active`: audio playing, the microphone): corpus work
#: resumes only after FIVE MINUTES with none (operator, 2026-11-09,
#: docs/notes/ask-card-workflow.md spec 6; was 15 s for the search and the
#: answer, 30 s for the reading, 0 after its last sentence)
QUESTION_LINGER_S = 300.0


#: THIS PROCESS IS A HARNESS, NOT A PERSON (München, 2026-11-12): a pilot's
#: or a measurement's searches, back to back for hours, each took the node's
#: claim, and the corpus stood aside call after call for the whole run —
#: normattiva-nemo's and legi's embedding behind a jf100 pool. In a harness
#: process `question` and `interactive` hold NO claim: each call still
#: declares its level (the servers' gates order it), and corpus work goes on
#: beside it, as it would beside any batch job. A harness that measures what
#: a PERSON waits leaves it off (`--as-person` in the tools).
_harness = False


def as_harness(on: bool = True) -> None:
    """Mark this process as a harness (tools/: pilots, evaluations)."""
    global _harness
    _harness = bool(on)


def is_harness() -> bool:
    return _harness


@contextmanager
def question(linger: float | None = None, *, voice: bool = False):
    """A PERSON'S QUESTION, WHOLE (operator, 2026-11-09, choice B): the
    node's claim for the whole of a search or an answer, not only for each
    model call in it, so corpus work stands aside — and its encoders'
    pins are released (`model_pins.release_for_question`) — from the
    question's first step to QUESTION_LINGER_S after its last. München, the
    same day: between the steps of one question the claim fell and the
    corpus came back, its pinned encoders kept the card, and the reclaimer
    took the question's own models — chat and qwen3-4b, then MADLAD and chat
    — 2–3 cold loads of 6.5–12.3 s each. Declares no level: each call
    inside still declares its own (`interactive`, `call`). A harness
    (`as_harness`) holds none, nor a search made `ahead` before a person
    picks it."""
    if _harness or _unclaimed():
        yield
        return
    # the voice models with nothing running give way to the question's own
    # (app/ask/speech.py `release_idle`; operator, 2026-12-10): the microphone's
    # VAD and STT are done once the transcript is back, before the search.
    # A sentence read aloud (`voice`) is a step of the question too, and
    # releases nothing: its own pin follows it
    if not voice:
        try:
            from app.ask import speech
            speech.release_idle()
        except Exception:   # noqa: BLE001 — a pin left costs room, never the question
            pass
    _board.enter()
    try:
        yield
    finally:
        _board.leave(linger=room_timings.get("question_linger_s") if linger is None else linger)
        if linger is None:
            # when a person last asked, node-wide (`question_quiet_s`): outside
            # the board's lock, after the answer — never on its path
            _write_search_hold(time.time() + room_timings.get("question_linger_s"))


#: called once by the first corpus request that stands aside for a claim
#: (the worker's: release its encoders' pins, model_pins.release_for_question)
_aside_hooks: list = []


def on_stand_aside(fn) -> None:
    """`fn()` when corpus work begins to stand aside for a person's query."""
    if fn not in _aside_hooks:
        _aside_hooks.append(fn)


def _run_aside_hooks() -> None:
    for fn in list(_aside_hooks):
        try:
            fn()
        except Exception:   # noqa: BLE001 — a hook never fails the wait
            pass


_end_hooks: list = []
_end_lock = threading.Lock()
#: a corpus request whose stand-aside ended waits this long at most for the
#: hooks another thread runs (CLAUDE.md: no wait without a bound)
END_HOOKS_WAIT_S = 30.0


def on_stand_aside_end(fn) -> None:
    """`fn()` when corpus work's wait for a person's query ENDS — the query is
    over and the work goes on — before the request that waited goes (app/
    question_card.py `after_question`: in embed mode the card given back to
    the embedders). Not when the wait gave up (`StoodAside`) or the process
    stops. One thread runs the hooks at a time; the others wait for it, up to
    END_HOOKS_WAIT_S, and then run them too (a hook finds its work done)."""
    if fn not in _end_hooks:
        _end_hooks.append(fn)


def _run_end_hooks() -> None:
    if not _end_hooks:
        return
    got = _end_lock.acquire(timeout=END_HOOKS_WAIT_S)
    try:
        for fn in list(_end_hooks):
            try:
                fn()
            except Exception:   # noqa: BLE001 — a hook never fails the request
                pass
    finally:
        if got:
            _end_lock.release()


@contextmanager
def interactive(level: Level):
    """An interactive model call at `level`: declares the level for the
    requests inside, and holds the node's claim for as long as the call
    runs — the GPU governor keeps the card's clock at its maximum while it
    is held. A harness (`as_harness`) declares the level and holds no claim;
    a call made `ahead` (not yet picked) declares AHEAD and holds none."""
    if _harness or _unclaimed():
        with working_as(level):
            yield
        return
    _board.enter()
    try:
        with working_as(level):
            yield
    finally:
        _board.leave()


@contextmanager
def call(url: str, level: Level, *, timeout: float | None = None):
    """The whole of an interactive request to the server at `url`: the
    claim, the level, and that server's gate."""
    with interactive(level):
        with gate(url, configured_capacity(url)).admit(level, timeout=timeout):
            yield


# ---- a search made ahead of the question (Q1 A) ----------------------------

@dataclass
class Ahead:
    """One search made AHEAD of a question nobody has asked yet: a suggested
    follow-up's pre-run (docs/notes/hands-free-voice.md §10.2). Until a
    person picks it, every model call inside declares Level.AHEAD and holds
    no claim, and its search is not a person's (`searching`, `quiet_s`).
    PICKED (`promote`), the steps it has not yet begun run at the person's
    own levels and hold the claim — a request already sent finishes at the
    level it was sent with (a GPU request is not pre-empted)."""
    promoted: bool = False

    def promote(self) -> None:
        self.promoted = True


_ahead: contextvars.ContextVar[Ahead | None] = contextvars.ContextVar("louise_ahead", default=None)


def _unclaimed() -> bool:
    a = _ahead.get()
    return a is not None and not a.promoted


def ahead_now() -> Ahead | None:
    """The `Ahead` this caller runs inside, or None — for a pool thread to
    carry (app/ask/cancel.py `carry`), as it carries the cancel token."""
    return _ahead.get()


@contextmanager
def ahead(handle: Ahead | None = None):
    """Everything inside is made ahead (`Ahead`); `handle` given, inside that
    one (a pool thread carrying its caller's). Yields the handle."""
    a = handle if handle is not None else Ahead()
    token = _ahead.set(a)
    try:
        yield a
    finally:
        try:
            _ahead.reset(token)
        except ValueError:      # left in another context (see `working_as`)
            pass


#: what holds the card for a person, the phrases' rule (app/ask/fillers.py, which
#: had it as `_busy`) and the pre-runs': a step of a question in this process
#: within this many seconds, or a reading within it of its last sentence
PERSON_QUIET_S = 5.0


def person_busy(quiet: float | None = None) -> str | None:
    """WHAT HOLDS THE CARD FOR A PERSON NOW, in words, or None: a search or a
    step of a question in this process within `quiet` seconds (`quiet_s`), a
    reading in progress or within `quiet` of its last sentence
    (app/ask/speech.py), an interactive call live in any process of the node
    (`live_anywhere`). Work made for no person NOW — the phrases that cover
    a wait (app/ask/fillers.py), a suggested follow-up's pre-run
    (app/ask/followups.py) — starts only while this is None."""
    from app.ask import speech
    quiet = room_timings.get("person_quiet_s") if quiet is None else quiet
    if quiet_s() < quiet:
        return "a search or a step of a question runs in this process"
    if speech.reading_quiet_s() < quiet:
        return "an answer is being read aloud"
    if live_anywhere():
        return "an interactive call runs on the node"
    return None
