"""How long Cellar takes to COUNT a listing window, by the size of the piece
asked (the operator, 2026-12-02: "Use a proper timeout according to the
request then"; architecture's "B": a window whose count times out is split
until a piece answers). Read-only: count queries only, nothing written.

A listing window is a CELEX year in one language (`cellar._window`: every
CELEX opening `3<year>` or `0<year>`). A CELEX carries no month, so a window
splits by its CELEX PREFIX: the sector (`3<year>`, `0<year>`), then the type
letter (`32004R`, `32004L`, …), then the number's leading digits
(`32004R0`, `32004R1`, …).

    python -m tools.measure.cellar_count_times --year 2004 --lang it fr nl pt \\
        --depth 2 --timeout 600

Prints one line per piece: its prefix, its count, the seconds it took (or
"timed out"/the error), then per depth the p50, p95 and max. The bound a
piece of that depth should get is a small multiple (2–3×) of its p95.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time

#: the CELEX type letters of sector 3 (acts) and the consolidations' sector 0
TYPES = ("R", "L", "D", "F", "H", "A", "C", "E", "J", "K", "Q", "S", "X", "Y", "M", "O", "G", "B")


def prefix_window(prefix: str, languages: tuple[str, ...]) -> str:
    """`cellar._window`, the CELEX filtered by one prefix instead of a year."""
    from app.acquire import cellar
    from app.plugins.eurlex.source import LANGUAGES
    values = " ".join(f"<{cellar._LANGUAGE_URI}{LANGUAGES[lang]}>" for lang in languages)
    return (f"  ?work cdm:resource_legal_id_celex ?celex .\n"
            f"  FILTER(STRSTARTS(STR(?celex), \"{prefix}\"))\n"
            f"  ?expr cdm:expression_belongs_to_work ?work ; cdm:expression_uses_language ?language .\n"
            f"  VALUES ?language {{ {values} }}\n"
            f"  ?manif cdm:manifestation_manifests_expression ?expr ; cdm:manifestation_type ?type .\n"
            f"  FILTER(STR(?type) IN ({', '.join(chr(34) + f + chr(34) for f in cellar.FORMS)}))\n")


def count_of(prefix: str, languages: tuple[str, ...]) -> str:
    from app.acquire import cellar
    return (cellar._PREFIXES + "SELECT (COUNT(*) AS ?n) WHERE {\n SELECT DISTINCT ?celex ?language WHERE {\n"
            + prefix_window(prefix, languages) + " }\n}")


def pieces(year: int, depth: int) -> list[tuple[int, str]]:
    """(depth, prefix) for every piece down to `depth`: 0 the sectors, 1 the
    type letters, 2 the first digit of the number."""
    out = [(0, f"3{year:04d}"), (0, f"0{year:04d}")]
    if depth >= 1:
        out += [(1, f"3{year:04d}{t}") for t in TYPES]
    if depth >= 2:
        out += [(2, f"3{year:04d}{t}{d}") for t in ("R", "L", "D") for d in "0123456789"]
    return out


def main(argv: list[str] | None = None) -> int:
    import httpx

    from app.acquire import cellar
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--lang", nargs="+", required=True)
    ap.add_argument("--depth", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=600.0, help="this measurement's own bound, seconds")
    ap.add_argument("--base", default="https://publications.europa.eu", help="Cellar (specs.EURLEX_SPEC)")
    a = ap.parse_args(argv)
    cellar.SPARQL_TIMEOUT_S = a.timeout
    took: dict[int, list[float]] = {}
    with httpx.Client(timeout=a.timeout) as client:
        for lang in a.lang:
            for depth, prefix in pieces(a.year, a.depth):
                t0 = time.monotonic()
                try:
                    rows = cellar.sparql(client, a.base, count_of(prefix, (lang,)), what=f"the count of {prefix}",
                                         charge=lambda n: None)
                    n = rows[0]["n"]["value"] if rows else "?"
                    s = time.monotonic() - t0
                    took.setdefault(depth, []).append(s)
                    print(f"{lang} d{depth} {prefix:<12} n={n:<7} {s:7.1f} s", flush=True)
                except Exception as e:  # noqa: BLE001 — said, the next piece asked
                    print(f"{lang} d{depth} {prefix:<12} {type(e).__name__}: {str(e)[:120]} "
                          f"({time.monotonic() - t0:.0f} s)", flush=True)
    for depth, xs in sorted(took.items()):
        xs.sort()
        p95 = xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]
        print(f"depth {depth}: {len(xs)} answered; p50 {statistics.median(xs):.1f} s, p95 {p95:.1f} s, "
              f"max {xs[-1]:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
