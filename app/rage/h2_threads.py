"""ONE HTTP/2 CONNECTION, SEVERAL THREADS: h2's state serialized.

The Met's hosts ride ONE HTTP/2 connection multiplexing every request
(app/rage/origin_client.py `HTTP2_ORIGINS`; the operator, 2026-12-05:
"Restore the logic proven to work"), and the engine's fetch threads share it.
httpcore 1.0.9's SYNC HTTP/2 connection guards only the socket (`_read_lock`,
`_write_lock`) and calls h2's `H2Connection` from every thread unguarded,
while h2 documents its connection as NOT thread-safe. Measured live
(München, 2026-12-17, the traceback 604dd9f3 captured): one thread's
`send_headers` iterating hpack's encoder table (hpack/table.py:186) while
another's added to it — "RuntimeError: deque mutated during iteration" —
the Met unit's image fetched as an error. Worse than that exception is the
silent half: an encoder table changed under a header block, or two threads
handed the same `get_next_available_stream_id` (h2 reserves an id only when
`send_headers` opens it), would put on the wire headers the server decodes
as other headers.

The fix, `install()`: each HTTP/2 connection's `_h2_state` is wrapped so that
  * every call into h2 runs under ONE lock per connection (CPU only: the
    socket reads and writes stay outside it, under httpcore's own locks);
  * a stream id is HELD from `get_next_available_stream_id` until the
    `send_headers` that opens it, so ids open in the order they were given
    and never twice (released on any exception between them,
    `_send_request_headers`' finally).

THE STANDARD NOT ADOPTED (do not reinvent the wheel): the h2 project's own
advice is one connection per thread, or one event loop owning it — httpx's
async client, where the one loop serialises h2 by construction. One client
per thread would turn the Met's one connection into one per fetch thread,
which is what the operator's 12-05 decision undid; moving acquisition to
asyncio is a rewrite of the engine. Revisit when httpcore guards its h2
state itself (then `install` is a no-op to delete), or if acquisition moves
to the async client.
"""
from __future__ import annotations

import threading
from typing import Any

_installed = False
_install_lock = threading.Lock()


class LockedH2:
    """An `h2.connection.H2Connection` behind one lock (module docstring)."""

    def __init__(self, inner: Any) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_state", threading.RLock())
        object.__setattr__(self, "_opening", threading.Lock())
        object.__setattr__(self, "_opener", None)

    # -- a stream id held from its reservation to its opening ----------------
    def get_next_available_stream_id(self) -> int:
        self._opening.acquire()
        object.__setattr__(self, "_opener", threading.get_ident())
        try:
            with self._state:
                return self._inner.get_next_available_stream_id()
        except BaseException:
            self.release_opening()
            raise

    def send_headers(self, *a: Any, **k: Any) -> Any:
        try:
            with self._state:
                return self._inner.send_headers(*a, **k)
        finally:
            self.release_opening()

    def release_opening(self) -> None:
        """The id this thread holds, released (a no-op where it holds none)."""
        if self._opener == threading.get_ident():
            object.__setattr__(self, "_opener", None)
            self._opening.release()

    # -- every other call under the one lock ---------------------------------
    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr
        lock = self._state

        def locked(*a: Any, **k: Any) -> Any:
            with lock:
                return attr(*a, **k)
        return locked

    def __setattr__(self, name: str, value: Any) -> None:
        with self._state:
            setattr(self._inner, name, value)


def install() -> bool:
    """Wrap every sync HTTP/2 connection's h2 state from now on; True where it
    is in force. Idempotent. Where httpcore's internals are not the ones this
    was written against, it RAISES — a silent no-op would leave the race."""
    global _installed
    with _install_lock:
        if _installed:
            return True
        try:
            from httpcore._sync import http2
        except ImportError:                              # no h2: no HTTP/2 to guard
            return False
        conn = http2.HTTP2Connection
        for attr in ("__init__", "_send_request_headers"):
            if not callable(getattr(conn, attr, None)):
                raise RuntimeError(f"httpcore's HTTP2Connection has no {attr}: "
                                   f"app/rage/h2_threads.py must be revised")
        init, send = conn.__init__, conn._send_request_headers

        def __init__(self, *a: Any, **k: Any) -> None:
            init(self, *a, **k)
            if not hasattr(self, "_h2_state"):
                raise RuntimeError("httpcore's HTTP2Connection holds no _h2_state: "
                                   "app/rage/h2_threads.py must be revised")
            self._h2_state = LockedH2(self._h2_state)

        def _send_request_headers(self, *a: Any, **k: Any) -> None:
            try:
                send(self, *a, **k)
            finally:
                self._h2_state.release_opening()

        conn.__init__ = __init__
        conn._send_request_headers = _send_request_headers
        _installed = True
        return True
