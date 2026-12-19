"""THE DISCOVERY GATE'S STAMP, made once for every collection (operator,
2026-12-09: "The improvement rules found by bug session must become part of
RAGE API", then "A+B+C"; docs/notes/rage-scan.md §3 A).

Discovery fetches and hashes a document only when its ref's `(mtime, size)`
differs from the manifest's (app/engines/discovery.py). The CONTENT decides whether
it changed (`txt_hash`); the stamp decides only WHEN to look again (CLAUDE.md,
"A FILE'S CHANGE IS JUDGED BY ITS CONTENT, NEVER BY ITS SIZE AND TICK").
Until 2026-12-09 every plugin built that stamp itself, 13 ways, ten of them in
whole seconds, and the gate trusted any stamp it had recorded. A unit
rewritten within the second it was recorded in, at the same size, was never
looked at again.

Three parts, each one way for every plugin:

  * `stamp(paths)` — the newest whole-second mtime and the total size of the
    files that decide a unit. The plugins' own formulas are replaced, and
    their values kept where they were the same (`int(max(st_mtime))`, the
    sum of sizes), so the manifest keeps its stamps.
  * `recorded(mtime, now)` — THE RACY RULE (git's index, Documentation/
    technical/racy-git.txt). A stamp is recorded only once SETTLED: a unit
    whose mtime is within RACY_S of the gate's own clock could still be
    rewritten inside the same second at the same size, so its row keeps no
    stamp (NULL), which never equals a ref's, and the next scan looks again.
  * `DocRef.look` — the cursor's word that a container's BYTES moved under an
    unchanged stat (64e2ff86's digests): every ref of it is looked at, whatever
    its stamp says, because a container plugin's refs carry the container's
    stat and the gate would otherwise drop what the cursor saw.

A plugin whose stamp VALUE changes carries its old one in
`DocRef.carried_from`: a row holding exactly it is re-stamped without a fetch
(RULE 1: today's gate would have skipped it; nothing is re-read on deploy).

STANDARD, named: git's index — the stat as a cache that says when to hash,
with its racy rule. Not adopted whole: the index keeps ctime, inode and
device too (the Bug session's ctime_ns + ino option, the operator's call,
docs/notes/rage-scan.md §3); the manifest keeps the two columns it has.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

#: a stamp this close to the gate's clock is not recorded: its second may
#: not be over (a whole-second mtime), plus one second for a file system
#: whose clock ticks coarsely
RACY_S = 2


class Stamp(NamedTuple):
    """What the discovery gate compares: whole seconds, bytes."""
    mtime: int
    size: int


def of_stats(stats) -> Stamp:
    """The stamp of a unit from its files' `os.stat_result`s: the NEWEST
    mtime (whole seconds, as `int(st_mtime)`) and the TOTAL size. A change to
    any file moves one or the other — or lands within its second, which the
    racy rule covers."""
    stats = list(stats)
    if not stats:
        raise ValueError("a unit's stamp needs at least one file")
    return Stamp(int(max(st.st_mtime for st in stats)), sum(st.st_size for st in stats))


def stamp(*paths: str | os.PathLike) -> Stamp:
    """The stamp of the unit made of `paths` (one file, or a unit's several)."""
    return of_stats(Path(p).stat() for p in paths)


def settled(mtime: int | None, now: int) -> bool:
    """Whether a stamp's time is far enough behind `now` (the gate's clock,
    whole seconds) that nothing landing in its second can still come."""
    return mtime is not None and mtime < now - RACY_S


def recorded(mtime: int | None, now: int) -> int | None:
    """The mtime the manifest records for a ref looked at `now`: the stamp's
    own once settled, else NULL, so the next scan looks again."""
    return mtime if settled(mtime, now) else None


def unstamped_move(ref, row) -> bool:
    """THE GATE'S FOURTH WORD (2026-12-18): a ref that carries NO stamp and
    names another locator than the row. Nothing says its bytes are the
    row's, so the gate looks (app/engines/discovery.py `_looks`). Wikidata's refs
    carry no (mtime, size) and a dump the cursor never saw gives no `look`:
    every entity of the 20261123 run read as relocated, its path moved and
    its marks kept, never hashed — and the update built from the previous
    run's lines."""
    return (ref.mtime is None and ref.size is None and bool(row["path"])
            and row["path"] != ref.locator)
