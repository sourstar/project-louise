"""One large chat model on the card at a time (operator, 2026-11-29, "1 plus 2").

Held here: every 30B-class chat model staged for LocalAI (the 35B, the four
Lightning arms, the two Qwen4 arms, the summaries' 35B) carries LocalAI's own
`concurrency_groups: ["louise-large-chat"]` — LocalAI then unloads the other
before loading one of them, whoever asks, LocalAI's own page included — and no
smaller chat model does, so the small ones keep loading beside a large one."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "deploy" / "vega" / "stage" / "models"
GALLERY = ROOT / "deploy" / "vega" / "stage" / "gallery"
GROUP = ["louise-large-chat"]
LARGE = ["louise-chat-qwen3.6-35b-a3b", "louise-chat-nemotron-lightning-q4", "louise-chat-nemotron-lightning-q4-mtp",
         "louise-chat-nemotron-lightning-q4-dflash", "louise-chat-nemotron-lightning-q4-dspark",
         "louise-chat-qwen4-35b-a3b", "louise-chat-qwen4-35b-a3b-hc16",
         "louise-chat-qwen4-35b-a3b-mtp"]


def _read(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return json.loads(text[text.index("{"):])


@pytest.mark.parametrize("name", LARGE)
def test_a_large_chat_model_is_in_the_group(name):
    assert _read(MODELS / f"{name}.yaml")["concurrency_groups"] == GROUP


def test_the_summaries_35b_is_in_the_group():
    entry = json.loads((GALLERY / "louise-sum-qwen3.6-35b-a3b.json").read_text(encoding="utf-8"))
    assert entry["overrides"]["concurrency_groups"] == GROUP


def test_no_smaller_chat_model_is_in_it():
    for path in sorted(MODELS.glob("louise-chat-*.yaml")):
        if path.stem in LARGE:
            continue
        assert "concurrency_groups" not in _read(path), f"{path.stem} would unload a large chat model"
