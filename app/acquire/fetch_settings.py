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

`effective_spec` is THE resolution (invariant 10: what is shown anywhere
comes from the function the engine uses).
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from typing import Any

KEYS = ("connections", "retry_delay_s", "max_requests_per_day")
CONTROL_KEY = "fetch_requests"


@dataclass(frozen=True)
class FetchSettings:
    connections: int | None = None
    retry_delay_s: float | None = None
    max_requests_per_day: int | None = None

    def stated(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in KEYS if getattr(self, k) is not None}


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
    delay = raw.get("retry_delay_s")
    if delay is not None and (isinstance(delay, bool) or not isinstance(delay, (int, float)) or delay <= 0):
        raise ValueError(f"{where}: [fetch] retry_delay_s is a number of seconds above 0, got {delay!r}")
    return FetchSettings(connections=whole("connections"),
                         retry_delay_s=float(delay) if delay is not None else None,
                         max_requests_per_day=whole("max_requests_per_day"))


def effective_spec(spec, settings: FetchSettings | None):
    """The spec as this collection fetches it: its etiquette with the file's
    `retry_delay_s`. Its `connections` is NOT in the spec — the endpoint's
    semaphore stays the origin's — but its own semaphore (`connections_key`)."""
    if settings is None or spec is None or settings.retry_delay_s is None:
        return spec
    return replace(spec, etiquette=replace(spec.etiquette, backoff_base_s=settings.retry_delay_s))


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
    from app import db
    if n <= 0:
        return used_today(con, now)
    total = max(0, used_today(con, now) - int(n))
    db.set_control(con, CONTROL_KEY, json.dumps({"day": today(now), "count": total}))
    return total


def today(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def used_today(con, now: float | None = None) -> int:
    """The requests this collection's passes started today (UTC)."""
    from app import db
    raw = db.get_control(con, CONTROL_KEY)
    try:
        got = json.loads(raw) if raw else {}
    except ValueError:
        got = {}
    return int(got.get("count") or 0) if isinstance(got, dict) and got.get("day") == today(now) else 0


def add_today(con, n: int, now: float | None = None) -> int:
    """Count `n` more requests started today; the day's total."""
    from app import db
    total = used_today(con, now) + max(0, int(n))
    db.set_control(con, CONTROL_KEY, json.dumps({"day": today(now), "count": total}))
    return total
