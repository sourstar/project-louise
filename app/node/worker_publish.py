"""WHAT THE NODE PUBLISHES AND SETTLES BESIDE THE LOOP (scheduling.md §1): the
publisher of snapshots, the statistics the pages read, the shares log, the
gossip beat, the runs settled for search, the resident keeper, and the
embedder released when nothing holds it."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable
from app.engines import backend, collections as collections_mod, parallel, embeddings, encoder_timeouts, model_load, model_pins, resident, sched
from app.store import config, db, fetch_switches, node_state, stats
from app.node import sizing
from app.rage import dispatch
from app.rage import keep as rage_keep
from app.verify import backend_gate
from app.transfer.manager import get_manager
from app.node import worker_shared
from app.engines import room_timings


#: when (monotonic) this worker process started: what "after a start" is
#: measured from (`resident.holds_embedding`)
_BORN = time.monotonic()
#: collection -> when its wait for the preload was last said
_preload_said: dict[str, float] = {}
PRELOAD_SAY_EVERY_S = 300.0


def _preload_holds(con, collection) -> bool:
    """A COLLECTION'S OWN EMBEDDING WAITS FOR THE KEEPER'S PRELOAD AFTER A
    START (app/engines/resident.py `holds_embedding`: gutenberg, 2026-11-25 — its
    first embedding beside thirteen loads met a card with 1.5 GiB free, a
    context failed its canary, and the run was gated again forty minutes
    later). A deferral, never an error; bounded there; said once and then
    every PRELOAD_SAY_EVERY_S, and once more when it ends."""
    why = resident.holds_embedding(_BORN)
    name = collection.name
    now = time.monotonic()
    if why is None:
        if _preload_said.pop(name, None) is not None:
            db.log_event(con, "info", "embed", "embedding goes on: the keeper's preload after the start "
                                               "has ended (or its bound has passed)")
        return False
    if now - _preload_said.get(name, -1e9) >= PRELOAD_SAY_EVERY_S:
        _preload_said[name] = now
        db.log_event(con, "info", "embed",
                     f"embedding waits: {why}. A collection's embedding and its gate do not start beside "
                     f"those loads (a context created on a full card fails its canary); at most "
                     f"{room_timings.get('keeper_start_hold_s') / 60:.0f} min after a start (app/engines/resident.py)")
    return True


def _settle_wanted(collection) -> bool:
    """Would `_settle_the_run` look at `collection` now (its gate test OPEN,
    or its verdict outdated)? No manifest opened. Never raises."""
    from app.hold import copy_state
    from app.engines import run_check
    try:
        if not run_check.applies(collection):
            return False
        gate = copy_state.of(collection).test("gate")
        return (gate is not None and gate.status == copy_state.OPEN) or run_check.verdict_outdated(collection)
    except Exception:   # noqa: BLE001
        return False


def _settle_the_run(con, collection) -> None:
    """A version-3 copy whose encoder's run is not yet tested is gated AT
    ONCE (03 §3.3), whether or not it has anything to embed: a collection
    that arrived whole from its peers has no embed work to reach the gate
    through, and would wait in quarantine for ever. So is one whose verdict
    is about another run than any process last heard (`run_check.
    verdict_outdated`): a run tested before is RE-CHECKED by itself too. Costs
    a dictionary lookup a round — `embed_allowed` caches its verdict."""
    from app.hold import copy_state
    from app.engines import run_check
    if not run_check.applies(collection):
        return
    try:
        gate = copy_state.of(collection).test("gate")
    except Exception:   # noqa: BLE001
        return
    if (gate is not None and gate.status == copy_state.OPEN) or run_check.verdict_outdated(collection):
        if _endpoint_busy_holds(collection):
            return              # held as busy after a timeout: asked when the hold ends (encoder_timeouts)
        if _preload_holds(con, collection):
            return              # not beside the keeper's loads after a start: the next round
        backend_gate.embed_allowed(con, collection, stop=worker_shared._stop.is_set)


def _endpoint_busy_holds(collection) -> bool:
    """Is this collection's encoder held as busy after a timeout?"""
    if not encoder_timeouts.any_held():
        return False                            # the common case: no lookup
    return encoder_timeouts.held(
        encoder_timeouts.endpoint_of(worker_shared._recipe_or_none(collection))) > 0


def _effective_embed_mode(collection, con=None) -> str:
    """The mode the worker acts on: the runtime scope where it can be read,
    else the file's, else the default."""
    if con is not None:
        try:
            mode = db.get_scope(con).get("embed_mode")
            if mode:
                return str(mode)
        except Exception:   # noqa: BLE001 — the file's word then
            pass
    return collection.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE


def _release_embedder(collection, con=None, reason: str = "") -> list[str]:
    """A COLLECTION SET TO `off` DROPS ITS ENCODERS FROM THE PRELOAD SET, AND
    NOTHING IS UNLOADED. Returns the models dropped; never raises.

    The rule of 2026-10-14, "an embedder is held only for a collection that
    embeds everything": the worker's start-up run check loads every
    collection's encoder to settle its run for search, and LocalAI keeps a
    model until evicted — gutenberg's 4B embedder (embed on-demand) held
    9.9 GB of the card all night, the card crossed LocalAI's eviction
    threshold (then 0.68), and its reclaimer evicted the chat model five
    seconds into every load; each Ask answer ended in a 500. So this
    unloaded the embedder of a collection whose mode was not "all".

    AMENDED 2026-11-08 (operator, the final rule of option A's trial: "It
    applies to any collection, on demand or all embedding preloads the
    model. Chat, speech, rerankers, madlad are preloaded too, nothing is
    evicted only because it's idle, only if space is claimed"). The
    2026-10-14 rule held because the card did not fit: measured 30,267 of
    32,656 MiB (92.7 %) with every model resident (München, 2026-11-07),
    under the reclaimer's 0.95 (9cd77b3), with LocalAI's idle watchdog off
    (3a00b65). Now an on-demand, all or p2p collection's encoders are
    preloaded (app/engines/resident.py) — preloaded, not pinned: the reclaimer
    evicts the least-recently-used model when space is claimed — and a
    switch to `off` drops them from the set at once (`resident.forget`), so
    no load behind the keeper's last beat makes them; unloaded by nobody:
    the model stays until LocalAI's reclaimer needs its space."""
    if _effective_embed_mode(collection, con) in collections_mod.EMBEDDING_MODES:
        return []
    try:
        gone = resident.forget(collection.name)
    except Exception:   # noqa: BLE001 — the keeper's next beat drops it
        return []
    if gone and con is not None:
        db.log_event(con, "info", "control",
                     f"embedder(s) {', '.join(gone)} no longer preloaded"
                     f"{(' on ' + reason) if reason else ''}: embed is "
                     f"{_effective_embed_mode(collection, con)!r}; left loaded until LocalAI "
                     f"needs the space (nothing is unloaded for being idle, 2026-11-08)")
    return gone


#: Louise's embedders on the model runner are VeGa's (docs/notes/vega.md):
#: `vega-<model>`. Chat, reranking and translation are not, and are never swept.
EMBEDDER_PREFIX = model_load.EMBEDDER_PREFIX


def _sweep_unheld_embedders(collections, con=None) -> list[str]:
    """NO HELD COLLECTION, NO EMBEDDER ON THE CARD (operator, 2026-10-14:
    deposit-granite was removed and vega-granite stayed loaded). On every
    runner a held collection's encoder lives on, each loaded `vega-` model
    that no held collection names — as its document model or its query
    model — is unloaded, unless a process outside the worker leases it
    (node_state.lease_encoder: `share contribute`, `hold vectors build`).
    Returns what went; never raises.

    AMENDED 2026-11-08 (operator: "nothing is evicted only because it's
    idle, only if space is claimed"): the sweep's second rule, of 2026-10-14
    and 2026-10-19 — a model named only by collections that do not embed
    everything, unloaded once nobody had asked it anything for two settle
    beats (IDLE_BEATS) — is gone, in every mode and whatever the switches.
    It held because the card did not fit; measured 30,267 of 32,656 MiB
    (92.7 %) with every model resident. Such a model (an `off` collection's
    query encoder, loaded by a search) stays until LocalAI's reclaimer needs
    its space. A model NO held collection names is not idle but orphaned
    (a collection removed), and goes as before."""
    servers: set[str] = set()
    named: set[str] = set()
    for c in collections:
        try:
            r = collections_mod.recipe_for(c)
        except Exception:   # noqa: BLE001 — no encoder declared
            continue
        if not r:
            continue
        for url in (r.url, getattr(r, "query_url", None)):
            if url:
                servers.add(model_load.server_of(url))
        for m in (r.model, getattr(r, "query_model", None)):
            if m:
                named.add(m)
        # A COLLECTION WITH A FIGURES SIDE NAMES ITS FIGURE LOAD too (09 §9.3
        # `space.figures`; München, 2026-12-25 09:09:34: the louvre's figure
        # load was unloaded "named by no held collection" between two passes,
        # while louvre, met and gutenberg-nemo held images) — while its
        # Images box is ticked. AMENDED 2026-12-25 (operator, through München:
        # "the text only model shall be used when no collection using images
        # is in use"; docs/notes/one-nemotron-load.md): a collection that
        # embeds no images names no figure load, and while the figure load
        # serves text too (`text_load`), `r.model` is that load already and
        # the text-only load is named by nobody
        if collections_mod.figures_embed_of(c)[0]:
            try:
                named.add(embeddings.figures_model_of(r))
            except Exception:   # noqa: BLE001 — no model to name: nothing kept for it
                pass
    # a process embedding outside the worker leases its model (Perugia,
    # 2026-10-19: `share contribute` with a model the sweep thought idle)
    try:
        leased = node_state.leased_encoders(now=time.time())
    except Exception:   # noqa: BLE001 — the store unreadable: nothing known, as before
        leased = set()
    gone: list[str] = []
    for server in sorted(servers):
        loaded = model_load.activity(server)
        if loaded is None:
            continue
        for m in sorted(loaded):
            if not m.startswith(EMBEDDER_PREFIX) or m in named or (server, m) in leased:
                continue
            if model_load.unload(server, m):
                gone.append(m)
    if con is not None and gone:
        db.log_event(con, "info", "control",
                     f"embedder(s) {', '.join(gone)} unloaded: no held collection names them")
    return gone


# Telemetry must not be published by the thread whose work it describes. The
# main loop blocks inside _embed_parallel for the whole batch — a quarter of
# an hour on a CPU encoder — so publishing from there means in-flight work
# becomes visible only once it has stopped being in flight, which is exactly
# backwards. A tiny dedicated thread keeps the Stats and Network pages honest
# while the loop is busy.
STATS_PUBLISH_INTERVAL_S = 10.0
# How often the scheduler's own accounting reaches the worker log. Rarely:
# it is a slow-moving fairness statement, not a rate, and the log read as a
# time series is the first benchmark anyone has (docs/notes/scheduling.md §7).
SHARES_LOG_INTERVAL_S = 600.0
_last_shares_log = 0.0


def _sizing_label(key: str) -> str:
    known = worker_shared._sizing_names.get(key)
    if known:
        return known
    stage, sep, path = key.partition(":")
    if not sep:
        stage, path = "", key
    name = Path(path).parent.name or Path(path).name
    return f"{stage} {name}".strip()


def read_cache_line(stats: dict) -> str | None:
    """`backend.READ_CACHE.stats()` as one log line, or None when no reader
    has used it in this process."""
    readers = {n: r for n, r in stats["readers"].items() if r["units"] or r["hits"] or r["misses"]}
    if not readers:
        return None
    mib = 1 << 20
    return (f"read cache (this process) — {stats['bytes'] / mib:.1f} of {stats['budget'] / mib:.0f} MiB, "
            f"{stats['units']} units, {stats['evictions']} evictions, {stats['releases']} Arrow releases; "
            + "; ".join(f"{n}: {r['bytes'] / mib:.1f} MiB in {r['units']} units, "
                        f"{r['hits']:,} hits / {r['misses']:,} misses since start"
                        + (f" ({r['joined']:,} of them joined a load in flight)" if r.get("joined") else "")
                        for n, r in sorted(readers.items())))


def lance_cache_line(stats: dict | None) -> str | None:
    """`embeddings.lance_cache_stats()` as one log line — Lance's index and
    metadata caches of this process, under their one budget — or None
    before any vector table was opened here."""
    if stats is None:
        return None
    mib = 1 << 20
    return (f"vector store caches (this process) — {stats['bytes'] / mib:.1f} of "
            f"{stats['budget'] / mib:.0f} MiB, {stats['items']:,} items")


#: how often the beat reads the engine's own count of the contexts it created
#: back for RAGE's keeps (`_read_engine_counts`): one read of VeGa, bounded
#: (run_check.COUNTS_TIMEOUT_S), and none while no run was heard. A keep
#: RAGE's clock judged long enough and the engine did not is raised at the
#: next reading, so the interval is how long a stream pays creations it
#: cannot see — at most a few of them at this one
KEEPS_READ_INTERVAL_S = 30.0
_last_keeps_read = 0.0


def _read_engine_counts(con) -> None:
    """Hand RAGE the engine's count for each model's run (app/rage/keep.py
    `observe`; docs/notes/idle-context-brief.md §10): the creation's
    measured time, and the contexts created that RAGE's clock did not expect
    — the way to the client and back, which only the engine sees. A keep it
    raises is logged with its collection. From the beat, never from a thread
    that embeds."""
    global _last_keeps_read
    now = time.time()
    if now - _last_keeps_read < KEEPS_READ_INTERVAL_S:
        return
    _last_keeps_read = now
    from app.engines import run_check
    for (url, model), count in run_check.engine_counts().items():
        for line in rage_keep.observe(url, model, count):
            # a context that did not reproduce its canary is an error to read,
            # not a line among the scheduler's (app/rage/keep.py "THE CANARY'S RECORD")
            # — and its run goes back to the gate, whoever's request it was
            # (run_check.canary_failed: a person's query from the web process
            # is in the engine's count and in nobody's exception here)
            # ...counted as the ENGINE's: it confirms a failure a refused
            # request of this process already counted, and counts only what
            # nobody here saw (run_check.canary_failed: one discard, one failure)
            discarded = rage_keep.discarded_in(line)
            if discarded:
                run_check.canary_failed(url, model, by_engine=discarded)
            db.log_event(con, "error" if discarded else "info", "sched", line)


def _log_shares(con, live_paths=None) -> None:
    """Publish what each collection actually GOT from each contended
    resource. Without this the fair share is an assertion; with it, a
    scheduling change can be judged on the general picture instead of on
    whichever collection happened to be busy when someone looked."""
    global _last_shares_log
    now = time.time()
    if now - _last_shares_log < SHARES_LOG_INTERVAL_S:
        return
    _last_shares_log = now
    for resource, flows in sched.scheduler().snapshot().items():
        busy = {n: e for n, e in flows.items() if e["turns"]}
        if not busy:
            continue
        parts = [
            f"{n}: {e['share']:.0%} in {e['turns']} turns "
            f"({e['seconds']:.0f}s, {e['units']} units, "
            f"quantum {e['quantum_s']:.1f}s"
            + (f", {e['overruns']} overruns" if e["overruns"] else "")
            + (f", units cost {e['suggest_floor_s']:.1f}s"
               if e["suggest_floor_s"] else "")
            + ")"
            for n, e in sorted(busy.items())
        ]
        # CUMULATIVE since the worker start, not a round's figures: München
        # read 36 turns / 1 unit / 1,067 s as "1,067 s a round" (2026-10-28)
        db.log_event(con, "info", "sched", f"{resource} (since start) — " + "; ".join(parts))
    # THE PARSE POOL'S ADMISSION — the time average of tasks IN FLIGHT,
    # capped at the pool size. Everything else here measures how long
    # something took; this says whether the pool was ALLOWED work, and its
    # absence is why admission handed wikipedia 3 of 11 children for a day
    # while every other instrument reported "slow" (2026-09-23,
    # docs/notes/scheduling.md §11). A number well below `processes()` while
    # a collection has parse work queued is the defect it exists to show.
    #
    # It is NOT how many children were running, and the wording says so on
    # purpose: `compute` submits a whole batch at once, so the slots stay in
    # flight through the straggler tail while the early-finishing children
    # idle. Measured the night this was written, the two read 73-81 % and
    # 34 % over comparable windows. For running children, sample state R at
    # 1 Hz — tools/sched_measure.sh.
    pool = parallel.occupancy()
    if pool["elapsed_s"] > 0:
        db.log_event(con, "info", "sched",
                     f"parse pool — {pool['slots_in_flight']:.1f} of "
                     f"{pool['processes']} slots in flight "
                     f"({pool['utilisation']:.0%}) over {pool['elapsed_s']:.0f}s")
    # THE READ CACHE of THIS process (app/engines/backend.py `READ_CACHE`): one byte
    # budget for every reader, what each holds, and its hits and misses
    # since start. The parse children's caches are their own, and their
    # numbers do not reach this process: a part answers with its rows'
    # results and nothing else, and no channel is built for this. A child
    # is read from outside: `grep RssAnon /proc/<pid>/status`.
    cache_line = read_cache_line(backend.READ_CACHE.stats())
    if cache_line:
        db.log_event(con, "info", "sched", cache_line)
    # ...and the VECTOR STORE's (app/engines/embeddings.py `lance_session`): Lance's
    # caches, native memory, one budget for every table this process opened
    lance_line = lance_cache_line(embeddings.lance_cache_stats())
    if lance_line:
        db.log_event(con, "info", "sched", lance_line)
    # EACH EMBEDDING STREAM'S GAPS, and its keep where its model takes one
    # (app/rage/keep.py): how idle a model was when a collection's next
    # request was ready — what a model that creates its context per request
    # must be told to bridge (docs/notes/idle-context-brief.md §2). Counted
    # by the requests themselves, published here
    for line in rage_keep.lines():
        db.log_event(con, "info", "sched", line)
    # ...and what the units themselves now cost, which is what the sizes
    # above are derived from (app/node/sizing.py). A batch that drifts away from
    # BATCH_TARGET_S is visible here before it is visible as unfairness.
    sizes = sizing.sizer().snapshot()
    if live_paths is not None:
        # Filter on READ. Neither the sizer nor the scheduler prunes on
        # removal, so a retired collection kept printing `unit costs` and
        # `windows` lines with frozen numbers for the life of the process.
        # The keys are `{stage}:{manifest_path}` for rates and the BARE
        # manifest path for windows, so match on the path component.
        def _live(key):
            return any(str(p) == key or key.endswith(":" + str(p))
                       for p in live_paths)
        sizes = {"rates": {k: v for k, v in sizes["rates"].items() if _live(k)},
                 "windows": {k: v for k, v in sizes["windows"].items() if _live(k)}}
    if sizes["rates"]:
        db.log_event(con, "info", "sched", "unit costs — " + "; ".join(
            f"{_sizing_label(k)}: {v * 1000:.1f} ms/doc" if v < 1
            else f"{_sizing_label(k)}: {v:.1f} s/doc"
            for k, v in sorted(sizes["rates"].items())))
    # The adapted window widths. These live only in this process, so
    # `sched_report --queries` CANNOT see them — it times the static
    # default and therefore always reports the "before" number. Without
    # this line there is no way to tell whether the controller is working.
    if sizes["windows"]:
        db.log_event(con, "info", "sched", "windows — " + "; ".join(
            f"{_sizing_label(k)}: {v:,} rowids"
            for k, v in sorted(sizes["windows"].items())))
    # The encoder gates (docs/notes/scheduling.md §12), cumulative since
    # start: per level, requests admitted, the time they waited to be, and
    # the time they held the server. A corpus level that waits while
    # nothing interactive runs, or an encoder whose served time does not
    # grow while documents wait, is the defect this exists to show.
    for name, g in dispatch.snapshot().items():
        if g["levels"]:
            db.log_event(con, "info", "sched", f"gate {name} — " + "; ".join(
                f"{lvl}: {s['admitted']} admitted, waited {s['waited_s']:.0f}s, "
                f"served {s['served_s']:.0f}s" for lvl, s in g["levels"].items()))
    # ...and what corpus work's stand-aside for a person's query cost each
    # collection (dispatch.stood_aside, §12), cumulative since start: the
    # requests that waited, how long, and how many of them it deferred. The
    # wait happens BEFORE a gate, so the gate lines above never showed it.
    stood = dispatch.stood_aside()
    if stood:
        db.log_event(con, "info", "sched", "stood aside for a person's query (since start) — "
                     + "; ".join(f"{p or '(unnamed)'}: {s['waits']} requests, {s['seconds']:.1f}s"
                                 + (f", {s['deferred']} deferred" if s["deferred"] else "")
                                 for p, s in stood.items()))


def _control_state_for_beat(node_con) -> str | None:
    """The node state the stats beat may act on — from state/node.sqlite,
    where the main loop reads it too (app/store/node_state.py) — or None when
    there is no main loop to agree with.

    ONE SOURCE, NOT TWO. The beat once read `load_all()[0]` while the main
    loop read its FILTERED `all_collections[0]`. When they differed, the
    beat's collection had no worker_state, which reads 'paused', so the
    beat set `_paused` every 10 s while the main loop cleared it and
    re-armed the fetch every round: a fetch stopped and restarted per beat,
    each with a full listing (the second review, 2026-09-13). The node
    store removed the choice of collection altogether.

    None without a main loop is not only defensive: `test_stats.py` runs a
    real `_stats_publisher` with no main loop against a fresh config, whose
    state defaults to 'paused'. The beat set `_paused`, nothing cleared it,
    and five pipeline-thread tests later in the suite idled until timeout.
    """
    if not worker_shared._main_loop_live.is_set():
        return None
    try:
        return node_state.worker_state(node_con)
    except Exception:   # noqa: BLE001 — telemetry must never decide by raising
        return None


def _note_pause_from_state(state: str) -> None:
    """Set `_paused` if the node's state says so, and NEVER clear it — see
    the comment at the call in `_stats_publisher`. Stopping late is the
    bug; resuming a round late is harmless, so this can only ever make the
    stop prompter, never make the node do work it was told not to."""
    if not fetch_switches.mode_fetches(state):           # paused, seed-only
        worker_shared._paused.set()


#: the manifests whose run this process has settled for search (keyed by path)
_settled_for_search: set[str] = set()
SETTLE_BEAT_S = 60.0


def holds_vectors(collection) -> bool:
    lance = getattr(collection, "lance_dir", None)
    if not lance:
        return False
    if (Path(lance) / "chunks.lance").is_dir():
        return True
    from app.store import vector_parts
    return bool(vector_parts.is_split(collection) and vector_parts.values(collection))


#: how often the publisher looks for finished led parts (config.PUBLISH_BEAT_S)
PUBLISH_BEAT_S = config.PUBLISH_BEAT_S
#: the publisher's last pass per collection, for whoever asks; written by the
#: publisher thread, read by node show / the Library — a summary a pass, not telemetry per unit
_publish_state: dict[str, dict] = {}
#: the control row `publish:<collection>` in node.sqlite carries the same summary
PUBLISH_KEY = node_state.PUBLISHED_KEY
#: what the publisher said once per collection and will not repeat until it changes
_publish_said: dict[str, str] = {}


class _Until:
    """A stop that is also a deadline: `once` and `export` ask `is_set()`
    between units, so a pass yields at its budget and the next beat resumes
    (CLAUDE.md: a pipeline thread never waits without a bound).

    AND THE MODE (2026-10-23): `still()` says whether the work may go on —
    the node's mode still embeds, the collection is not paused. The beat
    asked it once, at its start, so a pass begun before the operator's
    seed-only went on embedding into the card they had asked for (München:
    the publisher pinned and embedded with pubmed's encoder at 13:03, the
    node seed-only since 12:25). Asked at most every STILL_S."""

    STILL_S = 5.0

    def __init__(self, deadline: float, stop: threading.Event,
                 still: Callable[[], bool] | None = None):
        self.deadline, self.stop, self.still = deadline, stop, still
        self._asked, self._ok = 0.0, True

    def is_set(self) -> bool:
        if self.stop.is_set() or time.monotonic() >= self.deadline:
            return True
        if self.still is not None and time.monotonic() - self._asked >= self.STILL_S:
            self._asked = time.monotonic()
            try:
                self._ok = bool(self.still())
            except Exception:   # noqa: BLE001 — unreadable: runs nothing, as everywhere
                self._ok = False
        return not self._ok


def _publish_pass(collection, codex, con, *, stop, log) -> dict:
    """One publisher pass over `collection` (app/share/contribute.py `once`,
    `build=False`): the open parts whose vectors this node holds — the
    embed stage's output under `embed = "p2p"`, and anything held before —
    bundled, through this node's own ladder, recorded in the coverage map
    and, where this node serves the collection, announced. No GPU beyond
    each bundle's sixteen challenge rows (09 §9.7)."""
    from contextlib import closing
    from app.engines import encoder_use
    from app.store import identity
    from app.bundles import keys as node_keys
    from app.share import contribute, coverage as cov, peers
    root = collections_mod.louise_root() / "collections"
    key = node_keys.load_signing_key()
    own = identity.own()
    recipe = collections_mod.recipe_for(collection)
    # the encoder is pinned while the pass embeds and restored when it ends
    # (app/engines/model_pins.py); a `worker ` holder, so a killed worker's is dropped at boot
    holder = f"{model_pins.WORKER}publisher {collection.name}"
    embed, _before_write = encoder_use.callables(codex, recipe, root=root, name=collection.name, stop=stop,
                                                 holder=holder, log=log)
    now = time.time()
    # 04 §4.2: announced only where it is served — the file shares and the mode seeds
    from app.share import precision as precision_mod
    serving = precision_mod.shares(collection) and \
        node_state.runs(node_state.worker_state(), node_state.SEED)
    # A FROZEN collection bundles only its parts still current upstream (04
    # §4.3, §4.5, amended 2026-11-07): judged against the newest snapshot it
    # has read (app/share/frozen.py); not frozen, nothing is filtered
    from app.hold import collection as col
    from app.share import frozen as frozen_mod, seeder
    aligned = frozen_mod.alignment_for(root, collection,
                                       seeder.current_snapshot(col.shard_dir_of(root, collection.name)))
    with closing(peers.connect()) as node_con:
        live = cov.live_peers(codex, node_con, now=now, own_key=own,
                              own_benchmarks=cov.own_benchmarks(root, collection.name, codex, own))
        try:
            return contribute.once(
                root, collection.name, codex, key=key, own_key=own, embed=embed,
                vectors_for=lambda ids: embeddings.vectors_by_chunk_id(ids, collection=collection),
                held_books=lambda ids: embeddings.books_with_vectors(ids, collection=collection),
                write=None, live=live, con=con, node_con=node_con, now=now, stop=stop, log=log,
                batch=config.EMBED_SLICE_CHUNKS, serving=serving, collection=collection, build=False,
                parts=aligned.shard if aligned is not None else None)
        finally:
            encoder_use.release(holder)


def _publisher_beat(budget_s: float | None = None) -> dict[str, dict]:
    """One beat of the publisher: every SHARED public collection this worker
    runs (holds the lock of), where the mode embeds, gets a pass bounded by
    `budget_s`. Shared, not "p2p": `share` says what the node makes
    available — every embedding it holds, as bundles, whatever `embed`
    says (07 §7.8; a node whose embed is off still bundles what an archive
    or an earlier run gave it) — and `p2p` only adds the build, which is the
    embed stage's. So the parts a night under p2p finished at 05:58 leave
    at 06:00 under on-demand, not at the next night's flip (the node's
    choice, 2026-10-19). Returns the passes made, by collection. Never
    raises; a refusal or a deferral is said once per collection."""
    from contextlib import closing
    from app.store import at_work
    from app.hold import embedder as emb
    from app.share import contribute, counting
    budget_s = config.PUBLISH_BUDGET_S if budget_s is None else budget_s
    done: dict[str, dict] = {}
    try:
        mode = node_state.worker_state()
        if not node_state.runs(mode, node_state.EMBED):
            return done
        collections = collections_mod.load_all()
        paused = node_state.paused_collections()
    except Exception:   # noqa: BLE001 — the next beat
        return done
    for c in collections:
        if worker_shared._stop.is_set():
            break
        # the operator has not paused it (whether the node runs it — its lock
        # held here — is asked below, by the unit, after it is registered)
        if c.name in paused or c.name not in worker_shared._locks:
            continue
        codex = getattr(c, "codex", None)
        if codex is None or getattr(codex, "privacy", "public") != "public":
            continue
        from app.share import precision as precision_mod
        if not precision_mod.shares(c):
            continue                         # 04 §4.2: nothing leaves a node that does not serve it,
            #                                  nor one whose space is below half precision (2026-12-06)
        # A UNIT INTO A COLLECTION THE NODE RUNS (app/store/at_work.py `unit`): the lock
        # was asked above, once; a pass lasts up to its budget, and the
        # retirement waited for nothing of this thread — the lock went while
        # the pass bundled. Registered, THEN asked
        with at_work.unit(c.name, "its publish pass") as mine:
            if not mine:
                continue
            con = None
            try:
                con = db.connect(c)

                def say(m: str, _con=con) -> None:
                    db.log_event(_con, "info", "share", m[:500])
                def still(_name=c.name) -> bool:
                    return (node_state.runs(node_state.worker_state(), node_state.EMBED)
                            and _name not in node_state.paused_collections()
                            and at_work.held(_name))       # its retirement ends the pass at its next ask
                out = _publish_pass(c, codex, con, stop=_Until(time.monotonic() + budget_s, worker_shared._stop, still),
                                    log=say)
                _publish_state[c.name] = {
                    "at": time.time(), "snapshot": out.get("snapshot_id"), "peers": out.get("peers"),
                    "probed": out.get("probed", 0), "bundled": len(out.get("held", [])),
                    "awaiting": len(out.get("awaiting", [])), "left_to_fetch": len(out.get("left_to_fetch", [])),
                    "accepted": len(out.get("accepted", [])), "refused": len(out.get("refused", [])),
                    "announced": out.get("events", 0), "interrupted": bool(out.get("interrupted"))}
                # the last pass, for `node show` in another process (app/node/node_show.py):
                # a summary a pass, in the node's store
                try:
                    with closing(node_state.connect()) as ncon:
                        db.set_control(ncon, f"{PUBLISH_KEY}{c.name}", json.dumps(_publish_state[c.name], sort_keys=True))
                except Exception:   # noqa: BLE001 — telemetry
                    pass
                _publish_said.pop(c.name, None)
                done[c.name] = out
                if out.get("bundles") or out.get("refused"):
                    say(f"[{c.name}] publish: {len(out['held'])} part(s) bundled from vectors held here, "
                        f"{len(out['accepted'])} accepted, {out['events']} announced, {len(out['refused'])} refused; "
                        f"{len(out['awaiting'])} led part(s) await the embed stage, "
                        f"{len(out['left_to_fetch'])} left to the fetch"
                        + (" — interrupted at the budget, resumes next beat" if out.get("interrupted") else ""))
            except (contribute.ContributeRefused, emb.GateDeferred, counting.CoverageUnknown) as e:
                if _publish_said.get(c.name) != str(e) and con is not None:
                    _publish_said[c.name] = str(e)
                    db.log_event(con, "info", "share", f"[{c.name}] publish: not this beat — {e}"[:500])
            except Exception as e:   # noqa: BLE001 — one collection, not the thread
                why = f"{type(e).__name__}: {e}"
                if _publish_said.get(c.name) != why:
                    _publish_said[c.name] = why
                    worker_shared._node_line("publish")(f"{c.name}: pass failed: {why}")
            finally:
                if con is not None:
                    con.close()
    return done


def _publisher() -> None:
    """07 §7.8 "all p2p": "embeds the parts rendezvous gives this node, with
    the cascade, and publishes as it goes". The embed stage does the first
    (`_backfill_rows` under "p2p", app/share/leading.py); this thread does
    the second, for every SHARED collection whatever its embed mode: every
    PUBLISH_BEAT_S, where the mode embeds, the open parts whose vectors
    this node holds are bundled and announced (`_publish_pass`), one
    collection at a time, each pass bounded by PUBLISH_BUDGET_S and
    resumable. Its own thread: a pass reads parts and
    hashes bundles for minutes, and would idle a pipeline thread or the
    GPU loop (scheduling.md §1). Until 2026-10-19 publishing was the
    `share contribute` command's alone, which needs the collection's
    writer lock — the lock this worker holds for as long as it runs the
    collection — so a node could publish only with the collection paused."""
    while not worker_shared._stop.wait(PUBLISH_BEAT_S):
        try:
            _publisher_beat()
        except Exception:   # noqa: BLE001 — never the thread
            pass


#: paused collections whose kept statements this process re-checked for search
_rechecked_paused: dict[str, dict[str, str]] = {}


def _settle_runs_for_search() -> None:
    """03 §3.3: a kept statement is re-checked once per process before the
    vector leg relies on it, and the re-check ran only inside the embed
    path. A collection that holds vectors and does not embed here — every
    peer that imports bundles and spends nothing on embedding — never had
    it, and its vector leg was withheld for the life of the process (the
    node, after taking in the second peer's bundles, 2026-10-07). This
    thread settles the run of every version-3 collection holding vectors
    once, through the same `embed_allowed` the embed path calls (cached,
    locked, logged; never raises), and retries a deferral at its next beat.
    Its own thread: a re-check embeds sixteen texts, and a new run the
    whole set."""
    from app.store import at_work
    from app.engines import run_check
    while not worker_shared._stop.wait(SETTLE_BEAT_S):
        try:
            collections = collections_mod.load_all()
        except Exception:   # noqa: BLE001 — the next beat
            continue
        # the pins of embed stages past their idle boundary, back to their
        # state before; what dead holders left; a failed restore, retried
        # (app/engines/model_pins.py)
        try:
            worker_shared._release_idle_pins()
            with worker_shared._pins_lock:
                live = set(worker_shared._pins)
            model_pins.reconcile(live=live, own_idle_s=room_timings.get("embed_pin_idle_s"))
        except Exception:   # noqa: BLE001 — never the thread
            pass
        # and each beat, the embedders no held collection names (a removal
        # made while the worker was down, a model loaded by hand)
        try:
            gone = _sweep_unheld_embedders(collections)
            if gone:
                worker_shared._node_line("control")(f"embedder(s) {', '.join(gone)} unloaded: named by no "
                                      f"held collection")
        except Exception:   # noqa: BLE001 — never the thread
            pass
        # A SETTLE SERVES SEARCH, so it runs in every mode but the node's
        # PAUSE — `node pause` or seed-only, the modes that fetch nothing
        # (`_looks_held`, 16138515): there the encoder is not loaded for it
        # (operator, 2026-10-23: the node suspended because the operator
        # needs the GPU). Download only is QUERY MODE's run mode
        # (app/store/node_mode.py QUERY_RUN): held to EMBED here, as it was, no
        # start re-checked a kept statement there, and the web withheld
        # every vector leg for the whole of query mode (the node, 2026-12-09
        # 19:47Z, deploy 656832ab: pubmed and wikidata on the text leg alone).
        # Nor for a collection the node has paused.
        # The vector leg of an unsettled collection waits; search answers
        # from its other legs meanwhile. The node's MODE alone, not the
        # profile's: a settle serves searches, and a profile never limits a
        # query (decision 6) — a worker restarted in a quiet window would
        # otherwise answer without its vector leg until the window ended.
        try:
            settles = node_state.mode_runs(node_state.worker_state(), node_state.FETCH)
            paused = node_state.paused_collections()
        except Exception:   # noqa: BLE001 — unreadable: runs nothing, as everywhere
            settles, paused = False, set()
        if not settles:
            continue
        for c in collections:
            if worker_shared._stop.is_set():
                return
            key = str(getattr(c, "manifest_path", c.name))
            if not run_check.applies(c) or not holds_vectors(c):
                continue
            if c.name in paused or not at_work.held(c.name):
                # PAUSED, STILL SEARCHED: its kept statements re-checked read
                # only, nothing gated or written (`run_check.recheck_paused`);
                # once per process, a deferral asked again at the next beat.
                # AND ONE A `hold` COMMAND HOLDS (not paused: the worker stood
                # aside for its write lock, 07 §7.7): the same read-only
                # look, its lock never asked for — it was settled here, written
                # under the command's lock (2026-12-19)
                # A VERDICT, held or not, once per process and run heard; a
                # DEFERRAL (raised: the encoder away, the re-check
                # inconclusive) asked again at the next beat
                if run_check.paused_verdict_due(c, _rechecked_paused.get(key)):
                    try:
                        _rechecked_paused[key] = run_check.recheck_paused(
                            c, stop=worker_shared._stop.is_set,
                            log=lambda m, n=c.name: worker_shared._node_line("control")(f"{n}: {m}"),
                            because=("the collection is paused" if c.name in paused
                                     else "a command holds the collection"))
                    except Exception:   # noqa: BLE001 — a deferral: the next beat
                        pass
                continue
            if key in _settled_for_search:
                # SETTLED ONCE, AND STILL HELD TO THE RUNS HEARD SINCE (the seventh
                # read, run): with embed producers — the node's setting — the
                # round's `_settle_the_run` never runs, so a run a question heard
                # first, or a look that did not settle, was never looked at again
                # for a collection with nothing to embed (one on `off`). Looked
                # at here when its verdict is outdated or its gate test OPEN: a
                # dictionary lookup each beat otherwise, no connection opened
                if not _settle_wanted(c):
                    continue
                # A UNIT INTO A COLLECTION THE NODE RUNS (app/store/at_work.py `unit`,
                # here and below): this thread asked "paused?" and nothing
                # else, so a collection a `hold` command held — not paused —
                # was settled under that command's lock, its connection made
                # the manifest of one being made, and the retirement waited
                # for nothing of this thread. Registered, THEN asked
                with at_work.unit(c.name, "its run's settling") as mine:
                    if not mine:
                        continue
                    con = None
                    try:
                        con = db.connect(c)
                        _settle_the_run(con, c)
                    except Exception:   # noqa: BLE001 — one collection, not the thread
                        pass
                    finally:
                        if con is not None:
                            con.close()
                continue
            if _endpoint_busy_holds(c):
                continue            # held as busy by the embed stage: asked when the hold ends
            with at_work.unit(c.name, "its run's settling") as mine:
                if not mine:
                    continue
                con = None
                try:
                    con = db.connect(c)
                    if run_check.embed_allowed(con, c, stop=lambda n=c.name: worker_shared._stop.is_set() or not at_work.held(n)):
                        _settled_for_search.add(key)
                        # the settle loaded the embedder: a collection on `off`
                        # does not preload it, and it stays until LocalAI needs
                        # the space (2026-11-08: nothing unloaded for being idle)
                        _release_embedder(c, con, reason="the start-up run check")
                except Exception:   # noqa: BLE001 — one collection, not the thread
                    pass
                finally:
                    if con is not None:
                        con.close()


def _served_now(collections) -> list:
    """The collections the worker serves, of `collections`: those its boot
    check did not refuse (the live set `_publish_collections` keeps) and
    `node pause <collection>` has not paused."""
    with worker_shared._live_lock:
        live = set(worker_shared._live_collections)
    try:
        paused = node_state.paused_collections()
    except Exception:   # noqa: BLE001 — unreadable: none known paused
        paused = set()
    return [c for c in collections if (not live or c.name in live) and c.name not in paused]


def _resident_keeper() -> None:
    """THE RESIDENT SET, preloaded (app/engines/resident.py; a trial, operator
    2026-11-08: "keep every model Ask uses resident on the card"; preloaded,
    not pinned: the reclaimer evicts the least-recently-used model when
    space is claimed; within the budget the set fits under the reclaimer's
    line with a measured working margin, amended 2026-11-08). One beat at
    once — a booted worker loads what the set lacks — and every
    SETTLE_BEAT_S after, on its own thread: a run check on the settle
    thread can embed a whole set for minutes, and an
    evicted model is loaded again within a beat of the card having room
    for it. The loads it starts run on a thread of their own, one at a time
    (`resident._warm_all`). Each collection's embed mode is read as
    `_release_embedder` reads it — the Library's override, else the file —
    over this thread's own manifest connections, keyed by path (SQLite is
    thread-affine; caches key on physical identity). A stopping worker
    forgets the set, so a load behind its last beat makes no other; it
    pins nothing, so there is nothing to give back."""
    cons: dict[str, object] = {}

    def embed_mode(c) -> str:
        key = str(c.manifest_path)
        con = cons.get(key)
        if con is None:
            try:
                con = cons[key] = db.connect(c, make=False)    # a reader: it makes no manifest
            except Exception:   # noqa: BLE001 — the file's word then
                return _effective_embed_mode(c)
        return _effective_embed_mode(c, con)
    try:
        while not worker_shared._stop.is_set():
            try:
                collections = collections_mod.load_all()
                # a handle is to the FILE it opened: one whose collection left,
                # or whose manifest was made again at its path, is closed
                # (`db.stale`, 2026-12-19) and opened when next asked
                paths = {str(c.manifest_path): c for c in collections}
                for stale in [k for k, kept in cons.items() if k not in paths or db.stale(kept, paths[k])]:
                    try:
                        cons.pop(stale).close()
                    except Exception:   # noqa: BLE001
                        cons.pop(stale, None)
                resident.beat(_served_now(collections), embed_mode=embed_mode, stop=worker_shared._stop.is_set)
            except Exception:   # noqa: BLE001 — never the thread; the next beat
                pass
            try:
                # a voice with no encoding under this engine and this clip is
                # pinged once, off this thread (app/ask/voice_ping.py)
                from app.ask import voice_ping
                voice_ping.beat(preloads=resident.preloads()[0], question=resident._question_now,
                                stop=worker_shared._stop.is_set, say=model_pins.node_event)
            except Exception:   # noqa: BLE001 — never the thread; the next beat
                pass
            if worker_shared._stop.wait(SETTLE_BEAT_S):
                break
    finally:
        try:
            resident.clear()
        except Exception:   # noqa: BLE001 — the process ends anyway
            pass
        for con in cons.values():
            try:
                con.close()
            except Exception:   # noqa: BLE001
                pass


def _gossip_beat(collections, con) -> None:
    """04 §4.2: this node's digest once an hour to its neighbours and the
    peer list — and at once to one not yet sent to; events received
    forwarded once (9c); every byte drawn from the UP bucket first, and a
    stop ends the round. `con` is None when the node holds nothing: the
    line goes to stdout alone (there is no event table to keep it in)."""
    def log(m: str) -> None:
        if con is not None:
            db.log_event(con, "info", "share", m[:500])
        else:
            print(f"{time.strftime('%H:%M:%S')} [node info:share] {m[:500]}", flush=True)
    try:
        from app.share import gossip as share_gossip
        share_gossip.beat(collections, stop=worker_shared._stop, log=log)
    except Exception:   # noqa: BLE001 — telemetry must never kill the worker
        pass


def _stats_publisher() -> None:
    from app.acquire import seeding
    con = None          # state/node.sqlite (`db.control`) — this thread's own
    node_con = None     # state/node.sqlite — this thread's own (SQLite is thread-affine)
    seed_cons: dict[str, object] = {}
    while not worker_shared._stop.wait(STATS_PUBLISH_INTERVAL_S):
        try:
            collections = collections_mod.load_all()
            # Evict BEFORE the empty guard: this thread keeps its own
            # connection map, so a retired collection's write-capable
            # handle (and its -wal/-shm) stayed open until the process
            # exited — on a manifest the node had stopped touching and, on
            # this deployment, was about to delete.
            # ...and a handle kept by NAME outlived the manifest it opened: a
            # collection forgotten and made again under the name, or one whose
            # manifest a carry replaced, was seeded from the file that left.
            # `db.keep_open` (2026-12-19): closed where the collection left or
            # its file is another; opened where a manifest is there — NEVER
            # MADE here: a paused collection with no manifest yet
            # (`_unborn_paused`), one a maker holds, one forgotten since the
            # list was read are not seeded this beat, and none of them ends
            # the beat of the others. The main loop makes a manifest, after
            # asking who holds the collection (`_sync_collections`)
            db.keep_open(seed_cons, collections)
            if not collections:
                # A NODE THAT HOLDS NOTHING STILL SPEAKS: its digest is how a
                # peer learns it exists and where to send its own (04 §4.2).
                # The second peer, fresh, stayed silent here (2026-10-07):
                # nobody heard of it, so nobody's digest named it a swarm.
                _gossip_beat([], None)
                continue
            if con is None:                   # the node's telemetry: state/node.sqlite
                con = db.control()
            db.publish_worker_stats(con, stats.recorder().snapshot())
            # pinned now, left pinned, failed calls (app/engines/model_pins.py)
            db.publish_model_pins(con, model_pins.counters())
            # an encoder that answers nobody, for the card (docs/notes/backend-recovery.md R4)
            from app.engines import encoder_silence
            encoder_silence.publish(con)
            # SEEDING lives on this thread: it is telemetry-shaped work
            # (start published torrents, gate on the worker state, credit
            # uploaded bytes to the UP bucket, publish the table) and the
            # pipeline threads never touch it — per-collection connections
            # are this thread's own (SQLite is thread-affine), opened above.
            if node_con is None:
                node_con = node_state.connect()
            # A PAUSE IS SEEN WITHIN ONE BEAT, not one main-loop round. The
            # main loop sets `_paused` once per round, and nothing inside a
            # round checks it — an embed stream runs 120 s, a bundle inbox
            # import is unbounded, a local genesis pass holds ~300 s — so a
            # fetch kept downloading for minutes after the operator clicked
            # seed-only (at the incident's 4.4 MB/s, ~1.3 GB per 5 minutes).
            #
            # SET ONLY, NEVER CLEAR. Stopping late is the bug; resuming a
            # round late is harmless. So the main loop stays the sole owner
            # of the resume path — clearing `_paused` and re-arming the
            # fetches a pause aborted — and this thread only makes the stop
            # prompt. It can never make the node do work it was told not to.
            #
            # From state/node.sqlite, where the main loop reads it too
            # (`_control_state_for_beat`) — and so does the seeder's gate
            # below, which used to read `load_all()[0]`'s manifest and so
            # obeyed the Library while the main loop, reading its filtered
            # first collection, did not.
            beat_state = _control_state_for_beat(node_con)
            if beat_state is not None:
                _note_pause_from_state(beat_state)
            try:
                # 04 §4.3: the members of every shared collection's current
                # snapshot, published to the seeder below and announced (9b)
                from app.acquire import transport_torrent as _tt
                from app.share import gossip as share_gossip, seeder as share_seeder
                share_seeder.sync(collections, seed_cons, con,
                                  node_state.worker_state(node_con),
                                  session=_tt.get_session() if _tt._session is not None else None,
                                  port=share_gossip.own_port(),     # [node] address's, as peers reach it
                                  peer_port=share_gossip.peer_port(),   # the swarm's, for its key
                                  log=lambda m: db.log_event(con, "info", "share", m[:500]))
            except Exception:   # noqa: BLE001 — telemetry must never kill the worker
                pass
            _gossip_beat(collections, con)
            seeding.tick(collections, seed_cons, con,
                         node_state.worker_state(node_con))
            db.publish_worker_rates(con, get_manager().rates())
            # `collections`, not `all_collections`: that name is not bound
            # here, so this raised NameError every beat, the except below
            # swallowed it, and the fair-share lines never reached the log
            _read_engine_counts(con)
            _log_shares(con, [c.manifest_path for c in collections])
            # an idle parse pool gives its memory back (app/engines/parallel.py
            # release_idle; München 2026-10-28: 10.8 GiB held through a pause)
            released = parallel.release_idle(config.PARSE_IDLE_RELEASE_S)
            if released:
                db.log_event(con, "info", "sched",
                             f"parse pool released: {released} children idle "
                             f"{config.PARSE_IDLE_RELEASE_S:.0f} s; the next parse starts a fresh pool")
        except Exception:   # noqa: BLE001 — telemetry must never kill the worker
            pass
    for c_con in seed_cons.values():
        c_con.close()
    if con is not None:
        con.close()
    if node_con is not None:
        node_con.close()
