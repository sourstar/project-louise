"""THE CARD FOR A PERSON'S QUESTION (docs/notes/ask-card-workflow.md; the
operator, 2026-11-09, verbatim: "Embedding models can be evicted to serve
the chat pipeline: the ultimate goal of project louise is to provide
answers").

The claim (app/rage/dispatch.py `question`) says a question is open; this
module is what the card does about it, on both sides:

- THE WORKER (`on_question`, `watch`): the moment a question takes the
  claim, the corpus pins go (`model_pins.release_for_question`) and the
  DOCUMENT ENCODERS are unloaded — LocalAI's backend shutdown
  (`model_load.unload`), not the reclaimer's LRU, which chose MADLAD
  (München, 2026-11-09). Idle ones first, then busy ones; LocalAI may
  refuse a busy one, so each is asked again UNLOAD_TRIES times,
  UNLOAD_RETRY_S apart, and the tries stop when the question ends. A model
  still pinned after the release is a gate's or a pass's and is never
  touched (spec 7); a model the question itself uses — a query encoder, a
  reranker, chat, speech — is not a corpus encoder here, whatever else it
  also encodes. The batch a shutdown cuts short comes back to the embed
  stage as a 5xx or a dropped connection: the endpoint's state, a deferral
  (embeddings._endpoint_fault), never a document's error.

- THE WEB (`before_search`, `after_search`): ON MEASURED ROOM ONLY
  (München's measurement of a2aaf67, 2026-11-09). Before the search the
  text-to-speech model goes in its place in the room's order (spec 3, as
  amended below). After it the answer's
  missing models are loaded behind, in the order the answer meets them —
  chat, the translation model (under Speed too since 2026-12-12), text to
  speech, the rerankers (under Speed, Speed's own:
  `collections.reranker_used`) — and a query encoder goes only if they
  need its room, in the room's order (spec 4, as amended below).

THE ROOM'S ORDER (docs/notes/room-order.md, 2026-12-23, replacing each
spec's own victim — the voice before the search, the largest query encoder
after it). Every room this module makes asks app/engines/room_order.py:
what is not needed soon first, by GreedyDual-Size (the operator's
2026-11-16 rule, "some embedders have not been used in a long time; those
ones shall always be evincted", as its ageing), then the needed soon, the
cheapest to bring back first and the biggest last. The voice is a
candidate before the search like any model the search does not use; after
it, the query encoders go in that order, only as many as the room needs.

AHEAD OF THE STAGE (`load_ahead`; operator, 2026-11-24: "I want the
preemptive model load to be implemented"). The moment a question is asked
every model it will meet is known — chat, the translation model, its
collections' query encoders, their rerankers, the voice — and until now each
was loaded when its stage reached it, one cold load after the other inside
the search (4–5 query encoders at 5–14 s each: 24–32 s of a search, München
2026-11-09) and the reranker's inside it too. Now they are loaded AHEAD, at
once, in the order the question meets them, each as soon as the card has
MEASURED room for it under the reclaimer's line. The room is made first,
once, from the loaded models the question does NOT use, in the room's order
— the rule above, for as much of the plan as they can give — and
NEVER from a model the question uses: what does not fit yet waits for the
room the worker is giving back, and nothing later goes before it. The
evictions among the question's own models stay where they were
(`before_search`, `after_search`). The mechanism is the one a stage uses, the warm request
(`model_load.ensure_loaded`): a stage that reaches a model being loaded
ahead waits on the same load, never a second one. When LocalAI can "prepare"
a parked model (docs/notes/models-beyond-the-card.md, step 2), this plan
calls that instead.

The keeper (app/engines/resident.py `beat`) loads nothing while the claim is held,
so nothing undoes this mid-question; the claim lingers
dispatch.QUESTION_LINGER_S after the question's last step (spec 6), then
corpus work resumes and loads its own encoders, and the keeper preloads
the query encoders again.

STANDARD NOT ADOPTED, written down (CLAUDE.md, "do not reinvent the wheel"):
Kubernetes-style priority preemption (PriorityClass, a lower-priority pod
evicted for a higher one) is the named form of this. It would pay with
several model servers to schedule across; here one LocalAI on one card is
asked directly, through its own unload call.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Iterable

from app.engines import model_load, model_pins, resident
from app.ask import query_trace, question_chain
from app.engines import room_timings

#: a busy encoder LocalAI refused to stop is asked again this many times …
UNLOAD_TRIES = 4
#: … this far apart (a batch on the card is 0.2–3 s, measured on wikidata)
UNLOAD_RETRY_S = 2.0
#: a model whose backend uses more CPU than this (percent) reads busy
BUSY_CPU_PERCENT = 5.0
#: how often the worker's watcher reads the claim
WATCH_EVERY_S = 1.0

#: the roles a question uses: a model with any of them is never a corpus
#: encoder here — tiers 1 and 2 of THE tier table (app/engines/resident.py TIER_OF)
QUESTION_ROLES = resident.QUESTION_ROLES

_lock = threading.Lock()
_freeing: list[threading.Thread | None] = [None]
_log: list[Callable[[str, str], None] | None] = [None]


def set_log(fn: Callable[[str, str], None]) -> None:
    _log[0] = fn


def _say(level: str, text: str) -> None:
    fn = _log[0]
    if fn is not None:
        try:
            fn(level, text)
            return
        except Exception:   # noqa: BLE001 — a log line never fails the card
            pass
    print(f"[{level}] {text}", flush=True)


def _question_now() -> bool:
    try:
        from app.rage import dispatch
        return dispatch.interactive_active()
    except Exception:   # noqa: BLE001 — an unreadable claim holds nothing back
        return False


# ---- the worker ------------------------------------------------------------------

def corpus_encoders(want: Iterable[Any]) -> list[Any]:
    """The models of the resident set (app/engines/resident.py `Resident`) that only
    encode documents: what a question takes the card back from."""
    return [r for r in want if "encoder" in r.roles and not (set(r.roles) & QUESTION_ROLES)]


def _loaded(server: str, model: str) -> bool | None:
    ids = model_load.loaded_models(server, max_age_s=0.0)
    return None if ids is None else model in ids


def _give_back(server: str, model: str) -> bool:
    """One corpus encoder gives the card back to the question: PARKED where
    LocalAI says it parks AND its run is admitted to (`model_evict._may_park`:
    its weights to host memory, back in the time of a copy when embedding
    resumes — docs/notes/parking-step-2.md), stopped otherwise, as before
    (`model_evict.give_back`). True when its room is free; a busy one is
    asked again by the caller."""
    from app.engines import model_evict
    held = model_load.held_sizes(server) or {}
    _pid, size = held.get(model, (None, 0))
    parked = model in model_load.parked(server)
    says = model in model_load.parks(server)
    # PARKED ONLY AS A RUN ADMITTED TO PARK, as the evictor parks (the second
    # review, 2026-11-26: this path parked every corpus encoder that says it parks)
    admitted = says and not parked and model_evict._may_park(server, model)
    v = model_evict.Loaded(model, int(size or 0), None, parks=admitted, parked=parked,
                           unadmitted=says and not parked and not admitted)
    return model_evict.give_back(server, v)[0] != model_evict.KEPT


def _in_order(keys: Iterable[tuple[str, str]], busy: dict[str, float] | None = None) -> list[tuple[str, str]]:
    """`keys` (server, model) in THE ROOM'S ORDER for a person's question
    (app/engines/room_order.py; docs/notes/room-order.md §4.1): what is not
    needed soon first, by GreedyDual-Size, then the needed, the cheapest to
    bring back first and the biggest last; idle before busy within each. The
    order unread: as given."""
    from app.engines import model_evict, model_use, room_order
    keys = list(keys)
    try:
        use = model_use.last_used()
        busy = busy or {}
        out: list[tuple[str, str]] = []
        for server in sorted({s for s, _m in keys}):
            loaded = [model_evict.Loaded(m, max(model_load.size_vram(s, m) or 0, 1), use.get((s, m)),
                                         busy=busy.get(m, 0.0) > BUSY_CPU_PERCENT)
                      for s, m in keys if s == server]
            out += [(server, v.model) for v in room_order.plan(server, loaded, question=True).order]
        return out
    except Exception:   # noqa: BLE001 — as given
        return keys


def free_card(want: Iterable[Any], *, question: Callable[[], bool] = _question_now,
              sleep: Callable[[float], None] = time.sleep) -> list[str]:
    """Unload the corpus encoders of `want` that are on the card and not
    pinned, in the room's order (`_in_order`: idle before busy, by
    `model_load.activity`), each busy one asked again up
    to UNLOAD_TRIES times while the question lasts. Returns the models
    unloaded. Never raises."""
    todo = []
    for r in corpus_encoders(want):
        try:
            if _loaded(r.server, r.model) is not True:
                continue
            if r.model in model_load.parked(r.server):
                continue                 # parked: its weights are off the card already
            if model_pins.read_pinned(r.server, r.model):
                _say("info", f"question: {r.model} stays on the card — pinned by a gate or a pass")
                continue
        except Exception:   # noqa: BLE001 — unreadable: left alone
            continue
        todo.append(r)
    if not todo:
        return []
    busy: dict[str, float] = {}
    for server in {r.server for r in todo}:
        try:
            busy.update(model_load.activity(server) or {})
        except Exception:   # noqa: BLE001 — no activity read: the order is the set's
            pass
    place = {k: i for i, k in enumerate(_in_order([(r.server, r.model) for r in todo], busy))}
    todo.sort(key=lambda r: place.get((r.server, r.model), len(place)))
    done: list[str] = []
    t0 = time.monotonic()
    for attempt in range(UNLOAD_TRIES):
        left = []
        for r in todo:
            if not question():
                return done
            try:
                if _give_back(r.server, r.model) or _loaded(r.server, r.model) is False:
                    done.append(r.model)
                else:
                    left.append(r)
            except Exception:   # noqa: BLE001 — asked again on the next try
                left.append(r)
        todo = left
        if not todo:
            break
        if attempt + 1 < UNLOAD_TRIES:
            sleep(room_timings.get("card_unload_retry_s"))
    if done:
        _say("info", f"question: a person's question holds the card; corpus encoder(s) unloaded "
                     f"in {time.monotonic() - t0:.1f} s: {', '.join(done)} — the batch cut short is "
                     f"deferred, its documents untouched; corpus work loads them again when the "
                     f"question ends")
    if todo:
        _say("warn", f"question: {', '.join(r.model for r in todo)} still busy after {UNLOAD_TRIES} "
                     f"tries; left to the reclaimer")
    return done


def on_question(want: Callable[[], Iterable[Any]] | None = None) -> None:
    """A question has taken the claim: the corpus pins go at once, and the
    corpus encoders are unloaded on a thread of their own (the caller may be
    a corpus thread about to stand aside, which must not wait on it). One
    unload pass at a time.

    IN EMBED MODE THE EMBEDDERS STAY (operator, 2026-12-17: "In embed mode
    the embedders have the priority, a late load of chat and query related
    models shall be absolutely tollerated"): their pins go as anywhere — the
    work stands aside, and a pin would read as work beside every load of the
    question — but none is unloaded. The question's models take what is
    idle and page beside nothing (app/engines/model_evict.py `make_room`), and give
    the card back when the question is over (`after_question`)."""
    try:
        model_pins.release_for_question()
    except Exception:   # noqa: BLE001
        pass
    from app.engines import model_evict
    if model_evict.embed_mode():
        model_evict._say_once("embed mode", "question", "info",
                              "question: a person's question holds the card; in embed mode the corpus "
                              "encoders stay loaded and stand aside, and the question's models load beside "
                              "them, late where they must wait (operator, 2026-12-17)")
        return
    if want is None:
        from app.engines import resident
        want = resident.current
    with _lock:
        t = _freeing[0]
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=lambda: free_card(list(want())), name="question-card", daemon=True)
        _freeing[0] = t
    t.start()


def after_question() -> tuple[str, ...]:
    """CORPUS WORK RESUMES AFTER A QUESTION (`dispatch.on_stand_aside_end`):
    in embed mode the models the question brought, over the card, give the
    embedders their room back before the work does
    (`model_evict.give_back_to_embedders`, on every server of the keeper's
    set — in embed mode the embedders). Elsewhere: nothing. Never raises."""
    try:
        from app.engines import model_evict, resident
        if not model_evict.embed_mode():
            return ()
        gone: list[str] = []
        for server in sorted({r.server for r in resident.current()} | model_evict.ask_servers()):
            gone += model_evict.give_back_to_embedders(server, why="corpus work resumes after a question")
        return tuple(gone)
    except Exception:   # noqa: BLE001 — the card as it is
        return ()


def watch(stop: Callable[[], bool], *, every: float | None = None,
          want: Callable[[], Iterable[Any]] | None = None,
          question: Callable[[], bool] = _question_now,
          sleep: Callable[[float], None] = time.sleep) -> None:
    """The worker's watcher: `on_question` on each question's first second,
    whether or not corpus work is running to stand aside (an idle encoder
    the keeper preloaded holds the card as much as a busy one)."""
    was = False
    while not stop():
        now = question()
        if now and not was:
            on_question(want)
        was = now
        sleep(room_timings.get("card_watch_every_s") if every is None else every)


# ---- the web ---------------------------------------------------------------------

def _query_encoders(collections: Iterable[Any]) -> list[tuple[str, str]]:
    from app.engines import collections as collections_mod, embeddings
    out: list[tuple[str, str]] = []
    for c in collections:
        try:
            q = embeddings._side(collections_mod.recipe_for(c), True)
        except Exception:   # noqa: BLE001 — no encoder declared
            continue
        if q.url and q.model:
            key = (model_load.server_of(q.url), q.model)
            if key not in out:
                out.append(key)
    return out


def _tts() -> tuple[str, str] | None:
    try:
        from app.ask import voice
        url, model = voice.server(), voice.settings_or_none().tts_model
    except Exception:   # noqa: BLE001 — no speech configured
        return None
    return (model_load.server_of(url), model) if url and model else None


def _free(server: str) -> int | None:
    """Bytes under the reclaimer's line on the card now (negative: past it);
    None when the probe cannot say."""
    from app.engines import resident
    card = resident._card()
    if card is None:
        return None
    total, used = card
    return int(resident._threshold(server) * total) - used


def _lru_room(server: str, need: int, protect: set, for_what: str) -> bool:
    out = _lru_outcome(server, need, protect, for_what)
    return bool(out is not None and out.fits)


def _lru_outcome(server: str, need: int, protect: set, for_what: str) -> Any:
    """`model_evict.make_room`'s Outcome for `need` bytes under the line,
    given by the loaded models the question does not use (`protect` stays),
    in THE ROOM'S ORDER (app/engines/room_order.py; docs/notes/room-order.md:
    what is not needed soon first, by GreedyDual-Size, so a model idle for
    hours goes before one used now — the operator's 2026-11-16 rule as its
    ageing — then the needed, the cheapest to bring back first and the
    biggest last). None where it cannot be told. Never raises."""
    try:
        from app.engines import model_evict
        # a busy model the question does not use gives way too (operator, 2026-12-07:
        # "the query should have the highest priority"; model_evict.make_room `preempt`)
        # (and every model this process's questions asked for: a second person's busy one stays;
        # and every model of a question's chain: a finished stage's gives way to a LOAD, parked or
        # paged as it orders, never stopped by this room, which stops what it takes — item 3)
        keep = (set(protect) | (model_evict.question_asked(server, None) or set())
                | question_chain.models())
        return model_evict.make_room(server, need=need, horizon=time.time(), for_what=for_what,
                                     protect=keep, preempt=True)
    except Exception:   # noqa: BLE001 — not told: the search goes on as before
        return None


def _answer_models(collections: Iterable[Any], *, speed: bool
                   ) -> list[tuple[str, tuple[str, str], Callable[[], object]]]:
    """(role, (server, model), warm) of what the answer meets, in that order:
    chat, the translation model, text to speech, the
    rerankers of the question's collections — under Speed, the ones Speed
    reranks with (`collections.reranker_used`)."""
    from app.engines import collections as collections_mod, llm, translate
    from app.store import config
    from app.ask import retrieval
    out: list[tuple[str, tuple[str, str], Callable[[], object]]] = []
    if config.CHAT_URL and config.CHAT_MODEL:
        out.append(("chat", (model_load.server_of(config.CHAT_URL), config.CHAT_MODEL), llm.warm))
    # the translation model under Speed too (operator, 2026-12-12)
    if config.TRANSLATE_URL and config.TRANSLATE_MODEL:
        out.append(("translation", (model_load.server_of(config.TRANSLATE_URL), config.TRANSLATE_MODEL),
                    translate.warm))
    tts = _tts()
    if tts is not None:
        from app.engines import resident
        out.append(("text to speech", tts, resident._speech_warm(tts[0], tts[1], "tts", "text to speech")))
    seen: set[tuple[str, str]] = {key for _r, key, _w in out}
    for c in collections:
        try:
            r = collections_mod.reranker_used(c, speed=speed)
        except Exception:   # noqa: BLE001 — none declared
            continue
        if r is not None and r.url and r.model:
            key = (model_load.server_of(r.url), r.model)
            if key not in seen:
                seen.add(key)
                out.append(("reranker", key, lambda r=r: retrieval._warm_reranker(r)))
    return out


def _park(server: str, model: str) -> int | None:
    """A FINISHED STAGE'S MODEL PARKED, where LocalAI says it parks, it is
    not parked already, and its run is admitted to park
    (`model_evict._may_park`): the bytes that left the card. None: left
    loaded, for the driver to page when a load needs the room."""
    from app.engines import model_evict
    if model not in model_load.parks(server) or model in model_load.parked(server):
        return None
    if not model_evict._may_park(server, model):
        return None
    how, moved = model_load.park(server, model)
    if how != model_load.PARKED:
        return None
    return moved or model_load.size_vram(server, model) or 0


# ---- the question's chain (app/ask/question_chain.py) --------------------------------

def heard_models() -> list[tuple[tuple[str, str], Callable[[], object]]]:
    """((server, model), warm) of a spoken question's first stage: the
    microphone's voice activity model, then speech to text."""
    try:
        from app.engines import resident
        from app.ask import voice
        s, url = voice.settings_or_none(), voice.server()
    except Exception:   # noqa: BLE001 — no speech configured
        return []
    if s is None or not url:
        return []
    return [((model_load.server_of(url), m), resident._speech_warm(url, m, kind, role))
            for m, kind, role in ((s.vad_model, "vad", "voice activity"), (s.stt_model, "stt", "speech to text"))
            if m]


def chain_search(owner: str, collections: Iterable[Any], *, speed: bool = False) -> None:
    """The question of `owner` is at its search (app/ask/question_chain.py): the
    search's models in the order it meets them (`_plan`, the answer's and
    the voice's left for their stages), the answer's chat and the voice
    ahead. Never raises."""
    try:
        cols = list(collections)
        plan = _plan(cols, speed=speed)
        search = [(key, warm) for role, key, warm in plan if role in ("chat", "translation", "query encoder",
                                                                      "reranker")]
        ahead = {"answer": [(key, warm) for role, key, warm in plan if role == "chat"],
                 "voice": [(key, warm) for role, key, warm in plan if role == "text to speech"]}
        question_chain.step(owner, "search", search, ahead)
    except Exception:   # noqa: BLE001, S110 — no chain: today's protection
        pass


def chain_answer(owner: str) -> None:
    """The question of `owner` is writing its answer (chat), the voice next."""
    try:
        from app.store import config
        from app.engines import llm
        chat = ([((model_load.server_of(config.CHAT_URL), config.CHAT_MODEL), llm.warm)]
                if config.CHAT_URL and config.CHAT_MODEL else [])
        tts = _tts()
        voice = [(tts, None)] if tts is not None else []
        question_chain.step(owner, "answer", chat, {"voice": voice})
    except Exception:   # noqa: BLE001, S110 — no chain: today's protection
        pass


def chain_voice(owner: str) -> None:
    """The question of `owner` is read aloud (text to speech)."""
    tts = _tts()
    if tts is not None:
        question_chain.step(owner, "voice", [(tts, None)])


# ---- ahead of the stage ----------------------------------------------------------

#: loads started ahead at once. LocalAI loads two DIFFERENT models at the
#: same time — its loader holds no lock across a load, only a wait per model
#: id (pkg/model/loader.go `loadModel` at v5.0.1: "Load the model (this can
#: take a long time, no lock held)") — each backend is a process of its own,
#: and most of a cold load is not the card's: 2.0 s of LocalAI's poll sleep
#: and 1.5–3.5 s of first run in 4.3–6.6 s (the node unloaded, 2026-11-24;
#: docs/notes/models-beyond-the-card.md §5.2). What several at once cost
#: each other on the card is München's to measure
AHEAD_AT_ONCE = 4
#: how often the card's room is read again while models wait for it: the
#: worker is unloading the corpus encoders as the question starts (its
#: watcher sees the question within WATCH_EVERY_S, an unload takes 0.1–0.2 s
#: and a busy encoder is asked again for UNLOAD_TRIES x UNLOAD_RETRY_S)
AHEAD_EVERY_S = 0.5
#: ... for this long; after it the worker's unloads are over and the room
#: is read at AHEAD_SLOW_S, so a wait costs reads by its need, not its length
AHEAD_FAST_S = 10.0
AHEAD_SLOW_S = 2.0
#: after this long nothing more is started ahead: the stages load their own
AHEAD_FOR_S = 60.0

#: every question's loads ahead in flight in this process -> the bytes each
#: is counted at: two questions asked together measure the same card
_ahead_flying: dict[tuple[str, str], int] = {}


class Ahead:
    """A question's loads ahead. `stop` ends the STARTING of new ones (the
    search is over: `after_search` decides from there); a load in flight
    finishes, and `join` waits for it. `started` names the models asked
    for, in order."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.loads: list[threading.Thread] = []
        self.started: list[str] = []

    def stop(self) -> None:
        self._stop.set()

    def stopped(self) -> bool:
        return self._stop.is_set()

    def wait(self, seconds: float) -> bool:
        return self._stop.wait(seconds)

    def join(self, seconds: float) -> None:
        """Wait, `seconds` at most in all, for the loads already started: a
        model on its way is not one to make room for a second time."""
        end = time.monotonic() + seconds
        for t in [self.thread, *list(self.loads)]:
            if t is not None and t is not threading.current_thread():
                t.join(max(0.0, end - time.monotonic()))


def _warm_query_encoder(key: tuple[str, str], collections: list[Any]) -> None:
    """The query side of the first of `collections` whose query encoder is
    `key`, loaded as a search loads it (`embeddings.warm_side`)."""
    from app.engines import collections as collections_mod, embeddings
    for c in collections:
        try:
            q = embeddings._side(collections_mod.recipe_for(c), True)
        except Exception:   # noqa: BLE001 — no encoder declared
            continue
        if q.url and q.model and (model_load.server_of(q.url), q.model) == key:
            embeddings.warm_side(c, query=True, caller="query encoder, ahead")
            return


def _size(key: tuple[str, str]) -> int | None:
    """What a load of the model is counted at, as every cold load counts it
    (`model_evict.need_of`: the most it was seen holding, by this process
    or in the keeper's file; 0 on another card); None never seen."""
    try:
        from app.engines import model_evict
        return model_evict.need_of(*key)
    except Exception:   # noqa: BLE001 — unknown
        return None


def _plan(collections: list[Any], *, speed: bool) -> list[tuple[str, tuple[str, str], Callable[[], object]]]:
    """(role, (server, model), warm) of every model the question meets, IN
    THE ORDER IT MEETS THEM: chat (it reads the query's language before the
    search, and writes the answer after it), the translation model (not under
    Speed), the query encoders, the rerankers, text to speech. Each once."""
    answer = _answer_models(collections, speed=speed)
    first = [x for x in answer if x[0] in ("chat", "translation")]
    encoders = [("query encoder", key, lambda key=key: _warm_query_encoder(key, collections))
                for key in _query_encoders(collections)]
    last = [x for x in answer if x[0] == "reranker"] + [x for x in answer if x[0] == "text to speech"]
    out: list[tuple[str, tuple[str, str], Callable[[], object]]] = []
    seen: set[tuple[str, str]] = set()
    for role, key, warm in first + encoders + last:
        if key not in seen:
            seen.add(key)
            out.append((role, key, warm))
    return out


def _warm_ahead(key: tuple[str, str], warm: Callable[[], object]) -> None:
    """One load ahead. Its room was measured before it started, so the cold
    load's own hook (`model_evict.before_load`: the room's order, until the
    model fits, the question's own models included) is told so
    and unloads nothing."""
    try:
        from app.engines import model_evict
        with model_evict.room_made():
            warm()
    except Exception:   # noqa: BLE001 — its stage loads it, and says why not
        pass
    finally:
        with _lock:
            _ahead_flying.pop(key, None)


def _room_ahead(todo: list[tuple[str, tuple[str, str], Callable[[], object]]],
                protect: set[tuple[str, str]]) -> None:
    """THE PLAN'S ROOM, MADE ONCE, before any load is in flight (the card's
    reading is then exact): from the loaded models the question does NOT
    use, the oldest real use first (`_lru_room`, the call `before_search`
    and `after_search` make), for the longest run of the plan, from its
    start, that they can give — the whole of it, else one model fewer, and
    so on. `make_room` unloads nothing when it cannot give all it is asked.
    Without it a card full of other questions' models gave a load ahead no
    room at all, and each stage's own cold load unloaded them one by one."""
    sizes: list[int] = []
    for _role, key, _warm in todo:
        size = _size(key)
        if size is None:
            break                             # never seen: the plan is counted up to it
        sizes.append(size)
    if not sizes:
        return
    server = todo[0][1][0]
    free = _free(server)
    if free is None:
        return
    for n in range(len(sizes), 0, -1):
        need = sum(sizes[:n])
        if need <= free:
            return                            # as far as this it fits already
        if _lru_room(server, need, protect, "the question's models, loaded ahead"):
            return


def load_ahead(collections: Iterable[Any], *, speed: bool = False, background: bool = True) -> Ahead:
    """THE QUESTION'S MODELS, LOADED AHEAD OF THE STAGE THAT NEEDS THEM
    (module docstring). Room first, once, from what the question does not
    use (`_room_ahead`). Then in the order of use, AHEAD_AT_ONCE at a time,
    each only when the card has measured room for it; a model that does not
    fit yet waits for the room the worker is giving back, and nothing later
    goes before it. Stops starting when the search ends (`Ahead.stop`), when
    every model is loaded, or after AHEAD_FOR_S. Where the card or a size
    cannot be read, nothing is loaded ahead: the stages load as before.
    Never raises."""
    cols = list(collections)
    ahead = Ahead()

    def run() -> None:
        try:
            todo = _plan(cols, speed=speed)
        except Exception:   # noqa: BLE001 — no plan: the stages load as before
            return
        protect = {key for _role, key, _warm in todo}
        mine: list[threading.Thread] = []
        t0 = time.monotonic()
        made = False
        # LATER IN EMBED MODE (`model_evict.late_s`, operator 2026-12-17): the room waits for the work
        from app.engines import model_evict
        until = t0 + room_timings.get("ahead_for_s") + model_evict.late_s()
        while todo and not ahead.stopped() and time.monotonic() < until:
            try:
                server = todo[0][1][0]
                ids = model_load.loaded_models(server, max_age_s=0.0)
                if ids is None:
                    return                    # the runner cannot say what it holds
                todo = [x for x in todo if x[1][1] not in ids or x[1][0] != server]
                if todo and not made:
                    made = True
                    with _lock:
                        quiet = not _ahead_flying
                    if quiet:
                        _room_ahead(todo, protect)
                # A LOAD IN FLIGHT TAKES ITS ROOM AS IT GOES: counted whole
                # until it is done. Those in flight are noted BEFORE the card
                # is read — one that ends in between is then counted twice,
                # never not at all
                with _lock:
                    before = dict(_ahead_flying)
                free = _free(server)
            except Exception:   # noqa: BLE001
                return
            if free is None:
                return                        # the card cannot say
            room = free - sum(before.values())
            mine = [t for t in mine if t.is_alive()]
            begun: list[str] = []
            now: set[tuple[str, str]] = set()
            while todo and len(mine) < AHEAD_AT_ONCE:
                role, key, warm = todo[0]
                size = _size(key)
                if size is None:
                    return                    # never seen loaded: nothing to tell its room from
                with _lock:
                    if key in _ahead_flying:  # on its way for another question
                        todo.pop(0)
                        continue
                    # another question's loads started since the card was read
                    others = sum(v for k, v in _ahead_flying.items() if k not in before and k not in now)
                    if size > room - others:
                        break                 # in the order of use: it waits, and nothing goes before it
                    _ahead_flying[key] = size
                room -= size                  # this beat's own, in flight or already done
                now.add(key)
                # the admin's question it loads for, its asks noted as made ahead (app/ask/query_trace.py)
                t = threading.Thread(target=query_trace.ahead(_warm_ahead), args=(key, warm),
                                     name=f"question-ahead-{key[1]}", daemon=True)
                mine.append(t)
                ahead.loads.append(t)
                todo.pop(0)
                ahead.started.append(key[1])
                begun.append(f"{key[1]} ({role})")
                t.start()
            if begun:
                _say("info", f"question: {', '.join(begun)} loading ahead of the stage that needs "
                             f"{'it' if len(begun) == 1 else 'them'}, in the room measured "
                             f"({max(0, free) // 2**20:,} MiB free under the line)")
            every = room_timings.get("ahead_every_s") if time.monotonic() < t0 + room_timings.get("ahead_fast_s") else room_timings.get("ahead_slow_s")
            if todo and ahead.wait(every):
                break

    run = query_trace.ahead(run)      # ahead of the stages, in this thread or its own
    if not background:
        run()
        return ahead
    ahead.thread = threading.Thread(target=run, name="question-ahead", daemon=True)
    ahead.thread.start()
    return ahead


def before_search(collections: Iterable[Any], *, speed: bool = False) -> str | None:
    """THE TEXT-TO-SPEECH MODEL GOES ONLY WHEN THE QUERY ENCODERS CANNOT FIT
    OTHERWISE (spec 3), counted on the card as it will be: the free space
    under the reclaimer's line PLUS what the question does not use — the
    corpus encoders the worker is unloading as the search starts, any other
    idle model. München, 2026-11-09, on a2aaf67: counted on the card as it
    was, it unloaded omnivoice at the start of every Ask, and the first
    sentence then waited 14 s for it. Returns the model unloaded, or None.
    Never raises."""
    try:
        cols = list(collections)
        # THE SEARCH'S OWN SET (München, 2026-11-09, on c26cb21): the chat
        # model reads the query's language restriction and, under Quality,
        # MADLAD translates the query BEFORE the query encoders embed it
        # (app/ask/language_plan.py `plan`); left out of the count, MADLAD loaded
        # inside the search onto a full card and the reclaimer took chat or
        # a query encoder (search 41-46 s against 24-32 s)
        search_set = list(_query_encoders(cols))
        search_set += [key for role, key, _w in _answer_models(cols, speed=speed)
                       if role == "chat" or role == "translation"]
        missing = [(s, m) for s, m in search_set if _loaded(s, m) is False]
        if not missing:
            return None
        needs = 0
        for s, m in missing:
            size = model_load.size_vram(s, m)
            if size is None:
                return None                   # never seen loaded: nothing to tell from
            needs += size
        server = missing[0][0]
        free = _free(server)
        if free is None:
            return None
        # THE ROOM'S ORDER (docs/notes/room-order.md §4.1, replacing spec 3's own step): what the
        # search does not use gives the room — the voice too, needed only for the reading, in its
        # place in the order (needed soon: after every model that is not, by its cost to bring back)
        tts = _tts()
        used_by_question = set(_query_encoders(cols)) | {key for role, key, _w in _answer_models(cols, speed=speed)
                                                         if role != "text to speech"}
        out = _lru_outcome(server, needs, used_by_question, "the search's own models")
        if out is not None and tts is not None and tts[0] == server and tts[1] in out.unloaded:
            _say("info", f"question: {tts[1]} unloaded before the search — its query encoders need "
                         f"{needs // 2**20:,} MiB, {max(0, free) // 2**20:,} MiB free under the line; "
                         f"loaded again for the reading")
            return tts[1]
    except Exception:   # noqa: BLE001 — the search goes on as before
        return None
    return None


def after_search(collections: Iterable[Any], *, speed: bool = False,
                 background: bool = True, ahead: Ahead | None = None) -> threading.Thread | None:
    """The search is over: the answer's models on the card (spec 4), on a
    thread of its own so the results are not held. THE QUERY ENCODERS STAY
    unless the answer's missing models do not fit beside them — then the
    largest go first, only as many as the room needs (München, 2026-11-09,
    on a2aaf67: unloaded after every search, each Ask paid 4–5 cold query
    encoders, 5–14 s each, 24–32 s of its search; a second question within
    the five minutes paid them again). Where the room cannot be told (no
    probe, a size never seen) they go, as the spec first said. Returns the
    thread (None when `background` is False)."""
    cols = list(collections)
    if ahead is not None:
        ahead.stop()                # the search is over: from here this decides, with its evictions

    def run() -> None:
        if ahead is not None:
            # a model already on its way has its room: counted missing, it
            # would cost a query encoder that room a second time
            from app.engines import model_evict
            ahead.join(room_timings.get("ahead_for_s") + model_evict.late_s())
        answer = _answer_models(cols, speed=speed)
        missing = [(role, key, warm) for role, key, warm in answer if _loaded(*key) is False]
        if missing:
            server = missing[0][1][0]
            sizes = [model_load.size_vram(*key) for _r, key, _w in missing]
            free = _free(server)
            need = None if free is None or any(z is None for z in sizes) else sum(sizes) - free
            if need is not None and need > 0 and _lru_room(
                    server, sum(sizes), {key for _r, key, _w in answer}, "the answer's models"):
                need = 0                      # made in the room's order
            from app.engines import model_evict
            # IN EMBED MODE A QUERY ENCODER IS AN EMBEDDER, AND STAYS (operator, 2026-12-17: "the embedders
            # have the priority"): the answer's models take what is idle, else wait (`late_s`)
            encoders = [] if model_evict.embed_mode() else [
                (s, m) for s, m in _query_encoders(cols)
                if _loaded(s, m) is True and not model_pins.read_pinned(s, m)]
            # THE ROOM'S ORDER (docs/notes/room-order.md §4.1, replacing spec 4's "the largest first"):
            # the cheapest to bring back first and the biggest last, only as many as the room needs
            encoders = _in_order(encoders)
            gone = []
            # A FINISHED STAGE'S MODEL IS NEVER STOPPED FOR BEING DONE (operator, 2026-12-10, item 3: "Both:
            # parked where possible, else paged"; app/ask/question_chain.py): with a person's question's chain
            # live, a query encoder is parked where its run is admitted, else left loaded, unprotected, for
            # the answer's own load to page (or, where the mode does not page, to stop as any load of it)
            chained = question_chain.live()
            for s, m in encoders:
                if need is not None and need <= 0:
                    break
                try:
                    gave = _park(s, m) if chained else (
                        (model_load.size_vram(s, m) or 0) if model_load.unload(s, m) else None)
                    if gave is not None:
                        gone.append(m)
                        if need is not None:
                            need -= gave
                except Exception:   # noqa: BLE001 — left to the reclaimer
                    pass
            if gone:
                _say("info", f"question: query encoder(s) {', '.join(gone)} "
                             f"{'parked' if chained else 'unloaded'} after the search — "
                             f"the answer's {', '.join(k[1] for _r, k, _w in missing)} need the room")
        for _role, _key, warm in missing:
            try:
                warm()
            except Exception:   # noqa: BLE001 — loaded at its first request instead
                pass
    run = query_trace.ahead(run)      # the answer's models, ahead of the answer
    if not background:
        run()
        return None
    t = threading.Thread(target=run, name="question-after-search", daemon=True)
    t.start()
    return t
