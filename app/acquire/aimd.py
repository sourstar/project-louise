"""THE REQUEST RATE OF AN ORIGIN, FOUND RATHER THAN GUESSED (Architecture,
2026-11-30, after the Met's API behind Imperva refused the node at ~20
requests a second while the Met's page states 80): ADDITIVE INCREASE,
MULTIPLICATIVE DECREASE.

STANDARD, NAMED (CLAUDE.md, "do not reinvent the wheel"): AIMD is TCP's
congestion control (Chiu & Jain, 1989; RFC 5681), already ours in the
scheduler (docs/notes/scheduling.md). Here, per endpoint:
- the rate starts at the spec's `aimd_start_rps`, or at the last good rate
  THE NODE kept for that endpoint (`load` / `save`: state/node.sqlite,
  `db.control()`, keyed by the endpoint's URL — Architecture, reviewing
  #1086: a WAF limits the node, one client IP, so two collections on one
  endpoint share one rate, and a manifest leaves with its collection);
- every `aimd_every_s` without a refusal it gains `aimd_step_rps`, never
  above `aimd_max_rps` (the origin's own stated limit);
- a refusal (the spec's `refusal_statuses`, engine.refusal_status) HALVES it,
  never below `aimd_min_rps`, beside the cool-down the refusal already
  starts.

The interval between two request STARTS on the endpoint is 1 / rate, taken
with the spec's `min_interval_s` (the larger wins) by the transfer manager's
`pace`. Pure arithmetic on a clock; no I/O.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

CONTROL_KEY = "endpoint_rate"


@dataclass
class Aimd:
    """One endpoint's rate, requests a second."""
    start: float
    maximum: float
    step: float = 1.0
    every_s: float = 600.0
    minimum: float = 0.25
    clock: Callable[[], float] = time.monotonic
    rate: float = field(init=False)
    since: float = field(init=False)
    refusals: int = field(init=False, default=0)
    _lock: threading.Lock = field(init=False, repr=False, default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.rate = min(max(self.start, self.minimum), self.maximum)
        self.since = self.clock()

    def _grow(self) -> None:
        """The additive increase owed since the last change (lazily, when read)."""
        steps = int((self.clock() - self.since) // self.every_s) if self.every_s > 0 else 0
        if steps > 0:
            self.rate = min(self.maximum, self.rate + steps * self.step)
            self.since += steps * self.every_s

    def current(self) -> float:
        with self._lock:
            self._grow()
            return self.rate

    def interval_s(self) -> float:
        return 1.0 / self.current()

    def refused(self, hold_s: float = 0.0) -> float:
        """The multiplicative decrease: the rate halved, ONCE per episode (the
        caller asks only when the endpoint was not already cooling down:
        NewReno, RFC 6582). The increase restarts when the cool-down ENDS
        (`hold_s` from now): nothing is sent meanwhile, so nothing is earned
        (RFC 7661, an idle sender's window does not grow)."""
        with self._lock:
            self._grow()
            self.rate = max(self.minimum, self.rate / 2.0)
            self.since = self.clock() + max(0.0, float(hold_s))
            self.refusals += 1
            return self.rate

    def restart(self) -> None:
        """A pass starts: the increase counts from now, never over the idle
        time between passes (RFC 7661)."""
        with self._lock:
            self.since = max(self.since, self.clock())

    def seed(self, rate: float) -> None:
        """The last good rate kept for this endpoint: where this pass starts."""
        with self._lock:
            self.rate = min(max(float(rate), self.minimum), self.maximum)
            self.since = self.clock()


def of_spec(spec, clock: Callable[[], float] = time.monotonic) -> Aimd | None:
    """The controller a spec's etiquette declares, or None (no AIMD)."""
    et = getattr(spec, "etiquette", None)
    start = getattr(et, "aimd_start_rps", None) if et is not None else None
    if not start:
        return None
    return Aimd(start=float(start), maximum=float(getattr(et, "aimd_max_rps", None) or start),
                step=float(getattr(et, "aimd_step_rps", None) or 1.0),
                every_s=float(getattr(et, "aimd_every_s", None) or 600.0),
                minimum=float(getattr(et, "aimd_min_rps", None) or 0.25), clock=clock)


def _key(url: str) -> str:
    return f"{CONTROL_KEY}:{url}"


def load(url: str, maximum: float | None = None) -> float | None:
    """The last good rate the NODE kept for this endpoint, or None — and,
    given `maximum`, only one kept under that same ceiling: a rate found
    under another pin (the Met's 0.5 before a trial's 12.5, 2026-12-04) is
    not this one's to start from."""
    from contextlib import closing
    from app.store import db
    try:
        with closing(db.control()) as con:
            raw = db.get_control(con, _key(url))
    except Exception:   # noqa: BLE001 — no node store readable: start at the spec's rate
        return None
    try:
        got = json.loads(raw) if raw else None
        if not (isinstance(got, dict) and got.get("rate")):
            return None
        if maximum is not None and got.get("maximum") != round(float(maximum), 3):
            return None
        return float(got["rate"])
    except (ValueError, TypeError, KeyError):
        return None


def save(url: str, ctl: Aimd) -> None:
    """The endpoint's rate, kept in the NODE store (autocommit)."""
    from contextlib import closing
    from app.store import db
    try:
        with closing(db.control()) as con:
            db.set_control(con, _key(url), json.dumps({"rate": round(ctl.current(), 3),
                                                        "maximum": round(ctl.maximum, 3),
                                                        "refusals": ctl.refusals, "ts": int(time.time())}))
    except Exception:   # noqa: BLE001 — not kept: the next process starts at the spec's rate
        pass
