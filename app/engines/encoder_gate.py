"""ONE REQUEST ALONE: a document suspected of killing its backend is asked
with nothing else in flight to that encoder (docs/notes/backend-recovery.md R5).

On 2026-12-23 one wikipedia text killed Nemotron's backend eight times. Each
death also failed every other request in flight to it, wikidata's among them,
so a death does not say which document was at fault. A document whose request
the backend died under is marked (`encoder_timeouts`, kind "died"); its next
request is sent ALONE, and only one that kills the backend alone is blamed.

The gate is the readers-writers lock with writer preference (Courtois, Heymans
and Parnas, 1971), the discipline of the server's card gate (server 0019): an
ordinary request is a reader, a lone one the writer, and a writer that waits
holds back the readers that come after it. Per encoder endpoint (url, model),
in this process: the worker is the only process that embeds a collection.
Both waits are bounded (WAIT_S). Past the bound the request is `GateBusy`, a
ConnectionError, which every caller defers (`worker_deferrals.endpoint_unavailable`).
"""
from __future__ import annotations

import contextvars
import threading
import time
from contextlib import contextmanager
from typing import Iterator

Endpoint = tuple[str, str]

#: the most a request waits at the gate, either way
WAIT_S = 120.0


class GateBusy(ConnectionError):
    """A request could not pass the gate within WAIT_S: a deferral."""


class _Gate:
    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.readers = 0
        self.writer = False
        self.writers_waiting = 0


_gates: dict[Endpoint, _Gate] = {}
_gates_lock = threading.Lock()
_alone: contextvars.ContextVar[bool] = contextvars.ContextVar("encoder_gate_alone", default=False)


def _gate(endpoint: Endpoint) -> _Gate:
    g = _gates.get(endpoint)
    if g is None:
        with _gates_lock:
            g = _gates.setdefault(endpoint, _Gate())
    return g


@contextmanager
def alone() -> Iterator[None]:
    """This context's requests are sent with nothing else in flight to their encoder."""
    token = _alone.set(True)
    try:
        yield
    finally:
        _alone.reset(token)


def _wait(g: _Gate, ready, until: float, what: str) -> None:
    while not ready():
        left = until - time.monotonic()
        if left <= 0:
            raise GateBusy(f"{what} did not pass the encoder's gate within {WAIT_S:.0f} s "
                           f"(a request sent alone, for a document under suspicion); deferred")
        g.cond.wait(left)


@contextmanager
def request(endpoint: Endpoint, wait_s: float | None = None) -> Iterator[None]:
    """One request to `endpoint`: shared, or alone in an `alone()` context."""
    g = _gate(endpoint)
    until = time.monotonic() + (WAIT_S if wait_s is None else wait_s)
    if _alone.get():
        with g.cond:
            g.writers_waiting += 1
            try:
                _wait(g, lambda: not g.writer and g.readers == 0, until, "a lone request")
            finally:
                g.writers_waiting -= 1
            g.writer = True
        try:
            yield
        finally:
            with g.cond:
                g.writer = False
                g.cond.notify_all()
        return
    with g.cond:
        if g.writer or g.writers_waiting:
            _wait(g, lambda: not g.writer and not g.writers_waiting, until, "a request")
        g.readers += 1
    try:
        yield
    finally:
        with g.cond:
            g.readers -= 1
            if g.readers == 0 and g.writers_waiting:
                g.cond.notify_all()


def reset() -> None:
    """Tests."""
    with _gates_lock:
        _gates.clear()
