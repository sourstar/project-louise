"""RAGE'S FETCH PROGRESS: every collection whose origin's total is known
shows it as a fetch bar (operator, 2026-12-03: "The Met collection: if the
total number of the entries is known, it shall be shown in a fetch bar", then
"Make it part of RAGE API").

The total is the ORIGIN's, recorded by the engine at every pass's start
(app/acquire/engine.py `LISTING_KEY`: files, bytes, documents where the
layout tells them), whoever runs the pass — the worker, `hold fetch`, a
supervised operator pass. So the bar is shown wherever the collection has an
acquisition spec and EITHER its file lets the worker fetch it
(`acquire_enabled`) OR a pass has recorded a listing: a collection fetched
by an operator pass, its worker fetching nothing, used to show no bar at all
though its total was known.
"""
from __future__ import annotations

import json
from typing import Any


def listing(con) -> dict[str, Any] | None:
    """The origin's listing a pass recorded in this manifest (`LISTING_KEY`),
    or None where none was or it does not read."""
    from app import db
    from app.acquire import engine
    try:
        raw = db.get_control(con, engine.LISTING_KEY)
        got = json.loads(raw) if raw else None
    except Exception:   # noqa: BLE001 — unreadable: no listing
        return None
    return got if isinstance(got, dict) else None


def shows(collection, spec, con=None) -> bool:
    """Whether the collection's card shows its fetch bar: an acquisition spec,
    and the worker fetching it or a pass having recorded the origin's total."""
    if spec is None:
        return False
    if getattr(collection, "acquire_enabled", False):
        return True
    if con is not None:
        return listing(con) is not None
    from contextlib import closing

    from app import db
    try:
        with closing(db.connect(collection)) as c:
            return listing(c) is not None
    except Exception:   # noqa: BLE001 — a manifest that does not open shows no bar
        return False


def profile(collection) -> str | None:
    """The profile the last recorded pass fetched (its listing's `profile`),
    or None: the card names it where the file names none (operator,
    2026-12-03: the Met, fetched in "full" by an operator pass, read
    "(hand-populated)")."""
    from contextlib import closing

    from app import db
    try:
        with closing(db.connect(collection)) as c:
            got = listing(c)
    except Exception:   # noqa: BLE001 — a manifest that does not open names none
        return None
    p = (got or {}).get("profile")
    return str(p) if p else None
