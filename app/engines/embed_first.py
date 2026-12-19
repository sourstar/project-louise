"""SOME DOCUMENTS EMBEDDED FIRST (operator, 2026-12-02, "7. I agree": the
wikidata collection's 2,832 property records not yet embedded, before the
rest of the collection, as soon as the card is free).

The worker already serves a priority queue: `embed_queue` (the lazy embeds a
search asks for, app/ask/retrieval.py `_enqueue_lazy_embed`), read by every embed
selection before its rowid order (app/node/worker.py `_QUEUE_ELIGIBLE`, in
`_next_book`, `_next_embed` and `_embed_candidates`). Queueing documents
there is all this does: the worker embeds them first in its own rounds,
under its own gates, run checks and memory bounds — no pass of our own, no
encoder call here, nothing to stop. A document is queued as the lazy embeds
queue one: held (`in_scope = 1`) and not embedded (`embed_done = 0`); one
the collection declines to embed (`-1`, app/engines/embed_select.py) or has
embedded (`1`) is counted and left alone. The queue empties itself as the
worker embeds them (`_QUEUE_CLEANUP`).

THE SELECTION: the uids of a file, or a NUMERIC RANGE of native ids, read
as ranges of the documents' primary key (`<plugin>:<native>`): numbers of
one digit count sort as strings in their numeric order, so the range is cut
at each digit count and every piece is one index range. Shorter ids whose
string sorts inside a piece ("100000001" between "1000000000" and
"1000099999") are read and skipped, so A RANGE IS GIVEN TIGHT: wikidata's
properties are `1000000000:1000099999` (~15,000 properties and ~11,000
items read and skipped), never `:1999999999`, which would walk every item
whose id starts with 1. The count read is said. Writes go in windows of short
`BEGIN IMMEDIATE` transactions (a writer that reads first takes the lock
first; the worker's writers wait at most one window).
"""
from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

#: the lazy embeds' priority (app/ask/retrieval.py), so neither starves the other
PRIORITY = 100
WINDOW = 500


@dataclass
class Queued:
    queued: int = 0
    already_queued: int = 0
    embedded: int = 0
    declined: int = 0
    not_in_scope: int = 0
    not_held: int = 0
    samples_not_held: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v or k == "queued"}


def parse_range(text: str) -> tuple[int, int]:
    """'1000000000:1999999999' -> (lo, hi), both included."""
    lo_s, sep, hi_s = str(text).partition(":")
    if not sep or not lo_s.strip().isdigit() or not hi_s.strip().isdigit():
        raise ValueError(f"{text!r}: a range is LO:HI, two whole numbers")
    lo, hi = int(lo_s), int(hi_s)
    if lo > hi:
        raise ValueError(f"{text!r}: LO is above HI")
    return lo, hi


def uid_ranges(plugin: str, lo: int, hi: int) -> list[tuple[str, str]]:
    """The numeric range [lo, hi] of native ids as ranges of uids, both
    ends included: one per digit count, within which string order is
    numeric order."""
    out = []
    for digits in range(len(str(lo)), len(str(hi)) + 1):
        a = max(lo, 10 ** (digits - 1) if digits > 1 else 0)
        b = min(hi, 10 ** digits - 1)
        if a <= b:
            out.append((f"{plugin}:{a}", f"{plugin}:{b}"))
    return out


def uids_in_range(con, plugin: str, lo: int, hi: int, read: list[int] | None = None) -> Iterator[str]:
    """The uids the manifest holds whose native id is a number in [lo, hi],
    each digit count one primary-key range, walked from a cursor in windows;
    `read[0]` counts the rows read, the skipped ones included."""
    for a, b in uid_ranges(plugin, lo, hi):
        digits = len(a) - len(plugin) - 1
        after = None
        while True:
            rows = con.execute(
                "SELECT uid FROM documents WHERE uid >= ? AND uid <= ? AND uid > ? ORDER BY uid LIMIT ?",
                (a, b, after if after is not None else "", WINDOW)).fetchall()
            if not rows:
                break
            if read is not None:
                read[0] += len(rows)
            for (uid,) in rows:
                native = str(uid)[len(plugin) + 1:]
                # a uid of the range's digit count, all digits ("wikidata:10000000x" is not)
                if len(native) == digits and native.isdigit():
                    yield str(uid)
            after = rows[-1][0]


def uids_of(lines: Iterable[str], plugin: str) -> Iterator[str]:
    """A file's lines as uids: a uid as it is, a bare native id prefixed;
    blank lines and '#' comments skipped."""
    for line in lines:
        s = line.split("#", 1)[0].strip()
        if s:
            yield s if s.startswith(f"{plugin}:") else f"{plugin}:{s}"


def queue(con, uids: Iterable[str], *, priority: int = PRIORITY, now: int | None = None,
          window: int = WINDOW) -> Queued:
    """Each held, not-yet-embedded document of `uids` into the worker's embed
    queue at `priority`; the rest counted by why."""
    now = int(time.time()) if now is None else now
    got = Queued()
    batch: list[str] = []

    def flush() -> None:
        if not batch:
            return
        marks = ",".join("?" * len(batch))
        con.execute("BEGIN IMMEDIATE")
        try:
            state = {r[0]: (r[1], r[2]) for r in con.execute(
                f"SELECT uid, in_scope, embed_done FROM documents WHERE uid IN ({marks})", batch)}
            queued = {r[0] for r in con.execute(f"SELECT uid FROM embed_queue WHERE uid IN ({marks})", batch)}
            for uid in batch:
                if uid not in state:
                    got.not_held += 1
                    if len(got.samples_not_held) < 5:
                        got.samples_not_held.append(uid)
                    continue
                in_scope, done = state[uid]
                if in_scope != 1:
                    got.not_in_scope += 1
                elif done == 1:
                    got.embedded += 1
                elif done != 0:
                    got.declined += 1
                else:
                    got.already_queued += uid in queued
                    got.queued += uid not in queued
                    con.execute("INSERT INTO embed_queue(uid,priority,ts) VALUES(?,?,?) "
                                "ON CONFLICT(uid) DO UPDATE SET priority=max(priority, excluded.priority)",
                                (uid, priority, now))
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        batch.clear()
    for uid in uids:
        batch.append(uid)
        if len(batch) >= window:
            flush()
    flush()
    return got
