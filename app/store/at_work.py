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

A UNIT OF A THREAD THAT SERVES EVERY COLLECTION (2026-12-19). The index
maintainer, the publisher, the settling of runs, a fetch asked again, the
keeper of updates, a job: each wrote into a collection from a thread the
retirement did not wait for, asking at most "is it paused?" once at the top
of a cycle — so a pause thrown after that was not seen for the rest of the
cycle, a collection a `hold` command held (not paused: the worker stood
aside for it) was written into under that command's lock, and a connection
opened after a forget made the folder again. Two doors, and no third:

    with unit(name, "its index maintenance") as mine:   the node runs it NOW?
        if not mine: continue                           no: nothing is opened
    with writing(root, name, "an export"): ...          a job: under the node's
                                                        lock, or under its own

`unit` is for what the node does to the collections it RUNS: registered,
then asked whether this process holds the collection's write lock as the
node (`held`: the worker's own table of its locks; the retirement takes the
name out of it FIRST, then waits). `writing` is for what is asked of ONE collection
whether the node runs it or not — a job of the web's, an annotations
collection's derived state: under the node's lock where it holds it, under
the write lock taken here where it does not (`lock.Held` where another
writer has it, `Left` where its folder is gone).

THE STANDARD: this is the "wait group" of Go's sync.WaitGroup (and
threading's own Condition is what it is built on here), keyed by
collection. Python has no keyed one; the standard alternative, a
`threading.Barrier` or a `concurrent.futures.wait` over the units, needs the
units to be futures of one executor, and they are three modules' own calls.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator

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


#: how this process is asked whether it holds a collection's write lock AS THE
#: NODE: the worker's `name in _locks` (`held_by`, said once when the worker
#: is imported). One truth, the worker's own table of the locks it holds —
#: the retirement takes the name out of it FIRST, then waits here, so no
#: unit begins behind the wait. A process that is not the worker holds none.
_holder: Callable[[str], bool] | None = None
#: name -> how many times the node has taken its lock in this process. What a
#: thread keeps open across its cycles — the maintainer's connection — is good
#: for ONE holding: while the node did not hold the collection a command may
#: have replaced its manifest (a carry, a swap, a re-creation), and a
#: connection kept across that reads and writes the file that left
_taken: dict[str, int] = {}


def held_by(asked: Callable[[str], bool]) -> None:
    """The worker says how it is asked whether it holds a collection."""
    global _holder
    _holder = asked


def held(name: str) -> bool:
    """Whether this process runs `name` now, its write lock held as the node."""
    return _holder is not None and bool(_holder(name))


def took(name: str) -> None:
    """The node took `name`'s write lock (`worker._hold_locks`): a new holding."""
    with _cv:
        _taken[name] = _taken.get(name, 0) + 1


def holding(name: str) -> int:
    """Which holding of `name` this is (1 the first time the node took its
    lock in this process): a thing kept open for an earlier one is stale."""
    with _cv:
        return _taken.get(name, 0)


class Left(Exception):
    """The collection's folder is not there: forgotten or renamed since the
    caller learned its name. Nothing was made or written."""


@contextmanager
def unit(name: str, what: str = "a unit") -> Iterator[bool]:
    """A unit into a collection the node RUNS: registered, then asked.
    Yields whether the node runs it now; where it does not — paused, held by
    a command, leaving — the caller opens nothing and writes nothing."""
    with working(name, what):
        yield held(name)


@contextmanager
def writing(root, name: str, what: str) -> Iterator[None]:
    """One piece of work into collection `name` under `root`, by a thread
    that is not one of the collection's own: under the node's lock where the
    node runs it (registered, so its retirement waits), else under the write
    lock taken here for the time of the work. `lock.Held` where another
    writer has it; `Left` where its folder is gone — taking the lock would
    make `<root>/<name>/state/` again."""
    from pathlib import Path
    with working(name, what):
        if held(name):
            yield
            return
        from ..hold import lock as lock_mod
        if not (Path(root) / name).is_dir():
            raise Left(f"{name}: its folder is not there — forgotten or renamed; {what} does nothing")
        own = lock_mod.take(lock_mod.state_dir(Path(root), name), name, what)
        try:
            yield
        finally:
            own.release()


@contextmanager
def may_write(root, name: str, what: str) -> Iterator[bool]:
    """`writing`, ANSWERING instead of raising: yields whether the work may
    go on now. False where another writer holds the collection or its folder
    is gone — a deferral, the caller's next cycle asks again. For a thread
    that serves every collection and must not end its cycle on one (the
    seeder's served tree)."""
    from contextlib import ExitStack
    from ..hold import lock as lock_mod
    with ExitStack() as stack:
        try:
            stack.enter_context(writing(root, name, what))
        except (lock_mod.Held, Left):
            yield False
            return
        yield True


def wait_out(name: str, timeout: float) -> bool:
    """True once nothing registered here writes into `name`; False at the bound."""
    with _cv:
        return _cv.wait_for(lambda: name not in _at_work, timeout=max(0.0, timeout))


def at(name: str) -> list[str]:
    """What is at work for `name` now, each kind once, in the order it began."""
    with _cv:
        return list(dict.fromkeys(_at_work.get(name) or []))
