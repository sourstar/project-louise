"""THE MODEL PASS: the node's derived work that asks a chat-class model,
one unit at a time, between a person's questions (docs/notes/step-read-stage.md
§9; Architecture, 2026-11-30: "Three producers, one stage").

A PRODUCER is one flow of work on a model — met-described's read
(app/hold/read_stage.py) today; gutenberg-data's methods when their owner
moves them in. It owns its cursor, its units and where each is committed; the
pass owns the rest, the same for every producer:

- THE RESOURCE IS THE CARD'S GROUP (§9): two LocalAI names over one set of
  weights (the describer and the chat 35B) are serialised by the group their
  model files share (`concurrency_groups`), so the scheduler's resource is
  `group:<name>`; a model in no group has one of its own,
  `model:<server>/<name>`. Each producer is a FLOW on it (app/engines/sched.py, DRR):
  equal quanta, each flow's floor its own measured unit cost.
- ONE UNIT AT A TIME, ITS MARK ATOMIC (R3): the producer's `commit` writes,
  fsyncs and renames; the rename is the mark.
- TWO CHECKS A UNIT (R4): the producer's `check` (its served file and its load
  in force) runs before the turn's first model unit and after each; the check
  after unit N is the check before N+1. Two checks that differ DEFER the unit:
  nothing of it is written.
- THE NEXT UNIT PREPARED WHILE ONE IS ASKED (R5): one prepare thread.
- A QUESTION GOES FIRST (R1): no turn starts while a person's question or its
  linger holds the node's claim, or a person's search ran within its linger
  (app/rage/dispatch.py `question_held`, read across processes: questions run
  in the web process; an API search holds no claim between its model calls,
  and the 35B loaded there took its reranker's room, 2026-12-15), and the
  unit in flight is CANCELLED when one arrives (`ask`'s `cancelled`).
- DID WORK IS NOT PROGRESS (rule 6, §5): a turn with nothing left releases
  idle, and a unit done without the model (a carried reading, a fault) is
  charged its time but teaches the scheduler's floor nothing.
- SIGTERM between units (invariant 2): a unit in flight finishes.

ONE THREAD FOR THE PASS (the worker's `model-pass`): the resources are served
in turn. Today there is one, the 35B's group. A node with producers on two
groups would serve them one after the other; one thread per resource is the
change then, and nothing here needs another shape for it.

THE MODEL FILE IS READ AS LOCALAI SERVES IT (`GET /api/models/edit/<name>`,
as `describer.served_digest` hashes it), for two fields: `concurrency_groups`
and `parameters.model` (the weights file). A model file is YAML; the staged
ones are its JSON subset. STANDARD, WRITTEN DOWN: a YAML parser (PyYAML) would
read any file; it is a new dependency (CLAUDE.md: asked first), and the two
keys LocalAI writes at the top level and under `parameters` are read here by
`model_file_fields`, JSON first. Adopting PyYAML pays the day a model file
nests them otherwise.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Hashable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Protocol

#: a turn's units done WITHOUT the model (a carried reading, a fault, a figure
#: not held yet), at most: a turn over 10,000 carried figures still ends (§4)
CHEAP_PER_TURN = 2000
#: how long a model file read is kept (its groups, its weights)
MODEL_FILE_TTL_S = 300.0
#: a deferred producer's next turn: not before this, doubled at each deferral
#: in a row up to DEFER_BACKOFF_MAX_S — a load that differs from the gate's
#: is not woken every scheduler re-probe (60 s)
DEFER_BACKOFF_S = 60.0
DEFER_BACKOFF_MAX_S = 900.0
#: the pass's sleep when no turn ran
IDLE_SLEEP_S = 5.0


class Deferred(Exception):
    """The turn defers (the model, its file or its load moved or is away):
    nothing of the unit in flight is written, and nothing errors (rule 8)."""


class Cancelled(Exception):
    """A person's question took the model while a unit was asked (R1)."""


class Producer(Protocol):
    """One flow of the pass. Every method is called from the pass's thread,
    except `next` and `prepare`, which run on its prepare thread — one call at
    a time, never beside each other."""
    name: str            # the flow: a collection's name
    server: str          # the model server's base URL
    model: str           # the name it asks there

    def blocked(self) -> str | None:
        """Why it cannot run now (the node's mode, its gate, a pause), or None."""

    def check(self, first: bool) -> Hashable:
        """R4: its served file and its load in force, as a token two checks
        compare. Raises Deferred. `first`: the turn's first check, which may
        wake the model."""

    def next(self) -> Any | None:
        """Its next unit from its cursor, or None: nothing to do now
        (`idle_reason` says why)."""

    def prepare(self, unit: Any) -> Any:
        """The CPU part of `unit`: whatever `needs_model` and `ask` take."""

    def needs_model(self, unit: Any, prepared: Any) -> bool: ...

    def settle(self, unit: Any, prepared: Any) -> None:
        """A unit done without the model: carried, a fault recorded, waiting."""

    def ask(self, unit: Any, prepared: Any, cancelled: Callable[[], bool]) -> Any:
        """The one model call, cancellable. Raises Cancelled or Deferred."""

    def commit(self, unit: Any, prepared: Any, answer: Any) -> None:
        """Write tmp, fsync, rename: the rename is the mark (R3)."""

    def put_back(self, units: list[Any]) -> None:
        """Units `next` gave that were not done: given again first, in order."""

    def end_turn(self, result: TurnResult) -> None:
        """Its cursor and progress, written once a turn."""

    def idle_reason(self) -> str | None: ...


@dataclass
class TurnResult:
    asked: int = 0           # units the model answered, committed
    cheap: int = 0           # units done without the model
    model_s: float = 0.0     # seconds the model units took
    idle: str | None = None  # nothing left to do now: why
    deferred: str | None = None
    cancelled: bool = False  # a question cancelled the unit in flight
    stood_aside: bool = False  # a question came between two units
    stopped: bool = False    # the worker is stopping


def run_turn(p: Producer, *, may_continue: Callable[[], bool], spent: Callable[[float, int], None],
             stop: Callable[[], bool], question: Callable[[], bool],
             cheap_quota: int = CHEAP_PER_TURN, clock: Callable[[], float] = time.monotonic) -> TurnResult:
    """One turn of one producer: units until its budget is spent, nothing is
    left, a check defers, a question comes or the worker stops.

    SEVERAL UNITS AT ONCE where the producer says so (`slots`, 2026-12-14:
    "Make the describer read several figures at once"): up to `slots` asks in
    flight on the model's slots, each COMMITTED IN THE ORDER `next` gave them
    (a cursor never passes a unit not written), each with its own check after
    it (R4). A unit done without the model waits for those in flight first,
    for the same reason. The budget is asked after each commit; the asks
    already in flight then land (they were asked). One slot is the unit at a
    time it always was."""
    res = TurnResult()
    taken: list[Any] = []            # given by `next`, not done yet, in order
    slots = max(1, int(getattr(p, "slots", 1) or 1))

    lost: list[Any] = []             # a unit whose `prepare` raised: given back

    def fetch() -> tuple[Any, Any] | None:
        u = p.next()
        if u is None:
            return None
        try:
            return u, p.prepare(u)
        except BaseException:
            lost.append(u)
            raise
    token: Hashable | None = None
    pool: ThreadPoolExecutor | None = None
    asker: ThreadPoolExecutor | None = None
    fut: Future | None = None
    flying: list[tuple[Any, Any, Future, float]] = []     # asked, in `next`'s order

    def land() -> bool:
        """Commit the oldest unit in flight; False once the budget is spent."""
        nonlocal token
        unit, prepared, f, t0 = flying.pop(0)
        answer = f.result()
        after = p.check(False)
        if after != token:
            raise Deferred("the model's file or load moved while a unit was asked: "
                           "nothing of it is written")
        p.commit(unit, prepared, answer)
        taken.remove(unit)
        token = after
        dt = clock() - t0
        res.model_s += dt
        res.asked += 1
        spent(dt, 1)
        return may_continue()
    try:
        # inside the try: whatever fails, `end_turn` runs (it lets go of what
        # `blocked` took, the read lock among them)
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"prepare-{p.name}"[:40])
        if slots > 1:
            asker = ThreadPoolExecutor(max_workers=slots, thread_name_prefix=f"ask-{p.name}"[:40])
        fut = pool.submit(fetch)
        spent_up = False
        while True:
            assert fut is not None
            got, fut = fut.result(), None
            if got is None:
                res.idle = p.idle_reason() or "nothing to do now"
                break
            unit, prepared = got
            taken.append(unit)
            if stop():
                res.stopped = True
                break
            if question():
                res.stood_aside = True
                break
            fut = pool.submit(fetch)                      # N+1 prepared while N is asked (R5)
            t0 = clock()
            if not p.needs_model(unit, prepared):
                while flying:                             # the cursor never passes a unit in flight
                    spent_up = not land() or spent_up
                p.settle(unit, prepared)
                taken.remove(unit)
                res.cheap += 1
                spent(clock() - t0, 0)                    # its time, never a floor sample
                if spent_up or res.cheap >= cheap_quota or not may_continue():
                    break
                continue
            if token is None:
                token = p.check(True)
            if asker is None:
                flying.append((unit, prepared, _done_future(p.ask(unit, prepared, question)), t0))
            else:
                flying.append((unit, prepared, asker.submit(p.ask, unit, prepared, question), t0))
            if len(flying) >= slots:
                if not land():
                    break
    except Deferred as e:
        res.deferred = str(e) or "deferred"
    except Cancelled:
        res.cancelled = True
    finally:
        try:
            # the asks in flight land, in order: a stop lets them finish
            # (invariant 2); a question cancels them; a deferral writes none
            while flying and not (res.deferred or res.cancelled):
                try:
                    land()
                except Deferred as e:
                    res.deferred = str(e) or "deferred"
                except Cancelled:
                    res.cancelled = True
            for _u, _p, f, _t in flying:
                try:
                    f.result()
                except BaseException:                    # noqa: BLE001 — its unit is given back
                    pass
            flying.clear()
        finally:
            if asker is not None:
                asker.shutdown(wait=True)
            if fut is not None:
                # the unit prepared ahead: given back with whatever was not done.
                # Waited for: `prepare` is local CPU over one bounded unit, and the
                # producer's walk is never left to two threads at once
                try:
                    ahead = fut.result()
                except Exception:                        # noqa: BLE001 — its unit is walked again
                    ahead = None
                if ahead is not None:
                    taken.append(ahead[0])
            if pool is not None:
                pool.shutdown(wait=True)
            taken.extend(lost)
            if taken:
                p.put_back(taken)
            p.end_turn(res)
    return res


def _done_future(value: Any) -> Future:
    f: Future = Future()
    f.set_result(value)
    return f


# --------------------------------------------------------------------------
# the model file, as LocalAI serves it

@dataclass(frozen=True)
class ModelFile:
    weights: str | None          # `parameters.model`
    groups: tuple[str, ...]      # `concurrency_groups`


_LIST = re.compile(r"^\[(.*)\]$")


def _scalar(v: str) -> str:
    v = v.split(" #", 1)[0].strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        return v[1:-1]
    return v


def model_file_fields(text: str) -> ModelFile:
    """`parameters.model` and `concurrency_groups` of a LocalAI model file:
    JSON (the staged files' form, after their comment header) or YAML's
    block form with those two keys where LocalAI writes them."""
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    if body.lstrip().startswith("{"):
        try:
            obj = json.loads(body)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            params = obj.get("parameters") if isinstance(obj.get("parameters"), dict) else {}
            groups = obj.get("concurrency_groups") or ()
            return ModelFile(weights=params.get("model") if isinstance(params.get("model"), str) else None,
                             groups=tuple(str(g) for g in groups) if isinstance(groups, list) else ())
    weights: str | None = None
    groups: list[str] = []
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if not line.strip() or line[0].isspace():
            continue
        key, _, rest = line.partition(":")
        rest = rest.strip()
        if key == "concurrency_groups":
            m = _LIST.match(rest)
            if m:
                groups = [_scalar(g) for g in m.group(1).split(",") if _scalar(g)]
            else:
                for nxt in lines[i + 1:]:
                    s = nxt.strip()
                    if not nxt[:1].isspace() and s:
                        break
                    if s.startswith("- "):
                        groups.append(_scalar(s[2:]))
        elif key == "parameters":
            for nxt in lines[i + 1:]:
                if nxt.strip() and not nxt[:1].isspace():
                    break
                k, _, v = nxt.strip().partition(":")
                if k == "model" and v.strip():
                    weights = _scalar(v)
    return ModelFile(weights=weights, groups=tuple(groups))


_files: dict[tuple[str, str], tuple[float, ModelFile]] = {}
_files_lock = threading.Lock()


def model_file(server: str, model: str, *, get: Callable[..., Any] | None = None,
               clock: Callable[[], float] = time.monotonic) -> ModelFile:
    """`model`'s file as `server` serves it now (LocalAI's
    `/api/models/edit/<name>`), kept MODEL_FILE_TTL_S. Raises where it cannot
    be read: the caller defers."""
    key = (server.rstrip("/"), model)
    now = clock()
    with _files_lock:
        hit = _files.get(key)
        if hit is not None and now - hit[0] < MODEL_FILE_TTL_S:
            return hit[1]
    if get is None:
        from app.engines import httpc
        get = httpc.get
    from .describer import served_yaml
    r = get(f"{key[0]}/api/models/edit/{model}", timeout=30.0)
    if r.status_code != 200:
        raise Deferred(f"the model server answered HTTP {r.status_code} for {model}'s file")
    got = model_file_fields(served_yaml(r.json()).decode("utf-8", "replace"))
    with _files_lock:
        _files[key] = (now, got)
    return got


def forget_model_files() -> None:
    with _files_lock:
        _files.clear()


def resource_of(server: str, model: str, *, get: Callable[..., Any] | None = None) -> str:
    """The scheduler's resource for a producer asking `model` (§9): the card's
    group its file names, else the model itself."""
    f = model_file(server, model, get=get)
    if f.groups:
        return f"group:{min(f.groups)}"
    return f"model:{server.rstrip('/')}/{model}"


# --------------------------------------------------------------------------
# the pass

class Pass:
    """The producers' turns, resource by resource (DRR, app/engines/sched.py)."""

    def __init__(self, *, question: Callable[[], bool], stop: Callable[[], bool],
                 say: Callable[[str, str | None], None], sched: Any = None,
                 resolve: Callable[[Producer], str] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 door: Callable[[str], Any] | None = None,
                 runs: Callable[[str], bool] | None = None) -> None:
        #: `door(name)`: a context yielding whether the node runs collection
        #: `name` now, its turn registered for the time of it; `runs(name)`:
        #: the same question, asked between the units of a turn. None: a pass
        #: with no node around it (a test, a command) runs every producer
        self.door, self.runs = door, runs
        if sched is None:
            from app.engines import sched as sched_mod
            sched = sched_mod.scheduler()
        self.sched = sched
        self.question = question
        self.stop = stop
        self.say = say
        self.resolve = resolve or (lambda p: resource_of(p.server, p.model))
        self.clock = clock
        self._lock = threading.Lock()
        self._producers: dict[str, Producer] = {}
        self._resources: dict[str, set[str]] = {}
        self._not_before: dict[str, float] = {}
        self._backoff: dict[str, float] = {}
        #: the last turn of each flow, for the worker's log and the report
        self.last: dict[str, TurnResult] = {}

    def _stop_of(self, name: str) -> Callable[[], bool]:
        """A turn's stop: the worker's, or its collection let go (`runs`) — the
        asks in flight are cancelled and their units put back (`run_turn`)."""
        if self.runs is None:
            return self.stop
        return lambda: bool(self.stop()) or not self.runs(name)

    def offer(self, producers: Iterable[Producer]) -> None:
        """The producers the node holds now (the worker's round; no I/O)."""
        with self._lock:
            self._producers = {p.name: p for p in producers}

    def producers(self) -> dict[str, Producer]:
        with self._lock:
            return dict(self._producers)

    def _declare(self, producers: dict[str, Producer]) -> dict[str, list[str]]:
        by: dict[str, list[str]] = {}
        for name, p in producers.items():
            try:
                res = self.resolve(p)
            except Exception as e:                       # noqa: BLE001 — the server away: said, skipped
                self.say(name, f"waits: {p.model}'s file could not be read from its model server "
                               f"({type(e).__name__}: {e})")
                continue
            by.setdefault(res, []).append(name)
            self.sched.declare(res, name)
        for res in set(self._resources) | set(by):
            names = by.get(res, [])
            self.sched.sync(res, names)
        self._resources = {r: set(n) for r, n in by.items()}
        return by

    def round(self) -> bool:
        """One turn on each resource with a flow that may run. True when a
        unit was done (a reading, or a cheap one)."""
        producers = self.producers()
        by = self._declare(producers)
        did = False
        for res in sorted(by):
            if self.stop():
                break
            if self.question():
                for n in by[res]:
                    self.say(n, "stands aside: a person's question or search, or its five minutes "
                                "after, holds the node")
                continue
            turn = self.sched.acquire(res)
            if turn is None:
                continue
            p = producers.get(turn.collection)
            if p is None:
                turn.release(idle=True)
                continue
            if self.clock() < self._not_before.get(p.name, 0.0):
                turn.release(idle=True)
                continue
            # A UNIT INTO A COLLECTION THE NODE RUNS (app/store/at_work.py `unit`, the
            # worker's `door`): registered, THEN asked. The round offered this
            # producer while the node ran its collection; a pause or a command's
            # lock since left the pass only at the next offer, and the
            # retirement waited for nothing of this thread — a reading landed
            # after the lock went (2026-12-19)
            with (self.door(p.name) if self.door is not None else nullcontext(True)) as mine:
                if not mine:
                    turn.release(idle=True)
                    continue
                try:
                    why = p.blocked()
                except Exception as e:                       # noqa: BLE001 — a blocked flow, said
                    why = f"could not tell whether it may run: {type(e).__name__}: {e}"
                if why:
                    self.say(p.name, why)
                    turn.release(idle=True)
                    continue
                try:
                    r = run_turn(p, may_continue=turn.may_continue, spent=turn.spent, stop=self._stop_of(p.name),
                                 question=self.question, clock=self.clock)
                except Exception as e:                       # noqa: BLE001 — a producer's fault defers its flow
                    r = TurnResult(deferred=f"{type(e).__name__}: {e}")
                self.last[p.name] = r
                if r.deferred:
                    b = min(self._backoff.get(p.name, DEFER_BACKOFF_S / 2) * 2, DEFER_BACKOFF_MAX_S)
                    self._backoff[p.name] = b
                    self._not_before[p.name] = self.clock() + b
                    self.say(p.name, f"deferred: {r.deferred} (asked again in {b:.0f} s)")
                elif r.asked:
                    self._backoff.pop(p.name, None)
                    self.say(p.name, None)
                elif r.idle:
                    self.say(p.name, r.idle)
                turn.release(idle=bool(r.idle or r.deferred))
                did = did or bool(r.asked or r.cheap)
        return did

    def run(self, *, sleep: Callable[[float], Any] | None = None) -> None:
        """Rounds until the worker stops."""
        wait = sleep or (lambda s: time.sleep(s))
        while not self.stop():
            try:
                did = self.round()
            except Exception as e:                       # noqa: BLE001 — the pass outlives a round
                self.say("", f"the model pass's round failed: {type(e).__name__}: {e}")
                did = False
            if not did:
                wait(IDLE_SLEEP_S)
