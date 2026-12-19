"""EVERY THREAD, BY NAME, WITH NO CAP, ON SIGUSR2 (2026-12-04).

SIGUSR1 stays CPython's `faulthandler` (app/node/worker.py `_register_stack_dump`):
async-signal-safe, so it prints even while a thread holds the GIL in C. But it
prints at most 100 threads, newest first, and no names. The node's worker ran
408 threads that evening: a dump showed none in the Met's fetch, and the fetch
was read as stopped while its 30 workers sat past the cut.

This dump is the other instrument: Python's own `sys._current_frames()` with
`threading.enumerate()`'s names, every thread, then a count of the threads by
their innermost frame in the app (where they wait, at a glance). It runs as a
Python signal handler, on the main thread at its next bytecode: a main thread
stuck in C delays it, and then SIGUSR1 is the one to send.

THE STANDARD NOT ADOPTED: py-spy (`py-spy dump --pid`) does this from outside
the process, with native frames, and needs no handler, but it is not in the
image and needs ptrace in the container. Adopting it is a package in the image
and `cap_add: SYS_PTRACE` on the worker; it pays once a hang in C needs reading.
"""
from __future__ import annotations

import signal
import sys
import threading
import traceback
from collections import Counter
from typing import TextIO

APP_MARK = "/app/"


def _innermost_app_frame(stack: traceback.StackSummary) -> str:
    """The innermost frame in the app's code ("app/x.py:12 fn"), or the
    innermost frame at all where none is the app's."""
    for fs in reversed(stack):
        path = fs.filename.replace("\\", "/")
        if APP_MARK in path or path.startswith("app/"):
            return f"app/{path.rsplit(APP_MARK, 1)[-1]}:{fs.lineno} {fs.name}"
    if stack:
        fs = stack[-1]
        return f"{fs.filename}:{fs.lineno} {fs.name}"
    return "?"


def dump(out: TextIO | None = None) -> int:
    """Prints every thread's stack with its name, then the count by
    innermost app frame; returns how many threads it printed."""
    out = out if out is not None else sys.stderr
    names = {t.ident: t.name for t in threading.enumerate()}
    frames = sys._current_frames()
    where: Counter = Counter()
    lines = [f"=== stack dump: {len(frames)} thread(s) ==="]
    for ident, frame in sorted(frames.items(), key=lambda kv: names.get(kv[0], "")):
        stack = traceback.extract_stack(frame)
        lines.append(f"--- thread {names.get(ident, '?')!r} ({ident})")
        lines.extend(line.rstrip("\n") for line in traceback.format_list(stack))
        where[_innermost_app_frame(stack)] += 1
    lines.append("=== threads by innermost app frame ===")
    lines.extend(f"{n:5d}  {at}" for at, n in where.most_common())
    lines.append("=== end of stack dump ===")
    out.write("\n".join(lines) + "\n")
    out.flush()
    return len(frames)


def register(signum: int | None = None) -> bool:
    """SIGUSR2 (or `signum`) prints `dump` and the process goes on. False
    where it cannot be installed (no such signal, not the main thread):
    never a reason not to start."""
    sig = signum if signum is not None else getattr(signal, "SIGUSR2", None)
    if sig is None:
        return False
    try:
        signal.signal(sig, lambda _s, _f: dump())
        return True
    except (ValueError, OSError, AttributeError, RuntimeError):
        return False
