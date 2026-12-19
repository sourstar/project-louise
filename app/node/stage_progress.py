"""A STAGE THAT MAKES NO PROGRESS SAYS SO BY ITSELF (the lessons of
EUR-Lex5.next, row G3: "Stop rules (hangs, 'done not rising', …) lived in an
operator's monitor. They become the worker's own health checks, reported").

The monitor München ran beside EUR-Lex5.next knew two things the worker did
not say: a stage whose step had not come back ("hang"), and a stage that
kept being tried and committed nothing ("done not rising"). The pool's own
watcher (app/engines/pool_progress.py) says the first where the step waits on the
parse pool. This says both wherever the step is — a tantivy commit, a lock,
an encoder call, a deferral repeated round after round:

  1. ONE STEP HAS NOT ENDED for STALL_S: the collection, the stage, the
     document it started on, how long;
  2. STEPS ARE TRIED AND NONE COMMITS for STALL_S: how many were deferred
     since the last one that committed, and the document of the last;
  and, once a stall was said, ONE LINE when the stage commits again, with how
  long it stood.

"Did work" is not "made progress" (CLAUDE.md): a step that returns without
committing — a deferral — is a try, never progress.

HOW. The thread that works a stage notes each step (`step`: two dictionary
writes under a lock at its start and end — it changes nothing of what runs
when); a watcher thread of the worker's reads the notes every CHECK_EVERY_S
and says (telemetry is published by someone other than the thread doing the
work). STALL_S is the Library's own bound for the same judgement ("no
progress in the last 30 minutes", app/hold/status.py) — one number for the page
and the log.

IT REPORTS; IT PAUSES NOTHING. The monitor paused the collection where a
rule fired; the worker does not (operator, 2026-11-25, asked which: "keep
report only").

A LONG STEP COMMITS AS IT GOES (2026-12-18). The embed stream
(`worker_embed._embed_parallel`) is one call that selects, embeds and commits for
as long as it may go on, and it is where every document of the node as
configured is embedded: noted as a step from the moment it has candidates
(`begin` — a call that selects nothing is not a try), each batch it commits
noted while it runs (`committed`), so that the bound is counted from its last
commit and never from its start. Until then the watcher saw rdf and fts only,
and an embed stage that stood for hours was said by nobody (wikidata,
2026-12-08, 3.4 h). A slice of a long document is not a commit of the stage:
the document is not marked until its last.

WHAT IT DOES NOT SEE: a stage with work pending whose steps are never
started — held behind a wait. Each wait says its own line at every report
(#885: the slice scope, the preload, a memory yield); a wait with no line is
a defect of that wait.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

#: a stage with no commit for this long is said (the Library's "no progress
#: in the last 30 minutes", app/hold/status.py `stall_s`)
STALL_S = 1800.0
#: and again this often while it stays
SAY_EVERY_S = 1800.0
CHECK_EVERY_S = 60.0

_lock = threading.Lock()
#: (collection, stage) -> what its thread last noted
_flows: dict[tuple[str, str], dict] = {}


def reset() -> None:
    with _lock:
        _flows.clear()


def _flow(collection: str, stage: str) -> dict:
    flow = _flows.get((collection, stage))
    if flow is None:
        flow = _flows[(collection, stage)] = {
            "in_step": None,        # (uid, since, commits inside it) while a step runs
            "idle_since": None,     # when its tries began to commit nothing
            "last_try": None,       # when a step last started or ended
            "tries": 0,             # steps ended without a commit since the last that committed
            "last_uid": None,       # the document of the last such step
            "said": None,           # when the stall was last said; None: not said
            "said_since": None,     # the start of the stall that was said
            "moved": False,         # a commit since the watcher last looked
        }
    return flow


class step:
    """One step of a stage, noted: `with stage_progress.step(name, stage,
    uid) as s: s.did = <the step committed>`. A step left by an exception
    is a try that committed nothing.

    `begun=False`: a step that selects its own work (the embed stream) and
    is a step only once it has some — `begin(name, stage, uid)` starts it
    from inside; a call that never begins is not noted at all, neither a try
    nor progress."""

    def __init__(self, collection: str, stage: str, uid: str | None, *, now: float | None = None,
                 begun: bool = True) -> None:
        self.key, self.uid, self.did = (collection, stage), uid, False
        self._now, self._begun = now, begun

    def __enter__(self) -> "step":
        if self._begun:
            begin(*self.key, self.uid, now=self._now)
        return self

    def __exit__(self, *exc) -> None:
        self.end()

    def end(self, *, now: float | None = None) -> None:
        at = time.monotonic() if now is None else now
        with _lock:
            flow = _flows.get(self.key)
            if flow is None or flow["in_step"] is None:
                return                  # it never began: it selected nothing
            uid, _since, commits = flow["in_step"]
            flow["in_step"] = None
            flow["last_try"] = at
            if self.did:
                flow["tries"], flow["last_uid"] = 0, None
                flow["idle_since"] = None
                # `said` is left for the watcher: it says the stage moves
                # again — at a commit, which a step that noted its own made
                # when it made them, not by ending
                if not commits:
                    flow["moved"] = True
            else:
                flow["tries"] += 1
                flow["last_uid"] = uid


def begin(collection: str, stage: str, uid: str | None, *, now: float | None = None) -> None:
    """A step of the stage starts, on `uid` — `step.__enter__`, or from
    inside a `step(begun=False)` once it has selected work."""
    at = time.monotonic() if now is None else now
    with _lock:
        flow = _flow(collection, stage)
        # NOT TRIED FOR A WHOLE BOUND (paused, held by a mode, nothing
        # selected): what stood before is not a stall of the stage, and
        # the clock starts again with this step
        if flow["last_try"] is not None and at - flow["last_try"] > STALL_S:
            flow["idle_since"], flow["tries"], flow["last_uid"] = None, 0, None
        flow["in_step"] = (uid, at, 0)
        flow["last_try"] = at
        if flow["idle_since"] is None:
            flow["idle_since"] = at          # the first step since the last commit starts the clock


def committed(collection: str, stage: str, *, now: float | None = None) -> None:
    """The step in flight committed something and goes on (a stream's
    batch): the bound is counted from here, as from the start of a new
    step. Outside a step it notes nothing."""
    at = time.monotonic() if now is None else now
    with _lock:
        flow = _flows.get((collection, stage))
        if flow is None or flow["in_step"] is None:
            return
        uid, _since, commits = flow["in_step"]
        flow["in_step"] = (uid, at, commits + 1)
        flow["idle_since"], flow["last_try"] = at, at
        flow["tries"], flow["last_uid"], flow["moved"] = 0, None, True


def _for(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def look(say: Callable[[str], None], *, now: float | None = None) -> list[str]:
    """One look at every stage's notes; says what is owed and returns it."""
    at = time.monotonic() if now is None else now
    out: list[str] = []
    with _lock:
        for (collection, stage), flow in sorted(_flows.items()):
            since = flow["idle_since"]
            moved, flow["moved"] = flow["moved"], False
            if moved and flow["said"] is not None:
                out.append(f"{collection}: {stage} commits again — it had made no progress for "
                           f"{_for(flow['said'] - flow['said_since'])} or more when last said")
                flow["said"] = flow["said_since"] = None
            if since is None:
                continue
            stood = at - since
            if stood < STALL_S or (flow["said"] is not None and at - flow["said"] < SAY_EVERY_S):
                continue
            running = flow["in_step"]
            if running is None and at - (flow["last_try"] or since) > STALL_S:
                continue        # nobody tries it any more (paused, held): not a stall of the stage
            if running is not None and flow["tries"] == 0 and running[2]:
                line = (f"{collection}: {stage} has committed NOTHING for {_for(at - running[1])} in a step "
                        f"that is still running — it committed {running[2]} time(s) before that")
            elif running is not None and flow["tries"] == 0:
                line = (f"{collection}: {stage} has been in ONE step for {_for(at - running[1])} — it started "
                        f"on {running[0] or 'a document it did not name'} and has not come back; nothing of "
                        f"the stage has been committed since")
            else:
                line = (f"{collection}: {stage} has made NO PROGRESS for {_for(stood)}: {flow['tries']} "
                        f"step(s) ended without a commit (deferred or failed), the last on "
                        f"{flow['last_uid'] or 'a document it did not name'}"
                        + (f"; one is running now, on {running[0]}, for {_for(at - running[1])}"
                           if running is not None else ""))
            flow["said"], flow["said_since"] = at, since
            out.append(line + " (reported, nothing is paused; the reason is in the stage's own lines above)")
    for line in out:
        say(line)
    return out


def watch(stop, say: Callable[[str], None], *, every_s: float = CHECK_EVERY_S) -> None:
    """The worker's watcher thread: a look every `every_s`, until `stop`.
    Never raises — a reading that fails is the next look's."""
    while not stop.wait(every_s):
        try:
            look(say)
        except Exception:   # noqa: BLE001 — telemetry never ends its thread
            pass
