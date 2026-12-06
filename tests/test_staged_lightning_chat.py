"""Nemotron 3.5 Lightning 30B-A3B against the 35B as Ask's chat model (the
operator, 2026-11-28: "Test Lightning Q4_0 against the 35B with the prediction
branch and all that jazz").

Held here: the four arms (no drafting, the MTP head, DFlash, DSpark) are the
35B's own file but for what each arm is; each drafting arm names its draft and
its speculative type, offloaded to the card; the install body pins every file to
one Hub commit with its sha256, and the arms load exactly those files."""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "deploy" / "vega" / "stage" / "models"
APPLY = ROOT / "deploy" / "vega" / "stage" / "gallery" / "louise-chat-nemotron-lightning-q4.json"
D = "llama-cpp/models/nemotron-3.5-lightning-30b-a3b/"
ARMS = {"louise-chat-nemotron-lightning-q4": (None, None),
        "louise-chat-nemotron-lightning-q4-mtp": ("mtp-NVIDIA-Nemotron-3.5-Lightning-30B-A3B-Q8_0.gguf", "draft-mtp"),
        "louise-chat-nemotron-lightning-q4-dflash": ("dflash-NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4.gguf",
                                                     "draft-dflash"),
        "louise-chat-nemotron-lightning-q4-dspark": ("dspark-NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4.gguf",
                                                     "draft-dspark")}


def _read(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return json.loads(text[text.index("{"):])


THE_35B = _read(MODELS / "louise-chat-qwen3.6-35b-a3b.yaml")


@pytest.mark.parametrize("name", sorted(ARMS))
def test_each_arm_is_the_35b_s_file_but_for_what_the_arm_is(name):
    arm = _read(MODELS / f"{name}.yaml")
    assert arm["name"] == name
    same = {k for k in THE_35B if k not in ("name", "draft_model", "options", "parameters", "env")}
    assert {k: arm[k] for k in same} == {k: THE_35B[k] for k in same}
    assert arm["chat_template_kwargs"] == {"enable_thinking": False} and arm["context_size"] == 131072
    # the measured SYCL set and the experts' record, inert as the 35B's (the whole model on the card)
    assert arm["env"] == THE_35B["env"]
    assert arm["options"][:4] == THE_35B["options"]
    p = arm["parameters"]
    assert p["model"] == D + "NVIDIA-Nemotron-3.5-Lightning-30B-A3B-Q4_0.gguf"
    assert p["seed"] == 0 and p["batch"] == THE_35B["parameters"]["batch"]
    assert (p["temperature"], p["top_p"]) == (1.0, 0.95)          # the card's recommended sampling


@pytest.mark.parametrize("name", sorted(ARMS))
def test_a_drafting_arm_names_its_draft_and_its_type_and_puts_the_draft_on_the_card(name):
    arm = _read(MODELS / f"{name}.yaml")
    draft, spec = ARMS[name]
    if draft is None:
        assert arm["draft_model"] == "" and not any(o.startswith(("spec_type:", "draft_")) for o in arm["options"])
    else:
        assert arm["draft_model"] == D + draft
        assert arm["options"][4:] == [f"spec_type:{spec}", "draft_gpu_layers:999"]


def test_the_install_pins_every_file_to_one_commit_and_the_arms_load_exactly_those():
    body = json.loads(APPLY.read_text(encoding="utf-8"))
    files = {f["filename"]: f for f in body["files"]}
    commits = {re.search(r"/resolve/([0-9a-f]{40})/", f["uri"]).group(1) for f in body["files"]}
    assert len(commits) == 1
    assert all(re.fullmatch(r"[0-9a-f]{64}", f["sha256"]) for f in body["files"])
    assert all(f["uri"].endswith("/" + f["filename"].rsplit("/", 1)[1]) for f in body["files"])
    loaded = set()
    for name in ARMS:
        arm = _read(MODELS / f"{name}.yaml")
        loaded |= {arm["parameters"]["model"]} | ({arm["draft_model"]} if arm["draft_model"] else set())
    assert loaded == set(files)
    assert body["name"] == "louise-chat-nemotron-lightning-q4"
    assert body["overrides"]["parameters"] == _read(MODELS / "louise-chat-nemotron-lightning-q4.yaml")["parameters"]
