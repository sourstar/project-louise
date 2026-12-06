"""The Qwen4 DESCRIBER (the operator, 2026-12-06: "Option C", R6 of docs/notes/step-read-stage.md): a step-sister's
method on Qwen4's own weights, so the read stage reads in query mode.

Held here: the describer is the Qwen4 chat file but for its name, context, uses, projector and greedy decoding; it
loads the chat file's very .gguf (what the mode rule compares) in the chat file's group; it carries the platform
describer's default settings (unchecked since 2026-12-06: docs/notes/step-sister-authors-amendment.md §3); its install
pins the projector to the chat file's Hub commit with its
sha256, beside the chat file's own weights entry, unchanged."""
import json
from pathlib import Path

from app.hold import model_pass, step_create

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "deploy" / "vega" / "stage" / "models"
GALLERY = ROOT / "deploy" / "vega" / "stage" / "gallery"
NOTE = " ".join((ROOT / "docs" / "notes" / "step-read-stage.md").read_text(encoding="utf-8").split())
COMMIT = "33a60f7aedffa60a622991c2356900ca24506920"
MMPROJ_SHA256 = "96366d806953a079b225b2357bda77c5bed90712d0147e2815f6747667c7bbad"   # the Hub's x-linked-etag


def _text(name: str) -> str:
    return (MODELS / f"{name}.yaml").read_text(encoding="utf-8")


def _read(name: str) -> dict:
    text = _text(name)
    return json.loads(text[text.index("{"):])


CHAT = _read("louise-chat-qwen4-35b-a3b")
DESCRIBER = _read("louise-describe-qwen4-35b-a3b")


def test_the_describer_is_the_chat_file_but_for_name_context_uses_projector_and_greedy_decoding():
    differ = {k for k in set(CHAT) | set(DESCRIBER) if CHAT.get(k) != DESCRIBER.get(k)}
    assert differ == {"name", "context_size", "known_usecases", "mmproj", "parameters"}
    assert DESCRIBER["name"] == "louise-describe-qwen4-35b-a3b" and DESCRIBER["context_size"] == 16384
    assert DESCRIBER["known_usecases"] == ["chat", "vision"]
    assert DESCRIBER["mmproj"] == "llama-cpp/mmproj/qwen4-35b-a3b/mmproj-Qwen4-35B-A3B-f16.gguf"
    p, c = DESCRIBER["parameters"], CHAT["parameters"]
    assert {k for k in p if p[k] != c.get(k)} == {"temperature", "top_p", "top_k", "presence_penalty"}
    assert (p["temperature"], p["top_k"], p["top_p"], p["presence_penalty"], p["repeat_penalty"], p["seed"]) == \
        (0, 1, 1, 0, 1, 0), "greedy, nothing penalised, seeded: what every reading sends, and no penalty it does not"


def test_it_loads_the_chat_file_s_weights_in_its_group_so_query_mode_reads():
    """The mode rule (app/hold/read_stage.py) reads only where a mode's chat model loads the describer's weights
    file: both files, as the node serves them, name the same .gguf."""
    chat, desc = (model_pass.model_file_fields(_text(n))
                  for n in ("louise-chat-qwen4-35b-a3b", "louise-describe-qwen4-35b-a3b"))
    assert desc.weights == chat.weights == "llama-cpp/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M.gguf"
    assert desc.groups == chat.groups == ("louise-large-chat",), "one large model on the card at a time"


def test_it_carries_the_platform_describer_s_default_settings():
    """Greedy with a seed (above), one slot, no prompt cache, and the B70's
    reproducibility mode: DEFAULTS, no longer checked at create (the read gate
    left 2026-12-06), kept so that its own re-reads are stable and a refusal
    comes back the same."""
    assert "parallel:1" in DESCRIBER["options"] and "cache_ram:0" in DESCRIBER["options"]
    assert DESCRIBER["env"].get("GGML_SYCL_ENABLE_DNN") == "0", "invariant 12, Intel SYCL"
    assert step_create.label_of(DESCRIBER["parameters"]["model"], DESCRIBER["name"]) == "Qwen4-35B-A3B-Q4_K_M"


def test_its_install_pins_the_projector_at_the_chat_file_s_commit_beside_the_same_weights():
    body = json.loads((GALLERY / "louise-describe-qwen4-35b-a3b.json").read_text(encoding="utf-8"))
    chat = json.loads((GALLERY / "louise-chat-qwen4-35b-a3b.json").read_text(encoding="utf-8"))
    weights, proj = body["files"]
    assert weights == chat["files"][0], "the chat file's weights entry, byte for byte: one file on disk"
    assert proj == {"filename": DESCRIBER["mmproj"],
                    "uri": f"https://huggingface.co/bartowski/Qwen4-35B-A3B-GGUF/resolve/{COMMIT}/"
                           "mmproj-Qwen4-35B-A3B-f16.gguf",
                    "sha256": MMPROJ_SHA256}
    assert body["name"] == DESCRIBER["name"] and body["url"] == chat["url"]
    assert body["overrides"] == {k: v for k, v in DESCRIBER.items() if k != "name"}


def test_the_note_says_the_operator_s_choice():
    for said in ('"Option C"', "louise-describe-qwen4-35b-a3b", "mmproj-Qwen4-35B-A3B-f16.gguf"):
        assert said in NOTE, said
