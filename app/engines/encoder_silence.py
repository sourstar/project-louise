"""AN ENCODER THAT ANSWERS NOBODY IS SAID ON ITS COLLECTIONS' CARDS
(docs/notes/backend-recovery.md, R4; the operator's "4", 2026-12-23).

The case: on 2026-12-23 Nemotron's backend died 8 times, its 9th load hung,
and the worker deferred every document as it should, so no document got an
error. But nothing said anything for 74 min: deferral is silent by design,
and the card showed a collection with work and no progress.

So each endpoint (url, model) keeps the time it first left a request
unanswered (a dropped connection, a refusal, a timeout) since its last answer.
The worker's stats thread publishes it (`publish`), the card's one reason
function reads it (`app/hold/status.py` `holds`), and past
`[models] encoder_silent_alarm_s` (default ALARM_S) the card says it. The log
says it once per silence, on the collection that crossed it. The first answer
to anyone clears it. A request that stood aside for a person's question is
not silence. A collection that asks nothing (paused, finished) makes none.

Per process, in memory: a restart starts with no silence, and the published
sample goes stale with its writer (`db._read_sample`'s max age), so a dead
worker is never shown as a silent encoder.
"""
from __future__ import annotations

import threading
import time

Endpoint = tuple[str, str]

#: how long an encoder may answer nobody, while work waits, before it is said
ALARM_S = 600.0
#: the published sample's key in state/node.sqlite
KEY = "encoders_silent"

_lock = threading.Lock()
#: endpoint -> wall time of its first unanswered request since its last answer
_since: dict[Endpoint, float] = {}
#: the silences already said in the log
_said: set[Endpoint] = set()


def key_of(endpoint: Endpoint) -> str:
    return f"{endpoint[0]}|{endpoint[1]}"


def alarm_s() -> float:
    try:
        from ..store import platform_config
        return float(platform_config.load().models.encoder_silent_alarm_s)
    except Exception:   # noqa: BLE001 — a file that cannot be read keeps the default
        return ALARM_S


def unanswered(endpoint: Endpoint, now: float | None = None) -> float | None:
    """A request to `endpoint` went unanswered. Returns the seconds it has been
    silent the FIRST time that passes the alarm (to be said once), else None."""
    t = time.time() if now is None else now
    with _lock:
        since = _since.setdefault(endpoint, t)
        if endpoint in _said or t - since < alarm_s():
            return None
        _said.add(endpoint)
        return t - since


def answered(endpoint: Endpoint) -> None:
    """`endpoint` answered someone: its silence, if any, is over."""
    if endpoint not in _since:          # one lookup, no lock
        return
    with _lock:
        _since.pop(endpoint, None)
        _said.discard(endpoint)


def any_silent() -> bool:
    return bool(_since)


def snapshot() -> dict[str, float]:
    with _lock:
        return {key_of(e): s for e, s in _since.items()}


def publish(con) -> None:
    """The stats thread's beat: the silences, for the web process."""
    from ..store import db
    db._publish_sample(con, KEY, snapshot())


def silent_for(endpoint: Endpoint, con, now: float | None = None) -> float | None:
    """Seconds `endpoint` has been silent as last published, when that is past
    the alarm; None otherwise, and when nothing fresh was published."""
    from ..store import db
    payload, _age = db._read_sample(con, KEY, db.WORKER_STATS_MAX_AGE_S)
    if not isinstance(payload, dict):
        return None
    since = payload.get(key_of(endpoint))
    if not isinstance(since, (int, float)):
        return None
    silent = (time.time() if now is None else now) - float(since)
    return silent if silent >= alarm_s() else None


def reset() -> None:
    """Tests."""
    with _lock:
        _since.clear()
        _said.clear()
