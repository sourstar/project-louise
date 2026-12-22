"""ACQUISITION AS THE WORKER RUNS IT (06, scheduling.md §1): a collection's
fetch thread and its archive thread, the switches and the freeze that stop
or re-arm them, the retries of a refused or paused fetch, a fetch asked
again, and the drains of what a peer or a bundle brought — every byte
through the transfer manager's budget (invariant 5), nothing before the
licence is acknowledged (invariant 9). And A DISCOVERY, which is a fetch
and then a scan of what it brought: the one asked for by another runner,
and the scan alone that a collection which may not fetch still owes."""
from __future__ import annotations

import sqlite3
import threading
import time
import httpx
from app.engines import discovery, embed_select, slice_scope
from app.store import config, db, fetch_switches, node_state
from app.acquire import engine as acquire_engine
from app.acquire import claim as acquire_claim
from app.acquire import backoff as acquire_backoff
from app.acquire import cutoff_hold as acquire_cutoff_hold
from app.acquire.spec import DiskPreflightError, LicenseAckRequiredError
from app.acquire.spec import TransportError as AcquireTransportError
from app.acquire.specs import ACQUIRE_REGISTRY
from app.bundles import genesis as bundle_genesis
from app.bundles import genesis_fetch as bundle_genesis_fetch
from app.bundles import importer as bundle_importer
from app.node import worker_shared


def _ingest_pending(con, collection=None) -> bool:
    """Does this collection still have rdf or fts work? Two LIMIT-1 index
    probes. Genesis uses it to decide whether a shard read may wait for a
    batch (rdf/fts would otherwise starve behind it) or should happen now
    (nothing else to do on this thread). A sister reading a shared text
    index has no fts work of its own: its writer indexes."""
    if not worker_shared._copies_parse(collection) and \
            con.execute(worker_shared._RDF_PENDING, (config.MAX_RETRIES,)).fetchone() is not None:
        return True
    if worker_shared._copies_parse(collection):
        from app.hold import text_index
        if text_index.has_own_parse(collection):
            return True
    if worker_shared._reads_shared(collection):
        return False
    return con.execute(worker_shared._FTS_FRESH, (config.MAX_RETRIES,)).fetchone() is not None


# Acquisition runs in a BACKGROUND THREAD per collection (§5.2's "download ∥
# checksum ∥ parse" axis). Observed live: a `grow full` on PubMed put a
# multi-hour 45 GB fetch inside the round loop and froze every collection's
# pipeline for the duration — the single-threaded worker must keep rounding
# while bytes move. One thread per collection at most; run_acquisition gets
# its OWN manifest connection (its threading contract: the calling thread
# owns the con exclusively; SQLite WAL + busy_timeout handle cross-connection
# writes). Completion raises a flag the main loop turns into a discovery
# scan, so newly fetched files enter the pipeline without waiting for the
# next interval.
#: Per-collection removal signal, independent of WORKER_PIPELINE_THREADS —
#: `_sync_pipeline_threads` mints its own only in pipeline mode and runs
#: LATER in the round than `_sync_collections`, so neither could serve the
#: byte-moving threads. They stopped only on SIGTERM: a retired collection
#: went on fetching from its origin and draining its archive.
_gone: dict[str, threading.Event] = {}


def _gone_event(name: str) -> threading.Event:
    return _gone.setdefault(name, threading.Event())


#: name -> set while the collection is paused on its own (`node pause
#: <collection>`): set by `_hold_locks` BEFORE it retires the collection's
#: threads, cleared when it holds the collection again — so a fetch its pause
#: stopped tells that from a retirement (`_acquire_worker`)
_own_pauses: dict[str, threading.Event] = {}


def _own_pause_event(name: str) -> threading.Event:
    return _own_pauses.setdefault(name, threading.Event())


def _switch_event(switch: str, name: str) -> threading.Event:
    """A SWITCH OF app/fetch_switches.toml AS THE EVENT THIS PROCESS SETS FOR
    IT, for collection `name`: the round loop reads the node's store once a
    round and sets these (`_note_pause_from_state`, `_hold_locks`,
    `_sync_frozen`, `_apply_acquire_change`), so a fetch in flight polls an
    event and never the store. A switch with no event here is refused: one
    added to the table must be given the event that carries it."""
    if switch == fetch_switches.STOP:
        return worker_shared._stop
    if switch == fetch_switches.PAUSE:
        return _own_pause_event(name)
    if switch == fetch_switches.GONE:
        return _gone_event(name)
    if switch == fetch_switches.MODE:
        return worker_shared._paused
    if switch == fetch_switches.FREEZE:
        return _frozen_event(name)
    if switch == fetch_switches.ORIGIN_OFF:
        return worker_shared._acquire_off_event(name)
    raise KeyError(f"no event carries the switch {switch!r} in this process")


def _fetch_stop(fetcher: str, name: str, *more: threading.Event) -> "worker_shared._AnyStop":
    """THE STOP A FETCH OF COLLECTION `name` ENDS AT, COMPOSED FROM ITS ROW
    (app/fetch_switches.toml `in_flight`, in the row's order — the first set
    is the one `fired` names): the ONE place a fetch's stop is put together
    (docs/notes/architecture-layout.md §5.8). Three were written by hand, and
    each lacked a switch once — the mode (seed-only's ten hours, 2026-09-13),
    the freeze and "do not fetch" (2026-11-26), the intake's own (2026-12-18).
    `more`: an event that is no switch (the corpus fetch's "`[fetch]`
    changed", which starts it again). Built at each asking: a collection
    that runs again has fresh events (`_hold_locks`, `_gone.pop`)."""
    events = {switch: _switch_event(switch, name) for switch in fetch_switches.in_flight(fetcher)}
    stop = worker_shared._AnyStop(*events.values(), *more)
    stop.of = events
    # the row's switches that say the collection is LEAVING, apart (the
    # table's `leaves`): what a unit that begins something asks
    leaving = [events[s] for s in fetch_switches.leaving() if s in events]
    stop.leaves = worker_shared._AnyStop(*leaving) if leaving else None
    return stop


_acquire_threads: dict[str, threading.Thread] = {}
_acquire_done: dict[str, bool] = {}      # collection -> did it fetch anything
#: collections whose corpus fetch the node's PAUSE stopped or refused — not
#: SIGTERM, not retirement. The main loop re-arms them on the first round
#: the node is no longer paused (`_rearm_paused_aborts`). Guarded by
#: _acquire_lock.
_paused_aborts: set[str] = set()
#: name -> when to ask again a fetch another writer's claim refused (`_acquire_worker`,
#: `_rearm_paused_aborts`). Guarded by `_acquire_lock`.
_claim_retries: dict[str, float] = {}
#: THE ORIGIN'S EPISODE ASKED AGAIN (München, 2026-12-04, D132:
#: eurlex5-nemo-1024's startup fetch met Cellar's 500 on a listing page after
#: its four attempts, was logged "failed", and nothing asked it again until
#: the discovery 360 minutes away; the node's resume asks only what a pause
#: stopped). A pass the origin's episode ended is a DEFERRAL (CLAUDE.md:
#: deferral is not failure), asked again by `_claim_retries` in
#: `_episode_retry_s(k)`: 5, 10, 20, 40, then every 60 minutes while the
#: episodes follow one another. app/acquire/backoff.py's doubling, without its
#: jitter: one client per collection, and the wait is said in the line.
#: name -> the episodes in a row that ended its passes. Guarded by `_acquire_lock`.
_episodes: dict[str, int] = {}
EPISODE_RETRY_BASE_S = 300.0
EPISODE_RETRY_CAP_S = 3600.0


def _episode_retry_s(k: int) -> float:
    """The wait before asking again a fetch the origin's episode ended,
    the `k`-th in a row (k >= 1)."""
    policy = acquire_backoff.Policy(base_s=EPISODE_RETRY_BASE_S, cap_s=EPISODE_RETRY_CAP_S)
    return acquire_backoff.wait_s(k, policy, draw=lambda _lo, hi: hi)


def _origins_episode(e: BaseException) -> bool:
    """Did the origin end this pass — a timeout, a dropped connection, its
    5xx after the attempts — rather than the request or our code? Read as the
    engine reads a file's fault (`engine.transient`)."""
    if isinstance(e, httpx.TransportError):
        return True
    return isinstance(e, AcquireTransportError) and acquire_engine.transient(f"{type(e).__name__}: {e}")
#: re-arms whose collection the node holds and does not run this round (paused
#: on its own, another writer's lock): asked once it runs again. Guarded by
#: `_acquire_lock`.
_paused_waiting: set[str] = set()
#: name -> why it is re-armed, where that is not the node's resume. Guarded by
#: `_acquire_lock`.
_rearm_reason: dict[str, str] = {}
_acquire_lock = threading.Lock()

#: A `[fetch]` EDIT REACHES THE FETCH IN FLIGHT (app/acquire/fetch_settings.py).
#: Per collection: set when its file's `[fetch]` changes while its corpus fetch
#: runs (`_apply_fetch_change`), so that fetch ends at its next unit and starts
#: again under the new values (`_acquire_worker`'s re-arm). A pass fixes its
#: connections, workers and rate at its start, and the hot reload did not
#: count `fetch` as a change: the Met's trial (2026-12-04, München), applied a
#: minute after the worker's restart, never reached the pass that had begun —
#: 458k units, days at the old pace.
_fetch_changed_events: dict[str, threading.Event] = {}
FETCH_CHANGED_REASON = "its [fetch] changed"


def _fetch_changed_event(name: str) -> threading.Event:
    with worker_shared._acquire_off_lock:
        return _fetch_changed_events.setdefault(name, threading.Event())


def _apply_fetch_change(con, prev, kept) -> None:
    """The collection's file changed its `[fetch]`: the corpus fetch in flight
    ends at its unit, what landed kept, nothing marked failed, and starts
    again under the new values; said once. Nothing running: the next fetch
    reads them."""
    before, after = getattr(prev, "fetch", None), getattr(kept, "fetch", None)
    if _how_fetched(before) == _how_fetched(after):
        return          # `refresh` says WHEN the source is asked, not how: nothing in flight ends
    with _acquire_lock:
        t = _acquire_threads.get(kept.name)
        running = t is not None and t.is_alive()
        if running:
            _fetch_changed_event(kept.name).set()
    was = before.stated() if before is not None else "none"
    now = after.stated() if after is not None else "none"
    db.log_event(con, "info", "acquire",
                 f"{kept.name}: its [fetch] changed ({was} -> {now}): "
                 + ("the corpus fetch in flight ends at its next unit and starts again under the new "
                    "values — what landed is kept, nothing is marked failed" if running
                    else "the next corpus fetch applies it"))


def _how_fetched(fetch):
    """A `[fetch]` without its `refresh`: what a pass in flight fetches by."""
    import dataclasses
    how = dataclasses.replace(fetch, refresh=None) if fetch is not None else None
    return how if how is not None and how.stated() else None


def _apply_acquire_switch(con, prev, kept) -> None:
    """The collection's file turned its acquisition off (or on): published to
    the fetch in flight. Off: its corpus fetch and its archive fetch end at
    their unit, the `.part` kept and the offset committed, no error on any
    document; said once. On: nothing to stop — the discovery the same change
    asks starts the fetch (`_acquire`, which lifts the event)."""
    if prev.acquire_enabled and not kept.acquire_enabled:
        worker_shared._acquire_off_event(kept.name).set()
        with _acquire_lock:
            running = [what for what, threads in (("corpus fetch", _acquire_threads),
                                                  ("archive fetch", _archive_threads))
                       if (t := threads.get(kept.name)) is not None and t.is_alive()]
        db.log_event(con, "info", "acquire",
                     f"{kept.name}: acquisition turned off (`acquire_enabled = false`): "
                     + (f"the {' and the '.join(running)} in flight end(s) at the next unit — what landed is "
                        f"kept, nothing is marked failed" if running else "nothing is being fetched")
                     + "; what is there is still scanned, parsed, indexed and embedded")
    elif kept.acquire_enabled and not prev.acquire_enabled:
        worker_shared._acquire_off_event(kept.name).clear()
        # TURNED ON AGAIN WHILE THE FETCH THE "OFF" STOPPED STILL UNWINDS: the
        # discovery this change asks reaches `_acquire`, which finds the thread
        # alive and the event clear, and returns — the fetch was lost (the
        # third read, run, in the production order: this edit first). Asked
        # again once that thread is gone, by the re-arm a pause's stop uses
        with _acquire_lock:
            t = _acquire_threads.get(kept.name)
            if t is not None and t.is_alive():
                _paused_aborts.add(kept.name)
                _rearm_reason[kept.name] = ACQUIRE_ON_REASON


def _background_priority() -> None:
    """Acquisition, archive fetches and discovery yield the CPU to the
    encoder feeders like indexing does (docs/notes/scheduling.md §12) —
    measured 2026-09-19, gutenberg's rsync listing held the GIL parsing
    dates while its encoder sat idle. Threads they spawn inherit it.

    Never the MAIN thread: nice cannot be raised back without
    CAP_SYS_NICE, and a caller that ran one of these inline there (a test,
    a CLI) would leave the whole process's main thread lowered for good."""
    if threading.current_thread() is threading.main_thread():
        return
    if producers_enabled(bool(config.WORKER_PIPELINE_THREADS)):
        worker_shared._lower_own_priority(config.BACKGROUND_NICE)


def _acquire_worker(collection, spec, profile: str, reason: str) -> None:
    _background_priority()
    con = db.connect(collection)
    fetched_any = False
    restart: str | None = None
    stop: worker_shared._AnyStop | None = None
    own_pause: threading.Event | None = None
    try:
        # `_paused` IS PART OF THE STOP, and for ten hours it was not.
        #
        # The main loop sets `_paused` for both `paused` and `seed-only`,
        # and both promise no downloads — docs/07 defines `node pause` as
        # "no work", and seed-only is "downloads and processing stand down
        # exactly like pause". But this stop was SIGTERM-or-removed only,
        # so a fetch already in flight never looked at the state again.
        # A gutenberg fetch is one rsync over the whole mirror, hours long.
        #
        # Measured 2026-09-13: seed-only was set at 22:45 and cleared at
        # 08:50 the next morning, and 204,486 files (160.3 GB) were fetched
        # inside that window — in every one of its ten hours, not a burst
        # at an edge. The operator asked why the node was still
        # downloading while it said "seeding only". It was, the whole time.
        #
        # Stopping here reuses the SIGTERM path end to end, which is why it
        # is safe: rsync's leader is SIGTERMed within `_POLL_SECONDS` and
        # ends itself and its receiver in under a second (its group is
        # SIGKILLed only past a bound), `--partial` leaves a truthful `.part`, the row is
        # recorded by `_upsert_aborted` — no error, no retry burned — and
        # the next run resumes by Range. `acquire-only` does not set
        # `_paused`, so it keeps fetching, which is that mode's whole point.
        # A FREEZE IS PART OF THE STOP too (07 §7.3 `node freeze`): a fetch
        # already running when the collection is frozen ends at its unit, its
        # `.part` kept and the offset committed; the unfreeze asks it again
        # ...AND SO IS ITS FILE TURNING ACQUISITION OFF (`_acquire_off_event`)
        # its own pause BEFORE the retirement it causes: `fired` names the first set
        # ...AND ITS FILE'S `[fetch]` CHANGING (`_fetch_changed_event`): started
        # again below, under the new values. Composed from the fetcher's row
        # (`_fetch_stop`), and the pause's event taken FROM the stop: the one
        # it polls is the one `fired` is compared with
        stop = _fetch_stop(fetch_switches.CORPUS, collection.name, _fetch_changed_event(collection.name))
        own_pause = stop.of[fetch_switches.PAUSE]
        result = acquire_engine.run_acquisition(
            con, collection, spec, profile, stop=stop)
        fetched_any = bool(result.get("fetched"))
        if fetched_whole(result):
            _stamp(con, FETCHED_WHOLE_KEY, time.time())
        else:
            _unstamp(con, FETCHED_WHOLE_KEY)
        # A PASS THAT ASKS TO BE STARTED AGAIN (a fetch trial's first refusal
        # ended it: app/acquire/engine.py `_end_trial`), so the next one
        # applies what the file and the trial's outcome now say
        restart = result.get("restart")
        with _acquire_lock:
            _episodes.pop(collection.name, None)        # the origin answered this pass
        try:
            db.log_event(con, "info", "acquire", f"corpus fetch ({reason}): {result}")
        except sqlite3.OperationalError:
            pass    # the pass is done: a busy manifest's line is no reason to fetch again
    except (LicenseAckRequiredError, DiskPreflightError) as e:
        db.log_event(con, "error", "acquire", str(e))
    except acquire_claim.AcquisitionBusy as e:
        # ANOTHER WRITER'S CLAIM: a deferral, never a failure, and ASKED AGAIN
        # when that claim goes stale if its holder does not renew it — a dead
        # holder whose claim is younger than its staleness (a worker a crash
        # killed and a container that did not restart the host) refused the
        # startup fetch of its successor, said "re-run once the claim goes
        # stale", and nothing did (München, 2026-11-26, D6: 101 minutes)
        retry_at = time.time() + e.retry_in
        with _acquire_lock:
            _claim_retries[collection.name] = retry_at
        db.log_event(con, "warn", "acquire",
                     f"corpus fetch ({reason}) deferred — another writer holds the acquisition claim "
                     f"({e.holder}, claimed {e.held_for} s ago); asked again in {e.retry_in:.0f} s, "
                     f"when it would be stale"[:400])
    except sqlite3.OperationalError as e:
        if not _busy_error(e):
            # NOT A BUSY MANIFEST (read-only, full, an I/O error): retried every
            # 30 s it would list the origin again each time, for ever (the fifth
            # read, run) — said as what it is, and left to the next discovery
            db.log_event(con, "error", "acquire",
                         f"corpus fetch ({reason}) failed: the manifest refused it: "
                         f"{type(e).__name__}: {e}"[:400])
            return
        # The manifest was busy past the busy timeout — a discovery pass
        # streaming millions of rows can starve this thread. A deferral, not a
        # failure, and ASKED AGAIN, as a refusal is (`_claim_retries`): the
        # completion flag asks nothing for a fetch that fetched nothing, and the
        # fetch was lost until the interval's discovery (the fourth read, run).
        # What landed before a mid-pass busy write is scanned by the discovery
        # the retried fetch asks, or by the next one
        # WHAT LANDED BEFORE IT is scanned: the pass tells how many it fetched
        # (`engine`: `e.fetched`), and the completion below asks the scan — the
        # retried fetch may land nothing and ask none (the sixth read, run)
        fetched_any = bool(getattr(e, "fetched", 0))
        with _acquire_lock:
            _claim_retries[collection.name] = time.time() + CLAIM_READ_AGAIN_S
            _retry_reason[collection.name] = "the manifest was busy"
        try:
            db.log_event(con, "warn", "acquire",
                         f"corpus fetch ({reason}) deferred — manifest busy "
                         f"({e}); retrying in {CLAIM_READ_AGAIN_S:.0f} s")
        except sqlite3.OperationalError:
            pass                    # the retry is armed: the line is a courtesy
    except acquire_cutoff_hold.CutoffHold as e:
        # A PERIOD'S CUTOFF HOLDS THE FETCH until its snapshot is made
        # (app/acquire/cutoff_hold.py; the snapshot keeper makes it): asked
        # again every RETRY_S, never a failure
        wait = max(1.0, float(e.retry_in or 0.0))
        with _acquire_lock:
            _claim_retries[collection.name] = time.time() + wait
            _retry_reason[collection.name] = f"snapshot {e.period}"
        try:
            db.log_event(con, "info", "acquire",
                         f"corpus fetch ({reason}) held — {e}; asked again in {wait:.0f} s"[:600])
        except sqlite3.OperationalError:
            pass                    # the retry is armed: the line is a courtesy
    except acquire_engine.ListingDeferred as e:
        # THE ORIGIN REFUSED THE LISTING, or it was not asked while the endpoint
        # cools down after a refusal (the engine's `_list_once`): asked again
        # when the endpoint may be, by the spec's own refusal rule (the Met:
        # 10 s doubling to 5 min, then every 5 min; operator 2026-12-01)
        wait = max(1.0, float(e.retry_in or 0.0))
        with _acquire_lock:
            _claim_retries[collection.name] = time.time() + wait
            _retry_reason[collection.name] = "the origin's refusal"
        at = time.strftime("%H:%M:%SZ", time.gmtime(time.time() + wait))
        try:
            db.log_event(con, "warn", "acquire",
                         f"corpus fetch ({reason}) deferred — {e}; asked again in {wait:.0f} s, at {at}"[:400])
        except sqlite3.OperationalError:
            pass                    # the retry is armed: the line is a courtesy
    except (httpx.TransportError, AcquireTransportError) as e:
        if not _origins_episode(e):
            # the request's own fault or ours (a 4xx, a parse): said as a
            # failure, and left to a person, as before
            db.log_event(con, "error", "acquire",
                         f"corpus fetch ({reason}) failed: {type(e).__name__}: {e}"[:400])
            return
        # THE ORIGIN DID NOT ANSWER — a timeout, a reset, a refused
        # connection, its 5xx after the attempts: the origin's state, not the
        # collection's (CLAUDE.md: deferral is not failure). What landed is
        # kept and checkpointed. Asked again in `_episode_retry_s` — never
        # every round, which would hammer an origin that is down, and never
        # left to the discovery 360 minutes away (D132, `_episodes`). Logged
        # as an ERROR until 2026-10-13 (normattiva: one ReadTimeout); the
        # app's TransportError until 2026-12-04 (eurlex5-nemo-1024: Cellar's 500)
        with _acquire_lock:
            k = _episodes[collection.name] = _episodes.get(collection.name, 0) + 1
            wait = _episode_retry_s(k)
            _claim_retries[collection.name] = time.time() + wait
            _retry_reason[collection.name] = "the origin's episode"
        at = time.strftime("%H:%MZ", time.gmtime(time.time() + wait))
        try:
            db.log_event(con, "warn", "acquire",
                         f"corpus fetch ({reason}) deferred — the origin did not answer; asked again "
                         f"in {wait / 60:.0f} min, at {at} (episode {k} in a row): "
                         f"{type(e).__name__}: {e}"[:400])
        except sqlite3.OperationalError:
            pass                    # the retry is armed: the line is a courtesy
    except Exception as e:   # noqa: BLE001 — a fetch must never kill its thread silently
        db.log_event(con, "error", "acquire",
                     f"corpus fetch ({reason}) failed: {type(e).__name__}: {e}"[:400])
    finally:
        if fetched_any:
            # WHAT LANDED IS WALKED, whatever becomes of the scan asked below
            # (a deploy between the two): the walk's clock hears it
            _stamp(con, LANDED_KEY, time.time())
        con.close()
        with _acquire_lock:
            # a `[fetch]` edit during this pass (`_apply_fetch_change`): taken
            # here, under the lock it is set under, whatever stopped the pass
            changed_ev = _fetch_changed_event(collection.name)
            changed = changed_ev.is_set()
            changed_ev.clear()
            # only a fetch that actually LANDED files needs a rescan; a
            # no-op fetch requesting one is how the acquire/discover loop
            # sustained itself
            _acquire_done[collection.name] = fetched_any
            # A FETCH THE PAUSE STOPPED MUST BE RESTARTED BY THE RESUME.
            #
            # Marked HERE, in the same critical section that reports the
            # fetch done — never earlier. The second review reproduced why:
            # marked in the try body, the name was visible while this thread
            # still had a closing log write to make (busy_timeout 60 s); a
            # resume inside that window consumed the re-arm, `_acquire` saw
            # this thread still alive and returned silently, and then this
            # `finally` reported done with the name no longer pending — so
            # the next round queued `acquire=False` and the 360-minute gap
            # came straight back. Now "done" and "stopped by the pause" are
            # published together or not at all, and `_rearm_paused_aborts`
            # also waits for the thread to be gone.
            #
            # From `stop.fired`, which records WHICH event stopped it — not
            # from `_paused` now, since the operator may already have
            # resumed while rsync's terminate grace ran.
            if stop is not None and stop.fired is worker_shared._paused and not worker_shared._stop.is_set():
                _paused_aborts.add(collection.name)
            # ...AND ONE ITS COLLECTION'S OWN PAUSE STOPPED (`node pause
            # <collection>`: `_hold_locks` retires it) — by the collection's
            # resume: the re-arm keeps it while the collection is not run and
            # drops it if the collection is gone (München, 2026-11-26, D7: the
            # resume asked no fetch, which stood still until a hand toggle).
            # A retirement alone (`hold collection forget`) is not a pause
            elif stop is not None and own_pause is not None and stop.fired is own_pause \
                    and not worker_shared._stop.is_set():
                _paused_aborts.add(collection.name)
                _rearm_reason[collection.name] = "the collection resumed"
            # ...AND ONE ITS `[fetch]` CHANGED UNDER, OR A TRIAL'S END ASKED
            # AGAIN: started again at once, under the values the file and the
            # trial's outcome now give (the re-arm waits for this thread to go)
            if changed and not worker_shared._stop.is_set() and collection.name not in _paused_aborts:
                _paused_aborts.add(collection.name)
                _rearm_reason[collection.name] = FETCH_CHANGED_REASON
            elif restart and not worker_shared._stop.is_set() and collection.name not in _paused_aborts:
                _paused_aborts.add(collection.name)
                _rearm_reason[collection.name] = restart


def _frozen_event(name: str) -> threading.Event:
    with worker_shared._frozen_lock:
        return worker_shared._frozen_events.setdefault(name, threading.Event())


def _catch_up_unfrozen(active, last_discover, pipeline: bool, cons=None) -> list[str]:
    """UNFREEZE: everything resumes and catches up. For each collection
    unfrozen that the node runs now: a discovery WITH its fetch — what the
    freeze held back, and whatever a stopped fetch left — as the resume after
    a pause asks (`_rearm_paused_aborts`). A stale queued request is taken
    first: requests are first-reason-wins, and an `acquire=False` left in the
    queue would beat this one. One that is not run now (paused) stays owed."""
    with worker_shared._frozen_lock:
        if not worker_shared._catch_up_owed:
            return []                       # the idle round costs nothing
        live = {c.name: c for c in active}
        due = sorted(n for n in worker_shared._catch_up_owed if n in live)
        worker_shared._catch_up_owed.difference_update(due)
    for name in due:
        _take_discovery_request(name)
        try:
            if pipeline:
                _request_discovery(name, "unfrozen", acquire=True)
            elif cons is not None and name in cons:
                _discover(cons[name], live[name], "unfrozen")
            last_discover[name] = time.time()
        except Exception as e:   # noqa: BLE001 — one collection's catch-up, not the round
            with worker_shared._frozen_lock:
                worker_shared._catch_up_owed.add(name)
            try:
                db.log_event(cons[name], "warn", "acquire",
                             f"unfrozen: the catch-up discovery failed, retried next round: "
                             f"{type(e).__name__}: {e}"[:400])
            except Exception:   # noqa: BLE001 — the log is a courtesy
                pass
    return due


def _say_frozen(con, collection, what: str) -> None:
    """A frozen collection's deferral, said once an hour per kind (CLAUDE.md:
    deferral is not failure — nothing is written to any document)."""
    if time.time() - _said.get((collection.name, f"frozen-{what}"), 0.0) <= 3600.0:
        return                              # said this hour: not even the store is read
    since = node_state.frozen_since(collection.name) or {}
    by = f" by {since['by']!r}" if since.get("by") else ""
    when = f" since {since['when']}" if since.get("when") else ""
    says = {"fetch": "nothing is fetched from its origin",
            "scan": "its origin is not scanned: no document is re-opened or added because a file changed"}
    _say_once(con, collection.name, f"frozen-{what}",
              f"{collection.name} is frozen{when}{by}: {says.get(what, what)}; it is parsed, indexed, "
              f"embedded and searched as it is, and catches up when unfrozen "
              f"(`louise node unfreeze {collection.name}`)")


def _acquire(con, collection, reason: str) -> None:
    """Starts (or skips, if one is already running) the background fetch for
    a collection that has opted in. Off by default (acquire_enabled False) so
    a hand-populated deployment sees no surprise outbound traffic."""
    if not collection.acquire_enabled:
        return
    spec = ACQUIRE_REGISTRY.get(collection.plugin)
    if spec is None:
        return
    if worker_shared._is_frozen(collection.name):
        # FROZEN (07 §7.3 `node freeze`): the fetch stage does nothing — a
        # deferral, said once an hour; the unfreeze asks the fetch again
        _say_frozen(con, collection, "fetch")
        return
    if not collection.profile:
        # `collection.profile or "demo"` used to stand below. A collection
        # with acquisition ON and no profile declared is a configuration
        # error, and answering it by fetching the DEMO slice is the wrong
        # kind of answer: the operator asked for a corpus and silently got
        # a sample, with the Library's "fetched N of M" counting against
        # the sample's denominator so it even looked complete.
        #
        # Observed live 2026-09-11: gutenberg's `profile = "full"` was lost
        # in a TOML rewrite and nothing said so — the card read
        # "(hand-populated)" and a background fetch would have pulled demo.
        now = time.time()
        if now - _profile_nagged.get(collection.name, 0.0) > 3600:
            _profile_nagged[collection.name] = now
            db.log_event(con, "warn", "acquire",
                         f"{collection.name}: acquisition is enabled but no "
                         f"profile is declared, so there is nothing to fetch. "
                         f"Set `profile` in collections/{collection.name}.toml "
                         f"(offered: {', '.join(sorted(spec.profiles))})")
        return
    if worker_shared._paused.is_set():
        # Don't START a fetch the stop would abort in its first second —
        # mirrors `_acquire_archive`. But REMEMBER it. The first version
        # returned here recording nothing, on the belief that "the next
        # discovery after resume calls here again". It does not: that
        # discovery is DISCOVER_INTERVAL_MIN away (360 min). Checked after
        # the spec and profile gates, so only a collection that WOULD fetch
        # is re-armed; one that turns out to need nothing costs a single
        # no-op fetch, which requests no rescan and so cannot loop.
        with _acquire_lock:
            _paused_aborts.add(collection.name)
        return
    off = worker_shared._acquire_off_event(collection.name)
    with _acquire_lock:
        existing = _acquire_threads.get(collection.name)
        if existing is not None and existing.is_alive():
            if off.is_set():
                # TURNED OFF AND ON AGAIN while the fetch the "off" stopped is
                # still unwinding: this call would return silently and the
                # next fetch would wait for the next discovery, 360 minutes
                # away. Asked again once that thread is gone, by the re-arm a
                # pause's stop uses (`_rearm_paused_aborts`)
                off.clear()
                _paused_aborts.add(collection.name)
            return
        off.clear()                 # acquisition is on here (checked above): nothing to stop
        # a retry another writer's claim left owes nothing once a fetch starts:
        # asked after it, it would pay a full discovery for a fetch that ran —
        # nor does the re-arm "acquisition turned on" left (the fourth read, run:
        # the old thread ended before the change's discovery came, a fresh fetch
        # ran, and the re-arm asked a discovery and a fetch more)
        _claim_retries.pop(collection.name, None)
        _retry_reason.pop(collection.name, None)
        if _rearm_reason.get(collection.name) == ACQUIRE_ON_REASON:
            _rearm_reason.pop(collection.name, None)
            _paused_aborts.discard(collection.name)
        thread = threading.Thread(
            target=_acquire_worker,
            args=(collection, spec, collection.profile or "demo", reason),
            name=f"acquire-{collection.name}", daemon=True)
        _acquire_threads[collection.name] = thread
        # STARTED UNDER THE LOCK THAT REGISTERED IT: registered, not yet started,
        # it read as not alive, and a second `_acquire` meanwhile (a retry beside
        # a discovery) started a second pass on the same pending list (the sixth
        # read, run); `retire_collection` could not join it either
        thread.start()
    try:
        db.log_event(con, "info", "acquire",
                     f"corpus fetch ({reason}) started in the background")
    except sqlite3.OperationalError:
        pass                        # a courtesy line on a busy manifest: the fetch runs all the same


_archive_threads: dict[str, threading.Thread] = {}
_archive_log_state: dict[str, dict] = {}


def _archive_worker(collection, reason: str) -> None:
    _background_priority()
    con = db.connect(collection)
    try:
        state = _archive_log_state.setdefault(collection.name, {})
        # The same omission as the corpus fetch above, and the same fix: a
        # genesis archive shard is a multi-GB download (NCBI's shard 8 was
        # 3.05 GB), and `_acquire_archive` checked `_paused` only before
        # STARTING one — so a shard already downloading ignored a pause.
        result = bundle_genesis_fetch.run_fetcher(
            con, collection,
            stop=_fetch_stop(fetch_switches.ARCHIVE, collection.name),
            log_state=state)
        if result.get("fetched"):
            db.log_event(con, "info", "genesis",
                         f"archive fetch ({reason}): landed {len(result['fetched'])} "
                         f"shard(s), stopped: {result['reason']}")
    except LicenseAckRequiredError as e:
        db.log_event(con, "error", "genesis", str(e))
    except sqlite3.OperationalError as e:
        db.log_event(con, "warn", "genesis",
                     f"archive fetch ({reason}) deferred — manifest busy ({e})")
    except Exception as e:   # noqa: BLE001 — a fetch must never kill its thread silently
        db.log_event(con, "error", "genesis",
                     f"archive fetch ({reason}) failed: {type(e).__name__}: {e}"[:400])
    finally:
        con.close()


_archive_last_kick: dict[str, float] = {}
_ARCHIVE_KICK_INTERVAL_S = 600


def _acquire_archive(con, collection, reason: str, force: bool = False) -> None:
    """Amendment 38: a REMOTE genesis archive is the collection's second
    acquisition stream — its shards download on their own thread, under
    the `archive` budget class (behind the corpus), whenever the corpus
    fetch would run. Same opt-in (acquire_enabled), same license gate.
    Called every round from _run_one_step: restarts are throttled to one
    per _ARCHIVE_KICK_INTERVAL_S unless `force` (a shard just went final
    and freed a cache slot)."""
    if not collection.acquire_enabled or not collection.genesis_archive:
        return
    if worker_shared._paused.is_set() or worker_shared._is_frozen(collection.name):
        return                  # frozen: no archive shard is downloaded (07 §7.3 `node freeze`)
    archive = bundle_genesis.ARCHIVES.get(collection.genesis_archive)
    if archive is None or archive.local:
        return
    now = time.time()
    with _acquire_lock:
        existing = _archive_threads.get(collection.name)
        if existing is not None and existing.is_alive():
            return
        if not force and now - _archive_last_kick.get(collection.name, 0.0) \
                < _ARCHIVE_KICK_INTERVAL_S:
            return
        _archive_last_kick[collection.name] = now
        thread = threading.Thread(target=_archive_worker, args=(collection, reason),
                                  name=f"archive-{collection.name}", daemon=True)
        _archive_threads[collection.name] = thread
    thread.start()


def _vector_writes_allowed(collection, con=None) -> bool:
    """Whether this collection's vector writers may run.

    NOT BELOW THE DISK FLOOR (operator, 2026-10-18; app/store/disk_guard.py): a
    vector store whose filesystem is short of space takes no more rows from
    any writer — a deferral, said in the event log, never an error on a
    document.

    For a BUILD or a REFRESH they always may, and that is deliberate
    (2026-08-28). This used to answer "not while the index maintainer is
    working", and with a 41-minute pass reached every few minutes of work
    the collection stood down for most of its life. Lance is MVCC — 210
    concurrent delete+add writes measured during `optimize()`, zero errors
    — and a rare commit conflict surfaces as an exception that
    `vector_store_contended` turns into a deferral: the document is
    untouched and retried, never errored.

    A COMPACTION, and a table's FIRST vector index build (2026-11-24:
    legi_F's lost its one commit after 70 minutes to its own embed writes),
    are the exceptions (2026-09-18). A compaction rewrites fragments,
    so a writer committing underneath takes its commit away rather than
    merely racing it: three of wikipedia's passes died that way in two
    days, 40–51 minutes of work each, against an archive import committing
    about twice a second. It is also rare by construction — only past
    `VECTOR_INDEX_COMPACT_FRAGMENTS` small fragments — so waiting for one
    is affordable where waiting for every refresh was not.
    """
    from app.store import disk_guard, vector_index
    if vector_index.rewriting(collection):
        return False
    short = disk_guard.vectors_short(collection)
    if short:
        disk_guard.signal(con, collection, short)
        return False
    return True


def _drain_remote_archive(con, collection, stop) -> bool:
    """One genesis round for the collection's declared archive: kick the
    fetcher (throttled inside), apply the next shard with work, and — when
    a shard went final — land the next one into the freed cache slot.
    Returns True when a shard was worked (the caller skips its idle sleep
    / its own selection this round). Failures are ledgered inside
    drain_next_shard; anything unexpected is logged, never raised."""
    if not collection.genesis_archive:
        return False
    if not _vector_writes_allowed(collection, con):
        return False            # the index maintainer holds the table, or the disk is short
    if not worker_shared._license_allows(con, collection, "archive import"):
        return False            # vectors are USE of the corpus they describe
    _acquire_archive(con, collection, "round")
    # AFTER the fetch, before the apply: what a copy in quarantine keeps doing
    # is "the fetch its operator asked for" — it is what makes it testable —
    # and what waits is the import (03 §3.6)
    if not _quarantine_allows(con, collection, "archive import"):
        return False
    # THE MODE IS ONE OF A PASS'S STOPS (operator, 2026-09-19: "pause: nothing
    # is running"). A pass asks its stop at every row and was only ever given
    # SIGTERM or its collection's removal, so one in flight when the node was
    # paused ran on to the end of its budget — up to 300 s. It ends at its
    # next row now: what is flushed is committed, the rest is partial and
    # resumes, exactly as under SIGTERM.
    stop = worker_shared._AnyStop(stop, worker_shared._parse_held) if stop is not None else worker_shared._AnyStop(worker_shared._parse_held)
    try:
        result = bundle_genesis.drain_next_shard(
            con, collection, stop=stop, eager=not _ingest_pending(con, collection))
    except Exception as e:   # noqa: BLE001 — an archive must never crash the worker
        db.log_event(con, "error", "genesis",
                     f"unexpected genesis failure: {type(e).__name__}: {e}"[:400])
        return False
    if result is None:
        return False
    if result.get("state") == "final":
        _acquire_archive(con, collection, "shard final", force=True)
    return True


def _finish_completed_acquires(cons, all_collections, last_discover,
                                pipeline: bool = False) -> None:
    """Turn finished background fetches into discovery scans: on the
    collection's pipeline thread when one exists, otherwise inline on the
    main thread (which owns the per-collection cons)."""
    with _acquire_lock:
        done = dict(_acquire_done)
        _acquire_done.clear()
        paused_off = set(_paused_aborts)
    # A fetch the PAUSE stopped is not a finished fetch. Its post-fetch
    # rescan would be `acquire=False` — and `_request_discovery` is
    # first-reason-wins, so no later acquire=True could replace it — and it
    # would stamp the discovery clock. The fetch would then not come back for
    # DISCOVER_INTERVAL_MIN. Left to `_rearm_paused_aborts` instead, whose
    # acquire=True discovery picks up what landed AND restarts the fetch.
    for name in paused_off:
        done.pop(name, None)
    if pipeline:
        # Filtered on the live set, exactly as the non-pipeline branch below
        # already does. A fetch that finished AFTER its collection was
        # retired re-armed a discovery request for a dead name; the retired
        # collection's pipeline thread is still polling until
        # `_sync_pipeline_threads` runs later in the round, so the request
        # could be taken and a scan started against a collection just taken
        # out of service.
        live = {c.name for c in all_collections}
        for name, fetched in done.items():
            if fetched and name in live:   # nothing landed → nothing to rescan
                _request_discovery(name, "background fetch finished",
                                    acquire=False)
        return
    for collection in all_collections:
        if done.get(collection.name) and collection.name in cons:
            # invariant 9, "not discovered": the fetch that raised this flag
            # passed the gate when it STARTED; the terms can change before
            # it ends (audit, 2026-09-13)
            if not worker_shared._license_allows(cons[collection.name], collection, "corpus scan"):
                continue
            if worker_shared._parse_held.is_set():
                # download/seeding only: what landed is scanned when
                # everything runs again (app/store/node_state.py: MODE_RUNS)
                _owe_scan(collection.name)
                continue
            if worker_shared._is_frozen(collection.name):
                # frozen under the fetch: what it landed is the unfreeze's to
                # scan (`_catch_up_unfrozen`), never read into the version held
                continue
            db.log_event(cons[collection.name], "info", "discover",
                         "background fetch finished — scanning")
            stats = discovery.sync_collection(cons[collection.name], collection, stop=worker_shared._stop)
            if stats.get("busy") and stats.get("interrupted"):
                # a sister's scan holds the folder (app/engines/scan_share.py): owed
                _owe_scan(collection.name, f"deferred: {stats['busy']}"[:200])
            if stats.get("added") or stats.get("changed"):
                worker_shared._scanned_rows(collection)
                db.log_event(cons[collection.name], "info", "discover",
                             f"picked up {stats.get('added', 0)} new, "
                             f"{stats.get('changed', 0)} changed books")
            last_discover[collection.name] = time.time()


#: how soon a claim that could not be read (the manifest busy) is read again
CLAIM_READ_AGAIN_S = 30.0
CLAIM_FREE_REASON = "the claim that refused it is no longer held"
#: name -> why a retry was armed where it is not a refusal (`_claim_retries`). Guarded by `_acquire_lock`.
_retry_reason: dict[str, str] = {}


def _busy_error(e: BaseException) -> bool:
    """Is this sqlite3 error a BUSY or LOCKED manifest (a deferral), not one
    that refuses the write (read-only, full, I/O, schema)?"""
    code = getattr(e, "sqlite_errorcode", None)
    if code is not None:
        return code & 0xFF in (5, 6)          # SQLITE_BUSY, SQLITE_LOCKED (and their extended codes)
    text = str(e).lower()
    return "locked" in text or "busy" in text
ACQUIRE_ON_REASON = "acquisition turned on again"


def _retry_refused_fetches(due: list[str], all_collections, cons, known) -> None:
    """The fetches another writer's claim refused, their time come: the claim
    read first (one control row) — still held, put off to its next staleness;
    unread, put off CLAIM_READ_AGAIN_S; free, THE FETCH ITSELF is asked
    (`_acquire`, whose gates — acquisition off, frozen, paused — make the
    others free), never a discovery: a discovery request queues behind the
    scan already running and then walks the whole corpus again (the read of
    2026-11-26: EUR-Lex5.next's 18 minutes). A collection not run this round
    waits for it (`_paused_waiting`); one no longer held is dropped."""
    live = {c.name: c for c in all_collections}
    held = {c.name for c in (known or ())}
    for n in due:
        try:
            busy = (acquire_claim.busy_for(cons[n])
                    if cons is not None and n in cons else None)
        except Exception:   # noqa: BLE001 — the manifest busy: read again soon
            with _acquire_lock:
                if n in _claim_retries:
                    _claim_retries[n] = time.time() + CLAIM_READ_AGAIN_S
            continue
        with _acquire_lock:
            if n not in _claim_retries:
                continue
            if busy is not None:
                _claim_retries[n] = time.time() + busy
                continue
            t = _acquire_threads.get(n)
            if t is not None and t.is_alive():
                # THE REFUSED THREAD STILL ENDING (its log write may wait out the
                # busy timeout): `_acquire` would return silently beside it and
                # the retry would be gone — D6 again (the third read, run)
                _claim_retries[n] = time.time() + CLAIM_READ_AGAIN_S
                continue
            del _claim_retries[n]
            if n not in live:
                if n in held:
                    _paused_waiting.add(n)
                    _rearm_reason[n] = CLAIM_FREE_REASON
                continue
        with _acquire_lock:
            why = _retry_reason.pop(n, CLAIM_FREE_REASON)
        # OFF THE MAIN LOOP: `_acquire` writes its line on the manifest it is
        # given, and a busy one (the reason a retry may be armed) held the main
        # loop the busy timeout, 60 s (the fifth read, run). A thread of its
        # own, with a connection of its own
        threading.Thread(target=_acquire_retried, args=(live[n], why), name=f"acquire-retry-{n}",
                         daemon=True).start()


def _acquire_retried(collection, why: str) -> None:
    """`_acquire` for a retried fetch, on its own connection. A fetch that
    cannot be started is asked again in CLAIM_READ_AGAIN_S."""
    from app.store import at_work
    # A UNIT INTO A COLLECTION THE NODE RUNS (app/store/at_work.py `unit`): this
    # thread was started by a round that ran the collection, and connected —
    # and started its fetch — whatever had happened since: a pause, a forget
    # (the connection made its folder again), a command holding its lock
    with at_work.unit(collection.name, "a fetch asked again") as mine:
        if not mine:
            # let go since: asked again by a round, which keeps the retry for a
            # collection that waits and drops it for one no longer held
            with _acquire_lock:
                _claim_retries[collection.name] = time.time() + CLAIM_READ_AGAIN_S
                _retry_reason[collection.name] = why
            return
        con = None
        try:
            con = db.connect(collection)
            _acquire(con, collection, why)
        except Exception as e:   # noqa: BLE001 — one collection's fetch, not the worker
            with _acquire_lock:
                _claim_retries[collection.name] = time.time() + CLAIM_READ_AGAIN_S
                _retry_reason[collection.name] = why
            if con is not None:
                try:
                    db.log_event(con, "warn", "acquire",
                                 f"{why}: the fetch could not be started, asked again in "
                                 f"{CLAIM_READ_AGAIN_S:.0f} s: {type(e).__name__}: {e}"[:400])
                except Exception:   # noqa: BLE001
                    pass
        finally:
            if con is not None:
                con.close()


#: "ASK THE ORIGIN AGAIN" (app/rage/ask_again.py; operator, 2026-12-10): the
#: collections whose re-check was asked while their fetch was running, asked
#: once it ends. Guarded by `_acquire_lock`.
_ask_again_owed: set[str] = set()
#: the threads `_ask_again` started, by collection: one still starting its
#: fetch counts as running (review of 44a0ec9c, 4: a second press while the
#: first thread had not yet registered its fetch started a second thread)
_ask_again_threads: dict[str, threading.Thread] = {}
ASK_AGAIN_REASON = "the origin asked again for what it held back"


def _ask_again(active, node_con=None) -> list[str]:
    """ASK THE ORIGIN AGAIN: a collection whose re-check was asked (the
    Library's Options, `hold collection ask-again`) has its fetch started now,
    off the main loop as a retry's is: the pass reads the request from the
    collection's manifest (app/acquire/engine.py). One whose fetch is running
    waits for it to end (that pass read its plan before the request). One the
    node does not run now (paused, locked) keeps the request in its manifest,
    for its next pass. The names started, sorted; O(1) on a round with none."""
    asked = node_state.take_ask_again(node_con)
    with _acquire_lock:
        if not asked and not _ask_again_owed:
            return []
        _ask_again_owed.update(asked)
        live = {c.name: c for c in active}
        _ask_again_owed.intersection_update(live)    # not run now: its manifest keeps the request
        due = sorted(n for n in _ask_again_owed
                     if not any((t := threads.get(n)) is not None and t.is_alive()
                                for threads in (_acquire_threads, _ask_again_threads)))
        _ask_again_owed.difference_update(due)
        for n in due:
            # registered and started under the lock, as `_acquire`'s own are
            t = threading.Thread(target=_ask_again_fetch, args=(live[n],), name=f"acquire-again-{n}",
                                 daemon=True)
            _ask_again_threads[n] = t
            t.start()
    return due


def _ask_again_fetch(collection) -> None:
    """The fetch `_ask_again` asked, on its own connection, where the request
    is still owed: a pass that started meanwhile and took it leaves nothing
    to start one more listing for."""
    from app.store import at_work
    from app.rage import ask_again
    with at_work.unit(collection.name, "the origin asked again") as mine:
        if not mine:
            return      # let go since the round that started this: its manifest keeps the request
        try:
            con = db.connect(collection)
        except Exception:   # noqa: BLE001 — its manifest keeps the request: the next pass takes it
            return
        try:
            if ask_again.pending(con) is None:
                return
        except Exception:   # noqa: BLE001 — asked: the pass reads it again
            pass
        finally:
            con.close()
    _acquire_retried(collection, ASK_AGAIN_REASON)


def _runs_again(name: str) -> None:
    """The node holds `name` again (`_hold_locks`): a re-arm that waited for
    it is pending now — O(1), so a round with one waiting walks no list."""
    with _acquire_lock:
        if name in _paused_waiting:
            _paused_waiting.discard(name)
            if _rearm_reason.get(name) == CLAIM_FREE_REASON:
                # a free claim's retry: the FETCH again, due now, never a discovery
                _rearm_reason.pop(name, None)
                _claim_retries[name] = time.time()
            else:
                _paused_aborts.add(name)


def _rearm_paused_aborts(all_collections, last_discover, pipeline: bool,
                         cons=None, known=None) -> list[str]:
    """Restart the corpus fetches the node's pause stopped or refused.
    Returns the names re-armed.

    Called on EVERY round the node is not paused, not only on the
    transition: a fetch can finish unwinding after the resume and land its
    name here a round late, and a transition-only hook would miss it for
    good.

    A NAME WHOSE OLD FETCH THREAD IS STILL ALIVE STAYS PENDING for the next
    round. Re-arming it now would reach `_acquire`, which refuses to start
    a second fetch beside a live one and returns silently — the race the
    second review reproduced, which lost the restart entirely.

    Only collections still live are re-armed — one retired during the pause
    is dropped here, not kept forever. A stale queued request is taken first
    because discovery requests are first-reason-wins: an `acquire=False`
    left in the queue would silently beat the `acquire=True` this needs.

    Without pipeline threads there are no requests, so this runs `_discover`
    itself. The first version only cleared the interval stamp and left the
    interval check to do it — and with DISCOVER_INTERVAL_MIN=0 ("startup
    only") that check never runs, so the fetch was lost until a restart.

    `known`: every collection the node holds. One of them not run this round
    (`all_collections` is the round's: one paused on its own, or another
    writer's lock) WAITS for it (`_paused_waiting`, back by `_runs_again`
    when the node holds it again), not dropped as retired — its fetch was
    lost so (2026-11-26).

    A FETCH ANOTHER WRITER'S CLAIM REFUSED (`_claim_retries`) is asked again
    when the claim it met is no longer held — read first, one control row:
    while its holder renews it, it is put off to the claim's next staleness
    and nothing is asked (the read of 2026-11-26: re-armed blindly, a holder
    renewing every 60 s cost a full discovery every five minutes, longer than
    EUR-Lex5.next's 18-minute walk) — and then the fetch itself
    (`_retry_refused_fetches`).
    """
    due: list[str] = []
    with _acquire_lock:
        if _claim_retries:
            now = time.time()
            due = [n for n, at in _claim_retries.items() if at <= now]
    if due:
        _retry_refused_fetches(due, all_collections, cons, known)
    with _acquire_lock:
        if not _paused_aborts:
            # THE IDLE ROUND COSTS NOTHING. This runs every round the node
            # is not paused and almost always has nothing to do; it must not
            # walk the collection list to find that out (CLAUDE.md: a
            # per-round cost scales with the work available, never with the
            # size of a list). Third review, 2026-09-13.
            return []
        pending = set(_paused_aborts)
        live = {c.name: c for c in all_collections}
        held = {c.name for c in (known or ())}
        still_running = set()
        for name in pending:
            thread = _acquire_threads.get(name)
            if thread is not None and thread.is_alive():
                still_running.add(name)
        _paused_aborts.clear()
        _paused_aborts.update(still_running)
        not_run = pending - still_running - live.keys()
        _paused_waiting.update(not_run & held)
        for name in not_run - held:
            _rearm_reason.pop(name, None)            # retired: dropped
        rearmed = sorted((pending - still_running) & live.keys())
        reasons = {name: _rearm_reason.pop(name, "resume after pause") for name in rearmed}
        # Forget "done" for what this re-arms, under the SAME lock. Third
        # review, 2026-09-13: `_finish_completed_acquires` and this function
        # read the mark at different moments of one round, so a fetch whose
        # `finally` landed between them was re-armed here AND left
        # `_acquire_done` set — and the next round's `_finish` treated it as
        # a normal completion: an acquire=False rescan in pipeline mode, a
        # second inline full scan otherwise (1,083 s at wikivec scale).
        # Nothing was lost — the acquire=True request queued first wins —
        # but the work was paid twice. The discovery armed here scans
        # whatever the stopped fetch landed, so the flag has nothing left to
        # ask for.
        for name in rearmed:
            _acquire_done.pop(name, None)
    failed: list[str] = []
    for name in rearmed:
        _take_discovery_request(name)
        # EACH NAME ON ITS OWN. Third review, 2026-09-13, reproduced: every
        # pending name was cleared above, then `_discover` ran for each with
        # no guard — so one scan raising (a corpus-mount OSError, a non-lock
        # sqlite error, a busy `apply_scope`) left this function and aborted
        # the round, and every name after it was already cleared, never
        # discovered, its stamp still fresh: back in 360 minutes, or never
        # with DISCOVER_INTERVAL_MIN=0. A regression against the version
        # before, which only popped stamps and so retried by itself. A name
        # that fails is kept for the next round instead.
        why = reasons[name]
        try:
            if pipeline:
                _request_discovery(name, why, acquire=True)
                last_discover[name] = time.time()
            elif cons is not None and name in cons:
                _discover(cons[name], live[name], why)
                last_discover[name] = time.time()
            else:
                last_discover.pop(name, None)
        except Exception as e:   # noqa: BLE001 — one collection's scan, not the round
            failed.append(name)
            try:
                db.log_event(cons[name], "warn", "acquire",
                             f"{why}: discovery failed, retrying next "
                             f"round: {type(e).__name__}: {e}"[:400])
            except Exception:   # noqa: BLE001 — the log is a courtesy
                pass
    if failed:
        with _acquire_lock:
            _paused_aborts.update(failed)
            for name in failed:
                if reasons[name] != "resume after pause":
                    _rearm_reason.setdefault(name, reasons[name])
    return [n for n in rearmed if n not in failed]


def _drain_bundle_inbox(con, collection) -> int:
    """Import any bundles waiting in this collection's inbox.

    This is the alternative implementation of the embed stage
    (architecture-v2.md §5): a document covered by an accepted bundle reaches
    embed_done=1 without the embed stage ever computing a vector for it.

    Outcomes move the directory so the inbox drains:
      accepted / rejected -> processed, moved aside with the verdict recorded
      retryable           -> LEFT IN PLACE (the embed endpoint being down says
                             nothing about the bundle, so it is retried next
                             round rather than discarded)

    A bundle never crashes the worker: import_bundle catches its own errors and
    returns a summary, and anything unexpected is caught here.
    """
    inbox = bundle_importer.inbox_dir(collection)
    if not inbox.is_dir():
        return 0
    # INVARIANT 9, "not imported": a bundle is vectors OF the corpus, use
    # like any other. Every other way data arrives asked the gate; this one
    # did not, and a bundle landed in an unacknowledged collection
    # (verification pass, 2026-09-13, reproduced). Left in the inbox, so it
    # imports once the terms are acknowledged.
    if not worker_shared._license_allows(con, collection, "bundle import"):
        return 0
    if not _quarantine_allows(con, collection, "bundle import"):
        return 0
    processed = 0
    for entry in sorted(inbox.iterdir()):
        if worker_shared._stop.is_set():
            break
        if not entry.is_dir():
            continue
        try:
            result = bundle_importer.import_bundle(con, collection, entry, stop=worker_shared._stop)
        except Exception as e:   # noqa: BLE001 - defense in depth; must never escape
            db.log_event(con, "error", "bundle",
                         f"unexpected import failure for {entry.name}: "
                         f"{type(e).__name__}: {e}"[:400])
            continue
        if result.get("retryable"):
            db.log_event(con, "warn", "bundle",
                         f"{entry.name}: {result['error']} — will retry")
            continue
        destination = "done" if result.get("ok") else "rejected"
        if result.get("ok"):
            db.log_event(con, "info", "bundle",
                         f"{entry.name}: imported {result.get('chunks', 0)} chunks "
                         f"across {result.get('uids', 0)} document(s)")
        else:
            db.log_event(con, "warn", "bundle",
                         f"{entry.name}: rejected — {result['error']}"[:400])
        try:
            target = inbox.parent / destination
            target.mkdir(parents=True, exist_ok=True)
            entry.rename(target / entry.name)
        except OSError:
            pass   # leaving it in place is safe: re-import is a ledger no-op
        processed += 1
    return processed


def _scan_only(con, collection, reason: str, stop=None) -> None:
    """Scan WITHOUT starting a fetch — see _request_discovery(acquire=False)."""
    # The same gate `_discover` has. This path had none, and it is reachable
    # for any collection whose discovery request carried acquire=False — so
    # a yellow source with no acknowledgement was scanned and indexed
    # through it while the acquiring path correctly refused. Invariant 9
    # binds the USE, not the route that reached it.
    if not worker_shared._license_allows(con, collection, "corpus scan"):
        return
    pass_only = reason == PASS_ONLY
    # A SCAN IS PARSING, and "download/seeding only" parses nothing
    # (operator, 2026-09-19; app/store/node_state.py: MODE_RUNS). It is owed, not
    # dropped: what landed meanwhile is scanned when everything runs again.
    # The pass alone lands nothing and owes nothing: the stages that wait
    # for it ask again when they run again.
    if worker_shared._parse_held.is_set():
        if not pass_only:
            _owe_scan(collection.name)
        return
    frozen = _frozen_event(collection.name)
    if pass_only:
        # THE PASS ALONE (`PASS_ONLY`): no corpus walk — the origin's folder
        # has nothing to say about which slices the node holds
        db.log_event(con, "info", "discover",
                     "slice scope: the pass alone, over the manifest — no corpus scan is needed for it")
        held = worker_shared._AnyStop(stop, worker_shared._parse_held) if stop is not None else worker_shared._AnyStop(worker_shared._parse_held)
        stats: dict = {}
    elif worker_shared._is_frozen(collection.name):
        # FROZEN (07 §7.3 `node freeze`): the origin is not enumerated, so no
        # document is re-opened because its file changed on disk and none is
        # added — a corpus mounted from elsewhere changes without a fetch. The
        # scan waits WHOLE: its cursor moves past what it reads, and a scan
        # that read a change and left the row alone would lose it for the
        # unfreeze (docs/notes/collection-freeze.md §1). The slice scope and
        # the embed selection below run over the manifest as it is, under
        # the stop without the freeze
        _say_frozen(con, collection, "scan")
        held = worker_shared._AnyStop(stop, worker_shared._parse_held) if stop is not None else worker_shared._AnyStop(worker_shared._parse_held)
        stats = {}
    else:
        # a freeze set under a running scan ends it at its next batch, its
        # cursor committed that far: the rest is the unfreeze's
        held = worker_shared._AnyStop(stop, worker_shared._parse_held, frozen) if stop is not None else worker_shared._AnyStop(worker_shared._parse_held, frozen)
        db.log_event(con, "info", "discover", f"corpus scan ({reason})")
        began = time.time()
        stats = discovery.sync_collection(con, collection, stop=held)
        if not (held.is_set() or stats.get("interrupted") or stats.get("again")
                or stats.get("busy")):
            # A WHOLE WALK: the clock starts at its BEGINNING, so what a fetch
            # landed while it walked is walked again (`walk_due`)
            _stamp(con, WALK_BEGAN_KEY, began)
        if stats.get("added") or stats.get("changed"):
            worker_shared._scanned_rows(collection)
        if stats.get("busy") and stats.get("interrupted"):
            # A SISTER SCANS THE SAME ORIGIN FOLDER (app/engines/scan_share.py):
            # not waited for here, owed — deferral, never an error
            _owe_scan(collection.name, f"deferred: {stats['busy']}"[:200])
        if stats.get("again") and held.fired is None:
            # A WALK THAT ENDED SHORT ON ITS OWN (DiscoverState.again: wikidata's
            # pack pass out of room in its bound, or its pool failed) is asked
            # again at the next round. Left to the interval, the rest waited
            # DISCOVER_INTERVAL_MIN: stopped at 17:26:28Z on 2026-12-03, next
            # asked ~23:10Z. Each such pass first waits its own bound (600 s
            # for room) or turns serial, so the ask does not spin
            _owe_scan(collection.name, f"asked again: {stats['again']}"[:200])
    if not held.is_set():
        # WHAT THE NODE HOLDS IS WHAT IT PROCESSES (app/engines/slice_scope.py): a
        # collection whose one origin holds every slice is narrowed to the
        # slices its file names, before its stages select anything
        out = slice_scope.apply(con, collection, stop=held,
                                log=lambda m, _con=con: db.log_event(_con, "info", "discover", m))
        if out.get("deferred"):
            db.log_event(con, "info", "discover", f"slice scope waits: {out['deferred'][:400]}")
        # WHICH DOCUMENTS THE ENCODER SPENDS ON (app/engines/embed_select.py; operator,
        # 2026-11-02: wikipedia's "smart" choice, its default), after the
        # slices: computed for what the scan just made the manifest
        if not held.is_set():
            out = embed_select.apply(con, collection, stop=held,
                                     log=lambda m, _con=con: db.log_event(_con, "info", "discover", m))
            if out.get("deferred"):
                db.log_event(con, "info", "discover", f"embed selection waits: {out['deferred'][:400]}")
    if held.fired is frozen:
        db.log_event(con, "info", "discover",
                     "corpus scan stopped: the collection is frozen; it goes on from here when unfrozen")
    if held.fired is worker_shared._parse_held:
        # the mode changed under a running scan: it ended at its next ref,
        # its progress committed and its cursor that far — and the rest is owed
        _owe_scan(collection.name)
        db.log_event(con, "info", "discover",
                     "corpus scan stopped: the node's mode runs no parsing now; "
                     "it goes on from here when everything runs again")
    if (held.fired is stop and isinstance(stop, worker_shared._AnyStop) and stop.fired is not None
            and stop.fired is not worker_shared._stop and not worker_shared._stop.is_set()):
        # THE COLLECTION'S OWN STOP cut it short — `node pause <collection>`
        # (07 §7.3) retires its threads at their unit: the scan is owed to its
        # RESUME. Nothing asked for it before (2026-11-25): the log said
        # "resumes next scan", and the next scan was the interval's, hours
        # away. A stopping node owes nothing: the next start scans.
        _owe_scan(collection.name, OWED_BY_PAUSE)
        db.log_event(con, "info", "discover",
                     "corpus scan stopped: the collection is paused; it is asked for "
                     "again when the collection is resumed")
    if stats.get("added") or stats.get("changed"):
        db.log_event(con, "info", "discover",
                     f"picked up {stats.get('added', 0)} new, "
                     f"{stats.get('changed', 0)} changed books")


#: last "no profile declared" warning per collection — see _acquire
_profile_nagged: dict[str, float] = {}

#: (collection, what) -> when it was last said: a waiting thread says why
#: once an hour, not every idle beat
_said: dict[tuple[str, str], float] = {}


def _say_once(con, name: str, what: str, message: str, every_s: float = 3600.0) -> None:
    now = time.time()
    if now - _said.get((name, what), 0.0) > every_s:
        _said[(name, what)] = now
        db.log_event(con, "info", "worker", message)


#: the collection's manifest PATH -> (when it was last said, what was said).
#: Keyed on the path, never the name (CLAUDE.md): two collections can share a
#: name across roots, and one's silence must not swallow the other's reason.
_quarantine_nagged: dict[str, tuple[float, str]] = {}


def _quarantine_allows(con, collection, use: str) -> bool:
    """03 §3.6: for a copy in quarantine nothing is embedded, contributed,
    imported or certified — what goes on is what makes it testable: its
    fetch, its tests, its gate. ONE derivation (`app/hold/copy_state.py`), the
    same the search and `hold collection show` read.

    WHILE THE NODE ONLY REPORTS (`platform.toml`: `[node] quarantine`, the
    first of step 14's two deploys) this allows everything and says what it
    WOULD withhold, so the operator sees the day enforcement would bite
    before it does. Logged when the state changes, and hourly. Never raises:
    a state that cannot be derived is reported and withholds nothing here —
    the licence gate has already failed closed on its own."""
    from app.hold import copy_state
    try:
        state = copy_state.of(collection)
    except Exception as e:   # noqa: BLE001
        state, why = None, f"its state cannot be derived ({type(e).__name__}: {e})"
    else:
        if state.in_use:
            _quarantine_nagged.pop(str(collection.manifest_path), None)
            return True
        why = f"{state.state}: " + "; ".join(state.reasons)
    enforcing = copy_state.enforced()
    now = time.time()
    place = str(collection.manifest_path)
    last = _quarantine_nagged.get(place)
    if last is None or last[1] != why or now - last[0] > 3600:
        _quarantine_nagged[place] = (now, why)
        db.log_event(con, "warn", "control",
                     (f"{use} withheld — {why}" if enforcing else
                      f"REPORT ONLY, nothing is withheld — this copy is not in use yet "
                      f"and {use} would wait — {why}")[:900])
    return not enforcing


def _discover(con, collection, reason: str, stop=None) -> None:
    """Start what is to be fetched, then scan what is there. The two halves
    answer to different activities of the node's mode (app/store/node_state.py):
    the fetch runs wherever FETCH does, the scan only where PARSE does —
    `_scan_only` holds that gate, so there is one."""
    _acquire(con, collection, reason)
    _acquire_archive(con, collection, reason)
    if reason == FETCH_ONLY:
        return                      # the walk is not due (`walk_due`)
    _scan_only(con, collection, reason, stop=stop)


#: collections whose corpus may have changed, or whose scan was cut short,
#: while the mode ran no parsing: scanned when everything runs again
_scan_owed: set[str] = set()
#: why each is owed, where it is not the mode's doing: the reason its scan
#: is asked with (`_owed_why`)
_scan_owed_why: dict[str, str] = {}

OWED_BY_PAUSE = "resume: its pause cut the last scan short"


def _owe_scan(name: str, why: str | None = None) -> None:
    with worker_shared._scan_owed_lock:
        _scan_owed.add(name)
        if why:
            _scan_owed_why[name] = why


# Discovery requests, drained by the owning collection's pipeline thread.
#
# Startup discovery used to run SERIALLY ON THE MAIN THREAD for every
# collection before the round loop began — so after each restart nothing
# processed (no rdf, no fts, no embed, no pipeline threads at all) until
# the slowest scan finished. Observed live at five collections, two of
# them ~19M documents: minutes of dead time per restart, and it defeated
# the point of per-collection threads. Now the main loop only REQUESTS a
# scan and each thread runs its own, so a slow scan costs its own
# collection and nobody else.
_discover_requests: dict[str, tuple[str, bool]] = {}   # name -> (reason, acquire)
_discover_req_lock = threading.Lock()

#: THE SLICE-SCOPE PASS ALONE, asked for as a scan request that walks nothing
#: (2026-11-25, EUR-Lex5.next: a release reset the pass to row 0 of
#: 1,025,283, and 627,868 released rows waited EIGHTEEN MINUTES for a corpus
#: scan with nothing to find — the pass's only producer was a scan's end.
#: The pass itself took fourteen seconds). The pass reads the manifest, not
#: the corpus: where the stages wait for it and no scan is running or asked
#: for, it is asked for by itself, on the scan thread, which is its writer.
PASS_ONLY = "slice scope: the pass alone"

#: THE FETCH ALONE: a discovery that starts the fetch and walks no corpus,
#: asked by the startup and the interval while the walk is not due and the
#: collection is still being made (`walk_due`, `discovery_reason`).
#: It rides any request already queued, and any scan asked after it takes it
#: in (`_request_discovery`): the fetch is never lost to a scan, nor a scan
#: to the fetch.
FETCH_ONLY = "the fetch alone: the corpus walk is not due"

#: How soon the interval asks again a made collection whose cycle is not due:
#: the check is three control reads, and a cycle falling due must be met
#: inside the night's window, which a six-hour interval can miss.
CYCLE_RECHECK_S = 900

#: The manifest's control rows of the walk's clock: when the last WHOLE walk
#: began, and when a fetch last landed files. Kept in the collection's own
#: manifest, so they go with its physical identity (a replaced manifest has
#: none: its first discovery walks) and survive a restart (a deploy does not
#: walk every collection again).
WALK_BEGAN_KEY = "corpus_walk_began"
LANDED_KEY = "corpus_landed"
#: ...and when the last fetch pass ended having seen the origin WHOLE: run to
#: its end, nothing failed, aborted, waiting, refused or left unread. Until a
#: pass has, the collection is still being made, and its fetch is asked at
#: every interval; from then on the origin is asked only in its cycle
#: (`cycle_period_s`: weekly for the legal plugins, monthly for the rest)
#: (operator, 2026-12-22: "All of this goes in the montly cycle. When a
#: collection is created the source is fully fetched, the content parsed,
#: indexed and embedded. Then you have weekly or monthly snapshots"). An
#: incomplete pass removes the row.
FETCHED_WHOLE_KEY = "corpus_fetched_whole"


def fetched_whole(result: dict | None) -> bool:
    """Did this fetch pass see the origin whole?"""
    if not isinstance(result, dict):
        return False
    if result.get("stopped") or result.get("restart"):
        return False
    return not any(int(result.get(k) or 0)
                   for k in ("failed", "aborted", "waiting", "refused", "deferred"))


def _clock(con, key: str) -> float | None:
    try:
        v = db.get_control(con, key)
        return float(v) if v is not None else None
    except (sqlite3.Error, ValueError, TypeError):
        return None


def cycle_period_s(collection) -> float | None:
    """The seconds between two cycles of a made collection: its `[fetch]
    refresh` (its template's where its file states none; weekly for the
    legal plugins, monthly for the rest), or config.SCAN_INTERVAL_MIN where a
    test or a bench sets it. None: "off", the source is never asked again."""
    if config.SCAN_INTERVAL_MIN is not None:
        return config.SCAN_INTERVAL_MIN * 60.0
    from app.acquire import fetch_settings
    return fetch_settings.refresh_period_s(collection)


def _night() -> bool:
    """The node's night (`update.window_open`): a cycle due waits for it,
    as the update by cadence does (operator, 2026-12-22: "Then you have
    weekly or monthly snapshots in which it is done what you are doing every
    6 hours")."""
    from app.hold import update
    try:
        return update.window_open()[0]
    except Exception:   # noqa: BLE001 — a profile that cannot be read: by day
        return False


def walk_due(con, collection) -> bool:
    """Is the whole corpus walked at this discovery? Yes where it never was
    (or its clock cannot be read: walking is the safe side), where a fetch
    landed files after the last whole walk BEGAN (what landed meanwhile is
    walked, whatever stopped its own scan: a deploy between the two), and
    where its cycle (`cycle_period_s`) has passed since that walk began and
    it is the node's night. An "off" collection's cycle never comes."""
    if config.SCAN_INTERVAL_MIN is not None and config.SCAN_INTERVAL_MIN <= 0:
        return True
    began = _clock(con, WALK_BEGAN_KEY)
    if began is None:
        return True
    landed = _clock(con, LANDED_KEY)
    if landed is not None and landed >= began:
        return True
    period = cycle_period_s(collection)
    if period is None or time.time() - began < period:
        return False
    return config.SCAN_INTERVAL_MIN is not None or _night()


def discovery_reason(con, collection, reason: str) -> str | None:
    """What the startup and the interval ask of a collection: `reason` (ITS
    CYCLE: the fetch and the whole walk) where the walk is due; FETCH_ONLY
    where it is not and the collection is still being made (no fetch pass
    has yet seen its origin whole: the creation's full fetch is asked at
    every interval); None — nothing, the origin is not contacted —
    otherwise. Its snapshots come by its `update.cadence` where its Codex
    declares one (app/hold/update.py)."""
    try:
        if walk_due(con, collection):
            return reason
        if not collection.acquire_enabled or _clock(con, FETCHED_WHOLE_KEY) is not None:
            return None
        return FETCH_ONLY
    except Exception:   # noqa: BLE001 — a clock that cannot be read walks
        return reason


def _unstamp(con, key: str) -> None:
    try:
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("DELETE FROM control WHERE key=?", (key,))
    except sqlite3.Error:
        pass
    finally:
        try:
            con.execute("PRAGMA busy_timeout=60000")
        except sqlite3.Error:
            pass


def _stamp(con, key: str, at: float) -> None:
    """One control row; a manifest held past a short bound leaves it unset,
    which only walks once more (`walk_due`)."""
    try:
        con.execute("PRAGMA busy_timeout=5000")
        db.set_control(con, key, repr(float(at)))
    except sqlite3.Error:
        pass
    finally:
        try:
            con.execute("PRAGMA busy_timeout=60000")
        except sqlite3.Error:
            pass


def _request_discovery(name: str, reason: str, *, acquire: bool = True) -> None:
    """First reason wins: a queued 'startup' must not be relabeled by a
    later 'interval' before the thread has run it — but a real scan takes
    the place of a queued PASS_ONLY (the scan runs the pass at its end, and
    must not be lost to it), and a PASS_ONLY never takes a real scan's.

    `acquire=False` asks for a PLAIN scan. The post-fetch scan must use it:
    its job is to pick up what a fetch just landed, and if it started
    another fetch, that fetch's completion would request another scan —
    which is exactly the tight acquire↔discover loop this grew when
    discovery moved onto the pipeline threads (observed live: one cycle
    every ~5 seconds, starving rdf/fts/embed entirely)."""
    with _discover_req_lock:
        queued = _discover_requests.get(name)
        if queued is None:
            _discover_requests[name] = (reason, acquire)
        elif reason == FETCH_ONLY:
            # the fetch rides what is queued: that request starts it too
            if not queued[1]:
                _discover_requests[name] = (queued[0], True)
        elif queued[0] == FETCH_ONLY or (queued[0] == PASS_ONLY and reason != PASS_ONLY):
            # a scan (or the pass) asked after the fetch alone: both run; a
            # real scan takes a queued pass's place, its fetch kept
            _discover_requests[name] = (reason, acquire or queued[1])


def _take_discovery_request(name: str) -> tuple[str, bool] | None:
    with _discover_req_lock:
        return _discover_requests.pop(name, None)


def producers_enabled(pipeline: bool) -> bool:
    return bool(pipeline and config.WORKER_EMBED_PRODUCERS)
