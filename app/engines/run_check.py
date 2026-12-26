"""The node's side of "validate once; then every answer says which run gave
it" — docs/03-checking.md §3.3; migration-plan step 13e.

`app/hold/runs.py` knows what a validated run is and refuses a write that
does not name one. It embeds nothing: `app/hold/` stays free of the corpus
machinery. THIS module is where the node's embedding client meets it, for
the command line and the worker alike, so there is one way a run gets
validated and one way a write is guarded.

    canary_failed(...)  the engine discarded a context that did not reproduce
                        its canary: its run is SUSPECT. No write relies on its
                        kept statement, and the stage's next look sets that
                        statement aside and gates the run from scratch.
    check_write(...)    the worker, before a write: a DICTIONARY LOOKUP. It
                        never runs the gate — several document threads reach
                        it at once, and the gate is triggered once per
                        (space, run), not once per answer. It raises, the
                        document is deferred untouched, and what it found is
                        forgotten so that `embed_allowed` looks again.
    embed_allowed(...)  the worker, before the stage: which run answers now?
                        One it has not tested is gated AT ONCE, here, by the
                        one thread that owns the stage. A run that fails, or
                        an endpoint that states none, PAUSES the collection's
                        embedding with its reason — never an error on a
                        document, which would take it out of every selection.
    guard(...)          the command line, before a write: the same check, and
                        the gate inline, since there is one thread.
    validate(...)       the gate against the run that answers now, and the
                        statement kept — pass or fail.

VERSION-3 COLLECTIONS ONLY (`runs.applies`). Every collection the node held
when this landed is version 2 or legacy: for them all of this returns at
once and the behavioural backend gate stays what it was. For a version-3
collection it REPLACES that gate — "what keeps later work honest is not a
test repeated during the work" (03 §3.3) — and no setting turns it off.

EVERY WAIT IS THE EMBEDDING CLIENT'S, which bounds each request. The gate is
some 550 of them, sent a slice at a time with `stop` asked between slices, so
a node that is stopping does not start the next (CLAUDE.md: a worker that
cannot finish cannot honour SIGTERM).
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

import httpx

from . import collections as collections_mod
from ..store import config
from . import embeddings
from ..hold import calibration as cal, shard as shard_mod, embedder as emb, runs as runs_mod
from ..hold.codex import Codex
from . import room_timings

log = logging.getLogger(__name__)

#: a text short enough to cost nothing, sent to learn which run answers
PROBE = "louise"
#: the same, in a PAIR space's form: the run that answers is asked in the
#: form the pipeline writes (09 §9.12, amended 2026-10-08)
PAIR_PROBE = ("louise", "louise")
#: texts a request-group of the gate; `stop` is asked between two of them
SLICE = 32
PASS_TTL_S = 1800     # ask a validated endpoint which run answers this often
FAIL_TTL_S = 300      # and one that is paused, this often


def probe_for(codex, role: str = "document"):
    """What asks which run answers: a pair on a pair space's document side,
    the text everywhere else — a query is one text in every space."""
    if role == "document" and cal.form(codex) == "pair":
        return PAIR_PROBE
    return PROBE


# ---- the embedding client, remembering who answered ---------------------------

def _stopping(stop: Callable[[], bool] | None, name: str) -> None:
    if stop is not None and stop():
        raise emb.GateDeferred(f"{name}: the node is stopping; the gate is not finished "
                               f"and nothing is kept")


def answers(recipe, *, query: bool = False, how: str = "normalised",
            stop: Callable[[], bool] | None = None, name: str = "",
            collection: Any = None, asked: bool = True,
            timeout: float = 300,
            on_room: Callable[[], None] | None = None,
            asked_by: str = "") -> runs_mod.Answers:
    """The node's embedding client as an `Answers`.

    `how`: "normalised" — what a write stores; "one" — each text alone, as
    the endpoint returned it (the fingerprint); "contribute" — the same raw
    vectors, sent the way THIS peer contributes: its batch (the collection's
    `[encoder] batch`, else EMBED_BATCH), its
    EMBED_CONCURRENCY, and as many requests at once as its worker keeps
    documents in flight (`recipe.concurrency`). That last one is the setting
    the batching fault of 2026-07 lived in, so it is reproduced, not assumed.

    `collection`, for "normalised" on the document side only: the texts are
    that collection's CHUNKS (a check re-embedding what it holds), fed in
    their layer's form through `embeddings.embed_chunks` — a pair space's
    calibration pairs among them, as a check embeds them. Without it they
    are the calibration set, a probe or the gate's, each already in the
    space's form — a text, or a pair (`embeddings.embed_calibration`; 09
    §9.12, amended 2026-10-08).

    `asked` (the query side): the texts are already as the query side
    receives them — the gate and the re-check prefix the space's instruction
    themselves, as calibration did — so the client does not prefix it again
    (2026-10-21: it did, and every query run was gated on the instruction
    twice). A caller handing raw queries passes `asked=False`.

    `timeout` bounds each request (a card's 300 s by default); the CPU
    reference passes its own, scaled to the space's window
    (`cpu_reference.request_timeout`)."""
    def normalised(texts: list[str], seen: set) -> list[list[float]]:
        bound = _request_timeout(timeout)       # read here: the lanes' threads have no look

        def one_slice(i: int) -> list[list[float]]:
            _stopping(stop, name)
            part = texts[i:i + SLICE]
            if collection is not None and not query:
                return embeddings.embed_chunks(collection, part, recipe=recipe, runs=seen,
                                               timeout=bound)
            return embeddings.embed_calibration(recipe, part, query=query, runs=seen,
                                                asked=asked, timeout=bound)

        starts = range(0, len(texts), SLICE)
        # THE SLICES GO ON THIS PEER'S LANES (operator, 2026-12-19: "a benchmark at
        # 50% GPU usage makes no sense"). One after another, the card waited on
        # the client between two requests (the tag, the HTTP round trip, VeGa's
        # receipt), and the whole set's tokens/s — the benchmark a job batch and
        # the rendezvous are sized on — was the card part idle: Perugia's gate said
        # 6,508 while its worker, two documents in flight, embedded ~11,000 at
        # GFX 100 % most of the time. As many slices in flight as the worker keeps
        # documents (`recipe.concurrency`), in order; the contribute pass already
        # proves those answers are the one-at-a-time bytes.
        lanes = max(1, min(int(getattr(recipe, "concurrency", 1) or 1), len(starts)))
        if lanes == 1:
            return [v for i in starts for v in one_slice(i)]
        with ThreadPoolExecutor(max_workers=lanes) as ex:
            return [v for part in ex.map(one_slice, starts) for v in part]

    def one(texts: list[str], seen: set) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            _stopping(stop, name)
            out += embeddings.embed_calibration(recipe, [text], query=query, runs=seen,
                                                one_at_a_time=True, asked=asked,
                                                timeout=_request_timeout(timeout))
        return out

    def contribute(texts: list[str], seen: set) -> list[list[float]]:
        _stopping(stop, name)
        bound = _request_timeout(timeout)       # read here: the lanes' threads have no look
        lanes = max(1, min(int(getattr(recipe, "concurrency", 1) or 1), len(texts)))
        if lanes == 1:
            return embeddings.embed_calibration(recipe, texts, query=query,
                                                raw=True, runs=seen, asked=asked,
                                                timeout=bound)
        # as the worker does it: `lanes` documents in flight, each its own call
        groups = [list(range(k, len(texts), lanes)) for k in range(lanes)]
        with ThreadPoolExecutor(max_workers=lanes) as ex:
            parts = list(ex.map(
                lambda idx: embeddings.embed_calibration(recipe, [texts[i] for i in idx],
                                                         query=query, raw=True, runs=seen,
                                                         asked=asked, timeout=bound),
                groups))
        out: list[Any] = [None] * len(texts)
        for idx, vectors in zip(groups, parts):
            for i, v in zip(idx, vectors):
                out[i] = v
        return out

    fn = {"normalised": normalised, "one": one, "contribute": contribute}[how]

    def room_once(texts: list[str], seen: set) -> list[list[float]]:
        # THE CARD REFUSED A CHECK MEMORY (2026-12-16, live: the Met's
        # re-creation carry deferred on 503 `no_room_on_device` every 10 min
        # from 12:28Z, an idle 35B chat model holding 23.3 GiB of the B70 —
        # the sample's path made no room; only the re-check did, #228). The
        # operator's rule for a refusal (2026-11-29, "B": "Louise unloads its
        # own least recently used idle model, then asks once more"), for every
        # check's answers — the gate, a re-check, a carry's sample: room made
        # by `_room_for_refused`, the call asked ONCE more from its start. No
        # room made: the refusal stands, a deferral as before.
        try:
            return fn(texts, seen)
        except embeddings.EndpointNoRoom:
            if not _room_for_refused(recipe, query=query,
                                     asked_by=asked_by or (f"{name}'s check" if name else "a check")):
                raise
            if on_room is not None:
                on_room()
            seen.clear()
            return fn(texts, seen)

    return runs_mod.Answers(room_once)


def creates_per_request(recipe, stated=None, *, query: bool = False, name: str = "") -> bool:
    """Whether the run that answers creates its context per request
    (`context_on_demand`). THE RUN'S OWN STATEMENT decides where it lists its
    load options (VeGa's: the engine as LocalAI launched it); otherwise a
    `/system` read made now — never a cached one, and never "no" for a runner
    that could not say (the review of 2026-11-12: a slow `/system` skipped the
    pass and the statement looked the same). A runner with no `/system` lists
    no options and creates no context per request."""
    from . import model_load
    side = embeddings._side(recipe, query)
    engine = getattr(stated, "engine", None)
    options = engine.get("options") if isinstance(engine, dict) else None
    if isinstance(options, dict):
        return model_load.options_on_demand(options)
    server = model_load.server_of(side.url)
    ids = model_load.loaded_models(server, max_age_s=0.0)
    if ids is None:
        if model_load.no_system_route(server):
            return False
        raise emb.GateDeferred(f"{name}: whether {side.model} creates its context per request "
                               f"cannot be told now: {server}/system did not answer")
    if side.model not in ids:
        raise emb.GateDeferred(f"{name}: {side.model} answered but {server}/system does not list it "
                               f"loaded, so its load options cannot be read; asked again later")
    listed = model_load.listed_on_demand(side.url, side.model)
    if listed is None:
        # the node's LocalAI (upstream, without our P1) lists no options: a row
        # without them is no "no" (München, 2026-11-12). An `api = "vega"` run
        # never comes here — its statement lists them
        raise emb.GateDeferred(
            f"{name}: whether {side.model} creates its context per request cannot be told: "
            f"its run states no load options and {server}/system lists none (a LocalAI "
            f"without load_options); an encoder behind VeGa states them "
            f"(docs/notes/vega.md)")
    return listed


#: how long the fresh-context pass waits, at most, for a keep its own earlier
#: passes left on the model to run out before its first round: RAGE's ceiling
#: is 2 s (app/rage/keep.py `CEILING_MS`)
SETTLE_TRIES, SETTLE_WAIT_S = 6, 0.5


def creations_of(recipe, stated, probe: Callable[[], Any], *,
                 get=httpx.get, sleep: Callable[[float], None] = time.sleep):
    """THE ENGINE'S COUNT OF ITS CREATIONS, as the gate's fresh-context pass
    reads it (`embedder.fresh_contexts` `counted`): a function giving
    `(calls, creations)` of the run that answers, since its load — every
    Embedding call it answered, and those its backend said it created the
    context for. The backend's own word per call (P11's trailer), counted by
    the VeGa wrapper and read at `<VEGA_URL>/vega/keeps` (app/vega/service.py).

    None — and the gate then REFUSES the run — where there is no such count:
    an encoder that is not `api = "vega"`, no VEGA_URL, no stated run.

    A READING IS CURRENT only as of the last answer the wrapper told its
    count before: a call with a keep of 0, or one its context was created
    for — every request of the pass. So before the FIRST reading `probe` (one
    request, its keep fixed at 0) is sent until a reading shows a context
    created for it alone, at most `SETTLE_TRIES` times `SETTLE_WAIT_S` apart:
    the count is then current, and the keep the gate's own earlier passes
    left on the model has run out. A model something else keeps busy never
    settles; its first round says so (deferred).

    A reading that cannot be made now is None (the pass is deferred). One
    that never can — a VeGa that keeps no such count, a backend that does not
    say what it created — is a `GateError`: the run is refused, not retried."""
    run_id = getattr(stated, "run_id", None)
    if getattr(recipe, "api", None) != embeddings.VEGA or not config.VEGA_URL or not run_id:
        return None
    state = {"settled": False}

    def read() -> tuple[int, int] | None:
        try:
            r = get(f"{config.VEGA_URL}/vega/keeps", timeout=10)
        except httpx.HTTPError:
            return None
        if r.status_code == 404:
            raise emb.GateError(
                f"{config.VEGA_URL} keeps no count of an engine's context creations (a VeGa "
                f"before `GET /vega/keeps`): a run that creates its context per request is "
                f"not admitted on creations nobody counted")
        try:
            r.raise_for_status()
            rows = r.json().get("runs")
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        row = next((x for x in rows or () if isinstance(x, dict) and x.get("run_id") == run_id), None)
        if row is None:
            return None
        try:
            calls, told, created = int(row["calls"]), int(row["told"]), int(row["created"])
        except (KeyError, TypeError, ValueError):
            return None
        if calls and told != calls:
            raise emb.GateError(
                f"run {run_id[:19]}…: its backend said what it did with its context for {told} "
                f"of {calls} call(s) — an engine before P11's count (the trailer "
                f"`llama-context-created-us`): its creations cannot be counted, and the run "
                f"is not admitted on them (docs/notes/idle-context-brief.md §10)")
        return calls, created

    def counted() -> tuple[int, int] | None:
        if not state["settled"]:
            state["settled"] = True
            before = None
            for attempt in range(SETTLE_TRIES):
                probe()
                now = read()
                if (before is not None and now is not None
                        and (now[0] - before[0], now[1] - before[1]) == (1, 1)):
                    break
                before = now
                if attempt < SETTLE_TRIES - 1:
                    sleep(SETTLE_WAIT_S)
        return read()
    return counted


def fresh_contexts(recipe, *, query: bool = False, stated=None, probe_item=PROBE,
                   **kw) -> runs_mod.Answers | None:
    """For a run that creates its context per request (`creates_per_request`):
    `answers(how="one")` with every request's keep fixed at 0, so each text is
    embedded on a context created for it (app/rage/keep.py `fixed`; the brief
    §1.4) — the gate's fresh-context pass. Its `creations` is the engine's
    count, which the pass holds every round to (`creations_of`); None where
    there is no count to read, and the gate then refuses such a run. None for
    any other run: the gate asks nothing."""
    from ..rage import keep as rage_keep
    if not creates_per_request(recipe, stated, query=query, name=kw.get("name", "")):
        return None
    one = answers(recipe, query=query, how="one", **kw)

    def fresh(texts: list[str], seen: set) -> list[list[float]]:
        with rage_keep.fixed(0):
            return one._fn(texts, seen)
    out = runs_mod.Answers(fresh)
    out.creations = creations_of(recipe, stated, lambda: fresh([probe_item], set()))
    out.retry = round_again(kw.get("stop"), kw.get("name", ""))
    return out


def _host_floor_gib() -> int | None:
    """The node's host floor (`[models] page_floor_gib`), or None where the
    platform file cannot be read. At 0 nothing parks on this node: the keeper
    sets no floor, LocalAI answers every park `parking_off`, and a model
    gives its room back by being stopped."""
    from ..store import platform_config
    try:
        # `seen`: re-read only when the file changed — this is asked on the
        # embed stage's hot path, once a check (`parks_now`)
        return int(platform_config.seen().models.page_floor_gib)
    except Exception:   # noqa: BLE001
        return None


def parks_now(recipe, query: bool = False) -> bool:
    """Does the side's model PARK on this node now, as far as the node and
    its runner say: the node keeps a host floor, and the runner's `/system`
    row says the model's file allows it (`model_load.parks`)? What
    `runs.check` holds a run's park cycles to — together with the run's own
    statement, which says whether its ENGINE can (`embedder.can_park`).

    From the last answer, without a request — but for a model a warm has just
    loaded, whose row this process has not read yet (`model_load.row_read`):
    the cached answer then lists it and says nothing of it, a check passed on
    that silence, and the next one refused the same run (the review of
    2026-11-26). There the runner is asked once, now (`refresh_row`: not
    again while it stays silent). False where it cannot say: a model that is
    not loaded parks nothing, and is read again when it is."""
    from . import model_load
    url, model = _who(recipe, query)
    try:
        if not url or not model:
            return False
        server = model_load.server_of(url)
        model_load.refresh_row(server, model)
        # the file's word first (a set lookup): on a node where nothing parks
        # — every node until a model's file says so — a check costs no more
        return model in model_load.parks(server) and _host_floor_gib() != 0
    except Exception:   # noqa: BLE001 — unread: nothing more is asked of the run
        return False


#: LocalAI refuses a park within a second of the model's last request (HTTP
#: 409 `model_busy`, parking-step-2.md §3.1): the gate leaves the model this
#: long before each park
PARK_IDLE_S = 1.2


def park_admitted(server: str, model: str, proc: tuple | list | None) -> bool | None:
    """MAY THE NODE PARK THIS MODEL'S PROCESS `proc` — (pid, started_at), as
    the runner's listing names it — NOW? The operator, 2026-11-26: "Either a
    model is validated or it does not embed" — and a model that parks is
    validated AS ONE THAT PARKS by its counted cycles (`embedder.park_cycles`),
    which a write was held to (`runs.check`) and a park was not: the keeper
    counted bge-m3 as parkable the minute its new process answered, its gate
    not yet run (München, the same day).

      None   no collection whose run is checked uses it (a chat model, a
             reranker, an encoder of version-2 collections only), and every
             collection file was read: no gate speaks of it, and LocalAI's
             own word stands;
      True   for EVERY collection whose document or query encoder it is, the
             run last heard was heard FROM THIS PROCESS — bound to its pid AND
             its start (a pid alone is LocalAI's container's count, which
             starts again at each restart of that container) — and has its
             cycles counted against the statement this peer holds;
      False  otherwise — a process nobody bound a run to, a run not gated,
             one whose cycles were refused, a collection file that cannot be
             read, anything that cannot be read. The evictor then STOPS it
             for its room, as before parking existed: a stop is always right,
             a park only for an admitted run.

    Asked afresh each time (~0.3 ms a collection)."""
    from . import model_load
    key = (model_load.server_of(server), model)
    want = list(proc) if proc is not None else None
    answer: bool | None = None
    try:
        served, unreadable = collections_mod.load_all(skip_unreadable=True)
        if unreadable:
            return False            # a file not read may name it, under stricter cycles: a stop, never a park
        for c in served:
            if not applies(c):
                continue
            recipe = collections_mod.recipe_for(c)
            roles = ["document"] + (["query"] if c.codex.space.query.encoder is not None else [])
            for role in roles:
                endpoint, named = _who(recipe, role == "query")
                if (model_load.server_of(endpoint), named) != key:
                    continue
                heard_key = ((endpoint, named), role)
                run_id = _last_heard(heard_key)
                said = _shared().get(_heard_key(heard_key)) or {}
                if want is None or said.get("run") != run_id or said.get("proc") != want:
                    return False
                held = (runs_mod.statements_for_space(_root(), c.name, c.codex, role, signer=signer())
                        .get(run_id) if run_id else None)
                if held is None or not runs_mod.passing(held, c.codex) or not runs_mod.parks_counted(
                        _root(), c.name, c.codex, role, run_id, held, signer=signer()):
                    return False
                answer = True
    except Exception:                                   # noqa: BLE001 — unreadable: a stop, never a park
        return False
    return answer


class Parker:
    """The model's park cycles as the gate asks them (`embedder.park_cycles`):
    whether it parks, the engine's own counts, the park itself.

    WHETHER IT PARKS has three parts, each asked of the one who knows. THE
    ENGINE: the run's own statement lists the environment it was launched
    with, and only one started with the park switch can move its weights off
    the card (`embedder.can_park`) — a run without it never parks, whatever
    its file says, and nothing more is asked. THE NODE: with no host floor
    (`[models] page_floor_gib` 0) nothing parks here. THE FILE: LocalAI's
    `/system`, fresh, once the gate's texts have loaded the model (`"parks":
    true`: its file says `park: true` and the server carries the patch) —
    never this node's files, which may not be the files the runner loaded. A
    runner with no `/system` — not LocalAI — parks nothing.

    THE FLOOR (`prepare`): LocalAI parks nothing while its
    `park_host_floor_bytes` is 0, and the keeper that holds it to the node's
    floor beats in the worker — a gate from the command line may run with the
    worker stopped (RULE 1). So the gate sets the same one value itself
    (`localai_reclaimer.set_park_floor`, idempotent), from `[models]
    page_floor_gib`; a node whose floor is 0 parks nothing, and a model that
    asks to park is not admitted there on cycles that cannot be asked."""

    def __init__(self, recipe, one: runs_mod.Answers | None = None, *, query: bool = False,
                 stop: Callable[[], bool] | None = None, name: str = "", stated=None,
                 sleep: Callable[[float], None] = time.sleep):
        self.url, self.model = _who(recipe, query)
        self.stated = stated
        self.stop, self.name, self.sleep = stop, name, sleep
        self.retry = round_again(stop, name, sleep=sleep)
        self.one = one
        #: the runs that answered the pass's texts (`runs.validate` holds them
        #: to the stated one); None until a text was asked
        self.runs: set | None = None
        self._parked_at = 0.0

    def ask(self, text) -> list[float]:
        """One text alone, through the node's own client, and NOT warmed
        first: the request itself brings a parked model back
        (`model_load.returns_on_request`), so the answer held to the bytes is
        the first one computed on the weights that came back."""
        from . import model_load
        # ...and as the engine gave it: a NaN is not asked again (`unhealed`)
        with model_load.returns_on_request(), embeddings.unhealed():
            v = self.one([text])[0]
        # the runs the answers NAMED: behind VeGa a NaN is handed back before
        # its receipt is read, so that answer names none — and an empty set
        # here read as "an endpoint that stated none", an inconclusive pass,
        # where the NaN itself is the verdict (the second read of 2026-11-26)
        if self.one.runs:
            self.runs = (self.runs or set()) | set(self.one.runs)
        return v

    def stopped_by_node(self) -> bool:
        """Did Louise itself stop or park the model since the gate's last
        park (app/engines/own_unloads.py, every process's record)? The gate's own
        park is noted before `park` returns, so only a later note counts."""
        from . import model_load, own_unloads
        key = (model_load.server_of(self.url), self.model)
        return own_unloads.since(key, max(time.time() - self._parked_at, 0.0)) is not None

    def parks(self) -> bool:
        """Asked of the runner NOW. A runner with no `/system` is not LocalAI
        and parks nothing. A LocalAI that does not answer, or does not list
        the model that has just answered the gate's texts, DEFERS the gate: a
        pass skipped on silence would certify a parking run on no cycle at
        all (the review of 2026-11-26; `creates_per_request` defers on the
        same silence)."""
        from . import model_load
        if not self.url or not self.model:
            return False
        if emb.can_park(getattr(self.stated, "engine", None)) is False or _host_floor_gib() == 0:
            return False
        server = model_load.server_of(self.url)
        ids = model_load.loaded_models(server, 0.0)
        if model_load.no_system_route(server):
            return False
        if ids is None or self.model not in ids:
            raise emb.GateDeferred(
                f"{self.name}: the model server "
                + ("did not answer" if ids is None else f"does not list {self.model} as loaded")
                + " when the gate asked whether the model parks (`/system`); a run is not admitted on "
                  "park cycles nobody could ask for, and the gate is tried again")
        return self.model in model_load.parks(server)

    def counts(self) -> tuple[int, int, int] | None:
        from . import model_load
        return model_load.park_counts(self.url, self.model)

    def prepare(self) -> None:
        from . import localai_reclaimer, model_evict, model_load, resident
        from ..store import platform_config
        server = model_load.server_of(self.url)
        try:
            floor = int(platform_config.load().models.page_floor_gib * model_evict.GIB)
        except Exception as e:   # noqa: BLE001 — an unread file is not "no floor"
            raise emb.GateDeferred(
                f"{self.name}: the node's platform file could not be read ({type(e).__name__}), so the "
                f"host floor for the gate's park cycles is not known; nothing is certified, and it is "
                f"tried again") from None
        if resident._settings_held(server):
            # LocalAI's settings did not answer the keeper a moment ago: not asked again here
            raise emb.GateDeferred(
                f"{self.name}: LocalAI's settings are not being written for now (they did not answer the "
                f"keeper), so its park floor cannot be confirmed for the gate's park cycles; tried again")
        if floor <= 0:
            raise emb.GateError(
                f"{self.name}: {self.model}'s file says `park: true` and this node keeps no host floor "
                f"([models] page_floor_gib is 0): nothing parks here, so its park cycles cannot be asked, "
                f"and a run that asks to park is not admitted without them. Set the floor, or take "
                f"`park: true` out of the model's file")
        try:
            localai_reclaimer.set_park_floor(server, floor)
        except localai_reclaimer.NotTaken as e:
            raise emb.GateDeferred(
                f"{self.name}: LocalAI's park floor could not be set for the gate's park cycles "
                f"({e}); nothing is certified, and it is tried again") from None

    def idle(self) -> None:
        _stopping(self.stop, self.name)
        self.sleep(room_timings.get("park_idle_s"))

    def park(self) -> str:
        from . import model_load
        how, _moved, kind = model_load.park_asked(self.url, self.model)
        self._parked_at = time.time()
        if how == model_load.PARKED:
            return emb.PARKED
        if how == model_load.PARK_BUSY:
            return emb.PARK_BUSY
        return kind or how


#: a round of the fresh-context pass that another request touched is asked
#: again this many times, this far apart, before the pass is deferred: the
#: other collections on the model stand aside while its gate runs
#: (`gating_elsewhere`), and what they had in flight and the keep their last
#: request asked (RAGE's ceiling, 2 s) run out within a few seconds
ROUND_RETRIES, ROUND_WAIT_S = 10, 3.0


def round_again(stop: Callable[[], bool] | None = None, name: str = "", *,
                sleep: Callable[[float], None] = time.sleep) -> Callable[[int], bool]:
    """`embedder.fresh_contexts`' `retry`: wait, then ask the round again —
    up to ROUND_RETRIES times; a node that is stopping defers the gate."""
    def retry(tries: int) -> bool:
        if tries > ROUND_RETRIES:
            return False
        _stopping(stop, name)
        sleep(ROUND_WAIT_S)
        return True
    return retry


def batched(recipe) -> bool:
    """Does this peer contribute otherwise than strictly one text at a time?"""
    return (embeddings.batch_size(recipe) > 1 or config.EMBED_CONCURRENCY > 1
            or int(getattr(recipe, "concurrency", 1) or 1) > 1)


def contributing(recipe) -> dict[str, int] | None:
    """How this peer contributes, as the gate's `contribute` pass measures it
    and `runs.check` compares it (`runs.record_batching`); None for strictly
    one text at a time, which every gate measures."""
    if not batched(recipe):
        return None
    return {"embed_batch": embeddings.batch_size(recipe), "embed_concurrency": int(config.EMBED_CONCURRENCY),
            "lanes": int(getattr(recipe, "concurrency", 1) or 1)}


def _endpoint(recipe, query: bool) -> str:
    return recipe.query_url if query and recipe.query_url else recipe.url


def _who(recipe, query: bool) -> tuple[str, str]:
    """What answers a side: its endpoint AND the model the request names.
    One LocalAI address serves every model (VeGa, 2026-10-09): keyed on the
    URL alone, the run deposit-granite last heard was taken for gutenberg's
    and quarantined its embedding. CLAUDE.md: bookkeeping keys on identity."""
    model = (getattr(recipe, "query_model", None) if query else None) or getattr(recipe, "model", "") or ""
    return _endpoint(recipe, query), model


def answering_run(recipe, *, query: bool = False, probe_item=PROBE) -> str:
    """Which run answers at this endpoint now: one tiny request, in the
    space's form (`probe_for`)."""
    probe = answers(recipe, query=query)
    probe([probe_item])
    if len(probe.runs) != 1 or None in probe.runs:
        raise runs_mod.RunRefused(
            f"{_endpoint(recipe, query)} states no run identity (no "
            f"`{runs_mod.RUN_HEADER}` on its answer). A pass validates a RUN, so there "
            f"is nothing here to validate: searching with this endpoint works and "
            f"nothing is written through it (03 §3.3). Writing needs an encoder that "
            f"states the run of every answer: `api = \"vega\"`, whose receipts "
            f"name it (docs/notes/vega.md)")
    return next(iter(probe.runs))


@contextmanager
def check_answers(root: Path, name: str, codex: Codex, recipe, *, key=None,
                  log: Callable[[str], None] | None = None):
    """THE SET'S ANSWERS FOR A CHECK, KEPT (03 §3.3, the gate per embedder;
    RULE 1, amended 2026-12-13). `hold check`'s `calibration` — the nightly
    check's, every cadence, for every collection — is the gate's light pass
    again: the 512 texts asked of the encoder and held to the reference. On a
    run this collection's own gate measured EXACT on the same set (`runs.
    carrier`, `mine`), those 512 answers are the bytes the gate kept
    (app/hold/gate_answers.py), so the verdict is the same arithmetic on the
    same bytes. They are served only after a tripwire asked NOW: the run that
    answers (the probe) is the stated one, and the sixteen fingerprint texts,
    each alone, give back the kept bytes exactly. A card that drifted under
    the same run, a run not exact, a run another collection gated alone, or
    answers nobody kept: the set is asked in full, as before, and its answers
    kept for the next check. Measured in a test: 512 texts → 1 + 16.

    Yields the session (None where not even the run could be asked); never
    raises — what stands in the way leaves the check to ask as it always did."""
    from ..hold import fingerprint, gate_answers
    say = log or (lambda _m: None)
    run_id: str | None = None
    serve, batches, why = False, False, ""
    try:
        run_id = answering_run(recipe, probe_item=probe_for(codex, "document"))
        carried = runs_mod.carrier(root, name, codex, "document", run_id,
                                   signer=lambda: signer(key), loads_wanted=1, mine=True)
        if carried is None:
            why = "no exact statement of the run on this set"
        else:
            texts = emb.gate_texts(codex, "document", calibration_items(root, name, codex))
            sixteen = [texts[i] for i in fingerprint.indices(texts)]
            with gate_answers.session(root, run_id, serve=False) as now:
                answers(recipe, how="one")(sixteen)
            serve = now.same == len(sixteen) and not now.differed
            batches = serve and carried.batch_invariant
            if not serve:
                why = (f"the sixteen asked now: {now.same} gave the kept bytes, {now.differed} did not, "
                       f"{len(sixteen) - now.same - now.differed} had none kept")
    except Exception as e:                              # noqa: BLE001 — the check asks, as before
        why = f"{type(e).__name__}: {e}"
    if run_id is None:
        say(f"{name}: calibration: the set is asked of the encoder ({why})")
        yield None
        return
    with gate_answers.session(root, run_id, serve=serve, batches=batches) as s:
        yield s
    if serve:
        say(f"{name}: calibration: {s.served} request(s) answered from run {run_id[:23]}…'s kept "
            f"answers (the sixteen asked now gave the same bytes), {s.asked} asked of the encoder")
    else:
        say(f"{name}: calibration: the set is asked of the encoder ({why}); its answers are kept")


def stated_run(recipe, *, query: bool = False, probe_item=PROBE) -> emb.StatedRun:
    """The run that answers now AND what it stands for — the platform's own
    description, verified against the id (runs.describe). An encoder declared
    `api = "vega"` has its runs described by VeGa, where its receipts are
    read: `<VEGA_URL>/vega/runs/<run_id>` (docs/notes/vega.md §9)."""
    return describe_run(recipe, answering_run(recipe, query=query, probe_item=probe_item),
                        query=query)


def describe_run(recipe, run_id: str, *, query: bool = False) -> emb.StatedRun:
    """What a run id the endpoint stated stands for, verified against the id:
    VeGa's description for an `api = "vega"` encoder, the platform's otherwise
    (`hold collection create` holds the runs that embedded its reference to
    the recipe's engine with it, docs/notes/v5-migration.md G5)."""
    if getattr(recipe, "api", None) == embeddings.VEGA:
        return runs_mod.describe(_endpoint(recipe, query), run_id, get=httpx.get,
                                 at=f"{config.VEGA_URL}/vega/runs/{run_id}")
    return runs_mod.describe(_endpoint(recipe, query), run_id, get=httpx.get)


# ---- the gate against the run that answers ------------------------------------

def _member(root: Path, name: str, codex: Codex) -> Path:
    return Path(root) / name / "shard" / shard_mod.calibration_paths(
        codex.space.calibration.set)[0]


def calibration_items(root: Path, name: str, codex: Codex, role: str = "document") -> list:
    """The space's calibration set as its encoder is fed it (09 §9.12): the
    platform's texts, or a pair space's pairs from its member — refused (exit
    2, a rule in the way) when the member does not carry them. The FIGURES
    role's is the figure set's bytes, as published (`calibration.verify_images`):
    `embedder.gate_texts` prepares them by `space.figures.input`."""
    if role == emb.FIGURES:
        return cal.verify_images(emb.gate_set(codex, role))
    return cal.items(codex, _member(root, name, codex))


def reference(root: Path, name: str, codex: Codex, role: str):
    member = _member(root, name, codex)
    if not member.is_file():
        raise emb.GateError(
            f"{name}: no calibration member at {member.name}. It is written by `hold "
            f"collection create` (09 §9.12); without it there is nothing to compare "
            f"an encoder against")
    if role == "query":
        return cal.read_query_vectors(
            member, expect=codex.space.calibration.query_vectors).tolist()
    if role == emb.FIGURES:
        # the figure reference (09 §9.12 `figure_vectors`), by the hash the
        # Codex pins (`space.figures.calibration.vectors`)
        return cal.read_figure_vectors(
            member, expect=emb.figures_of(codex).calibration["vectors"]).tolist()
    return cal.read_member(member, expect_vectors=codex.space.calibration.vectors,
                           expect_envelope=codex.space.envelope)[0].tolist()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _pinned(recipe, role: str, kind: str, name: str):
    """The encoder pinned for the length of a gate or a re-check, its state
    before restored after (app/engines/model_pins.py; operator, 2026-10-23)."""
    from . import model_pins
    url, model = _who(recipe, role == "query")
    return model_pins.holding(url, model, f"{kind} {name} {role} ({model_pins.process_tag()})",
                              collection=name)


#: how long the multi-load gate waits for a model it stopped to answer again
RELOAD_WAIT_S = 600.0


def _reloader(recipe, *, query: bool, stop=None, name: str = ""):
    """THE MULTI-LOAD GATE'S RELOAD (docs/notes/near-exact-runs.md §3): stop the
    model at its runner, then wait — bounded — until it answers again, so the
    gate's next text is the first of a fresh load. Only a VeGa encoder, whose
    runner is LocalAI, is reloaded; for any other the gate measures one load."""
    if getattr(recipe, "api", None) != "vega":
        return None
    import time

    def reload() -> None:
        embeddings.reload_model(recipe, query=query, timeout=_request_timeout(120.0))
        deadline = time.monotonic() + RELOAD_WAIT_S
        while True:
            _stopping(stop, name)
            try:
                embeddings.embed_calibration(recipe, ["load"], query=query, runs=set(),
                                             one_at_a_time=True, timeout=_request_timeout(300.0))
                return
            except Exception as e:                  # noqa: BLE001 — loading, or gone
                if time.monotonic() > deadline:
                    raise emb.GateDeferred(f"{name}: the model did not come back within "
                                           f"{RELOAD_WAIT_S:.0f} s of its reload: "
                                           f"{type(e).__name__}: {e}") from e
                time.sleep(2.0)
    return reload


#: (endpoint, model) -> (the place, the name) of the collection whose GATE
#: runs on it in this process now. A gate's passes are only measured on a
#: model nothing else asks meanwhile — the fresh contexts are counted by the
#: engine, a fresh load is the first text after a reload — so while one runs
#: every other collection on the model stands aside (`gating_elsewhere`)
_gating: dict[tuple[str, str], tuple[str, str]] = {}
_gating_lock = threading.Lock()


@contextmanager
def _gate_running(recipe, role: str, root: Path, name: str, *, alone: bool = True):
    """The gate of `name` runs on `recipe`'s model: published for the cards,
    and — `alone`, on the shared load — every other collection on the model
    stands aside until it ends (`gating_elsewhere`). On a twin (`alone`
    false) nobody stands aside."""
    who = _who(recipe, role == "query")
    mine = (str(runs_mod.directory(root, name)), name)
    if alone:
        with _gating_lock:
            _gating[who] = mine
    started = time.time()
    _announce(name, role, who, since=started, alone=alone)
    reached = False
    try:
        yield
        reached = True                       # a statement was kept, pass or fail
    finally:
        with _gating_lock:
            if _gating.get(who) == mine:
                del _gating[who]
        _withdraw(name, role, who, seconds=(time.time() - started) if reached else None)


# ---- the gate on the Library's card (operator, 2026-11-12: "IT SHOULD BE CLEARLY
# SHOWN IN THE COLLECTION CARD") — published to the node's store, which the web
# reads; a failure to publish never touches the gate itself

_announced: dict[tuple[str, str], dict[str, Any]] = {}


def _announce(name: str, role: str, who: tuple[str, str], *, since: float,
              run: str | None = None, alone: bool = True) -> None:
    from ..store import node_state
    took = node_state.gate_duration(*who)
    entry = {"role": role, "server": who[0], "model": who[1], "run": run, "since": since,
             "expected_end": (since + took) if took else None, "took_last": took,
             "alone": alone}
    _announced[(name, role)] = entry
    try:
        node_state.publish_gate(name, entry)
    except Exception as e:                              # noqa: BLE001
        log.warning("%s: the running gate could not be published to the node store: %s",
                    name, e)


def _note_run(name: str, role: str, run: str) -> None:
    """The run the gate measures, once it is stated."""
    entry = _announced.get((name, role))
    if entry is None or entry.get("run") == run:
        return
    from ..store import node_state
    entry["run"] = run
    try:
        node_state.publish_gate(name, entry)
    except Exception as e:                              # noqa: BLE001
        log.warning("%s: the running gate could not be published to the node store: %s",
                    name, e)


def _withdraw(name: str, role: str, who: tuple[str, str], *, seconds: float | None) -> None:
    from ..store import node_state
    _announced.pop((name, role), None)
    try:
        node_state.clear_gate(name, role, server=who[0], model=who[1], seconds=seconds)
    except Exception as e:                              # noqa: BLE001
        log.warning("%s: the ended gate could not be cleared from the node store: %s", name, e)


def gating_elsewhere(collection) -> str | None:
    """The name of ANOTHER collection whose gate runs now on the model this
    one embeds its documents with, or None. A dictionary lookup while no
    gate runs: the embed stream asks it before each refill."""
    if not _gating:
        return None
    try:
        who = _who(collections_mod.recipe_for(collection), False)
    except Exception:                                   # noqa: BLE001
        return None
    held = _gating.get(who)
    if held is None or held[0] == _where(collection):
        return None
    return held[1]


def no_cpu_reference(name: str, role: str, stated) -> str:
    """Why a card run is not gated: no stored CPU reference for its weights,
    and the command that makes one (once per node, kept, 07 §7.3)."""
    return (f"{name}: this node holds no CPU reference for the {role} side's weights "
            f"{str(stated.weights)[:23]}… with this space's inputs (set, ctx, cut, instruction), "
            f"made for any collection, on run {str(stated.run_id)[:23]}… ({stated.driver}): every "
            f"card run is held to its CPU twin (CLAUDE.md invariant 12), so the gate is not run "
            f"without one. Make it once for the node: `louise hold embedder cpu-reference {name}` "
            f"(its CPU twin is the encoder's name with -cpu; docs/notes/near-exact-runs.md §2), "
            f"then every collection of these inputs is gated by itself")


def validate(root: Path, name: str, codex: Codex, recipe, *, role: str = "document",
             key=None, now: str | None = None,
             stop: Callable[[], bool] | None = None,
             on_run: Callable[[Any], None] | None = None,
             carry: bool = True) -> dict[str, Any]:
    """The gate against the run that answers now (03 §3.3), measured on the
    model's GATE TWIN where it can be had (app/engines/gate_twin.py: the same run on
    a load of its own, so the collections embedding on the model keep their
    load), else on the shared load with them standing aside — said, never
    silent.

    `carry`: the run's fresh loads, contexts and park cycles are taken from
    another collection's exact statement of the run where one qualifies (the
    gate per embedder, `runs.carrier`); False measures them here
    (`hold embedder check --remeasure`)."""
    server, model = _who(recipe, role == "query")
    _park_refused_lately(recipe, role, root, name, codex)
    try:
        return _validate_on_twin_or_shared(root, name, codex, recipe, role=role, key=key, now=now,
                                           stop=stop, on_run=on_run, carry=carry)
    except emb.ParkRefused as e:
        _remember_park_refusal(server, model, root, name, role, str(e))
        # ...and what an earlier gate counted for this run no longer admits
        # it, here or in a sibling of the space (`runs.refuse_parks`)
        refused_run = _last_stated.get((server, model, role))
        if refused_run:
            try:
                marked = runs_mod.refuse_parks(root, name, codex, role, refused_run, why=str(e),
                                               at=now or _now(), signer=signer(key))
                if marked:
                    log.warning("%s: run %s… was refused as a run that parks; the park cycles counted "
                                "for it earlier no longer count (%s)", name, refused_run[:23], ", ".join(marked))
            except Exception:   # noqa: BLE001 — the refusal itself is what must reach the caller
                log.exception("%s: the earlier park records of the refused run could not be marked", name)
        raise


#: A RUN REFUSED AS ONE THAT PARKS IS NOT GATED AGAIN AT EVERY LOOK. The
#: refusal keeps no statement (`embedder.ParkRefused`), so nothing stops the
#: worker from running the gate again 300 s later — the set's 512 texts on a
#: twin loaded afresh, with the unloads that make its room — for as long as
#: the fault lasts (the second read of 2026-11-26). (server, model, role,
#: collection) -> (until, the run that was refused, the refusal). PER
#: COLLECTION AND ROLE: a refusal is a collection's — one bit off refuses a
#: collection that asks for bytes and not one that allows near-exact runs of
#: the same model (the third read). In this process only: a restart asks once
#: more. The same run asked within the hour is answered from here; ANOTHER
#: run of the model (the file changed, the engine fixed), or a model that no
#: longer parks (`park: true` taken out: the refusal's own way out), is
#: gated at once.
PARK_REFUSED_S = 3600.0
_park_refused: dict[tuple[str, str, str, str], tuple[float, str | None, str]] = {}
_last_stated: dict[tuple[str, str, str], str] = {}


def _place(root, name: str) -> str:
    """The collection by its PLACE, as the rest of the module keys it (two
    collections can share a name, CLAUDE.md)."""
    try:
        return str(runs_mod.directory(root, name))
    except Exception:   # noqa: BLE001
        return str(name)


def _remember_park_refusal(server: str, model: str, root, name: str, role: str, why: str) -> None:
    _park_refused[(server, model, role, _place(root, name))] = (
        time.monotonic() + room_timings.get("park_refused_s"), _last_stated.get((server, model, role)), why)


def _park_refused_lately(recipe, role: str, root, name: str, codex) -> None:
    """Raise the remembered refusal where the SAME run still answers and the
    model still parks; one tiny request to the shared load, no twin, no
    unload."""
    who = (*_who(recipe, role == "query"), role, _place(root, name))
    kept = _park_refused.get(who)
    if kept is None:
        return
    until, run_id, why = kept
    if time.monotonic() >= until or run_id is None or not parks_now(recipe, role == "query"):
        _park_refused.pop(who, None)
        return
    try:
        now_answering = answering_run(recipe, query=role == "query", probe_item=probe_for(codex, role))
    except Exception:   # noqa: BLE001 — cannot be asked: the gate itself says so
        return
    if now_answering != run_id:
        _park_refused.pop(who, None)
        return
    raise emb.ParkRefused(f"{why} (refused {int((room_timings.get('park_refused_s') - (until - time.monotonic())) // 60)} min "
                          f"ago for this same run; not gated again within {int(room_timings.get('park_refused_s') // 60)} min "
                          f"of it — another run of the model, or a restart of the worker, is gated at once)")


def _validate_on_twin_or_shared(root: Path, name: str, codex: Codex, recipe, *, role: str = "document",
                                key=None, now: str | None = None,
                                stop: Callable[[], bool] | None = None,
                                on_run: Callable[[Any], None] | None = None,
                                carry: bool = True) -> dict[str, Any]:
    from . import gate_twin
    server, model = _who(recipe, role == "query")
    # A NODE THAT IS STOPPING STARTS NO GATE: no claim, no twin made, loaded or
    # room made for it — the look's next side after a stop ends here
    _stopping(stop, name)
    # ONE GATE AT A TIME ON A TWIN, taken before anything of it is touched:
    # a second gate on the model defers, and never stops the first one's twin.
    # In the worker's look (`_look_and_keep`) the claim is THE LOOK'S, held
    # across its roles: a symmetric encoder's document and query sides share
    # one twin, and the second is gated after the first under the same claim
    # — it never defers behind its own sibling (the node, 2026-11-27)
    claims = getattr(_pass_local, "claims", None)
    # keyed on the runner's ROOT, as its claim is (`_claim_twin`): two URL forms of one LocalAI are one twin
    from . import model_load
    twin_key = (model_load.server_of(server), gate_twin.name_of(model))
    if claims is not None:
        for other in [k for k in claims if k != twin_key]:
            claims.pop(other).release()     # another twin's: nobody waits on it for this role
        claim = claims.get(twin_key) or _claim_twin(server, twin_key[1], name)
        claims[twin_key] = claim
    else:
        claim = _claim_twin(server, twin_key[1], name)

    def let_go_of_the_claim() -> None:
        if claims is not None:
            claims.pop(twin_key, None)
        claim.release()
    try:
        twin = _twin_for(recipe, role, name, codex)
    except BaseException:
        let_go_of_the_claim()
        raise
    if twin is None:
        let_go_of_the_claim()
        with _pinned(recipe, role, "gate", name), _gate_running(recipe, role, root, name):
            return _validate(root, name, codex, recipe, role=role, key=key, now=now,
                             stop=stop, on_run=on_run, carry=carry)
    gate_recipe, server, twin_model = twin
    main_key = f"{server} {model}"
    _twin_busy.add(main_key)
    from . import encoder_use
    try:
        # THE TWIN IS LEASED FOR THE GATE (München, 2026-11-12): no held
        # collection names `<model>--gate`, so the worker's sweep of unheld
        # embedders (worker `_sweep_unheld_embedders`) unloaded it every
        # minute under NeuRIS's gate — the fresh-context pass cut short, a
        # stop answered 404, ten runs deferred in three hours. The lease is
        # what the sweep leaves alone (app/engines/encoder_use.py)
        with encoder_use.held(gate_recipe, query=role == "query", collection=name,
                              holder=encoder_use.holder(f"gate twin {name} {role}")), \
                _pinned(gate_recipe, role, "gate", name), \
                _gate_running(recipe, role, root, name, alone=False):
            return _validate(root, name, codex, gate_recipe, role=role, key=key, now=now,
                             stop=stop, on_run=on_run, carry=carry)
    finally:
        _twin_busy.discard(main_key)
        # stopped BEFORE the claim goes: the next gate's twin is never this one's
        _let_go(server, twin_model)
        if claims is None:
            claim.release()             # a look's claim goes when the look ends


#: the twin claims of the look running on THIS thread (`_look_and_keep`):
#: (server, twin) -> its claim, released when the look ends. Absent on any
#: other thread — the command line's gate claims per role, as before
_pass_local = threading.local()


class _TwinClaim:
    """A gate's hold on a twin: this process's lock (`_looking`) and the
    node's, an `flock` on `<LOUISE_ROOT>/state/gate-twin/<key>.lock`, so a
    gate in another process — `hold embedder check` beside the worker, seen
    on the node 2026-11-12 — defers too, and neither stops the other's twin.
    The kernel drops the flock with its holder (the standard
    app/store/derived.py `building` keeps)."""

    def __init__(self, lock: threading.Lock, fd: int | None) -> None:
        self._lock, self._fd = lock, fd

    def release(self) -> None:
        if self._fd is not None:
            import fcntl
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
        if self._lock is not None:
            self._lock.release()
            self._lock = None


def twin_lock_path(server: str, twin: str) -> Path:
    """The node's lock file for one twin: keyed on the runner's ROOT and the
    twin's name (a digest: a URL is no file name), under
    `<LOUISE_ROOT>/state/`. The root, never the endpoint as a collection file
    spells it: `…:8080` and `…:8080/v1/embeddings` are one LocalAI and one
    twin, and a gate's room-maker tells an idle twin by taking this very
    lock (`_let_go_idle_twin`)."""
    import hashlib
    from . import model_load
    key = hashlib.sha256(f"{model_load.server_of(server)} {twin}".encode()).hexdigest()[:16]
    return _gate_dir() / f"{key}.lock"


def _gate_dir() -> Path:
    """`<LOUISE_ROOT>/state/gate-twin/`: the node's own state of the gate per
    LOAD — each twin's lock, and the run last stated for each load."""
    return config.louise_root() / "state" / "gate-twin"


def gate_loads_file() -> Path:
    """The node's record of the run the gate last stated for each load
    (`runs.record_load`, read by `text_load`)."""
    return _gate_dir() / "loads.json"


def _claim_twin(server: str, twin: str, name: str) -> _TwinClaim:
    """The twin's claim, or GateDeferred when another gate holds it, in
    this process or another on the node. A lock file that cannot be opened
    leaves the process's lock alone, said."""
    import fcntl
    from . import model_load
    busy = (f"{name}: another collection's gate measures on {twin} now; this one is asked "
            f"again within {FAIL_TTL_S} s")
    with _guard:
        lock = _looking.setdefault(f"{model_load.server_of(server)} {twin}", threading.Lock())
    if not lock.acquire(blocking=False):
        raise emb.GateDeferred(busy)
    try:
        path = twin_lock_path(server, twin)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as e:
        log.warning("%s: the node-wide lock on %s could not be opened (%s): only this "
                    "process's gates on it wait for each other", name, twin, e)
        return _TwinClaim(lock, None)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        lock.release()
        raise emb.GateDeferred(busy + " (a gate in another process)") from None
    return _TwinClaim(lock, fd)


def _let_go_idle_twin(server: str, twin: str) -> bool:
    """ANOTHER MODEL'S TWIN THAT NO GATE MEASURES ON, stopped for a gate's room
    (app/engines/gate_twin.py `make_room`, step 1). Idle is told by its CLAIM, never
    by its pin or its CPU: a gate releases its twin's pin between two
    measurements ("model pin: released, idle for over 120 s: …--gate" every
    5 min through gutenberg's 30-min gate, 2026-12-11), while its claim —
    this process's lock and the node's flock — is held from its start to its
    end, in whichever process runs it. The claim is taken, the twin stopped
    and its room no longer held from the keeper (`_let_go`), then the claim
    let go: no gate starts on it meanwhile. True when it was idle and is
    stopped; False when a gate holds it, or the node's lock cannot be had
    (a gate in another process could not be ruled out). Never raises."""
    try:
        claim = _claim_twin(server, twin, "a gate's room")
    except emb.GateDeferred:
        return False
    except Exception:                                   # noqa: BLE001 — unknown: left alone
        return False
    try:
        if claim._fd is None:
            return False                                # only this process's lock: another's gate may hold it
        _let_go(server, twin)
        log.warning("stopped %s, a gate twin no gate measures on, to make room for another gate", twin)
        return True
    finally:
        claim.release()


#: the models (their flight keys, `_flight`) whose gate runs on a twin now:
#: a collection embedding on the shared load does not wait for it
_twin_busy: set[str] = set()


def _twin_for(recipe, role: str, name: str, codex: Codex):
    """(the recipe asking the twin, its server, the twin's name), or None
    where no twin can be had — with the reason logged — or the twin states
    another run than the shared load (then measuring it would validate a
    run nothing embeds with)."""
    from . import gate_twin
    if not config.GATE_TWIN or getattr(recipe, "api", None) != embeddings.VEGA:
        return None
    query = role == "query"
    server, model = _who(recipe, query)
    if not model or gate_twin.is_twin(model):
        return None
    try:
        twin_model = gate_twin.ensure(server, model)
    except gate_twin.TwinUnavailable as e:
        log.warning("%s: no gate twin for %s (%s): the gate measures on the shared load, and "
                    "the collections on it stand aside meanwhile", name, model, e)
        return None
    try:
        size, unloaded = gate_twin.make_room(server, model, let_go_idle=_let_go_idle_twin)
    except gate_twin.RoomShort as e:
        # never the shared load instead: that is the monopoly (operator, 2026-11-12)
        raise emb.GateDeferred(f"{name}: {e}") from e
    if unloaded:
        log.warning("%s: gave back %s to make room for the gate's own load of %s",
                    name, ", ".join(unloaded), model)
    if size:
        from . import resident
        resident.reserve((server, twin_model), size)
    import dataclasses
    gate_recipe = dataclasses.replace(recipe, **({"query_model": twin_model} if query
                                                 else {"model": twin_model}))
    try:
        probe = probe_for(codex, role)
        main_run = answering_run(recipe, query=query, probe_item=probe)
        twin_run = answering_run(gate_recipe, query=query, probe_item=probe)
    except Exception as e:                              # noqa: BLE001 — either load not answering
        _let_go(server, twin_model)
        log.warning("%s: the gate twin %s could not be asked (%s): the gate measures on the "
                    "shared load", name, twin_model, e)
        return None
    if main_run != twin_run:
        _let_go(server, twin_model)
        log.warning("%s: the gate twin %s states run %s and the shared load %s — not the same "
                    "run, so it is not measured on; the gate measures on the shared load",
                    name, twin_model, str(twin_run)[:23], str(main_run)[:23])
        return None
    return gate_recipe, server, twin_model


def _let_go(server: str, twin_model: str) -> None:
    """The twin stopped and its room no longer held from the keeper."""
    from . import gate_twin, resident
    gate_twin.release(server, twin_model)
    resident.unreserve((server, twin_model))


def _validate(root: Path, name: str, codex: Codex, recipe, *, role: str = "document",
              key=None, now: str | None = None,
              stop: Callable[[], bool] | None = None,
              on_run: Callable[[Any], None] | None = None,
              carry: bool = True) -> dict[str, Any]:
    """The gate against the run that answers now, and its statement KEPT,
    pass or fail. Returns the statement's body.

    Unreachable, stopping, or the run changed during the pass:
    `GateDeferred` — no statement, and it is tried again (03 §3.1)."""
    query = role == "query"
    # FIRST, and before the network: without the member there is nothing to
    # compare against, which is a rule in the way (exit 2) and no deferral —
    # an unreachable encoder must not be what the operator reads instead
    reference_vectors = reference(root, name, codex, role)
    try:
        stated = stated_run(recipe, query=query, probe_item=probe_for(codex, role))
        _note_run(name, role, stated.run_id)
        from . import gate_twin
        _server, _model = _who(recipe, query)
        _main = _model[:-len(gate_twin.SUFFIX)] if gate_twin.is_twin(_model) else _model
        _last_stated[(_server, _main, role)] = stated.run_id      # the twin states the main load's run
        try:
            from . import model_load as _ml
            runs_mod.record_load(gate_loads_file(), _ml.server_of(_server), _main, stated.run_id)
        except Exception as e:   # noqa: BLE001 — a record unwritten keeps the text-only load
            log.warning("%s: the gated load's run could not be recorded: %s", name, e)
        _stopping(stop, name)
        if key is None:
            from ..bundles import keys as node_keys
            key = node_keys.load_signing_key()
        kw = {"query": query, "stop": stop, "name": name}
        # the set as the space's encoder is fed it — a pair space's from its
        # member (09 §9.12, amended 2026-10-08) — read where the gate always
        # read it, so a text space fails here exactly as it did
        items = calibration_items(root, name, codex, role)
        # THE FIGURES LOAD'S TEXT IS THE TEXT RUN'S (one-nemotron-load.md V4;
        # operator, 2026-12-25): its sixteen, byte for byte, as a passing text
        # statement of the space recorded them, and that statement is its
        # verdict; no gate. Other bytes: the gate below, as ever
        same = _same_as_text(root, name, codex, recipe, role, stated, items, key=key,
                             now=now, kw=kw)
        if same is not None:
            return same
        # the stored CPU reference for these weights, when one was made
        # (docs/notes/near-exact-runs.md §2): every answer is held to it,
        # BY ITS KEY, whichever collection made it, through RAGE's API
        # (operator, 2026-11-22: "the CPU reference is per model, not per
        # collection"; app/rage/reference.py)
        from ..rage import reference as rage_reference
        cpu = rage_reference.resolve(codex, role, stated.weights, len(reference_vectors))
        # NO CARD RUN IS GATED WITHOUT IT (invariant 12: every run "reaches the
        # stored CPU reference at 0.999; a run that does not FAILS"). Until
        # 2026-11-12 a run with no stored reference passed without that half
        # of the check, while one WITH a reference could fail it — holding
        # the evidence could only hurt (new-collection.md, "What the review
        # found"). A rule in the way, not a deferral, and asked before the
        # card spends minutes on the set. A CPU run is the reference's own
        # kind: nothing to hold it to.
        if cpu is None and stated.driver != "cpu":
            raise emb.GateError(no_cpu_reference(name, role, stated))
        reload = _reloader(recipe, query=query, stop=stop, name=name)
        # THE GATE PER EMBEDDER (operator, 2026-12-05): the run's fresh loads,
        # fresh contexts and park cycles, measured in full under another
        # collection's exact statement of this run, are carried, and this pass
        # asks none of them — the set against this space's own reference, the
        # sixteen and the batching are still measured here (`runs.carrier`)
        carried = (runs_mod.carrier(root, name, codex, role, stated.run_id, signer=lambda: signer(key),
                                    loads_wanted=emb.NEAR_LOADS if reload is not None else 1)
                   if carry else None)
        if carried is not None:
            log.info("%s: %s run %s… was measured in full under %s's statement: its %d fresh load(s), "
                     "%d fresh context(s) and %s carried (the gate per embedder); this pass measures the "
                     "set against this space's reference, the sixteen and the batching",
                     name, role, stated.run_id[:23], carried.collection, carried.loads, carried.contexts,
                     "its park cycles" if carried.parks is not None else "no park cycles")

        def measure(carried) -> dict[str, Any]:
            return runs_mod.validate(
                root, name, codex, role=role,
                reference=reference_vectors,
                embed=answers(recipe, **kw),
                embed_one=answers(recipe, how="one", **kw),
                contribute=answers(recipe, how="contribute", **kw),
                stated=stated, key=key, now=now or _now(), items=items,
                on_run=_said(name, role, stated.run_id, on_run),
                cpu_reference=None if cpu is None else (cpu.run_id, cpu.vectors),
                reload=None if carried is not None else reload,
                fresh=None if carried is not None else fresh_contexts(recipe, stated=stated,
                                                                      probe_item=probe_for(codex, role), **kw),
                park=(None if carried is not None and carried.parks is not None else
                      Parker(recipe, gate_answers_live(answers(recipe, how="one", **kw)), query=query,
                             stop=stop, name=name, stated=stated)),
                carried=carried,
                # the Codex's requirement wins over the node's setting: a node may
                # be stricter than its collection, never looser (09 §9.3)
                exactness=(emb.EXACT if runs_mod.requires_exact(codex)
                           else getattr(recipe, "exactness", emb.EXACT)),
                # a look whose collection was retired meanwhile keeps nothing
                refuse=_keep_refused)
        from ..hold import gate_answers
        try:
            # THE RUN'S ANSWERS, KEPT (app/hold/gate_answers.py): served where
            # the run was measured exact under another space's statement, so
            # this space's verdict is arithmetic on the bytes the embedder's
            # gate got; recorded always, for the next space on the run
            with gate_answers.session(root, stated.run_id, serve=carried is not None,
                                      batches=bool(carried is not None and carried.batch_invariant)) as kept:
                body = measure(carried)
            if carried is not None:
                log.info("%s: %s run %s…: %d request(s) answered from %s's gate of the run, %d asked of "
                         "the encoder (the gate per embedder)", name, role, stated.run_id[:23],
                         kept.served, carried.collection, kept.asked)
        except runs_mod.CarryRefused as e:
            # this space's own answers were not the run's bytes: nothing carried
            # describes them, and the run is measured here in full
            log.warning("%s: %s; the run is measured here in full", name, e)
            _stopping(stop, name)
            with gate_answers.session(root, stated.run_id, serve=False):
                body = measure(None)
        _mark(codex, role, body["run"], body)      # measured now: nothing to re-check
        measured = contributing(recipe)
        if measured is not None:
            runs_mod.record_batching(root, name, role, body["run"], measured)
        return body
    except (runs_mod.RunRefused, emb.GateError):
        raise
    except Exception as e:                              # noqa: BLE001
        if not _gate_deferral(e):
            # a fault of the gate's own code (a TypeError on a figure input,
            # 2026-12-16: Met's figures side retried for ever as "deferred")
            # passes by no waiting: it is an error, its traceback logged
            log.exception("%s: the gate failed in its own code", name)
            raise emb.GateError(
                f"{name}: the gate failed (not the encoder's state, retrying will not help): "
                f"{type(e).__name__}: {e}") from e
        raise emb.GateDeferred(
            f"{name}: the encoder was unreachable or failed during the gate: "
            f"{type(e).__name__}: {e}") from e


def _same_as_text(root: Path, name: str, codex: Codex, recipe, role: str, stated, items, *,
                  key, now: str | None, kw: dict[str, Any]) -> dict[str, Any] | None:
    """The text run's statement for a run of the space's FIGURE LOAD whose
    answers to the sixteen fingerprint texts, one at a time and again in
    reverse order, are byte for byte that statement's `fingerprint`
    (docs/notes/one-nemotron-load.md V4: the figures load was made to match
    the text-only load; RULE 1, "reuse bytes that are provably identical").
    Recorded (`runs.record_same`), so every reader admits the run by that
    statement. None — and the gate measures — for any other run, a space with
    no passing text statement to compare, or other bytes."""
    if role not in ("document", "query"):
        return None
    from ..rage import reference as rage_reference
    text_weights = str(codex.space.encoder.weights)
    if str(stated.weights) == text_weights or str(stated.weights) not in \
            rage_reference.figure_loads_of(codex.space):
        return None                                  # a text-only space too (EUR-Lex5, c720e98)
    held = runs_mod.statements_for_space(root, name, codex, role, signer=signer(key))
    candidates = {b["fingerprint"]: b for r, b in held.items()
                  if r != stated.run_id and not b.get("same_as") and b.get("fingerprint")
                  and str(b.get("encoder_weights")) == text_weights and runs_mod.passing(b, codex)}
    if not candidates:
        return None
    from ..hold import fingerprint
    texts = emb.gate_texts(codex, role, items)
    sixteen = [texts[i] for i in fingerprint.indices(texts)]
    one = answers(recipe, how="one", **kw)
    single = one(sixteen)
    runs_single = set(one.runs)
    again = list(reversed(one(list(reversed(sixteen)))))
    if runs_single | set(one.runs) != {stated.run_id}:
        raise emb.GateDeferred(f"{name}: the figure load's sixteen were answered by "
                               f"{sorted(str(r)[:23] for r in runs_single | set(one.runs))}, not run "
                               f"{stated.run_id[:23]}… alone; asked again")
    taken = fingerprint.of(single)
    body = candidates.get(taken)
    if body is None or fingerprint.of(again) != taken:
        log.info("%s: %s run %s… of the figure load did not give back the text run's bytes on the "
                 "sixteen; the gate measures it", name, role, stated.run_id[:23])
        return None
    runs_mod.record_same(root, name, space_id=codex.space_id, role=role, run_id=stated.run_id,
                         as_run=str(body["run"]), fingerprint=taken, at=now or _now())
    log.info("%s: %s run %s… of the figure load gave back, byte for byte, the sixteen of text run "
             "%s…: held to its statement, no gate (one-nemotron-load.md V4)",
             name, role, stated.run_id[:23], str(body["run"])[:23])
    got = runs_mod.statements_for_space(root, name, codex, role, signer=signer(key)).get(stated.run_id)
    if got is None:
        raise emb.GateError(f"{name}: the record of run {stated.run_id[:23]}… as the text run's was "
                            f"written and is not read back")
    _mark(codex, role, stated.run_id, got)
    return got


def _gate_deferral(exc: BaseException) -> bool:
    """Is this failure the endpoint's state (03 §3.1's "could not run"),
    rather than a fault of the gate's own code? The worker's own reading
    (`worker_deferrals.transient_failure`), plus any HTTP failure and a bounded wait
    that ran out, wherever in the cause chain."""
    from app.node import worker_deferrals
    from ..vega import client as vclient
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, (httpx.HTTPError, TimeoutError, ConnectionError, vclient.Deferral)):
            return True
        e = e.__cause__ or e.__context__
    return worker_deferrals.transient_failure(exc)


def gate_answers_live(one: runs_mod.Answers) -> runs_mod.Answers:
    """The park cycles' asks, never served from the run's kept answers: what
    a model answers after a park is asked of it now (app/hold/gate_answers.py)."""
    from ..hold import gate_answers
    fn = one._fn

    def asked_now(texts, seen):
        with gate_answers.live():
            return fn(texts, seen)
    one._fn = asked_now
    return one


def _said(name: str, role: str, run_id: str, then: Callable[[Any], None] | None):
    """`runs.validate`'s `on_run`: THE GATE'S OWN WORDS IN THE LOG, where the
    statement has no key for them — why a run failed (its body carries the
    sampled cosines, which may all be good: a return that failed, answers
    that differ after one) and, for a model that parks, the cycles the engine
    counted with what a park and a return cost (operator, 2026-11-26: the
    byte check is on, "monitor if it creates overhead")."""
    def seen(run) -> None:
        try:
            if not run.ok:
                log.warning("%s: the gate FAILED %s run %s…: %s", name, role, run_id[:23], run.why())
            elif getattr(run, "park_cycles", 0):
                log.info("%s: %s run %s…: %s", name, role, run_id[:23], run.parks_said())
        except Exception:   # noqa: BLE001 — a log line never ends a gate
            pass
        if then is not None:
            then(run)
    return seen


def signer(key=None) -> str | None:
    """The key a statement must be signed by to count here (runs.statements):
    `key`'s public half when the caller signs with one, else this node's
    own — the key `validate` signs with. None on a peer with no key, which
    holds no statements of its own.

    ONLY A KEY FOUND IS REMEMBERED. Remembering "no key" would outlive the
    key being put in place, and every statement this node then signs would
    be ignored and gated again, for ever."""
    from ..hold import envelope as env
    if key is not None:
        return env.key_text(key.verify_key)
    if _me:
        return _me[0]
    try:
        from ..store import identity
        text = identity.own()       # the web reads the public file only
    except Exception:                                   # noqa: BLE001
        return None
    if text is None:
        return None
    _me.append(text)
    return text


_me: list[str] = []


#: (space, role, run, the statement's digest) re-checked, or freshly gated,
#: since THIS process started. A kept statement is relied on only once it is
#: here (`recheck`) — THAT statement: one written since (a `hold embedder
#: check` from the command line, 2026-10-21) is re-checked in its turn. Keyed
#: on the run alone, the worker never re-checked the new one, and the web
#: withheld the vector leg until the worker restarted (München, live).
_rechecked: set[tuple[str, str, str, str]] = set()


def _mark(codex: Codex, role: str, run_id: str, body: dict[str, Any]) -> None:
    entry = (codex.space_id, role, run_id, _statement_digest(body))
    _rechecked.add(entry)
    if _publishing:
        _publish(entry)


# ---- the worker's re-check record, for the web process (operator, 2026-09-28) ----
#
# The web process never re-checks: a search must not wait for sixteen
# embeddings. It relies on a kept statement only when THE WORKER, in its
# current start, has re-checked that very statement (its body's digest) or
# gated the run itself. The worker empties the record when it starts, so a
# restart puts every statement back behind the worker's re-check.

RECORD_KIND = "louise-rechecked"
_publishing: list[bool] = []
_record_lock = threading.Lock()
_record_read: dict[str, tuple[tuple[int, int], frozenset]] = {}


def record_path() -> Path:
    return collections_mod.louise_root() / "state" / "rechecked.json"


def _statement_digest(body: dict[str, Any]) -> str:
    from ..hold.codex import canonical_json, digest
    return digest(canonical_json(body))


def _write_record(checked: list) -> None:
    path = record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"kind": RECORD_KIND, "pid": os.getpid(),
                               "started": _started[0], "checked": checked},
                              sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


_started: list[str] = [""]
_entries: list[list[str]] = []


def publish_rechecks() -> None:
    """THE WORKER, at start: begin a record of its own, empty. Only the
    worker publishes — a command-line process re-checks for itself and
    must not replace the record the web process reads."""
    with _record_lock:
        _publishing[:] = [True]
        _started[0] = _now()
        _entries.clear()
        _write_record([])


def _publish(entry: tuple[str, str, str, str]) -> None:
    with _record_lock:
        if list(entry) not in _entries:
            _entries.append(list(entry))
            _write_record(sorted(_entries))


def worker_rechecked(codex: Codex, role: str, run_id: str, body: dict[str, Any]) -> bool:
    """THE WEB PROCESS: has the worker, in its current start, re-checked
    exactly this statement (or gated the run itself)? Read from the record,
    and read again whenever the file changes (keyed on its path, CLAUDE.md).
    No record — no worker has started — is no."""
    path = record_path()
    try:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return False
    cached = _record_read.get(str(path))
    if cached is None or cached[0] != stamp:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            rows = frozenset(tuple(e) for e in doc.get("checked", [])
                             if doc.get("kind") == RECORD_KIND and len(e) == 4)
        except (OSError, ValueError, TypeError):
            rows = frozenset()
        cached = _record_read[str(path)] = (stamp, rows)
    return (codex.space_id, role, run_id, _statement_digest(body)) in cached[1]


def rechecked(codex: Codex, role: str, run_id: str, body: dict[str, Any]) -> bool:
    """Has THIS process re-checked (or gated) exactly this statement?"""
    return (codex.space_id, role, run_id, _statement_digest(body)) in _rechecked


def cpu_reference_for(root: Path, name: str, codex: Codex, role: str, body: dict[str, Any],
                      count: int):
    """The CPU reference the node holds for the statement's weights and this
    space's inputs — what the gate holds the run to (`_validate`), by its key
    (`app.rage.reference.resolve`)."""
    from ..rage import reference as rage_reference
    weights = body.get("encoder_weights")
    if not weights:
        return None
    return rage_reference.resolve(codex, role, str(weights), count)


def recheck(root: Path, name: str, codex: Codex, recipe, run_id: str, *,
            role: str = "document", key=None,
            stop: Callable[[], bool] | None = None,
            log: Callable[[str], None] | None = None, read_only: bool = False) -> bool:
    with _pinned(recipe, role, "recheck", name):
        return _recheck(root, name, codex, recipe, run_id, role=role, key=key,
                        stop=stop, log=log, read_only=read_only)


def recheck_paused(collection, *, stop: Callable[[], bool] | None = None,
                   log: Callable[[str], None] | None = None,
                   because: str = "the collection is paused") -> dict[str, str]:
    """A PAUSED COLLECTION IS STILL SEARCHED (`node pause <collection>` stops
    its work, never its readers): its kept statements are re-checked for
    search, READ ONLY — the run each side's encoder answers from, re-checked
    against its kept statement and marked in the record the web reads, and
    nothing else: no gate, no statement written or set aside, the
    collection's lock never taken (its own pass may hold it — wikidata's
    update --retry, 2026-12-09, whose vector leg stayed withheld while it
    ran). A statement that does not hold, or a run with none kept, leaves
    the leg withheld until the collection runs again.

    Returns the VERDICT — role -> the run it is about, held or not — which
    the caller keeps for the process and does not ask again until another
    run is heard (`paused_verdict_due`; München's review of 2893d3dd: a
    verdict asked every beat re-embedded a failing statement's sample for
    nothing). A DEFERRAL is raised (GateDeferred, the encoder away) and
    asked again at the next beat.

    The same look serves a collection a `hold` command holds (`because`
    says which in the line): the worker stood aside for its lock, and a
    settle would write under it (worker `_settle_runs_for_search`)."""
    name, codex = collection.name, collection.codex
    recipe = collections_mod.recipe_for(collection)
    roles = ["document"] + (["query"] if codex.space.query.encoder is not None else [])
    verdict: dict[str, str] = {}
    for role in roles:
        run_id = answering_run(recipe, query=role == "query", probe_item=probe_for(codex, role))
        heard(recipe, {run_id}, role=role)
        verdict[role] = run_id
        body = runs_mod.statements_for_space(_root(), name, codex, role, signer=signer()).get(run_id)
        if body is None or not runs_mod.passing(body, codex):
            if log is not None:
                log(f"{role} run {run_id[:23]}…: no passing statement kept; {because}, "
                    f"so it is not gated: its vector leg waits until it runs again")
            continue
        recheck(_root(), name, codex, recipe, run_id, role=role, stop=stop, log=log, read_only=True)
    return verdict


def paused_verdict_due(collection, verdict: dict[str, str] | None) -> bool:
    """Is a new read-only verdict due for a paused collection: none yet in
    this process, or a run heard since (an engine swapped) that it is not
    about? A dictionary lookup (`answering`), no probe."""
    if not verdict:
        return True
    heard_now = answering(collection)
    return any(heard_now.get(role) not in (None, run) for role, run in verdict.items())


def _recheck(root: Path, name: str, codex: Codex, recipe, run_id: str, *,
             role: str = "document", key=None,
             stop: Callable[[], bool] | None = None,
             log: Callable[[str], None] | None = None, read_only: bool = False) -> bool:
    """THE FIRST TIME A KEPT STATEMENT IS RELIED ON IN THIS PROCESS: its own
    sixteen sampled texts, embedded again by the run it names, compared with
    the reference (runs.recheck). True: it holds, and is not asked again
    until the process restarts. False: it did not; every statement of this
    peer for that run and space is set aside, and the caller gates the run
    from scratch. An answer from another run, or the encoder away:
    `GateDeferred` — nothing is decided, and it is asked again. `read_only`
    (a paused collection, `recheck_paused`): a statement that does not hold
    is said and left where it is — False, nothing set aside."""
    body = runs_mod.statements_for_space(root, name, codex, role,
                                         signer=signer(key)).get(run_id)
    if body is None or not runs_mod.passing(body, codex):
        return True            # nothing kept to re-check; `check` decides
    reference_vectors = None
    if runs_mod.lacks_cpu_comparison(body):
        reference_vectors = reference(root, name, codex, role)
        if cpu_reference_for(root, name, codex, role, body, len(reference_vectors)) is not None:
            # A REFERENCE STORED AFTER THE STATEMENT (München, 2026-11-12:
            # pubmed's two references were taken only by `--remeasure`, the
            # space's statement predating them): the statement never held the
            # run to it, so it is not relied on; the caller gates the run, and
            # the new statement, compared with the reference, replaces it
            if log is not None:
                log(f"{role} run {run_id[:23]}…: its kept statement predates the CPU reference "
                    f"stored for its weights; the run is gated against it")
            return False
    if rechecked(codex, role, run_id, body):
        return True
    if reference_vectors is None:
        reference_vectors = reference(root, name, codex, role)
    # THE CARD REFUSED THE RE-CHECK MEMORY (2026-12-15, live: gutenberg's
    # query run met five 503 `no_room_on_device` in 50 min, the idle 35B
    # describer on the card, its vector leg withheld meanwhile): room made and
    # asked ONCE more inside `answers` (the operator's "B", 2026-11-29), for
    # every check since 2026-12-16; said here
    embed = answers(recipe, query=role == "query", stop=stop, name=name, asked_by="a re-check",
                    on_room=None if log is None else lambda: log(
                        f"{role} run {run_id[:23]}…: the card refused the re-check memory; "
                        f"room made, its sample asked once more"))
    items = calibration_items(root, name, codex, role)

    def asked() -> tuple[bool, int, float]:
        return runs_mod.recheck(codex, body, reference=reference_vectors, embed=embed,
                                role=role, items=items)
    try:
        ok, passed, median = asked()
    except (runs_mod.RunRefused, emb.GateError):
        raise
    except Exception as e:                              # noqa: BLE001
        raise emb.GateDeferred(
            f"{name}: the encoder was unreachable or failed during the re-check: "
            f"{type(e).__name__}: {e}") from e
    if embed.runs != {run_id}:
        raise emb.GateDeferred(
            f"{name}: the re-check of run {run_id[:23]}… was answered by "
            f"{sorted(str(r)[:23] for r in embed.runs if r != run_id) or 'none'}; "
            f"it is inconclusive and asked again")
    if ok:
        _mark(codex, role, run_id, body)
        if log is not None:
            log(f"{role} run {run_id[:23]}…: its kept statement re-checked on start "
                f"({passed} of the sample, median {median:.6f})")
        return True
    if read_only:
        if log is not None:
            log(f"{role} run {run_id[:23]}…: its kept statement did NOT hold on re-check "
                f"({passed} of the sample, median {median:.6f}); the collection is paused: "
                f"nothing set aside, its vector leg withheld until it runs again")
        return False
    moved = runs_mod.set_aside(root, name, codex, run_id, role)
    if log is not None:
        log(f"{role} run {run_id[:23]}…: its kept statement did NOT hold on re-check "
            f"({passed} of the sample, median {median:.6f}); set aside "
            f"{[p.name for p in moved]}, and the run is gated from scratch")
    return False


def _room_for_refused(recipe, *, query: bool, asked_by: str = "a check") -> bool:
    """Room on the card of the side the card refused (`model_evict.
    room_for_refused`: the least recently used idle model unloaded, the
    side's own model kept). True where it was made. Never raises.

    NOTHING ELSE IS KEPT (#228, 2026-12-15): a re-check asks for no
    question, so the mode's chat and the translator are not its own — the
    rule is "Louise unloads its own least recently used idle model" (operator,
    2026-11-29, B). Kept as a question's models, MADLAD idle since 09:28Z
    (4,850 MiB on the card) stayed while gutenberg's re-check found 859 MiB
    of the 3,262 it needed (10:40:10Z). A model a person's question is using
    is busy or pinned, and stays as any; the keeper loads the translator
    back once the re-check's pin is gone (nothing pages beside work)."""
    from . import model_evict
    try:
        side = embeddings._side(recipe, query)
        return bool(model_evict.room_for_refused(side.url, side.model, asked_by=asked_by).fits)
    except Exception:   # noqa: BLE001 — no room made: the refusal stands
        return False


def _foreign(root: Path, name: str, role: str, log: Callable[[str], None] | None) -> None:
    """Report, once per file per process, a statement ignored because another
    key signed it (runs.statements)."""
    for fname in runs_mod.foreign(root, name, role):
        if log is not None and (name, fname) not in _told_foreign:
            _told_foreign.add((name, fname))
            log(f"ignored {fname}: signed by a key that is not this node's; a "
                f"validation counts only when this node made it")


_told_foreign: set[tuple[str, str]] = set()


def _told(body: dict[str, Any]) -> str:
    return (f"run {str(body.get('run'))[:23]}…: {body.get('passed')} of the sample "
            f"passed, median {body.get('median')}, batch-invariant "
            f"{body.get('batch_invariant')}")


def guard(root: Path, name: str, codex: Codex, recipe, answered: set, *,
          role: str = "document", key=None,
          stop: Callable[[], bool] | None = None,
          log: Callable[[str], None] | None = None) -> None:
    """THE COMMAND LINE, before a write: silent when vectors from `answered`
    may be stored. An untested run is gated at once, here, and the write goes
    ahead under it if it passes — nobody has to accept anything (operator,
    2026-09-20). `RunRefused`: exit 2. `RunUnvalidated`: the run was tested
    and is not this space's. `GateDeferred`: exit 3."""
    if not runs_mod.applies(codex):
        return
    together = batched(recipe)
    who = signer(key)
    try:
        runs_mod.check(root, name, codex, answered, signer=who, role=role,
                       batched=together, contributes=contributing(recipe) if together else None,
                       parks=parks_now(recipe, role == "query"))
        _foreign(root, name, role, log)
        stale = [r for r in sorted(r for r in answered if r)
                 if not recheck(root, name, codex, recipe, r, role=role, key=key,
                                stop=stop, log=log)]
        if not stale:
            return
    except runs_mod.RunUnvalidated as e:
        if e.failed:
            raise
        _foreign(root, name, role, log)
        if log is not None:
            log(f"{name}: run {e.run_id[:23]}… is new to this peer; running the gate")
    body = validate(root, name, codex, recipe, role=role, key=key, stop=stop)
    if log is not None:
        log(f"{name}: {_told(body)}")
    runs_mod.check(root, name, codex, answered, signer=who, role=role, batched=together, contributes=contributing(recipe) if together else None,
                       parks=parks_now(recipe, role == "query"))


def checking(root: Path, name: str, codex: Codex, recipe, *, role: str = "document",
             key=None, log: Callable[[str], None] | None = None
             ) -> Callable[[list[str]], list[list[float]]]:
    """An embed function for a CHECK, or for vectors that LEAVE this peer —
    T3, T4, `vectors-sample`, `hold vectors check`, an export's challenge
    (03 §3.3): "a check runs under a validated run. An answer that names
    another makes the check inconclusive, and an inconclusive check yields no
    attestation."

    For a version-3 collection every answer must name a run validated for the
    space. One this peer has not tested is gated at once, as `guard` does; one
    that failed, or an endpoint that states none, makes the check
    INCONCLUSIVE — `GateDeferred`, exit 3 — and never a verdict about the
    collection: an encoder that is not the space's says nothing about vectors
    that are. Older collections embed as they always did."""
    # the texts a check embeds are the collection's chunks (document side, in
    # their layer's form — a pair layer's re-cut from the records with their
    # `fields`, or a pair space's calibration pairs) or its queries (the query
    # side, text)
    if not runs_mod.applies(codex):
        if role == "query":
            return lambda texts: embeddings.embed_calibration(recipe, texts, query=True)
        return runs_mod.Answers(lambda texts, _runs: embeddings.embed_chunks(codex, texts, recipe=recipe))
    # a check's queries are raw: the client prefixes the instruction, as a search does
    embed = answers(recipe, query=role == "query", collection=codex, asked=False)

    def fn(texts: list[str]) -> list[list[float]]:
        vectors = embed(texts)
        try:
            guard(root, name, codex, recipe, embed.runs, role=role, key=key, log=log)
        except (runs_mod.RunRefused, runs_mod.RunUnvalidated) as e:
            raise emb.GateDeferred(
                f"inconclusive — the check did not run under a validated run: {e}") from e
        return vectors
    return fn


# ---- the worker ------------------------------------------------------------------

def applies(collection) -> bool:
    codex = getattr(collection, "codex", None)
    return codex is not None and runs_mod.applies(codex)


def _root() -> Path:
    return collections_mod.louise_root() / "collections"


def _where(collection) -> str:
    """The cache's key: the collection's PLACE, never its name (CLAUDE.md —
    two objects can share a name and point at different files)."""
    return str(runs_mod.directory(_root(), collection.name))


#: place -> (allowed, reason, fresh until, the run the verdict is about — the
#: one its look heard, or the one heard before it where the look heard none —,
#: the kept statements as they were when it was given — `_kept_stamp` —, the
#: query side: its run, or (QUERY_UNSETTLED, when, the run heard then, failures before),
#: whether the look settled it (False: the encoder could not be asked, the gate deferred),
#: how many unsettled looks in a row before this one, for that run (its backoff))
_verdicts: dict[str, tuple[bool, str, float, str | None, tuple, Any, bool, int, tuple]] = {}


def _kept_stamp(collection) -> tuple:
    """The collection's kept statements as the filesystem has them: (name,
    size, mtime_ns) of each. A statement written since a verdict (the gate
    run from the command line) is a reason to look again at once — to
    re-check it and tell the web — not after PASS_TTL_S. One small
    directory, read per round: a handful of entries, one per run and role."""
    try:
        with os.scandir(_where(collection)) as it:
            return tuple(sorted((e.name, e.stat().st_size, e.stat().st_mtime_ns)
                                for e in it if e.name.endswith(".json")))
    except OSError:
        return ()
#: (endpoint, model) -> the lock of whoever is looking at that model now (`_flights`)
_looking: dict[str, threading.Lock] = {}
#: place -> the collection it last stood aside for (logged once per episode)
_aside_said: dict[str, str] = {}
_guard = threading.Lock()


#: (endpoint URL, role) -> the run its last answer named. Keyed on the
#: ENDPOINT, never a collection's name: every collection that reaches a URL
#: meets the same run, so a run relaunched under one of them is seen by all at
#: once (03 §3.6: "every collection of that space on the peer goes with it").
_answering: dict[tuple[tuple[str, str], str], str] = {}
#: (endpoint, role, run) whose statement a search has read for its load
#: options (`check_query`, unenforced): once a run in this process
_noted: set[tuple[tuple[str, str], str, str]] = set()


def heard(recipe, answered: set, *, role: str = "document") -> None:
    """Remember which run this endpoint's answers named — and TELL THE OTHER
    PROCESSES when it is news (`_tell`): a run a question heard first is
    gated by the worker, which never asks a model it has nothing to embed
    with (the module's "WHO HEARS A RUN")."""
    named = [r for r in answered if r]
    if not named:
        return
    key = (_who(recipe, role == "query"), role)
    run = sorted(named)[-1]
    # bound to a process only when the answer can only be that process's: ONE
    # run in it and no answer that named none (`answered` as it came: an
    # answer naming no run may be the other process's), heard from a process
    # this process has known for `BIND_AFTER_S` — an answer of the process
    # before could not still be on its way (the second read: a slice answered
    # by two runs, an old process's answer read after the listing moved on)
    proc = _process_of(key) if len(set(answered)) == 1 else None
    said = _shared().get(_heard_key(key)) or {}
    # NEWS: another run, or a binding where there was none or another. A
    # process that cannot bind (yet) never ERASES a binding another made for
    # the same run (the third read: the web and the worker unbound and bound
    # it in turn, and every restart of either unbound it for good)
    rebind = proc is not None and said.get("proc") != proc
    news = _answering.get(key) != run or said.get("run") != run or rebind
    now = time.time()
    _answering[key] = run
    _answering_at[key] = now
    if news:
        _tell(key, run, now, proc)


#: how long this process must have known a backend process before a run it
#: hears is bound to it. What it must exceed is the gap between an answer and
#: its `heard()`, never a request's length: a binding is wrong only if EVERY
#: answer in the set came from the process before, i.e. the last of them
#: before this process first saw the new one. Every caller hears right after
#: its last answer: its receipts (a 10 s timeout a phase), a pin's touch (a
#: file lock) — seconds, not a bound (the fourth read: a frozen process is
#: not bounded at all). Two minutes is a margin over what is seen, and a
#: wrong binding also needs another env and an eviction before anyone hears
#: the new process; a model loaded for a burst of questions is bound in it
BIND_AFTER_S = 120.0


def _process_of(key: tuple[tuple[str, str], str]) -> list | None:
    """The backend process that answers `key` — [pid, started_at] as the
    runner's listing names it, read by this process (no request) — once this
    process has known it `BIND_AFTER_S`; None otherwise, or where the runner
    names none. A heard run is BOUND to it."""
    try:
        from . import model_load
        (endpoint, model), _role = key
        got = model_load.known_process(endpoint, model)
    except Exception:                                   # noqa: BLE001
        return None
    if got is None:
        return None
    proc, first_seen = got
    return list(proc) if time.monotonic() - first_seen >= room_timings.get("park_bind_after_s") else None


# ---- WHO HEARS A RUN (2026-11-26) ---------------------------------------------------
#
# `_answering` is this process's own. Until this day it was the only record:
# the WEB heard a model's new run from a question's answer, and the WORKER —
# which gates — heard a run only from its own embed stage. München, bge-m3
# restarted with another env (its three parking lines): one question
# answered from run 0211…, and four minutes later the worker had said
# nothing — wikipedia had nothing to embed, `_settle_the_run` read the
# worker's own record (the old run, validated) and looked no further. "Gated
# at once, whether or not it has anything to embed" (03 §3.3) held only for
# a run the worker itself heard. On a node that withholds, the vector leg
# would have waited for a gate that never came.
#
# So what any process hears is written where every process reads it:
# `state/heard.json`, beside the worker's re-check record — per (endpoint,
# model, role) the run and when, replaced under a file lock, read again when
# the file changes. `answering` takes the later of what this process heard
# and what another told.

HEARD_KIND = "louise-heard"
#: how long a process waits for the record's lock before it leaves the news
#: untold (the next answer tells it): a search waits on it only for news
HEARD_WAIT_S = 0.5
_answering_at: dict[tuple[tuple[str, str], str], float] = {}
_heard_read: dict[str, tuple[tuple[int, int, int], dict[str, dict[str, Any]]]] = {}


def heard_path() -> Path:
    return collections_mod.louise_root() / "state" / "heard.json"


def _heard_key(key: tuple[tuple[str, str], str]) -> str:
    (endpoint, model), role = key
    return f"{endpoint}\n{model}\n{role}"


def _read_heard(path: Path) -> dict[str, dict[str, Any]]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        rows = doc.get("heard") if doc.get("kind") == HEARD_KIND else None
    except (OSError, ValueError, AttributeError):
        return {}
    return {k: v for k, v in (rows or {}).items()
            if isinstance(v, dict) and isinstance(v.get("run"), str) and isinstance(v.get("at"), (int, float))}


def _shared() -> dict[str, dict[str, Any]]:
    """What every process has told, read again when the file changes (keyed
    on its path, CLAUDE.md). One stat a call — and a read too within two
    seconds of a write; {} where there is no record."""
    path = heard_path()
    try:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return {}
    cached = _heard_read.get(str(path))
    # A STAMP MADE IN THE LAST TWO SECONDS IS NOT TRUSTED (git's "racy" index
    # rule): two writes of the same size within one tick of a coarse clock
    # leave the same stamp, and the second would never be read
    racy = time.time() - st.st_mtime_ns / 1e9 < 2.0
    if cached is None or cached[0] != stamp or racy:
        cached = _heard_read[str(path)] = (stamp, _read_heard(path))
    return cached[1]


def _tell(key: tuple[tuple[str, str], str], run: str, at: float, proc: list | None = None) -> None:
    """Write `run` — and the backend process it was heard from, where bound —
    as the last heard for `key`, unless the record says it already. Never
    raises and waits at most `HEARD_WAIT_S`, and only for news: untold news
    is told by the next answer."""
    import fcntl
    path = heard_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_name(path.name + ".lock"), "a+b") as lock:
            deadline = time.monotonic() + HEARD_WAIT_S
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        return
                    time.sleep(0.01)
            try:
                rows = _read_heard(path)
                k = _heard_key(key)
                row = rows.get(k) or {}
                if proc is None and row.get("run") == run:
                    proc = row.get("proc")   # a binding for this run is kept, as read UNDER the lock
                if row.get("run") == run and row.get("proc") == proc:
                    return
                rows[k] = {"run": run, "at": round(at, 3), "proc": proc}
                tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                try:
                    tmp.write_text(json.dumps({"kind": HEARD_KIND, "heard": rows}, sort_keys=True),
                                   encoding="utf-8")
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError:
        pass


def _last_heard(key: tuple[tuple[str, str], str]) -> str | None:
    """The run last heard for `key` by ANY process: this one's own, unless
    another told a different one later."""
    said = _shared().get(_heard_key(key))
    if said is not None and said["run"] != _answering.get(key) \
            and float(said["at"]) > _answering_at.get(key, 0.0):
        _answering[key] = said["run"]
        _answering_at[key] = float(said["at"])
    return _answering.get(key)


def _note_options(recipe, answered: set, known: dict[str, dict[str, Any]], *,
                  role: str = "document") -> None:
    """The load options of the runs that answered, from their own validated
    statements (`engine.options`), noted for the model that answered: where
    `/system` lists none — the node's LocalAI — they are how a request learns
    that its model creates its context per request and takes a keep
    (model_load.note_run_options; app/rage/keep.py)."""
    from . import model_load
    url, model = _who(recipe, role == "query")
    for run_id in sorted(r for r in answered if r):
        engine = (known.get(run_id) or {}).get("engine")
        if isinstance(engine, dict):
            model_load.note_run_options(url, model, engine.get("options"))


#: how long the worker's beat waits for VeGa's counts, at most (`engine_counts`)
COUNTS_TIMEOUT_S = 2.0


def engine_counts(get=httpx.get) -> dict[tuple[str, str], dict[str, Any]]:
    """(endpoint, model) -> the VeGa wrapper's count for the run that
    endpoint's answers last named, since its load (`GET <VEGA_URL>/vega/keeps`,
    docs/notes/vega.md §2): the engine's own word on the contexts it created,
    for RAGE to set its keeps against (app/rage/keep.py `observe`). {} where
    there is nothing to read — no VEGA_URL, no run heard yet, VeGa away or
    older: a reading is skipped, never an error (CLAUDE.md: deferral is not
    failure), and bounded (`COUNTS_TIMEOUT_S`)."""
    heard_runs = {who: run_id for (who, _role), run_id in list(_answering.items()) if run_id}
    if not config.VEGA_URL or not heard_runs:
        return {}
    try:
        r = get(f"{config.VEGA_URL}/vega/keeps", timeout=COUNTS_TIMEOUT_S)
        r.raise_for_status()
        rows = r.json().get("runs")
    except (httpx.HTTPError, ValueError, AttributeError):
        return {}
    by_run = {row.get("run_id"): row for row in rows or () if isinstance(row, dict)}
    return {who: by_run[run_id] for who, run_id in heard_runs.items() if run_id in by_run}


def answering(collection) -> dict[str, str | None]:
    """role -> the run this collection's encoder last stated, as far as ANY
    process of the node has heard (`_last_heard`: the web hears a new run
    from a question, the worker from its embed stage — and the worker gates).
    Empty for a collection older than version 3."""
    if not applies(collection):
        return {}
    try:
        recipe = collections_mod.recipe_for(collection)
    except Exception:                                   # noqa: BLE001
        return {}
    # the text sides: a figure run is heard and gated by the figure stage,
    # whose model is a load of its own (docs/notes/figure-embeddings.md D8)
    return {role: _last_heard((_who(recipe, role == "query"), role))
            for role in (emb.DOCUMENT, emb.QUERY)}


def _models(collection) -> list[tuple[str, str]]:
    """Every (endpoint, model) a look at this collection may gate: its
    document side, and its query side where the space has a query encoder."""
    try:
        recipe = collections_mod.recipe_for(collection)
    except Exception:                                   # noqa: BLE001
        return [(_where(collection), "")]
    out = [_who(recipe, False)]
    query = getattr(getattr(getattr(collection.codex, "space", None), "query", None),
                    "encoder", None)
    if query is not None and _who(recipe, True) not in out:
        out.append(_who(recipe, True))
    return out


def _flight(collection) -> str:
    """What ONE gate at a time means: one per encoder MODEL (its endpoint and
    the model the request names), whatever space asks. Two collections of a
    space that reach one encoder meet the same run, and the second finds the
    first's statement instead of gating it again. This is the document side's
    key; `_flights` adds the query side's.

    NOT ONE PER SPACE (the node, 2026-11-11): wikidata and normattiva-nemo,
    two spaces on one Nemotron, gated it at once after an engine switch; each
    fresh-context pass saw the other's requests (61 and 66 calls answered for
    32 asked), both deferred, and both verdicts expired together to gate side
    by side again. The gate's passes — fresh loads, fresh contexts — measure
    the model alone, so a second space on it waits for the round, and a
    collection already validated on it stands aside while the gate runs
    (`gating_elsewhere`)."""
    url, model = _models(collection)[0]
    return f"{url} {model}"


def _flights_query(collection) -> str | None:
    """The query side's key in `_flights`, where the space has a query encoder
    of its own; None otherwise."""
    models = _models(collection)
    return f"{models[1][0]} {models[1][1]}" if len(models) > 1 else None


def _flights(collection) -> list[str]:
    """Every model a look at this collection may gate, in one order for all
    callers (sorted), each taken without waiting (`embed_allowed`)."""
    return sorted({f"{url} {model}" for url, model in _models(collection)})


# ---- a context that did not reproduce its canary: the run goes back to the gate ----
#
# Operator, 2026-11-11: "Wire the canary failure to the gate before deployment"
# (docs/notes/idle-context-brief.md §10 "The canary"). An engine loaded with
# `context_on_demand` holds every context it creates to the output its load's
# context gave for a fixed input, and discards one that does not reproduce it.
# The request is deferred; but the failure is the engine's own word that it
# does not reproduce itself on a new context, which is what a run FAILS for
# (invariant 12). So the run stops being relied on at once, and its kept
# statement is set aside as a failed re-check's is (`runs.set_aside`): the
# gate runs against it from scratch — its 300 counted fresh contexts among
# the rest — and the run contributes again only if it passes.

#: (endpoint, model) -> the times its engine was seen, in this process, to
#: discard a context that did not reproduce its canary: by the request that
#: was refused (embeddings._endpoint_error) and, for every other caller's, by
#: the worker's beat from the engine's own count (worker_publish._read_engine_counts).
#: ONE DISCARD IS ONE FAILURE, WHOEVER SAW IT (`canary_failed`): the refused
#: request counts it at once, and the engine's count, read up to thirty
#: seconds later, CONFIRMS it instead of counting it again.
_canary: dict[tuple[str, str], int] = {}
#: (endpoint, model) -> when (monotonic) each failure a refused request
#: counted was seen, until the engine's own count has shown it
_canary_unconfirmed: dict[tuple[str, str], list[float]] = {}
#: how long a request's failure waits for the engine's count to show it:
#: three readings (worker_publish.KEEPS_READ_INTERVAL_S). Past it the count was not
#: read, or showed it first; either way nothing later is taken for it
CANARY_CONFIRM_S = 90.0
#: (the collection's place, role) -> `_canary`'s count when its run was last
#: gated from scratch: failures seen since are what makes it suspect
_canary_gated: dict[tuple[str, str], int] = {}
#: (place, role) -> `_canary`'s count the run's history was last written for:
#: a gate that is deferred and asked again is the same episode, written once
_canary_recorded: dict[tuple[str, str], int] = {}
_canary_lock = threading.Lock()


def canary_failed(url: str, model: str | None, *, by_engine: int = 0) -> None:
    """The engine that answers as `model` at `url` discarded a context that
    did not reproduce its canary. A count and nothing else: whoever reads it
    (`check_write`, `embed_allowed`) acts. Safe from any thread and process;
    only the worker gates.

    `by_engine`: how many discards the engine's own count newly shows (the
    worker's beat); 0, a request that was refused saw one.

    ONE DISCARD, ONE FAILURE (2026-11-25, gutenberg on the node: one context
    discarded by the engine's count, and the run's history written twice in
    fifteen seconds — "A REPEAT: time 2 for this run" — because the refused
    request counted it and the beat's reading of the engine's count counted
    it again). Worse than the wording: counted after a gate that had already
    passed, the second count made the run suspect again for the same
    discard. So the request counts at once — the run stops being relied on
    that second — and the engine's count confirms what requests have seen
    before it counts anything of its own.

    NEVER FEWER THAN HAPPENED: a failure the engine shows that no request of
    this process saw (a reader's query from the web) is counted; a request's
    failure the engine's count does not show within CANARY_CONFIRM_S stops
    waiting, so no later discard is taken for it. The one race left counts
    one too many (the beat reads the engine's count before the refused
    request's error is handled): a gate run once for nothing, never a
    failure missed."""
    key = (url, model or "")
    now = time.monotonic()
    with _canary_lock:
        waiting = [t for t in _canary_unconfirmed.get(key, []) if now - t < CANARY_CONFIRM_S]
        if by_engine <= 0:
            _canary[key] = _canary.get(key, 0) + 1
            waiting.append(now)
        else:
            confirmed = min(len(waiting), by_engine)
            del waiting[:confirmed]
            if by_engine > confirmed:
                _canary[key] = _canary.get(key, 0) + by_engine - confirmed
        _canary_unconfirmed[key] = waiting


def _suspect(collection, role: str = "document") -> bool:
    """Whether the run that answers this collection's `role` side had a canary
    failure it has not been gated from scratch for."""
    if not _canary:                                     # the common case: one lookup
        return False
    try:
        who = _who(collections_mod.recipe_for(collection), role == "query")
    except Exception:                                   # noqa: BLE001
        return False
    return _canary.get(who, 0) > _canary_gated.get((_where(collection), role), 0)


def _canary_counts(collection) -> tuple[int, int]:
    """The canary failures seen so far of the runs this collection's document
    and query sides reach — kept in a verdict, so that only a NEW one sends a
    verdict back (`_suspect_since`)."""
    if not _canary:
        return (0, 0)
    try:
        recipe = collections_mod.recipe_for(collection)
    except Exception:                                   # noqa: BLE001
        return (0, 0)
    return (_canary.get(_who(recipe, False), 0), _canary.get(_who(recipe, True), 0))


def _suspect_since(collection, cached, role: str = "document") -> bool:
    """Is the run of `role` suspect (`_suspect`) by a canary failure the
    verdict `cached` did not see? A look that could not finish its re-gate
    stored what it saw: looked at again only when it expires, not at every
    step (the ninth read, run: twenty steps, twenty probes of each side, for a
    re-gate the card had no room for). The run stays suspect meanwhile, and
    `check_write` refuses what it would write."""
    if not _suspect(collection, role):
        return False
    seen = cached[8] if cached is not None and len(cached) > 8 else None
    if not seen:
        return True
    i = 1 if role == "query" else 0
    return _canary_counts(collection)[i] > seen[i]


def _send_back(collection, run_id: str, role: str,
               log: Callable[[str], None] | None) -> None:
    """Set aside what this peer keeps for the suspect run in this space, and
    forget that it was ever re-checked: the caller gates it from scratch."""
    codex = collection.codex
    moved = runs_mod.set_aside(_root(), collection.name, codex, run_id, role)
    for entry in [e for e in _rechecked if e[:3] == (codex.space_id, role, run_id)]:
        _rechecked.discard(entry)
    # THE RUN'S HISTORY, kept across restarts and across a gate that passes
    # again (runs.record_canary): a second failure of the same run is a repeat
    key = (_where(collection), role)
    try:
        seen = _canary.get(_who(collections_mod.recipe_for(collection), role == "query"), 0)
    except Exception:                                   # noqa: BLE001
        seen = 0
    # SAID ONCE AN EPISODE, as it is written once: a gate that is deferred (no
    # room on the card for its own load) is asked again every few seconds, and
    # each asking used to write this error again — fifty lines in three
    # minutes for one discarded context, and two more an hour later when the
    # gate finally ran (gutenberg, 2026-11-25). The deferral has its own line
    new = seen > _canary_recorded.get(key, 0)
    if new:
        history = runs_mod.record_canary(_root(), collection.name, role, run_id, _now())
        _canary_recorded[key] = seen
    else:
        history = runs_mod.canary_history(_root(), collection.name, role, run_id)
    if log is not None and new:
        repeat = "" if len(history) < 2 else (
            f" — A REPEAT: time {len(history)} for this run (before: "
            f"{', '.join(history[:-1][-3:])})")
        log(f"CANARY — a context of {role} run {run_id[:23]}… did not reproduce its canary"
            f"{repeat}: the engine does not reproduce itself on a new context (invariant "
            f"12). Its kept statement is set aside ({[p.name for p in moved] or 'none was kept'}) "
            f"and the run is gated from scratch before anything more is written by it")


def _canary_note(collection, run_id: str, role: str = "document") -> str:
    """What a verdict about a run says of its canary history, '' for a run
    that has none: a pass does not erase it."""
    history = runs_mod.canary_history(_root(), collection.name, role, run_id)
    if not history:
        return ""
    return (f" — gated again after {len(history)} canary failure(s) of this run, the last "
            f"{history[-1]}")


def _gated_again(collection, role: str = "document") -> None:
    """The gate has run against the suspect run and its statement — pass or
    fail — is kept: what was seen until now is answered for."""
    try:
        who = _who(collections_mod.recipe_for(collection), role == "query")
    except Exception:                                   # noqa: BLE001
        return
    with _canary_lock:
        _canary_gated[(_where(collection), role)] = _canary.get(who, 0)


def reset_cache() -> None:
    _verdicts.clear()
    with _guard:
        _retired.clear()
    _answering.clear()
    _answering_at.clear()
    _heard_read.clear()
    _canary.clear()
    _canary_unconfirmed.clear()
    _canary_gated.clear()
    _canary_recorded.clear()
    _noted.clear()
    _rechecked.clear()
    _told_foreign.clear()
    _me.clear()
    _publishing.clear()
    _entries.clear()
    _record_read.clear()
    _aside_said.clear()
    with _slow_lock:
        _slow.clear()
        _gate_slow.clear()


def check_write(collection, recipe, answered: set) -> None:
    """THE WORKER, before a write (`embeddings._rows_for`): may vectors from
    these answers be stored? A lookup; the gate never runs here.

    It raises `RunUnvalidated` or `RunRefused`. Both DEFER the document — it
    is untouched, keeps no error, and stays selectable — because neither is
    the document's fault (`worker_deferrals.transient_failure`). And the verdict is
    forgotten, so the stage's next `embed_allowed` asks the endpoint again
    and gates the new run at once, or pauses with the reason."""
    if not applies(collection):
        return
    heard(recipe, answered)
    codex = collection.codex
    try:
        if _suspect(collection):
            # a context of this run did not reproduce its canary: its kept
            # statement is not relied on until the stage has gated it again
            run_id = sorted(r for r in answered if r)[-1] if any(answered) else ""
            raise runs_mod.RunUnvalidated(
                f"{collection.name}: a context of the run that answers did not reproduce its "
                f"canary; nothing is written until the run has been gated again", run_id)
        runs_mod.check(_root(), collection.name, codex, answered, signer=signer(),
                       role="document", batched=batched(recipe), contributes=contributing(recipe),
                           parks=parks_now(recipe))
        # A KEPT STATEMENT NOT YET RE-CHECKED IN THIS PROCESS is not relied
        # on: a deferral, and the stage's next `embed_allowed` re-checks it
        # this collection's own statements first — one cached listing; the
        # space's other collections only for a run it holds none for (a
        # borrowed statement is copied in, so that happens once)
        kept = runs_mod.statements(_root(), collection.name, codex, "document", signer=signer())
        if any(r and r not in kept for r in answered):
            kept = runs_mod.statements_for_space(_root(), collection.name, codex, "document",
                                                 signer=signer())
        for run_id in sorted(r for r in answered if r):
            if run_id not in kept or not rechecked(codex, "document", run_id, kept[run_id]):
                raise runs_mod.RunUnvalidated(
                    f"{collection.name}: run {run_id[:23]}… has a kept statement not "
                    f"yet re-checked since this process started; nothing is written "
                    f"until it is", run_id)
        _note_options(recipe, answered, kept)
    except (runs_mod.RunUnvalidated, runs_mod.RunRefused):
        _verdicts.pop(_where(collection), None)
        raise


def forget(collection) -> None:
    """An answer refused before its run could be checked — VeGa's receipt
    did not fit it (`embeddings.ReceiptRefused`): the verdict is forgotten as
    `check_write` forgets one, so the stage's next `embed_allowed` asks the
    endpoint again, and pauses with the refusal as its reason if it refuses
    again."""
    if applies(collection):
        _verdicts.pop(_where(collection), None)


def check_query(collection, recipe, answered: set) -> None:
    """A SEARCH, before the query vector is used (03 §3.3, searching): "a run
    not yet tested answers no query … an answer that names such a run is
    discarded"; a run that FAILED withholds the vector leg, and the text leg
    goes on. It raises `RunUnvalidated`; `retrieval.search` degrades to the
    text leg and says so.

    An endpoint that states no run is searched with (03 §3.3). And while the
    node only REPORTS quarantine (`copy_state.enforced`), this remembers who
    answered and withholds nothing."""
    if not applies(collection):
        return
    codex = collection.codex
    role = "query" if codex.space.query.encoder is not None else "document"
    heard(recipe, answered, role=role)
    from ..hold import copy_state
    if not copy_state.enforced():
        # nothing withheld; a run's load options are still read from its
        # statement, ONCE a run in this process (the search's own keep)
        fresh = {r for r in answered if r and (_who(recipe, role == "query"), role, r) not in _noted}
        if fresh:
            try:
                known = copy_state.space_statements(_root(), collection.name, codex, role)
            except Exception:                           # noqa: BLE001 — telemetry-grade: a keep, not a verdict
                return
            _noted.update((_who(recipe, role == "query"), role, r) for r in fresh if r in known)
            _note_options(recipe, fresh, known, role=role)
        return
    known = copy_state.space_statements(_root(), collection.name, codex, role)   # this node's key only
    for run_id in sorted(r for r in answered if r):
        body = known.get(run_id)
        if body is None:
            raise runs_mod.RunUnvalidated(
                f"{collection.name}: the {role} encoder answered from run "
                f"{run_id[:23]}…, which this peer has not tested: the answer is "
                f"discarded and the vector leg waits for the gate, which runs at once "
                f"(03 §3.3)", run_id)
        if not runs_mod.passing(body, codex):
            raise runs_mod.RunUnvalidated(
                f"{collection.name}: the {role} encoder's run {run_id[:23]}… FAILED the "
                f"gate for this space: the vector leg is withheld and the text leg goes "
                f"on (03 §3.3)", run_id, failed=True)
        if not (rechecked(codex, role, run_id, body)
                or worker_rechecked(codex, role, run_id, body)):
            raise runs_mod.RunUnvalidated(
                f"{collection.name}: the {role} encoder's run {run_id[:23]}… has a kept "
                f"statement the worker has not re-checked since it started: the vector "
                f"leg waits for that re-check, and the text leg goes on", run_id)
    _note_options(recipe, answered, known, role=role)


def _look(collection, stop: Callable[[], bool] | None,
          log: Callable[[str], None]) -> tuple[bool, str, str | None, bool]:
    """Ask the endpoint which run answers, and settle it: (may it embed, why,
    the run that answered, whether the look SETTLED it — False where the
    encoder could not be asked or the gate deferred). Never raises."""
    name, codex = collection.name, collection.codex
    run_id = None
    recipe = None
    try:
        recipe = collections_mod.recipe_for(collection)
        run_id = answering_run(recipe, probe_item=probe_for(codex))
        heard(recipe, {run_id})
        who = signer()
        suspect = _suspect(collection)
        if suspect:
            _send_back(collection, run_id, "document", log)
        try:
            runs_mod.check(_root(), name, codex, {run_id}, signer=who,
                           batched=batched(recipe), contributes=contributing(recipe),
                           parks=parks_now(recipe))
            _foreign(_root(), name, "document", log)
            if not recheck(_root(), name, codex, recipe, run_id, stop=stop, log=log):
                log(_told(validate(_root(), name, codex, recipe, stop=stop)))
                runs_mod.check(_root(), name, codex, {run_id}, signer=who,
                               batched=batched(recipe), contributes=contributing(recipe),
                           parks=parks_now(recipe))
        except runs_mod.RunUnvalidated as e:
            if e.failed:
                if suspect:
                    _gated_again(collection)    # it was gated, and failed: kept so
                raise
            _foreign(_root(), name, "document", log)
            log(f"run {run_id[:23]}… is {'gated again' if suspect else 'new to this peer'}; "
                f"running the gate against it")
            told = _told(validate(_root(), name, codex, recipe, stop=stop))
            if suspect:
                _gated_again(collection)        # pass or fail, its statement is kept
            log(told)
            runs_mod.check(_root(), name, codex, {run_id}, signer=who,
                           batched=batched(recipe), contributes=contributing(recipe),
                           parks=parks_now(recipe))
        return True, (f"run {run_id[:23]}… is validated for this space"
                      + _canary_note(collection, run_id)), run_id, True
    except (runs_mod.RunRefused, runs_mod.RunUnvalidated, emb.GateError) as e:
        # a refused RECEIPT refuses one answer, not the run: not settled (the
        # seventh read), as a deferred gate is not
        _look_state.timed_out = _timed_out(e)
        # ...and a deferred gate is a WAIT, said as one: never an error (CLAUDE.md,
        # "Deferral is not failure"; the node, 2026-11-27)
        _look_state.gate_deferred = isinstance(e, emb.GateDeferred)
        settled = not isinstance(e, (emb.GateDeferred, embeddings.ReceiptRefused))
        # ...and one that waited for a person's question is that wait (a verdict
        # the gate reached is not, whatever it met on its way)
        _look_state.person = not settled and for_a_person(e)
        return False, str(e), run_id, settled
    except Exception as e:                              # noqa: BLE001
        # the endpoint away: a deferral, retried — less often each time it
        # fails again (`embed_allowed`'s backoff); nothing is flagged, and it is
        # SAID as a wait (2026-12-04, live: "embedding PAUSED: the encoder could
        # not be asked: EndpointBusy …" at error, on every Nemotron collection,
        # read as a verdict that needed a restart while it was retried every 5 min)
        _look_state.timed_out = _timed_out(e)
        if for_a_person(e):
            # NOT THE ENCODER: its request stood aside for a person's query
            # (`for_a_person`) — a wait for the gate, said as one
            _look_state.person = _look_state.gate_deferred = True
            return False, str(e), run_id, False
        # ...where it is one: busy, timed out, unreachable. A wrong endpoint
        # (a 404, a model it does not serve) stays PAUSED, as the worker's own
        # endpoint pause says it (`worker_deferrals._pause_embedding`)
        _look_state.encoder_away = (
            isinstance(e, (embeddings.EndpointBusy, ConnectionError, TimeoutError, httpx.TransportError))
            and not isinstance(e, embeddings.EndpointMisconfigured))
        return False, f"the encoder could not be asked: {type(e).__name__}: {e}", run_id, False


#: whether the last look on THIS thread ended on a request that timed out
#: (`_timed_out`): read by `embed_allowed` right after it, to tell a hung
#: encoder from one that answered and deferred (the delta read, run: a gate
#: whose first request timed out after 300 s counted as answered, and the
#: main loop was held half the time again)
_look_state = threading.local()


def _timed_out(e: BaseException | None) -> bool:
    """Is a timeout anywhere in `e`'s chain (`__cause__`, `__context__`) — an
    encoder request that waited its whole bound? Not one that STOOD ASIDE for
    a person's query its whole bound (`for_a_person`): that waited for a
    person, not for the encoder."""
    from ..rage import dispatch
    seen: set[int] = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, dispatch.StoodAside):
            return False
        if isinstance(e, (httpx.TimeoutException, TimeoutError)):
            return True
        # `raise … from None` cut the chain on purpose (the eleventh read, run:
        # VeGa's receipts read timing out, not the encoder, marked it)
        e = e.__cause__ if e.__cause__ is not None else (None if e.__suppress_context__ else e.__context__)
    return False


def for_a_person(e: BaseException | None) -> bool:
    """Did a look end because its request STOOD ASIDE for a person's query
    for its whole bound (`dispatch.StoodAside`, anywhere in `e`'s chain)? A
    WAIT FOR A PERSON (the node, 2026-12-11): normattiva-nemo-1024's look began
    inside a question at 12:18:19Z and stood aside through its 5-min linger;
    booked as a request that timed out with the encoder away and as a slow
    gate, it was put off FAIL_TTL_S more and validated at 12:28:25Z, 4 min
    43 s after the linger ended at 12:23:42Z. Such a look backs nothing off
    (`_note_look`, `_note_gate`) and is asked again PERSON_AGAIN_S later: a look
    that meets the claim still held stands aside again, which costs nothing —
    every corpus request stands aside then — and goes the moment it ends."""
    from ..rage import dispatch
    seen: set[int] = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, dispatch.StoodAside):
            return True
        e = e.__cause__ if e.__cause__ is not None else (None if e.__suppress_context__ else e.__context__)
    return False


#: how soon a look that waited for a person is asked again (`for_a_person`)
PERSON_AGAIN_S = 10.0


def _look_at_the_query_side(collection, stop: Callable[[], bool] | None,
                            log: Callable[[str], None], heard_by: list | None = None) -> str | None:
    """AN ASYMMETRIC SPACE'S QUERY ENCODER IS A RUN OF ITS OWN (03 §3.3),
    gated "at once, and by itself" like the document one: until it is tested
    the space's collections answer no query (§3.6). Nobody embeds a document
    with it, so nothing here decides whether embedding may go on — it only
    sees to it that the statement exists. Never raises. `heard_by` gets the
    run the look heard, if it heard one, even where it then fails."""
    name, codex = collection.name, collection.codex
    if codex.space.query.encoder is None:
        return None
    try:
        recipe = collections_mod.recipe_for(collection)
        run_id = answering_run(recipe, query=True)
        if heard_by is not None:
            heard_by.append(run_id)
        heard(recipe, {run_id}, role="query")
        suspect = _suspect(collection, "query")
        if suspect:
            _send_back(collection, run_id, "query", log)
        held = runs_mod.statements_for_space(_root(), name, codex, "query", signer=signer()).get(run_id)
        # A QUERY MODEL THAT PARKS NOW is held to its counted cycles as a
        # document one is (`runs.check`): no vector of it is written, and a
        # query embedded on weights that came back wrong searches a
        # coherent-looking wrong neighbourhood all the same
        # ONLY A PASSING STATEMENT is sent back for them: a failed one is not
        # made good by cycles, and gating it at every look would never end
        # (the second read of 2026-11-26: four looks, four gates)
        cycles_owed = (held is not None and runs_mod.passing(held, codex)
                       and emb.can_park(held.get("engine")) is not False and parks_now(recipe, True)
                       and not runs_mod.parks_counted(_root(), name, codex, "query", run_id, held,
                                                      signer=signer()))
        if held is not None and not cycles_owed:
            if recheck(_root(), name, codex, recipe, run_id, role="query", stop=stop,
                       log=log):
                return run_id
        log(f"query run {run_id[:23]}… is {'gated again' if suspect else 'new to this peer'}; "
            f"running the gate against it")
        told = _told(validate(_root(), name, codex, recipe, role="query", stop=stop))
        if suspect:
            _gated_again(collection, "query")
        log("query " + told)
        return run_id
    except Exception as e:                              # noqa: BLE001
        _look_state.timed_out = _timed_out(e)
        _look_state.person = for_a_person(e)
        log(f"the query side waits for a person's question: {e}" if _look_state.person
            else f"the query encoder's run could not be settled: {type(e).__name__}: {e}")
        return None


#: a verdict's query side whose look failed: (QUERY_UNSETTLED, when, the query run heard then,
#: how many looks in a row failed for that run before this one)
QUERY_UNSETTLED = "unsettled"
#: the longest a query look that keeps failing for one run is put off (`_query_settled`):
#: FAIL_TTL_S doubled at each failure in a row up to this — a probe that times out holds the
#: worker's main loop for its timeout, and at FAIL_TTL_S each it held it half the time (the
#: sixth read, run: 1,800 s hung in a simulated hour)
QUERY_FAIL_CAP_S = 1800.0
#: the document side's the same (`embed_allowed`)
FAIL_CAP_S = QUERY_FAIL_CAP_S

#: ONLY A LOOK THAT HELD ITS CALLER this long is backed off (the ninth read,
#: run): a refused connection (LocalAI restarting), a twin busy, a room short
#: cost nothing to ask again, and backed off with the hung ones they kept
#: embedding paused up to 25 min after the encoder was back. A hung probe holds
#: its caller for its timeout, and only that is worth not repeating
SLOW_LOOK_S = 30.0
#: ONE BACKOFF PER ENCODER MODEL (`_flights`' key) -> (slow looks in a row,
#: until when no collection's look asks it again): with it held per collection,
#: six collections on one hung encoder probed it six times a period on one
#: thread, 98 % of it held (the ninth read, run). Read only BEFORE A LOOK — a
#: valid verdict and the embed stage never read it — and cleared by the first
#: look that settles, or that comes back quickly
_slow: dict[str, tuple[int, float, str | None]] = {}
_slow_lock = threading.Lock()


def _look_clock() -> float:
    """How long a look took is read on this clock (its own, so a test can move it)."""
    return time.monotonic()


def _slow_until(key: str, now: float, heard: str | None = None) -> float | None:
    """Until when no look asks this encoder model again, or None — None too
    where a run other than the one heard when it was marked has been heard
    since (`heard`): some process had an answer, and the new run is gated at
    once (the tenth read, run: a verdict dropped by `check_write` for R2 took
    the backoff's path, and R2 waited up to 30 min for its gate)."""
    with _slow_lock:
        got = _slow.get(key)
    if got is None or got[1] <= now:
        return None
    marked = got[2] if len(got) > 2 else None
    if heard is not None and heard != marked:
        return None                     # (marked with nothing heard: anything heard came after)
    return got[1]


def _note_look(key: str, took: float, answered: bool, heard: str | None = None) -> tuple[int, float | None]:
    """A look at this encoder model ended after `took` s: (slow looks in a row,
    until when the next is put off — None where it is not). A look the encoder
    ANSWERED (it named a run, or the look settled) clears it, however long its
    gate ran (the tenth read, run: a 240 s gate that deferred backed the whole
    encoder off to 30 min); so does a quick one; a slow look the encoder never
    answered doubles it (FAIL_TTL_S, 600, 1,200, then FAIL_CAP_S). `heard`:
    the run heard before it, which a run heard since passes over."""
    with _slow_lock:
        if answered or took < SLOW_LOOK_S:
            _slow.pop(key, None)
            return 0, None
        n = _slow[key][0] + 1 if key in _slow else 1
        until = time.time() + min(FAIL_TTL_S * 2 ** min(n - 1, 3), FAIL_CAP_S)
        _slow[key] = (n, until, heard)
        return n, until


def _asymmetric(collection) -> bool:
    """Has this collection's space a query encoder of its own? Only then is a
    verdict held to a query run: a symmetric space's "query" key is its
    document model's, which another space may use as ITS query model (the
    third read: that collection would have looked again at every step)."""
    return getattr(getattr(getattr(collection.codex, "space", None), "query", None), "encoder", None) is not None


def _query_settled(kept, heard: str | None, now: float) -> bool:
    """Is a verdict's query side (`kept`, `_verdicts[...][5]`) about the query
    run last heard — or a look that failed within its bound (FAIL_TTL_S,
    doubled at each failure in a row for that run, up to QUERY_FAIL_CAP_S),
    with no other run heard since?"""
    if isinstance(kept, tuple) and kept and kept[0] == QUERY_UNSETTLED:
        n = min(int(kept[3]) if len(kept) > 3 else 0, 3)          # 300, 600, 1,200, then the cap
        bound = min(FAIL_TTL_S * 2 ** n, QUERY_FAIL_CAP_S)
        return now - kept[1] < bound and (heard is None or heard == kept[2])
    return heard is None or kept == heard


#: ONE GATE'S BACKOFF — (encoder model, space, run) -> (slow looks in a row,
#: until when): where a look's probe was answered but the look then held its
#: caller (its gate ran 30 s or more and did not settle — a request timed out,
#: or it deferred late). Every collection of that space shares the one gate, and
#: no other is held (the twelfth read, run: kept in a verdict's expiry only, a
#: query side's shorter bound let the document gate through every 600 s, 50 %
#: of the main loop for one collection, 91 % for two; per collection, six
#: siblings of one space hung six times a period). Read before a look, like
#: the encoder's mark; cleared by a look of that gate that settles
_gate_slow: dict[tuple, tuple[int, float]] = {}


def _gate_key(collection, model_key: str, run_id: str | None) -> tuple | None:
    """The gate a look of `collection` runs against `run_id`: the model, the
    space, the run, and how this peer contributes (`contributing`: its batch
    and concurrency are measured by the gate's contribute pass, so two
    collections of a space that contribute differently run different gates)."""
    space = getattr(getattr(collection, "codex", None), "space_id", None)
    if not run_id or not space:
        return None
    try:
        how = contributing(collections_mod.recipe_for(collection))
    except Exception:                                   # noqa: BLE001
        how = None
    return (model_key, str(space), run_id, tuple(sorted((how or {}).items())))


def _gate_until(key, now: float) -> tuple[int, float] | None:
    if key is None:
        return None
    with _slow_lock:
        got = _gate_slow.get(key)
    return got if got is not None and got[1] > now else None


def _note_gate(key, took: float, answered_ok: bool) -> tuple[int, float] | None:
    """A look of this gate ended: settled → its backoff gone; slow and not
    settled → doubled (FAIL_TTL_S, 600, 1,200, then FAIL_CAP_S); quick and not
    settled → left as it is (a sibling's quick deferral is no news about the
    gate's hang)."""
    if key is None:
        return None
    with _slow_lock:
        if answered_ok:
            _gate_slow.pop(key, None)
            return None
        if took < SLOW_LOOK_S:
            got = _gate_slow.get(key)
            return got if got is not None and got[1] > time.time() else None
        n = _gate_slow[key][0] + 1 if key in _gate_slow else 1
        got = _gate_slow[key] = (n, time.time() + min(FAIL_TTL_S * 2 ** min(n - 1, 3), FAIL_CAP_S))
        return got


def _query_kept(collection, kept, heard: str | None, now: float) -> bool:
    """`_query_settled` — or an unsettled query side about the run heard while
    the query encoder's backoff (`_slow`) runs: kept as long as the mark, and
    no longer (the delta read, run: re-stamped from now, it outlived a mark
    cleared by an answer by its own bound, up to 28 min). Kept, the verdict is
    fresh and the document side is not probed at every step meanwhile."""
    if _query_settled(kept, heard, now):
        return True
    if not (isinstance(kept, tuple) and len(kept) > 2 and kept[0] == QUERY_UNSETTLED):
        return False
    if heard is not None and kept[2] != heard:
        return False
    q_key = _flights_query(collection)
    if q_key is None:
        return False
    # ...or while the QUERY GATE's backoff runs for that run (`_gate_slow`,
    # the thirteenth read: per collection, siblings of one space each hung it)
    return _slow_until(q_key, now, heard) is not None or \
        _gate_until(_gate_key(collection, q_key, heard or kept[2]), now) is not None


def verdict_outdated(collection) -> bool:
    """Is this process's verdict for `collection` about other runs than the
    ones last heard (any process)? The worker's idle round looks again when
    it is (`worker_publish._settle_the_run`): a run gated before, heard again after a
    restart, is re-checked there — not only a run never tested (the second
    review: three idle rounds left a kept statement unchecked while the
    web's vector leg waited for it)."""
    cached = _verdicts.get(_where(collection))
    if cached is None:
        return False
    if not cached[0] and len(cached) > 6 and not cached[6] and cached[2] <= time.time():
        # A LOOK THAT DID NOT SETTLE (the encoder could not be asked, the gate
        # deferred), its bound passed: looked at again on the idle round too —
        # a collection with nothing to embed never reaches `embed_allowed`, and
        # a tested run whose re-check was deferred once was never re-checked
        # (the sixth read, run). A run its gate REFUSED is not asked again here
        return True
    heard_now = answering(collection)
    doc = heard_now.get("document")
    return (doc is not None and cached[3] != doc) or \
        not _query_kept(collection, cached[5], heard_now.get("query") if _asymmetric(collection) else None,
                        time.time())


# ---- the look beside its caller (the node, 2026-11-27) ------------------------------
#
# gutenberg, after its refit gave it a new space: one SYMMETRIC encoder
# (vega-qwen3-embedding-4b serves the document and the query side) and a new
# run. Its document gate measured 1,984 s in the fade pass (approved-encoders.md),
# the query side's after it, and it ran INSIDE the look, on whichever worker thread looked
# first — the collection's embed producer, or the settle thread that settles
# every collection — holding it for the whole of it. Every other caller of the
# collection was let past the model's look lock by `_twin_busy` (meant for the
# OTHER collections on the shared load) and looked again: probes of the model
# beside the measurement, its document side and then its query side finding
# the twin claimed by their own sibling and deferring as "another collection's
# gate", logged as an error, every FAIL_TTL_S. SLOW_LOOK_S cuts nothing: it
# only sorts a look that held its caller 30 s for the backoff.
#
# So ONE LOOK OF A COLLECTION RUNS AT A TIME, ON A THREAD OF ITS OWN, and it is
# what `hold embedder check` is: one claim of the twin, the document side and
# then the query side in turn, no bound on the measurement but the gate's own
# (`stop` between slices). Its caller waits GATE_WAIT_S for it — below
# SLOW_LOOK_S, so a quick look answers the caller that asked, exactly as
# before — and is otherwise answered beside it (`_beside_a_look`), as every
# later caller is until it ends: no second look, no probe beside the
# measurement. The look keeps its verdict itself and says its transition on
# its own connection once its caller has gone. SIGTERM: the gate asks `stop`
# between slices and the look ends at the next one, keeping nothing
# (invariant 2); `join_gates` is the worker's bounded wait for it.
#
# STANDARD, WRITTEN DOWN (CLAUDE.md): this is single-flight (Go's
# golang.org/x/sync/singleflight: one call in flight per key, later callers
# share its result) on a plain thread and an Event. A `concurrent.futures`
# executor would carry the result as well; a dedicated one would pay when
# looks of many collections had to be bounded in number, which nothing
# measured asks for (a look is a probe, and at most one gate per model runs).

#: how long a caller waits for the look it started before it is answered
#: beside it: below SLOW_LOOK_S, so a look never holds its caller long enough
#: to be backed off for it; a quick gate still answers the look that asked
GATE_WAIT_S = 20.0
#: place -> the look of that collection running now (`embed_allowed`)
_in_flight: dict[str, "_Look"] = {}


class _Look:
    """One look of one collection, on its own thread (`_look_and_keep`). Its
    writes to the manifest go to the CALLER's connection while the caller
    waits — handed back in order, on the caller's thread, which owns it
    (SQLite is thread-affine) — and to the look's own once the caller has
    been answered beside it."""

    def __init__(self, where: str, collection) -> None:
        self.where, self.collection = where, collection
        self.lock = threading.Lock()
        self.done = threading.Event()
        #: its collection was paused, forgotten or renamed (`retire`): the look
        #: stops at the gate's next slice, keeps nothing and writes nothing
        self.retired = threading.Event()
        #: when (monotonic) the retirement's bound ends: its requests are held to it
        self.retire_by: float | None = None
        self.pending: list[tuple[Callable, tuple]] = []
        self.attached = True
        self.own_con = None
        self.allowed = False
        self.error: BaseException | None = None
        self.thread: threading.Thread | None = None
        #: when it started (epoch seconds): an idle producer says how long its
        #: look has run (`why_not`)
        self.started = time.time()

    def write(self, fn: Callable, *args) -> None:
        """`fn(con, *args)`, on the right connection; a status write never
        breaks the look. Nothing once the look is retired, and never on a
        manifest that is not there (`_existing_manifest`): `db.connect`
        would make the collection's directory again under a forget or a
        rename, and the next side's statement would land in it."""
        with self.lock:
            if _given_up(self):
                return
            if self.attached:
                self.pending.append((fn, args))
                return
            try:
                if self.own_con is None:
                    self.own_con = _existing_manifest(self.collection)
                    if self.own_con is None:
                        return
                fn(self.own_con, *args)
            except Exception as e:                      # noqa: BLE001
                log.warning("%s: a run check's status could not be written: %s: %s",
                            getattr(self.collection, "name", "?"), type(e).__name__, e)

    def run(self, body: Callable[[], bool]) -> None:
        try:
            self.allowed = body()
        except BaseException as e:                      # noqa: BLE001 — handed to the caller, or said
            self.error = e
        finally:
            with _guard:
                if _in_flight.get(self.where) is self:
                    del _in_flight[self.where]
            with self.lock:
                self.done.set()
                alone = not self.attached
                con, self.own_con = self.own_con, None
            if con is not None:
                try:
                    con.close()
                except Exception:                       # noqa: BLE001
                    pass
            if alone and self.error is not None:
                log.error("%s: the run check's look ended on %s: %s",
                          getattr(self.collection, "name", "?"), type(self.error).__name__, self.error)

    def wait(self, con, bound: float, beside: Callable[[], bool]) -> bool:
        """The caller's: the look's verdict if it ends within `bound`, else
        `beside()`. What the look wrote meanwhile is written now, on `con`."""
        self.done.wait(bound)
        with self.lock:
            for fn, args in ([] if self.retired.is_set() else self.pending):
                try:
                    fn(con, *args)
                except Exception as e:                  # noqa: BLE001
                    log.warning("%s: a run check's status could not be written: %s: %s",
                                getattr(self.collection, "name", "?"), type(e).__name__, e)
            self.pending = []
            self.attached = False
            finished = self.done.is_set()
        if not finished:
            return beside()
        if self.error is not None:
            raise self.error
        return self.allowed


def _existing_manifest(collection):
    """The collection's manifest opened to write and NEVER CREATED (`mode=rw`,
    as `text_index._rw`): None where it is not there — a collection forgotten
    or renamed under a look that outlived its retirement."""
    import sqlite3
    from ..store import db
    path = Path(collection.manifest_path)
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=30,
                              isolation_level=None, factory=db.ManifestConnection)
    except sqlite3.OperationalError:
        return None
    try:
        con.collection_name = collection.name
        db.wal(con)                   # invariant 6: every write-open of a manifest sets WAL
        con.execute("PRAGMA busy_timeout=60000")
    except BaseException:
        con.close()                   # never left open behind a failed open
        raise
    return con


def _keep_refused() -> str | None:
    """`runs.keep`'s `refuse`: why the look running on this thread may not
    keep a statement now — its collection retired meanwhile — or None."""
    look = getattr(_pass_local, "look", None)
    if look is not None and look.retired.is_set():
        return "its collection was paused, forgotten or renamed while its gate measured"
    return None


def retire(collection, timeout: float) -> bool:
    """THE COLLECTION'S RETIREMENT (`worker.retire_collection`: a pause, a
    forget, a rename): its look, if one runs, is retired — its gate stops at
    its next slice, its twin let go and its claim released, nothing kept,
    nothing written, no verdict left — and waited for, `timeout` at most.
    True when none is left. By its place, as the look is kept (`_place`)."""
    name = collection if isinstance(collection, str) else collection.name
    where = _place(_root(), name)
    with _guard:
        # A TOMBSTONE, set under the lock a look is started under: a caller
        # that read "not paused" before the pause starts no look after it (the
        # settle thread reads the pauses once a beat, the producer asks only
        # the worker's stop) — until the worker takes the collection's lock
        # again (`unretire`, from `worker._hold_locks`)
        _retired.add(where)
        look = _in_flight.get(where)
    if look is None:
        return True
    by = time.monotonic() + max(0.0, timeout)
    look.retire_by = min(by, look.retire_by) if look.retire_by is not None else by
    look.retired.set()
    t = look.thread
    if t is None or t.ident is None or t is threading.current_thread():
        return False
    t.join(max(0.0, timeout))
    return not t.is_alive()


#: the places retired since the worker last took their lock (`retire`)
_retired: set[str] = set()


def unretire(collection) -> None:
    """The worker runs the collection again (`worker._hold_locks` took its
    lock): its looks may start."""
    name = collection if isinstance(collection, str) else collection.name
    with _guard:
        _retired.discard(_place(_root(), name))


#: THE NODE'S MODE HOLDS EVERY LOOK (`node pause`, seed-only, download only:
#: nothing embeds): the worker says so here (`hold_looks_while`). None starts,
#: and one running is stopped at its gate's next slice as a retired one is
_node_holds: Callable[[], bool] = lambda: False


def hold_looks_while(holds: Callable[[], bool]) -> None:
    global _node_holds
    _node_holds = holds


def _held() -> bool:
    try:
        return bool(_node_holds())
    except Exception:   # noqa: BLE001 — unread: nothing held
        return False


def _request_timeout(timeout: float) -> float:
    """An encoder request's bound: `timeout`, or — for the look on this thread
    once its collection was retired — what is left of the retirement's bound
    (at least a second: the client takes no bound of zero). The request in
    flight at the retirement keeps its own; the next one is held to this."""
    look = getattr(_pass_local, "look", None)
    by = getattr(look, "retire_by", None) if look is not None else None
    if by is None:
        return timeout
    return max(1.0, min(float(timeout), by - time.monotonic()))


def _set_gate_state(con, value: str) -> None:
    from ..verify import backend_gate
    from ..store import db
    try:
        db.set_control(con, backend_gate.GATE_STATE_KEY, value)
    except Exception:                                   # noqa: BLE001
        pass        # a status write must never break the gate


def _beside_a_look(collection, cached, now_answering: str | None, stamp: tuple | None = None) -> bool:
    """A look of this collection runs now on its own thread — its gate,
    perhaps for half an hour: this caller does not look again. It is answered
    from the verdict there was: one that let the run heard embed stays so
    (every answer is still checked before its write, invariant 1) — but not
    while the look measures on the SHARED load, which a gate measures alone;
    anything else waits for the look's verdict, which the look keeps."""
    if cached is None or not cached[0]:
        return False
    if now_answering is not None and cached[3] != now_answering:
        return False
    if _suspect_since(collection, cached):
        return False            # a context of the run failed its canary: the look gates it again
    if (stamp if stamp is not None else _kept_stamp(collection)) != cached[4]:
        return False            # the statements changed since (one set aside): the look gates again
    where = _where(collection)
    with _gating_lock:
        if any(held[0] == where for held in _gating.values()):
            return False
    return True


def gate_running(collection) -> bool:
    """Is a look of `collection` (its gate, perhaps) running now?"""
    with _guard:
        return _where(collection) in _in_flight


def join_gates(timeout: float) -> bool:
    """THE WORKER'S STOP: wait, `timeout` at most, for the looks running now
    to end. Their `stop` is the worker's, which the gate asks between slices:
    each ends at its next slice, keeping nothing, its twin let go and its
    claim released (invariant 2). True when none is left."""
    deadline = time.monotonic() + max(0.0, timeout)
    with _guard:
        threads = [lk.thread for lk in _in_flight.values()
                   if lk.thread is not None and lk.thread.ident is not None]   # started
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    return not any(t.is_alive() for t in threads)


#: WHY `embed_allowed` LAST SAID NO, for its caller's thread (2026-12-04,
#: live: after a restart every producer slept at "no work" for nine minutes,
#: the card at 6 W, and nothing said which of this function's refusals held
#: them — four of them log nothing, by design, since they repeat every round).
#: The worker's producer reads it (`why_not`) and says it once per change.
_why_local = threading.local()


def why_not() -> str | None:
    """The reason the calling thread's last `embed_allowed` answered False,
    in words; None after a True, or where it gave none."""
    return getattr(_why_local, "why", None)


def _no(why: str) -> bool:
    _why_local.why = why
    return False


def _look_running(where: str, flying: _Look | None = None) -> str:
    look = flying if flying is not None else _in_flight.get(where)
    if look is None:
        return "its look has just ended: the next round reads its verdict"
    since = time.strftime("%H:%M:%SZ", time.gmtime(look.started))
    return (f"a look of this collection runs since {since}: "
            f"it embeds once that look gives its verdict")


def _holder_of(key: str) -> str:
    """Which collection's look holds model `key`, as far as this process knows."""
    with _guard:
        looks = list(_in_flight.values())
    for look in looks:
        try:
            mine = key in _flights(look.collection)
        except Exception:                               # noqa: BLE001 — a reason, never a fault
            mine = False
        if mine:
            since = time.strftime("%H:%M:%SZ", time.gmtime(look.started))
            return f"the look of {getattr(look.collection, 'name', '?')} (since {since})"
    return "a gate outside the worker's looks (a manual check, or a twin's claim)"


def embed_allowed(con, collection, *, stop: Callable[[], bool] | None = None) -> bool:
    """THE WORKER, before the embed stage of a version-3 collection. Cached,
    logs its transitions where the backend gate logs its own, never raises."""
    from ..store import db

    where = _where(collection)
    _why_local.why = None
    # RETIRED (paused, forgotten, renamed) and not taken again, or a node whose
    # mode embeds nothing: no look starts, no probe is sent
    if where in _retired:
        return _no("retired (paused, forgotten or renamed) and not taken again")
    if _held():
        return _no("the node's mode embeds nothing now")
    # ANOTHER COLLECTION'S GATE RUNS ON THIS MODEL: this one stands aside
    # until it ends, validated or not — its requests would be counted in the
    # gate's passes and defer them (München, 2026-11-11)
    other = gating_elsewhere(collection)
    if other is not None:
        if _aside_said.get(where) != other:
            _aside_said[where] = other
            db.log_event(con, "info", "run-check",
                         f"[{collection.name}] embedding stands aside while the gate of "
                         f"{other} runs on the same model"[:500])
        return _no(f"the gate of {other} runs on the same model")
    _aside_said.pop(where, None)
    now = time.time()
    cached = _verdicts.get(where)
    # A VERDICT IS ABOUT A RUN. When any collection that reaches this encoder
    # has since heard another run from it, the verdict is about a run that no
    # longer answers, however fresh it is: look again — for every collection
    # of the encoder, not only the one that noticed.
    heard_now = answering(collection)
    now_answering = heard_now.get("document")
    stamp = _kept_stamp(collection)
    # ...and a verdict given before a context of the run failed its canary is
    # about a run that has to be gated again (`_suspect`)
    # ...and one given before the QUERY encoder was heard from another run is
    # about that side's old run (2026-11-26: only the document side was held
    # to this, and a query run a question heard would have waited the TTL out)
    if cached is not None and cached[2] > now and cached[4] == stamp and (
            now_answering is None or cached[3] == now_answering) \
            and _query_kept(collection, cached[5], heard_now.get("query") if _asymmetric(collection) else None, now) \
            and not _suspect_since(collection, cached) and not _suspect_since(collection, cached, "query"):
        return cached[0] or _no(f"its run's verdict: {cached[1]}"[:400])
    # ONE LOOK OF A COLLECTION AT A TIME, beside its caller (`_Look`): one runs
    # now — its gate, perhaps — and this caller does not look again, no probe
    # beside the measurement and no role deferred behind its own sibling
    with _guard:
        flying = _in_flight.get(where)
    if flying is not None:
        return (_beside_a_look(collection, cached, now_answering, stamp)
                or _no(_look_running(where, flying)))
    with _guard:
        keys = _flights(collection)
        locks = [_looking.setdefault(k, threading.Lock()) for k in keys]
    held: list[threading.Lock] = []
    for key, lock in zip(keys, locks):
        if not lock.acquire(blocking=False):
            if key in _twin_busy:
                # the gate holding this model measures on its TWIN (app/engines/gate_twin.py):
                # nothing on the shared load waits for it. A second gate meets
                # the twin's own lock and defers (`validate`)
                continue
            # someone is asking (or gating) that model already: ONE gate per
            # model. Nothing to wait for — this round has no embedding, the
            # next asks
            for h in reversed(held):
                h.release()
            return _no(f"model {key} is being looked at by {_holder_of(key)}")
        held.append(lock)
    look = _Look(where, collection)
    with _guard:
        # another caller started one meanwhile, or the collection was retired
        # since the check above (the same lock as `retire`'s)
        raced = where in _in_flight or where in _retired
        if not raced:
            _in_flight[where] = look
    if raced:
        for h in reversed(held):
            h.release()
        allowed = _beside_a_look(collection, cached, now_answering, stamp)
        if not allowed:
            _no("retired (paused, forgotten or renamed) and not taken again"
                if where in _retired else _look_running(where))
        return allowed
    def stopping() -> bool:
        # the worker's stop, this collection's retirement (`retire`), or a
        # node whose mode embeds nothing now
        return _given_up(look) or (stop is not None and bool(stop()))
    thread = threading.Thread(
        target=contextvars.copy_context().run,
        args=(look.run, lambda: _look_and_keep(look, collection, stopping, held, cached=cached, now=now,
                                               heard_now=heard_now, now_answering=now_answering)),
        name=f"run-check-{collection.name}", daemon=True)
    try:
        thread.start()
        look.thread = thread            # only a started thread is ever joined
    except BaseException:
        with _guard:
            _in_flight.pop(where, None)
        for h in reversed(held):
            h.release()
        raise
    allowed = look.wait(con, GATE_WAIT_S, lambda: _beside_a_look(collection, cached, now_answering, stamp))
    if not allowed:
        verdict = _verdicts.get(where)
        _no(_look_running(where, look) if not look.done.is_set()
            else f"its run's verdict: {verdict[1]}"[:400] if verdict is not None
            else "its look ended with no verdict kept")
    return allowed


def _given_up(look: "_Look") -> bool:
    """Is `look` retired — its collection's, or the node's mode holding every
    look? Either way it keeps nothing, writes nothing and leaves no verdict."""
    if not look.retired.is_set() and _held():
        look.retired.set()
    return look.retired.is_set()


def _retired_look(where: str) -> bool:
    """A look whose collection was retired under it: no verdict, no backoff —
    a resume looks at once — and nothing said (`_Look.write`)."""
    _verdicts.pop(where, None)
    return False


def _look_and_keep(look: "_Look", collection, stop: Callable[[], bool] | None,
                   held: list[threading.Lock], *, cached, now: float, heard_now: dict,
                   now_answering: str | None) -> bool:
    """THE LOOK, on its own thread (`embed_allowed`): ask which runs answer,
    gate what is new — the document side, then the query side, in turn and
    under one twin claim — keep the verdict, and say its transition. What it
    writes to the manifest goes through `look` (the caller's connection while
    the caller waits, its own after). The flight locks `held` and the twin
    claims are released when it ends."""
    from ..store import db

    where = _where(collection)
    _pass_local.claims = {}
    _pass_local.look = look
    try:
        def log(message: str) -> None:
            # a context that did not reproduce its canary is an error to read
            look.write(db.log_event, "error" if message.startswith("CANARY") else "info", "run-check",
                       f"[{collection.name}] {message}"[:500])

        doc_key = _flight(collection)
        slow_until = _slow_until(doc_key, now, now_answering)
        # ...and THIS GATE'S backoff (`_gate_slow`) for the run heard: honoured
        # here too, not only by the cache check a query side's bound fails
        gate_was = _gate_until(_gate_key(collection, doc_key, now_answering), now)
        if gate_was is not None:
            slow_until = max(slow_until or 0.0, gate_was[1])
        slow_n = gate_was[0] if gate_was is not None else 0
        same_run = cached is not None and (now_answering is None or cached[3] == now_answering)
        gate_deferred = False
        encoder_away = False            # the encoder could not be asked: a wait too
        person = False                  # it stood aside for a person's question: a wait
        if slow_until is not None and not _suspect_since(collection, cached) and (
                cached is None or same_run or gate_was is not None):
            # (a run heard since — some process had an answer — is looked at: the
            # encoder answers again)
            # THE ENCODER HELD A LOOK, AND ITS BACKOFF RUNS (`_slow`): not asked
            # again by this collection either. Its verdict stands as it was —
            # one validated stays so (every answer is still checked before its
            # write, invariant 1), one paused stays paused — until then
            with _slow_lock:
                enc_n = _slow.get(doc_key, (0, 0.0))[0]
            if same_run and (cached[0] or (cached[6] if len(cached) > 6 else True)):
                allowed, reason, settled = cached[0], cached[1], (cached[6] if len(cached) > 6 else True)
            else:
                allowed, settled = False, False
                # the GATE's backoff follows a gate that deferred: a wait too
                gate_deferred = gate_was is not None and gate_was[1] >= slow_until
                encoder_away = not gate_deferred
                who = (f"the gate of run {str(now_answering)[:23]}…" if gate_deferred else "the encoder")
                reason = (f"{who} held its last look {SLOW_LOOK_S:.0f} s or more "
                          f"({slow_n if gate_was is not None and gate_was[1] >= slow_until else enc_n} in a row); "
                          f"asked again at {time.strftime('%H:%M:%S', time.localtime(slow_until))}")
            run_id = cached[3] if same_run else now_answering
        else:
            t_look = _look_clock()
            _look_state.timed_out = False
            _look_state.gate_deferred = False
            _look_state.encoder_away = False
            _look_state.person = False
            allowed, reason, run_id, settled = _look(collection, stop, log)
            gate_deferred = bool(getattr(_look_state, "gate_deferred", False))
            encoder_away = bool(getattr(_look_state, "encoder_away", False))
            person = bool(getattr(_look_state, "person", False))
            if _given_up(look):
                return _retired_look(where)
            took = _look_clock() - t_look
            if person:
                # A WAIT FOR A PERSON (`for_a_person`): the time it stood aside is
                # the question's, not the look's — no backoff of the encoder or the
                # gate is set, none is cleared, and it is asked again PERSON_AGAIN_S
                # later (the node, 2026-12-11: booked as a slow look, 4 min 43 s
                # lost after the question's linger ended)
                slow_until, slow_n = None, 0
            else:
                # THE ENCODER'S BACKOFF only where it did not answer its probe (no
                # run heard): it holds every collection on the model. A probe
                # answered clears it — the encoder is not hung (the eleventh read,
                # run: a mark set by one collection's own gate timeouts held another
                # whose gate would pass, for as long as the first kept timing out)
                enc_n, slow_until = _note_look(doc_key, took, settled or allowed or run_id is not None,
                                               now_answering)
                slow_n = enc_n
            if run_id is not None and not person:
                # ...AND THE GATE'S where its probe answered but the look held its
                # caller and did not settle — a request timed out, or the gate
                # deferred late (the twelfth read: a 240 s deferral asked again
                # every 300 s held the main loop 44 %): that gate put off longer
                # each time, every collection of its space with it, no other held
                got = _note_gate(_gate_key(collection, doc_key, run_id), took, settled or allowed)
                if got is not None and not (settled or allowed):
                    slow_n, slow_until = got
        # THE RUN A VERDICT IS ABOUT: the one its look heard; where it heard
        # none (the encoder could not be asked), the one heard BEFORE it — so
        # a run heard since, by any process, is looked at at once, and one
        # heard during the look too (the fifth read: a failed look stored
        # "none", and "none" matched every run heard after it, so a run the
        # web heard waited FAIL_TTL_S for its gate)
        if run_id is None:
            run_id = now_answering
        # the query run THIS look settled; where it could not, the time of the
        # failure: looked at again after FAIL_TTL_S, as a paused verdict is —
        # never at every step (the third read: twenty looks in ten rounds, a
        # twin load and stop on each, for a query model in LocalAI's cooldown)
        query_heard: list = []
        was_q = cached[5] if cached is not None else None
        q_key = _flights_query(collection)
        q_heard = answering(collection).get("query") if q_key is not None else None
        q_same = q_heard is None or was_q is None or was_q == q_heard or (
            isinstance(was_q, tuple) and len(was_q) > 2 and was_q[0] == QUERY_UNSETTLED and was_q[2] == q_heard)
        # (a query run heard since — some process had an answer — is looked at)
        q_gate = q_key is not None and _gate_until(_gate_key(collection, q_key, q_heard), time.time()) is not None
        q_slow = (q_key is not None and not _suspect_since(collection, cached, "query")
                  and ((q_same and _slow_until(q_key, time.time(), q_heard) is not None) or q_gate))
        q_took = 0.0
        if (isinstance(was_q, tuple) and was_q and was_q[0] == QUERY_UNSETTLED and _asymmetric(collection)
                and not _suspect_since(collection, cached, "query")
                and _query_kept(collection, was_q, answering(collection).get("query"), time.time())):
            # ITS OWN BOUND STILL RUNS: not asked again because the DOCUMENT side
            # is looked at (the seventh read, run: a document side failing too
            # took the query probe along every FAIL_TTL_S, and the backoff
            # counted 35 failures and held none of them)
            query_run = was_q
        elif person:
            # THE DOCUMENT SIDE WAITED FOR A PERSON: the query side is not asked
            # to wait again behind it — kept where it is settled, else unsettled
            # and asked again with the document side, PERSON_AGAIN_S later
            unsettled = isinstance(was_q, tuple) and bool(was_q) and was_q[0] == QUERY_UNSETTLED
            if not _asymmetric(collection) or (was_q is not None and q_same and not unsettled):
                query_run = was_q
            else:
                query_run = (QUERY_UNSETTLED, time.time() - FAIL_TTL_S + PERSON_AGAIN_S, q_heard, 0)
        elif q_slow:
            # the query encoder held a look and its backoff runs (`_slow`): kept
            # as it was — an unsettled one stamped from now, so its own bound
            # keeps the verdict fresh and the document side is not probed at
            # every step meanwhile (the tenth read, run: 30 probes in 30 steps) —
            # or unsettled from now
            query_run = was_q if (was_q is not None and q_same) else (QUERY_UNSETTLED, time.time(), q_heard, 0)
        else:
            t_q = _look_clock()
            _look_state.timed_out = False
            _look_state.person = False
            query_run = _look_at_the_query_side(collection, stop, log, heard_by=query_heard)
            q_took = _look_clock() - t_q
            q_person = bool(getattr(_look_state, "person", False))
            if _given_up(look):
                return _retired_look(where)
            if q_person and query_run is None:
                # A WAIT FOR A PERSON (`for_a_person`): no backoff set or cleared,
                # asked again PERSON_AGAIN_S from now — its bound is FAIL_TTL_S from
                # `when`, n = 0 (`_query_settled`)
                heard_then = query_heard[-1] if query_heard else heard_now.get("query")
                query_run = (QUERY_UNSETTLED, time.time() - FAIL_TTL_S + PERSON_AGAIN_S, heard_then, 0)
            elif q_key is not None:
                # the encoder's mark only where the query probe was not answered;
                # a query gate that held its caller after it is the GATE's backoff,
                # shared by the collections that run it (the thirteenth read)
                _note_look(q_key, q_took, query_run is not None or bool(query_heard), q_heard)
                if query_heard:
                    _note_gate(_gate_key(collection, q_key, query_heard[-1]), q_took, query_run is not None)
        if query_run is None and _asymmetric(collection):
            # WHEN it failed — after the look, which may have taken its whole
            # timeout (the fourth read: stamped before it, a probe that timed
            # out was stored expired) — and the run the look heard, or the one
            # heard before it: never one heard DURING it (the fifth read: a
            # probe hanging while the web heard R2 recorded R2 as looked at)
            heard_then = query_heard[-1] if query_heard else heard_now.get("query")
            was = cached[5] if cached is not None else None
            # BACKED OFF ONLY WHERE THE LOOK HELD ITS CALLER (the ninth read):
            # a quick failure is asked again at FAIL_TTL_S
            again = (isinstance(was, tuple) and was and was[0] == QUERY_UNSETTLED and was[2] == heard_then
                     and q_took >= SLOW_LOOK_S)
            query_run = (QUERY_UNSETTLED, time.time(), heard_then,
                         ((was[3] if len(was) > 3 else 0) + 1) if again else 0)
        # stamped AFTER looking: a statement the look itself wrote (a gate)
        # is not a reason to look again — and FRESH FROM THEN: a look that took
        # its whole timeout (300 s, as FAIL_TTL_S) was stored expired, and
        # every step looked again, each a 300 s hang (the fifth read). A look
        # that does not settle AGAIN, for the same run, is put off longer each
        # time — FAIL_TTL_S doubled, up to FAIL_CAP_S — as the query side's is:
        # a hung encoder's probe holds its caller for its timeout, and at
        # FAIL_TTL_S each it held the main loop half the time (the seventh read,
        # run). The collection's own verdict alone: no other collection, and
        # none of its embedding, is held by it (the eighth read: a hold shared
        # by the encoder paused every collection on it, for deferrals the embed
        # stage does not hold for, and no look's answer released it)
        # ...THE ENCODER'S, not the collection's, and only for a look that held
        # its caller (`_slow`, `_note_look`; the ninth read: a backoff of every
        # unsettled look kept embedding paused 25 min after a LocalAI restart)
        if _given_up(look):
            return _retired_look(where)
        if person:
            expires = time.time() + PERSON_AGAIN_S
        elif slow_until is not None:
            expires = max(slow_until, time.time() + 1.0)
        else:
            expires = time.time() + (PASS_TTL_S if allowed else FAIL_TTL_S)
        _verdicts[where] = (allowed, reason, expires, run_id,
                            _kept_stamp(collection), query_run, settled, slow_n, _canary_counts(collection))
        if cached is None or cached[0] != allowed or cached[1] != reason:
            # A GATE THAT DEFERRED IS A WAIT, NOT A FAILURE (CLAUDE.md, "Deferral is
            # not failure"): said at info, as a wait — a room short, a twin another
            # gate holds, a node stopping, the gate's own backoff after one. An
            # error is a verdict: a run refused, failed, a rule in the way
            waits = not allowed and not settled and (gate_deferred or encoder_away or person)
            said = ("enabled" if allowed else "PAUSED" if not waits
                    else "waits for a person's question" if person
                    else "waits for its gate" if gate_deferred else "waits for its encoder")
            look.write(db.log_event, "info" if allowed or waits else "error", "run-check",
                       (f"[{collection.name}] embedding {said}: "
                        f"{reason}")[:500])
            look.write(_set_gate_state, json.dumps(
                {"allowed": allowed, "reason": reason[:400], "ts": int(now)}))
        return allowed
    finally:
        _pass_local.look = None
        claims = getattr(_pass_local, "claims", None) or {}
        _pass_local.claims = None
        for claim in claims.values():
            claim.release()
        for h in reversed(held):
            h.release()
