"""How many of wikipedia's manifest rows the records build would REFUSE as
sorting between closed parts (02 §2.2), and where — read-only.

München, 2026-12-09: the monthly update failed at step records on
'1000080371867' sorts between closed parts, before '1000080371872' (the
first id of lang=en/pages=80M/00044). A page new to the run with an OLD page
id (a draft promoted, an undeletion, a redirect turned into an article) has
no place under the count cut: a closed part is never refilled.

It applies the build's own rule (app/pack/build.py, the walk at "sorts
between closed parts"): within a slice, the first closed part whose last id
is >= the record's id; the record is REFUSED when its id is below that
part's first id. Ids inside a part's range are placed in it; ids past the
slice's last closed part are appended (the normal new page).

Inputs, the build's own: the closed parts of the latest published snapshot
(`seeder.current_snapshot` + `snapshot.closed_parts`, as app/hold/records.py
takes them) and the manifest rows the plan keeps (`in_scope` and no error,
sliced by the scheme's hint, app/pack/build.py `_plan_window`). Not applied:
the snapshot cutoff, which skips a few records later in the build (an
over-count at most).

Bounded memory: the manifest is walked in rowid windows; only the closed
parts' bounds (~26,000 pairs) are held. Nothing is written.

    PYTHONPATH=/srv python /srv/tools/wikipedia_inserted_ids.py [--collection wikipedia] [--lang en]
"""
from __future__ import annotations

import argparse
import bisect
import sqlite3
import sys
import time
from pathlib import Path

from app.engines import collections as collections_mod
from app.hold import records as hold_records
from app.hold import snapshot as sn
from app.pack import slicing
from app.share import seeder

WINDOW = 50_000
EXAMPLES = 3


def closed_bounds(shard_dir: Path, rps: int) -> tuple[str | None, dict[str, tuple[list[int], list[int], list[int]]]]:
    """(snapshot id, {slice: (lasts, firsts, part numbers)}), sorted by part number."""
    snap = seeder.current_snapshot(shard_dir)
    out: dict[str, tuple[list[int], list[int], list[int]]] = {}
    for slice_, parts in sn.closed_parts(snap, rps).items():
        ns = sorted(parts)
        out[slice_] = ([int(parts[n][1]) for n in ns], [int(parts[n][0]) for n in ns], ns)
    return (getattr(snap, "snapshot_id", None) if snap is not None else None), out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--collection", default="wikipedia")
    ap.add_argument("--lang", default="en", help="slices lang=<lang>/…; 'all' for every language")
    a = ap.parse_args(argv)

    root = collections_mod.louise_root() / "collections"
    shard_dir, state_dir, _staging = hold_records._paths(root, a.collection)
    manifest = state_dir / "manifest.sqlite"
    rps = slicing.SCHEMES["wikipedia"].records_per_shard
    t0 = time.monotonic()
    snap_id, bounds = closed_bounds(shard_dir, rps)
    print(f"snapshot {snap_id}: {sum(len(b[2]) for b in bounds.values())} closed parts in "
          f"{len(bounds)} slices ({time.monotonic() - t0:.0f} s)", flush=True)
    prefix = None if a.lang == "all" else f"lang={a.lang}/"

    con = sqlite3.connect(f"file:{manifest}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    top = con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
    kept = inside = appended = no_closed = refused = 0
    examples: list[str] = []
    by_slice: dict[str, int] = {}
    lo = 0
    while lo < top:
        hi = lo + WINDOW
        for row in con.execute("SELECT rowid, uid, native_id, title, in_scope, error FROM documents "
                               "WHERE rowid>? AND rowid<=? ORDER BY rowid", (lo, hi)):
            if not row["in_scope"] or row["error"] is not None:
                continue
            try:
                slice_ = slicing.check_slice_name(slicing._wikipedia_hint(row))
                x = int(row["native_id"])
            except Exception:   # noqa: BLE001 — a row the plan would parse for its slice: not counted
                continue
            if prefix is not None and not slice_.startswith(prefix):
                continue
            kept += 1
            b = bounds.get(slice_)
            if b is None:
                no_closed += 1
                continue
            lasts, firsts, ns = b
            i = bisect.bisect_left(lasts, x)
            if i == len(lasts):
                appended += 1
            elif x < firsts[i]:
                refused += 1
                by_slice[slice_] = by_slice.get(slice_, 0) + 1
                if len(examples) < EXAMPLES:
                    examples.append(f"  {row['native_id']} {row['uid']} {row['title']!r}: before "
                                    f"{slice_}/{ns[i]:05d} (first {firsts[i]})"
                                    + (f", after {ns[i - 1]:05d} (last {lasts[i - 1]})" if i else ""))
            else:
                inside += 1
        lo = hi
    con.close()
    print(f"manifest rows the plan keeps{'' if prefix is None else f' in {prefix}*'}: {kept}")
    print(f"  inside a closed part's range (placed in it): {inside}")
    print(f"  past their slice's last closed part (appended): {appended}")
    print(f"  in a slice with no closed part: {no_closed}")
    print(f"  in a GAP between closed parts (refused until 2026-12-09; now re-issue the part below): {refused}")
    for s, n in sorted(by_slice.items(), key=lambda kv: -kv[1])[:10]:
        print(f"    {s}: {n}")
    print("examples:")
    print("\n".join(examples) or "  none")
    print(f"({time.monotonic() - t0:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
