"""Patch 0069 / llama.cpp 1064: context on demand keeps a multimodal projector that reads images.

2026-12-26: the figures load of Nemotron 3 Embed 1B could not take `context_on_demand` (München's option 2A
failed to load at 06:38Z): patch 1011's load refused any mmproj. The projector is the model's, not the
context's, so only an audio-generating one, and speculative decoding, stay refused
(docs/notes/context-on-demand-projector.md).
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
MAIL = "v520/engine/0069-fix-llama-cpp-context-on-demand-keeps-a-multimodal-p.patch"
INNER = "backend/cpp/llama-cpp/patches/1064-server-context-on-demand-keeps-a-reading-projector.patch"


def _mail() -> str:
    return (PATCHES / MAIL).read_text(encoding="utf-8")


def _inner(path: str) -> tuple[list[str], list[str]]:
    """The lines the inner patch removes from and adds to one file."""
    blocks = _mail().split("\n+diff --git ")
    block = next(b for b in blocks if b.startswith(f"a/{path} "))
    lines = [l[1:] for l in block.splitlines() if l.startswith("+")]
    return ([l[1:] for l in lines if l.startswith("-") and not l.startswith("---")],
            [l[1:] for l in lines if l.startswith("+") and not l.startswith("+++")])


def test_the_one_series_carries_it_after_the_tekken_split() -> None:
    entries = [l.strip() for l in (PATCHES / "series").read_text(encoding="utf-8").splitlines()]
    assert MAIL in entries
    assert entries.index(MAIL) == entries.index(
        "v520/engine/0068-fix-llama-cpp-the-tekken-pixtral-split-runs-without-.patch") + 1


def test_the_mail_creates_the_inner_patch_on_the_server_only() -> None:
    mail = _mail()
    assert f"+++ b/{INNER}" in mail
    touched = {l.split(" b/", 1)[1] for l in mail.splitlines() if l.startswith("+diff --git ")}
    assert touched == {"tools/server/server-context.cpp", "tools/server/README.md",
                       "tools/server/tests/unit/test_context_on_demand.py"}


def test_the_projector_is_no_longer_refused_but_audio_generation_and_a_draft_are() -> None:
    gone, added = _inner("tools/server/server-context.cpp")
    assert any("has_mmproj" in l and "context_on_demand" in l for l in gone), "the refusal of any mmproj is lifted"
    body = "\n".join(added)
    assert "if (params_base.context_on_demand && has_spec) {" in body
    assert "if (params_base.context_on_demand && has_cap_tts()) {" in body
    assert "has_mmproj" not in body


def test_it_ships_the_cpu_tests() -> None:
    _gone, added = _inner("tools/server/tests/unit/test_context_on_demand.py")
    body = "\n".join(added)
    assert "def test_a_multimodal_projector_is_kept_while_the_context_comes_and_goes" in body
    assert "def test_a_projector_that_generates_audio_is_still_refused" in body
