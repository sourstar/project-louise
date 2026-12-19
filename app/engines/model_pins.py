"""A model is pinned in LocalAI while Louise processes with it, then restored
(operator, 2026-10-23: "model eviction during processing shall be
forbidden … reading the pinning status, in case pinning a model before
processing, then restoring the previous pinning status after processing.
It safeguards processing and it safeguards other models needing the GPU").

LocalAI's reclaimer never evicts a model inside a call, but it evicts one
BETWEEN the calls of a batch: in 72 h it evicted vega-qwen3-embedding-4b 129
times, and the worker's backend gate then paused embedding on the reload's
timeout (München, 2026-10-23; the defects behind it are
docs/notes/localai-bugs.md B3, B4, B7, B11). A pinned model is never evicted.
So:

- `hold(url, model, holder)` before processing: the first holder of a model
  READS its pinned state (`GET /api/models/config-json/<model>`); if it is
  unpinned, it PINS it (`PUT /models/toggle-pinned/<model>/pin`, which reaches
  the watchdog at once) and records `prior=false`. Later holders only join.
  Called again by the same holder, it renews.
- `release(holder)` after: when a model's last holder leaves, the state read
  before is restored — unpinned only if it was unpinned before; a model
  that was already pinned is never touched.
- The record is `<LOUISE_ROOT>/state/model-pins.json` under a lock, shared by
  every process of the node (the worker, a command beside it), so a holder
  never unpins a pin it did not make and two processes share one model.
- A holder renews while it works; one silent for HOLDER_TTL_S is dead (a
  killed command), and `reconcile` restores what it held. The worker's own
  holders from a previous boot are dropped at once (`reconcile(boot=True)`),
  and what that found and fixed is reported.

A FAILED CALL IS A DEFECT SIGNAL, NOT A DEFERRAL (operator, 2026-10-23:
"Failed pin calls: monitor such event, it shouldn't happen unless there is
some bug"). Every failed read, pin, unpin or restore is an error event
naming the model, the call, the status or exception and the holder; it is
counted in the record (`failures`), which the System page, `hold collection
show` and the worker's telemetry read. Processing still goes ahead unpinned
— every call has a timeout, never a hang (CLAUDE.md: no unbounded wait on an
optional subsystem). A failed restore leaves a model pinned that should not
be: it stays in the record without holders, is retried at every
`reconcile`, and is shown until it succeeds.

Queries are not pinned: a slowdown is acceptable for them. And WHILE A
PERSON'S QUESTION HOLDS THE CARD the worker's corpus pins are released and
not taken (operator, 2026-11-09, choice B; `release_for_question`, `hold`):
the corpus stands aside for the whole question (app/rage/dispatch.py
`question`), so its encoders, unused since the question began, are the
reclaimer's first choice past its line instead of the question's own chat
and query encoder; the corpus's next batch after the question pins again,
and pays the reload if its encoder went.

THE STANDARD ALTERNATIVE (CLAUDE.md, "Do not reinvent the wheel"): the
holders' record is ours because LocalAI has no leases — its pin is one bit
per model. The standard shape is a LEASE held by the runner itself (a
reference-counted hold with a TTL, renewed by its holder, as etcd or
Kubernetes leases do), so every client of the runner shares one count and
a dead holder expires there. It would be an upstream LocalAI change
(docs/notes/localai-bugs.md is where its requests go); it pays once a
second program besides Louise pins models on the same runner.
"""
from __future__ import annotations

import atexit
import fcntl
import json
import os
import queue
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterable, Iterator

#: one LocalAI call, read or write
CALL_TIMEOUT_S = 5.0
#: a holder silent this long is dead; longer than any batch, shorter than an hour
HOLDER_TTL_S = 900.0
#: how often a `holding` block stamps its holder while it runs: well inside
#: HOLDER_TTL_S
HEARTBEAT_S = 60.0
#: a holder renewed more recently than this is not written again: an embed
#: call renews, and a slice is seconds
RENEW_S = 30.0
#: after a failed read or pin, this process asks again no sooner: one error
#: a minute, not one per embed call
RETRY_S = 60.0
def _applies(server: str, model: str) -> bool:
    """ANY MODEL LocalAI serves is pinned while it processes — an encoder, a
    reranker, the chat or translation model (München, 2026-10-23: the pin
    API is LocalAI's for every model it serves; the rule is by USE, not by
    kind). A server that answers as something else (llama-server, an
    OpenAI-style service) has no such API: not pinned, and not reported,
    since nothing failed. One that cannot be asked now is tried, and a
    failure is reported."""
    from app.engines import model_load
    return model_load.speaks_localai(server) is not False


_retry_after: dict[str, float] = {}
#: THIS PROCESS'S OWN FRESH STAMPS, (record path, key, holder) → the stamp
#: it last wrote (München, 2026-11-16, measured: wikidata's embed threads
#: spent 21 % of their samples waiting on the record's file lock, two
#: locked reads of the whole JSON per DOCUMENT — `hold` and `_touch` — when
#: RENEW_S already meant nothing was written; documents reached the encoder
#: too slowly to fill its requests, 4.4 texts of 16, the card ~57 % busy).
#: A stamp younger than RENEW_S is known without the lock: nothing another
#: process does drops a holder that recent (`reconcile` drops the silent of
#: HOLDER_TTL_S, the worker's own idle of PIN_IDLE_S), and every drop in
#: this process clears it (`_drop`). The standard form is a lease with a
#: client-side cache (Chubby's, Gray & Cheriton 1989); the lease here is
#: RENEW_S, well inside the holder's TTL.
_fresh: dict[tuple[str, str, str], float] = {}
_fresh_lock = threading.Lock()


def _fresh_hit(fk: tuple[str, str, str], now: float) -> bool:
    with _fresh_lock:
        t = _fresh.get(fk)
    return t is not None and 0.0 <= now - t < RENEW_S


def _fresh_set(fk: tuple[str, str, str], t: float | None) -> None:
    with _fresh_lock:
        if t is None:
            _fresh.pop(fk, None)
        else:
            _fresh[fk] = t


#: the worker's holders are named so, and a new worker drops a previous one's
WORKER = "worker "
#: failures kept in the record for the pages; the count is kept whole
RECENT_FAILURES = 20
#: a restore that keeps failing is reported at its 1st attempt and every Nth
RESTORE_REPORT_EVERY = 15


def _publish(level: str, text: str) -> None:
    """The node's event log, as model_load's cold starts: stdout, and the
    `events` table of state/node.sqlite (`db.control`) under stage `models`
    (db.NODE_STAGES), as every node line is since 2026-11-28 (operator,
    choice A).

    Until 2026-12-18 this one writer still wrote through the FIRST
    collection's manifest — the pins, and through `node_event` the card's
    lines (app/engines/model_evict.py) and the resident set's (app/engines/resident.py): a
    line about the node took that collection's write lock, and a question's
    trace (app/ask/query_trace.py), which read the `models` lines from that
    manifest, held these and none of model_load's own (a cold start and how
    long it took, a parked model's return), written to the node's file. One
    home, written here and read through `db.node_lines`."""
    from contextlib import closing
    from ..store import db
    with closing(db.control()) as con:
        db.log_event(con, level, "models", text)


_queue: "queue.Queue[tuple[str, str]]" = queue.Queue()
_writer: threading.Thread | None = None
_writer_lock = threading.Lock()


def _drain() -> None:
    """Writes until the queue is empty, then ends: a worker's stop leaves no
    thread of this module behind."""
    global _writer
    while True:
        try:
            level, text = _queue.get(timeout=0.5)
        except queue.Empty:
            with _writer_lock:
                if _queue.empty():
                    _writer = None
                    return
            continue
        try:
            _publish(level, text)
        except Exception:   # noqa: BLE001 — a log line never takes a thread down
            print(f"{time.strftime('%H:%M:%S')} [node {level}:models] {text}", flush=True)


def _queued(level: str, text: str) -> None:
    """Off the caller's thread: an embed batch never waits on a manifest's
    busy timeout to say what happened to its pin."""
    global _writer
    with _writer_lock:
        _queue.put((level, text))
        if _writer is None:
            _writer = threading.Thread(target=_drain, name="model-pins-log", daemon=True)
            _writer.start()


_say: Callable[[str, str], None] = _queued


def node_event(level: str, text: str) -> None:
    """A line of the node's event log under `models`, written off the
    caller's thread by the queue above — for another model caller that has
    something to say (app/ask/transcribe.py: a VAD that failed)."""
    _queued(level, text)


def set_log(fn: Callable[[str, str], None]) -> None:
    """`fn(level, text)`; tests capture it."""
    global _say
    _say = fn


def _path() -> Path:
    from app.store import config
    return config.louise_root() / "state" / "model-pins.json"


def _key(server: str, model: str) -> str:
    return f"{server}|{model}"


@contextmanager
def _state(path: Path | None = None) -> Iterator[dict]:
    p = path if path is not None else _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(".model-pins.lock"), "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            try:
                st = json.loads(p.read_bytes())
            except (OSError, ValueError):
                st = {}
            st.setdefault("pins", {})
            st.setdefault("failures", {"count": 0, "recent": []})
            before = json.dumps(st, sort_keys=True)
            yield st
            if json.dumps(st, sort_keys=True) != before:
                tmp = p.with_name(".model-pins.json.tmp")
                tmp.write_text(json.dumps(st, sort_keys=True), encoding="utf-8")
                os.replace(tmp, p)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _fail(st: dict, call: str, server: str, model: str, holder: str, detail: str,
          then: str, *, collection: str | None = None, report: bool = True,
          now: float | None = None) -> None:
    """One failed call: counted, kept among the recent, and an error event."""
    f = st["failures"]
    f["count"] = int(f.get("count", 0)) + 1
    f["recent"] = (f.get("recent") or [])[-(RECENT_FAILURES - 1):] + [{
        "at": time.time() if now is None else now, "call": call, "server": server,
        "model": model, "holder": holder, "collection": collection, "detail": detail}]
    if report:
        _say("error", f"model pin: {call} of {model} at {server} failed ({detail}) "
                      f"for {holder}; {then}")


# ---- LocalAI ---------------------------------------------------------------------

def _read(server: str, model: str) -> tuple[bool | None, str]:
    """(the model's pinned state, "") or (None, why it could not be read)."""
    from app.engines import httpc
    try:
        r = httpc.get(f"{server}/api/models/config-json/{model}", timeout=CALL_TIMEOUT_S)
        if r.status_code != 200:
            return None, f"HTTP {r.status_code}"
        return bool((r.json() or {}).get("pinned", False)), ""
    except Exception as e:   # noqa: BLE001 — reported by the caller
        return None, f"{type(e).__name__}: {e}"[:300]


def _set(server: str, model: str, on: bool) -> str:
    """"" when done, else why not."""
    from app.engines import httpc
    try:
        r = httpc.put(f"{server}/models/toggle-pinned/{model}/{'pin' if on else 'unpin'}",
                      timeout=CALL_TIMEOUT_S)
        return "" if r.status_code == 200 else f"HTTP {r.status_code}"
    except Exception as e:   # noqa: BLE001 — reported by the caller
        return f"{type(e).__name__}: {e}"[:300]


def read_pinned(server: str, model: str) -> bool | None:
    return _read(server, model)[0]


# ---- holding --------------------------------------------------------------------

def hold(url: str | None, model: str | None, holder: str, *,
         collection: str | None = None, now: float | None = None) -> bool:
    """`holder` processes with `model` on `url`'s runner from now on: pinned
    if it was not (and the prior state recorded), or joined, or renewed.
    True when the model is pinned for it; False when it runs unpinned.
    `collection`, when the processing is one collection's, names it in a
    failure, for `hold collection show`."""
    if not url or not model:
        return False
    from app.engines import model_load
    server = model_load.server_of(url)
    if not _applies(server, model):
        return False
    if holder.startswith(WORKER) and _question_now():
        # A PERSON'S QUESTION HOLDS THE CARD (operator, 2026-11-09, B): the
        # corpus stands aside, and its encoder stays evictable until the
        # question ends; its next batch after that pins it again
        release(holder)
        return False
    now = time.time() if now is None else now
    k = _key(server, model)
    if now < _retry_after.get(k, 0.0):
        return False                 # failed under a minute ago, and said so
    fk = (str(_path()), k, holder)
    if _fresh_hit(fk, now):
        return True                  # this holder's own stamp, under RENEW_S old: no lock
    try:
        with _state() as st:
            entry = st["pins"].get(k)
            if entry is not None:
                if now - entry["holders"].get(holder, 0.0) >= RENEW_S:
                    entry["holders"][holder] = now
                _fresh_set(fk, entry["holders"][holder])
                return True
            prior, why = _read(server, model)
            if prior is None:
                _retry_after[k] = now + RETRY_S
                _fail(st, "read", server, model, holder, why,
                      f"it processes with the model unpinned; asked again in "
                      f"{RETRY_S:.0f} s", collection=collection, now=now)
                return False
            if not prior:
                why = _set(server, model, True)
                if why:
                    _retry_after[k] = now + RETRY_S
                    _fail(st, "pin", server, model, holder, why,
                          f"it processes with the model unpinned; asked again in "
                          f"{RETRY_S:.0f} s", collection=collection, now=now)
                    return False
            st["pins"][k] = {"server": server, "model": model, "prior": prior,
                             "holders": {holder: now}, "collection": collection,
                             "restore_attempts": 0}
            _fresh_set(fk, now)
            if not prior:
                _say("info", f"model pin: {model} pinned for {holder} "
                             f"(it was unpinned; restored after)")
            return True
    except OSError as e:
        _say("error", f"model pin: the record {_path()} could not be written ({e}); "
                      f"{holder} processes with {model} unpinned")
        return False


def _restore(st: dict, entry: dict, holder: str, now: float) -> bool:
    """The state read before, back. False when the unpin failed: the entry
    stays, holderless, and the next reconcile retries."""
    if entry.get("prior") is not False:
        return True
    why = _set(entry["server"], entry["model"], False)
    if not why:
        _say("info", f"model pin: {entry['model']} unpinned again, its state before"
                     + (f" (after {entry['restore_attempts']} failed attempt(s))"
                        if entry.get("restore_attempts") else ""))
        return True
    # NOTHING LEFT TO UNPIN (the System page, 2026-12-09: vega-nemotron-3-
    # embed-1b--bcsB "left pinned, the restore retried every minute", 2,749
    # attempts): the unpin failed, so the runner is asked what it holds. A
    # model it no longer serves (404: a swap's variant, removed with its
    # YAML) or one already unpinned (its YAML rewritten) is restored — no
    # pin is left to take back. A pin that comes back with the model, held
    # by no record, is the orphan check's (`release_orphans`). An answer it
    # cannot give (down, a 500) keeps the entry, retried as before.
    pinned, unread = _read(entry["server"], entry["model"])
    if pinned is False or unread == "HTTP 404":
        _say("info", f"model pin: {entry['model']} at {entry['server']} "
                     + ("is no longer served there" if pinned is None else "is unpinned already")
                     + f" (the unpin answered {why}): nothing left pinned to restore"
                     + (f", after {entry['restore_attempts']} failed attempt(s)"
                        if entry.get("restore_attempts") else ""))
        return True
    n = entry["restore_attempts"] = int(entry.get("restore_attempts", 0)) + 1
    _fail(st, "restore", entry["server"], entry["model"], holder, why,
          f"the model stays pinned though it was not before; retried at every "
          f"reconcile (attempt {n})",
          collection=entry.get("collection"),
          report=(n == 1 or n % RESTORE_REPORT_EVERY == 0), now=now)
    return False


def _drop(st: dict, gone: Callable[[str, float], bool], now: float) -> list[tuple[str, str]]:
    """Drops the holders `gone` names; restores every entry left without one.
    Returns (model, holder) per holder dropped."""
    with _fresh_lock:
        _fresh.clear()               # a drop in this process: no stamp is known any more
    dropped: list[tuple[str, str]] = []
    for k in list(st["pins"]):
        entry = st["pins"][k]
        last = ""
        for h, t in list(entry["holders"].items()):
            if gone(h, t):
                del entry["holders"][h]
                dropped.append((entry["model"], h))
                last = h
        if not entry["holders"] and _restore(st, entry, last or "reconcile", now):
            del st["pins"][k]
    return dropped


def _question_now() -> bool:
    """Whether a person's question holds the node's claim
    (app/rage/dispatch.py, memoised there per GATE_POLL_S)."""
    try:
        from app.rage import dispatch
        return dispatch.interactive_active()
    except Exception:   # noqa: BLE001 — an unreadable claim holds nothing back
        return False


#: the last release for a question, so the corpus threads that stand aside
#: together write the record once
_question_released = [0.0]
QUESTION_RELEASE_EVERY_S = 2.0


def release_for_question(now: float | None = None) -> list[tuple[str, str]]:
    """THE WORKER'S CORPUS PINS GO WHILE A PERSON'S QUESTION RUNS (operator,
    2026-11-09, choice B: "unpin indexing models while a question runs;
    indexing already pauses then; pin them again when it resumes"). Every
    holder of this worker (`worker …`: its embed stages and its process
    holders) is dropped and each model left without one gets its state
    before back — so the reclaimer, past its line, evicts an idle corpus
    encoder (unused since the question began) before the question's own
    models. A holder of another process (a gate, a pass) keeps its pin.
    Called when corpus work begins to stand aside (dispatch.on_stand_aside);
    the next batch after the question pins again (`hold`). Returns the
    (model, holder) pairs dropped."""
    if _process_prefix != WORKER:
        return []
    t = time.monotonic()
    if t - _question_released[0] < QUESTION_RELEASE_EVERY_S:
        return []
    _question_released[0] = t
    now = time.time() if now is None else now
    try:
        with _state() as st:
            dropped = _drop(st, lambda h, _t: h.startswith(WORKER), now)
    except OSError as e:
        _say("error", f"model pin: the record {_path()} could not be written ({e}); the corpus "
                      f"pins stay through this question")
        return []
    if dropped:
        _say("info", "model pin: a person's question holds the card; corpus pins released until it "
                     f"ends: {', '.join(sorted({m for m, _h in dropped}))}")
    return dropped


def release(holder: str, path: Path | None = None) -> None:
    """`holder` is done with every model it held; a model whose last holder
    this was gets its prior state back. `path`: the record the hold was
    written to — given by the exit hook, which runs after the environment
    that chose the record may have changed (CLAUDE.md: bookkeeping keys on
    physical identity)."""
    target = path if path is not None else _path()
    try:
        with _state(target) as st:
            _drop(st, lambda h, t: h == holder, time.time())
    except OSError as e:
        _say("error", f"model pin: the record {target} could not be written ({e}); "
                      f"{holder}'s pins are restored when it goes stale")


def reconcile(*, now: float | None = None, boot: bool = False,
              live: set[str] | frozenset[str] = frozenset(),
              own_idle_s: float | None = None) -> list[tuple[str, str]]:
    """Restore what dead holders left pinned: any holder silent for
    HOLDER_TTL_S, and, at a worker's boot, every holder of the worker before
    it (it was killed with them); and retry every failed restore. `live`
    are the caller's own holders that are alive whatever their age (the
    worker's embed stages: one document can embed for hours); this
    process's own `hold_for_process` holders go once idle for `own_idle_s`.
    Returns the (model, holder) pairs dropped; at boot, reports what it found."""
    now = time.time() if now is None else now
    mine = f" {process_tag()}"
    live = set(live) | in_use()
    # WHY each went, said as it is (München, 2026-10-23: the worker's own
    # idle releases were logged as "silent for over 900 s", 1–2 minutes
    # after they were taken)
    idle: set[str] = set()

    def gone(h: str, t: float) -> bool:
        if h in live:
            return False
        if now - t > HOLDER_TTL_S or (boot and h.startswith(WORKER)):
            return True
        if own_idle_s is not None and h.endswith(mine) and now - t > own_idle_s:
            idle.add(h)
            return True
        return False
    try:
        with _state() as st:
            dropped = _drop(st, gone, now)
            stuck = sorted(e["model"] for e in st["pins"].values() if not e["holders"])
    except OSError as e:
        _say("error", f"model pin: the record {_path()} could not be read ({e}); "
                      f"nothing reconciled")
        return []
    if boot:
        if dropped or stuck:
            _say("warn", "model pin at boot: "
                 + (f"{len(dropped)} holder(s) left by a process that ended "
                    f"({', '.join(sorted({f'{m} ({h})' for m, h in dropped}))}), dropped"
                    if dropped else "no holder left behind")
                 + (f"; still pinned, restore failing: {', '.join(stuck)}" if stuck
                    else "; every model they held is back to its state before"))
        else:
            _say("info", "model pin at boot: nothing left pinned by a previous process")
    else:
        released = [(m, h) for m, h in dropped if h in idle]
        dead = [(m, h) for m, h in dropped if h not in idle]
        if released:
            _say("info", f"model pin: released, idle for over {own_idle_s:.0f} s: "
                         f"{', '.join(sorted({f'{m} ({h})' for m, h in released}))}")
        if dead:
            _say("warn", f"model pin: {len(dead)} holder(s) silent for over "
                         f"{HOLDER_TTL_S:.0f} s dropped "
                         f"({', '.join(sorted({f'{m} ({h})' for m, h in dead}))})")
    return dropped


#: how often the keeper looks for pins no holder keeps (app/engines/resident.py)
ORPHAN_CHECK_S = 600.0


def release_orphans(models: Iterable[tuple[str, str]], *, now: float | None = None) -> list[str]:
    """A PIN NO HOLDER KEEPS IS RELEASED (München, 2026-11-09). LocalAI
    writes a pin into the model's YAML, so it outlives the process that
    asked for it: a LocalAI restart, or a script rewriting a model's YAML
    from its config while it was pinned (the engine swap of 2026-11-08 kept
    MADLAD's), leaves a model pinned that no record here names. MADLAD
    (8 GB, idle) and rerank-bge stayed pinned so, and with the corpus
    encoders pinned as they process, the reclaimer could evict only the
    question's own models: chat and the query encoder, in turn.

    For `models` (the resident set: the models Ask uses, whose rule is
    "preloaded, never pinned; evicted only if space is claimed", operator
    2026-11-08), a model pinned on its server with NO ENTRY in the record —
    no holder, no restore pending — is unpinned and said: a pin here is
    processing's (operator 2026-10-23), and one without a holder is a
    defect signal, counted with the failures. The record is read again
    under its lock before each unpin, so a hold taken meanwhile wins. A
    model outside the set (one the operator loads by hand) is never
    touched. Returns the models unpinned."""
    now = time.time() if now is None else now
    pinned = []
    for server, model in sorted(set(models)):
        if _applies(server, model) and _read(server, model)[0]:
            pinned.append((server, model))
    if not pinned:
        return []
    done: list[str] = []
    try:
        with _state() as st:
            for server, model in pinned:
                if _key(server, model) in st["pins"]:
                    continue                     # held, or a restore retried at reconcile
                why = _set(server, model, False)
                _fail(st, "orphan", server, model, "orphan check",
                      "pinned on its server with no holder in Louise's record",
                      "unpinned" if not why else f"the unpin failed ({why}); asked again at the next check",
                      report=bool(why), now=now)
                if not why:
                    done.append(model)
    except OSError as e:
        _say("error", f"model pin: the record {_path()} could not be read ({e}); no orphan released")
        return []
    if done:
        _say("error", f"model pin: {', '.join(done)} pinned with no holder in Louise's record (a pin a "
                      f"LocalAI restart kept, or a model YAML rewritten while it was pinned): unpinned, "
                      f"so the reclaimer may take it when space is claimed")
    return done


def status() -> dict:
    """What the System page and the telemetry show: what is pinned now and
    for whom, what is left pinned with its restore failing, and the failures."""
    try:
        with _state() as st:
            snap = json.loads(json.dumps(st))
    except OSError:
        return {"pins": [], "stuck": [], "failures": {"count": 0, "recent": []},
                "shown": shown({})}
    pins = list(snap["pins"].values())
    return {"pins": [p for p in pins if p["holders"]],
            "stuck": [p for p in pins if not p["holders"]],
            "failures": snap["failures"], "shown": shown(snap["failures"])}


def recorded() -> frozenset[tuple[str, str]] | None:
    """Every (server, model) the record names — pinned for a holder (a gate,
    a pass, an embed batch), or pinned with its restore pending: what the
    card's eviction must never touch (app/engines/model_evict.py). From the record
    alone, one local read and no request per model; None when it cannot be
    read (the eviction then unloads nothing)."""
    try:
        with _state() as st:
            return frozenset((str(p.get("server")), str(p.get("model"))) for p in st["pins"].values()
                             if isinstance(p, dict))
    except (OSError, AttributeError):
        return None


#: a failure newer than this opens the card by itself; older ones wait in it, closed
FRESH_FAILURE_S = 3600.0


def clear_failures(now: float | None = None) -> int:
    """The failures shown so far set aside (operator, 2026-11-11: "it keeps
    reporting old errors, a cleanup button maybe?"). NOTHING IS DELETED: the
    count stays whole for the telemetry and the recent list stays in the
    record; `cleared_at` and `cleared_count` say where the page starts
    counting again. Returns how many were set aside."""
    with _state() as st:
        f = st["failures"]
        count = int(f.get("count", 0))
        set_aside = count - int(f.get("cleared_count", 0))
        f["cleared_at"] = time.time() if now is None else now
        f["cleared_count"] = count
    return max(0, set_aside)


def shown(failures: dict, now: float | None = None) -> dict:
    """The failures the System page shows: those since the last clear, how
    many, and how many of them are fresh (FRESH_FAILURE_S)."""
    now = time.time() if now is None else now
    since = float(failures.get("cleared_at") or 0.0)
    recent = [f for f in failures.get("recent") or () if float(f.get("at") or 0.0) > since]
    return {"count": max(0, int(failures.get("count", 0)) - int(failures.get("cleared_count", 0))),
            "recent": recent, "cleared_at": failures.get("cleared_at"),
            "fresh": sum(1 for f in recent if now - float(f.get("at") or 0.0) < FRESH_FAILURE_S)}


def counters() -> dict:
    s = status()
    return {"pinned": len(s["pins"]), "stuck": len(s["stuck"]),
            "failures": int(s["failures"].get("count", 0))}


def failures_for(collection: str) -> list[dict]:
    """The recent failures of processing for `collection`."""
    return [f for f in status()["failures"].get("recent", [])
            if f.get("collection") == collection]


_process_holders: set[str] = set()
#: "worker " in the worker (`set_worker`), so its process holders are a
#: worker's and a new worker drops a killed one's at boot
_process_prefix = ""


def set_worker() -> None:
    global _process_prefix
    _process_prefix = WORKER


_tag: tuple[int, str] | None = None


def process_tag() -> str:
    """THIS PROCESS ON THIS HOST: `pid N@<its PID namespace>` (München,
    2026-11-12). A pid alone names a process only inside its container, and
    every supervised pass is pid 1 in its own: two `hold embedder
    cpu-reference` passes held one lease and one pin under one name, and
    NeuRIS's release of its own took gutenberg's — the worker's sweep then
    unloaded gutenberg's CPU twin under a call of hours. The kernel's
    identity for a process is the pair (PID namespace, pid): the namespace
    is `/proc/self/ns/pid`'s inode, unique on the host while the container
    lives. Where it cannot be read (not Linux), the pid alone, as before.
    Recomputed in a forked child, whose pid is its own."""
    global _tag
    pid = os.getpid()
    if _tag is None or _tag[0] != pid:
        try:
            ns = os.readlink("/proc/self/ns/pid")          # "pid:[4026533864]"
            inode = ns[ns.index("[") + 1:ns.index("]")]
            _tag = (pid, f"pid {pid}@{inode}")
        except (OSError, ValueError):
            _tag = (pid, f"pid {pid}")
    return _tag[1]


def process_holder(kind: str) -> str:
    return f"{_process_prefix}{kind} {process_tag()}"


def hold_for_process(url: str | None, model: str | None, kind: str, *,
                     collection: str | None = None) -> bool:
    """For processing with no scope of its own (every document-side embed
    call reaches here through embeddings): `hold` as `<kind> pid <pid>`,
    renewed by each call, released when the process exits, or once idle
    (`reconcile`: own_idle_s in the worker, HOLDER_TTL_S for the rest)."""
    holder = process_holder(kind)
    if holder not in _process_holders:
        _process_holders.add(holder)
        # the record this hold is written to, not the one the environment
        # names at exit (a test's root is gone by then, a node's /data is not)
        atexit.register(release, holder, _path())
    return hold(url, model, holder, collection=collection)


#: this process's `using` calls in flight, by holder: a holder with a call
#: in flight is alive whatever its stamp's age (`in_use`, passed as `live`)
_in_flight: dict[str, int] = {}
_in_flight_lock = threading.Lock()


@contextmanager
def using(url: str | None, model: str | None, kind: str, *,
          collection: str | None = None):
    """One call's processing under this process's holder: held (and renewed)
    as it starts, counted in flight until it ends, and stamped again as it
    ends, so the idle clock starts at the END of the call. München,
    2026-10-23: the stamp was the call's start, so a call longer than the
    worker's idle bound could be dropped, and its model unpinned, under it."""
    holder = process_holder(kind)
    with _in_flight_lock:
        _in_flight[holder] = _in_flight.get(holder, 0) + 1
    try:
        hold_for_process(url, model, kind, collection=collection)
        yield
    finally:
        with _in_flight_lock:
            n = _in_flight.get(holder, 1) - 1
            if n > 0:
                _in_flight[holder] = n
            else:
                _in_flight.pop(holder, None)
        try:
            # the end of the call is the last use: the stamp says so
            _touch(url, model, holder)
        except Exception:   # noqa: BLE001 — a safeguard, never a gate
            pass


def _touch(url: str | None, model: str | None, holder: str, *, force: bool = False) -> None:
    """Stamp `holder` now where it still holds `model`; nothing otherwise
    (a holder released meanwhile is not re-pinned by the end of its call)."""
    if not url or not model:
        return
    from app.engines import model_load
    server = model_load.server_of(url)
    if not _applies(server, model):
        return
    k = _key(server, model)
    now = time.time()
    fk = (str(_path()), k, holder)
    if not force and _fresh_hit(fk, now):
        return                       # stamped under RENEW_S ago: the idle clock is that close
    try:
        with _state() as st:
            entry = st["pins"].get(k)
            if entry is not None and holder in entry["holders"]:
                entry["holders"][holder] = now
                _fresh_set(fk, now)
    except OSError:
        pass


def in_use() -> set[str]:
    """This process's holders with a call in flight."""
    with _in_flight_lock:
        return set(_in_flight)


@contextmanager
def holding(url: str | None, model: str | None, holder: str, *,
            collection: str | None = None):
    """`with holding(url, model, holder):` around one processing that ends
    with the block (a calibration gate, a book's summary). The holder is
    stamped every HEARTBEAT_S while the block runs, so a block longer than
    HOLDER_TTL_S is never taken for a dead one by another process's
    reconcile (an hour of chapters is one processing)."""
    hold(url, model, holder, collection=collection)
    done = threading.Event()

    def beat() -> None:
        while not done.wait(HEARTBEAT_S):
            _touch(url, model, holder, force=True)   # the beat is the stamp itself
    t = threading.Thread(target=beat, name="model-pin-heartbeat", daemon=True)
    t.start()
    try:
        yield
    finally:
        done.set()
        t.join(timeout=CALL_TIMEOUT_S)
        release(holder)
