"""Measure LOUVRE_SPEC's demo profile with the real unit (app/acquire/louvre.py
`LouvreUnits._unit`): each ark cl010000000…cl010000999 asked once, its
admitted pictures landed through the Met's loop, and the corpus COUNTED —
notices served and not, pictures named, held, withheld by reason, absent,
bytes of each — for the spec's `profile_labels` and `estimated_bytes`
(Architecture, 2026-12-11, A6: "from a MEASURED demo pass, pictures counted,
not inferred").

    python3 tools/measure/louvre_demo_pass.py OUT_DIR [--rps 1]

It asks the arks in order, one unit at a time, at most `--rps` units a
second (the spec's AIMD starts at 1). An ark the JSON route answers 404 for
is not listed by the sitemap either (the listing names the arks it serves);
the demo profile's filter is the same prefix. Resumable: a held unit is
counted, not asked again.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.acquire import louvre  # noqa: E402
from app.acquire.spec import Endpoint, Transport, TransportError  # noqa: E402
from app.rage import degraded  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--rps", type=float, default=1.0)
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--count", type=int, default=1000)
    a = ap.parse_args()
    ep = Endpoint(transport=Transport.HTTPS, url=louvre.SITE)
    c = collections.Counter()
    why = collections.Counter()
    for i in range(a.first, a.first + a.count):
        ark = f"cl010000{i:03d}"
        dest = a.out / louvre.unit_path(ark)
        if not dest.is_file():
            t0 = time.monotonic()
            try:
                louvre.UNITS._unit(ep, ark, dest, corpus=a.out, lastmod=0)
            except TransportError as e:
                c["not served" if louvre.gone_status(e) else "failed"] += 1
                time.sleep(max(0.0, 1 / a.rps - (time.monotonic() - t0)))
                continue
            time.sleep(max(0.0, 1 / a.rps - (time.monotonic() - t0)))
        c["notices"] += 1
        c["notice bytes"] += dest.stat().st_size
        obj = json.loads(dest.read_bytes())
        mark = degraded.read(dest)
        held_back = {d["part"]: d["why"] for d in (mark or {}).get("withheld") or []}
        lacks = degraded.lacking(mark)
        for p in louvre.picture_names(obj):
            c[f"named {p.role}"] += 1
            f = dest.parent / p.name
            if p.name in held_back:
                c[f"withheld {p.role}"] += 1
                why[held_back[p.name].split(" (")[0]] += 1
            elif p.name in lacks:
                c[f"absent {p.role}"] += 1
            elif f.is_file():
                c[f"held {p.role}"] += 1
                c[f"held bytes {p.role}"] += f.stat().st_size
        c["units with a picture held"] += any((dest.parent / p.name).is_file() for p in louvre.picture_names(obj))
    out = {"counts": dict(sorted(c.items())), "withheld, why": dict(why.most_common())}
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
