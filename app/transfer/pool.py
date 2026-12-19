"""Bounded worker pool for acquisition (architecture-v2.md §5.2's three
parallelism axes).

  across files    — a sliding window of workers over a prioritised queue
  across mirrors  — per-endpoint slots, EWMA-steered (see TransferManager)
  across stages   — download and checksum overlap ACROSS files, because one
                    work item owns a whole file's chain (fetch -> verify ->
                    digest). There is deliberately no second pool fed by a
                    bounded queue: producers blocking on put() while holding
                    every slot, or shutdown(wait=True) joining a worker blocked
                    on an undrained queue, both hang with no pytest-timeout in
                    this repo to catch it.

SLIDING WINDOW, NOT SUBMIT-ALL. If every item were queued up front, "stop
starting new files" would be a no-op on SIGTERM — every file would already be
in flight or queued. Submission is throttled to a small multiple of the worker
count and halts the moment the stop event is set.

RESULTS COME BACK TO THE CALLER'S THREAD. `on_result` is invoked from the
thread that called run_pool, never from a worker, so callers can touch a
SQLite connection (which is thread-affine) while still committing each row as
early as possible rather than batching to the end.
"""
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Callable, Iterable, Iterator, TypeVar

T = TypeVar("T")
R = TypeVar("R")

_WINDOW_MULTIPLE = 2


def run_pool(items: Iterable[T],
             worker: Callable[[T], R],
             on_result: Callable[[R], None],
             max_workers: int = 4,
             stop: threading.Event | None = None) -> int:
    """Run `worker` over `items`, calling `on_result` on THIS thread for each.

    `worker` must not raise — catch inside it and return a failure record, the
    idiom app/ask/retrieval.py::federated_search already uses. A raising worker
    would make the executor's iterator throw partway through, and every item
    after it would silently lose its result (files on disk with no manifest
    row — a CLAUDE.md invariant-2 break).

    Returns the number of items processed.
    """
    if max_workers <= 1:
        # Serial fallback with no executor at all, matching
        # embeddings._embed_texts()'s convention for a single worker.
        processed = 0
        for item in items:
            if stop is not None and stop.is_set():
                break
            on_result(worker(item))
            processed += 1
        return processed

    pending: Iterator[T] = iter(items)
    processed = 0
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures: set = set()

        def _submit_next() -> bool:
            if stop is not None and stop.is_set():
                return False
            try:
                item = next(pending)
            except StopIteration:
                return False
            futures.add(ex.submit(worker, item))
            return True

        for _ in range(max_workers * _WINDOW_MULTIPLE):
            if not _submit_next():
                break

        while futures:
            done, still_running = wait(futures, return_when=FIRST_COMPLETED)
            futures = set(still_running)
            for future in done:
                on_result(future.result())
                processed += 1
                _submit_next()
    return processed


#: how long a worker waits for an endpoint's cool-down or pacing before the
#: unit is DEFERRED to the next round (backoff.py; the architecture session,
#: 2026-11-14: "never a thread blocked for 15 minutes")
SLOT_WAIT_BOUND_S = 120.0


def _min_interval(spec, manager=None, key: str | None = None) -> float | None:
    """The least time between two request starts on the endpoint: the spec's
    `min_interval_s`, and 1 / the rate its AIMD controller has found
    (app/acquire/aimd.py), the larger of the two."""
    et = getattr(spec, "etiquette", None) if spec is not None else None
    fixed = getattr(et, "min_interval_s", None)
    rate_of = getattr(manager, "rate_of", None) if manager is not None and key else None
    ctl = rate_of(key, spec) if rate_of is not None else None
    if ctl is None:
        return fixed
    return max(float(fixed or 0.0), ctl.interval_s())


def _paced(manager, key: str, spec, stop, sem, bound_s: float, sleep=time.sleep) -> bool:
    """With the slot held: wait out the endpoint's cool-down and
    `min_interval_s` since its last start, a stop checked every step. False
    (the slot released) when the wait passes `bound_s` or a stop comes."""
    import time as _time
    waited_until = _time.monotonic() + bound_s
    while True:
        if stop is not None and stop.is_set():
            sem.release()
            return False
        wait_s = manager.pace(key, _min_interval(spec, manager, key))
        if wait_s <= 0:
            return True
        if _time.monotonic() + wait_s > waited_until:
            sem.release()
            return False
        sleep(min(0.5, wait_s))


def acquire_endpoint_slot(manager, ranked, spec, stop: threading.Event | None = None, *,
                          bound_s: float | None = None, priority=None, busy_bound_s: float | None = None,
                          ahead_of_fetch: bool = False):
    """`_acquire_slot`, in the priority order of the endpoint's connections:
    an INTERACTIVE caller (a fetch a query triggers) is registered as waiting
    (`manager.urgent`) and every other caller leaves the next free slot to it
    (operator, 2026-11-16: "fetch triggered by a query has higher prio over
    the regular worker's fetching"). Politeness is the same for both: the
    slots, the cool-down and `min_interval_s`.

    THE STANDARD, NOT ADOPTED: a priority semaphore (a heap of waiters, as
    asyncio.PriorityQueue orders them) would order every class; two classes
    — interactive and the rest — are all the node has, and a gate on the
    plain semaphore keeps the code the engine already relies on."""
    from .bucket import Priority
    urgent = getattr(manager, "urgent", None)
    if priority is not None and Priority(priority) is Priority.INTERACTIVE and urgent is not None:
        with urgent([k for k, _e in ranked]):
            return _acquire_slot(manager, ranked, spec, stop, bound_s=bound_s, yields=False,
                                 busy_bound_s=busy_bound_s, rank=0)
    if ahead_of_fetch and urgent is not None:
        # the MIDDLE rank (review of f69d4bd9): the regular fetch yields to it,
        # it yields to a person's lookup
        with urgent([k for k, _e in ranked], rank=1):
            return _acquire_slot(manager, ranked, spec, stop, bound_s=bound_s, yields=True,
                                 busy_bound_s=busy_bound_s, rank=1)
    return _acquire_slot(manager, ranked, spec, stop, bound_s=bound_s, yields=True, busy_bound_s=busy_bound_s)


def _yields(manager, key: str, yields: bool, rank: int = 2) -> bool:
    ask = getattr(manager, "urgent_waiting", None) if yields else None
    if ask is None:
        return False
    return bool(ask(key) if rank >= 2 else ask(key, rank))


def _acquire_slot(manager, ranked, spec, stop: threading.Event | None = None, *,
                  bound_s: float | None = None, yields: bool = True, busy_bound_s: float | None = None,
                  rank: int = 2):
    """Take a per-endpoint concurrency slot, preferring the fastest mirror that
    has one free right now and is not cooling down.

    Returns (key, endpoint, semaphore), or None if the stop event fired or
    every endpoint is cooling down past SLOT_WAIT_BOUND_S (the unit is then
    deferred to the next round: nothing is written, it stays pending). The
    caller MUST release the semaphore in a finally.

    Politeness is never overridden by parallelism: slots come from
    min(global per_endpoint, Endpoint.max_conns, RateLimit.max_conns), and
    a request starts only after the endpoint's cool-down and its
    `min_interval_s` (app/acquire/backoff.py, the manager's `pace`).
    """
    if not ranked:
        return None
    bound = SLOT_WAIT_BOUND_S if bound_s is None else bound_s
    # an endpoint retried on the refusal backoff: its units wait out the
    # backoff's cap rather than being deferred, so the pass goes on (a stop
    # is still checked at every step of the wait)
    et = getattr(spec, "etiquette", None) if spec is not None else None
    if getattr(et, "refusal_backoff_base_s", None):
        bound = max(bound, float(et.refusal_backoff_cap_s) + 30.0)
    # First pass: a free slot on the fastest-measured mirror not cooling down,
    # without blocking.
    for key, endpoint in ranked:
        if manager.cooled_for(key) > 0 or _yields(manager, key, yields, rank):
            continue
        sem = manager.endpoint_semaphore(key, manager.endpoint_slots(endpoint, spec))
        if sem.acquire(blocking=False):
            if _paced(manager, key, spec, stop, sem, bound):
                return key, endpoint, sem
            return None
    # Everything is busy or cooling: queue on the endpoint whose cool-down
    # ends first, waking periodically so a stop event is noticed; past the
    # bound, deferred.
    key, endpoint = min(ranked, key=lambda ke: manager.cooled_for(ke[0]))
    if manager.cooled_for(key) > bound:
        return None
    sem = manager.endpoint_semaphore(key, manager.endpoint_slots(endpoint, spec))
    # `busy_bound_s` (optional): how long to wait for a BUSY slot before
    # returning None for the caller to retry (the eurlex listing, which takes
    # its slots ahead of the fetch; review of 0225f33f, L1)
    busy_until = None if busy_bound_s is None else time.monotonic() + busy_bound_s
    while True:
        if stop is not None and stop.is_set():
            return None
        if busy_until is not None and time.monotonic() > busy_until:
            return None
        if _yields(manager, key, yields, rank):
            time.sleep(0.1)                 # an INTERACTIVE caller waits: the next slot is its
            continue
        if sem.acquire(timeout=0.1):
            if _yields(manager, key, yields, rank):
                sem.release()               # it began waiting meanwhile: handed over
                continue
            if _paced(manager, key, spec, stop, sem, bound):
                return key, endpoint, sem
            return None
