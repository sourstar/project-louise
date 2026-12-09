"""LocalAI's sign-in, the client's half (operator, 2026-12-09: "LocalAI runs
with sign-in off: I want to sign in").

With `LOCALAI_AUTH=true` LocalAI gates every route Louise calls but
/healthz and /readyz: /v1/*, /embeddings, /rerank, /vad and /system take any
user's key; /backend/shutdown|park|monitor, /api/settings, /models/apply,
/models/edit and PATCH /api/models/config-json take an ADMIN's (Tensor, from
LocalAI v5.2.0's source, 2026-12-09). The node's key is therefore an admin's:
LocalAI's legacy key list (`api_keys.json` in its configuration directory,
watched live) acts as a synthetic admin beside the signed-in users, and the
deploy writes the same key there and to LOCALAI_KEY_FILE.

THE KEY IS A SECRET HELD BY PATH (invariant 8): LOCALAI_KEY_FILE names the
file, nothing names the value. It is read when first needed and again after
a 401, never at import, never logged, never put in an error.

IT GOES TO LOCALAI ONLY: `Authorization: Bearer <key>`, the header every
OpenAI-compatible server reads, is added to a request whose origin (scheme,
host, port) is one of LOCALAI_KEY_ORIGINS — never to a peer's encoder, to
VeGa's receipts, to the gpu-probe or to an origin a collection is fetched
from. A request that already carries an Authorization header keeps its own.

NO FILE, NO HEADER: Louise is deployed with the settings before LocalAI's
sign-in is turned on, and nothing changes. A 401 from a listed origin
re-reads the file and asks once more when the key in it is another one (by
its content: CLAUDE.md, "a file's change is judged by its content"), so the
file can be written after the deploy and a rotated key is taken without a
restart. A 401 that persists comes back to the caller as it always did:
the encoder path holds it as the endpoint refusing us (a deferral,
`embeddings.EndpointMisconfigured`), never as a document's error.

THE STANDARD MECHANISM: httpx's own authentication hook (`httpx.Auth`, its
documented way to add a credential per request and to answer a 401 with a
second request), installed on app/httpc.py's pooled client and passed as
`auth=` by every model-server call that builds its own; urllib's own
request processor (`urllib.request.BaseHandler.http_request`) for the
tools that use urllib. The standardized alternative, written down: a netrc
file (`httpx.NetRCAuth`, curl, requests) is the usual per-host credential
store, but it carries a login and a password for Basic authentication and
LocalAI reads a Bearer key; it would pay if LocalAI accepted Basic, or if
several model servers each needed a key of their own.
"""
from __future__ import annotations

import logging
import threading
import urllib.request
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx

from . import config

log = logging.getLogger(__name__)

HEADER = "Authorization"


class _Key:
    """The key as the file says it now; None when there is no file, it is
    empty or it cannot be read. What changed is said once, by path."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._read = False
        self._value: str | None = None
        self._state = ""

    def value(self) -> str | None:
        if not self._read:
            return self.reread()
        return self._value

    def reread(self) -> str | None:
        path = config.LOCALAI_KEY_FILE
        with self._lock:
            value, state = None, "unset"
            if path:
                try:
                    value = Path(path).read_text(encoding="utf-8").strip() or None
                    state = "read" if value else "empty"
                except FileNotFoundError:
                    state = "absent"
                except OSError as e:
                    state = f"unreadable ({type(e).__name__})"
            if state != self._state and path:
                say = log.info if state in ("read", "absent") else log.warning
                say("LocalAI key file %s: %s", path, {
                    "read": "read; sent to LocalAI's origins only",
                    "absent": "absent; nothing sent until it is written",
                    "empty": "empty; nothing sent"}.get(state, state))
            self._value, self._read, self._state = value, True, state
            return value

    def forget(self) -> None:
        """For tests, and for a process told its key moved."""
        with self._lock:
            self._read, self._value, self._state = False, None, ""


KEY = _Key()


def listed(url: Any) -> bool:
    """Whether a URL's origin is one of LocalAI's (LOCALAI_KEY_ORIGINS)."""
    return config.origin_of(url) in config.LOCALAI_KEY_ORIGINS


def headers_for(url: Any) -> dict[str, str]:
    """The header to add to a request for `url`: the Bearer key where the
    URL is LocalAI's and a key is held, else nothing. For callers that are
    not httpx (urllib, a hand-built request)."""
    if not listed(url):
        return {}
    key = KEY.value()
    return {HEADER: f"Bearer {key}"} if key else {}


class LocalAIAuth(httpx.Auth):
    """httpx's hook: the key to LocalAI's origins, one more ask after a 401
    when the file now holds another key."""

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if HEADER in request.headers or not listed(request.url):
            yield request
            return
        key = KEY.value()
        if key:
            request.headers[HEADER] = f"Bearer {key}"
        response = yield request
        if response.status_code != 401:
            return
        fresh = KEY.reread()
        if fresh and fresh != key:
            request.headers[HEADER] = f"Bearer {fresh}"
            yield request


#: the one instance every httpx caller passes
AUTH = LocalAIAuth()


class UrllibKey(urllib.request.BaseHandler):
    """urllib's request processor: the same header, by the same rule, as an
    unredirected header (urllib drops it on a redirect)."""
    handler_order = 400

    def http_request(self, req: urllib.request.Request) -> urllib.request.Request:
        if not req.has_header(HEADER.capitalize()):
            for k, v in headers_for(req.full_url).items():
                req.add_unredirected_header(k, v)
        return req

    https_request = http_request


def install_urllib() -> None:
    """Make `urllib.request.urlopen` in this process send the key to
    LocalAI's origins (a tool's main calls it once)."""
    urllib.request.install_opener(urllib.request.build_opener(UrllibKey()))
