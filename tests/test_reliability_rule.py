"""CLAUDE.md's rule, "EVERY MACHINE-MADE CONTENT NAMES ITS AUTHOR AND CARRIES
A MEASURED RELIABILITY INDEX" (the operator, 2026-12-12: "This reliability
index must become a design rule for all the machine generated contents (does
not apply to embeddings) … The generally adopted index for a model should be
derived by some profiling and not just guessed"; 02 §2.10,
docs/notes/reliability-index.md §10).

What a test can hold:
- every annotations claim names its author (`method`), and a model's names
  its weights and prompt;
- every method the step-sister writer makes yields her author tag;
- an index entry is counts from a campaign — never R, never an interval,
  never without units or a rubric;
- no page shows a maker's own `confidence` as if it were R.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.hold import annotations as ann
from app.hold import reliability as rel
from app.hold import step_create
from app.hold.annotations import AnnotationsError
from app.hold.codex import CodexError
from tests.hold.test_annotations import a_claim
from tests.hold.test_reliability import _entry

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("method", [None, {}, {"kind": "guess"},
                                    {"kind": "matcher", "id": "x"},
                                    {"kind": "model", "id": "x", "version": 1}])
def test_a_claim_that_does_not_name_its_author_is_refused(method):
    c = a_claim()
    ann.check_claim(c, target_plugin="pubmed")
    c["method"] = method
    with pytest.raises(AnnotationsError, match="method"):
        ann.check_claim(c, target_plugin="pubmed")


def test_every_method_the_step_sister_writer_makes_names_her_author():
    prompt = "Describe what is visible in this image."
    run = SimpleNamespace(weights="sha256:" + "1" * 64, engine={"image": "x"})
    settings = {"prompt": prompt, "decoding": {"seed": 0, "max_tokens": 512},
                "input": {"max_side": 1024, "format": "png", "resizer": "pillow/lanczos"}}
    m = step_create.method(run, config="sha256:" + "3" * 64, label="Qwen3.6-35B-A3B",
                           set_id="sha256:" + "b" * 64, precision="Q4_K_M", settings=settings)
    assert rel.author_of(m) == {"kind": "model", "id": "Qwen3.6-35B-A3B", "model": "sha256:" + "1" * 64,
                                "prompt": "sha256:" + hashlib.sha256(prompt.encode()).hexdigest()}
    check = "Correct the description where it disagrees with the record."
    m = step_create.method(run, config="sha256:" + "3" * 64, label="Qwen3.6-35B-A3B",
                           set_id="sha256:" + "b" * 64, precision="Q4_K_M",
                           settings=dict(settings, check={"prompt": check}))
    assert rel.author_of(m)["prompt"] == rel.prompts_digest(
        {"describe": hashlib.sha256(prompt.encode()).hexdigest(),
         "check": hashlib.sha256(check.encode()).hexdigest()}), "every prompt the model answers"


@pytest.mark.parametrize("change", [
    lambda e: e.update(R="0.81"),                       # a number set by hand
    lambda e: e.update(interval=["0.79", "0.82"]),
    lambda e: e.update(units=[]),                       # no campaign
    lambda e: e.pop("rubric"),                          # nothing it was scored against
    lambda e: e.pop("sample"),
])
def test_an_index_entry_is_counts_from_a_campaign_never_a_number(change):
    e = _entry()
    rel.validate([e])
    change(e)
    with pytest.raises(CodexError):
        rel.validate([e])


def test_no_page_shows_a_makers_confidence():
    """A claim's `confidence` is its maker's figure (09 §9.5, amended
    2026-12-12), not R: the templates and the page scripts never show it."""
    shown = [str(p.relative_to(ROOT)) for d in ("app/templates", "app/static")
             for p in sorted((ROOT / d).rglob("*")) if p.suffix in {".html", ".js"}
             and "vendor" not in p.parts
             and re.search(r"\bconfidence\b", p.read_text(encoding="utf-8", errors="replace"))]
    assert shown == [], f"a page shows a maker's confidence: {shown}"
