"""A COLLECTION'S OWN FETCHING PARAMETERS (the operator, 2026-11-30: "Add
fetching parameters per source (collection) like num parallel connections,
retry delay, max requests per day").

Desired state in the collection's file (07 §7.8; invariant 10's tier 2), its
`[fetch]` table:

    [fetch]
    connections = 2              # at most this many at once on each endpoint
    retry_delay_s = 60           # the first wait after an origin's episode
    max_requests_per_day = 50000 # requests a day, then the pass defers

- `connections` is the COLLECTION's own bound, on each endpoint: its own
  semaphore keyed by (its manifest, the endpoint), taken BEFORE the
  endpoint's, which stays the origin's (the spec's and the endpoint's
  max_conns) — two collections with other counts on one endpoint each keep
  theirs, and together never pass the origin's (Architecture, reviewing
  #1087). A worker waiting for its collection's turn holds no origin slot.
- `retry_delay_s` is backoff.py's base (`backoff_base_s`): the first wait's
  ceiling, doubling each attempt, Retry-After winning whatever its size.
- `max_requests_per_day` caps the REQUESTS A PASS STARTS ON THE SOURCE in a
  UTC day: a file and its sidecar are one each, a unit is one (its own
  inner requests, the Met's images on their own host, aside). Past it, the
  pass plans no further file and the rest stays pending for the next day:
  deferred, nothing written. Counted per collection per day in its control
  table (measured state, as the mirror benchmark is).

- `requests_per_second` PINS the rate of request starts on each endpoint
  (a unit is one, as above): the AIMD's start and ceiling (app/acquire/
  aimd.py), never above the origin's own stated rate (`origin_max_rps`).
  `connections` stands in for the node's `[transfer] per_endpoint` on this
  collection's passes, never above the origin's `max_conns` (operator,
  2026-12-04: "increase the number of connections so to have 45 requests
  per second (30 connections?)").
- `trial = true` makes those two a TRIAL (operator, 2026-12-04: "After the
  first refusal report and revert to the working logic"): the FIRST refusal
  on an endpoint ends it at once — the endpoint's rate back to the spec's
  (the in-flight pass's next starts included), said in the log, and the
  trial's values no longer applied (`applied`) until they change. Its
  outcome is node state (`state/node.sqlite`, keyed by the collection's
  manifest), written from the worker thread that met the refusal, as the
  AIMD's kept rate is.

`effective_spec` is THE resolution (invariant 10: what is shown anywhere
comes from the function the engine uses), with `applied` before it.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from typing import Any

KEYS = ("connections", "retry_delay_s", "max_requests_per_day", "requests_per_second", "trial",
        "refresh")
#: HOW OFTEN THIS PEER ASKS THE SOURCE, once the collection is made (operator,
#: 2026-12-22: "The update frequency from source can be set by each peer, or
#: not be set at all relying on the p2p seeding. The default template shall
#: have a monthly frequency; the legal template a weekly frequency"). "off":
#: never asked again; what changes arrives from the peers. The file's
#: `refresh` wins; absent, the plugin's template's (`REFRESH`: "monthly",
#: "weekly" for the four legal plugins). `refresh_of` is THE resolution.
REFRESHES = {"weekly": 7 * 24 * 3600, "monthly": 30 * 24 * 3600, "off": None}
DEFAULT_REFRESH = "monthly"
CONTROL_KEY = "fetch_requests"
#: the node store's key prefix of a trial's outcome (`trial_state`), keyed on
#: the manifest's PATH: the node store names it too (`node_state.FETCH_TRIAL_KEY`),
#: a rename moves it with the folder, and a forget KEEPS it — a re-creation's
#: successor takes the name and must not try a refused rate again
#: (tests/hold/test_rename.py holds the two keys equal)
TRIAL_KEY = "fetch_trial"
#: what a trial tries
TRIED = ("connections", "requests_per_second")


@dataclass(frozen=True)
class FetchSettings:
    connections: int | None = None
    retry_delay_s: float | None = None
    max_requests_per_day: int | None = None
    requests_per_second: float | None = None
    trial: bool = False
    refresh: str | None = None

    def stated(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in KEYS if getattr(self, k) not in (None, False)}

    def tried(self) -> dict[str, Any]:
        """A trial's values, which name it: changed, it is another trial."""
        return {k: getattr(self, k) for k in TRIED if getattr(self, k) is not None} if self.trial else {}


def parse(raw: Any, where: str) -> FetchSettings | None:
    """The file's `[fetch]` table, or None where it states none. Refused (a
    ValueError naming the file) for an unknown key or a value out of range."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: [fetch] is a table of {', '.join(KEYS)}")
    unknown = sorted(set(raw) - set(KEYS))
    if unknown:
        raise ValueError(f"{where}: [fetch] has no {', '.join(unknown)}; it takes {', '.join(KEYS)}")

    def whole(k: str) -> int | None:
        v = raw.get(k)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise ValueError(f"{where}: [fetch] {k} is a whole number of at least 1, got {v!r}")
        return v
    def above_zero(k: str, what: str) -> float | None:
        v = raw.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
            raise ValueError(f"{where}: [fetch] {k} is a number of {what} above 0, got {v!r}")
        return float(v) if v is not None else None
    trial = raw.get("trial", False)
    if not isinstance(trial, bool):
        raise ValueError(f"{where}: [fetch] trial is true or false, got {trial!r}")  # noqa: TRY004 — the file's error, as above
    refresh = raw.get("refresh")
    if refresh is not None and refresh not in REFRESHES:
        raise ValueError(f"{where}: [fetch] refresh is {', '.join(repr(k) for k in REFRESHES)}, "
                         f"got {refresh!r}")
    got = FetchSettings(connections=whole("connections"),
                        retry_delay_s=above_zero("retry_delay_s", "seconds"),
                        max_requests_per_day=whole("max_requests_per_day"),
                        requests_per_second=above_zero("requests_per_second", "requests a second"),
                        trial=trial, refresh=refresh)
    if trial and not got.tried():
        raise ValueError(f"{where}: [fetch] trial = true tries {' or '.join(TRIED)}, and it states neither")
    return got


def template_refresh(plugin) -> str:
    """The plugin's template's refresh: its `REFRESH`, monthly where it
    states none (the default template)."""
    got = getattr(plugin, "REFRESH", None)
    return got if got in REFRESHES else DEFAULT_REFRESH


def refresh_of(collection) -> str:
    """How often this peer asks `collection`'s source once it is made: the
    file's `[fetch] refresh`, else its plugin's template's."""
    stated = getattr(getattr(collection, "fetch", None), "refresh", None)
    if stated is not None:
        return stated
    from app.engines.collections import PLUGIN_REGISTRY
    return template_refresh(PLUGIN_REGISTRY.get(getattr(collection, "plugin", None)))


def refresh_period_s(collection) -> float | None:
    """The seconds between two refreshes; None for "off"."""
    return REFRESHES[refresh_of(collection)]


def effective_spec(spec, settings: FetchSettings | None):
    """The spec as this collection fetches it: its etiquette with the file's
    `retry_delay_s`, `requests_per_second` (the AIMD's start and ceiling,
    under the origin's `origin_max_rps`) and `connections` (in place of the
    node's per_endpoint; its own semaphore, `connections_key`, as well), and
    for a trial the etiquette it reverts to (`before_trial`). Pass the
    `applied` settings: a trial already ended is not applied."""
    if settings is None or spec is None or spec.etiquette is None:
        return spec
    et = spec.etiquette
    changes: dict[str, Any] = {}
    if settings.retry_delay_s is not None:
        changes["backoff_base_s"] = settings.retry_delay_s
    if settings.requests_per_second is not None:
        rps = settings.requests_per_second
        if et.origin_max_rps:
            rps = min(rps, float(et.origin_max_rps))
        changes.update(aimd_start_rps=rps, aimd_max_rps=rps)
    if settings.connections is not None:
        changes["connections"] = settings.connections
    if settings.tried():
        changes["before_trial"] = et
    return replace(spec, etiquette=replace(et, **changes)) if changes else spec


def trial_key(collection) -> str:
    """The trial's key: its collection's manifest path (its physical
    identity, CLAUDE.md) — in the node store, and for the pass it runs in
    (app/acquire/engine.py `_trial_pass`)."""
    return f"{TRIAL_KEY}:{getattr(collection, 'manifest_path', '')}"


def trial_state(collection) -> dict[str, Any] | None:
    """This collection's trial outcome kept in the node store, or None."""
    from contextlib import closing

    from app.store import db
    try:
        with closing(db.control()) as con:
            raw = db.get_control(con, trial_key(collection))
        got = json.loads(raw) if raw else None
    except Exception:   # noqa: BLE001 — no node store readable: no outcome known
        return None
    return got if isinstance(got, dict) else None


def applied(collection) -> FetchSettings | None:
    """The file's `[fetch]` as the engine applies it: a TRIAL whose values
    a refusal already ended applies without them — the working logic — until
    the file states other values (another trial)."""
    settings = getattr(collection, "fetch", None)
    if settings is None or not settings.trial:
        return settings
    state = trial_state(collection)
    if state and state.get("ended") and state.get("tried") == settings.tried():
        return replace(settings, connections=None, requests_per_second=None, trial=False)
    return settings


def trial_started(collection, settings: FetchSettings | None, now: float | None = None) -> None:
    """A pass starts under a trial: its start kept once (the report says how
    long it ran)."""
    if settings is None or not settings.tried():
        return
    state = trial_state(collection)
    if state and state.get("tried") == settings.tried():
        return
    _keep(collection, {"tried": settings.tried(), "started": int(now or time.time())})


def end_trial(collection, endpoint_key: str, status: int, now: float | None = None) -> dict[str, Any] | None:
    """THE FIRST REFUSAL ENDS THE TRIAL: its outcome kept, so `applied` no
    longer applies it. Returns the outcome, or None where no trial runs."""
    settings = getattr(collection, "fetch", None)
    if settings is None or not settings.tried():
        return None
    state = trial_state(collection) or {}
    if state.get("tried") != settings.tried():
        state = {"tried": settings.tried()}
    if state.get("ended"):
        return state
    t = int(now or time.time())
    state.update(ended=t, status=int(status), endpoint=endpoint_key)
    if state.get("started"):
        state["ran_s"] = t - int(state["started"])
    _keep(collection, state)
    return state


def mark_reported(collection) -> None:
    """The trial's end said once: the refusals in flight with the first are
    the same episode."""
    state = trial_state(collection)
    if state and state.get("ended") and not state.get("reported"):
        _keep(collection, {**state, "reported": True})


def _keep(collection, state: dict[str, Any]) -> None:
    from contextlib import closing

    from app.store import db
    try:
        with closing(db.control()) as con:
            db.set_control(con, trial_key(collection), json.dumps(state, sort_keys=True))
    except Exception:   # noqa: BLE001, S110 — not kept: the caller's line says the trial ended
        pass


def connections_key(collection, endpoint_key: str) -> str:
    """The collection's own semaphore's key on one endpoint: its manifest's
    path (its physical identity, CLAUDE.md) and the endpoint."""
    return f"{getattr(collection, 'manifest_path', '')}|{endpoint_key}"


def reserve(con, items: list, cost, cap: int):
    """THE DAILY CAP, RESERVED BEFORE THE PASS (Architecture, reviewing #1087):
    read and written under BEGIN IMMEDIATE, so a pass cut by SIGTERM, an OOM
    or an exception has already counted what it planned — over-counting is
    safe, under-counting is not. Returns (the items kept, the cost reserved);
    the pass gives back what it did not start (`give_back`)."""
    con.execute("BEGIN IMMEDIATE")
    try:
        left = cap - used_today(con)
        kept, spent = [], 0
        for it in items:
            c = cost(it)
            if spent + c > left:
                break
            kept.append(it)
            spent += c
        add_today(con, spent)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return kept, spent


def give_back(con, n: int, now: float | None = None) -> int:
    """What a pass reserved and did not start, returned to today's count
    (never below zero, never to another day's)."""
    from app.store import db
    if n <= 0:
        return used_today(con, now)
    total = max(0, used_today(con, now) - int(n))
    db.set_control(con, CONTROL_KEY, json.dumps({"day": today(now), "count": total}))
    return total


def today(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def used_today(con, now: float | None = None) -> int:
    """The requests this collection's passes started today (UTC)."""
    from app.store import db
    raw = db.get_control(con, CONTROL_KEY)
    try:
        got = json.loads(raw) if raw else {}
    except ValueError:
        got = {}
    return int(got.get("count") or 0) if isinstance(got, dict) and got.get("day") == today(now) else 0


def add_today(con, n: int, now: float | None = None) -> int:
    """Count `n` more requests started today; the day's total."""
    from app.store import db
    total = used_today(con, now) + max(0, int(n))
    db.set_control(con, CONTROL_KEY, json.dumps({"day": today(now), "count": total}))
    return total
