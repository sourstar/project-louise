"""THE ORDER IN WHICH THE CARD'S ROOM IS MADE — one decision for every path
that gives room back (docs/notes/room-order.md §4; operator, 2026-12-23: "No
patch is admitted, only a design fix").

The operator's rules, verbatim (voice-first §13, §14, §16): "unloading the 35
billion is really the last resort. You literally unload anything else before
reaching that point"; "The background is to have the combination that has the
lowest cost to bring back what you are moving out to make room"; and the
models "obbligatori o che comunque saranno usati a breve" are unloaded "in
ordine di costo … lo scarico per ultimo il più grosso". Until this module each
path ordered by itself, oldest real use first: on 2026-12-23 10:51Z, a second
after the switch to query mode loaded the 35B, a corpus embedding's load
unloaded it ("last used 16.5 h ago"), and a 616 MiB preload did again.

WHAT IT DECIDES, once the constraints have kept what they keep (K1–K14 of the
note: pins, nothing beside work, a question's own models, B3, embed mode's
line, the host's floor — they stay in their callers, and decide first):

1. B2 IN QUERY MODE (`allowed`): a load that is no person's question's takes
   room only from models of ITS OWN TIER AND BELOW (`resident.TIER_OF`, the one
   table: 1 chat, translation, speech; 2 query encoders, rerankers; 3 the
   rest). A higher tier's model is kept, and where the room cannot be made
   without it the load is deferred. A person's question pre-empts as before.
2. THE ORDER (`order`): the models NOT needed soon first, by GreedyDual-Size
   (Cao & Irani, USITS 1997): H = L(last use) + cost_cold / GiB, the lowest
   first; then the models needed soon (`needed_soon`), the cheapest to bring
   back cold first, the biggest last, Bélády's MIN (1966) between equals —
   a live question's model needed furthest ahead goes first. Within that
   order, a model that parks gives way before any that is stopped (a move
   before an unload: its return is a copy, its cold load a load). No name is
   in the rule: the 35B falls last by its own cost (39.7 s measured).
3. NOTHING IS UNLOADED IF EVERY ALLOWED MOVE TOGETHER WOULD NOT MAKE THE ROOM:
   the callers keep that check (`model_evict.make_room`, `victims`).

PAGING is not a move of one model: the driver moves idle memory to the host
when a load is let over the line, and `model_evict` decides where it may be
(the rule of the mode, nothing beside work, the floor). Where paging is open
it is tried before any model gives way, as it was: measured, a paged model
comes back cheaper than a parked one (bge-m3: 1.1 s against 11.8 s, the card
gate's wait; voice-first §9). A model whose parked return is cheaper than its
paged one would be parked first instead; none is measured so.

THE COSTS (`bring_back`): the median time to the model's first useful output
after it was met paged, parked or cold, from the node's question traces
(`app/model_costs.json`, written by `tools/measure/paged_or_parked.py
--write`, as `app/model_loads.json` is written from the profile). Unmeasured,
estimated and said so: paged, size ÷ 3 GiB/s; parked, size ÷ 16 GiB/s + 0.3 s;
cold, the profile's `cold_max_s`, else a third of the load bound.

L, GreedyDual-Size's inflation, lives in node.sqlite (`INFLATION_KEY`) as a
short series of (when, L): the web and the worker both make room and age the
models on one clock; a model's H uses the L in force at its last real use.

STANDARDS: GreedyDual-Size, the standard for caches whose objects differ in
size and in the cost to fetch again; Bélády's MIN where the future is known,
as a question's fixed chain makes it. NOT ADOPTED: the optimal subset (a
knapsack over the loaded models); it pays with many models to choose from,
and a card holds about ten — written down here to be revisited.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

GIB = 1 << 30
#: the measured costs, shipped with the code (`tools/measure/paged_or_parked.py --write`)
COSTS_FILE = Path(__file__).resolve().parents[1] / "model_costs.json"
#: the estimates where nothing is measured (docs/notes/room-order.md §4.2)
PAGED_GIB_S = 3.0
PARKED_GIB_S = 16.0
PARKED_FIXED_S = 0.3
#: node.sqlite control: GreedyDual-Size's L as [(when, L)], and how many points are kept
INFLATION_KEY = "room_inflation"
INFLATION_KEEP = 200
PAGED, PARKED, COLD = "paged", "parked", "cold"


@dataclass(frozen=True)
class Facts:
    """What the order knows of one loaded model."""
    tier: int
    cold_s: float               # seconds to its first output after an unload
    cold_measured: bool
    needed: bool                # needed soon (`needed_soon`)
    ahead: int | None = None    # a live question's next use, in stages (None: no question's)

    def said(self) -> str:
        return f"~{self.cold_s:.1f} s back cold" + ("" if self.cold_measured else ", estimated")


@dataclass(frozen=True)
class Plan:
    """The candidates in the order they give way, and what the order kept."""
    order: tuple[Any, ...] = ()
    kept: tuple[tuple[str, str], ...] = ()
    facts: dict[str, Facts] = field(default_factory=dict)

    def says(self, model: str) -> str:
        f = self.facts.get(model)
        return "" if f is None else (("needed soon, " if f.needed else "") + f.said())


# ── the costs ───────────────────────────────────────────────────────────────
_costs: list[Any] = [None, None]          # (the file's sha-less mtime key, the table)


def _table() -> dict[str, dict[str, float]]:
    """model -> state -> seconds, from COSTS_FILE; {} where there is none.
    Read again when the file's size or time changes (a cache of a file shipped
    with the code: a stale hit costs an estimate, never a wrong move)."""
    try:
        st = COSTS_FILE.stat()
        key = (st.st_size, st.st_mtime_ns)
    except OSError:
        return {}
    if _costs[0] != key:
        out: dict[str, dict[str, float]] = {}
        try:
            raw = json.loads(COSTS_FILE.read_text(encoding="utf-8"))
            for m, row in (raw.get("models") or {}).items():
                for state, v in (row or {}).items():
                    if isinstance(v, dict) and isinstance(v.get("ms"), (int, float)) and v["ms"] > 0:
                        out.setdefault(str(m), {})[str(state)] = float(v["ms"]) / 1000.0
        except (OSError, ValueError, TypeError, AttributeError):
            out = {}
        _costs[0], _costs[1] = key, out
    return _costs[1]


def _cold_profile(model: str) -> float | None:
    from app.engines import model_load
    try:
        raw = json.loads(model_load.BOUNDS_FILE.read_text(encoding="utf-8"))
        v = (raw.get("models") or {}).get(model) or {}
        got = v.get("cold_max_s")
        return float(got) if isinstance(got, (int, float)) and got > 0 else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def bring_back(model: str, state: str, size: int) -> tuple[float, bool]:
    """(seconds to `model`'s first output once met `state`, measured?)."""
    got = _table().get(model, {}).get(state)
    if got is not None:
        return got, True
    if state == PAGED:
        return size / GIB / PAGED_GIB_S, False
    if state == PARKED:
        return size / GIB / PARKED_GIB_S + PARKED_FIXED_S, False
    cold = _cold_profile(model)
    if cold is not None:
        return cold, False
    from app.engines import model_load
    return model_load.load_timeout_s(model) / 3.0, False


# ── the tier, and what is needed soon ───────────────────────────────────────
def is_chat(model: str) -> bool:
    """A chat model: by its name (`chat_group.is_chat`), or one platform.toml
    names as a mode's chat model or the describer (`chat_group.named`)."""
    from app.engines import chat_group
    if chat_group.is_chat(model):
        return True
    try:
        return model in chat_group.named()
    except Exception:   # noqa: BLE001 — unread: by its name alone
        return False


def tier(server: str, model: str, current: Iterable[Any] | None = None) -> int:
    """The model's tier in THE table: a chat model 1; a model the node's files
    name (`resident.whole_set`) its roles' first tier; any other 3."""
    from app.engines import resident
    if is_chat(model):
        return 1
    rs = [r for r in (resident.whole_set() if current is None else current)
          if r.server == server and r.model == model]
    return min((resident.tier_of(r)[0] for r in rs), default=3)


def _embedding_now() -> set[str]:
    """The collections with documents in flight or waiting (the worker's own
    feeders; empty in a process that embeds none)."""
    try:
        from app.store import stats
        return {n for n, f in stats.recorder().feeders().items() if f.get("in_flight") or f.get("backlog")}
    except Exception:   # noqa: BLE001 — unread: none known
        return set()


def needed_soon(server: str, models: Iterable[str], *, current: Iterable[Any] | None = None,
                mode: str | None = None, embedding: set[str] | None = None,
                scope: set[str] | None = None) -> set[str]:
    """Of `models` on `server`, those needed soon, by the node's mode
    (docs/notes/room-order.md §4.4):
      query  — the mode's own chat model, MADLAD, the TTS, the last
               question's collections' query encoders and rerankers (§4.5);
      embed  — the document encoder of each collection with documents in
               flight or waiting;
      custom — the union of both.
    A live question's chain and the microphone's voices are kept by their own
    constraints (`next_use`; the voices' pins). `mode`, `embedding`, `scope`
    and `current`: read when None."""
    from app.engines import model_evict, resident
    models = set(models)
    current = [r for r in (resident.whole_set() if current is None else current) if r.server == server]
    if mode is None:
        mode = "embed" if model_evict.embed_mode() else "query" if model_evict.query_mode() else "custom"
    out: set[str] = set()
    if mode in ("query", "custom"):
        try:
            from app.store import config
            own = config.chat_model_for(mode)                # the mode's own chat model, never the others
        except Exception:   # noqa: BLE001 — unread: the set's chat role below
            own = ""
        out |= {m for m in models if m == own}
        if scope is None:
            from app.store import node_state
            try:
                scope = node_state.last_question_scope() or set()
            except Exception:   # noqa: BLE001 — unread: none of a collection's is needed
                scope = set()
        for r in current:
            roles = set(r.roles)
            # the set's chat role is the mode's chat model (`resident.wanted` adds that one alone)
            if roles & {"chat", "translation", "text to speech"}:
                out.add(r.model)
            elif roles & {"query encoder", "reranker"} and scope & set(r.collections):
                out.add(r.model)
    if mode in ("embed", "custom"):
        busy = _embedding_now() if embedding is None else embedding
        out |= {r.model for r in current if "encoder" in r.roles and busy & set(r.collections)}
    return out & models


def facts(server: str, loaded: Iterable[Any], *,
          next_use: Callable[[str], int | None] | None = None, **read: Any) -> dict[str, Facts]:
    """Every candidate's facts, the mode and the set read once."""
    from app.engines import resident
    loaded = list(loaded)
    current = read.pop("current", None)
    current = resident.whole_set() if current is None else list(current)
    needed = needed_soon(server, (v.model for v in loaded), current=current, **read)
    out = {}
    for v in loaded:
        cold, measured = bring_back(v.model, COLD, v.size)
        ahead = next_use(v.model) if next_use is not None else None
        out[v.model] = Facts(tier(server, v.model, current), cold, measured,
                             v.model in needed or ahead is not None, ahead)
    return out


# ── GreedyDual-Size's inflation ─────────────────────────────────────────────
def _series(raw: str | None) -> list[tuple[float, float]]:
    try:
        return sorted((float(t), float(v)) for t, v in json.loads(raw or "[]"))
    except (TypeError, ValueError):
        return []


def inflation() -> list[tuple[float, float]]:
    """The series of (when, L), oldest first; [] where unread."""
    try:
        from app.store import db, node_state
        with closing(node_state.connect()) as c:
            return _series(db.get_control(c, INFLATION_KEY))
    except Exception:   # noqa: BLE001 — unread: L is 0
        return []


def at(series: list[tuple[float, float]], when: float | None) -> float:
    """L in force at `when` (None, never used: 0)."""
    got = 0.0
    if when is None:
        return got
    for t, v in series:
        if t > when:
            break
        got = v
    return got


def h(f: Facts, size: int, last_used: float | None, series: list[tuple[float, float]]) -> float:
    """GreedyDual-Size's H: L at the model's last use + its cold cost per GiB."""
    return at(series, last_used) + f.cold_s / max(size / GIB, 1 / 1024)


def gave_way(values: Iterable[float], *, now: float | None = None) -> None:
    """L rises to the highest H of the models that gave way; it never falls."""
    values = list(values)
    if not values:
        return
    to, now = max(values), time.time() if now is None else now
    try:
        from app.store import db, node_state
        with closing(node_state.connect()) as c:
            series = _series(db.get_control(c, INFLATION_KEY))
            if series and series[-1][1] >= to:
                return
            db.set_control(c, INFLATION_KEY, json.dumps((series + [(now, to)])[-INFLATION_KEEP:]))
    except Exception:   # noqa: BLE001 — a lost rise ages nothing: the order stays sound
        pass


# ── the decision ────────────────────────────────────────────────────────────
def key(v: Any, f: Facts, series: list[tuple[float, float]]) -> tuple:
    """One candidate's place (a `model_evict.Loaded`): every model not needed
    soon before any needed one; within each, idle before busy (a busy one is a
    candidate only to a person's question: "after every idle one", 12-07) and a
    parked one, which holds little, after every loaded one; then the
    not-needed by H, the needed cheapest cold first and the biggest last,
    Bélády between equals."""
    if f.needed:
        rank = (round(f.cold_s, 3), v.size, -(f.ahead if f.ahead is not None else 1 << 30))
    else:
        rank = (round(h(f, v.size, v.last_used, series), 6), -v.size, 0)
    return (f.needed, bool(getattr(v, "busy", False)), bool(getattr(v, "parked", False)), *rank, v.model)


def allowed(v: Any, f: Facts, *, loading_tier: int | None, question: bool, query: bool) -> str | None:
    """Why B2 keeps `v` from this load, or None where it may give way."""
    if question or not query or loading_tier is None or f.tier >= loading_tier:
        return None
    return f"tier {f.tier}, above the load's tier {loading_tier}: the question's path stays (B2)"


def plan(server: str, loaded: Iterable[Any], *, loading: Iterable[str] = (), question: bool = False,
         next_use: Callable[[str], int | None] | None = None, query: bool | None = None,
         series: list[tuple[float, float]] | None = None, **read: Any) -> Plan:
    """THE ORDER in which `loaded` (the candidates the constraints left, each
    a `model_evict.Loaded`) give `server`'s card their room to `loading`, and
    what B2 kept. `question`: the load is a person's question's. Pure but for
    its reads (the mode, the set, the costs, L), each overridable. Never
    raises: where a read fails, the smallest first and the biggest last."""
    loaded = [v for v in loaded if v.size > 0]
    try:
        return _plan(server, loaded, loading=loading, question=question, next_use=next_use, query=query,
                     series=series, **read)
    except Exception:   # noqa: BLE001 — the facts unread: the smallest first, the biggest last, nothing kept
        return Plan(tuple(sorted(loaded, key=lambda v: (bool(getattr(v, "busy", False)),
                                                        bool(getattr(v, "parked", False)), v.size, v.model))),
                    (), {})


def _plan(server: str, loaded: list[Any], *, loading: Iterable[str], question: bool,
          next_use: Callable[[str], int | None] | None, query: bool | None,
          series: list[tuple[float, float]] | None, **read: Any) -> Plan:
    from app.engines import model_evict
    fs = facts(server, loaded, next_use=next_use, **read)
    if query is None:
        query = model_evict.query_mode()
    loading = list(loading)
    lt = max((tier(server, m, read.get("current")) for m in loading), default=None) if loading else None
    kept, cand = [], []
    for v in loaded:
        why = allowed(v, fs[v.model], loading_tier=lt, question=question, query=query)
        (kept.append((v.model, why)) if why else cand.append(v))
    series = inflation() if series is None else series
    ordered = sorted(cand, key=lambda v: key(v, fs[v.model], series))
    # A MOVE BEFORE AN UNLOAD: within the order, the ones that park first
    # (one already parked has nothing left to park: it can only be stopped)
    def moves(v: Any) -> bool:
        return bool(getattr(v, "parks", False)) and not getattr(v, "parked", False)
    ordered = [v for v in ordered if moves(v)] + [v for v in ordered if not moves(v)]
    return Plan(tuple(ordered), tuple(kept), fs)


def rise(p: Plan, gone: Iterable[Any], series: list[tuple[float, float]] | None = None) -> None:
    """After the moves: L rises to the H of the not-needed models that gave way."""
    series = inflation() if series is None else series
    gave_way(h(p.facts[v.model], v.size, v.last_used, series)
             for v in gone if v.model in p.facts and not p.facts[v.model].needed)
