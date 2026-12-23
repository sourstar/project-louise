"""THE MODELS A MODE OF USE KEEPS LOADED (invariant 10; `node mode`, 07 §7.8):
the runner that brings the node to its mode's chat model and encoders, the
model pass it starts for the collections that read, and what each says."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any
from app.engines import collections as collections_mod, model_load, resident
from app.store import config, db, node_state
from app.rage import dispatch
from app.transfer.manager import get_manager
from app.node import worker_shared
from app.engines import room_timings


_read_landed: dict[str, float] = {}       # name -> time the newest reading landed


def _reading_landed(name: str) -> None:
    with worker_shared._scan_owed_lock:
        _read_landed[name] = time.time()


#: the pass (one, the node's), its thread, and each step-sister's producer by
#: name: (what the name holds, the describer it asks, the producer)
_model_pass = None
_model_pass_thread: threading.Thread | None = None
_readers: dict[str, tuple[tuple[str, str, str], Any]] = {}
#: what each flow last said (`_say_read`)
_read_said: dict[str, str | None] = {}
_read_logs: dict[str, Any] = {}


def _read_log(collection):
    """The reader's log line on its collection (`db.log_event`, stage `read`):
    one connection, opened on first use by the pass, shared with its prepare
    thread under a lock."""
    lock = threading.Lock()
    held: dict[str, Any] = {}

    def log(level: str, msg: str) -> None:
        with lock:
            con = held.get("con")
            if con is None:
                try:
                    con = held["con"] = db.connect(collection, shared=True)
                except Exception as e:   # noqa: BLE001 — the line still goes out
                    print(f"[{collection.name} {level}:read] {msg} (log store: {e})", flush=True)
                    return
            db.log_event(con, level, "read", msg[:1500])
    return log


def _say_read(name: str, why: str | None) -> None:
    """A flow's reason to stand aside, said ONCE per change (and its end)."""
    if _read_said.get(name) == why:
        return
    was = _read_said.get(name)
    _read_said[name] = why
    log = _read_logs.get(name)
    if log is None:
        print(f"{time.strftime('%H:%M:%S')} [node info:read] {name}: {why}", flush=True)
        return
    if why is not None:
        log("info", f"reader idle: {why}")
    elif was is not None:
        log("info", "reader reads again")


def _reader_stands_down(collection) -> str | None:
    """What holds a step-sister's reading beside the mode rule (the producer's
    own): the run mode — paused and seed-only run nothing; query mode's
    acquire-only reads, as its chat model is resident there (§3) — the node
    profile's quiet hours, and her licence (invariant 9)."""
    from app.engines import licensing
    try:
        state = node_state.worker_state()
    except Exception:   # noqa: BLE001 — an unreadable state runs nothing
        return "the node's run mode could not be read"
    if state not in ("running", "acquire-only"):
        return f"the node's run mode is {state}: no figure is read"
    if not node_state.profile_runs(node_state.EMBED):
        return "the node profile in force holds model work now"
    try:
        if licensing.state_for(collection) == licensing.MISSING:
            return "her licence terms are not acknowledged (invariant 9)"
    except Exception as e:   # noqa: BLE001 — fail closed
        return f"her licence state cannot be judged ({type(e).__name__}: {e})"
    # EMBED OFF DESCRIBES NOTHING, its read gate included (db.model_work_off,
    # the one rule for every model path of a collection)
    off = db.model_work_off(collection)
    if off:
        return f"{off} — no image is described"
    return None


def _mode_chats() -> tuple[str, dict[str, str]]:
    """The node's mode of use, and each mode's chat model (`[models]`)."""
    from app.store import node_mode
    return node_mode.current(), {m: config.chat_model_for(m) for m in node_mode.MODES}


def _sync_model_pass(collections) -> None:
    """Offer the pass a READ PRODUCER per step-sister the node runs now (a
    paused or unlocked one is not in `collections`, so it leaves the pass),
    and start the pass's thread at the first. No I/O here: the pass resolves
    each producer's card group on its own thread."""
    global _model_pass, _model_pass_thread
    from app.hold import codex as cx, model_pass, read_stage
    steps = [c for c in collections if c.plugin == cx.STEP_PLUGIN]
    if not steps and _model_pass is None:
        return
    describer = config.image_to_text_model() or ""
    server = config.CHAT_URL.removesuffix("/v1")
    root = collections_mod.louise_root() / "collections"
    live: dict[str, tuple[tuple[str, str, str], Any]] = {}
    for c in steps:
        if not describer:
            _say_read(c.name, "no describer is named (platform.toml [models] image_to_text): "
                              "no figure is read")
            continue
        key = (worker_shared._identity(c), describer, server)
        held = _readers.get(c.name)
        if held is None or held[0] != key:
            _read_logs[c.name] = _read_log(c)
            held = (key, read_stage.ReadProducer(
                root, c.name, corpus_root=Path(c.corpus_dir), server=server, model=describer,
                vega_url=config.VEGA_URL, mode_chat=_mode_chats,
                stands_down=lambda c=c: _reader_stands_down(c), log=_read_logs[c.name],
                question=dispatch.question_held, stop=worker_shared._stop.is_set,
                landed=lambda n=c.name: _reading_landed(n), quiet=dispatch.question_quiet_s))
        live[c.name] = held
    _readers.clear()
    _readers.update(live)
    if _model_pass is None:
        from app.store import at_work
        _model_pass = model_pass.Pass(question=dispatch.question_held, stop=worker_shared._stop.is_set,
                                      say=_say_read,
                                      door=lambda n: at_work.unit(n, "its figures' reading"),
                                      runs=at_work.held)
    _model_pass.offer([p for _, p in live.values()])
    if live and (_model_pass_thread is None or not _model_pass_thread.is_alive()):
        _model_pass_thread = threading.Thread(target=_model_pass.run, kwargs={"sleep": worker_shared._stop.wait},
                                              name="model-pass", daemon=True)
        _model_pass_thread.start()


#: (the node's mode of use, its budget) as the worker last acted on them
_node_mode_seen: list = [None, None]
#: how long a switch waits for an answer in flight before it unloads the chat
#: model that answer is using
MODE_ANSWER_WAIT_S = 120.0
#: how long a switch waits for the room of the mode's chat model, and how often
#: it asks again (`_mode_models`). Into a mode that does not embed, the old
#: mode's idle pins go at once and a batch's as it ends; into one that embeds
#: they go by themselves, PIN_IDLE_S after their last batch and at the next
#: settle beat (60 s): the wait covers that, plus a batch (the second read of
#: 2026-11-26: at 120 s it gave up before the pins it waited for went)
MODE_ROOM_WAIT_S = room_timings.get("embed_pin_idle_s") + 60.0 + 60.0

MODE_ROOM_POLL_S = 5.0
#: how often a switch checks the condition it waits on — a call running, a
#: load of the old model in flight (operator, 2026-12-20: "any useless idle
#: time must be removed", and the 0.25 s check agreed in his session;
#: docs/notes/voice-first.md §11, W1). Each check is a read of the claim rows
#: in state/node.sqlite, or of this process's loads: microseconds. The room
#: itself is asked again at MODE_ROOM_POLL_S at most, since every ask reads
#: LocalAI's /system. So 5 s is now the pace of making room, not of noticing
#: that a call has ended. Standard not adopted: SQLite has no cross-process
#: notify; a Unix socket from the web process would push a call's end, not
#: worth its code for a quarter second a switch.
MODE_WAKE_S = 0.25


def _rate_said(bps: int | None) -> str:
    return "unlimited" if bps is None else f"{bps / 1_000_000:.1f} MB/s"


def _apply_node_mode(node_con, *, manager=None, start=None) -> str:
    """The node's MODE OF USE (embed or chat, app/store/node_mode.py; operator,
    2026-11-25), acted on once a round: its network budget set on the
    transfer manager (from platform.toml's `[modes]`, re-read when the file
    changed, so the page's edit needs no restart), ONE LINE when the mode or
    its budget changes and at the first read, and — at a SWITCH, never at
    a first read that finds the mode it last acted on — the chat model the
    node no longer uses unloaded and the one it does loaded, behind
    (`_mode_models`): a round never waits for a model. Returns the mode."""
    from app.store import node_mode, platform_config
    mode = node_mode.apply_budget(manager or get_manager(), node_con)
    in_force = node_mode.budget(mode, platform_config.seen())
    before, budget_before = _node_mode_seen
    if before == mode and budget_before == in_force:
        return mode
    _node_mode_seen[:] = [mode, in_force]
    if before is None:
        # THE FIRST READ OF THIS PROCESS: a switch made while the worker was
        # down (a cron job's, during a deploy) is still a switch — the store
        # remembers the mode whose chat model was last made the node's
        before = node_mode.applied(node_con)
        if before is None:
            node_mode.set_applied(node_con, mode)
        said = "read" if before in (None, mode) else f"{before} -> {mode}, switched while the worker was down"
    else:
        said = "budget changed" if before == mode else f"{before} -> {mode}"
    worker_shared._node_line("control")(
        f"node in {mode} mode ({said}): chat model {config.chat_model_for(mode)}; network budget "
        f"down {_rate_said(in_force['down'])}{'' if in_force['down_own'] else ' ([budget])'}, "
        f"up {_rate_said(in_force['up'])}{'' if in_force['up_own'] else ' ([budget])'}")
    if before is not None and before != mode:
        node_mode.forget()          # this process's own readers follow at once
        node_mode.set_applied(node_con, mode)
        (start or _start_mode_models)(before, mode)
    return mode


#: the switches started (`_start_mode_models`): a switch's thread whose number
#: is no longer the last one stops — a newer switch owns the models now
_mode_gen = [0]


def _start_mode_models(before: str, mode: str) -> None:
    _mode_gen[0] += 1
    threading.Thread(target=_mode_models, args=(before, mode), kwargs={"gen": _mode_gen[0], "expect": mode},
                     daemon=True, name="mode-models").start()


def _live_call() -> bool:
    """An interactive call RUNNING now anywhere on the node — a question's
    step, a keeper's warm, an external client's answer: the claim as written,
    which a running call refreshes to at most INTERACTIVE_CLAIM_TTL_S ahead.
    A question's linger is written further ahead, and holds no model. Never
    raises. (The reads of the mode switch, 2026-11-26: a question read off the
    claim stopped the switch for a keeper's warm and for a linger; read off
    marks of its own, it missed overlapping questions and every route outside
    the Ask page. A call running is all the switch must not stand beside.)"""
    now = time.time()
    # ANY PROCESS's row (`dispatch.claims`: one a process): with one row for
    # all, one process's end wrote 0 over another's call still running, and a
    # linger hid a call (the fifth read, run)
    return any(now < c <= now + config.INTERACTIVE_CLAIM_TTL_S + 1.0 for c in dispatch.claims())


def _keeper_loading() -> bool:
    """The keeper's loads in this process (`resident._warm_all`): they make
    their room before they take the claim, and a switch's room made beside one
    would count the card twice (the fifth read)."""
    return resident.warming()


def _cold_loading() -> bool:
    """A cold load running in this process (`model_load.loading`) — an embed
    producer's encoder warmed behind its batch, a gate's model — other than the
    chat model the switch loads itself: its bytes are not on the card's
    reading yet, and a room counted beside it would let both over the line (the
    seventh read: the switch to embed mode counted the 9B's room while the
    producers' encoders were loading)."""
    from app.engines import model_load
    chat = (model_load.server_of(config.CHAT_URL), config.CHAT_MODEL)
    return any(key != chat for key in model_load.loading())


def _busy_for_room() -> bool:
    return _live_call() or _keeper_loading() or _cold_loading()


def _mode_models(before: str, mode: str, *, wait_s: float | None = None,
                 question=None, sleep=None, room_wait_s: float | None = None,
                 clock=time.monotonic, busy=None, gen: int | None = None,
                 expect: str | None = None) -> dict:
    """A switch's models, off the round's thread: the chat model of the mode
    left is unloaded (LocalAI's `/backend/shutdown`, `model_load.unload` —
    its memory is what the switch is for), after any answer in flight has
    ended or `wait_s` has passed and any load of it has ended, and the chat
    model of the mode entered — never in embed mode (2026-12-17), where it loads at
    the first question — is loaded (`llm.warm`) once its room is made
    from the models used least recently — asked again until it is, within
    `room_wait_s`, never beside a call running (`busy`), never sent into a
    card that cannot hold it. A newer switch (`gen`) or a store no longer on
    the mode the round read (`expect`) ends it. Where both modes name one
    model nothing is unloaded. Never raises: a model that does not load is
    said, and loads at its first question as it always did."""
    wait_s = room_timings.get("mode_answer_wait_s") if wait_s is None else wait_s
    room_wait_s = room_timings.get("mode_room_wait_s") if room_wait_s is None else room_wait_s
    from app.engines import llm, model_evict
    from app.store import node_mode
    log = worker_shared._node_line("models")
    old, new = config.chat_model_for(before), config.chat_model_for(mode)
    out = {"old": old, "new": new, "unloaded": False, "loaded": False}
    if old == new:
        log(f"{mode} mode: both modes name {new}: nothing unloaded "
            f"(set [models] chat_large and chat_small on the System page)")
        return out
    # AN ANSWER IN FLIGHT holds a refreshed claim (`dispatch.call`); a linger
    # holds no model, and waited for it cost every switch within five minutes
    # of a question its whole 120 s (the fifth read)
    question = question or _live_call
    busy = busy or _busy_for_room
    sleep = sleep or worker_shared._stop.wait
    server = model_load.server_of(config.CHAT_URL)

    def newer() -> bool:
        return gen is not None and _mode_gen[0] != gen

    def stale() -> str | None:
        """A SWITCH BACK (the second and third reads, run: a switch back during
        the answer's wait unloaded the chat model the node had gone back to;
        one before this thread first read the store loaded the wrong one): a
        newer switch's thread, or the store not on the mode the round read.
        The store is read where a step is about to be taken, not at each poll:
        a misread there would end the switch for good."""
        if newer():
            return "a newer switch owns the models"
        if expect is not None:
            now_mode = node_mode.current()
            if now_mode != expect:
                node_mode.forget()          # read once more: a misread is not a switch back
                now_mode = node_mode.current()
            if now_mode != expect:
                return f"the node switched again (now {now_mode}, chat model {config.chat_model_for(now_mode)})"
        return None

    def said(what: str) -> dict:
        log(f"{mode} mode: {old} {'unloaded' if out['unloaded'] else 'was not unloaded'}; {new} not loaded "
            f"by the switch — {what}")
        return out
    until = time.monotonic() + wait_s
    while question() and time.monotonic() < until and not worker_shared._stop.is_set() and not newer():
        sleep(room_timings.get("mode_wake_s"))
    # A LOAD OF THE OLD MODEL STILL RUNNING (an earlier switch's, the keeper's):
    # unloaded now, `unload` finds it not listed and does nothing, and its load
    # then ends on a card the new model shares (the fourth read, run: both chat
    # models resident in embed mode). Waited for, within its load bound
    loading = clock() + model_load.load_timeout_s(old)
    while model_load.in_flight(server, old) and clock() < loading and not worker_shared._stop.is_set() and not newer():
        sleep(room_timings.get("mode_wake_s"))
    try:
        # what it holds NOW (a model at rest holds far under its largest); its
        # largest only where it was not read
        now_held = (model_load.held_sizes(server, max_age_s=0.0) or {}).get(old)
        gives = (now_held[1] if now_held is not None else model_evict.need_of(config.CHAT_URL, old)) or 0
        card_before = resident._card() if gives else None
    except Exception:   # noqa: BLE001 — unread: nothing waited for
        gives, card_before = 0, None
    gone = stale()
    if gone is not None:
        log(f"{mode} mode: nothing unloaded or loaded by the switch — {gone}")
        return out
    try:
        out["unloaded"] = model_load.unload(config.CHAT_URL, old)
    except Exception as e:   # noqa: BLE001 — the runner keeps it; the load below makes its own room
        log(f"{mode} mode: {old} was not unloaded ({type(e).__name__}: {e})")
    if out["unloaded"] and card_before is not None:
        # THE DRIVER SHOWS WHAT THE STOP GAVE BACK before the room is counted
        # (the card's reading lags a process's exit): counted from a reading
        # that still holds it, the room would stop models the switch need not
        # stop. Half of what it held, within ROOM_WAIT_S
        settle = clock() + room_timings.get("room_wait_s")
        while clock() < settle and not worker_shared._stop.is_set():
            try:
                card = resident._card()
            except Exception:   # noqa: BLE001
                card = None
            if card is None or card[1] <= card_before[1] - gives // 2:
                break
            sleep(room_timings.get("room_poll_s"))
    if mode == node_mode.EMBED:
        # INTO EMBED MODE NOTHING IS LOADED (operator, 2026-12-17, verbatim: "In embed
        # mode chat related models shall not even be preloaded"; app/engines/resident.py
        # keeps to it, this switch did not until 2026-12-21): the card is the
        # embedders' and the OCR passes' ("during OCR we might not even need a chat
        # model loaded"; "It falls under the embedding kind of activity"); the small
        # chat model loads at the first question, late, and gives the card back after
        log(f"{mode} mode: {old} {'unloaded' if out['unloaded'] else 'was not unloaded'}; {new} is not "
            f"preloaded — it loads at the first question")
        return out
    # THE ROOM FIRST, AND WAITED FOR (München, 2026-11-26, the switch to query
    # mode at 10:44:41Z): the room for the 35B was asked while the embed mode's
    # batches still pinned their encoders — "10,172 MiB over the line", nothing
    # could give way, nothing said so — and the load went into the full card and
    # died for device memory 75.2 s later; the first question waited behind it
    # and the reload (48.9 s to its first word). Asked again until the room is
    # there, bounded — made for the operator's own switch whatever the run mode
    # (`make_room_for`: paused and seed-only make none for a preload, the fourth
    # read) — and never beside a call running: a question's load ahead makes its
    # own room, and one made beside it could unload what it just loaded. A load
    # in flight or the model there already: nothing to make
    room = None
    waited_busy = False
    until = clock() + room_wait_s
    while not worker_shared._stop.is_set() and not newer():
        if not resident.node_embeds():
            # INTO A MODE THAT DOES NOT EMBED the old mode's pins hold nothing
            # back: the idle ones go now, a batch's as it ends (RULE 1) — not
            # PIN_IDLE_S and a beat later. Read at each ask (unread: embedding)
            try:
                worker_shared._release_idle_pins(time.time() + room_timings.get("embed_pin_idle_s"))
            except Exception:   # noqa: BLE001 — they go by themselves at the beat
                pass
        try:
            ids = model_load.loaded_models(server)
            if (ids is not None and new in ids and new not in model_load.parked(server)) \
                    or model_load.in_flight(server, new):
                room, waited_busy = None, False
                break
            if busy():
                # A CALL RUNNING: no room made beside it, and none made before it
                # trusted after it — its own cold load may take what was freed,
                # and the load below goes with the cold-load hook off (the sixth
                # read, run). Asked again once nobody is beside it: still there,
                # it costs one reading of the card
                waited_busy, room = True, None
                if clock() >= until:
                    break
                sleep(room_timings.get("mode_wake_s"))
                continue
            waited_busy = False
            if room is None or room.fits is False:
                room = model_evict.make_room_for(config.CHAT_URL, new, horizon=time.time(), page=True)
        except Exception:   # noqa: BLE001 — not told: the load goes as before
            room = None
            break
        if room.fits is not False:
            # THE ROOM MADE, AND STILL NOBODY BESIDE IT right before the load (the
            # fifth read, run: a question begun while the room was made took it, and
            # the load still went): a call begun meanwhile sends it round again and
            # the room is made again after it (the sixth read: the call's own load
            # may have taken it); one still running at the bound means no load
            if busy():
                waited_busy, room = True, None
                if clock() < until:
                    sleep(room_timings.get("mode_wake_s"))
                    continue
            break
        # a refusal that unloaded or parked something has made what room it can:
        # asked again, it would stop again what the keeper loads back between asks
        if room.unloaded or room.parked or clock() >= until:
            break
        sleep(room_timings.get("mode_room_poll_s"))
    gone = None if worker_shared._stop.is_set() else stale()
    if worker_shared._stop.is_set() or gone is not None or waited_busy or (room is not None and room.fits is False):
        # NO LOAD GOES: a room made by paging on an earlier ask is not left marked
        # as paged for the first question's load (the seventh read, run)
        model_evict.room_unused(config.CHAT_URL, new)
    if worker_shared._stop.is_set():
        return out                        # the worker stops: the model loads at the first question
    if gone is not None:
        return said(gone)
    if waited_busy:
        return said(f"a call was still running on the card when the {room_wait_s:.0f} s wait ended; "
                    f"it loads at the first question")
    if room is not None and room.fits is False:
        log(f"{mode} mode: {new} not loaded now — no room on the card"
            + ("" if room.unloaded or room.parked else f" after {room_wait_s:.0f} s")
            + f" ({room.why}); it loads when there is room, or at the first question")
    else:
        try:
            if room is not None and room.fits:
                # made above: the cold-load hook does not make it again; its promise to the host ends here
                with model_evict.room_made(config.CHAT_URL, new):
                    llm.warm()
            else:
                llm.warm()                        # nothing made or told: the hook asks, as before
            # LOADED IS WHAT THE RUNNER LISTS: a load that failed (HTTP 500, out of
            # device memory) raises nothing from the warm (the fifth read, run)
            ids = model_load.loaded_models(server, 0.0)
            out["loaded"] = True if ids is None else new in ids
        except Exception as e:   # noqa: BLE001 — it loads at the first question
            log(f"{mode} mode: {new} did not load now ({type(e).__name__}: {str(e)[:200]}); "
                f"it loads at the first question")
    log(f"{mode} mode: {old} {'unloaded' if out['unloaded'] else 'was not loaded'}; "
        f"{new} {'loaded' if out['loaded'] else 'not loaded'}")
    return out
