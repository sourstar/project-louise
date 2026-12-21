"""THE SISTERS' MIGRATION, ONE STEP (operator, 2026-12-20, choice A: what
sisters hold twice is held once; docs/notes/sisters-share-the-work.md).

Two parts, over every held collection, the node stopped:
- B1 (app/hold/part_store.py `migrate`): every SHARD part and figures
  container stored once per filesystem under its pieces root, each tree a
  relative symlink; identical copies become links only after their own bytes
  hash to the root;
- B2 (app/hold/chunk_text.py `migrate`): each reading sister's vector tables
  rewritten without the chunk texts her writer holds (her `source_hash`
  backfilled first where it is missing).

Both are journaled and resumable: a stop at any point is finished by running
this again. A DELETION NEEDS THE OPERATOR'S YES, WITH ITS SIZE (CLAUDE.md RULE
1): the dry run states the bytes freed, and `apply` refuses unless it is given
that very number (`confirm_bytes`), recomputed when it runs — so a yes given
to one plan never applies to another."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable


class Refused(Exception):
    pass


def _held_names(root: Path) -> list[str]:
    from . import chunk_text
    return sorted(c.name for c in chunk_text.LOAD_HELD(Path(root)))


def plan(root: Path, *, names: list[str] | None = None) -> dict[str, Any]:
    """What the migration would do and free, read only."""
    from . import chunk_text, part_store
    root = Path(root)
    names = sorted(names) if names else _held_names(root)
    b1 = part_store.migrate(root, names, dry_run=True, log=lambda m: None)
    b2 = chunk_text.survey(root)
    readers = {n: r for n, r in b2.get("readers", {}).items() if n in names}
    b2_freed = sum(int(r.get("freed_bytes", 0) or 0) for r in readers.values())
    return {
        "collections": names,
        "b1": b1, "b2": {**b2, "readers": readers},
        "b1_freed_bytes": int(b1.get("freed", 0)), "b2_freed_bytes": b2_freed,
        "freed_bytes": int(b1.get("freed", 0)) + b2_freed,
        "peak_extra_bytes": max((int(r.get("peak_extra_bytes", 0) or 0) for r in readers.values()), default=0),
        "apart": b1.get("apart", []),
    }


def apply(root: Path, *, confirm_bytes: int, names: list[str] | None = None,
          lock: Callable[[str], Any] = lambda n: None,
          log: Callable[[str], None] = print) -> dict[str, Any]:
    """The migration, after the operator's yes to `confirm_bytes` — the dry
    run's `freed_bytes`, recomputed here and compared: another number refuses,
    nothing written. `lock(name)` takes each collection's write lock (the
    command's: a collection the worker runs refuses)."""
    from . import chunk_text, part_store
    root = Path(root)
    p = plan(root, names=names)
    if int(confirm_bytes) != p["freed_bytes"]:
        raise Refused(f"the plan frees {p['freed_bytes']} bytes now, not {confirm_bytes}: run the dry run "
                      f"again and confirm its number; nothing was changed")
    for n in p["collections"]:
        lock(n)
    out: dict[str, Any] = {"collections": p["collections"], "confirmed_bytes": int(confirm_bytes)}
    out["b1"] = part_store.migrate(root, p["collections"], dry_run=False, log=log)
    out["b2"] = {}
    for n in sorted(p["b2"]["readers"]):
        out["b2"][n] = chunk_text.migrate(root, n, dry_run=False, log=log)
    return out
