"""THE GATE'S STAMP IS MADE ONCE, IN RAGE (app/rage/scan.py; operator,
2026-12-09, "A+B+C"; docs/notes/rage-scan.md). RAGE's ingestion rule: what
more than one collection does with its origin is built once, and a second
copy in a plugin is a defect. Before it, thirteen plugins built the
discovery gate's (mtime, size) thirteen ways.

A plugin that reads a file's whole-second time itself — `st_mtime`, a
nanosecond time floored to seconds, `getmtime` — is building a stamp of its
own. Nanosecond times kept whole key caches by physical identity (CLAUDE.md:
"Size and mtime may only decide WHEN to look again, or key a cache of
something derived") and are not stamps; they stay."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "app" / "plugins"

#: a whole-second time read by hand
OWN_STAMP = re.compile(r"\bst_mtime\b(?!_ns)|\bgetmtime\b"
                       r"|\bst_mtime_ns\b.*/\s*(1_000_000_000|1000000000|10\s*\*\*\s*9|1e9)\b")

#: (file, a text its line carries) -> why it may
ALLOWED = {
    ("app/plugins/met/source.py", "carried_from="): "the stamp met recorded before RAGE's "
                                                     "(the sum of its files' mtimes), carried",
    ("app/plugins/eurlex/source.py", "st_mtime_ns for s in stats) // 1_000_000_000"):
        "the stamp eurlex recorded before RAGE's (floored from nanoseconds), carried",
}


def _allowed(rel: str, line: str) -> bool:
    return any(rel == f and text in line for f, text in ALLOWED)


def test_no_plugin_builds_its_own_stamp():
    found = []
    for path in sorted(PLUGINS.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if OWN_STAMP.search(code) and not _allowed(rel, code):
                found.append(f"{rel}:{n}: {line.strip()}")
    assert not found, ("a plugin builds the discovery gate's stamp itself — take it from "
                       "app/rage/scan.py (`scan.stamp`, `scan.of_stats`):\n" + "\n".join(found))


def test_every_allowance_is_still_needed():
    """An allowance whose line is gone is removed, so the list cannot hide a
    new site behind an old reason."""
    for (rel, text), why in ALLOWED.items():
        src = (ROOT / rel).read_text(encoding="utf-8")
        hits = [ln for ln in src.splitlines() if OWN_STAMP.search(ln.split("#", 1)[0]) and text in ln]
        assert hits, f"{rel} ({why}): no line needs this allowance any more"


def test_the_gate_records_every_stamp_through_the_racy_rule():
    """Every write of a ref's stamp in discovery goes through
    `scan.recorded`: a stamp written raw would be trusted while its second
    was not over (git's racy-git rule)."""
    src = (ROOT / "app" / "engines" / "discovery.py").read_text(encoding="utf-8")
    raw = [ln.strip() for ln in src.splitlines()
           if re.search(r"(?<!scan\.recorded\()\bref\.mtime\s*,\s*ref\.size", ln)
           and "!=" not in ln]
    assert not raw, "a stamp written without the racy rule:\n" + "\n".join(raw)
    assert src.count("scan.recorded(ref.mtime, now)") >= 7
