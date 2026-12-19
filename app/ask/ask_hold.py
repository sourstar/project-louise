"""ASK ON HOLD: the web stays up, its questions wait (operator, 2026-12-06,
"B it is better for any user trying to connect").

WHY. The engine-swap gate stopped the web container (`docker stop
louise-web`, deploy/engine-swap/undo.sh) so that no question would load a
model onto the card while an engine was measured. TrueNAS counts an app
running only while every container of it runs: the app read "crashed" for
the length of every gate, a real crash looked the same, and a reader who
came by met a dead page.

THE RULE. A hold in the node's store (`state/node.sqlite`, key `ask_hold`:
why, by, since, until) — set by the gate (`louise node ask-hold --minutes N
--why …`), lifted by it (`--off`), and lifted by itself at `until`, so a gate
that dies never leaves Ask closed. While it holds, every QUESTION (a POST to
an Ask path: app/engines/idle_trim.py `is_question`, its voice included) is answered
503 with a Retry-After and the reason in words — "the node is measuring an
engine; back in about N min" — and nothing of it runs: no search, no model.
Every page stays up: the Library, the System tab, the Ask page itself.

The ASGI middleware is pure, as auth.ViewerGate and idle_trim.IdleClock are;
no hold is re-read at most every CACHE_S per process; a hold, at every question.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

KEY = "ask_hold"
#: the hold is read from the node's store at most this often per process
CACHE_S = 2.0
_cache: tuple[float, dict | None] = (float("-inf"), None)
_lock = threading.Lock()


def _read(con) -> dict | None:
    from app.store import db
    raw = db.get_control(con, KEY)
    try:
        got = json.loads(raw) if raw else None
    except ValueError:
        return None
    return got if isinstance(got, dict) else None


def current(now: float | None = None) -> dict | None:
    """The hold in force — {why, by, since, until} — or None (none set, or
    past its `until`). Read-only, creating nothing (node_state.peek)."""
    global _cache
    now = time.time() if now is None else now
    mono = time.monotonic()
    with _lock:
        at, hold = _cache
        # ONLY "NO HOLD" IS CACHED: a hold is read again at every question, so
        # its lift (`--off`, in another process) applies to the very next one
        # (München, 2026-12-06: the first request after --off still got 503)
        if hold is not None or mono - at >= CACHE_S:
            from app.store import node_state
            hold = node_state.peek(_read, None, error=None)
            _cache = (mono, hold)
    if hold is None or float(hold.get("until") or 0) <= now:
        return None
    return hold


def set_hold(minutes: float, why: str, *, by: str = "") -> dict:
    """Ask on hold for at most `minutes` (lifted earlier by `clear`)."""
    from contextlib import closing

    from app.store import db, node_state
    now = time.time()
    hold = {"why": why.strip() or "the node is busy", "by": by, "since": now, "until": now + minutes * 60}
    with closing(node_state.connect()) as c:
        db.set_control(c, KEY, json.dumps(hold))
    _forget()
    return hold


def clear() -> None:
    from contextlib import closing

    from app.store import db, node_state
    with closing(node_state.connect()) as c:
        db.set_control(c, KEY, "")
    _forget()


def _forget() -> None:
    global _cache
    with _lock:
        _cache = (float("-inf"), None)


def says(hold: dict, now: float | None = None) -> str:
    """The reader's sentence."""
    now = time.time() if now is None else now
    left = max(1, round((float(hold.get("until") or now) - now) / 60))
    return f"Ask is on hold: {hold.get('why') or 'the node is busy'}; back in about {left} min."


def held_request(method: str, path: str) -> bool:
    """A request the hold answers: a question, never a page."""
    from app.engines import idle_trim
    return method.upper() != "GET" and (idle_trim.is_question(path) or path.startswith("/ask/"))


class AskHold:
    """ASGI middleware: while a hold is in force, a question is answered 503
    with its reason and a Retry-After; every other request passes."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not held_request(scope.get("method", "GET"), scope.get("path", "")):
            return await self.app(scope, receive, send)
        hold = current()
        if hold is None:
            return await self.app(scope, receive, send)
        now = time.time()
        body: dict[str, Any] = {"error": {"code": 503, "type": "ask_on_hold", "message": says(hold, now)}}
        data = json.dumps(body).encode()
        retry = str(max(1, int(float(hold.get("until") or now) - now)))
        await send({"type": "http.response.start", "status": 503,
                    "headers": [(b"content-type", b"application/json"), (b"retry-after", retry.encode()),
                                (b"content-length", str(len(data)).encode())]})
        await send({"type": "http.response.body", "body": data})
