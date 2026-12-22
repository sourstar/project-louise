"""THE SCAN OF A COLLECTION'S CORPUS as the worker asks for it: the scan
thread and whether one runs, the scans owed after a pause or a change of
mode asked again, and the wait of a pipeline for its slices' scope. A
DISCOVERY is not here: it fetches before it scans, and is with the
acquisition (app/node/worker_acquire.py)."""
from __future__ import annotations

import threading
import time
import traceback
from app.engines import scan_share, slice_scope
from app.store import db
from app.node import worker_shared
from app.node import worker_models
from app.node import worker_acquire


#: how often a stage that waits says what it waits for
WAIT_SAID_EVERY_S = 300.0


def _wait_for_slice_scope(con, collection) -> bool:
    """THE STAGES WAIT BEHIND THE SLICE SCOPE, AND SAY SO (2026-11-25:
    EUR-Lex5.next stood with "0 units in 7 turns", one line said an hour
    before, and no scan coming). Every WAIT_SAID_EVERY_S: where the pass is
    (row N of M), and what brings it up to date — a scan running or asked
    for, which runs the pass at its end, or THE PASS ALONE, asked for now
    (`PASS_ONLY`: since 2026-11-25 a wait with no scan running and none
    queued asks for the pass by itself, not for a corpus scan). Every wait
    has its request. Returns whether the pass was asked for."""
    name = collection.name
    # ONCE A PERIOD, the line and the request together: this runs at every
    # idle pass of the thread, and a scan that cannot run now (the licence,
    # the mode) must not be started again every few seconds. Between two
    # periods the wait costs one dictionary lookup.
    if time.time() - worker_acquire._said.get((name, "slice-scope"), 0.0) <= WAIT_SAID_EVERY_S:
        return False
    running = scan_running(name)
    with worker_acquire._discover_req_lock:
        queued = worker_acquire._discover_requests.get(name)
    asked = False
    fetch_alone = queued is not None and queued[0] == worker_acquire.FETCH_ONLY
    if not running and (queued is None or fetch_alone):
        # THE PASS ALONE (`PASS_ONLY`): it reads the manifest, so nothing
        # waits for a corpus scan that has nothing to find. A queued fetch
        # alone runs no pass: the pass takes it in (`_request_discovery`)
        worker_acquire._request_discovery(name, worker_acquire.PASS_ONLY, acquire=False)
        asked = True
        queued = None               # said as the pass alone, asked now
    where = slice_scope.waits(con, collection)
    worker_acquire._say_once(con, name, "slice-scope",
              f"waiting for the slice scope: {where} — "
              + ("a scan is running, and brings it up to date at its end" if running else
                 "its pass alone is asked for" if queued is not None and queued[0] == worker_acquire.PASS_ONLY else
                 "a scan is asked for, and brings it up to date at its end" if queued is not None else
                 "no scan was running or asked for: its pass ALONE is asked for now, over the manifest "
                 "(no corpus scan is needed for it)")
              + "; nothing is parsed, indexed or embedded until then (app/engines/slice_scope.py)",
              every_s=WAIT_SAID_EVERY_S)
    return asked


# Discovery scans, one thread per collection at most, OFF the pipeline
# thread. A scan used to run on the pipeline thread itself, so a collection
# did no rdf, fts or genesis for the scan's whole duration — measured live
# on wikivec: 1,083 s after every restart (the corpus is still being
# enumerated), and restarts are frequent. The scan is the one stage whose
# unit is the corpus; everything else is per document. Now it runs beside
# the pipeline: its writes are short batched transactions
# (discovery.DISCOVER_BATCH_REFS) against the same WAL manifest, which the
# pipeline's busy_timeout and `manifest_contended` deferral already
# tolerate, and it stops at the next ref on SIGTERM or collection removal
# with its progress committed and its cursor advanced exactly that far.
_scan_threads: dict[str, threading.Thread] = {}
_scan_lock = threading.Lock()


def scan_running(name: str) -> bool:
    with _scan_lock:
        t = _scan_threads.get(name)
        return t is not None and t.is_alive()


def _start_scan(collection, reason: str, acquire: bool, gone: threading.Event) -> bool:
    """Start this collection's scan on its own thread, unless one is already
    running (then the caller keeps the request queued). Returns whether a
    thread was started."""
    with _scan_lock:
        current = _scan_threads.get(collection.name)
        if current is not None and current.is_alive():
            return False
        thread = threading.Thread(target=_scan_worker,
                                  args=(collection, reason, acquire, gone),
                                  name=f"scan-{collection.name}", daemon=True)
        _scan_threads[collection.name] = thread
        thread.start()
        return True


def _scan_worker(collection, reason: str, acquire: bool, gone: threading.Event) -> None:
    worker_acquire._background_priority()
    con = db.connect(collection)            # connections are thread-affine
    stop = worker_shared._AnyStop(worker_shared._stop, gone)
    try:
        # THE SCAN THREAD MAY WAIT for its folder's turn (app/engines/scan_share.py):
        # it holds no round up; the main loop never waits for one
        with scan_share.waiting():
            if acquire:
                worker_acquire._discover(con, collection, reason, stop=stop)
            else:
                worker_acquire._scan_only(con, collection, reason, stop=stop)
        _last_discover[collection.name] = time.time()
    except Exception:   # noqa: BLE001 — a scan must never take a thread down silently
        try:
            db.log_event(con, "error", "discover",
                         f"scan failed:\n{traceback.format_exc()[:1200]}")
        except Exception:
            print(traceback.format_exc()[:1200], flush=True)
    finally:
        con.close()
        with _scan_lock:
            if _scan_threads.get(collection.name) is threading.current_thread():
                del _scan_threads[collection.name]


OWED_BY_MODE = "landed while the node parsed nothing"


def _take_owed_scans() -> set[str]:
    with worker_shared._scan_owed_lock:
        owed = set(worker_acquire._scan_owed)
        worker_acquire._scan_owed.clear()
    return owed


def _owed_why(name: str) -> str:
    """The reason an owed scan is asked with, taken once."""
    with worker_shared._scan_owed_lock:
        return worker_acquire._scan_owed_why.pop(name, OWED_BY_MODE)


#: A STEP-SISTER'S READINGS REACH HER CARD (operator, 2026-12-14: "Unless
#: the webui is not showing any progress"): the read stage tells the worker
#: each reading it writes (`ReadProducer.landed`), and her scan is owed at most
#: once per READ_SCAN_EVERY_S — not per reading (a scan walks every reading
#: she holds, a stat each), never left to DISCOVER_INTERVAL_MIN (360 min),
#: which kept 37 Louvre readings off her card for as long.
READ_SCAN_EVERY_S = 120.0
_read_scanned: dict[str, float] = {}      # name -> time her last such scan was owed


def _owe_read_scans(now: float | None = None) -> list[str]:
    """Owe a scan to each step-sister whose readings landed since her last
    one was owed, once READ_SCAN_EVERY_S has passed since it. Returns the
    names owed. A reading landing inside the window is owed at its end."""
    now = time.time() if now is None else now
    owed: list[str] = []
    with worker_shared._scan_owed_lock:
        for name, at in list(worker_models._read_landed.items()):
            last = _read_scanned.get(name, 0.0)
            if at > last and now - last >= READ_SCAN_EVERY_S:
                _read_scanned[name] = now
                owed.append(name)
    for name in owed:
        worker_acquire._owe_scan(name, "her new readings landed")
    return owed


def _request_owed_scans(active, held_names: set[str], pipeline: bool, cons, last_discover) -> list[str]:
    """The scans owed, asked for where their collection runs this round —
    and KEPT OWED where it does not: a collection paused on its own (`node
    pause <collection>`) is not in `active`, and its scan is its resume's
    (2026-11-25: EUR-Lex5.next's scan was cut short by its pause, its resume
    asked for none, and the stages stood behind the slice scope for thirty
    minutes until the worker was restarted). One no longer held owes
    nothing. Returns the names asked for."""
    owed = _take_owed_scans()
    if not owed:
        return []                                   # the idle round costs nothing
    asked: list[str] = []
    for collection in active:
        if collection.name not in owed:
            continue
        why = _owed_why(collection.name)
        if pipeline:
            worker_acquire._request_discovery(collection.name, why, acquire=False)
        else:
            worker_acquire._scan_only(cons[collection.name], collection, why)
            last_discover[collection.name] = time.time()
        asked.append(collection.name)
    for name in owed - set(asked):
        if name in held_names:
            worker_acquire._owe_scan(name)                          # its reason stays where it is
        else:
            with worker_shared._scan_owed_lock:
                worker_acquire._scan_owed_why.pop(name, None)
    return asked


# When each collection was last scanned; module-level because both the
# main loop (interval trigger) and the pipeline threads (completion) write
# it. run_forever passes this same object to _sync_collections.
_last_discover: dict[str, float] = {}
