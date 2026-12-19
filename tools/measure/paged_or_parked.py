#!/usr/bin/env python3
"""PAGED OR PARKED: the evidence, summed (operator, 2026-12-10, through
München: "For moe model paging might be preferable, however it's your call,
do some logging of only augusto and admin to collect some evidence and decide
in some days"; docs/notes/paged-or-parked.md).

Reads the admin's question traces (`state/query-traces/*.jsonl`,
app/ask/query_trace.py `models_used`) and prints, per model and per the state the
question met it in (resident / paged / parked / cold), how many uses, the
time to the model's first useful output (median, p90, max) and the bytes its
process took back on the card (median). Nothing is asked of the node: the
files are read as they are.

    python3 -I tools/measure/paged_or_parked.py [TRACES_DIR] [--since YYYY-MM-DD] [--json]
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

MIB = 1 << 20
#: app/engines/gpu.py GpuProcess.PUSHED_OUT_FLOOR (this tool runs with -I, outside the app)
PUSHED_OUT_FLOOR = 256 << 20


def state_of(u: dict) -> str:
    """The state the entry says, but a `paged` written before 2026-12-11 is
    judged again (app/ask/query_trace.py `_state`). Those lines have no `rest_bytes`.
    They said `paged` for any 256 MiB in host memory, and the 9B chat holds
    680.9 MB there by design. Judged again by the rule kept where the rest is
    unknown: more of it in host memory than on the card."""
    state = u.get("state") or "unread"
    card, host = u.get("card_bytes_before"), u.get("host_bytes_before")
    if state == "paged" and "rest_bytes" not in u and isinstance(card, int) and isinstance(host, int):
        return "paged" if host >= PUSHED_OUT_FLOOR and host > card else "resident"
    return state


def uses(files: list[Path]) -> list[dict]:
    """Every `models_used` entry of every line; a line that does not parse is
    skipped (a trace cut by a full disk is one)."""
    out: list[dict] = []
    for f in files:
        for raw in f.read_text(errors="replace").splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            got = line.get("models_used")
            if not isinstance(got, list):
                continue
            for u in got:
                if isinstance(u, dict) and u.get("model"):
                    out.append({**u, "kind": line.get("kind"), "started": line.get("started")})
    return out


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def summary(entries: list[dict]) -> list[dict]:
    """One row per (model, state): n, the first output's median, p90 and max
    in ms, the bytes moved back's median in MiB — from the uses that have
    them (a use with no ask, or no answer, has no time)."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for u in entries:
        groups.setdefault((u["model"], state_of(u)), []).append(u)
    rows = []
    for (model, state), us in sorted(groups.items()):
        times = [float(u["first_output_ms"]) for u in us if isinstance(u.get("first_output_ms"), (int, float))]
        back = [int(u["moved_back_bytes"]) for u in us if isinstance(u.get("moved_back_bytes"), int)]
        rows.append({"model": model, "state": state, "n": len(us), "timed": len(times),
                     "first_output_ms_median": round(statistics.median(times), 1) if times else None,
                     "first_output_ms_p90": round(_pct(times, 0.9), 1) if times else None,
                     "first_output_ms_max": round(max(times), 1) if times else None,
                     "moved_back_mib_median": round(statistics.median(back) / MIB, 1) if back else None})
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("traces", nargs="?", default="/data/state/query-traces",
                    help="the traces directory: <LOUISE_ROOT>/state/query-traces (app/ask/query_trace.py trace_dir)")
    ap.add_argument("--since", help="the first UTC day read (YYYY-MM-DD)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    files = sorted(Path(a.traces).glob("*.jsonl"))
    if a.since:
        files = [f for f in files if f.stem >= a.since]
    rows = summary(uses(files))
    if a.json:
        print(json.dumps(rows, indent=1))
        return 0
    print(f"{len(files)} day(s) of traces, {sum(r['n'] for r in rows)} model uses")
    print(f"{'model':40} {'state':9} {'n':>4} {'timed':>5} {'median ms':>10} {'p90 ms':>9} {'max ms':>9} {'back MiB':>9}")
    for r in rows:
        f = lambda v: "-" if v is None else f"{v:,.1f}"
        print(f"{r['model'][:40]:40} {r['state']:9} {r['n']:>4} {r['timed']:>5} {f(r['first_output_ms_median']):>10} "
              f"{f(r['first_output_ms_p90']):>9} {f(r['first_output_ms_max']):>9} {f(r['moved_back_mib_median']):>9}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
