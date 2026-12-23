"""THE GATE TWIN: a gate measures on a load of its own (operator, 2026-11-12:
"gating a collection cannot monopolize the GPU").

WHY A SECOND LOAD. The gate's passes are measured on a model nothing else
asks meanwhile: the one-text-at-a-time fingerprints, the fresh loads (the
first text after a reload) and the 300 fresh contexts the engine counts
(app/hold/embedder.py). On the shared load that meant every other
collection on the model stood aside for the whole gate — legi's, 11 minutes
on 2026-11-12, normattiva-nemo and wikidata waiting. On a second load of the
same model the gate owns its counts, its reloads and its batches, and the
corpus keeps the main load: a share of the card, never the whole model.

THE SAME RUN, BY CONSTRUCTION. The twin is the model's own LocalAI config
under another name, `<model>--gate`. A run's identity is what the wrapper
launched — the backend's tree, its args with the port a placeholder, env,
device, options and the weights (deploy/vega/vega_wrapper.py `state_run`) —
and never the config's name, so the twin states the main load's run id
(measured on the node, 2026-11-12: every field identical). The gate still
holds them to it: a twin that states another run is not measured on.

HOW IT IS MADE (RULE 2: the node determines it, nobody writes a file). The
main config is read through LocalAI's model-config API (`GET
/api/models/config-json/<model>`, as app/engines/model_pins.py reads it) and written
back under the twin's name with `POST /models/import` — a YAML body, and
JSON is YAML. It is listed at once (no reload); an unchanged twin is not
written again. The twin is unpinned and stopped after the gate (`POST
/backend/shutdown`), which gives its VRAM back (2,390 MiB for Nemotron f16).

STANDARD, WRITTEN DOWN (CLAUDE.md): this is a blue/green replica in the
serving sense — a second instance of the same artifact taking one kind of
traffic — and LocalAI's own config store is the registry. Its multi-instance
routing (one config, several backends) would replace the alias once LocalAI
routes a request to a chosen instance.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from . import httpc
from . import room_timings

SUFFIX = "--gate"
#: one call's bound: the model server answers its config in milliseconds
CALL_TIMEOUT_S = 15.0
#: keys of a config that are the server's bookkeeping, not the load
_NOT_THE_LOAD = ("name", "pinned")


class TwinUnavailable(Exception):
    """No twin can be had: the reason, in words."""


def name_of(model: str) -> str:
    return f"{model}{SUFFIX}"


def is_twin(model: str | None) -> bool:
    return bool(model) and str(model).endswith(SUFFIX)


def _config(server: str, model: str) -> dict[str, Any] | None:
    r = httpc.get(f"{server.rstrip('/')}/api/models/config-json/{model}", timeout=CALL_TIMEOUT_S)
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        raise TwinUnavailable(f"the model server did not give {model}'s config: HTTP {r.status_code}")
    got = r.json()
    if not isinstance(got, dict):
        raise TwinUnavailable(f"the model server gave {model}'s config as {type(got).__name__}")
    return got


def _load(config: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in config.items() if k not in _NOT_THE_LOAD}


def ensure(server: str, model: str) -> str:
    """The twin of `model` on `server`, made or refreshed from the model's
    config; its name. TwinUnavailable when the server cannot say or write it."""
    try:
        main = _config(server, model)
        if main is None:
            raise TwinUnavailable(f"the model server holds no config for {model}")
        twin = name_of(model)
        held = _config(server, twin)
        if held is not None and _load(held) == _load(main):
            return twin
        want = {**main, "name": twin, "pinned": False}
        r = httpc.post(f"{server.rstrip('/')}/models/import",
                       content=json.dumps(want, sort_keys=True).encode("utf-8"),
                       headers={"Content-Type": "application/x-yaml"}, timeout=CALL_TIMEOUT_S)
        if r.status_code != 200:
            raise TwinUnavailable(f"the model server did not take the twin's config: HTTP "
                                  f"{r.status_code} {r.text[:200]}")
        return twin
    except TwinUnavailable:
        raise
    except Exception as e:                              # noqa: BLE001 — the server away, a body unread
        raise TwinUnavailable(f"the model server could not be asked: {type(e).__name__}: {e}") from e


def release(server: str, twin: str) -> None:
    """Stop the twin's backend, giving its memory back. Never raises: a twin
    left loaded is evicted by the reclaimer like any unpinned model."""
    try:
        httpc.post(f"{server.rstrip('/')}/backend/shutdown", json={"model": twin},
                   timeout=CALL_TIMEOUT_S)
        from . import model_load
        model_load._note_own(model_load.server_of(server), twin, "a gate's twin, let go")   # app/engines/own_unloads.py
    except Exception:                                   # noqa: BLE001
        pass


# ---- room on the card, made BEFORE the twin loads ---------------------------------
# München, 2026-11-12: on the B70 (xe) an overcommitted card refuses nothing —
# xe moves buffers to host RAM and every model slows, with no error (seen
# 2026-09-20). So the twin's start reads the card's free memory itself and
# makes the room first; it never leaves the eviction to the load.

MIB = 1 << 20
#: free memory kept beyond the twin's size: its buffers grow with the first batches
ROOM_MARGIN = 512 * MIB
#: how long the driver's count may lag the unloads before the gate defers
#: (a stopped backend's memory is given back when its process has exited)
ROOM_WAIT_S = 15.0
ROOM_POLL_S = 0.5


class RoomShort(Exception):
    """The card cannot hold the twin even with what may be given back."""


def make_room(server: str, model: str, *, wait_s: float | None = None,
              let_go_idle: Callable[[str, str], bool] | None = None) -> tuple[int | None, list[str]]:
    """(the twin's size in bytes, the models that gave their room for it). The
    twin is as large as the model's own load (`model_load.size_vram`, its
    largest reading). Where the card's free memory (the GPU probe: total −
    used, the driver's count) is short of it plus ROOM_MARGIN, the room is
    made in two steps, and the driver's count is waited for, `wait_s` at most:

    1. ANOTHER MODEL'S TWIN THAT NO GATE MEASURES ON is stopped first
       (`let_go_idle(root, twin)`: True when it was idle and is stopped —
       run_check takes its claim to tell, app/engines/run_check.py
       `_let_go_idle_twin`). It serves no traffic, and nothing else frees its
       room: the keeper and model_evict never count a twin.
    2. THE REST AS FOR ANY WORK LOAD (`model_evict.make_room`): in the
       room's order (docs/notes/room-order.md: what is not needed soon
       first, the biggest last; in query mode nothing of a higher tier than
       the gated model's, B2) — the translator idle for hours included, where
       the mode does not need it soon — parked where its run is admitted, stopped otherwise; never
       a pinned or a busy one, never the model gated or its twin; and
       nothing let over the line (`no_page`): the twin measures beside the
       main load's work.

    Before 2026-12-11 step 2 was a rule of this module's own: document
    encoders, then query encoders, never chat, translation, speech or a
    reranker, and only by unloading. After the node's restart of that
    morning, wikidata's gate waited ~90 min on 1.7 GB free while an idle
    MADLAD held the room it needed, until München unloaded it by hand. One
    rule now decides what gives way on the card (CLAUDE.md: do not reinvent
    the wheel): the room's, app/engines/room_order.py.

    Nothing is given back where even all of it would not make the room
    (`model_evict` decides that before it gives back anything). RoomShort
    when the room cannot be made or told; the size None when it was never
    seen (nothing to check against: the load goes ahead)."""
    import time
    from . import model_evict, model_load, resident
    from ..ask import question_chain
    need = model_load.size_vram(server, model)
    card = resident._card()
    if not need or card is None:
        return need, []
    total, used = card
    want, free = need + ROOM_MARGIN, total - used
    if free >= want:
        return need, []
    root = model_load.server_of(server)
    twin = name_of(model)

    def short(why: str, after: list[str], have: int) -> RoomShort:
        return RoomShort(f"the gate's own load of {model} needs ~{want // MIB:,} MiB free on the card "
                         f"and {max(0, have) // MIB:,} MiB are"
                         + (f" after giving back {', '.join(after)}" if after else "")
                         + (f"; {why}" if why else "")
                         + " — the check waits for the room and is asked again at the next round")
    given: list[str] = []
    if let_go_idle is not None:
        try:
            held = model_load.held_sizes(root) or {}
        except Exception:                               # noqa: BLE001 — unread: no twin let go
            held = {}
        freed = 0
        for m, (_pid, size) in sorted(held.items()):
            if not is_twin(m) or m == twin:
                continue
            try:
                if let_go_idle(root, m):
                    given.append(m)
                    freed += int(size or 0)
            except Exception:                           # noqa: BLE001 — left: the next one is asked
                continue
        if given:
            # the driver's count shows the stopped twins before anything else is
            # judged: read too early, step 2 would give back what they already did
            have = _driver_shows(min(want, free + freed),
                                 room_timings.get("twin_room_wait_s") if wait_s is None else wait_s)
            if have is not None and have >= want:
                return need, given
    out = model_evict.make_room(root, need=want, horizon=time.time(),
                                for_what=f"the gate's own load of {model}",
                                protect=question_chain.protected(), exclude=(model, twin),
                                no_page=True)
    given += [*out.parked, *out.unloaded]
    if out.fits:
        return need, given
    card = resident._card()
    raise short(out.why if out.fits is False else f"what may give way cannot be told: {out.why}",
                given, (card[0] - card[1]) if card is not None else free)


def _driver_shows(want: int, wait_s: float) -> int | None:
    """NEVER JUDGED BEFORE THE DRIVER SHOWS IT (xe overcommits silently, and a
    stopped backend's memory is given back once its process has exited): the
    card's free memory once it reaches `want`, or as last read when `wait_s`
    runs out; None where the card cannot be read."""
    import time
    from . import resident
    deadline = time.monotonic() + wait_s
    while True:
        card = resident._card()
        have = None if card is None else card[0] - card[1]
        if have is None or have >= want or time.monotonic() >= deadline:
            return have
        time.sleep(room_timings.get("twin_room_poll_s"))
