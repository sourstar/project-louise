"""The language models load without mmap; the embedders and rerankers keep it
(the operator, 2026-12-21, "remove it", after a 39 s cold load of the 35B:
ZFS serves a mapped file's page faults at ~0.7 GB/s and a plain read at
~4.5 GB/s; set live by München on the node's 48 LLM files).

Every staged chat, describe, summary and translate file, both its model file
and its gallery entry, states `mmap: false`, so a regeneration or a gallery
install does not bring the mapping back. A file that is an embedder's or a
reranker's keeps the value it states: `mmap` is one of its load options, so
it is part of its run (tests/vega/test_staged_options_stated.py), and changing
it would move a gated run."""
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


@pytest.mark.parametrize("path", sorted(p for p in (STAGE / "models").glob("*.yaml")
                                        if p.name.startswith(("vega-", "louise-rerank-"))),
                         ids=lambda p: p.stem)
def test_an_embedder_or_reranker_keeps_the_mmap_its_run_states(path):
    body = _body(path)
    assert body.get("mmap", True) is True, "mmap is one of its load options: changing it moves its run"
