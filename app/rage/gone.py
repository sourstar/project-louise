"""THE DELETION SIGNAL OF A DATED-RUN ORIGIN, made once for every collection
(06 §6.1; operator, 2026-12-09: "The improvement rules found by bug session
must become part of RAGE API"; docs/notes/rage.md §4).

An origin that publishes whole dated runs (Wikimedia's dumps: Wikipedia's
`<wiki>/<YYYYMMDD>/`, Wikidata's `entities/<YYYYMMDD>/`) says a unit is gone
only by leaving it out of the next run. The scan of a new run therefore
yields a `deleted` ref, reason `withdrawn` (09 §9.4: "the origin no longer
supplies it"), for every unit the run BEFORE held and this one does not.
Wikipedia had it (2026-11-17); wikidata had none until 2026-12-18 — 29,459
entities 20261123 no longer listed stayed live on the 20261012 lines and went
into the 2026-11 snapshot. A plugin keeps only what is its origin's own: how
its run lists its units. The rest is here:

  * `previous_run(runs_dir, run, usable)` — the newest dated run before
    `run` that `usable` accepts (a plugin's: an index on disk, a complete
    pack — the run's main FILE may be gone, the update's old-run deletes
    it);
  * `IdBitmap` — the units a run holds, one bit a native id (a run of
    140 M entities in ~18 MB, never a list of them);
  * `withdrawn(...)` — the ref, its error text one format for every
    plugin; `unreadable(...)` — the run before could not be read: a
    container error, and nothing is withdrawn on its word.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np

from app.plugins.base import DocRef


def previous_run(runs_dir: Path, run: str, usable: Callable[[str], bool]) -> str | None:
    """The newest dated run (`YYYYMMDD` directory) under `runs_dir` older
    than `run` that `usable(name)` accepts, or None (a first run, or no
    earlier run left to read)."""
    d = Path(runs_dir)
    if not d.is_dir():
        return None
    for name in sorted((p.name for p in d.iterdir()
                        if p.is_dir() and len(p.name) == 8 and p.name.isdigit() and p.name < run),
                       reverse=True):
        if usable(name):
            return name
    return None


def withdrawn(source_id: str, native_id: str, locator: str, *, origin: str, run: str, before: str,
              what: str, extra: dict | None = None) -> DocRef:
    """A unit the run before held and `run` does not: deleted, `withdrawn`,
    located at its last unit (02 §2.2)."""
    return DocRef(source_id=source_id, native_id=native_id, locator=locator,
                  error=f"withdrawn: {origin}'s run {run} no longer holds {what} (its run {before} did)",
                  deleted=True, extra={"reason": "withdrawn", **(extra or {})})


def pruned(source_id: str, native_id: str, locator: str, *, origin: str, run: str, before: str,
           what: str, rule: str, extra: dict | None = None) -> DocRef:
    """A unit the run before held as a record and `run` still holds, now
    under a PRUNING RULE the collection's guidelines write (invariant 11:
    wikidata's D1, scholarly articles): a deletion whose 09 §9.4 tombstone
    reason is `pruned` (operator, 2026-12-18, choice B: "add a new pruned
    reason"), the note naming the rule. `tombstone_reason` reads it back
    from the manifest's error for the records build."""
    return DocRef(source_id=source_id, native_id=native_id, locator=locator,
                  error=(f"{PRUNED_PREFIX}{origin}'s run {run} holds {what} under the pruning rule "
                         f"{rule} (its run {before} held it as a record)"),
                  deleted=True, extra={"reason": "pruned", "pruned": rule, **(extra or {})})


#: the error a `pruned` deletion carries begins so (`tombstone_reason`)
PRUNED_PREFIX = "pruned: "


def tombstone_reason(error: str | None) -> str | None:
    """A plugin's `tombstone_reason` for RAGE's deletion signal (app/pack/
    build.py `_plan_rows`): `pruned` for `pruned`'s error, None otherwise —
    a `withdrawn` deletion needs no word, `withdrawn` being the default
    for a record gone from the parts (app/hold/snapshot.py)."""
    return "pruned" if error is not None and error.startswith(PRUNED_PREFIX) else None


def unreadable(source_id: str, name: str, locator: str, *, run: str, units: str, e: BaseException) -> DocRef:
    """The run before could not be read for what it held: a scan report
    (container scope), and none withdrawn."""
    return DocRef(source_id=source_id, native_id=name, locator=locator, scope="container",
                  error=(f"{name}: the run before {run} could not be read for the {units} it held "
                         f"({type(e).__name__}: {e}); none withdrawn")[:300])


class IdBitmap:
    """A set of non-negative native ids, one bit each, in PARTS: an id at or
    above `bases[i]` is kept at its offset from the highest base under it, so
    an id space with a far offset (wikidata's properties at PROPERTY_BASE)
    costs its own span only. Grown as ids come."""

    def __init__(self, bases: Sequence[int] = (0,)) -> None:
        self._bases = np.array(sorted(set(bases) | {0}), dtype=np.int64)
        self._bits = [np.zeros(0, np.uint8) for _ in self._bases]

    def _split(self, ids) -> tuple[np.ndarray, np.ndarray]:
        ids = np.asarray(ids, dtype=np.int64)
        part = np.searchsorted(self._bases, ids, side="right") - 1
        return part, ids - self._bases[part]

    def add(self, ids) -> None:
        part, n = self._split(ids)
        for p in np.unique(part):
            got = n[part == p]
            need = int(got.max()) // 8 + 1
            bm = self._bits[p]
            if len(bm) < need:
                bm = np.concatenate([bm, np.zeros(need - len(bm), np.uint8)])
            np.bitwise_or.at(bm, got >> 3, (1 << (got & 7)).astype(np.uint8))
            self._bits[p] = bm

    def has(self, ids) -> np.ndarray:
        part, n = self._split(ids)
        out = np.zeros(len(n), dtype=bool)
        for p in np.unique(part):
            sel = np.flatnonzero(part == p)
            bm, k = self._bits[p], n[sel]
            byte = k >> 3
            inside = byte < len(bm)
            hit = np.zeros(len(sel), dtype=bool)
            hit[inside] = ((bm[byte[inside]] >> (k[inside] & 7).astype(np.uint8)) & 1).astype(bool)
            out[sel] = hit
        return out
