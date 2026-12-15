"""RAGE'S READ PROGRESS: a step-sister's card shows how many of her source's
figures she has described, as a bar against the figures her source holds
(operator, 2026-12-14: "The describers are still not fucking showing the number
of elements of their fucking step sister", then "Make it fucking part of
RAGE") — as `fetch_progress` shows an origin's known total.

The total is her SOURCE's, counted from its newest snapshot
(`read_run.count_slices`: the figures per slice and the objects they belong
to, the grow dialog's own count), over what she reads (her file's `slices`).
An object with no picture is not described (operator, 2026-12-14: "Some have
no image and cannot be described; those elements shall be skipped"): it is in
neither number. The count runs once per snapshot in the background, never in
the request; meanwhile the row says "counting…".
"""
from __future__ import annotations

import threading
from typing import Any

_counting: set[str] = set()
_lock = threading.Lock()


def _count_job(root, name: str) -> None:
    from app.hold import read_run
    try:
        read_run.count_slices(root, name)
    except Exception as e:  # noqa: BLE001 — a background job must not fail silently
        print(f"counting {name}'s source figures failed: {type(e).__name__}: {e}", flush=True)
    finally:
        with _lock:
            _counting.discard(name)


def count_when_stale(root, name: str, counted: dict | None, newest: str | None) -> bool:
    """Start counting her source's newest snapshot in the background where
    the last count does not answer it; True while a count is owed."""
    from app.hold import read_run
    if newest is None or read_run.count_is_current(counted, newest):
        return False
    with _lock:
        if name not in _counting:
            _counting.add(name)
            threading.Thread(target=_count_job, args=(root, name), daemon=True,
                             name=f"count-slices-{name}").start()
    return True


def row(root, collection, described: int) -> dict[str, Any] | None:
    """Her card's progress row, in the fetch row's shape (`done`, `total`,
    `remote_total`, `complete`, `counting`) with its own `label` and the
    objects (`records`) the figures belong to. None for a collection that is
    not a step-sister, or whose source is not held here."""
    from app.hold import codex as cx, collection as col, read_run, seed
    codex = getattr(collection, "codex", None)
    try:
        if codex is None or not cx.is_step(codex):
            return None
        source = col.name_of(root, codex.step_of["collection_id"])
        ids = seed.snapshot_ids(root, source)
    except Exception:  # noqa: BLE001 — unreadable, or her source not held: no row
        return None
    newest = ids[-1] if ids else None
    counted = read_run.counted_slices(root, collection.name)
    owed = count_when_stale(root, collection.name, counted, newest)
    totals = None if owed or newest is None else read_run.held_totals(
        counted, getattr(collection, "slices", None))
    figures, records = totals if totals else (0, 0)
    return {"label": f"described (figures of {source})", "source": source,
            "done": int(described), "total": figures, "remote_total": figures,
            "records": records if totals else None,
            "docs_done": None, "docs_total": None, "containers": False,
            "active": False, "complete": bool(totals) and figures > 0 and described >= figures,
            "has_extras": False, "extra_done": 0, "extra_total": 0,
            # her documents' total, for every stage row (status.from_counts)
            "expected": figures if totals else 0,
            "counting": totals is None and newest is not None,
            "no_snapshot": newest is None}
