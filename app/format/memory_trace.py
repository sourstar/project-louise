"""THE MAIN PROCESS'S CLIMB, WRITTEN DOWN WHERE ITS DEATH CANNOT ERASE IT
(2026-12-03, the fourth worker hold: the kernel killed the worker's MAIN
process at 15.4 GiB, 13:48:21Z).

The memory lines named the climber — "Held by: the main process 10,776 MiB"
at 13:43:55, 11,021 at 13:47:40, 14,718 at 13:48:21 — but not what in it
climbed: the parse journal (app/engines/parse_journal.py) was empty at the kill, and
a process the kernel kills writes nothing. So the main process writes its own
memory down every second, and what each of its busy threads was doing each
time it grew, to files its guard reads when it is gone (app/node/worker_guard.py)
and copies into the hold:

- THE SAMPLES (`<root>/state/memory-trace.json`): its anonymous resident
  memory (`RssAnon`) every EVERY_S, the last KEEP of them, rewritten in place
  (a temporary file and a rename: a reader never sees half of one).
- THE STEPS (`<root>/state/memory-steps.json`): each time the memory stands
  STEP_BYTES above its lowest since the last step, every thread not waiting,
  by name, with its innermost frames of this application (`FRAMES`), and
  glibc's own count of the heap (`mallinfo2`): what is in use, and what is
  FREE BUT HELD — a peak freed and kept by the allocator is not the same
  defect as memory still in use. The last STEPS_KEPT steps, written only when
  one is taken.
- AND THE ALLOCATORS glibc does not see (2026-12-03, the fifth climb: +4.8
  GiB in 22 s with glibc's heap flat at 6.1-6.4 GiB, read at first as native
  memory; it was a wikidata part's records decoded whole into small Python
  objects). CPython's small-object allocator (objects of 512 bytes or less)
  maps its own arenas, outside malloc — measured: 400,000 small JSON records,
  RssAnon +690 MiB, mallinfo2 +3 MiB — so a step also counts its blocks
  (`sys.getallocatedblocks`, ~2 ms over 15 M blocks); and pyarrow's default
  pool (mimalloc in pyarrow 25) is outside it too, so a step counts its bytes
  (`pyarrow.total_allocated_bytes`, where pyarrow is loaded). Lance's Rust
  allocates through libc's malloc: glibc's count holds it.

THE STANDARD, written down: a sampling profiler (py-spy's `dump`, austin)
reads the same stacks from outside the process without touching it; neither
is in the image, and py-spy needs ptrace, which the container does not grant.
`sys._current_frames` is CPython's own reading of the same thing, in the
process, at a cost of a few milliseconds per step. `faulthandler` (SIGUSR1,
app/node/worker.py `_register_stack_dump`) prints every stack on demand, never by
itself at a climb. tracemalloc would name the allocating lines themselves, at
roughly twice the memory and a slower process: the step's stacks say which
work, which is what a hold is released on.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

TRACE_FILE = "memory-trace.json"
STEPS_FILE = "memory-steps.json"
#: one sample a second: the fourth hold climbed 3.7 GiB in 41 s
EVERY_S = 1.0
#: samples kept: three minutes
KEEP = 180
#: a step is taken each time the memory stands this far above its lowest since the last
STEP_BYTES = 256 * 2 ** 20
#: steps kept
STEPS_KEPT = 20
#: frames of this application kept per thread, innermost last: 12 since
#: 2026-12-07, when 6 showed 37 threads deep in a records frame read and not
#: who had called them (the embed stream: worker.py work → _load_chunks →
#: record_source → pack/records, nine frames)
FRAMES = 12
#: innermost frames that are a thread WAITING (the standard library's own
#: waits): such a thread is counted, not listed
_WAITS = frozenset({"wait", "get", "select", "poll", "_wait_for_tstate_lock", "accept", "recv", "recv_into",
                    "readline", "readinto", "acquire", "join", "result", "sleep", "_recv", "_recv_bytes",
                    "_poll", "epoll", "wait_for", "_worker", "serve_forever", "handle_request"})
_APP = os.sep + "app" + os.sep

_lock = threading.Lock()
_samples: deque = deque(maxlen=KEEP)
_steps: deque = deque(maxlen=STEPS_KEPT)
_state: dict[str, Any] = {}


def rss_anon(status: str = "/proc/self/status") -> int | None:
    """This process's RssAnon in bytes; None where /proc does not read."""
    try:
        with open(status, encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("RssAnon:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


class _Mallinfo2(ctypes.Structure):
    _fields_ = [(n, ctypes.c_size_t) for n in ("arena", "ordblks", "smblks", "hblks", "hblkhd", "usmblks",
                                                 "fsmblks", "uordblks", "fordblks", "keepcost")]


#: `mallinfo2` walks every free chunk of every arena HOLDING its lock: 227 ms
#: over 1.5 M free chunks measured here, and every allocation of the worker in
#: that arena waits meanwhile. A reading slower than this is not taken again
#: for HEAP_BACKOFF_S; the step says so
HEAP_SLOW_S = 0.1
HEAP_BACKOFF_S = 60.0


def heap() -> dict[str, Any] | None:
    """glibc's count of the heap (`mallinfo2`, glibc 2.33): `in_use` (the
    arenas' blocks in use and the mmapped ones), `free_held` (free blocks the
    arenas keep), `took_ms`; None where it is not glibc. Within
    HEAP_BACKOFF_S of a reading slower than HEAP_SLOW_S: `{"skipped": why}`."""
    now = time.monotonic()
    if now < _state.get("heap_after", 0.0):
        return {"skipped": _state.get("heap_why", "")}
    try:
        fn = ctypes.CDLL("libc.so.6").mallinfo2
        fn.restype = _Mallinfo2
        m = fn()
    except (OSError, AttributeError):
        return None
    took = time.monotonic() - now
    if took > HEAP_SLOW_S:
        _state["heap_after"] = time.monotonic() + HEAP_BACKOFF_S
        _state["heap_why"] = f"the last reading took {took * 1e3:.0f} ms, holding glibc's arena locks"
    return {"in_use": int(m.uordblks + m.hblkhd), "free_held": int(m.fordblks), "arena": int(m.arena),
            "took_ms": round(took * 1e3, 1)}


def allocators() -> dict[str, Any]:
    """What the allocators glibc's count misses hold: Python's small objects
    (`py_blocks`, blocks of 512 bytes or less in use) and Arrow's pool
    (`arrow`, bytes, with its backend) where pyarrow is loaded."""
    out: dict[str, Any] = {"py_blocks": sys.getallocatedblocks()}
    pa = sys.modules.get("pyarrow")
    if pa is not None:
        try:
            out["arrow"] = int(pa.total_allocated_bytes())
            out["arrow_pool"] = pa.default_memory_pool().backend_name
        except Exception as e:   # noqa: BLE001 — a half-loaded pyarrow: its count is absent, not the step
            out["arrow"] = f"unread: {type(e).__name__}"
    return out


def reserved() -> int | str | None:
    """What the worker's parse budget counts as reserved now
    (`parallel.reserved`: the parts in flight, a pass's children, what a pass
    holds), beside the memory the step climbed to: how much of the climb the
    budget knew of. None where the pool's module is not loaded. Asked for by
    München (2026-12-03, 18:31Z): the steps of the first pack pass after the
    sixth kill could not say it."""
    par = sys.modules.get("app.engines.parallel")
    if par is None:
        return None
    try:
        return int(par.reserved())
    except Exception as e:   # noqa: BLE001 — an unread count is absent, never the step
        return f"unread: {type(e).__name__}"


def _short(filename: str, name: str, line: int) -> str:
    at = filename.rfind(_APP)
    where = filename[at + 1:] if at >= 0 else os.path.basename(filename)
    return f"{where}:{line} {name}"


def busy_threads(*, frames: dict | None = None, names: dict | None = None) -> tuple[list[dict], int]:
    """Every thread of this process but the caller that is not waiting: its
    name, its innermost frame, and its innermost FRAMES of this application;
    and how many threads were waiting. `frames` and `names` (ident -> frame,
    ident -> name) are this process's own unless given (tests)."""
    frames = sys._current_frames() if frames is None else frames
    names = {t.ident: t.name for t in threading.enumerate()} if names is None else names
    me = threading.get_ident()
    busy, waiting = [], 0
    for ident, frame in frames.items():
        if ident == me:
            continue
        inner = frame
        stack = []
        f = frame
        while f is not None:
            stack.append(f)
            f = f.f_back
        code = inner.f_code
        if code.co_name in _WAITS and _APP not in code.co_filename:
            waiting += 1
            continue
        app = [s for s in stack if _APP in s.f_code.co_filename][:FRAMES]
        busy.append({"thread": names.get(ident, str(ident)),
                     "at": _short(code.co_filename, code.co_name, inner.f_lineno),
                     "app": [_short(s.f_code.co_filename, s.f_code.co_name, s.f_lineno) for s in reversed(app)]})
    return busy, waiting


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _write(path: Path, doc: dict[str, Any]) -> str | None:
    """`doc` written in place (a temporary file and a rename); what failed, in
    words, or None. A failure never stops the worker for a trace, and is never
    silent either: it is kept in the trace and said in the hold (until
    2026-12-03 an OSError was dropped in silence, and anything else ended the
    sample)."""
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(doc, separators=(",", ":"), default=str), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as e:   # noqa: BLE001 — said in the trace, never raised into the worker
        return f"{path.name}: {type(e).__name__}: {e}"[:300]
    return None


def sample(state_dir: Path, *, rss: int | None = None, at: str | None = None) -> dict[str, Any] | None:
    """One sample, written; a step taken and written where the memory stands
    STEP_BYTES above its lowest since the last step. The step, or None."""
    rss = rss_anon() if rss is None else rss
    if rss is None:
        return None
    at = at or _now()
    step = None
    with _lock:
        _samples.append([at, rss])
        low = min(_state.get("low", rss), rss)
        _state["low"] = low
        if rss - low >= STEP_BYTES:
            busy, waiting = busy_threads()
            step = {"at": at, "rss_anon": rss, "from": low, "heap": heap(), **allocators(),
                    "reserved": reserved(), "busy": busy, "waiting": waiting}
            _steps.append(step)
            _state["low"] = rss
        steps = {"pid": os.getpid(), "step_bytes": STEP_BYTES, "steps": list(_steps)} if step else None
    # the steps first: they say what climbed, the samples only how much
    if steps is not None:
        why = _write(state_dir / STEPS_FILE, steps)
        with _lock:
            if why:
                _state["steps_failed"] = f"{at}: {why}"
            else:
                _state.pop("steps_failed", None)
    with _lock:
        doc = {"pid": os.getpid(), "every_s": EVERY_S, "samples": list(_samples)}
        for key in ("failed", "steps_failed", "trace_failed"):
            if _state.get(key):
                doc[key] = _state[key]
        if _state.get("steps_failed") and _steps:
            # what the steps file could not keep, in short, where it is read
            doc["last_steps"] = [_short_step(x) for x in list(_steps)[-4:]]
    why = _write(state_dir / TRACE_FILE, doc)
    with _lock:
        if why:
            _state["trace_failed"] = f"{at}: {why}"
        else:
            _state.pop("trace_failed", None)
    return step


def _short_step(st: dict[str, Any]) -> dict[str, Any]:
    return {k: st.get(k) for k in ("at", "rss_anon", "from", "py_blocks", "arrow", "reserved")} | {
        "busy": [b.get("thread") for b in st.get("busy") or []]}


def watch(stop: threading.Event, state_dir: Path, *, every_s: float = EVERY_S) -> None:
    """The worker's thread: `sample` every `every_s` until `stop`. A sample
    that fails is skipped, never the thread's end."""
    state_dir.mkdir(parents=True, exist_ok=True)
    _forget(state_dir)
    while not stop.wait(every_s):
        try:
            sample(state_dir)
        except Exception as e:   # noqa: BLE001 — a diagnostic never ends what it watches
            _state["failed"] = f"{type(e).__name__}: {e}"[:200]     # said in the next sample written


def _forget(state_dir: Path) -> None:
    """A new process starts a trace of its own: the files a predecessor left
    are kept by its hold, not read as this process's."""
    with _lock:
        _samples.clear()
        _steps.clear()
        _state.clear()
    for name in (TRACE_FILE, STEPS_FILE):
        try:
            (state_dir / name).unlink()
        except OSError:
            pass


def read(state_dir: Path) -> dict[str, Any] | None:
    """What the process last wrote — its samples and its steps — for a hold;
    None where it wrote nothing."""
    out: dict[str, Any] = {}
    for key, name in (("trace", TRACE_FILE), ("steps", STEPS_FILE)):
        try:
            out[key] = json.loads((state_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return out or None


def snapshot() -> dict[str, Any]:
    """The same, from this process's memory (a hold the worker writes itself)."""
    with _lock:
        return {"trace": {"pid": os.getpid(), "every_s": EVERY_S, "samples": list(_samples)},
                "steps": {"pid": os.getpid(), "step_bytes": STEP_BYTES, "steps": list(_steps)}}


def _mib(n: Any) -> str:
    return f"{n / 2 ** 20:,.0f} MiB" if isinstance(n, int) else "?"


def said(got: dict[str, Any] | None, *, last: int = 4) -> str:
    """A trace in words, for a hold: where the main process's memory went over
    its last samples, and at each of its last `last` steps what its busy
    threads were doing. "" where there is no trace."""
    if not got:
        return ""
    samples = ((got.get("trace") or {}).get("samples")) or []
    parts = []
    if samples:
        first, end = samples[0], samples[-1]
        top = max(samples, key=lambda s: s[1])
        parts.append(f"the main process {_mib(first[1])} at {first[0]} → {_mib(end[1])} at {end[0]}"
                     + (f" (highest {_mib(top[1])} at {top[0]})" if top is not end else ""))
    steps = ((got.get("steps") or {}).get("steps")) or []
    for i, st in enumerate(steps[-last:], start=max(0, len(steps) - last)):
        h = st.get("heap") or {}
        before = steps[i - 1].get("py_blocks") if i > 0 else None
        heap_words = ("" if not h else f"; heap not read ({h['skipped']})" if "skipped" in h else
                      f"; heap {_mib(h.get('in_use'))} in use, {_mib(h.get('free_held'))} free but held")
        if isinstance(st.get("py_blocks"), int):
            heap_words += (f"; Python objects {st['py_blocks'] / 1e6:,.1f} M blocks"
                           + (f" ({(st['py_blocks'] - before) / 1e6:+,.1f} M)" if isinstance(before, int) else ""))
        if isinstance(st.get("arrow"), int):
            heap_words += f"; Arrow {_mib(st['arrow'])}"
        if isinstance(st.get("reserved"), int):
            heap_words += f"; the parse budget reserved {_mib(st['reserved'])}"
        threads = "; ".join(f"{b.get('thread')} at {(b.get('app') or [b.get('at')])[-1]}"
                            for b in st.get("busy") or []) or "no thread busy"
        parts.append(f"{st.get('at')}: {_mib(st.get('from'))} → {_mib(st.get('rss_anon'))}{heap_words} — "
                     f"{threads}")
    trace = got.get("trace") or {}
    for key, what in (("steps_failed", "its steps could not be written"),
                      ("trace_failed", "its samples could not be written"), ("failed", "a sample failed")):
        if trace.get(key):
            parts.append(f"{what}: {trace[key]}")
    if trace.get("steps_failed") and trace.get("last_steps"):
        parts.append("its last steps, in short: " + "; ".join(
            f"{x.get('at')} {_mib(x.get('rss_anon'))}, {', '.join(x.get('busy') or []) or 'no thread busy'}"
            for x in trace["last_steps"]))
    return ". ".join(parts)
