"""One pooled HTTP client for the paths that call a model server.

`httpx.post(url, ...)` — the module-level function — builds a whole `Client`
for that one request and throws it away: a fresh TLS context, which parses
and loads the system CA bundle, and a fresh connection, which pays the TCP
and TLS handshake again. It is the right call for something that happens
once. It is the wrong call inside a loop that feeds a GPU.

MEASURED ON THE NODE, 2026-09-22: `ssl.create_default_context` under
`embeddings._request_vectors` was 185 of 1,122 samples — 16 % of the
worker's whole CPU — while the encoder it feeds sat at 99 % of one core
waiting for work. The endpoints are on the LAN and speak plain HTTP, so the
TLS context was not even used; it is built by the constructor regardless.

So: one `Client` per process, its connection pool kept warm, requests issued
through it from every thread (httpx's Client is safe to share; each request
takes a connection from the pool). Timeouts stay per request, because they
differ per caller and per batch.

Not a general HTTP layer: acquisition has its own transports with their own
budgets and retries (`app/acquire/`), and nothing here touches the transfer
manager's byte budget (invariant 5) — these calls carry model input and
output, which the budget has never covered.
"""
from __future__ import annotations

import threading
from typing import Any

import httpx

#: How long an idle pooled connection is kept for the next request: strictly
#: UNDER every server's own idle timeout, so the client closes first and never
#: sends on a connection the server is closing at that moment (RFC 9112 §9.3,
#: §9.6; the proxy rule, upstream idle > downstream idle). LocalAI's is 120 s
#: (core/http/app.go, `IdleTimeout`), VeGa's receipts service's is above this
#: (app/vega/__main__.py `KEEPALIVE_S`). It was 120 s, EQUAL to LocalAI's: a
#: race at every 120 s idle gap. A LAN TCP handshake is what a closed idle
#: connection costs; the endpoints speak plain HTTP.
KEEPALIVE_S = 60.0

#: The pool. Sized for the callers that share it: a few model endpoints, each
#: with its own dispatch gate bounding how many requests can be in flight
#: (`app/rage/dispatch.py`), plus the searches. Keepalive holds a connection per
#: endpoint per lane rather than re-handshaking each time.
LIMITS = httpx.Limits(max_connections=64, max_keepalive_connections=32,
                      keepalive_expiry=KEEPALIVE_S)

_lock = threading.Lock()
_client: httpx.Client | None = None


def _level(request: httpx.Request) -> None:
    """THE REQUEST'S LEVEL, PUT ON HERE WHERE ITS CALLER NAMED NONE (09 §9.12,
    07 §7.8: "every request a node makes to a model endpoint carries the
    request header `Louise-Level`"). The encoder's, the reranker's, the
    translator's and the chat's callers each read it themselves
    (`dispatch.level_headers()`); the callers written after them — the
    describer, the voice path, the reranker's tokenizer — sent none, one
    omission a caller (app/model_calls.toml, the `level` column). Read at
    the send, in the caller's own thread and context: the level is the
    call's (app/engines/llm.py `_stream`, #932). A caller on a pool thread, which
    carries no level, still names its own and is left as it said.

    ADVISORY, as the spec says: no answer depends on it. httpx's own
    `event_hooks`, which is the client's standard place for it."""
    from ..rage import dispatch
    if dispatch.LEVEL_HEADER not in request.headers:
        request.headers.update(dispatch.level_headers())


def client() -> httpx.Client:
    """The process's client, built on first use."""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = httpx.Client(limits=LIMITS, follow_redirects=False,
                                       event_hooks={"request": [_level]})
    return _client


def post(url: str, **kw: Any) -> httpx.Response:
    return client().post(url, **kw)


def get(url: str, **kw: Any) -> httpx.Response:
    return client().get(url, **kw)


def put(url: str, **kw: Any) -> httpx.Response:
    return client().put(url, **kw)


def patch(url: str, **kw: Any) -> httpx.Response:
    return client().patch(url, **kw)


def reset() -> None:
    """Drop the client and its pool — for tests, and for a process that has
    just been told its endpoints moved."""
    global _client
    with _lock:
        old, _client = _client, None
    if old is not None:
        try:
            old.close()
        except Exception:                               # noqa: BLE001
            pass


# THE SERVER'S REASON ON EVERY REFUSAL (2026-11-21, the Bug session: an Ask
# question answered "400 Bad Request" and nothing else). `raise_for_status`
# names the status alone; LocalAI says why in the body ("exceeds the
# available context size", an unknown field, an unloaded model). The chat
# calls carried it since 2026-11-16 (app/engines/llm.py `refuse_on_error`); the
# reranker, the translator and the encoder did not.
#: what of a refusal's body is said
ERROR_BODY_CHARS = 300


#: THE DEVICE HAS NO ROOM NOW (LocalAI with the park patch, the server's 0027;
#: docs/notes/parking-step-2.md §3.4, 4): HTTP 503, `Retry-After`, and this
#: error type — a parked model whose weights cannot come back, a context that
#: cannot be created, a computation that cannot be placed. Nothing is wrong
#: with the request or the model, and the same request may be served a moment
#: later: A DEFERRAL FOR EVERY CLIENT, never an error written to a document.
#: The document path defers on any 5xx that is not an input's own refusal
#: (app/engines/embeddings.py `EndpointBusy`); a question's calls keep their own
#: fallback and can tell this answer from a fault (`no_room`)
NO_ROOM = "no_room_on_device"
NO_ROOM_RETRY_S = 2.0


def no_room(r: Any) -> float | None:
    """Whether an answer is LocalAI's "the device has no room now": the
    seconds after which it says to ask again (its `Retry-After`; where that
    is missing or unreadable, NO_ROOM_RETRY_S), else None. The status AND the
    type: a 503 is also a model that loads and a load in cooldown. Never
    raises."""
    try:
        if getattr(r, "status_code", None) != 503:
            return None
        body = r.json()
        kind = (body.get("error") or {}).get("type") if isinstance(body, dict) else None
        if kind != NO_ROOM:
            return None
    except Exception:                    # noqa: BLE001 — a body that is not JSON says no such thing
        return None
    try:
        after = float(r.headers.get("Retry-After"))
        return after if 0 <= after <= 3600 else NO_ROOM_RETRY_S
    except Exception:                    # noqa: BLE001
        return NO_ROOM_RETRY_S


class ModelRefused(httpx.HTTPStatusError):
    """A model server's error answer: the status AND the first
    ERROR_BODY_CHARS of its body. An `httpx.HTTPStatusError`, `.response`
    and `.request` kept, so every handler of one handles it."""

    @property
    def retry_after_s(self) -> float | None:
        """Not None when the answer was "the device has no room now"
        (`no_room`): a deferral, and the seconds after which to ask again."""
        return no_room(self.response)


def refusal(r: httpx.Response) -> tuple[str, str]:
    """(message, body) of an error answer: "<status> from <url>: <reason>",
    a streamed body read first; the reason the status phrase where the body
    says nothing or cannot be read."""
    try:
        r.read()
        text = r.text
    except Exception:                    # noqa: BLE001 — the status is still said
        text = ""
    try:
        url = r.request.url
    except Exception:                    # noqa: BLE001 — a response built without its request
        url = "the model server"
    reason = " ".join(text.split())[:ERROR_BODY_CHARS] or getattr(r, "reason_phrase", "") or "no reason given"
    return f"{r.status_code} from {url}: {reason}", text


def raise_for_status(r: httpx.Response, cls: type[httpx.HTTPStatusError] = ModelRefused) -> None:
    """`r.raise_for_status()`, carrying the server's reason (`refusal`). It
    wraps httpx's own check, so whatever that calls an error, this does;
    anything but an httpx Response is left to its own check, as before."""
    try:
        r.raise_for_status()
    except httpx.HTTPStatusError as e:
        if not isinstance(r, httpx.Response):
            raise
        message, _ = refusal(r)
        raise cls(message, request=e.request, response=r) from None
