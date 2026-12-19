"""TransferManager — the one shared budget every WAN byte-mover draws from.

Owns the up/down bucket pair, composes the effective rate, enforces per-origin
etiquette as concurrency, tracks per-endpoint throughput for mirror steering,
and exposes live per-class rates for the dashboard.

EFFECTIVE RATE = min(configured ceiling x schedule factor, Tier-3 override)
                 minus any outstanding rsync rate leases.

Config tiers (CLAUDE.md invariant 10), kept strictly separate:
  Tier 2  platform.toml — the ceilings and the schedule. Desired state.
  Tier 3  the `control` table — "boost bandwidth tonight" (§14). Ephemeral:
          read here, never written back as desired state, gone on restart.

ETIQUETTE IS CONCURRENCY, NOT BANDWIDTH. A per-endpoint semaphore is held for
a whole FILE. Holding a second token bucket across a chunk would spend endpoint
budget while blocked on the global bucket, making the cap stricter than
configured and smearing it against the wire. `Endpoint.max_conns` and
`RateLimit.max_conns` are two Tier-2 declarations of one fact; both are honored
by taking the minimum, alongside the global `[transfer] per_endpoint`.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from .bucket import DEFAULT_BURST_SECONDS, Priority, TokenBucket
from .clock import Clock, RealClock

if TYPE_CHECKING:                       # pragma: no cover
    from ..store import platform_config


def _load_platform():
    """Imported lazily: app.store.platform_config depends on transfer.schedule, so a
    module-level import here would close a cycle
    (platform_config -> transfer/__init__ -> manager -> platform_config)."""
    from ..store import platform_config as pc
    return pc.load()

_EWMA_ALPHA = 0.3            # weight on the newest observation
_EWMA_HEADROOM = 1.25        # lease a little above measured throughput
_MIN_LEASE_BPS = 64 * 1024   # never lease so little that --bwlimit rounds to 0
_SCHEDULE_RECHECK_SECONDS = 1.0
_RATES_CACHE_SECONDS = 0.5


class Direction(Enum):
    DOWN = "down"
    UP = "up"


@dataclass(frozen=True)
class TransferHandle:
    """What budget.acquire_bytes() needs, carried on a ContextVar.

    ContextVar rather than threading.local so `reset(token)` restores the
    PREVIOUS value: nested binds compose, and a pooled thread never leaks the
    last task's priority into the next task.
    """
    bucket: TokenBucket
    priority: Priority
    stop: threading.Event | None = None
    endpoint_key: str | None = None


# Default when nothing is bound: BACKFILL, explicitly. The enum's zero value is
# INTERACTIVE, so relying on a falsy default would silently give unbound
# callers the highest priority in the system.
_current: ContextVar[TransferHandle | None] = ContextVar("transfer_handle", default=None)


def current_handle() -> TransferHandle | None:
    return _current.get()


class TransferManager:
    def __init__(self, platform: platform_config.PlatformConfig | None = None,
                 clock: Clock | None = None,
                 burst_seconds: float = DEFAULT_BURST_SECONDS):
        self._clock = clock or RealClock()
        self._lock = threading.RLock()
        self._platform = platform if platform is not None else _load_platform()
        bw = self._platform.bandwidth
        self._override_bps: float | None = None      # Tier-3, ephemeral
        #: the budget of the node's mode (app/store/node_mode.py), where it sets
        #: one: it stands in `[budget] down_max` / `up_max`'s place
        self._mode_down: int | None = None
        self._mode_up: int | None = None
        self._down = TokenBucket(bw.down_max_bps, clock=self._clock,
                                  burst_seconds=burst_seconds,
                                  reserve_fraction=bw.reserve_interactive, name="down")
        self._up = TokenBucket(bw.up_max_bps, clock=self._clock,
                                burst_seconds=burst_seconds,
                                reserve_fraction=bw.reserve_interactive, name="up")
        self._semaphores: dict[str, threading.BoundedSemaphore] = {}
        self._slot_counts: dict[str, int] = {}
        #: INTERACTIVE callers waiting for an endpoint's slot, per key
        #: (`urgent`): every other caller stands back until they have one
        self._urgent: dict[str, int] = {}
        self._urgent_mid: dict[str, int] = {}      # rank 1: eurlex's listing beside its own fetch
        self._ewma: dict[str, float] = {}
        self._rsync_active = 0
        self._last_schedule_check = -1e9
        self._last_factor: float | None = None
        self._rates_cache: tuple[float, dict] | None = None
        self._last_sample: tuple[float, list[float], list[float]] | None = None
        self._stop: threading.Event | None = None
        # COOL-DOWNS (app/acquire/backoff.py; the architecture session,
        # 2026-11-14): endpoint key → (monotonic time it ends, why), and the
        # last request start per key for `min_interval_s`. A RUNTIME
        # observation, in memory, per process: never desired state (invariant
        # 10). An operator pass in its own container has its own manager, so
        # its cool-downs are its own.
        self._cool: dict[str, tuple[float, str]] = {}
        self._last_start: dict[str, float] = {}
        self._refusal_streak: dict[str, int] = {}  # refusals in a row per endpoint (engine._refused)
        #: per endpoint key, the AIMD controller of its request rate, where
        #: the spec declares one (app/acquire/aimd.py)
        self._aimd: dict = {}
        self._apply_rates_locked()

    # ---------------- configuration ----------------

    @property
    def platform(self) -> platform_config.PlatformConfig:
        return self._platform

    def bucket(self, direction: Direction = Direction.DOWN) -> TokenBucket:
        return self._down if direction is Direction.DOWN else self._up

    def reload_platform(self, platform: platform_config.PlatformConfig | None = None) -> None:
        with self._lock:
            self._platform = platform if platform is not None else _load_platform()
            self._last_factor = None
            self._apply_rates_locked()

    def set_override(self, rate_bps: float | None) -> None:
        """Tier-3 'boost bandwidth tonight'. Ephemeral by construction: it
        lives in memory (and, when the caller chooses, the control table),
        never in platform.toml."""
        with self._lock:
            self._override_bps = None if rate_bps is None else max(0.0, float(rate_bps))
            self._apply_rates_locked()

    def set_mode_budget(self, down_bps: int | None, up_bps: int | None) -> bool:
        """The network budget of the node's MODE (embed or chat; operator,
        2026-11-25: "For both modes a network budged shall be settable"),
        from platform.toml's `[modes]`: each given stands in `[budget]
        down_max` / `up_max`'s place, None leaves `[budget]`'s. The schedule's
        factor, the reserve and an override apply on top, as to `[budget]`'s.
        Desired state read from the file by the caller each round: nothing is
        kept anywhere else. True when a ceiling changed."""
        with self._lock:
            if (down_bps, up_bps) == (self._mode_down, self._mode_up):
                return False
            self._mode_down, self._mode_up = down_bps, up_bps
            self._apply_rates_locked()
            return True

    def configured(self) -> tuple[int | None, int | None]:
        """(down, up) before the schedule and any override: the mode's
        where it sets one, `[budget]`'s otherwise. None = unlimited."""
        bw = self._platform.bandwidth
        return (self._mode_down if self._mode_down is not None else bw.down_max_bps,
                self._mode_up if self._mode_up is not None else bw.up_max_bps)

    def _ceiling(self, configured: int | None) -> float | None:
        """min(configured x schedule, override). None stays None (unlimited)."""
        factor = self._platform.bandwidth.schedule.factor_at(self._clock.wall_minutes())
        scheduled = None if configured is None else configured * factor
        candidates = [c for c in (scheduled, self._override_bps) if c is not None]
        return min(candidates) if candidates else None

    def _apply_rates_locked(self) -> None:
        bw = self._platform.bandwidth
        self._last_factor = bw.schedule.factor_at(self._clock.wall_minutes())
        down, up = self.configured()
        self._down.set_rate(self._ceiling(down))
        self._up.set_rate(self._ceiling(up))
        self._last_schedule_check = self._clock.monotonic()

    def maybe_refresh(self) -> None:
        """Cheap enough for the per-chunk hot path: consults the wall clock at
        most once a second, and only touches the buckets when the schedule
        factor actually changed."""
        now = self._clock.monotonic()
        if now - self._last_schedule_check < _SCHEDULE_RECHECK_SECONDS:
            return
        with self._lock:
            if self._clock.monotonic() - self._last_schedule_check < _SCHEDULE_RECHECK_SECONDS:
                return
            self._last_schedule_check = self._clock.monotonic()
            factor = self._platform.bandwidth.schedule.factor_at(self._clock.wall_minutes())
            if factor != self._last_factor:
                self._apply_rates_locked()

    # ---------------- stop ----------------

    def set_stop_event(self, stop: threading.Event | None) -> None:
        self._stop = stop

    def wake_all(self) -> None:
        """Must be called whenever the stop event is set: without it the
        predicate change is inert and every waiter sleeps out its full
        timeout, which would also block interpreter exit via
        concurrent.futures' atexit join."""
        self._down.wake_all()
        self._up.wake_all()

    # ---------------- priority binding ----------------

    @contextmanager
    def bind(self, priority: Priority, direction: Direction = Direction.DOWN,
             stop: threading.Event | None = None, endpoint_key: str | None = None):
        handle = TransferHandle(bucket=self.bucket(direction), priority=priority,
                                 stop=stop, endpoint_key=endpoint_key)
        token = _current.set(handle)
        try:
            yield handle
        finally:
            _current.reset(token)

    # ---------------- per-endpoint etiquette ----------------

    def endpoint_slots(self, endpoint, spec=None) -> int:
        """min(global per_endpoint — or the collection's own `connections`
        (RateLimit.connections) in its place —, Endpoint.max_conns,
        RateLimit.max_conns).

        Both max_conns fields exist and default to 4; honoring only one would
        be exactly the "etiquette as folklore" failure §5.2 names.
        """
        etiquette = getattr(spec, "etiquette", None) if spec is not None else None
        # a collection's own `[fetch] connections` in place of the node's
        # per_endpoint, under the origin's two (app/acquire/fetch_settings.py)
        own = getattr(etiquette, "connections", None)
        limits = [int(own) if own else self._platform.transfer.per_endpoint]
        endpoint_max = getattr(endpoint, "max_conns", None)
        if endpoint_max:
            limits.append(int(endpoint_max))
        etiquette_max = getattr(etiquette, "max_conns", None)
        if etiquette_max:
            limits.append(int(etiquette_max))
        return max(1, min(limits))

    def endpoint_semaphore(self, key: str, slots: int) -> threading.BoundedSemaphore:
        with self._lock:
            sem = self._semaphores.get(key)
            if sem is None or self._slot_counts.get(key) != slots:
                sem = threading.BoundedSemaphore(slots)
                self._semaphores[key] = sem
                self._slot_counts[key] = slots
            return sem

    def collection_semaphore(self, key: str, slots: int) -> threading.BoundedSemaphore:
        """A COLLECTION's own connections on one endpoint (its [fetch]
        `connections`; app/acquire/fetch_settings.py), keyed by (its manifest,
        the endpoint) AND the count: never swapped while held, so two
        collections with other counts on one endpoint each keep their bound,
        and the endpoint's own semaphore stays the origin's."""
        with self._lock:
            sems = getattr(self, "_collection_sems", None)
            if sems is None:
                sems = self._collection_sems = {}
            return sems.setdefault((key, slots), threading.BoundedSemaphore(slots))

    # ---------------- cool-downs (backoff.py) ----------------

    def cool_down(self, key: str, seconds: float, reason: str = "") -> None:
        """The endpoint answered an episode (a 429, a 5xx, a timeout): no slot
        on it is given before `seconds` from now. A later end wins; an
        earlier one never shortens a cool-down already running."""
        if not key or seconds <= 0:
            return
        end = self._clock.monotonic() + float(seconds)
        with self._lock:
            held = self._cool.get(key)
            if held is None or held[0] < end:
                self._cool[key] = (end, reason)

    def refusal_backoff(self, key: str, base_s: float, cap_s: float) -> float:
        """One more refusal in a row on `key`: its cool-down, base * 2^(k-1), capped."""
        with self._lock:
            k = self._refusal_streak.get(key, 0) + 1
            self._refusal_streak[key] = k
        return min(float(cap_s), float(base_s) * 2.0 ** (k - 1))

    def refusal_cleared(self, key: str) -> None:
        """A unit landed on `key`: the next refusal starts the backoff again."""
        with self._lock:
            self._refusal_streak.pop(key, None)

    @contextmanager
    def urgent(self, keys, rank: int = 0):
        """An INTERACTIVE caller waits for a slot of these endpoints: while it
        does, `urgent_waiting` tells every other caller to leave the next free
        slot to it (operator, 2026-11-16: a fetch a query triggers goes before
        the worker's regular fetching). Bandwidth already serves INTERACTIVE
        first (bucket.py, strict priority); this is the same order for the
        endpoint's connections, which a plain semaphore does not keep."""
        keys = list(keys)
        # RANK 1, BETWEEN A PERSON AND THE WORKER (review of f69d4bd9): a
        # background caller the regular fetch must yield to, which itself
        # yields to a person (rank 0) — eurlex's listing beside its own fetch
        table = self._urgent if rank == 0 else self._urgent_mid
        with self._lock:
            for k in keys:
                table[k] = table.get(k, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                for k in keys:
                    n = table.get(k, 0) - 1
                    if n > 0:
                        table[k] = n
                    else:
                        table.pop(k, None)

    def urgent_waiting(self, key: str, rank: int = 2) -> bool:
        """Does a caller of a HIGHER rank than `rank` wait for this endpoint?
        rank 2 (the regular fetch): anyone waiting; rank 1 (the eurlex
        listing): only a person (rank 0)."""
        with self._lock:
            if self._urgent.get(key, 0) > 0:
                return True
            return rank > 1 and getattr(self, "_urgent_mid", {}).get(key, 0) > 0

    def cooled_for(self, key: str) -> float:
        """Seconds left in the endpoint's cool-down; 0 when none runs."""
        with self._lock:
            held = self._cool.get(key)
        if held is None:
            return 0.0
        left = held[0] - self._clock.monotonic()
        if left <= 0:
            with self._lock:
                if self._cool.get(key) == held:
                    del self._cool[key]
            return 0.0
        return left

    def cooled_why(self, key: str) -> str | None:
        with self._lock:
            held = self._cool.get(key)
        return held[1] if held is not None and self.cooled_for(key) > 0 else None

    def rate_of(self, key: str, spec=None):
        """The AIMD controller of `key`'s request rate (app/acquire/aimd.py),
        made from `spec` on first ask; None where the spec declares none."""
        with self._lock:
            got = self._aimd.get(key)
        if got is not None or spec is None:
            return got
        from app.acquire import aimd
        made = aimd.of_spec(spec)
        if made is None:
            return None
        # the last good rate THE NODE kept for this endpoint, whatever
        # collection learned it (Architecture, reviewing #1086)
        kept = aimd.load(key, made.maximum)
        if kept is not None:
            made.seed(kept)
        with self._lock:
            return self._aimd.setdefault(key, made)

    def reset_rate(self, key: str, spec):
        """`key`'s controller made again from `spec` where its pin differs
        from the one held — a pass whose collection's `[fetch]
        requests_per_second` changed, or a TRIAL's first refusal reverting
        to the working spec (app/acquire/fetch_settings.py), which the
        in-flight pass's next starts then follow. The same pin keeps the
        controller and what it has found."""
        from app.acquire import aimd
        made = aimd.of_spec(spec)
        with self._lock:
            got = self._aimd.get(key)
            if made is None:
                self._aimd.pop(key, None)
                return None
            if got is not None and (got.start, got.maximum) == (made.start, made.maximum):
                return got
        kept = aimd.load(key, made.maximum)
        if kept is not None:
            made.seed(kept)
        with self._lock:
            self._aimd[key] = made
        return made

    def pace(self, key: str, min_interval_s: float | None) -> float:
        """Seconds to wait before a request may start on `key`: what is left
        of its cool-down, and of `min_interval_s` since the last start. Zero
        means start now, and that start is recorded."""
        now = self._clock.monotonic()
        wait = self.cooled_for(key)
        with self._lock:
            last = self._last_start.get(key)
            if min_interval_s and last is not None:
                wait = max(wait, last + float(min_interval_s) - now)
            if wait <= 0:
                self._last_start[key] = now
                return 0.0
        return wait

    # ---------------- EWMA throughput (mirror steering) ----------------

    def record_throughput(self, key: str, byte_count: int, seconds: float) -> None:
        if not key or byte_count <= 0 or seconds <= 0:
            return
        observed = byte_count / seconds
        with self._lock:
            prior = self._ewma.get(key)
            self._ewma[key] = (observed if prior is None
                                else _EWMA_ALPHA * observed + (1 - _EWMA_ALPHA) * prior)

    def throughput(self, key: str) -> float | None:
        with self._lock:
            return self._ewma.get(key)

    def rank_endpoints(self, keyed_endpoints: list[tuple[str, object]]) -> list[tuple[str, object]]:
        """Fastest-measured first; unmeasured endpoints keep their declared
        order (spec order is mirrors-first, so a cold start is still polite);
        an endpoint cooling down after an episode last."""
        with self._lock:
            ewma = dict(self._ewma)

        cooled = {key for key, _ in keyed_endpoints if self.cooled_for(key) > 0}

        def sort_key(item):
            key, _ = item
            measured = ewma.get(key)
            # a cooled endpoint goes last (backoff.py: the work moves to
            # another mirror instead of waiting); then measured ahead of
            # unmeasured, fastest first
            return (key in cooled,) + ((0, -measured) if measured is not None else (1, 0.0))

        return sorted(keyed_endpoints, key=sort_key)

    # ---------------- rsync rate leases ----------------

    @contextmanager
    def rsync_lease(self, endpoint_key: str | None = None,
                    direction: Direction = Direction.DOWN):
        """Withdraw refill rate for an rsync subprocess we cannot meter
        per-byte, sized by MEASURED throughput rather than a naive fair share.

        Leasing a 200 Mbit/s fair share to a mirror that only delivers 3 Mbit/s
        would withhold the difference from every other transport and simply
        waste it — under-utilisation turning a safety mechanism into a
        self-inflicted throttle. Released in a finally, including on timeout,
        failure and stop: a leaked lease leaves the budget permanently short.
        """
        bucket = self.bucket(direction)
        with self._lock:
            self._rsync_active += 1
            bps = self._lease_size_locked(bucket, endpoint_key)
        lease = bucket.lease_rate(bps) if bps is not None else None
        try:
            yield bps
        finally:
            if lease is not None:
                lease.release()
            with self._lock:
                self._rsync_active = max(0, self._rsync_active - 1)

    def _lease_size_locked(self, bucket: TokenBucket, endpoint_key: str | None) -> float | None:
        rate = bucket.core.base_rate
        if rate is None:
            return None                       # unlimited budget -> no --bwlimit at all
        fair_share = rate / max(1, self._rsync_active)
        measured = self._ewma.get(endpoint_key) if endpoint_key else None
        if measured is not None:
            fair_share = min(fair_share, measured * _EWMA_HEADROOM)
        return max(float(_MIN_LEASE_BPS), fair_share)

    # ---------------- live rates for the dashboard ----------------

    def rates(self) -> dict:
        """Per-class bytes/second since the previous sample, both directions.

        Cached briefly so several SSE subscribers don't each reset the sampling
        window and see zeros.
        """
        now = self._clock.monotonic()
        with self._lock:
            if self._rates_cache is not None and now - self._rates_cache[0] < _RATES_CACHE_SECONDS:
                return self._rates_cache[1]
            _, down_granted = self._down.granted_snapshot()
            _, up_granted = self._up.granted_snapshot()
            previous = self._last_sample
            self._last_sample = (now, list(down_granted), list(up_granted))
            if previous is None or now <= previous[0]:
                payload = self._empty_rates()
            else:
                elapsed = now - previous[0]
                payload = {
                    "down": {p.name.lower(): round((down_granted[p] - previous[1][p]) / elapsed, 1)
                             for p in Priority},
                    "up": {p.name.lower(): round((up_granted[p] - previous[2][p]) / elapsed, 1)
                           for p in Priority},
                }
            payload["limits"] = {
                "down": self._down.core.rate,
                "up": self._up.core.rate,
                "schedule": self._platform.bandwidth.schedule_text or "always full",
                "schedule_factor": self._last_factor,
                "override": self._override_bps,
            }
            self._rates_cache = (now, payload)
            return payload

    @staticmethod
    def _empty_rates() -> dict:
        zeros = {p.name.lower(): 0.0 for p in Priority}
        return {"down": dict(zeros), "up": dict(zeros)}


# ---------------- process-wide singleton ----------------

_manager: TransferManager | None = None
_manager_lock = threading.Lock()


#: how often a process re-reads the budget of the node's mode of use
MODE_FOLLOW_S = 5.0
_mode_followed = -1e9


def _follow_mode(manager: TransferManager) -> None:
    """The network budget of the node's MODE OF USE (embed or chat,
    app/store/node_mode.py), re-read at most every MODE_FOLLOW_S: every process
    that moves bytes draws from the mode's budget — the web and an operator
    pass in its own container as well as the worker, whose round applies it
    itself. Never raises: a store or a file that cannot be read leaves the
    budget as it stands."""
    global _mode_followed
    now = time.monotonic()
    if now - _mode_followed < MODE_FOLLOW_S:
        return
    _mode_followed = now
    try:
        from ..store import node_mode
        node_mode.apply_budget(manager)
    except Exception:   # noqa: BLE001 — bytes still move under the budget in force
        pass


def get_manager() -> TransferManager:
    """Lazily constructed, mirroring refs.get_store()'s single-call-site
    pattern so config is read once per process rather than per transport."""
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = TransferManager()
    _follow_mode(_manager)
    return _manager


def set_manager(manager: TransferManager | None) -> None:
    """Test seam: inject a manager with a fake clock / synthetic config."""
    global _manager, _mode_followed
    _mode_followed = -1e9             # the next get_manager() reads the mode's budget afresh
    with _manager_lock:
        _manager = manager
