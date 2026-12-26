"""THE CARD'S EVICTION: THE OLDEST REAL USE GOES FIRST, AND LOUISE CHOOSES IT
(operator, 2026-11-16, verbatim: "Evinction policy: some embedders have not
been used in a long time; those ones shall always be evincted instead of the
ones that are actively used, either for embedding of for querying. A crowded
GPU is a good benchmark for an effective evinction policy").

WHY (München, the LocalAI log of 2026-11-16, 12 h): LocalAI's memory
reclaimer (threshold 0.95) evicts the unpinned model with the oldest
`lastUsed` (pkg/model/watchdog.go `evictLRUModel`), and `lastUsed` moves on
ANY request — Louise's own preload warms (app/engines/resident.py) and the worker's
run check of sixteen texts per encoder at every start included. It evicted
louise-translate-madlad 9 times out of 10, each a few minutes after its last
real use, while models nobody had asked for in hours stayed on the card
(omnivoice-cpp 1.7 GB, the rerankers, vega-medcpt-*, vega-qwen3-embedding-4b
2.9 GB, vega-dar-legal-it 2.3 GB); the keeper then loaded MADLAD back, and
the next load evicted it again — a thrash.

THE RULE, HERE. Before Louise causes a load that needs room on the card,
Louise frees the room itself, so the reclaimer never has to choose:
- `make_room` reads the card (the GPU probe, as app/engines/resident.py `room` does),
  the reclaimer's line (LocalAI's `memory_reclaimer_threshold`), and ONE
  `/system` (every loaded model's bytes and its backend's CPU); the record of
  REAL use (app/engines/model_use.py: node_state `encoder_use`, written by work only,
  never by a warm or a check); and Louise's pin record (app/engines/model_pins.py
  `recorded`, a local file).
- The candidates are the models loaded on that runner that Louise knows —
  in the resident set (`resident.current`) or with a use row — and are NOT
  pinned (a gate's, a pass's, an embed batch's: never touched), not busy
  (cpu over BUSY_CPU_PERCENT), not on another card (unloading them frees
  nothing here), not a gate's twin, not the model being loaded, not in
  `protect`. A model LOADED BY HAND (LocalAI's page, a script: neither in
  the set nor with a use row of Louise's) is ADOPTED (operator, 2026-11-29,
  "B": "Louise adopts what it finds"; 11:05Z, a Lightning arm loaded by hand
  beside the 35B left no room for an encoder's pool, and nothing could
  unload it — Louise did not touch it, and LocalAI's reclaimer is off where
  the card pages). It is a candidate like the others, its last use being the
  later of when Louise first saw it loaded and when it last saw its backend
  working (`hand_use`, kept in `state/hand-loads.json`, apart from the use
  record, so that no warm of Louise's ever counts as a use). LocalAI's own
  pin still keeps it (`model_pins.read_pinned`, below).
- They go OLDEST REAL USE FIRST — never used counts as the oldest; between
  equals the larger first, so fewer go — until the load fits under the
  line. Only those whose last real use is OLDER THAN THE HORIZON may go:
  for work (a document embed, a search, an answer) the horizon is now; for
  Louise's own loads — the keeper's preload, a run check's, a gate's — it
  is the loaded model's own last real use, so a preload never evicts a model
  used more recently than the model it loads (that ends the MADLAD thrash),
  and a model never used preloads only into free room.
- Where even all of them would not make the room, NOTHING is unloaded
  (their reloads would be paid for nothing), and the caller is told.
- Each victim's pin is read once from LocalAI before its unload (a pin
  LocalAI holds that Louise's record does not — the operator's): one call
  per model unloaded, never one per model considered.
- After the unloads the driver's count is waited for, ROOM_WAIT_S at most
  (a load into memory not yet given back would overcommit the card, which
  xe does silently — as app/engines/gate_twin.py `make_room` waits).

PAGE INSTEAD OF UNLOAD (operator, 2026-11-24, verbatim: "Extend page instead
of unload to the dense models"; platform.toml `[models] make_room = "page"`,
07 §7.8; off by default). Measured on the B70 that morning (München,
docs/notes/backend-qualification-2026-11-21.md §3 phase 5, S5 part 2): with
the engine's VRAM check off and its buffers cut in 2 GiB pieces, a card
overcommitted by 3.5 GiB kept every model loaded — the xe driver moved the
idle ones' memory to host memory and back at their next use, 0.2–0.4 s more
on a small model's first request against the 7.5–8.7 s of a load after an
unload, 1.3–1.8 s on the 35B. So, in "page":
- a load WORK is waiting on (`before_load` under a counted use) that does
  not fit under the line unloads NOTHING where the host can hold the
  difference: MemAvailable less the shortfall stays at or above the node's
  floor (`page_floor_gib`). The load goes, and the driver chooses what
  leaves the card — by idleness and by whole buffers, not by this module's
  order. Said in the node's log, once a load;
- the host unread, or too short: today's rule, the oldest real use
  unloaded — the host's own OOM killer is what the floor stands above;
- NEVER FURTHER OVER THE CARD THAN WAS MEASURED, AND NEVER INTO A CONTEXT'S
  ROOM (the architecture session's blocking point, 2026-11-24). A model
  whose context is made on demand reserves it from the card at each
  request, and a reservation the card refuses KILLS its backend
  (`UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY` at ggml-sycl's pool: München,
  against the 35B's system-allocated pages). The driver pages lazily — it
  fills the card first — so no rule here can keep the working-memory
  reserve FREE on the card; what can be held is the envelope that was
  measured: the loaded models at their largest plus the load may exceed
  the card by `page_over_gib` at most (3; S5 held 3.5 with a 1.9 GiB
  context made on demand in it), and the host must keep its floor AND a
  context's worth above it (`resident.CONTEXT_RESERVE`), since a context
  made on a full card pushes as much of something else to the host. Past
  either, the unload. The bound is raised by a measurement, the engine's
  refusal made survivable by a patch — neither is here;
- THE CALLER SAYS IT (the architecture session's review): the keeper's own
  preload, a run check's and a gate's load keep today's rule — a preload is
  never urgent, and what is preloaded must not push what is in use off the
  card. Only `before_load` under counted work asks to page;
- a model whose paged load FAILED is remembered (`load_ended`) and gets its
  room by unloading the next time, for PAGE_AGAIN_S: an llama.cpp model
  whose file lacks `GGML_SYCL_BMG_VRAM_CHECK=0` refuses an allocation the
  card cannot hold, and would otherwise be let over the line and fail at
  every attempt;
- LocalAI's memory reclaimer must be OFF in this mode
  (deploy/vega/stage/localai_settings.py follows the setting): a card
  holding more than its size reads full at every tick. Its threshold stays,
  for this module's and the keeper's line.
- IN QUERY MODE IT IS THE RULE, WHATEVER THE FILE SAYS (operator,
  2026-11-25: "A for paging"): every load pages — the keeper's own too — and
  the bound over the card is lifted; the host's floor and a context's worth
  above it stay (`rule`, where the day's measurements are). The mode is the
  large chat model with every model of Ask beside it, and they are more
  than the card: the driver holds the idle ones in host memory and a
  question brings its own back in tenths of a second.
- IN EMBED MODE, UNLOAD PAST 30 MINUTES, PAGE OTHERWISE (operator,
  2026-12-02: "C but unload upon need if the model has not been used in the
  last 30 minutes, page it otherwise"): a load's room is made by unloading
  the models whose last real use is older than RECENT_S, oldest first, the
  keeper's own loads included; what is still short pages, the models used
  more recently staying loaded — within the measured bound over the card and
  the host's floor, and never beside work (the load waits). THE EMBEDDERS
  HAVE THE PRIORITY THERE (operator, 2026-12-17, verbatim: "In embed mode the
  embedders have the priority, a late load of chat and query related models
  shall be absolutely tollerated; a load in a busy card is the norm, not the
  exception"): the 30 minutes keep only an EMBEDDER loaded (`is_embedder`);
  any other idle model gives its room to a load, oldest use first; no load
  pre-empts (a question's included: it waits, longer — `late_s`); and the
  keeper preloads only the embedders of the collections embedding `all`
  (app/engines/resident.py `wanted`). Ask's other models load when a question asks.
What it does NOT do: choose the victim, page the keeper's preloads outside
query and embed modes, or answer for memory the driver cannot move.

PARKED, WHERE THE MODEL CAN, INSTEAD OF STOPPED (docs/notes/parking-step-2.md
§4 A; operator, 2026-11-25: "Do parking."). A model LocalAI lists
`"parks": true` (its file says `park: true`, and the server carries the
park patch) gives its room back through `POST /backend/park`: its weights go
to host memory, its process stays, and its next request brings them back in
the time of a copy — 15.5 ms measured for bge-m3 against 6–34 s for the load
a stop costs. LocalAI decides at each park whether the host can hold them
(the floor the keeper writes, app/engines/resident.py `_parked_follow`); `give_back`
is the one place that chooses the verb:
  parked            its weights are off the card, counted at what the answer says;
  409 model_busy    it works: NOT stopped, the next candidate is asked;
  412, or no route  nothing moved: stopped instead (`/backend/shutdown`), as before;
  not loaded / its backend broke the park and was stopped — off the card.
AN ENCODER IS PARKED ONLY AS A RUN ADMITTED TO PARK (2026-11-26; operator:
"Either a model is validated or it does not embed"). A collection's encoder
whose file says `park: true` is validated AS ONE THAT PARKS by the gate's
counted cycles; until the run that answers now has them for every collection
that uses it (`run_check.park_admitted`) — a run nobody gated yet, one the
gate refused — it gives its room by a STOP, as before parking existed, and
the line says so. Found on the node: bge-m3 restarted with its parking env,
the keeper counted it as parkable at once, and its gate had not run. A model
that is no collection's encoder has no gate, and parks as LocalAI says.
A PARKED MODEL IS LISTED AND IS NOT ON THE CARD: it is no candidate while a
loaded one can give the room, and only then is it stopped for what its
process still holds there (321 MiB for bge-m3) — a stop, since nothing of it
is left to park. On a server without the patch no model says `parks`, and
every line above is today's.

Nothing here unloads for being idle: only a load that needs the room asks
(operator, 2026-11-08: "nothing is evicted only because it's idle, only if
space is claimed"). The node's mode wins: paused or seed-only, nothing is
unloaded (app/engines/resident.py `preloads`).

THE STANDARD: LRU eviction by TRUE access — the least-recently-used policy of
the CLOCK/LRU page-replacement family (Corbató 1968; Linux's active/inactive
lists), applied by the client because the runner's own LRU counts accesses
that are not work. THE STANDARD ALTERNATIVE, written down: LocalAI's
reclaimer made to ignore a request flagged as a warm or a probe (a header
its watchdog reads before `Mark`ing the model used), so its own LRU is the
true one — an upstream change (docs/notes/localai-bugs.md); it would pay
once programs other than Louise load models on the card, since only
LocalAI sees every load. Then this module could go.
"""
from __future__ import annotations

import contextvars
import os
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable, Iterator
from . import room_timings

MIB = 1 << 20
#: a backend whose process uses more CPU than this (percent) reads busy
#: (= app/ask/question_card.py BUSY_CPU_PERCENT)
BUSY_CPU_PERCENT = 5.0
#: after the unloads, the driver's count is waited for this long at most …
ROOM_WAIT_S = 10.0
#: … read this often
ROOM_POLL_S = 0.5

#: a load that would page beside a working model waits this long at most for
#: the work to end (`before_load`) …
WORK_WAIT_S = 30.0
#: … asking again this often
WORK_POLL_S = 1.0

#: a model whose paged load failed gets its room by unloading for this long
PAGE_AGAIN_S = 3600.0
GIB = 1 << 30
#: (server, model) let over the line by paging, awaiting its load's outcome
_paged: set[tuple[str, str]] = set()
#: THE HOST PROMISED TO LOADS PAGING NOW, not yet seen loaded: (server, model)
#: → (bytes over the card, when). Two legs of one question each read the
#: host's MemAvailable before either paged, so two 5.7 GB encoders could
#: cross the floor together (München's review, 2026-12-10). Counted against
#: the host by `_page` and `host_short` until the load ends (`load_ended`).
#: This process's loads only: another process's page is seen once its bytes
#: leave MemAvailable, and the engine's own guard (0038) reads MemAvailable
#: for every buffer it pages. Standard not adopted: a
#: cgroup memory reservation would hold the GTT pages themselves, which the
#: driver allocates outside any cgroup of ours
_paging: dict[tuple[str, str], tuple[int, float]] = {}
_paging_lock = threading.Lock()
#: a promise no load ended is forgotten after this long (a cold load's bound)
PAGING_HELD_S = 600.0
#: (server, model) → when its paged load failed
_no_page: dict[tuple[str, str], float] = {}

#: the keeper made the room for this load itself: the cold-load hook does not
_room_made: contextvars.ContextVar[bool] = contextvars.ContextVar("model_evict_room_made", default=False)


@contextmanager
def room_made(server: str | None = None, model: str | None = None) -> Iterator[None]:
    """Around the warm of a load whose room the caller made itself. With
    `server` and `model`: that room's PROMISE TO THE HOST ENDS WITH THIS
    BLOCK (München's review of dc32926a, B). A room made by paging outside a
    load — the keeper's preload, the mode switch — promised the host its bytes
    (`_page`), released by the load's end (`load_ended`); a warm that found
    the model loaded already, a runner it could not read, or one that raised
    before its load ran ends no load, and the promise stood PAGING_HELD_S,
    refusing every page of this process meanwhile. A load of the model still
    in flight here keeps it: its own end releases it."""
    token = _room_made.set(True)
    try:
        yield
    finally:
        _room_made.reset(token)
        if model is not None and server is not None:
            with suppress(Exception):           # unread: forgotten after PAGING_HELD_S all the same
                from app.engines import model_load
                if not model_load.in_flight(server, model):
                    room_unused(server, model)


#: the caller's step goes on without the model when it cannot load (a dense
#: leg withheld, a list left in fused order, a query left untranslated)
_has_fallback: contextvars.ContextVar[bool] = contextvars.ContextVar("model_evict_has_fallback", default=False)


@contextmanager
def step_goes_on_without() -> Iterator[None]:
    """Around a question's step that has a FALLBACK — the dense leg
    (app/ask/retrieval.py), the reranker's warm, the query's translation
    (app/engines/translate.py): where the host's floor refuses its model, the step
    goes on without it AT ONCE (operator, 2026-12-10, "2 … yes"). A step
    without one — the answer, the voice — keeps the bounded wait: dropping
    it would leave the question unanswered or unread."""
    token = _has_fallback.set(True)
    try:
        yield
    finally:
        _has_fallback.reset(token)


@dataclass(frozen=True)
class Loaded:
    """One model on the card, as one `/system` answer and the use record give it."""
    model: str
    size: int                    # bytes on the card now: what unloading it gives back
    last_used: float | None      # epoch s of its last real use; None never used
    busy: bool = False
    parks: bool = False          # LocalAI says it can be parked (`/system` `"parks": true`) AND its run is admitted to
    parked: bool = False         # its weights are in host memory: `size` is what its process still holds
    unadmitted: bool = False     # LocalAI says it parks, and its run's park cycles are not counted: stopped instead


@dataclass(frozen=True)
class Outcome:
    """What `make_room` did. `fits` None: it could not be told (the load goes
    as before)."""
    fits: bool | None
    need: int | None = None
    free: int | None = None
    unloaded: tuple[str, ...] = ()
    why: str = ""
    #: the models whose weights went to host memory for it (`give_back`)
    parked: tuple[str, ...] = ()
    #: bytes over the line left to the driver to page (`make_room = "page"`)
    paged: int = 0
    #: NOTHING PAGES BESIDE WORK: the load did not fit, other models on the card
    #: were working (`working_beside`), and unloading the idle ones did not make
    #: the room: the load waits (`before_load`), never pages beside them
    working: tuple[str, ...] = ()
    #: NOTHING PAGES PAST THE HOST'S FLOOR: the load did not fit, and what it is
    #: over the card would page to a host that cannot take it (`host_short`):
    #: why, in words; the load waits, never sent (München, 2026-11-30 22:04Z)
    host: str = ""
    #: a PERSON'S QUESTION asked for this room (`room_before_load`)
    question: bool = False
    #: the question's step went on without the model AT ONCE: the host's floor
    #: refused it, which no wait gives back, and the step has a fallback
    #: (`step_goes_on_without`; operator, 2026-12-10: "2 … yes") — nothing waited
    dropped: bool = False
    #: B2 IN QUERY MODE (app/engines/room_order.py `allowed`): the models of a higher
    #: tier the load may not take, without which its room cannot be made — it waits
    above: tuple[str, ...] = ()

    @property
    def deferred(self) -> bool:
        return self.fits is False and (bool(self.working) or bool(self.host) or bool(self.above))


def eligible(loaded: Iterable[Loaded], horizon: float | None, *, preempt: bool = False,
             next_use: Callable[[str], int | None] | None = None,
             line: Callable[[Loaded], float] | None = None) -> list[Loaded]:
    """THE MODELS THAT MAY GO, in the order given: the order is the room's
    (app/engines/room_order.py `plan`; docs/notes/room-order.md §4.1), never
    this function's. Only a model whose last real use is older than
    `horizon` (None: no model at all — the model to load was never used, so
    nothing used gives way to it, and a never-used one is no older than it);
    never a busy one but to a person's question (`preempt`: operator,
    2026-12-07, "the query should have the highest priority").

    `next_use(model)`: kept for the callers' signature; the order reads it
    (Bélády's MIN between equals). `line(v)`: the horizon for that one model,
    where models are held to different lines (embed mode's 30 minutes keep
    only an embedder: `embed_line`); None: `horizon` for every model. Pure."""
    if horizon is None:
        return []
    return [v for v in loaded if (preempt or not v.busy) and v.size > 0
            and (v.last_used is None or v.last_used < (horizon if line is None else line(v)))]


def victims(loaded: Iterable[Loaded], *, need: int, free: int, horizon: float | None) -> list[Loaded] | None:
    """The fewest of `eligible`, in the room's order, that make `need` fit in
    `free`: [] when it fits already, None when even all of them would not
    make it."""
    from app.engines import room_order
    if need <= free:
        return []
    out, freed = [], 0
    for v in room_order.plan("", eligible(loaded, horizon), question=True).order:
        out.append(v)
        freed += v.size
        if free + freed >= need:
            return out
    return None


def _ago(now: float, t: float | None) -> str:
    if t is None:
        return "never used"
    s = max(0.0, now - t)
    return (f"last used {s / 60:.0f} min ago" if s < 3600 else
            f"last used {s / 3600:.1f} h ago" if s < 2 * 86400 else f"last used {s / 86400:.0f} days ago")


def _kept_why(v: Loaded, horizon: float | None, cpu: dict[str, float], *, preempt: bool = False,
              own: bool = False) -> str:
    """WHY a loaded model did not give way, said beside it in the line —
    one reason, the one `eligible` applied, never the three at once (#228,
    2026-12-15: "were used more recently, are busy, or hold none" left the
    35B describer's case to a dump). Pure."""
    if v.busy and not preempt:
        return f"busy, cpu {cpu.get(v.model, 0.0):.0f} %"
    if horizon is None:
        return "the model to load was never used: nothing used gives way to it"
    if v.last_used is not None and v.last_used >= horizon:
        return ("used more recently, at "
                + time.strftime("%H:%M:%SZ", time.gmtime(v.last_used))
                + f", {v.last_used - horizon:+.0f} s from the horizon")
    if own:
        return "the question's own, and it cannot park"
    return "kept"


def _say(level: str, text: str) -> None:
    from app.engines import resident
    try:
        resident._say(level, text)
    except Exception:   # noqa: BLE001 — a log line never fails a load
        pass


#: (what, about) -> when it was last said (`_say_once`)
_said_at: dict[tuple[str, str], float] = {}
SAY_AGAIN_S = 60.0


def _say_once(what: str, about: str, level: str, text: str) -> None:
    """`_say`, once a SAY_AGAIN_S for one thing about one model FOR ONE
    REASON (`about` names it): a switch asks a room every few seconds while it
    waits, and a refusal said at every ask is twenty-five lines for one fact
    (the read of 2026-11-26); another reason within the minute is said."""
    now = time.monotonic()
    key = (what, about)
    if now - _said_at.get(key, float("-inf")) < SAY_AGAIN_S:
        return
    _said_at[key] = now
    _say(level, text)


def reset() -> None:
    """Forget which loads were paged and which failed (tests)."""
    _paged.clear()
    with _paging_lock:
        _paging.clear()
    _no_page.clear()
    _left_at.clear()
    _park_took.clear()
    _park_gave.clear()
    _said_at.clear()


def _paging_failed(server: str, loading: Iterable[str]) -> bool:
    """Whether one of `loading` cannot load over the line: its own file says
    so (`cannot_page`), or it failed to within PAGE_AGAIN_S (`load_ended`).
    `_page` refuses it, and its room is made by the room order instead."""
    loading = tuple(loading)
    if cannot_page(server, loading):
        return True
    now = time.time()
    return any(now - _no_page.get((server, m), float("-inf")) < room_timings.get("page_again_s") for m in loading)


def cannot_page(server: str, loading: Iterable[str]) -> list[str]:
    """THE MODELS OF `loading` WHOSE OWN FILE MAKES THEM NOT PAGEABLE
    (`model_load.room_class`: parkable, or neither and permitted by the
    operator), KNOWN BEFORE THE LOAD (2026-12-23, 19:53Z: query mode let the
    mic's speech model over the card, its parkable commit was refused, and the
    rule learnt it only by failing a person's request — `load_ended` remembered
    it for a next load that never came). A file that cannot be read keeps
    today's rule. Said once per model."""
    from app.engines import model_load
    out = [m for m in loading if model_load.room_class(server, m) not in (None, model_load.PAGEABLE)]
    for m in out:
        _say_once("cannot page", f"{server}\n{m}", "info",
                  f"card: {m} is not let over the card — its file makes it {model_load.room_class(server, m)}, "
                  f"not pageable: its room is made by the room order")
    return out


def _paging_held(but: Iterable[tuple[str, str]] = ()) -> int:
    """The host's bytes promised to this process's loads paging now, other
    than `but`'s (call under `_paging_lock`)."""
    now, skip = time.time(), set(but)
    for k, (_b, at) in list(_paging.items()):
        if now - at > room_timings.get("paging_held_s"):
            _paging.pop(k, None)
    return sum(b for k, (b, _at) in _paging.items() if k not in skip)


def _paging_done(key: tuple[str, str]) -> None:
    with _paging_lock:
        _paging.pop(key, None)


def host_available() -> int | None:
    """The host's MemAvailable in bytes (/proc/meminfo: a container reads
    the host's), or None where it cannot be read. What the kernel says can be
    taken without swapping; a ZFS ARC is not in it, which errs on the safe
    side."""
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


#: EMBED MODE'S LINE BETWEEN UNLOAD AND PAGE (operator, 2026-12-02, "C but
#: unload upon need if the model has not been used in the last 30 minutes,
#: page it otherwise"): in embed mode a load's room is made by UNLOADING the
#: models whose last real use is older than this, oldest first; what is still
#: short is PAGED — the models used more recently stay loaded and the driver
#: moves their idle memory to the host — within the measured bound over the
#: card, the host's floor, and never beside work (2026-11-30, "D+A"): there
#: the load waits, as before
RECENT_S = 30 * 60.0

#: A CONVERSATION'S MODELS ARE NOT UNLOADED FOR A LOAD THAT IS NOT A
#: QUESTION'S (docs/notes/voice-first.md §10.1, B3). 2026-12-17 19:52:32, in
#: query mode: a load of the translation model that was no question's (none was
#: running; the previous one had ended 35 s before) found the host's floor too
#: low to page, and unloaded the 35B chat model "last used 0 min ago". The next
#: question paid its ~40 s cold load. In query mode a load that is not a
#: person's question's — the keeper's, a chain's end reload, work outside a
#: question — never takes a model used in the last CONVERSATION_S: it pages,
#: or it waits and is deferred (deferral is not failure). A person's question
#: still pre-empts as before.
CONVERSATION_S = 5 * 60.0


def embed_mode() -> bool:
    """Whether the node is in EMBED mode (app/store/node_mode.py); unreadable: not."""
    try:
        from app.store import node_mode
        return node_mode.current() == node_mode.EMBED
    except Exception:   # noqa: BLE001 — unread: the file's rule
        return False


def query_mode() -> bool:
    """Whether the node is in QUERY mode (app/store/node_mode.py); unreadable: not."""
    try:
        from app.store import node_mode
        return node_mode.current() == node_mode.QUERY
    except Exception:   # noqa: BLE001 — unread: the file's rule
        return False


def embed_line(horizon: float, recent: float) -> Callable[[Loaded], float]:
    """THE EMBEDDERS HAVE THE PRIORITY IN EMBED MODE (operator, 2026-12-17,
    verbatim: "In embed mode the embedders have the priority, a late load of
    chat and query related models shall be absolutely tollerated; a load in a
    busy card is the norm, not the exception"): the RECENT_S line (`recent`)
    keeps an EMBEDDER (`model_load.is_embedder`) used since it; any other
    model — chat, translation, a reranker, speech, the describer — is held
    only to the caller's `horizon`: idle, it gives way to the load, oldest
    use first. Pure."""
    from app.engines import model_load
    return lambda v: recent if model_load.is_embedder(v.model) else horizon


#: IN EMBED MODE A QUESTION'S LOAD MAY BE LATE BY THIS MUCH MORE (operator,
#: 2026-12-17: "a late load of chat and query related models shall be
#: absolutely tollerated", and "Query timeouts shall be set accordingly"): its
#: wait for room beside the embedders' work (`before_load`), its load's bound
#: (app/engines/model_load.py), the plan's loads ahead (app/ask/question_card.py) and the
#: answer's room (app/engines/llm.py) each take it on top of their own. Two minutes:
#: corpus work stands aside for a question at its next request (app/rage/
#: dispatch.py), an embed batch of the node ends within seconds to a minute,
#: and a cold chat load is 23 s quiet (the 9B, measured) to 64 s (the 35B)
EMBED_MODE_LATE_S = 120.0


def late_s() -> float:
    """EMBED_MODE_LATE_S in embed mode, else 0."""
    return room_timings.get("embed_late_s") if embed_mode() else 0.0


def rule() -> tuple[str, int, int | None]:
    """(`[models] make_room`, the host floor, the most over the card — both
    in bytes) as the node's file says now; a file that does not load is
    today's rule.

    IN QUERY MODE THE RULE IS "page", WHATEVER THE FILE SAYS, FOR EVERY LOAD,
    AND WITH NO BOUND OVER THE CARD BUT THE HOST'S FLOOR (operator,
    2026-11-25: "A for paging" — in query mode nothing is unloaded to make
    room while system memory allows; the third value is then None). It is
    what the mode was described as ("chat mode in which the 35B model is used
    (system RAM mostly consumed by chat model and embedders paging)") and
    what the node did that day by itself: about 45 GiB of models on 32, 13.3
    to 14.9 GiB in the driver's gtt, the 35B at the speed of an unloaded card
    (decode 98.8 and 97.2 tok/s against 99.6 and 97.3), a query encoder
    wholly in host memory back in 0.2–0.3 s against 5–24 s for a cold start,
    nothing evicted and no backend lost in two hours. THE TWO THINGS THE
    BOUND WAITED FOR (the module's docstring: "raised by a measurement, the
    engine's refusal made survivable by a patch") are those: that
    measurement, and engine 619655e5833b's 0028 — a context the card cannot
    hold is refused ("try again later", a deferral in every client), no
    longer a dead backend. Outside query mode the file's rule and its
    measured 3 GiB stand: embedding makes contexts all day, and what was
    measured there is S5's 3.5 GiB."""
    from app.store import platform_config
    try:
        m = platform_config.load().models
    except Exception:   # noqa: BLE001 — unread: nothing changes
        return "unload", 0, 0
    if query_mode():
        return "page", m.page_floor_gib * GIB, None
    if embed_mode():
        # what the 30-minute line leaves short pages (RECENT_S), within the
        # measured bound over the card: embedding makes contexts all day
        return "page", m.page_floor_gib * GIB, m.page_over_gib * GIB
    return m.make_room, m.page_floor_gib * GIB, m.page_over_gib * GIB


def committed(server: str, but: Iterable[str] = ()) -> int | None:
    """The card as its loaded models could fill it: each at the LARGEST it
    was seen holding (a paged-out model reads small now, and a model whose
    context is made on demand holds it only while it works), those on
    another card left out, and `but` (the chat models the load itself
    unloads: `group_mates`); None where the runner gives no sizes."""
    from app.engines import model_load, resident
    held = model_load.held_sizes(server, max_age_s=model_load.INTERACTIVE_TTL_S)
    if held is None:
        return None
    mem = resident._memory_now()
    away = model_load.parked(server)
    but = set(but)
    # a parked model at what its process holds now: its weights do not come
    # back by themselves — a return is a load, and room is made for it
    return sum(int(size or 0) if m in away else
               max(int(size or 0), mem.sizes.get((server, m)) or 0, model_load.size_vram(server, m) or 0)
               for m, (_pid, size) in held.items() if (server, m) not in mem.elsewhere and m not in but)


def group_mates(server: str, loading: Iterable[str], held: dict[str, tuple[int | None, int]],
                cpu: dict[str, float], pins: Iterable[tuple[str, str]],
                elsewhere: Iterable[tuple[str, str]], parked: Iterable[str]) -> dict[str, int]:
    """THE CHAT MODELS THE LOAD ITSELF UNLOADS: `{model: bytes on the card}`
    of each idle chat model on `server`'s card when a chat model is loaded.
    ONE CHAT MODEL AT A TIME (operator, 2026-12-14; app/engines/chat_group.py)
    is LocalAI's own `concurrency_groups`: the load of one evicts every other
    of the group first (pkg/model/watchdog.go `EnforceGroupExclusivity`), so
    their memory is the load's room as surely as the card's free bytes —
    whoever protects them, whatever their use, since LocalAI asks neither.
    Before, the room counted them as staying (13:23Z, 2026-12-21, query mode:
    the 35B's room left out qwen3.5-9b's 9.7 GB, found the rest would page past
    the host's floor, and the follow-ups waited 30 s and were dropped). Only an
    IDLE one, not pinned by work, on this card and not parked: a busy one
    LocalAI waits for (its loader retries), so it stays work beside the load,
    and a pinned one is Louise's work. Pure."""
    from app.engines import chat_group
    loading = set(loading)
    if not any(chat_group.is_chat(m) for m in loading):
        return {}
    pins, elsewhere, parked = set(pins), set(elsewhere), set(parked)
    return {m: int(size) for m, (_pid, size) in held.items()
            if m not in loading and size and chat_group.is_chat(m)
            and cpu.get(m, 0.0) <= BUSY_CPU_PERCENT and (server, m) not in pins
            and (server, m) not in elsewhere and m not in parked}


def _page(server: str, *, need: int, free: int, total: int, used: int, t: float, for_what: str,
          loading: Iterable[str], then: str = "room is made by unloading, as before",
          but: Iterable[str] = ()) -> Outcome | None:
    """PAGE INSTEAD OF UNLOAD (the module's docstring): the Outcome of a
    load let over the line, or None where today's rule applies. `then`: what
    follows a refusal, in the line that says it."""
    from app.engines import resident
    mode, floor, over_max = rule()
    if mode != "page":
        return None
    loading = tuple(loading)
    keys = [(server, m) for m in loading]
    if _paging_failed(server, loading):
        return None                               # said when it failed
    short = need - free
    reserve = resident.CONTEXT_RESERVE
    held = committed(server, but)
    # what the driver counts now stands under the sum: memory on the card that is no model of this runner
    over = None if held is None else max(held, used) + need - total
    # read and PROMISED under one lock: a second leg reads the host with this one's bytes counted out
    with _paging_lock:
        avail = host_available()
        promised = _paging_held(keys)
        why = ("the runner gives no sizes to count the card's commitment from"
               if over is None and over_max is not None else
               f"the card would be committed {over // MIB:,} MiB over its size, past the {over_max // MIB:,} MiB "
               f"that were measured to hold" if over_max is not None and over > over_max else
               "the host's memory cannot be read" if avail is None else
               f"the host has {avail // MIB:,} MiB available"
               + (f", {promised // MIB:,} of them promised to loads paging now" if promised else "")
               + f", and would be under its floor of {floor // MIB:,} MiB plus a context's {reserve // MIB:,}"
               if avail - promised - short - reserve < floor else None)
        if why is None and keys:
            _paging[keys[0]] = (short, time.time())
    if why is not None:
        _say_once("not paged", f"{server}\n{for_what}\n{why.split(' ', 3)[:3]}", "info",
                  f"card: {for_what} is {short // MIB:,} MiB over the {t:.2f} line and is not paged — "
                  f"{why}: {then}")
        return None
    _paged.update(keys)
    # once a minute: a switch waiting for a call asks this at each poll (the
    # mode switch's seventh read: seven lines for seven asks, nothing paged yet)
    _say_once("paged", f"{server}\n{for_what}", "info",
              f"card: nothing unloaded for {for_what} — {need // MIB:,} MiB needed, {max(0, free) // MIB:,} "
                 f"MiB free under the {t:.2f} line; the driver pages {short // MIB:,} MiB of idle models' memory "
                 f"to the host ({avail // MIB:,} MiB available, floor {floor // MIB:,}) "
                 + ("(query mode: nothing is unloaded while the host has memory — operator, 2026-11-25)"
                    if over_max is None else "(operator, 2026-11-24)"))
    return Outcome(True, need, free, why="paged", paged=short)


def host_short(short: int, *, strict: bool = False) -> str:
    """Why `short` bytes over the card cannot page to the host — its
    MemAvailable, less what this process's loads paging now were promised,
    would fall under the floor plus a context's reserve, the check `_page`
    makes before it lets a load over the line — or "" where they can (or
    there is nothing over, or the host cannot be read: an unread host refuses
    nothing, as the engine's own guard, docs/notes/paging-bounded.md).
    `strict`: an unread host refuses — a person's question unloads nothing on
    a promise it cannot check, since `_page` would then refuse the rest
    (München's review of 2026-12-10: models unloaded, then the step dropped).

    THE LOAD THAT GOES "AS BEFORE" IS BOUNDED TOO (München, 2026-11-30
    22:04Z: a 35B loaded beside six resident models in embed mode; the card's
    overflow went to the driver's GTT, 2.8 GB to 23.4 GB in two minutes, and
    with the processes' 31.4 GB it filled the host's 61 GB: the kernel's
    global OOM killer took a records build's parse child). Where no room could
    be made on the card, the load went into it anyway with nothing counted
    against the host; `_page` refused to page for the host's sake and the load
    then paged regardless. Never raises."""
    if short <= 0:
        return ""
    try:
        from app.engines import resident
        _mode, floor, _over = rule()
        with _paging_lock:
            avail = host_available()
            promised = _paging_held()
        if avail is None:
            return "the host's memory cannot be read" if strict else ""
        reserve = resident.CONTEXT_RESERVE
        if avail - promised - short - reserve >= floor:
            return ""
        return (f"the {short // MIB:,} MiB it is over the card would page to a host with {avail // MIB:,} MiB "
                f"available" + (f" ({promised // MIB:,} of them promised to loads paging now)" if promised else "")
                + f", under its floor of {floor // MIB:,} MiB plus a context's {reserve // MIB:,}")
    except Exception:   # noqa: BLE001 — unread: nothing refused
        return "the host's memory cannot be read" if strict else ""


def working_beside(server: str, loading: Iterable[str] = ()) -> tuple[str, ...]:
    """The models on `server`'s card that WORK now, other than those being
    loaded: their backend busy (CPU over BUSY_CPU_PERCENT, as the last
    `/system` answer gave it: a SYCL backend waiting on its card spins a
    core) or pinned by work in flight (an embed batch's, a pass's, a gate's
    pin: app/engines/model_pins.py). A model on another card is not counted: paging
    here moves nothing of it. Never raises: unread, none."""
    from app.engines import model_load, model_pins, resident
    try:
        server = model_load.server_of(server)
        skip = set(loading)
        cpu = model_load.held_cpu(server)
        pins = model_pins.recorded() or set()
        mem = resident._memory_now()
        busy = {m for m, c in cpu.items() if c > BUSY_CPU_PERCENT}
        busy |= {m for (s, m) in pins if s == server and m in cpu}
        return tuple(sorted(m for m in busy if m not in skip and (server, m) not in mem.elsewhere))
    except Exception:   # noqa: BLE001 — nothing known: nothing counted as working
        return ()


def room_unused(server: str, model: str) -> None:
    """A room made for `model` that no load will use (the mode switch gave
    up): not left marked as paged, or the model's next cold load — the first
    question's — would be told it went over the line by paging and lose paging
    for PAGE_AGAIN_S (the mode switch's seventh read, run)."""
    try:
        from app.engines import model_load
        _paged.discard((model_load.server_of(server), model))
        _paging_done((model_load.server_of(server), model))
    except Exception:   # noqa: BLE001
        pass


def load_ended(server: str, model: str, loaded: bool) -> None:
    """The outcome of a cold load, told by `model_load.ensure_loaded`: a
    model let over the line by paging whose load failed gets its room by
    unloading for PAGE_AGAIN_S. Never raises."""
    try:
        from app.engines import model_load
        key = (model_load.server_of(server), model)
        _paging_done(key)                        # loaded or not: the host now says what it holds
        if key not in _paged:
            return
        _paged.discard(key)
        if loaded:
            _no_page.pop(key, None)
            return
        _no_page[key] = time.time()
        _say("warn", f"card: {model} did not load over the line (paged): for the next "
                     f"{room_timings.get('page_again_s') / 60:.0f} min its room is made by unloading. An llama.cpp model pages only "
                     f"with GGML_SYCL_BMG_VRAM_CHECK=0 in its file (and GGML_SYCL_HOST_PINNED_MEM_2G=1, so "
                     f"that it leaves the card in pieces)")
    except Exception:   # noqa: BLE001 — a note, never a load's failure
        pass


def need_of(server: str, model: str) -> int | None:
    """The most bytes the model was seen holding on the card — this
    process's `/system` readings and the resident budget's file — or None
    never seen; 0 when its backend is on another card (it costs this one
    nothing)."""
    from app.engines import model_load, resident
    mem = resident._memory_now()
    key = (model_load.server_of(server), model)
    if key in mem.elsewhere:
        return 0
    got = [v for v in (model_load.size_vram(*key), mem.sizes.get(key)) if v]
    return max(got) if got else None


def make_room(server: str, *, need: int, horizon: float | None, for_what: str,
              protect: Iterable[tuple[str, str]] = (), exclude: Iterable[str] = (),
              page: bool = False, unload: bool = False, preempt: bool = False,
              page_only: bool = False, question: bool = False, no_page: bool = False,
              next_use: Callable[[tuple[str, str]], int | None] | None = None,
              sleep: Callable[[float], None] = time.sleep,
              clock: Callable[[], float] = time.monotonic) -> Outcome:
    """Room for `need` bytes on `server`'s card under the reclaimer's line,
    made by unloading the loaded models with the OLDEST real use first (the
    module's docstring). `horizon`: only models last used before it may go.
    `protect`: (server, model) that stay whatever their use (a question's own
    models). `exclude`: model ids of this server never considered (the model
    being loaded). `page`: the caller is a load work is waiting on, and may
    be let over the line where the node's rule is "page" (the docstring).
    `unload`: the card has already REFUSED the memory (`room_for_refused`):
    the driver could not page it, so room is made by unloading whatever the
    rule says. `preempt`: A PERSON'S QUESTION ASKS (operator, 2026-12-07: "the
    query should have the highest priority"; München's describe run held the
    35B describer busy, the question's query encoder found 0 MiB free and its
    cold start ran out its 105 s bound, the search 162.5 s): a busy model the
    question does not use is unloaded too, after every idle one, and nothing
    pages beside it — the question's load waits for no other work. Pinned
    models (a gate's, a pass's) and `protect` still stay. `question`: that
    room is a person's question's LOAD (`room_before_load`; never the plan's
    room `question_card._lru_room` asks, which unloads all it is asked or
    nothing): where the node's rule pages it pages AS ANY LOAD THERE
    (operator, 2026-12-10, "2 … like any query-mode load") — first, unloading
    nothing, where nothing works on the card; beside work (its own too, and a
    pin's) never, so it waits for that work as any load. `next_use`: the
    give-way order of a live question's own models (`eligible`); while paging
    is open to the load they give way only by PARKING ("Both: parked where
    possible, else paged", operator, 2026-12-10), and by a stop only where
    the host's floor refuses the page. `page_only`: the
    room is made by PAGING OR NOT AT ALL — never by unloading another model,
    never beside work, never past the host's floor (the keeper's preload of
    a model over the card, resident.OVER_THE_CARD_IN_QUERY_MODE; operator,
    2026-12-08). `no_page`: the room is made by GIVING BACK — parked where
    admitted, else stopped — or not at all, and nothing is let over the line
    in any mode: a gate's twin (app/engines/gate_twin.py), whose load measures beside
    the main load's work, which `working_beside` cannot see (the main load is
    `exclude`d). Never raises."""
    from app.engines import gate_twin, model_load, model_pins, model_use, resident
    server = model_load.server_of(server)
    if preempt and embed_mode():
        # IN EMBED MODE NOTHING PRE-EMPTS (operator, 2026-12-17: "the embedders have the priority, a late
        # load of chat and query related models shall be absolutely tollerated"): a question's load waits
        # for the work as any load — longer (`late_s`) — and takes what is idle (`embed_line`)
        preempt = False
    try:
        card = resident._card()
        if card is None and not unload:
            return Outcome(None, need, why="the card cannot be read")
        t = resident._threshold(server)
        if card is None:
            # THE CARD ALREADY SAID NO (#240, the Louvre's night step, 2026-12-17: a pass run with the
            # node stopped had no GPU probe to read, and its "no room made: the card cannot be read"
            # left 12 idle models on a card at 32.8 of 34.2 GB). A refusal is the card's own reading:
            # nothing is free, and `need` is made from LocalAI's per-model sizes — oldest use first,
            # pins, `protect` and work kept, as with a reading
            total = used = free = 0
        else:
            total, used = card
            free = int(t * total) - used
        if need <= free:
            return Outcome(True, need, free)
        # THE CHAT MODELS THE LOAD UNLOADS ITSELF (`group_mates`): their bytes are the load's room
        mates: dict[str, int] = {}
        if card is not None:
            got_held = model_load.held_sizes(server, max_age_s=model_load.INTERACTIVE_TTL_S)
            if got_held:
                mates = group_mates(server, exclude, got_held, model_load.held_cpu(server),
                                    model_pins.recorded() or (), resident._memory_now().elsewhere,
                                    model_load.parked(server))
        credit = sum(mates.values())
        free, used = free + credit, used - credit
        with_mates = (f" (with {', '.join(sorted(mates))}'s {credit // MIB:,} MiB, unloaded by the load itself: "
                      f"one chat model at a time)") if mates else ""
        if mates and need <= free:
            return Outcome(True, need, free, why="the chat model the load replaces gives its room" + with_mates)
        # NOTHING PAGES BESIDE WORK (operator, 2026-11-30, "D+A"; the B70 that
        # morning: a 21 GB load into 2,240 MiB free, and two encoders' pools
        # growing together past the margin, each paged buffers that RUNNING jobs
        # used — the GuC timed them out and reset the engine, and the processes
        # computing died DEVICE_LOST). While another model on the card works,
        # the load is never let over the line: idle models are unloaded for it
        # where that makes the room, else it waits (`before_load`).
        model_load.held_sizes(server, max_age_s=model_load.INTERACTIVE_TTL_S)   # the busy read is this answer's
        working = working_beside(server, exclude)
        # EMBED MODE (RECENT_S): the models idle past the line are unloaded
        # FIRST, and only what is still short pages — below, after the unloads
        embed = embed_mode() and not unload
        # ... and of those only the EMBEDDERS used since the line stay (`embed_line`, 2026-12-17)
        line = embed_line(horizon, min(horizon, time.time() - room_timings.get("embed_recent_s"))) \
            if embed and horizon is not None else None
        if page_only:
            # OVER THE CARD: paged, or left unloaded — nothing gives way to it
            if working:
                return Outcome(False, need, free, working=working,
                               why=f"{', '.join(working)} work on the card, and nothing pages beside work")
            then = "it stays unloaded until it can be paged"
            paged = None if unload or embed else _page(
                server, need=need, free=free, total=total, used=used, t=t, for_what=for_what,
                loading=tuple(exclude), then=then, but=mates)
            if paged is not None:
                return paged
            host = host_short(need - free)
            return Outcome(False, need, free, host=host,
                           why=f"{for_what} is made only by paging, and it cannot page now"
                               + (f": {host}" if host else "") + f" — {then}")
        # every model that works beside this load: the question's own and a pin's included — the
        # GuC does not ask whose job's buffers it moved (operator, 2026-11-30, "D+A")
        beside = working
        if preempt:
            working = ()                    # the question goes first: what works gives way, never pages
        # A PERSON'S QUESTION'S LOAD PAGES AS ANY LOAD OF ITS MODE (operator, 2026-12-10, "2 … like any
        # query-mode load"; the question of 15:25Z, which paged nothing, waited 30 s and was dropped).
        # Before, a question never paged, and a room it could not make "went as before" into the card,
        # within the host's floor (`host_short`) but beside whatever worked
        # — where the rule pages at all, and not a load whose paged load failed within PAGE_AGAIN_S (its
        # room is made by unloading, as before): a page planned here that `_page` refuses unloads nothing
        q_pages = (question and preempt and (page or query_mode()) and not unload and not embed and not no_page
                   and rule()[0] == "page" and not _paging_failed(server, exclude))
        # in query mode every load pages, the keeper's own too (`rule`), unless a model works
        if (page or query_mode()) and not unload and not embed and not no_page and (
                (not working and not preempt) or (q_pages and not beside)):
            paged = _page(server, need=need, free=free, total=total, used=used, t=t, for_what=for_what,
                          loading=tuple(exclude), but=mates)
            if paged is not None:
                return paged
        # THE one `/system` read — or the cold load's own, a moment ago
        held = model_load.held_sizes(server, max_age_s=model_load.INTERACTIVE_TTL_S)
        if held is None:
            return Outcome(None, need, free, why=f"{server}/system gives no per-model sizes")
        cpu = model_load.held_cpu(server)
        pins = model_pins.recorded()
        if pins is None:
            return Outcome(None, need, free, why="the pin record cannot be read")
        use = model_use.last_used()
        known = {r.key for r in resident.current()} | set(use)
        # LOADED BY HAND: adopted, at the use `hand_use` says (the docstring)
        hand = hand_use(server, [m for m in held if (server, m) not in known and not gate_twin.is_twin(m)], cpu,
                        held=held)
        use = {**use, **hand}
        known |= set(hand)
        mem = resident._memory_now()
        keep = {tuple(k) for k in protect} | {(server, m) for m in exclude}
        pinned = sorted(m for m in held if (server, m) in pins and (server, m) in known and (server, m) not in keep)
        parks, away = model_load.parks(server), model_load.parked(server)     # the same answer: no request
        # PARKED ONLY AS A RUN ADMITTED TO PARK (`_may_park`): any other gives its room by a stop
        unadmitted = {m for m in parks if m in held and m not in away and not _may_park(server, m)}
        loaded = [Loaded(m, int(size or 0), use.get((server, m)), cpu.get(m, 0.0) > BUSY_CPU_PERCENT,
                         parks=m in parks and m not in unadmitted, parked=m in away,
                         unadmitted=m in unadmitted)
                  for m, (_pid, size) in held.items()
                  if (server, m) in known and (server, m) not in keep and (server, m) not in pins
                  and (server, m) not in mem.elsewhere and not gate_twin.is_twin(m) and m not in mates]
    except Exception as e:   # noqa: BLE001 — nothing known: the load goes as before
        return Outcome(None, need, why=f"{type(e).__name__}: {str(e)[:200]}")
    now = time.time()
    if horizon is not None and not question and not preempt and query_mode():
        horizon = min(horizon, now - room_timings.get("conversation_s"))       # B3: the conversation's models stay
    if preempt and not embed and horizon is not None:
        # A QUESTION PRE-EMPTS AS OF THE MOMENT IT DECIDES (#228, 2026-12-15): its horizon, "now" when it
        # was called, came before the card's reads, and a model work stamped in between ("used more
        # recently, +1 s from the horizon") kept what pre-emption gives way. Embed mode keeps its RECENT_S
        horizon = max(horizon, now)
    if query_mode() and not question and not preempt and exclude:
        # B2 OVER THE HORIZON (docs/notes/room-order.md §9; München, 2026-12-25: the 35B deferred for
        # 70 min at the switch to query mode, every encoder and reranker touched since its own last use
        # "used more recently … from the horizon"): a load that is no question's takes room from every
        # model of a LOWER tier than its own, whatever its last use; K13's horizon and B3 bind only its
        # own tier and above. Busy, pinned and kept models stay out, as before
        from app.engines import resident as _res, room_order
        tiers: dict[str, int] = {}
        current = _res.whole_set()

        def _tier(m: str) -> int:
            if m not in tiers:
                tiers[m] = room_order.tier(server, m, current)
            return tiers[m]
        lt = min(_tier(m) for m in exclude)
        if horizon is None:
            # never used, the load had no horizon: still nothing of its own tier gives way to it
            loaded = [v for v in loaded if _tier(v.model) > lt]
        base, kept_line = line, horizon

        def line(v: Loaded, _base=base, _h=kept_line) -> float:
            if _tier(v.model) > lt:
                return now
            return (_h if _base is None else _base(v)) if _h is not None else float("-inf")
        horizon = now if horizon is None else horizon
    ahead = (lambda m: next_use((server, m))) if next_use is not None else None
    order = eligible(loaded, horizon, preempt=preempt, next_use=ahead, line=line)
    # THE ORDER IS ROOM_ORDER'S (docs/notes/room-order.md §4): `eligible` says which may go, by the
    # constraints; the one decision orders them — B2 in query mode, then the not needed soon by
    # GreedyDual-Size, the needed cheapest cold first and the biggest last, a park before a stop
    from app.engines import room_order
    rp = room_order.plan(server, order, loading=tuple(exclude), question=question or preempt,
                         next_use=ahead)          # never raises: unread, the biggest last
    order, above = list(rp.order), {m: why for m, why in rp.kept}
    # WORK BESIDE THE LOAD THAT NO GIVING WAY REMOVES: a pin's, a busy model too recently used to go —
    # what `working` was before a question's pre-emption cleared it. Nothing pages while one is left,
    # in embed mode too (München's review of dc32926a, C: an embed-mode question beside the pin of
    # "worker embed x" said "paged"; embed mode is where batches' pins are, the 11-30 DEVICE_LOST)
    stuck = tuple(m for m in beside if m not in {v.model for v in order if v.busy})
    page_rest = False                       # a question's load pages what giving way leaves short
    if q_pages:
        # ITS OWN MODELS GIVE WAY ONLY BY PARKING while a page could take their room instead ("Both:
        # parked where possible, else paged", operator, 2026-12-10); by a stop only where the host's floor
        # refuses the page
        if ahead is not None and host_short(need - free, strict=True) == "":
            order = [v for v in order if ahead(v.model) is None or v.parks]
            stuck = tuple(m for m in beside if m not in {v.model for v in order if v.busy})
        if not stuck:
            # once the busy models it may take are gone nothing works beside it, and the rest pages. The
            # fewest stops: those busy ones, then — only while the host could not take the rest — the
            # ones that park, in the order, and only where those are not enough the others; an idle one
            # that cannot park otherwise stays and is paged. Decided BEFORE anything gives way: a model
            # stopped and the step dropped all the same is paid for nothing (München's review, 2026-12-10)
            must = [v for v in order if v.busy]
            for pool in ([v for v in order if v.parks and not v.busy], [v for v in order if not v.busy]):
                take, rest = list(must), need - free - sum(_gives(server, v) for v in must)
                for v in pool:
                    if host_short(max(0, rest), strict=True) == "":
                        break
                    take.append(v)
                    rest -= _gives(server, v)
                if host_short(max(0, rest), strict=True) == "":
                    order, page_rest = [v for v in order if v in take], True
                    break
    if free + sum(v.size for v in order) < need and not (embed and not stuck and not no_page) and not page_rest:
        newer = [v for v in loaded if v not in order and v.size > 0]

        def own(v: Loaded) -> bool:     # a live question's own model, left out because it cannot park
            return bool(q_pages and ahead is not None and ahead(v.model) is not None and not v.parks)
        if q_pages:
            # the host's floor first: no wait gives it back, and the step may then go on without the model
            host = host_short(need - free - sum(v.size for v in order), strict=True)
            working = () if host else stuck
        else:
            if embed:
                working = stuck                 # the rest would page: it waits for the work, as any load
            host = "" if working else host_short(need - free)
        return Outcome(False, need, free, working=working, host=host, above=tuple(sorted(above)), why=(
            f"{for_what} needs {need // MIB:,} MiB, {max(0, free) // MIB:,} MiB free under the "
            f"{t:.2f} line{with_mates}, and the models that may give way to it hold "
            f"{sum(v.size for v in order) // MIB:,} MiB"
            + (" — kept: " + ", ".join(f"{v.model} ({above.get(v.model) or _kept_why(v, horizon if line is None else line(v), cpu, preempt=preempt, own=own(v))})"
                                       for v in newer) if newer else "")
            + (": the load waits" if above and not working and not host else "")
            + (f" — {', '.join(pinned)} pinned by work in flight" if pinned else "")
            + (f" — and {', '.join(working)} work{'s' if len(working) == 1 else ''} on the card, so nothing "
               f"pages beside {'it' if len(working) == 1 else 'them'}: the load waits" if working else "")
            + (f" — and {host}" + ("" if q_pages else ": the load waits") if host else "")))
    gone: list[Loaded] = []
    away_now: list[tuple[Loaded, int]] = []
    freed = 0
    for v in order:
        if free + freed >= need:
            break
        try:
            if model_pins.read_pinned(server, v.model):
                continue                         # a pin Louise's record does not hold: the operator's
            how, moved = give_back(server, v)
        except Exception:   # noqa: BLE001 — left on the card; the next one is asked
            continue
        if how == PARKED:
            away_now.append((v, moved))
        elif how == UNLOADED:
            gone.append(v)
        freed += moved
    paged_now = None
    given = {v.model for v in gone} | {v.model for v, _ in away_now}
    left_working = tuple(m for m in beside if m not in given)
    if page_rest and not left_working and free + freed < need:
        # A QUESTION'S: what giving way left short pages — before any model just parked is stopped
        paged_now = _page(server, need=need, free=free + freed, total=total, used=used - freed, t=t,
                          for_what=for_what, loading=tuple(exclude), but=mates)
    # WHAT THE CHECK ABOVE COUNTED IS MADE. It counted each victim at all it
    # holds; a park gives back only the weights (bge-m3: 603 of 939 MB — its
    # process keeps the rest). Where the parks left the room short, the
    # models just parked are stopped for what their processes still hold,
    # oldest use first, until it fits: otherwise models were parked and
    # stopped and the load still had no room — paid for nothing (the review
    # of 2026-11-25, reproduced: 360 MiB free, a 900 MiB model parked, a
    # 1,000 MiB one stopped, "1,935 of 2,200 MiB made")
    if paged_now is None and away_now and free + freed < need:
        # READ AGAIN FIRST: the stops above took seconds, and a model parked
        # at their start may have been asked for since — pinned by an embed
        # batch and back on the card. Such a one is neither stopped nor
        # counted: the room its park gave is taken again
        try:
            model_load.loaded_models(server, 0.0)
            still, pins_now = model_load.parked(server), model_pins.recorded()
        except Exception:   # noqa: BLE001 — unread: none of them is stopped
            still, pins_now = {}, None
        for v, moved in list(away_now):
            if v.model not in still:
                away_now.remove((v, moved))
                freed -= moved
        for v, moved in list(away_now):
            if free + freed >= need:
                break
            left = max(0, v.size - moved)
            try:
                if (not left or pins_now is None or (server, v.model) in pins_now
                        or model_pins.read_pinned(server, v.model)):
                    continue
                if model_load.unload(server, v.model):
                    away_now.remove((v, moved))
                    gone.append(v)
                    freed += left
            except Exception:   # noqa: BLE001 — it stays parked
                continue
    if paged_now is None and embed and not no_page and not left_working and free + freed < need:
        # what the unloads left short pages: the models used in the last
        # RECENT_S stay loaded (operator, 2026-12-02)
        paged_now = _page(server, need=need, free=free + freed, total=total, used=used - freed, t=t,
                          for_what=for_what, loading=tuple(exclude), but=mates)
    said = f"{need // MIB:,} MiB needed, {max(0, free) // MIB:,} MiB were free under the {t:.2f} line{with_mates}"
    if rp is not None:
        if above:
            said += "; kept " + ", ".join(f"{m} ({why})" for m, why in sorted(above.items()))
        try:
            room_order.rise(rp, gone)                # GreedyDual-Size's L, to the H of what gave way
        except Exception:   # noqa: BLE001 — a lost rise ages nothing
            pass

    def cost(v: Loaded, state: str = "cold") -> str:
        if v.model not in rp.facts:
            return ""
        if state == "cold":
            return f", {rp.says(v.model)}"
        s, measured = room_order.bring_back(v.model, state, v.size)
        return f", ~{s:.1f} s back {state}" + ("" if measured else ", estimated")
    if away_now:
        _say("info", f"card: parked {', '.join(f'{v.model} ({_ago(now, v.last_used)}, {moved // MIB:,} MiB to host memory{_in_s(server, v.model)}{cost(v, "parked")})' for v, moved in away_now)} "
                     f"for {for_what} — {said}; its process stays and its next request brings the weights "
                     f"back in the time of a copy (operator, 2026-11-25: \"Do parking.\")")
    if gone:
        _say("info", f"card: unloaded {', '.join(f'{v.model} ({_ago(now, v.last_used)}, {v.size // MIB:,} MiB' + (', it was parked: what its process still held' if v.parked else '') + (', its file says it parks and its run is not admitted to (not gated with its park cycles, not yet bound to this process, or a collection file not read): stopped' if v.unadmitted else '') + cost(v) + ')' for v in gone)} "
                     f"for {for_what} — {said}; the order is the room's (docs/notes/room-order.md: the models not "
                     f"needed soon first, then the cheapest to bring back, the biggest last); "
                     f"asked by {_asked_by(question)}")
    if paged_now is not None:
        return Outcome(True, need, free, tuple(v.model for v in gone), why="paged",
                       parked=tuple(v.model for v, _ in away_now), paged=paged_now.paged)
    if free + freed < need:
        if q_pages:
            host = host_short(need - free - freed, strict=True)
            working = () if host else left_working
        else:
            if embed:
                working = left_working
            host = "" if working else host_short(need - free - freed)
        return Outcome(False, need, free, tuple(v.model for v in gone),
                       f"{for_what}: {(free + freed) // MIB:,} of {need // MIB:,} MiB made"
                       + (f" — {', '.join(working)} work on the card: the load waits" if working else "")
                       + (f" — {host}" + ("" if q_pages else ": the load waits") if host else ""),
                       parked=tuple(v.model for v, _ in away_now), working=working, host=host)
    # NEVER LOADED BEFORE THE DRIVER SHOWS IT (xe overcommits silently)
    deadline = clock() + room_timings.get("room_wait_s")
    while True:
        try:
            card = resident._card()
        except Exception:   # noqa: BLE001
            card = None
        if card is None or int(t * card[0]) - card[1] >= need or clock() >= deadline:
            break
        sleep(room_timings.get("room_poll_s"))
    return Outcome(True, need, free, tuple(v.model for v in gone), parked=tuple(v.model for v, _ in away_now))


def _may_park(server: str, model: str) -> bool:
    """Whether a model LocalAI lists as one that parks may be PARKED by this
    node now — its PROCESS, (pid, started_at) as the listing this process
    read last names it (`model_load.known_process`, no request) —
    (`run_check.park_admitted`): an encoder only once the run heard from
    that process has its park cycles counted for every collection that uses
    it; a model that is no collection's encoder as LocalAI says. Anything
    that cannot be read is a stop — always right — never a park. Asked by
    EVERY path that gives a model's room back: the evictor and the question
    card (app/ask/question_card.py)."""
    try:
        from . import model_load, run_check
        got = model_load.known_process(server, model)
        return run_check.park_admitted(server, model, got[0] if got is not None else None) is not False
    except Exception:   # noqa: BLE001
        return False


#: what `give_back` did
PARKED, UNLOADED, KEPT = "parked", "unloaded", "kept"


def _in_s(server: str, model: str) -> str:
    took = park_took(server, model)
    return "" if took is None else f" in {took:.2f} s"


#: (server, model) -> the seconds its last park took, as this process asked
#: it — said on the "card: parked" line. WHAT THE BYTE CHECK COSTS IS READ
#: THERE (operator, 2026-11-26: "On but monitor if it creates overhead" —
#: `GGML_SYCL_PARK_VERIFY=1` reads the card's bytes back at every return):
#: a park beside 0.14–0.23 s and a return ("parked: … came back from host
#: memory in N s") beside 0.23–0.39 s, measured on the card's copies without
#: the check (docs/notes/parking-keeper.md §4)
_park_took: dict[tuple[str, str], float] = {}
#: (server, model) -> the bytes its last park took off the card: a park gives
#: back only the weights (bge-m3: 603 of the 939 MB it holds), and a
#: question's plan counts it at that (`_gives`)
_park_gave: dict[tuple[str, str], int] = {}


def _gives(server: str, v: Loaded) -> int:
    """What `v` is expected to give back: all it holds, but a model that
    parks at what its last park here took off the card, where one was seen
    (a first park is counted whole; `make_room` stops what the parks left
    short, as before). München's review of dc32926a, E: counted whole, the
    plan passed, `_page` refused the rest, and the parked models were then
    stopped with the step dropped all the same."""
    gave = _park_gave.get((server, v.model)) if v.parks and not v.parked else None
    return min(v.size, gave) if gave else v.size


def park_took(server: str, model: str) -> float | None:
    from app.engines import model_load
    return _park_took.get((model_load.server_of(server), model))


def give_back(server: str, v: Loaded) -> tuple[str, int]:
    """ONE MODEL GIVES ITS ROOM BACK: parked where LocalAI says it parks and
    it is not parked already, stopped otherwise (the module's docstring).
    (PARKED | UNLOADED | KEPT, the bytes that left the card): a parked one at
    what the answer says went to the host, never more than it held; a stopped
    one at what it held; a busy one, or one the runner would not stop, KEPT
    and 0. A model the park found gone is UNLOADED — it is off the card and
    nothing was sent after it."""
    from app.engines import model_load
    if v.parks and not v.parked:
        t0 = time.monotonic()
        how, moved = model_load.park(server, v.model)
        if how == model_load.PARKED:
            _park_took[(model_load.server_of(server), v.model)] = time.monotonic() - t0
            if moved:
                _park_gave[(model_load.server_of(server), v.model)] = moved
            return PARKED, min(moved, v.size) if moved else v.size
        if how == model_load.PARK_BUSY:
            return KEPT, 0
        if how == model_load.PARK_GONE:
            return UNLOADED, v.size
    return (UNLOADED, v.size) if model_load.unload(server, v.model) else (KEPT, 0)


def ask_servers() -> set[str]:
    """The model servers of Ask's own models (CHAT_URL, TRANSLATE_URL): where
    a question's models land beside the embedders, whatever the keeper's set."""
    from app.store import config
    from app.engines import model_load
    return {model_load.server_of(u) for u in (config.CHAT_URL, config.TRANSLATE_URL) if u}


def give_back_to_embedders(server: str, *, why: str) -> tuple[str, ...]:
    """IN EMBED MODE, THE CARD BACK TO THE EMBEDDERS WHEN A QUESTION IS OVER
    (operator, 2026-12-17: "In embed mode the embedders have the priority"):
    a question there takes no embedder's place — nothing pre-empts, and the
    embedders standing aside for it stay loaded — so its models (the chat
    model, the translator, a reranker, speech) come in by paging, over the
    card. Left there, the embedders' work resumes on a card the driver still
    pages: the B70's hang (xe moving buffers while another process computes,
    then a GuC reset; 2026-12-14 and 12-15, "a full card in embed mode with a
    9.7 GB non-encoder"). So, while no person's question holds the node and
    the card reads over its reclaimer's line — its count, or what its models
    take at rest against its size (`resident._overcommitted`) — the idle
    models that are NOT embedders (`model_load.is_embedder`) give their room
    back (`give_back`: parked where admitted, else stopped), the oldest real
    use first, until the excess is covered. Never an embedder, a pinned
    model, a busy one, a gate's twin, nor one on another card. Outside embed
    mode: nothing. Returns the models given back. Never raises."""
    from app.engines import gate_twin, model_load, model_pins, model_use, resident
    try:
        if not embed_mode() or resident._question_now():
            return ()
        server = model_load.server_of(server)
        card = resident._card()
        if card is None:
            return ()
        t = resident._threshold(server)
        total, used = card
        mem = resident._memory_now()
        over = resident._overcommitted([server], mem, card)
        excess = max(used - int(t * total), (over[0] - int(t * total)) if over is not None else 0)
        if excess <= 0:
            return ()
        held = model_load.held_sizes(server, max_age_s=model_load.INTERACTIVE_TTL_S)
        pins = model_pins.recorded()
        if held is None or pins is None:
            return ()                            # nothing is given back on a guess
        cpu = model_load.held_cpu(server)
        use = model_use.last_used()
        away = model_load.parked(server)
        parks = model_load.parks(server)
        from app.engines import room_order
        # THE ROOM'S ORDER (docs/notes/room-order.md §4.1): what is not needed soon first, by
        # GreedyDual-Size, then the needed, the cheapest to bring back first and the biggest last
        rp = room_order.plan(server, [
            Loaded(m, max(int(size or 0), model_load.size_vram(server, m) or 0), use.get((server, m)),
                   parks=m in parks and _may_park(server, m))
            for m, (_pid, size) in held.items()
            if not model_load.is_embedder(m) and (server, m) not in pins and m not in away
            and cpu.get(m, 0.0) <= BUSY_CPU_PERCENT and size and (server, m) not in mem.elsewhere
            and not gate_twin.is_twin(m)])
        gone: list[str] = []
        went: list[Loaded] = []
        freed = 0
        for v in rp.order:
            if freed >= excess:
                break
            try:
                if model_pins.read_pinned(server, v.model):
                    continue                     # a pin Louise's record does not hold: the operator's
                how, moved = give_back(server, v)
            except Exception:   # noqa: BLE001 — left on the card; the next one is asked
                continue
            if how in (PARKED, UNLOADED):
                gone.append(f"{v.model} ({how}, {rp.says(v.model)})")
                went.append(v)
                freed += moved
        room_order.rise(rp, went)
        if gone:
            _say("info", f"card: {', '.join(gone)} gave the embedders their card back ({why}) — it read "
                         f"{excess // MIB:,} MiB over its {t:.2f} line, {freed // MIB:,} MiB given back; in "
                         f"embed mode the embedders have the priority and Ask's models load again when a "
                         f"question asks for them (operator, 2026-12-17)")
        return tuple(g.split(" (")[0] for g in gone)
    except Exception:   # noqa: BLE001 — the card as it is
        return ()


#: a model used this recently is IN USE: its own requests bring it back to
#: the card, and stopping it would cut a batch short (`host_leftovers`)
HOST_IDLE_S = 60.0
#: a model reads IN HOST MEMORY under this share of what it holds AT REST
HOST_SHARE = 0.5
#: ...or under this share of the LARGEST it was seen holding: nothing of it
#: is on the card (2 %: tts-omnivoice read 1.1 MiB of 2,867, 0.04 %)
NOTHING_SHARE = 0.02
#: a model `host_leftovers` stopped is not stopped by it again for this long:
#: loaded back and paged out again, the card is too full for the set, and
#: that is the budget's to say — never a stop and a load at every beat
LEFTOVER_AGAIN_S = 3600.0
#: (server, model) -> when `host_leftovers` last stopped it (monotonic)
_left_at: dict[tuple[str, str], float] = {}


def host_leftovers(servers: Iterable[str], in_set: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """WHAT THE DRIVER PAGED TO HOST MEMORY UNDER A PAGING RULE DOES NOT STAY
    THERE UNDER ANOTHER (München, 2026-11-25 22:30Z, the first switch from
    query to embed mode). In query mode nothing is unloaded while the host has
    memory, and the driver keeps the idle models there — 15.9 GiB that night:
    MADLAD, both rerankers and the speech model, each reading 0 MiB on the
    card. They are still of embed mode's set ("Chat, speech, rerankers, madlad
    are preloaded too"), so the keeper took them as loaded and loaded nothing;
    nobody asks them while no question comes, so nothing brought them back to
    the card; and LocalAI counts the CARD — 15.6 of 32 GiB — so it never
    claimed them. The parse pool started beside them: MemAvailable 21.9 ->
    7.8 -> 5.3 -> 4.4 -> 3.6 GiB in two minutes, the file cache squeezed from
    16.4 to 4.3 GiB, until München stopped the four by hand (gtt 15,488 ->
    1,720 MiB, MemAvailable 15.8 -> 30.3 GiB at once).

    So, WHERE THE RULE IN FORCE IS NOT "page" (`rule`), a model that
      - Louise knows — of the keeper's set (`in_set`) or with a use row:
        never a model somebody loaded by hand,
      - is IN HOST MEMORY: it reads NOTHING on the card where it was seen
        holding some (under NOTHING_SHARE of its largest: a paged-out model
        reads a MiB or less, not zero), or under HOST_SHARE of what it holds
        AT REST where this node knows that (`resident.rest_known`). NEVER judged against the
        LARGEST it was seen holding: a model that makes its context on demand
        rests far under it by design — vega-dar-legal-it about 1.8 GiB at rest
        against 8,453 MiB at its largest, 0.21 — and the first cut of this
        would have stopped it, whole and on the card, at every idle minute
        (the review of 2026-11-25, reproduced). At rest unknown and something
        on the card: left alone. Neither parked (its own rule, `host_claims`),
        nor on another card, nor one that holds no VRAM;
      - was not stopped by this within LEFTOVER_AGAIN_S,
      - is IDLE: no real use in the last HOST_IDLE_S (one in use is brought
        back by its own requests), and its backend is not busy,
      - is not pinned by a gate or a pass,
    is stopped — all of them at one call, the keeper's first beat after the
    switch. THE KEEPER THEN LOADS BACK, ONTO THE CARD, THOSE ITS BUDGET HOLDS
    (its ordinary loads, behind the beat); the others load at their first
    request. A model that is on the card stays, whatever its set: the card's
    room is LocalAI's to claim ("nothing is evicted only because it's idle,
    only if space is claimed", operator, 2026-11-08 — here the space is the
    host's, claimed by the rule that gives the host to the parse pool).

    THE STANDARD ALTERNATIVE, written down: bring each back with one request
    (the driver moves a model to the card as it is used: 0.2-0.3 s measured
    for a small one) instead of a stop and a load (2-38 s, model-profile.md).
    It needs a request per role sent WITHOUT the "is it loaded" check every
    caller's warm goes through (`model_load.ensure_loaded`), and it frees the
    host only as fast as the card takes each model; a stop frees it at once,
    which is what the two minutes above asked for. It would pay if switches
    of mode became frequent.

    Returns the (server, model) stopped. Never raises."""
    try:
        servers, in_set = list(servers), [tuple(k) for k in in_set]
        if rule()[0] == "page":
            # back under a paging rule the hour's limit ends: what is paged out
            # there and found again at the next switch is stopped again
            _left_at.clear()
            return []
        found = _in_host_memory(servers, in_set, again=True)
        if found is None:
            return []                            # the pin record cannot be read: nothing is stopped on a guess
        gone = _stop(found)
        if gone:
            back = [k[1] for k, _ in gone if k in {tuple(x) for x in in_set}]
            _say("info", f"card: unloaded {', '.join(f'{k[1]} (about {out // MIB:,} MiB in host memory)' for k, out in gone)} "
                         f"— idle, and held by the driver in host memory since the rule was \"page\" (query "
                         f"mode): under the rule in force the host's memory is the parse pool's, and the "
                         f"card's count would never have claimed them. "
                         + (f"The keeper loads back onto the card those its budget holds ({', '.join(back)}); "
                            if back else "")
                         + "the others load at their first request")
        return [k for k, _ in gone]
    except Exception:   # noqa: BLE001 — nothing stopped: the next beat asks again
        return []


def _in_host_memory(servers: Iterable[str], in_set: Iterable[tuple[str, str]], *,
                    again: bool) -> list[tuple[tuple[str, str], int]] | None:
    """The idle models Louise knows that the driver holds in host memory, as
    `host_leftovers` reads them: ((server, model), about how many bytes of it
    are in host memory). `again`: leave out what `host_leftovers` stopped
    within LEFTOVER_AGAIN_S. None where the pin record cannot be read."""
    from app.engines import gate_twin, model_load, model_pins, model_use, resident
    in_set = {tuple(k) for k in in_set}
    pins = model_pins.recorded()
    if pins is None:
        return None
    use = model_use.last_used()
    mem = resident._memory_now()
    now = time.time()
    out: list[tuple[tuple[str, str], int]] = []
    for s in sorted({model_load.server_of(x) for x in servers}):
        held = model_load.held_sizes(s)       # the beat's own reading
        if held is None:
            continue
        cpu, away = model_load.held_cpu(s), model_load.parked(s)
        for m, (_pid, size) in sorted(held.items()):
            key = (s, m)
            if (key in pins or (key not in use and key not in in_set) or key in mem.elsewhere or m in away
                    or gate_twin.is_twin(m) or cpu.get(m, 0.0) > BUSY_CPU_PERCENT
                    or now - use.get(key, float("-inf")) < room_timings.get("host_idle_s")):
                continue
            if again and time.monotonic() - _left_at.get(key, float("-inf")) < room_timings.get("leftover_again_s"):
                continue                     # stopped by this within the hour: the budget's to say now
            largest = max(mem.sizes.get(key) or 0, model_load.size_vram(s, m) or 0)
            if not largest:
                continue                     # holds no VRAM, or never seen holding any
            here = int(size or 0)
            rest = resident.rest_known(s, m, mem)
            # NOTHING on the card is next to nothing, not zero: the node's
            # paged-out models read 0.4-1.1 MiB (app/engines/resident.py
            # `_overcommitted`); the lowest share a whole model was seen
            # at is 0.21 (an on-demand one at rest)
            nothing = here < NOTHING_SHARE * largest
            if not nothing and (not rest or here >= HOST_SHARE * rest):
                continue                     # on the card, or nobody knows what it rests at
            out.append((key, max(0, (rest or largest) - here)))
    return out


def _in_order(found: list[tuple[tuple[str, str], int]]) -> list[tuple[tuple[str, str], int]]:
    """`found` ((server, model), bytes) in THE ROOM'S ORDER, server by server
    (app/engines/room_order.py; docs/notes/room-order.md §4.1): what is not
    needed soon first, then the needed, the cheapest to bring back first and
    the biggest last. Unread, as given."""
    from app.engines import model_load, model_use, room_order
    try:
        use = model_use.last_used()
        out: list[tuple[tuple[str, str], int]] = []
        for s in sorted({k[0] for k, _b in found}):
            mine = {k[1]: (k, b) for k, b in found if k[0] == s}
            loaded = [Loaded(m, max(model_load.size_vram(s, m) or 0, b, 1), use.get((s, m))) for m, (_k, b)
                      in mine.items()]
            out += [mine[v.model] for v in room_order.plan(s, loaded).order]
        return out
    except Exception:   # noqa: BLE001 — the order unread: as found
        return list(found)


def _stop(found: list[tuple[tuple[str, str], int]], *,
          enough: int | None = None) -> list[tuple[tuple[str, str], int]]:
    """Stop `found` in its order — all of them, or until about `enough`
    bytes of host memory are given back — skipping a model LocalAI holds a
    pin for that Louise's record does not (the operator's). Never raises."""
    from app.engines import model_load, model_pins
    gone: list[tuple[tuple[str, str], int]] = []
    freed = 0
    for key, out in found:
        if enough is not None and freed >= enough:
            break
        s, m = key
        try:
            if model_pins.read_pinned(s, m):
                continue                 # a pin Louise's record does not hold: the operator's
            if model_load.unload(s, m):
                _left_at[key] = time.monotonic()
                gone.append((key, out))
                freed += out
        except Exception:   # noqa: BLE001 — left where it is; the next beat asks again
            continue
    return gone


def host_pages(servers: Iterable[str], in_set: Iterable[tuple[str, str]] = ()) -> list[tuple[str, str]]:
    """UNDER A PAGING RULE, THE HOST'S FLOOR IS KEPT AT EVERY BEAT, not only
    at a load (2026-11-29 07:56:09Z: the worker killed by a GLOBAL OOM, the
    processes' RSS 18.3 of 61 GiB and ~40 GiB held by the driver in host
    memory — query mode's paging, a 35B loaded by hand in LocalAI beside
    Louise's own, the embedders reloaded and the speech model last). The
    floor was checked only when THE KEEPER loaded (`_page`); what loads
    without it — by hand, a context made on demand — moved more of the card
    to the host, and nothing answered until the kernel did.

    Query mode keeps its rule — "nothing is unloaded while the host has
    memory" (operator, 2026-11-25) — and this is its other half: when the
    host's available memory is UNDER its floor plus a context's reserve, the
    idle models Louise knows that the driver holds in host memory are
    stopped in the room's order (`_in_order`: the biggest last), until about
    the shortfall is given back.
    Never a model loaded by hand, nor in use, busy, pinned by a gate, a pass
    or the operator. Their next request pays a load. Returns the models
    stopped. Never raises."""
    from app.engines import resident
    try:
        mode, floor, _over = rule()
        if mode != "page":
            return []
        avail = host_available()
        if avail is None:
            return []                            # unread: nothing is stopped on a guess
        short = floor + resident.CONTEXT_RESERVE - avail
        if short <= 0:
            return []
        found = _in_host_memory(servers, in_set, again=False)
        if not found:
            return []
        gone = _stop(_in_order(found), enough=short)
        if gone:
            _say("warn", f"card: the host has {avail // MIB:,} MiB available, under its floor of "
                         f"{floor // MIB:,} MiB plus a context's {resident.CONTEXT_RESERVE // MIB:,}: unloaded "
                         + ", ".join(f"{k[1]} (about {out // MIB:,} MiB in host memory)" for k, out in gone)
                         + " — idle, and paged to the host by the driver under the paging rule (query mode "
                           "pages while the host has memory, operator 2026-11-25); each loads again at its "
                           "next request")
        return [k for k, _ in gone]
    except Exception:   # noqa: BLE001 — nothing stopped: the next beat asks again
        return []


#: THE MEMORY RING (the OOM rule, CLAUDE.md: a memory kill is released with
#: its cause or a diagnostic that names it the next time; 2026-11-29's global
#: OOM had neither the host's nor the card's numbers behind it): one row a
#: keeper beat in state/memory-ring.jsonl, the last RING_ROWS kept
RING_ROWS = 240


def ring_path():
    from app.store import config
    return config.louise_root() / "state" / "memory-ring.jsonl"


def hand_path():
    from app.store import config
    return config.louise_root() / "state" / "hand-loads.json"


def hand_use(server: str, models: Iterable[str], cpu: dict[str, float] | None = None,
             *, now: float | None = None, held: Iterable[str] | None = None) -> dict[tuple[str, str], float]:
    """THE MODELS LOADED BY HAND on `server` (the module's docstring), each
    with its last use: the later of when Louise first saw it loaded and when
    it last saw its backend working (cpu over BUSY_CPU_PERCENT, `cpu` as the
    same `/system` answer gives it). `models` are those loaded now that
    Louise does not know; the record keeps them and forgets every other
    model of `server` (unloaded, or one Louise came to know). Written whole
    and renamed into place; two processes may race, and the loser's reading
    is lost — a recency, never a correctness. Never raises: unread, each is
    first seen now (nothing is unloaded at first sight).

    `held`: every model loaded on `server` now. An entry is forgotten only
    when its model is no longer held (#228, 2026-12-15): what one process
    "knows" another may not (`resident.current()` is the worker's keeper's),
    and dropping the entry of a model the worker knows made the web find it
    "first seen now" at its next reading — the one moment it may not give
    way. Without `held`, the old rule (the models passed)."""
    import json
    now = time.time() if now is None else now
    cpu = cpu or {}
    models = sorted(set(models))
    path = hand_path()
    try:
        rec = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(rec, dict):
            rec = {}
    except Exception:   # noqa: BLE001 — unread: every one first seen now
        rec = {}
    out: dict[tuple[str, str], float] = {}
    mine = {f"{server}|{m}" for m in (models if held is None else set(held) | set(models))}
    kept = {k: v for k, v in rec.items() if not k.startswith(f"{server}|") or k in mine}
    for m in models:
        k = f"{server}|{m}"
        seen = kept.get(k) if isinstance(kept.get(k), dict) else {}
        first = float(seen.get("first", now))
        last = float(seen.get("working", first))
        if cpu.get(m, 0.0) > BUSY_CPU_PERCENT:
            last = now
        kept[k] = {"first": first, "working": last}
        out[(server, m)] = max(first, last)
    if kept != rec:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # THE WRITER'S OWN temporary file: a name shared by the worker's and the web's beats let one
            # rename the other's half-written bytes into place, and an unreadable record makes every hand
            # load "first seen now" — the one moment it may not give way (#228, 2026-12-15)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(kept, sort_keys=True), encoding="utf-8")
            tmp.replace(path)
        except Exception:   # noqa: BLE001 — a recency, never a load's failure
            pass
    return out


def note_hand_use(servers: Iterable[str]) -> None:
    """At each beat of the keeper: the models loaded by hand on each server,
    and whether each works now, into `hand_use`'s record — so that the one
    the operator is using is seen used between two loads. One cached
    `/system` read per server. Never raises."""
    from app.engines import gate_twin, model_load, model_use, resident
    try:
        use = model_use.last_used()
        known = {r.key for r in resident.current()} | set(use)
        for s in sorted({model_load.server_of(x) for x in servers}):
            held = model_load.held_sizes(s)
            if held is None:
                continue
            hand_use(s, [m for m in held if (s, m) not in known and not gate_twin.is_twin(m)],
                     model_load.held_cpu(s), held=held)
    except Exception:   # noqa: BLE001 — a recency, never the beat's failure
        pass


def room_for_refused(server: str, model: str, *, protect: Iterable[tuple[str, str]] = (),
                     asked_by: str = "a question") -> Outcome:
    """THE CARD REFUSED `model` MEMORY FOR A QUESTION (503 `no_room_on_device`;
    operator, 2026-11-29, "B": "Louise unloads its own least recently used
    idle model, then asks once more"). The driver could not page it, so the
    room is made by UNLOADING, in query mode too — a context's worth
    (`resident.CONTEXT_RESERVE`), oldest real use first, as for work (the
    horizon is now), the question's own models (`protect`) and `model` kept.
    A hand load is a candidate as any (`hand_use`). `asked_by` names who was
    refused, in the line said ("a question", "a re-check").

    A PERSON'S QUESTION PRE-EMPTS HERE TOO (operator, 2026-12-07: "the query
    should have the highest priority"; #228, 2026-12-15): where THIS process's
    question asked (`question_asked`, as `room_before_load` decides it), a
    model work holds busy gives way after every idle one, and every model its
    questions asked for stays. Refused for its query, a question made room
    only from idle models, and a describe pass's 35B kept the card. Never
    raises."""
    from app.engines import model_load, model_use, resident
    try:
        server = model_load.server_of(server)
        # read the card as it is now: the refusal changed what it holds
        model_load.loaded_models(server, 0.0)
    except Exception:   # noqa: BLE001 — the decision reads what it can
        pass
    asked = question_asked(server, model) if model_use.counts() else None
    out = make_room(server, need=resident.CONTEXT_RESERVE, horizon=time.time(),
                    for_what=f"{model}'s working memory (the card refused it)",
                    protect=list(protect) + sorted(asked or ()), exclude=(model,), unload=True,
                    preempt=asked is not None)
    _say("info", f"card: the card refused {model} memory for {asked_by} — "
                 + (f"unloaded {', '.join(out.unloaded)}" if out.unloaded else
                    f"parked {', '.join(out.parked)}" if out.parked else
                    f"no room made: {out.why or 'nothing could give way'}")
                 + (", asked once more" if out.fits else ""))
    return out


def question_models() -> list[tuple[str, str]]:
    """A question's other models, kept when the card refuses one of them
    memory: the chat model and the translator (as app/engines/embeddings.py
    `_room_made_for` keeps them)."""
    from app.store import config
    from app.engines import model_load
    return [(model_load.server_of(u), m) for u, m in (
        (config.CHAT_URL, config.CHAT_MODEL), (config.TRANSLATE_URL, config.TRANSLATE_MODEL)) if u and m]


def ask_once_more(url: str, model: str | None, call: Callable[[], Any], *,
                  protect: Iterable[tuple[str, str]] = ()) -> Any:
    """THE CARD REFUSED A REQUEST MEMORY, AND IS ASKED ONCE MORE (operator,
    2026-11-29, "B": "Louise unloads its own least recently used idle model,
    then asks once more"; extended on 2026-11-30 from the query encoders to
    every model a question or a pass asks — the chat, the reranker, the
    translator, the describer). `call()` sends the request and returns the
    server's answer. An answer that is LocalAI's 503 `no_room_on_device` (the
    engine's pool commit refused, 0041: the graph failed, the backend lives)
    makes room by unloading the oldest real use (`room_for_refused`), the
    question's own models and `protect` kept, and is asked ONCE more; where no
    room could be made, the refusal is returned as it came — a deferral for
    the caller, as before. Never asks twice."""
    from app.engines import httpc
    r = call()
    if not model or httpc.no_room(r) is None:
        return r
    keep = list(protect) + question_models()
    if not room_for_refused(url, model, protect=keep).fits:
        return r
    close = getattr(r, "close", None)               # a streamed answer holds its connection otherwise
    if callable(close):
        try:
            close()
        except Exception:   # noqa: BLE001 — closed or not, the second call goes
            pass
    return call()


def note_memory(servers: Iterable[str]) -> None:
    """One row: when, the host's available memory and its floor, the rule,
    and per server each model LocalAI holds with what it reads on the card
    now and the largest it was seen holding — so the model in host memory
    shows as the gap. Never raises."""
    import json
    from app.engines import model_load, resident
    try:
        mode, floor, over = rule()
        mem = resident._memory_now()
        row = {"t": round(time.time(), 1), "avail": host_available(), "floor": floor, "rule": mode,
               "servers": {}}
        for s in sorted({model_load.server_of(x) for x in servers}):
            held = model_load.held_sizes(s)
            if held is None:
                continue
            row["servers"][s] = {m: [int(size or 0),
                                     max(mem.sizes.get((s, m)) or 0, model_load.size_vram(s, m) or 0)]
                                 for m, (_pid, size) in sorted(held.items())}
        path = ring_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) > 2 * RING_ROWS:
            tmp = path.with_suffix(".tmp")
            tmp.write_text("\n".join(lines[-RING_ROWS:]) + "\n", encoding="utf-8")
            tmp.replace(path)
    except Exception:   # noqa: BLE001 — a diagnostic never fails the beat
        pass


def host_claims(servers: Iterable[str]) -> list[str]:
    """THE HOST CLAIMS ITS MEMORY BACK FROM A PARKED MODEL. LocalAI checks
    the host's floor only at the moment it parks, and never stops a parked
    model by itself (docs/notes/parking-step-2.md §7, the fourth difference:
    "that decision is the keeper's"). When the host's available memory is
    UNDER the floor (`rule`: `[models] page_floor_gib`), the parked model
    first in the room's order (`_in_order`) is stopped — ONE a call (the keeper's beat),
    never one a gate or a pass has pinned — and its weights leave host
    memory; its next request pays a load, as before parking. The parse
    pool's room comes before a model's quick return (43 memory kills of the
    worker, 2026-11-19). Space is claimed here as for every unload: by the
    host, where `make_room` answers the card. Returns the models stopped.
    Never raises."""
    from app.engines import model_load, model_pins, model_use, resident
    try:
        floor = rule()[1]
        avail = host_available()
        if avail is None or floor <= 0 or avail >= floor:
            return []
        pins = model_pins.recorded()
        if pins is None:
            return []                            # the pin record cannot be read: nothing is stopped on a guess
        use = model_use.last_used()
        known = set(use) | {r.key for r in resident.current()}      # never a model somebody parked by hand
        away = [(s, m, host) for s in sorted({model_load.server_of(x) for x in servers})
                for m, (host, _needed) in model_load.parked(s).items()
                if (s, m) not in pins and (s, m) in known]
        s = m = None
        by = {(a[0], a[1]): a for a in away}
        for (_s, _m), _b in _in_order([((a[0], a[1]), a[2]) for a in away]):    # the room's order
            cand = by[(_s, _m)]
            if not model_pins.read_pinned(cand[0], cand[1]):        # a pin the record does not hold: the operator's
                s, m, host = cand
                break
        if m is None or not model_load.unload(s, m):
            return []
        _say("info", f"card: {m} was parked — {host // MIB:,} MiB of weights in host memory — and is stopped: "
                     f"the host has {avail // MIB:,} MiB available, under its floor of {floor // MIB:,} MiB "
                     f"([models] page_floor_gib). Its next request pays a load; the parked models go in "
                     f"the room's order (docs/notes/room-order.md), one a beat")
        return [m]
    except Exception:   # noqa: BLE001 — nothing stopped: the next beat asks again
        return []


def make_room_for(server: str, model: str, *, horizon: float | None,
                  protect: Iterable[tuple[str, str]] = (), **kw) -> Outcome:
    """`make_room` for loading `model`: its largest known size (`need_of`);
    never seen, nothing is told and nothing unloaded."""
    need = need_of(server, model)
    if need is None:
        return Outcome(None, why=f"{model} was never seen loaded: its size is not known")
    if need == 0:
        return Outcome(True, 0)
    return make_room(server, need=need, horizon=horizon, for_what=model, protect=protect,
                     exclude=(model,), **kw)


def _asked_by(question: bool) -> str:
    """WHO ASKED FOR THE ROOM, named on every unload line (voice-first.md
    §10.1: the 12-17 unload of the 35B could not be traced to its caller once
    the worker's log was gone). Never raises."""
    try:
        from app.engines import model_use
        who = ("a person's question" if question else
               "work outside a question" if model_use.counts() else "Louise's own load (a preload, a chain's end, a gate)")
    except Exception:   # noqa: BLE001 — unread: the thread alone
        who = "an unknown caller"
    return f"{who}, thread {threading.current_thread().name}, pid {os.getpid()}"


def horizon_for(server: str, model: str) -> float | None:
    """For work, now; for Louise's own load (inside `model_use.not_work`),
    the model's own last real use (None: never used)."""
    from app.engines import model_load, model_use
    if model_use.counts():
        return time.time()
    return model_use.last_used().get((model_load.server_of(server), model))


def before_load(server: str, model: str, *, sleep: Callable[[float], None] = time.sleep,
                clock: Callable[[], float] = time.monotonic) -> Outcome | None:
    """The cold-load hook (`model_load.ensure_loaded`): room made for
    `model` before its load, unless the keeper made it already or the
    node's mode unloads nothing — and a room that could NOT be made SAID
    (München, 2026-11-26: the query-mode switch's 35B was "10,172 MiB over
    the line … room is made by unloading", nothing was unloaded and no line
    said why; the load went into the full card and died for device memory
    75 s later).

    A LOAD THAT WOULD PAGE BESIDE WORK WAITS (operator, 2026-11-30, "D+A";
    `Outcome.deferred`): asked again every WORK_POLL_S for WORK_WAIT_S at
    most, while the models that work finish (a question's rerank: a second;
    a corpus embed: hours). Still deferred at the end: returned so, and the
    caller defers the load (`model_load.LoadDeferred`) instead of sending it
    into a card that would page a running job's buffers. Never raises."""
    got = room_before_load(server, model)
    # A QUESTION'S LOAD WAITS LONGER IN EMBED MODE (`late_s`, operator 2026-12-17)
    deadline = clock() + room_timings.get("work_wait_s") + (late_s() if got is not None and got.question else 0.0)
    # A PERSON'S QUESTION IS NOT KEPT WAITING FOR THE HOST (operator, 2026-12-10, "2 … yes": "when still
    # short the step is dropped AT ONCE, never after 30 s"). Its room was made by every means it has — the
    # models it does not use given way, the rest paged — so what is still short is the host's floor, which
    # no second of waiting gives back: at 15:26Z its encoder and its reranker each waited 30 s, then were
    # dropped all the same. A step with a fallback (`step_goes_on_without`: a search withholds the leg, the
    # reranker leaves the fused order, the query stays untranslated) goes on without the model now, and the
    # model is asked again with the next request. Work beside it is another matter: it ends (a leg's query,
    # a list's rerank: a second), so the load waits for it as any load, and pages then; the answer and the
    # voice, which have no fallback, keep their wait either way
    def goes_on_without(got: Outcome | None) -> bool:
        return got is not None and got.deferred and got.question and bool(got.host) and _has_fallback.get()

    while got is not None and got.deferred and not goes_on_without(got) and clock() < deadline:
        sleep(room_timings.get("work_poll_s"))
        got = room_before_load(server, model)
    if got is not None and goes_on_without(got):
        _say_once("deferred", f"{server}\n{model}", "info",
                  f"card: {model} is not loaded for the question — {got.why}; the step goes on without it now "
                  f"and it is asked again with the next request (operator, 2026-12-10: a question's step is "
                  f"dropped at once, never after {room_timings.get('work_wait_s'):.0f} s)")
        return replace(got, dropped=True)
    if got is not None and got.deferred:
        _say_once("deferred", f"{server}\n{model}", "info",
                  f"card: the load of {model} is deferred — {got.why}; it is asked again with the next "
                  f"request " + ("(nothing pages past the host's floor: the global OOM of 2026-11-30 22:04Z)"
                                 if got.host else "(operator, 2026-11-30: nothing pages beside work)"))
        return got
    if got is not None and got.fits is False:
        _say_once("no room", f"{server}\n{model}\n{got.why.split(' — ')[-1][:40]}", "info",
                  f"card: no room could be made for {model} before its load — {got.why}; the load goes "
                  f"as before")
    return got


def room_before_load(server: str, model: str) -> Outcome | None:
    """`before_load`'s room, unsaid: None where none is made (the keeper made
    it, the size is not known, the node's mode unloads nothing)."""
    if _room_made.get():
        return None
    from app.engines import resident
    if need_of(server, model) in (None, 0):
        return None                              # nothing to tell from, before any read
    from app.store import node_state
    try:
        if not resident.preloads(node_state.peek_worker_state())[0]:
            return None                          # paused, seed-only: nothing unloaded
    except Exception:   # noqa: BLE001
        return None
    from app.engines import model_use
    # only a load WORK waits on may page: Louise's own (a preload, a check, a gate) keeps today's rule.
    # A PERSON'S QUESTION pre-empts (`make_room`'s `preempt`): ITS OWN loads — this process
    # asks (`question_asked`), not merely a claim somewhere on the node — unload a busy model
    # it does not use rather than wait or page beside it; every model its questions asked
    # for stays (a leg's busy encoder is never taken by the next leg's load)
    asked = question_asked(server, model) if model_use.counts() else None
    protect: set[tuple[str, str]] = set()
    nxt = None
    from app.ask import question_chain
    if asked is None:
        # NOT A QUESTION'S LOAD, while one is live (architecture's review of 71e8478e: the chain's end
        # reload, protect=(), could stop the voice an earlier question loaded and this one meets next,
        # which then paid a cold load): the live chains' running and next stages stay all the same
        protect = question_chain.protected()
    else:
        if question_chain.live():
            # THE QUESTION'S CHAIN (operator, 2026-12-10, item 3; app/ask/question_chain.py): of its models
            # only the running stage's and the next one's stay, and one it uses again later; a finished
            # stage's gives way, parked where admitted, else paged, in Belady's order over `next_use`.
            # A model asked outside any chain stays as before
            protect = question_chain.protected() | (set(asked) - question_chain.models())
            nxt = question_chain.next_use
        else:
            protect = set(question_models()) | asked
    got = make_room_for(server, model, horizon=horizon_for(server, model), page=bool(model_use.counts()),
                        preempt=asked is not None, question=asked is not None,
                        protect=protect, next_use=nxt)
    return replace(got, question=True) if asked is not None else got


#: (server, model) the questions of THIS process asked for while one runs
#: (`question_asked`): forgotten when none runs here
_asked: set[tuple[str, str]] = set()
_asked_lock = threading.Lock()


def question_asked(server: str, model: str | None) -> frozenset[tuple[str, str]] | None:
    """None where no person's question or search runs in THIS process
    (`dispatch.asking_here`): another process's load — a describe pass's
    reload, a gate, the worker — takes no question's priority, even while a
    person asks (review of 08c05bc2: keyed on the node's claim, the describe
    pass's own reload would have pre-empted the question's busy reranker).
    Otherwise `(server, model)` is noted, and every model this process's
    questions asked for since one began is returned: a question's own,
    busy or not, which its loads never take (`model_load.ensure_loaded` notes
    each). Never raises."""
    try:
        from app.rage import dispatch
        here = dispatch.asking_here()
    except Exception:   # noqa: BLE001 — unread: no question here, today's rule
        here = False
    with _asked_lock:
        if not here:
            _asked.clear()
            return None
        if model:
            _asked.add((server, model))
        return frozenset(_asked)
