"""RAGE's deletion signal (app/rage/gone.py): one rule, one text, for every
dated-run plugin — never a second copy in a plugin (docs/notes/rage.md §1,
the ingestion rule)."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from app.rage import gone

APP = Path(__file__).resolve().parents[1] / "app"


def test_no_plugin_writes_its_own_withdrawn_text():
    import re
    text = re.compile(r"run \{[^}]*\} no longer holds")     # the signal's own words, as wikipedia wrote them
    own = [str(p.relative_to(APP)) for p in (APP / "plugins").rglob("*.py")
           if text.search(p.read_text(encoding="utf-8"))]
    assert own == [], "a dated run's deletion signal is RAGE's (app/rage/gone.py)"


def test_the_withdrawn_ref_keeps_wikipedias_bytes():
    r = gone.withdrawn("wikipedia", "7", "/x", origin="trwiki", run="20261101", before="20261001",
                       what="page 7", extra={"lang": "tr"})
    assert r.error == "withdrawn: trwiki's run 20261101 no longer holds page 7 (its run 20261001 did)"
    assert r.deleted and r.extra == {"reason": "withdrawn", "lang": "tr"} and r.scope == "document"


def test_the_previous_run_is_the_newest_usable_one_before(tmp_path):
    for run in ("20260901", "20261001", "20261101", "20261201", "notarun"):
        (tmp_path / run).mkdir()
    assert gone.previous_run(tmp_path, "20261201", lambda r: r != "20261101") == "20261001"
    assert gone.previous_run(tmp_path, "20260901", lambda r: True) is None
    assert gone.previous_run(tmp_path / "none", "20261201", lambda r: True) is None


def test_the_bitmap_keeps_each_part_at_its_own_span():
    b = gone.IdBitmap((0, 1_000_000_000))
    b.add(np.array([3, 1_000_000_031]))
    assert b.has(np.array([3, 4, 1_000_000_031, 31])).tolist() == [True, False, True, False]
    assert sum(len(x) for x in b._bits) < 16, "a far base costs its own span only"
