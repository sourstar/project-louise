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
    unsized: dict[str, list[str]] = {}
    for r in readers.values():
        for n, tables in (r.get("unsized") or {}).items():
            unsized.setdefault(n, sorted(set(unsized.get(n, [])) | set(tables)))
    finishing = {n: sum(int(t.get("finishing_fragments", 0) or 0) for t in r.get("tables", ()))
                 for n, r in readers.items()}
    return {
        "unsized": unsized,
        # a reader whose earlier run stopped after its swap: the fragments its rewrite
        # still frees, under that run's yes (chunk_text.survey_table)
        "finishing": {n: k for n, k in finishing.items() if k},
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
    if p["unsized"]:
        raise Refused(f"{', '.join(sorted(p['unsized']))}: vector tables without source_hash, so the plan "
                      f"cannot count what B2 would delete there: run `louise hold sisters migrate --prepare` "
                      f"(adds the column, deletes nothing), then the dry run again; nothing was changed")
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


def prepare(root: Path, *, names: list[str] | None = None,
            lock: Callable[[str], Any] = lambda n: None,
            log: Callable[[str], None] = print) -> dict[str, Any]:
    """The step before the yes: `hold vectors source-hashes` (app/hold/
    vector_sources.py `apply`) on every table the plan cannot size — a
    reader's or her WRITER's (the node, 2026-12-21: wikipedia's and
    gutenberg's tables, written before the column, matched none of their
    readers' rows, so B2 counted 0). It adds a column and deletes nothing;
    the dry run after it counts what B2 frees. The node stopped, each
    collection's write lock taken first."""
    from app.store import db
    from . import chunk_text, lock as lock_mod, vector_sources
    root = Path(root)
    p = plan(root, names=names)
    out: dict[str, Any] = {}
    for n in sorted(p["unsized"]):
        lock(n)
    for n in sorted(p["unsized"]):
        c = chunk_text.LOAD(root, n)
        con = db.connect(c)
        try:
            log(f"[sisters] {n}: source_hash on {len(p['unsized'][n])} table(s), nothing deleted")
            out[n] = vector_sources.apply(root, n, c, con, state_dir=lock_mod.state_dir(root, n), log=log)
        finally:
            con.close()
    chunk_text.invalidate()
    return {"prepared": out, "next": "louise hold sisters migrate (the dry run, now sized)"}
