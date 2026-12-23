"""EVERY TIMING OF THE CARD'S ROOM IS THE FILE'S (operator, 2026-12-23: "make
any hard coded timing configurable (i.e. K4 120s) for future tuning";
docs/notes/room-order.md §4.7, 07 §7.8 `[room]`).

`get(key)` is the value platform.toml's `[room]` table sets for `key`, else
the module constant TIMINGS names: the constant stays the ONE default, written
once beside the code it times, and a test that sets it still holds. The parsed
file is looked at again at most every LOOK_AGAIN_S; its size and mtime decide
only WHEN to look, the content is what is read (CLAUDE.md, "A FILE'S CHANGE IS
JUDGED BY ITS CONTENT"): `platform_config.load` keys its parse on the bytes'
sha256.

Not here, on purpose: HTTP timeouts, the lifetimes of cached reads and the
rate of a log line — they are about a server's answer or a log, not about
what stays on the card.
"""
from __future__ import annotations

import importlib
import threading
import time

#: key -> (module, constant): the default of each `[room]` key
TIMINGS: dict[str, tuple[str, str]] = {
    "chain_idle_s": ("app.ask.question_chain", "CHAIN_IDLE_S"),
    "conversation_s": ("app.engines.model_evict", "CONVERSATION_S"),
    "embed_recent_s": ("app.engines.model_evict", "RECENT_S"),
    "embed_late_s": ("app.engines.model_evict", "EMBED_MODE_LATE_S"),
    "question_linger_s": ("app.rage.dispatch", "QUESTION_LINGER_S"),
    "embed_pin_idle_s": ("app.node.worker_shared", "PIN_IDLE_S"),
    "room_wait_s": ("app.engines.model_evict", "ROOM_WAIT_S"),
    "room_poll_s": ("app.engines.model_evict", "ROOM_POLL_S"),
    "work_wait_s": ("app.engines.model_evict", "WORK_WAIT_S"),
    "work_poll_s": ("app.engines.model_evict", "WORK_POLL_S"),
    "page_again_s": ("app.engines.model_evict", "PAGE_AGAIN_S"),
    "paging_held_s": ("app.engines.model_evict", "PAGING_HELD_S"),
    "host_idle_s": ("app.engines.model_evict", "HOST_IDLE_S"),
    "leftover_again_s": ("app.engines.model_evict", "LEFTOVER_AGAIN_S"),
    "park_bind_after_s": ("app.engines.run_check", "BIND_AFTER_S"),
    "park_refused_s": ("app.engines.run_check", "PARK_REFUSED_S"),
    "keeper_reevicted_within_s": ("app.engines.resident", "REEVICTED_WITHIN_S"),
    "keeper_retry_unloaded_s": ("app.engines.resident", "RETRY_UNLOADED_S"),
    "keeper_penalty_halving_s": ("app.engines.resident", "PENALTY_HALVING_S"),
    "keeper_settle_s": ("app.engines.resident", "SETTLE_S"),
    "keeper_margin_window_s": ("app.engines.resident", "MARGIN_WINDOW_S"),
    "keeper_margin_bucket_s": ("app.engines.resident", "MARGIN_BUCKET_S"),
    "keeper_start_hold_s": ("app.engines.resident", "START_HOLD_S"),
    "keeper_first_beat_wait_s": ("app.engines.resident", "FIRST_BEAT_WAIT_S"),
    "at_rest_s": ("app.engines.resident", "AT_REST_S"),
    "ahead_every_s": ("app.ask.question_card", "AHEAD_EVERY_S"),
    "ahead_fast_s": ("app.ask.question_card", "AHEAD_FAST_S"),
    "ahead_slow_s": ("app.ask.question_card", "AHEAD_SLOW_S"),
    "ahead_for_s": ("app.ask.question_card", "AHEAD_FOR_S"),
    "card_unload_retry_s": ("app.ask.question_card", "UNLOAD_RETRY_S"),
    "card_watch_every_s": ("app.ask.question_card", "WATCH_EVERY_S"),
    "twin_room_wait_s": ("app.engines.gate_twin", "ROOM_WAIT_S"),
    "twin_room_poll_s": ("app.engines.gate_twin", "ROOM_POLL_S"),
    "mode_answer_wait_s": ("app.node.worker_models", "MODE_ANSWER_WAIT_S"),
    "mode_room_poll_s": ("app.node.worker_models", "MODE_ROOM_POLL_S"),
    "mode_wake_s": ("app.node.worker_models", "MODE_WAKE_S"),
    "behind_grace_s": ("app.engines.model_load", "BEHIND_GRACE_S"),
    "keeper_backoff_first_s": ("app.engines.resident", "BACKOFF_FIRST_S"),
    "keeper_backoff_cap_s": ("app.engines.resident", "BACKOFF_CAP_S"),
    "keeper_own_unload_slack_s": ("app.engines.resident", "OWN_UNLOAD_SLACK_S"),
    "park_idle_s": ("app.engines.run_check", "PARK_IDLE_S"),
    "mode_room_wait_s": ("app.node.worker_models", "MODE_ROOM_WAIT_S"),
    "person_quiet_s": ("app.rage.dispatch", "PERSON_QUIET_S"),
}

#: THE OTHER TIMINGS OF THESE MODULES, and why each is not the room's: a source
#: scan (tests/test_room_timings.py) refuses a new one that is in neither table
NOT_THE_ROOMS: dict[str, str] = {
    "app.engines.resident.WHOLE_SET_TTL_S": "how long the files' reading of every model's roles is kept (a read's cache)",
    "app.engines.gate_twin.CALL_TIMEOUT_S": "an HTTP call's timeout",
    "app.engines.model_evict.SAY_AGAIN_S": "how often a log line is said again",
    "app.engines.model_load.SYSTEM_TTL_S": "how long a /system answer is trusted (a read's cache)",
    "app.engines.model_load.INTERACTIVE_TTL_S": "the same, on a person's path",
    "app.engines.model_load.NO_ROUTE_TTL_S": "how long a server without a route is remembered (a read's cache)",
    "app.engines.model_load.PROBE_TIMEOUT_S": "an HTTP call's timeout",
    "app.engines.model_load.CONFIG_TTL_S": "how long a model's served config is trusted (a read's cache)",
    "app.engines.model_load.UNLOAD_TIMEOUT_S": "an HTTP call's timeout",
    "app.engines.model_load.PARK_TIMEOUT_S": "an HTTP call's timeout",
    "app.engines.model_load.COUNTS_TIMEOUT_S": "an HTTP call's timeout",
    "app.engines.resident.SETTINGS_TIMEOUT_S": "an HTTP call's timeout",
    "app.engines.run_check.PASS_TTL_S": "how long a validated run's answer is trusted (a read's cache)",
    "app.engines.run_check.FAIL_TTL_S": "the same, for a paused one",
    "app.engines.run_check.RELOAD_WAIT_S": "the calibration gate's, not the room's (invariant 12)",
    "app.engines.run_check.HEARD_WAIT_S": "the calibration gate's",
    "app.engines.run_check.COUNTS_TIMEOUT_S": "an HTTP call's timeout",
    "app.engines.run_check.CANARY_CONFIRM_S": "the calibration gate's",
    "app.engines.run_check.PERSON_AGAIN_S": "the calibration gate's",
    "app.engines.run_check.QUERY_FAIL_CAP_S": "the calibration gate's",
    "app.engines.run_check.FAIL_CAP_S": "the calibration gate's",
    "app.engines.run_check.SLOW_LOOK_S": "the calibration gate's",
    "app.engines.run_check.GATE_WAIT_S": "the calibration gate's",
    "app.rage.dispatch.CLAIM_ROW_GONE_S": "how long a dead process's claim row is kept (bookkeeping)",
    "app.rage.dispatch.END_HOOKS_WAIT_S": "a question's end hooks, not the card",
}

#: how often the file is looked at again
LOOK_AGAIN_S = 1.0

_lock = threading.Lock()
_seen: list = [float("-inf"), {}]          # [when looked, {key: seconds}]


def _file() -> dict[str, float]:
    now = time.monotonic()
    with _lock:
        if now - _seen[0] < LOOK_AGAIN_S:
            return _seen[1]
    try:
        from app.store import platform_config
        got = dict(platform_config.load().room.timings)
    except Exception:   # noqa: BLE001 — a file that does not parse is refused at boot; here: the defaults
        got = {}
    with _lock:
        _seen[0], _seen[1] = now, got
    return got


def default(key: str) -> float:
    """The code's default for `key`: its module constant, read now."""
    module, name = TIMINGS[key]
    return float(getattr(importlib.import_module(module), name))


def get(key: str) -> float:
    """`key`'s seconds: the file's `[room]` value, else the code's default."""
    if key not in TIMINGS:
        raise KeyError(f"{key} is no timing of the card's room (app/engines/room_timings.py)")
    got = _file().get(key)
    return got if got is not None else default(key)


def forget() -> None:
    """Look at the file again at the next `get` (a test's, or after an edit)."""
    with _lock:
        _seen[0] = float("-inf")
