"""MEASUREMENT (read-only), the gate before F1-F6 deploys (architecture,
2026-12-03; restated 2026-12-17): ONE language listed over EVERY window — the
no-year window and FIRST_YEAR..this year — at the deployed bounds
(COUNT_TIMEOUT_S, PAGE_TIMEOUT_S), each window's count and page times printed,
and the union of its CELEX compared, CELEX for CELEX, with a kept union (the
11-27 listing's), each difference named.

    python -m tools.measure.listing_union_gate --lang it \\
        --kept /path/to/kept-it.txt --out /path/to/it-union.txt

`--kept`: one CELEX per line (or JSONL with a "celex" key). Without it only
the listing and its times are printed. Nothing is written but `--out`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path


def read_kept(path: Path) -> set[str]:
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        out.add(json.loads(line)["celex"] if line.startswith("{") else line)
    return out


def list_window(client, base: str, year: int, lang: str) -> tuple[int | None, float, list[float], set[str], str]:
    """(count, count seconds, page seconds, CELEX, error) of one window."""
    from app.acquire import cellar
    t = time.monotonic()
    try:
        rows = cellar.sparql(client, base, cellar.count_query(year, (lang,)),
                             what=f"the count of {year}", charge=lambda n: None,
                             bound_s=cellar.COUNT_TIMEOUT_S)
        n = int(rows[0]["n"]["value"])
    except Exception as e:  # noqa: BLE001 — a measurement names every failure
        return None, time.monotonic() - t, [], set(), f"count: {type(e).__name__}: {e}"
    count_s = time.monotonic() - t
    pages: list[float] = []
    celex: set[str] = set()
    for offset in range(0, n, cellar.PAGE):
        t = time.monotonic()
        try:
            rows = cellar.sparql(client, base, cellar.page_query(year, (lang,), offset, force=True),
                                 what=f"page {offset} of {year}", charge=lambda n: None,
                                 bound_s=cellar.PAGE_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001
            pages.append(time.monotonic() - t)
            return n, count_s, pages, celex, f"page {offset}: {type(e).__name__}: {e}"
        pages.append(time.monotonic() - t)
        celex.update(r["celex"]["value"] for r in rows)
    return n, count_s, pages, celex, ""


def main(argv: list[str] | None = None) -> int:
    import httpx
    from app.acquire import cellar
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", required=True)
    ap.add_argument("--base", default="https://publications.europa.eu")
    ap.add_argument("--kept", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--last-year", type=int, default=dt.date.today().year)
    a = ap.parse_args(argv)
    union: set[str] = set()
    failed = 0
    with httpx.Client() as client:
        for year in [cellar.NO_YEAR, *range(cellar.FIRST_YEAR, a.last_year + 1)]:
            n, cs, ps, celex, err = list_window(client, a.base, year, a.lang)
            union |= celex
            failed += bool(err)
            pmax = f"{max(ps):.1f}" if ps else "-"
            print(f"{year:04d} n={n} rows={len(celex)} count={cs:.1f}s pages={len(ps)} "
                  f"page_max={pmax}s {err}".rstrip(), flush=True)
    print(f"union {len(union)} CELEX, {failed} window(s) failed")
    if a.out:
        a.out.write_text("".join(c + "\n" for c in sorted(union)), encoding="utf-8")
    if a.kept:
        kept = read_kept(a.kept)
        only_new, only_kept = sorted(union - kept), sorted(kept - union)
        print(f"kept {len(kept)}; only in this listing {len(only_new)}; only in the kept {len(only_kept)}")
        for c in only_new:
            print(f"+ {c}")
        for c in only_kept:
            print(f"- {c}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
