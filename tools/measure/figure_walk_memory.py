"""The picture pass's memory over a generated ledger (Architecture's B2 on
4c): the peak RSS a whole walk adds, in a process of its own.

    python tools/measure/figure_walk_memory.py ROWS [--legacy]

prints `{"rows": N, "peak_mib": …}` — the walk's peak RSS over the process's
after-import RSS. `--legacy` loads the ledger whole, as the pass did before
(`origin_figures.held(root, name)`), for the comparison in the commit."""
from __future__ import annotations

import json
import resource
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _rss_mib() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) / 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def _url(i: int) -> str:
    return f"https://collections.louvre.fr/media/cl0100{i:07d}/a{i:07d}-large-image.JPG"


def build(root: Path, rows: int) -> None:
    from app.rage import origin_figures as of
    con = of._connect(root, "louvre", write=True)
    con.execute("BEGIN")
    con.executemany("INSERT INTO pictures VALUES (?, ?, ?, ?, ?, ?)",
                    ((_url(i), f"{i:064x}", 300_000, "image/jpeg", 0, "blake2b:1") for i in range(rows)))
    con.execute("COMMIT")
    con.close()


class _Plugin:
    def origin_figures(self, rec):
        from app.rage.origin_figures import OriginFigure
        return [OriginFigure(1, rec["u"], "© Musée du Louvre", True)]


def walk(root: Path, rows: int, legacy: bool) -> float:
    from app.rage import figure_fetch as ff, origin_figures as of
    base = _rss_mib()
    recs = (((0, i), {"origin_hash": "blake2b:1", "u": _url(i)}) for i in range(rows))
    if legacy:
        held, refused = of.held(root, "louvre"), of.refused(root, "louvre")
        seen = set()
        for _pos, rec in recs:
            seen.add(rec["u"])
            held.get(rec["u"]), refused.get(rec["u"])
    else:
        result = ff.Result()
        assert sum(1 for _ in ff.wanted(_Plugin(), recs, root, "louvre", result)) == 0
        assert result.already == rows and result.unnamed == 0
    return _rss_mib() - base


if __name__ == "__main__":
    rows, legacy = int(sys.argv[1]), "--legacy" in sys.argv
    if "--walk" in sys.argv:
        root = Path(sys.argv[sys.argv.index("--walk") + 1])
        import app.rage.figure_fetch  # noqa: F401 — imported before the baseline
        print(json.dumps({"rows": rows, "legacy": legacy, "peak_mib": round(walk(root, rows, legacy), 1)}))
        sys.exit(0)
    import subprocess
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        t0 = time.monotonic()
        build(root, rows)
        out = subprocess.run([sys.executable, __file__, str(rows), *(["--legacy"] if legacy else []),
                              "--walk", str(root)], capture_output=True, text=True, check=True)
        got = json.loads(out.stdout)
        got["seconds"] = round(time.monotonic() - t0, 1)
        print(json.dumps(got))
