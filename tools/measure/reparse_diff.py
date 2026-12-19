"""What differs, field by field, between a HELD record line and the line its
origin re-parses to now (records-vs-origin's "failed", 03 §3.2): read-only.

    python -m tools.measure.reparse_diff <collection> --origin DIR uid [uid …]
    python -m tools.measure.reparse_diff <collection> --origin DIR --from-check records-check.json

For each uid: the shard that holds it (`Snapshot.shards_of`), its held line,
the re-parse through the check's own path (`louise._reparse_from`), and the
top-level keys that differ with both values (long ones cut), and inside
`sections` / `extra` / `figures` / `origin_gaps` the first differing entry.
Writes nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _short(v: Any, n: int = 300) -> str:
    s = json.dumps(v, ensure_ascii=False, sort_keys=True)
    return s if len(s) <= n else s[:n] + f"… ({len(s)} chars)"


def diff(held: dict, got: dict) -> list[str]:
    out: list[str] = []
    for k in sorted(set(held) | set(got)):
        a, b = held.get(k, "<absent>"), got.get(k, "<absent>")
        if a == b:
            continue
        if isinstance(a, list) and isinstance(b, list):
            i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            out.append(f"  {k}: lengths {len(a)} / {len(b)}; first difference at [{i}]:\n"
                       f"    held {_short(a[i] if i < len(a) else '<none>')}\n"
                       f"    now  {_short(b[i] if i < len(b) else '<none>')}")
        elif isinstance(a, dict) and isinstance(b, dict):
            for kk in sorted(set(a) | set(b)):
                if a.get(kk, "<absent>") != b.get(kk, "<absent>"):
                    out.append(f"  {k}.{kk}:\n    held {_short(a.get(kk, '<absent>'))}\n"
                               f"    now  {_short(b.get(kk, '<absent>'))}")
        else:
            out.append(f"  {k}:\n    held {_short(a)}\n    now  {_short(b)}")
    return out


def main(argv: list[str] | None = None) -> int:
    from app.surfaces import louise
    from app.node import node_create
    from app.ask import figures
    from app.hold import collection as col, seed
    from app.pack import records as pack_records
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("collection")
    ap.add_argument("uids", nargs="*")
    ap.add_argument("--origin", type=Path, required=True)
    ap.add_argument("--from-check", type=Path, help="a records-check JSON: its records-vs-origin `failed` uids")
    ap.add_argument("--root", type=Path, default=None)
    a = ap.parse_args(argv)
    root = Path(a.root or node_create._default_root())
    name, codex = col.resolve(root, a.collection)
    uids = list(a.uids)
    if a.from_check:
        got = json.loads(a.from_check.read_text())
        for o in (got.get("outcomes") or got.get("checks") or []):
            if o.get("check") == "records-vs-origin":
                uids += list((o.get("detail") or {}).get("failed") or [])
    snap = seed.latest_snapshot(root, name)
    shard_dir = col.shard_dir_of(root, name)
    reparse = louise._reparse_from(codex, name, a.origin)
    for uid in uids:
        held = figures.record_of(shard_dir, snap, uid, getattr(codex.slicing, "order", None) or "bytes")
        print(f"== {uid}")
        if held is None:
            print("  not found in the latest snapshot")
            continue
        rec, part = held[0], getattr(held[1], "path", held[1])
        try:
            line = reparse(uid, rec.get("origin"))
        except Exception as e:  # noqa: BLE001 — said, the next one read
            print(f"  re-parse failed: {type(e).__name__}: {e}")
            continue
        now = json.loads(line)
        lines = diff(rec, now)
        print(f"  part {part}; origin {rec.get('origin')}")
        print("\n".join(lines) if lines else "  identical")
    return 0


if __name__ == "__main__":
    sys.exit(main())
