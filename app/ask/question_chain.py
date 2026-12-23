"""A QUESTION'S CHAIN (the operator, 2026-12-10, item 3 of
docs/notes/paging-bounded.md, verbatim: "the query has a definite workflow;
every module can be pre-loaded while the previous is processing and
unloaded afterwards. At the end the first model of the chain is loaded
again"; and how a finished stage's model leaves: "Both: parked where
possible, else paged").

A person's question meets its models in a fixed order of STAGES: `heard`
(the microphone's voice activity and speech to text, a spoken question
only), `search` (chat reads the language, the translation model under
Quality, the query encoders, the rerankers), `answer` (chat) and `voice`
(text to speech). One chain per person (the relay's owner) in this process.
A step of a later stage moves it on; a step of an earlier stage, or of the
same stage once the answer is written, is the next question's, which
starts a chain of its own.

PROTECTED (`protected`): the models of the stage running and of the next
one, and a model the chain used before and uses again later (chat, from
the language to the answer). After the last stage the next is the chain's
first model. Every other model of the chain — a finished stage's, or one
two stages ahead — is no longer kept: it gives way when a load needs its
room, in the order `next_use` gives `model_evict.eligible` (Belady's: the
one needed furthest ahead first, a finished one before any) and in the way
`model_evict.make_room` gives it (parked where its run is admitted, else
paged where the mode pages; stopped only where the host's floor refuses
the page, or the mode unloads). Nothing is stopped for being done.

THE END (`end`): when the answer is written the chain's first model is
loaded again — a spoken question's first stage (voice activity and speech
to text, both small), a typed one's first model (chat) — as Louise's own
load, not the question's (`model_use.not_work`, as the keeper's preload: no
question's priority, so it pre-empts nothing and waits for work as any
load does), on a thread of its own. A chain with no step for CHAIN_IDLE_S
is dropped — one not ended only while no step of a question runs here
either, so a long answer keeps it.

WHILE A CHAIN IS LIVE, A LOAD THAT IS NO QUESTION'S keeps its running and
next stages too (model_evict `room_before_load`): the end's own reload
must not stop the voice an earlier question loaded and this one meets
next.

STANDARD NOT ADOPTED, written down (CLAUDE.md, "do not reinvent the
wheel"): a pipeline's prefetch with Belady eviction over a known reference
string is the textbook form (Belady 1966; the "lookahead" of a
compiler-scheduled cache, Cao et al. 1995 "integrated prefetching and
caching"). Their optimal joint schedule pays only with many stages to
schedule and a cost model per load; here four stages run one after the
other and the card's own rules decide each load.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from app.engines import room_timings

#: the stages of a question, in the order it meets them
STAGES = ("heard", "search", "answer", "voice")
#: a chain with no step for this long is dropped (the reader left it)
CHAIN_IDLE_S = 120.0

Key = tuple[str, str]
Warm = Callable[[], object]


@dataclass
class Chain:
    """One person's question: each stage's models in the order of use (a
    stage not yet known is empty), the stage running (`at`), and the warm
    of each model, for the reload at the end."""
    owner: str
    stages: dict[str, list[Key]] = field(default_factory=lambda: {s: [] for s in STAGES})
    at: int = 0
    warms: dict[Key, Warm] = field(default_factory=dict)
    touched: float = 0.0
    ended: bool = False

    def order(self) -> list[tuple[int, Key]]:
        """(stage index, model) of every use, in order."""
        return [(i, k) for i, s in enumerate(STAGES) for k in self.stages[s]]

    def first(self) -> list[Key]:
        """THE FIRST MODEL OF THE CHAIN, loaded again at its end: a spoken
        question's first stage whole (voice activity and speech to text,
        asked within a second of each other), otherwise the first model."""
        if self.stages["heard"]:
            return list(self.stages["heard"])
        uses = self.order()
        return [uses[0][1]] if uses else []

    def _next_stage(self) -> int | None:
        """The index of the next stage with models; None after the last."""
        for i in range(self.at + 1, len(STAGES)):
            if self.stages[STAGES[i]]:
                return i
        return None

    def protected(self) -> set[Key]:
        """The running stage's models, the next stage's (the first model
        after the last stage), and a model used before `at` that is used
        again after it."""
        out = set(self.stages[STAGES[self.at]])
        nxt = self._next_stage()
        out |= set(self.stages[STAGES[nxt]]) if nxt is not None else set(self.first())
        if self.ended:
            out |= set(self.first())          # loaded again for the next question
        before = {k for i, k in self.order() if i < self.at}
        after = {k for i, k in self.order() if i > self.at}
        return out | (before & after)

    def next_use(self, key: Key) -> int | None:
        """In how many stages from the running one `key` is used next (0:
        now); None where the chain does not use it again."""
        ahead = [i - self.at for i, k in self.order() if k == key and i >= self.at]
        if ahead:
            return min(ahead)
        if key in self.first() and self._next_stage() is None:
            return len(STAGES) - self.at      # the first model, after the last stage
        return None


_lock = threading.Lock()
_chains: dict[str, Chain] = {}


def _live(now: float) -> list[Chain]:
    """The chains still live (under `_lock`): the idle ones dropped. One
    not ended yet is idle only while no step of a question runs in this
    process either (`dispatch.quiet_s`): an answer written for longer than
    CHAIN_IDLE_S keeps its chain, and its end still reloads (architecture's
    review of 71e8478e)."""
    stale = [o for o, c in _chains.items() if now - c.touched > room_timings.get("chain_idle_s")]
    if stale and any(not _chains[o].ended for o in stale) and _quiet_s() <= room_timings.get("chain_idle_s"):
        stale = [o for o in stale if _chains[o].ended]
    for owner in stale:
        _chains.pop(owner, None)
    return list(_chains.values())


def _quiet_s() -> float:
    """How long this process has run no step of a question (inf unread)."""
    try:
        from app.rage import dispatch
        return dispatch.quiet_s()
    except Exception:   # noqa: BLE001 — unread: the chain's own idle time decides
        return float("inf")


def step(owner: str, stage: str, models: Iterable[tuple[Key, Warm | None]],
         ahead: dict[str, Iterable[tuple[Key, Warm | None]]] | None = None, *,
         clock: Callable[[], float] = time.monotonic) -> None:
    """The question of `owner` is at `stage`, which uses `models` ((server,
    model), warm) in that order; `ahead`: the models of later stages known
    now (the answer's chat and the voice, from the search). A stage before
    the running one, or the same one once the chain has ended, starts a new
    chain; the voice after the answer's end is the same question's. Never
    raises."""
    if not owner or stage not in STAGES:
        return
    try:
        i = STAGES.index(stage)
        now = clock()
        with _lock:
            _live(now)
            c = _chains.get(owner)
            if c is None or i < c.at or (c.ended and i == c.at):
                c = _chains[owner] = Chain(owner)
            c.at = i
            c.touched = now
            for s, ms in [(stage, models), *((ahead or {}).items())]:
                if s not in STAGES or (s != stage and STAGES.index(s) <= i):
                    continue
                keys: list[Key] = []
                for key, warm in ms:
                    if key not in keys:
                        keys.append(key)
                    if warm is not None:
                        c.warms[key] = warm
                if keys:
                    c.stages[s] = keys
    except Exception:   # noqa: BLE001, S110 — a chain never takes its question down
        pass


def owner_of(viewer: object) -> str:
    """The person a request is from, as the relay keys its jobs
    (`web._relay_owner`): "role:name", "nobody" without a viewer."""
    return f"{viewer.role}:{viewer.name}" if viewer is not None else "nobody"   # type: ignore[attr-defined]


def live() -> bool:
    """Whether a question's chain is live in this process."""
    with _lock:
        return bool(_live(time.monotonic()))


def protected() -> set[Key]:
    """Every live chain's protected models (`Chain.protected`): a second
    person's running stage is kept from the first one's loads too."""
    with _lock:
        return set().union(*(c.protected() for c in _live(time.monotonic())))


def models() -> set[Key]:
    """Every model of a live chain, protected or not."""
    with _lock:
        return {k for c in _live(time.monotonic()) for _i, k in c.order()}


def next_use(key: Key) -> int | None:
    """In how many stages a live chain uses `key` next (the nearest of
    them); None where none does (`model_evict.eligible`)."""
    with _lock:
        uses = [n for c in _live(time.monotonic()) if (n := c.next_use(key)) is not None]
    return min(uses) if uses else None


def end(owner: str, *, background: bool = True,
        loaded: Callable[[Key], bool | None] | None = None) -> threading.Thread | None:
    """THE CHAIN'S END: its first model loaded again, where it is not on the
    card (`loaded` False; a parked one is not), as Louise's own load. The
    chain stays live for its voice, then is dropped as idle. Returns the
    thread (None when nothing is to load, or not `background`). Never
    raises."""
    with _lock:
        c = _chains.get(owner)
        if c is None or c.ended:
            return None
        c.ended = True
        todo = [(k, c.warms.get(k)) for k in c.first()]
    if loaded is None:
        loaded = _on_card
    todo = [(k, w) for k, w in todo if w is not None and loaded(k) is False]
    if not todo:
        return None

    def run() -> None:
        from app.engines import model_use
        with model_use.not_work():
            for _key, warm in todo:
                try:
                    warm()
                except Exception:   # noqa: BLE001, S110 — the next question loads it
                    pass
    if not background:
        run()
        return None
    t = threading.Thread(target=run, name="question-chain-end", daemon=True)
    t.start()
    return t


def _on_card(key: Key) -> bool | None:
    """Whether `key` is on the card: listed and not parked; None unread."""
    from app.engines import model_load
    server, model = key
    ids = model_load.loaded_models(server, 0.0)
    if ids is None:
        return None
    return model in ids and model not in model_load.parked(server)


def reset() -> None:
    """Tests: no chain."""
    with _lock:
        _chains.clear()
