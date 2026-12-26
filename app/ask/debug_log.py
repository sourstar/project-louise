"""THE DEBUG LOG (docs/notes/client-interfaces.md §5; operator, 2026-12-26:
"yes, start with the debug log"; 07 §7.4): every request one person's
interface makes, with its answer's status, size and times — the node's, and
the browser's own.

WHOSE. An account whose `debug` flag an admin set (the users tab,
app/ask/users.py), and only while that person has RECORDING on, in the debug
tab: the flag shows the tab, the switch records. It stays on until switched off.
A reader with no account and the admin token have no profile, so no log.

WHERE. `<LOUISE_ROOT>/state/debug-log/<name>/` (0700, files 0600): `recording`
(the switch: it is there or it is not), `log.jsonl`, and `log.1.jsonl`, the one
before it — half of `CAP_BYTES` each, the older dropped. Gone with the account.

A LINE is one of two kinds:
- `request`, written by the node: `rid`, `at` (epoch s), `method`, `path` (its
  query with it), `status`, `client` (X-Louise-Client), `body` (JSON or text, its first
  `BODY_CHARS`), `sent` and `size` (bytes in and out), `type`, `first_ms` and `ms`
  (to the answer's first and last byte), `events` (a stream's: when each kind
  of event was first sent, and how many), `stages` (the search's own timings, where the
  call has them), `error` (why, where it was refused or failed), `cut` (the
  caller went before the end);
- `browser`, sent by the page (static/debug.js): `path`, `at`, `send_ms`,
  `first_ms`, `ms`, `size` from Resource Timing, or a `render` with its
  `name` and `ms` from User Timing.
The answer's CONTENT is not kept, and neither is what a person says (audio) or
uploads: their type and size are.

JOINED by `rid`, which the node sends as `Server-Timing` (W3C) and a browser
gives its page over HTTPS alone; over plain HTTP by the address and the nearest
time, the page's clock corrected by the time it says it is.

NEVER WRITTEN (invariant 8): cookies and headers; the body of a login; the
value of a key that names a secret (`token`, `password`, `secret`, `key`, …), in JSON
or an address; and, wherever it stands, the very token this request carried.

WHO WRITES. The request only puts its line in a bounded queue; one daemon
thread writes (CLAUDE.md: telemetry is published by someone other than the
thread doing the work). A full queue drops the line and the next one says how many.
Recording never raises into a request. With nobody recording, a request costs a stat.

THE STANDARD this is not: HAR (HTTP Archive), what a browser's own developer
tools export. It has no place for the node's stages, and a phone has no
developer tools; a line maps onto a HAR entry if a tool is to read it."""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from secrets import token_hex
from urllib.parse import unquote

#: the folder beside the node's own state (`state/`), one directory per account. The
#: callers hand it in as `home` (architecture-layout.md §5.4: nothing here reads the root)
FOLDER = "debug-log"
CAP_BYTES = 16 << 20
BODY_CHARS = 16_000
ERROR_CHARS = 2_000
QUEUE_MAX = 5_000
#: a page's batch of browser times: this many entries at most
BATCH_MAX = 500
#: joined without `rid`: the page's time and the node's no further apart than this
JOIN_S = 5.0
#: not logged: the files of the page itself, and the log's own requests
NOT_LOGGED = ("/static/", "/api/ask/debug", "/debug", "/healthz", "/favicon")
#: a body never read, even in part: it IS a secret
SECRET_BODIES = ("/login", "/api/login", "/admin/login")
_NAMES_A_SECRET = r"[\w-]*(?:token|password|passwd|secret|api[_-]?key|authorization|cookie|credential)[\w-]*"
_JSON_SECRET = re.compile(rf'("{_NAMES_A_SECRET}"\s*:\s*)(?:"(?:[^"\\]|\\.)*"?|[^\s,}}\]"]+)', re.I)
_QUERY_SECRET = re.compile(rf"((?:^|[?&]){_NAMES_A_SECRET}=)[^&#]*", re.I)
GONE = "[not logged]"

_NOW: ContextVar[dict[str, Any] | None] = ContextVar("debug_log_line", default=None)
_LOCK = threading.Lock()
_QUEUE: "queue.Queue[tuple[Path, str, dict[str, Any]] | threading.Event]" = queue.Queue(maxsize=QUEUE_MAX)
_WRITER: list[threading.Thread] = []
_DROPPED = [0]


# ---- whose, and whether --------------------------------------------------------

def _dir(home: Path, name: str) -> Path:
    return home / name


def allowed(name: str | None) -> bool:
    """The account has the flag."""
    from . import users
    if not name:
        return False
    try:
        return any(u.name == name and u.debug and u.state() == "active" for u in users.load())
    except users.UserError:
        return False


def recording(home: Path, name: str | None) -> bool:
    return allowed(name) and (_dir(home, str(name)) / "recording").exists()


def _anyone(home: Path) -> bool:
    """Somebody records now: asked by every request, so a cheap no."""
    from . import users
    try:
        return any(u.debug and (_dir(home, u.name) / "recording").exists() for u in users.load())
    except users.UserError:
        return False


def shown_to(viewer: Any) -> bool:
    """The debug tab, for a page's menu."""
    from . import auth
    return allowed(auth.account(viewer))


def on_for(home: Path, viewer: Any) -> bool:
    """Whether a page loads static/debug.js."""
    from . import auth
    return recording(home, auth.account(viewer))


def switch(home: Path, name: str, on: bool) -> None:
    d = _dir(home, name)
    if on:
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        (d / "recording").touch(mode=0o600)
    else:
        (d / "recording").unlink(missing_ok=True)


# ---- what is never written -----------------------------------------------------------

def scrub(text: str, carried: list[str] | tuple[str, ...] = ()) -> str:
    for t in carried:
        if len(t) >= 6:
            text = text.replace(t, GONE)
    return _JSON_SECRET.sub(rf'\1"{GONE}"', text)


def _address(path: str, query: str, carried=()) -> str:
    q = _QUERY_SECRET.sub(rf"\1{GONE}", unquote(query)) if query else ""
    return scrub(path + (f"?{q}" if q else ""), carried)[:ERROR_CHARS]


# ---- writing --------------------------------------------------------------------------

def _files(home: Path, name: str) -> tuple[Path, Path]:
    return _dir(home, name) / "log.jsonl", _dir(home, name) / "log.1.jsonl"


def _write(home: Path, name: str, line: dict[str, Any]) -> None:
    now, before = _files(home, name)
    with _LOCK:
        if not now.parent.is_dir():
            return                                  # the account, or its log, went meanwhile
        raw = (json.dumps(line, ensure_ascii=False, separators=(",", ":"), default=str) + "\n").encode("utf-8", "replace")
        if now.exists() and now.stat().st_size + len(raw) > CAP_BYTES // 2:
            os.replace(now, before)
        fd = os.open(now, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "ab") as f:
            f.write(raw)


def _run() -> None:
    while True:
        got = _QUEUE.get()
        if isinstance(got, threading.Event):
            got.set()
            continue
        try:
            _write(*got)
        except Exception as e:   # noqa: BLE001 — a full drive ends no thread; said, once a line
            print(f"[warn:debug-log] a line was not written: {type(e).__name__}: {e}", file=sys.stderr, flush=True)


def _put(home: Path, name: str, line: dict[str, Any]) -> None:
    with _LOCK:
        if not _WRITER or not _WRITER[0].is_alive():
            _WRITER[:] = [threading.Thread(target=_run, name="debug-log", daemon=True)]
            _WRITER[0].start()
    if _DROPPED[0]:
        line = {**line, "dropped_before": _DROPPED[0]}
    try:
        _QUEUE.put_nowait((home, name, line))
        if "dropped_before" in line:
            _DROPPED[0] = 0
    except queue.Full:
        _DROPPED[0] += 1


def flush(timeout: float = 2.0) -> None:
    """What was put before this is written, or `timeout` has passed."""
    if _WRITER and _WRITER[0].is_alive():
        done = threading.Event()
        try:
            _QUEUE.put(done, timeout=timeout)
        except queue.Full:
            return
        done.wait(timeout)


def note(**more: Any) -> None:
    """Something the work knows of the request it answers (`stages`), beside
    its line; nothing where none is recorded."""
    line = _NOW.get()
    if line is not None:
        line.update({k: v for k, v in more.items() if v})


# ---- the requests ----------------------------------------------------------------------

class Recorder:
    """ASGI middleware, outermost: what the caller waited is what is timed,
    a gate's hold included. Pure ASGI, as auth.ViewerGate is, so a caller's
    disconnect still reaches the search."""

    def __init__(self, app, home: Callable[[], Path]) -> None:
        self.app, self.home = app, home            # `home` asked at each request, as the root is

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(NOT_LOGGED) or not _anyone(home := self.home()):
            return await self.app(scope, receive, send)
        from starlette.requests import Request
        from . import auth
        req = Request(scope)
        carried = auth.tokens_of(req.headers, req.cookies)
        name = auth.account(auth.viewer_of(carried))
        if not recording(home, name):
            return await self.app(scope, receive, send)
        t0 = time.perf_counter()

        def ms() -> float:
            return round((time.perf_counter() - t0) * 1000, 1)
        line: dict[str, Any] = {"kind": "request", "rid": token_hex(6), "at": round(time.time(), 3),
                                "method": scope["method"],
                                "path": _address(scope["path"], scope.get("query_string", b"").decode("latin-1"), carried)}
        client = req.headers.get(auth.CLIENT_HEADER)
        if client:
            line["client"] = client[:80]
        sent, body, said = 0, bytearray(), bytearray()
        size, ended, stream = 0, False, False
        events: dict[str, list[float]] = {}
        in_type = (req.headers.get("content-type") or "").split(";")[0].strip().lower()
        text_in = (in_type.endswith("json") or in_type.startswith("text/") or in_type.endswith("urlencoded")) \
            and scope["path"] not in SECRET_BODIES

        async def reading():
            nonlocal sent
            m = await receive()
            if m["type"] == "http.request":
                part = m.get("body", b"")
                sent += len(part)
                if text_in and len(body) < BODY_CHARS * 4:
                    body.extend(part[:BODY_CHARS * 4 - len(body)])
            return m

        async def writing(m):
            nonlocal size, ended, stream
            if m["type"] == "http.response.start":
                line["status"] = m["status"]
                line["first_ms"] = ms()
                heads = list(m.get("headers") or [])
                kind = next((v.decode("latin-1") for k, v in heads if k.lower() == b"content-type"), "")
                line["type"] = kind.split(";")[0]
                stream = line["type"] == "text/event-stream"
                m = {**m, "headers": [*heads, (b"server-timing", f'louise;desc="{line["rid"]}";dur={line["first_ms"]}'
                                               .encode("ascii"))]}
            elif m["type"] == "http.response.body":
                part = m.get("body", b"")
                size += len(part)
                if stream:
                    for kind in re.findall(rb"^event: ?([\w.-]{1,40})", part, re.M):
                        e = events.setdefault(kind.decode(), [ms(), 0])
                        e[1] += 1
                elif line.get("status", 200) >= 400 and len(said) < ERROR_CHARS * 4:
                    said.extend(part[:ERROR_CHARS * 4 - len(said)])
                ended = not m.get("more_body", False)
            await send(m)

        was = _NOW.set(line)
        try:
            await self.app(scope, reading, writing)
        except BaseException as e:
            line["error"] = scrub(f"{type(e).__name__}: {e}", carried)[:ERROR_CHARS]
            raise
        finally:
            _NOW.reset(was)
            try:
                # refused before its body was read: the size the caller said
                said_len = req.headers.get("content-length", "")
                sent = max(sent, int(said_len)) if said_len.isdigit() else sent
                line.update(ms=ms(), sent=sent, size=size)
                if in_type and sent:
                    line["sent_type"] = in_type
                if body:
                    text = scrub(body.decode("utf-8", "replace"), carried)
                    if in_type.endswith("urlencoded"):
                        text = _QUERY_SECRET.sub(rf"\1{GONE}", unquote(text))
                    line["body"] = text[:BODY_CHARS]
                if said:
                    line["error"] = scrub(said.decode("utf-8", "replace"), carried)[:ERROR_CHARS]
                if events:
                    line["events"] = {k: {"first_ms": v[0], "n": int(v[1])} for k, v in events.items()}
                if not ended:
                    line["cut"] = True
                _put(home, str(name), line)
            except Exception as e:   # noqa: BLE001 — never into the request
                print(f"[warn:debug-log] a request was not recorded: {type(e).__name__}", file=sys.stderr, flush=True)


# ---- the browser's own times --------------------------------------------------------------

def _num(v: Any) -> float | None:
    return round(float(v), 1) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e13 else None


def browser(home: Path, name: str, now: float, entries: list[dict[str, Any]], carried: list[str]) -> int:
    """A page's batch: `now` is its clock's time (ms since the epoch), each
    entry's `at` by the same clock; kept by the node's. How many were taken."""
    off = time.time() - now / 1000
    n = 0
    for e in entries[:BATCH_MAX]:
        at = e.get("at") if isinstance(e, dict) else None
        if _num(at) is None:
            continue
        line: dict[str, Any] = {"kind": "browser", "at": round(at / 1000 + off, 3)}
        if isinstance(e.get("path"), str):
            path, _, q = e["path"].partition("?")
            line["path"] = _address(path, q, carried)
            if line["path"].startswith(NOT_LOGGED):
                continue
        elif isinstance(e.get("name"), str):
            line["name"] = scrub(e["name"], carried)[:80]
        else:
            continue
        if re.fullmatch(r"[0-9a-f]{12}", str(e.get("rid") or "")):
            line["rid"] = e["rid"]
        line.update({k: v for k in ("send_ms", "first_ms", "ms", "size") if (v := _num(e.get(k))) is not None})
        _put(home, name, line)
        n += 1
    return n


# ---- reading ---------------------------------------------------------------------------------

def status(home: Path, name: str) -> dict[str, Any]:
    flush()
    return {"recording": recording(home, name), "bytes": sum(f.stat().st_size for f in _files(home, name) if f.exists()),
            "cap_bytes": CAP_BYTES}


def lines(home: Path, name: str) -> Iterator[bytes]:
    """The log as kept, oldest first: JSON lines."""
    flush()
    for f in reversed(_files(home, name)):
        try:
            with f.open("rb") as h:
                yield from h
        except FileNotFoundError:
            continue


def entries(home: Path, name: str, limit: int = 200) -> list[dict[str, Any]]:
    """The newest first, a request's browser times under it as `browser`."""
    requests: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []
    for raw in lines(home, name):
        try:
            e = json.loads(raw)
        except ValueError:
            continue                                      # a line cut by a crash
        (requests if e.get("kind") == "request" else others).append(e)
    by_rid = {e["rid"]: e for e in requests}
    by_path: dict[str, list[dict[str, Any]]] = {}
    for e in requests:
        by_path.setdefault(e["path"], []).append(e)
    left = []
    for b in others:
        r = by_rid.get(b.get("rid"))
        if r is None and "path" in b:
            near = [e for e in by_path.get(b["path"], ()) if "browser" not in e and abs(e["at"] - b["at"]) <= JOIN_S]
            r = min(near, key=lambda e: abs(e["at"] - b["at"]), default=None)
        if r is None or "browser" in r:
            left.append(b)
        else:
            r["browser"] = {k: v for k, v in b.items() if k not in ("kind", "path", "rid")}
    return sorted([*requests, *left], key=lambda e: e["at"], reverse=True)[:limit]


def delete(home: Path, name: str) -> None:
    """The log deleted; the switch stays as it is."""
    flush()
    with _LOCK:
        for f in _files(home, name):
            f.unlink(missing_ok=True)


def forget(home: Path, name: str) -> None:
    """All of it: the account was removed."""
    flush()
    with _LOCK:
        shutil.rmtree(_dir(home, name), ignore_errors=True)
