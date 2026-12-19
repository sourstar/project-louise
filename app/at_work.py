"""A UNIT OF THE NODE'S OWN WORK INTO A COLLECTION THAT NONE OF THE
COLLECTION'S THREADS DOES, counted — so that the collection's retirement can
wait for it (07 §7.3: a pause "waits until it is applied: until the worker
has let go of the collection's write lock, at the end of its current unit").

    with working(name, "its intake from peers"): ...     a unit, at work
    wait_out(name, timeout)                              True once none is; False at the bound
    at(name)                                             what is at work for it, in words

WHOSE UNITS. A collection's own threads (its pipeline, its fetch, its scan)
are joined by `worker.retire_collection`. Three things write into a
collection from a thread that serves every collection, and had nothing to
join: the intake from peers (app/share/transport.py, 2026-12-18), a
reader's history fetch (app/ask/history.py) and a deposit's sources
(app/hold/sources.py). Each registers its unit here.

ENTER, THEN ASK. The retirement SETS the collection's stop and THEN waits
here. A unit must therefore register FIRST and ask its stop AFTER: one that
asked, found nothing, and registered a moment later starts behind the
wait's back — into a folder a `forget` is removing.

THE STANDARD: this is the "wait group" of Go's sync.WaitGroup (and
threading's own Condition is what it is built on here), keyed by
collection. Python has no keyed one; the standard alternative, a
`threading.Barrier` or a `concurrent.futures.wait` over the units, needs the
units to be futures of one executor, and they are three modules' own calls.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

#: name -> what is at work for it, one entry per unit (a withdrawal inside a
#: beat's step is counted, not a flag)
_at_work: dict[str, list[str]] = {}
_cv = threading.Condition()


@contextmanager
def working(name: str, what: str = "a unit") -> Iterator[None]:
    """`what` writes into collection `name` for as long as this is held."""
    with _cv:
        _at_work.setdefault(name, []).append(what)
    try:
        yield
    finally:
        with _cv:
            units = _at_work.get(name) or []
            if what in units:
                units.remove(what)
            if not units:
                _at_work.pop(name, None)
            _cv.notify_all()


def wait_out(name: str, timeout: float) -> bool:
    """True once nothing registered here writes into `name`; False at the bound."""
    with _cv:
        return _cv.wait_for(lambda: name not in _at_work, timeout=max(0.0, timeout))


def at(name: str) -> list[str]:
    """What is at work for `name` now, each kind once, in the order it began."""
    with _cv:
        return list(dict.fromkeys(_at_work.get(name) or []))
