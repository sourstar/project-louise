"""Every VeGa model file states batch, threads, context_size and mmap itself
(the operator, 2026-12-08, "Option A": the files say what LocalAI v5.0.1 sent).

LocalAI v5.2.0 decides each of the four for a file that leaves it unset, and
says so in a ModelOptions field v5.0.1 never sent (core/backend/options.go):
`BatchManaged` (78) for no `batch`, `MMapManaged` (79) for no `mmap`,
`AutoContextTarget` (80) for no `context_size`, `ThreadsManaged` (81) for no
`threads`. For no `mmap` it also flips the value itself: v5.0.1 sent MMap
false, v5.2.0 sends true. A wrapper on older stubs refuses those fields
("cannot name"), and on any stubs the run moves. A file that states all four
gets the same load options from both servers, so its run, statement and gate
carry across the upgrade (RULE 1).
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "deploy" / "vega" / "stage" / "models"


def _vega_files() -> list[Path]:
    out = []
    for path in sorted(MODELS.glob("*.yaml")):
        body = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(body, dict) and str(body.get("backend", "")).startswith("vega-"):
            out.append(path)
    return out


def test_the_staged_vega_files_are_found():
    assert len(_vega_files()) >= 40


@pytest.mark.parametrize("path", _vega_files(), ids=lambda p: p.stem)
def test_a_vega_file_leaves_nothing_to_localai(path):
    body = yaml.safe_load(path.read_text(encoding="utf-8"))
    stated = {"batch": "batch" in (body.get("parameters") or {}) or "batch" in body,
              "threads": "threads" in body, "context_size": "context_size" in body,
              "mmap": "mmap" in body}
    assert all(stated.values()), (f"{path.name} leaves {[k for k, v in stated.items() if not v]} to LocalAI: "
                                  f"v5.2.0 then sends a field v5.0.1 did not, and the run moves")


@pytest.mark.parametrize("name", ["louise-rerank-medcpt", "louise-translate-madlad-torch",
                                  "vega-dar-legal-it", "vega-dar-legal-it-cpu", "vega-jina-v3",
                                  "vega-jina-v3-query", "vega-medcpt-article-ov", "vega-medcpt-article-ov-cpu"])
def test_the_files_that_left_mmap_say_what_v5_0_1_sent(name):
    """v5.0.1 sent MMap false for a file with no `mmap`: the value they now state."""
    body = yaml.safe_load((MODELS / f"{name}.yaml").read_text(encoding="utf-8"))
    assert body["mmap"] is False
