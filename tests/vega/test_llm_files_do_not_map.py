"""No model on the node loads with mmap.

The language models first (the operator, 2026-12-21, "remove it", after a 39 s
cold load of the 35B: ZFS serves a mapped file's page faults at ~0.7 GB/s and
a plain read at ~4.5 GB/s; set live by München on the node's 48 LLM files),
then every model (the operator, 2026-12-22, "remove mmap for any model"; set
live by München on all 41 LocalAI model files, the embedders' and rerankers'
runs gated again: Nemotron 2798b16a / ee74c934 exact, qwen3-embedding-4b
b730eea6, MedCPT 39492e71 / e9170862, bge-m3 63d902ef, each 16/16).

Every staged file that states `mmap` states false, model file and gallery
entry alike, so a regeneration or a gallery install does not bring the
mapping back. `mmap` is one of a run's load options
(tests/vega/test_staged_options_stated.py): a file that changes it is a new
run, and gated again before it writes a vector."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

STAGE = Path(__file__).resolve().parents[2] / "deploy" / "vega" / "stage"
LLM = ("louise-chat-", "louise-describe-", "louise-sum-", "louise-translate-",
       "louise-ocr-", "index-translate-")      # staged from the node, 2026-12-21


def _llm_files() -> list[Path]:
    return sorted(p for d, ext in (("models", ".yaml"), ("gallery", ".json"))
                  for p in (STAGE / d).glob(f"*{ext}") if p.name.startswith(LLM))


def _body(path: Path) -> dict:
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))["overrides"]
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_the_language_model_files_are_found():
    names = [p.name for p in _llm_files()]
    assert len(names) >= 55
    assert {"louise-ocr-glm-ocr-it.yaml", "louise-ocr-qwen3-vl-8b.yaml", "index-translate-9b.yaml"} <= set(names)
    assert "louise-chat-qwen3.6-35b-a3b.yaml" in names and "louise-chat-qwen3.6-35b-a3b.json" in names


@pytest.mark.parametrize("path", _llm_files(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_a_language_model_loads_without_mmap(path):
    assert _body(path)["mmap"] is False


def _all_files() -> list[Path]:
    return sorted(p for d, ext in (("models", ".yaml"), ("gallery", ".json"))
                  for p in (STAGE / d).glob(f"*{ext}"))


@pytest.mark.parametrize("path", _all_files(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_no_staged_model_maps_its_file(path):
    body = _body(path)
    if isinstance(body, dict) and "mmap" in body:
        assert body["mmap"] is False, "the operator, 2026-12-22: remove mmap for any model"
