"""A DEFERRAL IS NOT A FAILURE (CLAUDE.md; scheduling.md §3): the classifiers
that tell an encoder that is down, busy, timed out, misconfigured or out of
memory, a locked manifest, a contended vector store, a missing platform file
and a run not yet validated from an error of the DOCUMENT — and the pause of
embedding on an endpoint, with what it says and when it is asked again. A
step that ends in one of these writes no error to a document."""
from __future__ import annotations

import errno
import re
import json
import sqlite3
import threading
import time
import httpx
from app.engines import embeddings, encoder_timeouts
from app.store import db
from app.node import origin_missing
from app.verify import backend_gate
from app.node import worker_shared


# A threading.Event rather than a bool, because it now has to be *observed* by
# acquisition worker threads parked inside the bandwidth bucket. Before P0.7
# a SIGTERM during a fetch was noticed only after the whole acquisition
# returned, which on a large corpus could be many minutes.
DEFERRED = "__deferred__"   # a work() result that must not be recorded
#: a work() result: the document waits for a file the platform must carry
#: (`PlatformMissing`); not recorded either, and not the encoder's state
WAITS_PLATFORM = "__waits_platform__"


def vector_store_contended(exc: BaseException) -> bool:
    """Is this failure the vector store's optimistic concurrency (another
    writer or a maintenance pass committing first) rather than the
    document's fault? Then it is a DEFERRAL: nothing is written to the
    document and it is retried, exactly as for a busy manifest."""
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(s in text for s in (
        "commit conflict", "commitconflict", "concurrent update",
        "retryable commit", "conflicting transaction", "version conflict"))


# Errors that mean "the endpoint is not there", never "this document is
# bad". Deliberately narrow: only connection ESTABLISHMENT failures. A read
# timeout is excluded because an oversized document can genuinely cause one,
# and mislabelling that as a deferral would retry it forever.
_ENDPOINT_DOWN_ERRNOS = frozenset(
    {errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH})

#: HTTP answers that mean "not now", never "not this document": a server
#: still loading its weights (llama.cpp answers 503 "Loading model" until
#: they are in — 41 pubmed documents were blocked by it across two app
#: restarts on 2026-09-15), one overloaded (429), or a proxy that lost it
#: (502/504). A 500 is NOT here: it can be the document's own failure.
_ENDPOINT_BUSY_STATUS = frozenset({429, 502, 503, 504})


def _http_status(exc: BaseException | None) -> int | None:
    """The HTTP status behind an exception, however deep: the embed client
    wraps the server's answer in a RuntimeError (`raise … from e`)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code
        exc = exc.__cause__ or exc.__context__
    return None


def manifest_contended(exc: BaseException) -> bool:
    """Is this failure another writer holding the manifest, not the document?

    Same principle as endpoint_unavailable below, and the acquire path has
    always drawn it (see its docstring: "a manifest busy past its timeout is
    logged as a deferral"). The document stages never did, so a lock timeout
    recorded a permanent error and dropped a perfectly good document out of
    the pipeline until a human pressed "clear errors & retry".

    It went unnoticed while every stage held the write lock for microseconds.
    It stopped being unnoticeable when fts began committing a whole batch and
    gutenberg was on embed_mode=all: an embed runs inside _execute_step's
    transaction and can take minutes, busy_timeout is 60s, so the fts batch
    behind it lost the lock and errored documents that had nothing wrong with
    them (observed live: six in the first minutes, still accruing).
    """
    from app.bundles.writer_lock import VectorWriteBusy
    # The vector write lock IS the manifest's lock (`BEGIN IMMEDIATE`),
    # timed out. Its class was recognised nowhere, so on 2026-09-15 it was
    # written as an error onto four pubmed documents at a deploy's restart.
    return isinstance(exc, VectorWriteBusy) or (
        isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower())


def endpoint_unavailable(exc: BaseException) -> bool:
    """Is this failure the encoder's absence rather than the document's fault?

    It matters because of what recording an error DOES: the backfill query
    requires `error IS NULL`, so an errored document drops out of embedding
    even with retries left, and only comes back when a human presses "clear
    errors & retry". Observed live — three documents accumulated across one
    morning of restarts, each one a connection refused against an encoder
    that was simply being restarted, and none of them would ever have
    retried on their own.

    The acquire path already draws this distinction: a manifest busy past
    its timeout is logged as a deferral and retried next round rather than
    counted as a failure, because nothing was wrong with the work.
    """
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    # a connection dropped mid-answer, or an answer that is not HTTP: the
    # endpoint's state (amended 2026-10-09). A bare READ TIMEOUT stays out —
    # an oversized document can genuinely cause one; the embed client's own
    # (`EndpointTimedOut`, a ConnectionError below) is a deferral, and only
    # `encoder_timeouts`' evidence ever puts one on a document.
    if isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError, httpx.PoolTimeout)):
        return True
    # the embed client's own verdict on an HTTP answer (embeddings.py):
    # EndpointBusy and EndpointMisconfigured are ConnectionErrors, below
    if isinstance(exc, ConnectionError):      # ConnectionRefusedError et al
        return True
    if _http_status(exc) in _ENDPOINT_BUSY_STATUS:
        return True
    return isinstance(exc, OSError) and exc.errno in _ENDPOINT_DOWN_ERRNOS


def endpoint_misconfigured(exc: BaseException | None) -> embeddings.EndpointMisconfigured | None:
    """The embed client's "this endpoint is the wrong one, or refuses us"
    (404, 405, 401, 403, …) however deep it is wrapped; None otherwise. A
    deferral like any other — and one that waiting does not heal, so the
    collection's embedding PAUSES with it as the reason (`_pause_embedding`)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, embeddings.EndpointMisconfigured):
            return exc
        exc = exc.__cause__ or exc.__context__
    return None


#: How often a collection paused for a wrong endpoint asks it again: one
#: attempt with real work, then paused again if it still refuses. Bounded,
#: never a hot loop; a change to the collection's [encoder] retries at once.
ENDPOINT_RETRY_S = 300.0
#: collection place (its manifest's path, never its name) ->
#: (the recipe the pause is about, the reason, the next attempt at)
_endpoint_paused: dict[str, tuple[object, str, float]] = {}
_endpoint_paused_lock = threading.Lock()
#: who wrote the embed_gate state: only a pause of ours is lifted by us
_ENDPOINT_BY = "endpoint"


def _set_gate_state(con, allowed: bool, reason: str, *, only_ours: bool = False) -> None:
    """The surface the backend gate and the run check write their pauses to
    (`backend_gate.GATE_STATE_KEY`): the Library card and `hold collection
    show` read it. Never breaks the caller."""
    try:
        if only_ours:
            current = backend_gate.gate_state(con) or {}
            if current.get("by") != _ENDPOINT_BY:
                return
        db.set_control(con, backend_gate.GATE_STATE_KEY, json.dumps(
            {"allowed": allowed, "reason": reason[:400], "ts": int(time.time()),
             "by": _ENDPOINT_BY}))
    except Exception:   # noqa: BLE001 — a status write must never break the stage
        pass


def _pause_embedding(con, collection, exc: BaseException) -> None:
    """The endpoint refused as a wrong one would: embedding for this
    collection pauses, with the reason in its log and on the gate's surface,
    until its [encoder] changes or the endpoint answers again. No document
    is touched. Logged on a change of reason only, so a retry every
    ENDPOINT_RETRY_S that meets the same refusal says nothing new."""
    reason = str(endpoint_misconfigured(exc) or exc)[:400]
    place = str(collection.manifest_path)
    with _endpoint_paused_lock:
        before = _endpoint_paused.get(place)
        _endpoint_paused[place] = (worker_shared._recipe_or_none(collection), reason,
                                   time.time() + ENDPOINT_RETRY_S)
    if before is None or before[1] != reason:
        db.log_event(con, "error", "embed",
                     (f"[{collection.name}] embedding PAUSED: {reason} — asked again "
                      f"every {int(ENDPOINT_RETRY_S)} s, and at once when the "
                      f"collection's [encoder] changes")[:900])
        _set_gate_state(con, False, reason)


def _endpoint_answered(con, collection) -> None:
    """An embed succeeded: a pause for a wrong endpoint, if any, is over, and
    so is the encoder's silence (`encoder_silence`)."""
    from app.engines import encoder_silence
    if encoder_silence.any_silent():         # the common case: no recipe read
        encoder_silence.answered(encoder_timeouts.endpoint_of(worker_shared._recipe_or_none(collection)))
    place = str(collection.manifest_path)
    if place not in _endpoint_paused:          # the common case: one lookup
        return
    with _endpoint_paused_lock:
        if _endpoint_paused.pop(place, None) is None:
            return
    db.log_event(con, "info", "embed",
                 f"[{collection.name}] embedding enabled: the endpoint answers again")
    _set_gate_state(con, True, "the endpoint answers again", only_ours=True)


def _endpoint_silent(con, collection, endpoint, exc: BaseException) -> None:
    """The encoder left a request unanswered (it is away, refused or timed
    out). Kept as its silence (`encoder_silence`), said once in the log when
    it passes the alarm; never a document's error. A request that stood aside
    for a person's question is the encoder answering someone: not silence."""
    from app.engines import encoder_silence, run_check
    if run_check.for_a_person(exc):
        return
    silent = encoder_silence.unanswered(endpoint)
    if silent is not None:
        db.log_event(con, "warn", "embed",
                     (f"[{collection.name}] the encoder {endpoint[1] or '?'} has answered nothing for "
                      f"{int(silent // 60)} min while documents wait ({type(exc).__name__}: {exc}); "
                      f"no document is blamed, embedding resumes at its first answer")[:900])


def _endpoint_pause_holds(con, collection) -> bool:
    """Is this collection's embedding paused for a wrong endpoint? A change
    to its [encoder] lifts the pause at once (and has the gate look at the
    new endpoint afresh); otherwise one attempt is let through every
    ENDPOINT_RETRY_S, and a refusal pauses it again."""
    place = str(collection.manifest_path)
    entry = _endpoint_paused.get(place)
    if entry is None:
        return False
    recipe, _, retry_at = entry
    now_recipe = worker_shared._recipe_or_none(collection)
    if now_recipe != recipe:
        with _endpoint_paused_lock:
            _endpoint_paused.pop(place, None)
        from app.engines import run_check
        run_check.forget(collection)
        backend_gate._cache.pop(collection.name, None)
        db.log_event(con, "info", "embed",
                     f"[{collection.name}] embedding enabled: the collection's [encoder] "
                     f"changed; the endpoint is asked again")
        _set_gate_state(con, True, "the collection's [encoder] changed", only_ours=True)
        return False
    now = time.time()
    if now < retry_at:
        return True
    with _endpoint_paused_lock:
        _endpoint_paused[place] = (recipe, entry[1], now + ENDPOINT_RETRY_S)
    return False        # one attempt; `_pause_embedding` again if it refuses


def endpoint_timed_out(exc: BaseException | None) -> embeddings.EndpointTimedOut | None:
    """The embed client's "the encoder took the request and did not answer
    in time" however deep it is wrapped; None otherwise. A deferral (it is
    an EndpointBusy) — and the one failure that COULD be a document's own,
    so it is put on a document only by `encoder_timeouts`' evidence: the
    same document timing out again and again while the endpoint answers
    others. A bare httpx.ReadTimeout from elsewhere is not this."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, embeddings.EndpointTimedOut):
            return exc
        exc = exc.__cause__ or exc.__context__
    return None


def endpoint_died(exc: BaseException | None) -> embeddings.EndpointDied | None:
    """The embed client's "the backend died under this request" however deep
    it is wrapped; None otherwise. A deferral (an EndpointBusy) whose documents
    are marked and asked alone next (`encoder_timeouts.died`, R5)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, embeddings.EndpointDied):
            return exc
        exc = exc.__cause__ or exc.__context__
    return None


def _died_blame(exc: BaseException, n: int) -> str:
    """The error put on a document that killed its backend alone."""
    return (f"EndpointDied: the encoder's backend died {n} times under this document's request "
            f"sent alone, with the encoder answering other documents in between: the document's "
            f"own: {exc}")[:400]


def _timeout_blame(exc: BaseException, n: int) -> str:
    """The error put on a document that kept timing out alone."""
    return (f"EndpointTimedOut: timed out {n} times while the endpoint answered "
            f"other documents in between — this document's own: {exc}")[:400]


def _hold_busy(con, collection, endpoint, exc: BaseException) -> None:
    """The encoder timed out and answered no document: hold it as busy —
    nothing sent to it for `encoder_timeouts.hold`'s bound, doubling while it
    stays silent, released by its first answer. No document is touched."""
    seconds = encoder_timeouts.hold(endpoint)
    db.log_event(con, "warn", "embed",
                 (f"[{collection.name}] the encoder timed out and answered no "
                  f"document ({exc}); held as busy for {int(seconds)} s — no "
                  f"document is blamed for a hung endpoint")[:900])


#: (collection, stage) -> when its platform-missing deferral was last said
_platform_said: dict[tuple[str, str], float] = {}
PLATFORM_SAY_EVERY_S = 600.0


def platform_missing(exc: BaseException) -> bool:
    """Is a file or package the platform must carry missing (app/format/chunking.py
    `PlatformMissing`), anywhere in the exception's chain? By class, and by
    name for one that crossed the parse pool's pickling."""
    from app.format.chunking import PlatformMissing
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, PlatformMissing) or any(c.__name__ in ("PlatformMissing", "TokenizerMissing")
                                                 for c in type(e).__mro__):
            return True
        e = e.__cause__ or e.__context__
    return False


def _say_origin_missing(con, collection, stage: str, path: str) -> None:
    """Once per missing file per collection (app/node/origin_missing.py): the
    documents that read it are set aside with an error naming it, and the
    maintainer clears them by itself once the file is back."""
    if origin_missing.note(collection, path):
        db.log_event(con, "warn", stage,
                     f"origin missing: {path} — the documents that read it are set aside (an error "
                     f"naming this file) and cleared by themselves once it is back, checked every "
                     f"{origin_missing.HEAL_EVERY_S / 60:.0f} min; a rename or a mount that is gone?")


def _say_platform_missing(con, collection, stage: str, exc: BaseException) -> None:
    """Once per PLATFORM_SAY_EVERY_S per collection and stage: every document
    of the stage defers for the same reason, and one line says it."""
    key = (str(getattr(collection, "manifest_path", "") or getattr(collection, "name", "")), stage)
    now = time.monotonic()
    if now - _platform_said.get(key, -PLATFORM_SAY_EVERY_S) < PLATFORM_SAY_EVERY_S:
        return
    _platform_said[key] = now
    db.log_event(con, "warn", stage,
                 f"{stage} deferred — the platform is missing what it needs ({exc}); no document "
                 f"is marked: the deploy that brings it resumes them all")


#: the process's or the host's own resources — never a document's (CLAUDE.md:
#: "Deferral is not failure"): open files, the process's (EMFILE, 24) or the
#: system's (ENFILE, 23), and space (ENOSPC, 28; EDQUOT, 122). Lance says them
#: in its own words ("Too many open files (os error 24)"). Memory is NOT here:
#: a document too large to embed fails the same way every time, and deferred
#: it would hold its collection's round for ever.
_EXHAUSTED_ERRNOS = frozenset({errno.EMFILE, errno.ENFILE, errno.ENOSPC, errno.EDQUOT})
_EXHAUSTED_TEXT = re.compile(r"os error (?:24|23|28|122)\b|too many open files|"
                             r"no space left on device|disk quota exceeded", re.IGNORECASE)
_exhausted_said = [0.0]


def resources_exhausted(exc: BaseException) -> bool:
    """Did this fail because the process ran out of open files, or the disk
    of space (München, 2026-11-11: normattiva:5853072486171192420 was written
    "embed: RuntimeError: lance error: … Too many open files (os error 24)"
    and left every selection)? The cause and context chain is read too."""
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, OSError) and e.errno in _EXHAUSTED_ERRNOS:
            return True
        if _EXHAUSTED_TEXT.search(str(e)):
            return True
        e = e.__cause__ or e.__context__
    return False


def say_exhausted(con, stage: str, exc: BaseException) -> None:
    """The deferral said with what holds the files, at most once a minute
    (app/format/fdlimit.py `census`): the next exhaustion names its holder."""
    now = time.time()
    if now - _exhausted_said[0] < 60.0:
        return
    _exhausted_said[0] = now
    from app.format import fdlimit
    db.log_event(con, "warn", stage,
                 f"{stage} deferred — the process ran out of a resource ({type(exc).__name__}: "
                 f"{str(exc)[:200]}); {fdlimit.said(fdlimit.census())}. The documents are "
                 f"untouched and retried")


def transient_failure(exc: BaseException) -> bool:
    """The moment's fault, not the document's: the encoder away or busy,
    the manifest or the vector store held by another writer. ONE test for
    both embed paths — the parallel one (every encoder at concurrency > 1,
    pubmed's among them) asked only `endpoint_unavailable`, so a 503 or a
    vector-lock timeout there was written onto the document as an error,
    which takes it out of every selection until a human clears it.

    AND THE ENCODER'S RUN (03 §3.3). An answer that named a run this peer
    has not validated — or named none — wrote nothing, and that is the
    endpoint's state, never the document's: the document is untouched and
    stays selectable, while `backend_gate.embed_allowed` gates the new run
    at once or pauses the collection's embedding and says why."""
    from app.engines import parallel
    return (endpoint_unavailable(exc) or manifest_contended(exc)
            or vector_store_contended(exc) or run_not_validated(exc) or platform_missing(exc)
            or resources_exhausted(exc)
            # a document too large to parse beside what runs now (2026-11-19):
            # the pool's large lane defers it; nothing is wrong with it
            or isinstance(exc, parallel.MemoryWait)
            # its batch stopped at a part boundary (the worker stopping, its
            # mode holding parsing, a look-ahead let go of; 2026-11-21, P7)
            or isinstance(exc, parallel.Stopped)
            # the vector table lacks the validity columns the collection
            # declares: the TABLE's state, repaired once by `hold vectors
            # validity-columns`; every document defers until then (2026-10-13)
            or isinstance(exc, embeddings.ValidityColumnsMissing))


def run_not_validated(exc: BaseException) -> bool:
    from app.hold import embedder as hold_embedder, runs as hold_runs
    return isinstance(exc, (hold_runs.RunUnvalidated, hold_runs.RunRefused,
                            hold_embedder.GateDeferred))
