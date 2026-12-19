"""Patch 0066 / llama.cpp 1061: an empty KV cache places a task from cell 0.

A stateless task (an embedding) empties its cells but the cache's head stayed
where the previous task ended, so the cells a text took, n_kv and the shapes of
KQ, softmax and KQV depended on what was embedded before it (Nemotron 3.5.1 is
mistral3, non-causal, and keeps a cache). Invariant 12: the same input must give
the same bytes whatever came before it.
"""
from __future__ import annotations

import re
from pathlib import Path

PATCHES = Path(__file__).resolve().parents[1] / "deploy" / "localai" / "patches"
MAIL = "v520/engine/0066-fix-llama-cpp-an-empty-KV-cache-places-a-task-from-c.patch"
INNER = "backend/cpp/llama-cpp/patches/1061-kv-cache-empty-starts-at-zero.patch"


def _mail() -> str:
    return (PATCHES / MAIL).read_text(encoding="utf-8")


def test_the_one_series_carries_it() -> None:
    entries = [l.strip() for l in (PATCHES / "series").read_text(encoding="utf-8").splitlines()]
    assert MAIL in entries


def test_the_mail_creates_the_inner_patch() -> None:
    assert f"+++ b/{INNER}" in _mail()


def test_an_empty_cache_resets_the_head_before_the_upstream_heuristic() -> None:
    added = [l[2:] for l in _mail().splitlines() if l.startswith("++") and not l.startswith("+++")]
    body = "\n".join(added)
    reset = re.search(r"if \(cells\.get_used\(\) == 0\) \{\s*head_cur = 0;", body)
    assert reset, "the inner patch must start an empty cache at cell 0"
    # its hunk is in find_slot, just before the upstream `head > used + 2*n_tokens` heuristic
    assert "+@@ " in _mail() and "llama_kv_cache::find_slot" in _mail()
    context = [l[2:] for l in _mail().splitlines() if l.startswith("+ ")]
    assert any("if we have enough unused cells before the current head" in l for l in context)
