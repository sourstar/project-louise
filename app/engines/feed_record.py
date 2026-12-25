"""THE FEED, RECORDED: every embedding request a collection sends, as it was
sent, for a stand-alone replay of the very same feed (operator, 2026-12-21:
"the only comparison that makes sense is … 1. Run the real embedding,
recording what has been processed 2. Run the stand alone embedding of the
very same feed. This applies to any collection when an embedding
performance improvement has to be investigated"; docs/notes/measuring.md
§15).

    louise dev feed-record <collection> --minutes N     # arms it
    python -m tools.measure.feed_replay <file.jsonl> …  # the same feed alone

ARMED BY A FILE, read by the node: `<collection>/state/feed-record.json`
({"path", "until", "max_bytes"}), written by the command. The collection's
embed stream reads it when it starts and at each rollover (`watch`, about
every two minutes), so a recording begins within one rollover and ends at
`until` or at `max_bytes` written, whichever is first. Nothing is read per
request but a dict.

WHAT A LINE HOLDS (one JSON object per request, in the order answered):
`sent` (wall clock when it was sent), `took` (seconds to its answer), the
`lane` (the thread that sent it: the stream's lanes, so the replay can keep
their number), `url`, `status`, the `tokens` the answer stated (None where
it stated none), `texts`, the `body` exactly as sent (a VeGa request's
tagged inputs included), and `plain`, the texts untagged, for a replay
straight to the engine. The time between a lane's answer and its next send
is the time the production path spent outside the encoder.

WRITTEN BY ITS OWN THREAD (telemetry is published by someone other than
the thread doing the work): a request only puts its line on a queue; a
full queue drops the line and counts it, never waits. A recording that
dropped lines says so in its last line (`{"end": …, "dropped": n}`), and
the replay refuses a feed with holes unless told.

The standard alternative: an HTTP capture at the proxy (mitmproxy's flow
dump, a HAR file) records the same bodies without the app's help; it would
pay where the app cannot be changed. Here the app names the lane and the
collection, which a capture cannot, and a HAR of base64 vectors is ~10x the
size of these lines (answers are not kept).
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: the control file, in the collection's `state/`
CONTROL = "feed-record.json"
#: lines waiting for the writer; past it a line is dropped and counted
QUEUE_MAX = 4096
#: the default cap of one recording (measurement is a writer: measuring.md §4)
MAX_BYTES = 2 << 30


@dataclass
class _Recording:
    name: str
    path: Path
    until: float
    max_bytes: int
    written: int = 0
    dropped: int = 0
    lines: "queue.Queue[dict | None]" = field(default_factory=lambda: queue.Queue(QUEUE_MAX))
    thread: threading.Thread | None = None
    closed: bool = False


_lock = threading.Lock()
_armed: dict[str, _Recording] = {}


def control_path(collection) -> Path | None:
    m = getattr(collection, "manifest_path", None)
    return Path(m).parent / CONTROL if m is not None else None


def write_control(state_dir: Path, path: Path, minutes: float, max_bytes: int = MAX_BYTES) -> dict:
    """What `louise dev feed-record` writes: the recording's file, its end."""
    spec = {"path": str(path), "until": time.time() + float(minutes) * 60.0, "max_bytes": int(max_bytes)}
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    tmp = Path(state_dir) / (CONTROL + ".tmp")
    tmp.write_text(json.dumps(spec), encoding="utf-8")
    tmp.replace(Path(state_dir) / CONTROL)
    return spec


def watch(collection) -> None:
    """At a stream's start and each rollover: arm what the control file
    asks, end what it no longer asks or what has run out. Never raises."""
    try:
        name = collection.name
        cp = control_path(collection)
        spec = None
        if cp is not None and cp.is_file():
            spec = json.loads(cp.read_text(encoding="utf-8"))
        now = time.time()
        with _lock:
            rec = _armed.get(name)
        if rec is not None and (spec is None or str(spec.get("path")) != str(rec.path) or now >= rec.until):
            disarm(name)
            rec = None
        if spec is not None and rec is None and now < float(spec["until"]) \
                and not Path(spec["path"]).exists():
            arm(name, Path(spec["path"]), float(spec["until"]), int(spec.get("max_bytes") or MAX_BYTES))
    except Exception as e:   # noqa: BLE001 — a recording never stops the stream
        log.warning("feed record for %s: %s", getattr(collection, "name", "?"), e)


def arm(name: str, path: Path, until: float, max_bytes: int = MAX_BYTES) -> None:
    rec = _Recording(name, Path(path), until, max_bytes)
    rec.path.parent.mkdir(parents=True, exist_ok=True)
    rec.thread = threading.Thread(target=_write, args=(rec,), name=f"feed-record-{name}", daemon=True)
    with _lock:
        old = _armed.pop(name, None)
        _armed[name] = rec
    if old is not None:
        _close(old)
    rec.thread.start()
    log.info("[%s] feed record: %s until %s", name, rec.path, time.strftime("%H:%M:%S", time.localtime(until)))


def disarm(name: str) -> None:
    with _lock:
        rec = _armed.pop(name, None)
    if rec is not None:
        _close(rec)


def _close(rec: _Recording) -> None:
    if rec.closed:
        return
    rec.closed = True
    try:
        rec.lines.put(None, timeout=5)
    except queue.Full:
        pass
    if rec.thread is not None and rec.thread is not threading.current_thread():
        rec.thread.join(timeout=30)


def note(name: str, *, url: str, body: dict, sent: float, took: float, status: int,
         tokens: int | None, plain: list[str]) -> None:
    """One request answered, as it was sent. A dict lookup where nothing is
    armed; never raises, never waits."""
    rec = _armed.get(name)
    if rec is None or rec.closed:
        return
    if time.time() >= rec.until:
        disarm(name)
        return
    line = {"sent": round(sent, 6), "took": round(took, 6), "lane": threading.current_thread().name,
            "url": url, "status": int(status), "tokens": tokens, "texts": len(plain),
            "body": body, "plain": plain}
    try:
        rec.lines.put_nowait(line)
    except queue.Full:
        rec.dropped += 1


def _write(rec: _Recording) -> None:
    try:
        capped = False
        with open(rec.path, "a", encoding="utf-8") as f:
            while True:
                line = rec.lines.get()
                if line is None:
                    break
                s = json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n"
                f.write(s)
                rec.written += len(s.encode("utf-8"))
                if rec.written >= rec.max_bytes:
                    # the feed ENDS here, whole up to this line: what came
                    # after is not recorded, which is not a hole in it
                    rec.closed = capped = True
                    log.info("[%s] feed record: %s reached its cap of %d bytes", rec.name, rec.path,
                             rec.max_bytes)
                    break
            f.write(json.dumps({"end": time.time(), "dropped": rec.dropped, "bytes": rec.written,
                                "capped": capped}) + "\n")
    except Exception as e:   # noqa: BLE001
        log.warning("[%s] feed record: %s", rec.name, e)
    finally:
        with _lock:
            if _armed.get(rec.name) is rec:
                _armed.pop(rec.name, None)


def armed() -> dict[str, Any]:
    with _lock:
        return {n: str(r.path) for n, r in _armed.items()}
