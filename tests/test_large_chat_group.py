"""One chat model on the card at a time (operator, 2026-12-14: "Not more than one
chat model is loaded a a time, make it permanent"; it widens 2026-11-29's "1 plus
2", one LARGE chat model at a time).

Held here: every chat model staged for LocalAI — every model file and gallery
entry named louise-chat-*, louise-describe-* or louise-sum-*, or declaring the
chat use — carries LocalAI's own `concurrency_groups: ["louise-large-chat"]`, so
LocalAI unloads the other before loading one of them, whoever asks; and no other
model does (the translator, the rerankers, the encoders, the voices would unload
the chat model at every question). And the worker's start says any chat model
platform.toml names whose SERVED file is outside the group (app/engines/chat_group.py)."""
import json
from pathlib import Path

import pytest

from app.engines import chat_group

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "deploy" / "vega" / "stage" / "models"
GALLERY = ROOT / "deploy" / "vega" / "stage" / "gallery"
GROUP = ["louise-large-chat"]


def _read(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return json.loads(text[text.index("{"):])


def _files() -> list[tuple[str, dict]]:
    """(name, the settings LocalAI reads) of every staged model file and gallery entry."""
    out = []
    for path in sorted(MODELS.glob("*.yaml")):
        try:
            out.append((path.stem, _read(path)))
        except ValueError:
            out.append((path.stem, {}))       # a YAML-only file: no JSON body to read the group from
    for path in sorted(GALLERY.glob("*.json")):
        out.append((path.stem, _read(path).get("overrides", {})))
    return out


CHAT = [(n, f) for n, f in _files() if chat_group.is_chat(n, f.get("known_usecases"))]


def test_the_rule_holds_its_operator_s_group():
    assert chat_group.GROUP == GROUP[0]


def test_the_staged_chat_models_are_found():
    names = {n for n, _ in CHAT}
    # the modes' chat models, the describer, the summaries' and the small candidates
    assert {"louise-chat-qwen4-35b-a3b", "louise-chat-qwen3.5-9b-q8", "louise-describe-qwen4-35b-a3b",
            "louise-sum-qwen3.8-27b", "louise-chat-qwen3-8b", "louise-chat-nemotron-bolt-e4b-q4"} <= names
    assert len(CHAT) >= 40


@pytest.mark.parametrize("name,settings", CHAT, ids=[n for n, _ in CHAT])
def test_every_chat_model_is_in_the_one_group(name, settings):
    assert settings.get("concurrency_groups") == GROUP, f"{name} could load beside another chat model"


def test_nothing_but_a_chat_model_is_in_it():
    for name, settings in _files():
        if settings.get("concurrency_groups"):
            assert chat_group.is_chat(name, settings.get("known_usecases")), \
                f"{name} is not a chat model: in the group it would unload the chat model at every question"


def test_the_translator_and_the_encoders_are_not_chat_models():
    assert not chat_group.is_chat("louise-translate-madlad", ["completion"])
    assert not chat_group.is_chat("vega-nemotron-3-embed-1b", None)
    assert not chat_group.is_chat("louise-rerank-nemotron-1b", None)
    assert chat_group.is_chat("someone-elses-chat", ["chat", "vision"])


def test_an_ocr_model_is_not_a_chat_model_though_it_declares_chat():
    """Operator, 2026-12-21: "these are ocr, not chat"."""
    assert not chat_group.is_chat("louise-ocr-qwen3-vl-8b", ["chat"])
    assert not chat_group.is_chat("louise-ocr-glm-ocr-it")
    assert chat_group.is_chat("louise-describe-qwen4-35b-a3b", ["chat"]), "the describer stays one"


def test_a_translation_model_is_not_a_chat_model_though_it_declares_chat():
    """Operator, 2026-12-21, asked whether translation is chat: "Nope"."""
    for name in ("index-translate-9b", "hy-mt2-7b-q4", "hy-mt2-1.8b-q8", "louise-translate-madlad"):
        assert not chat_group.is_chat(name, ["chat"]), name


class _Answer:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code, self._body = status, body

    def json(self) -> dict:
        return self._body


def _served(files: dict[str, str | None]):
    def get(url: str, timeout: float = 0.0):
        name = url.rsplit("/", 1)[-1]
        text = files.get(name)
        return _Answer(404, {}) if text is None else _Answer(200, {"config": text})
    return get


@pytest.fixture(autouse=True)
def _fresh_files():
    from app.hold import model_pass
    model_pass.forget_model_files()
    yield
    model_pass.forget_model_files()


def test_the_start_says_a_served_chat_model_outside_the_group():
    lines: list[str] = []
    get = _served({"in": json.dumps({"concurrency_groups": GROUP}),
                   "out": json.dumps({"backend": "x"}),
                   "other": "concurrency_groups: [elsewhere]\n"})
    found = chat_group.say_outside(lines.append, server="http://m", models=["in", "out", "other", "gone"], get=get)
    assert set(found) == {"out", "other", "gone"}
    assert "no concurrency group" in found["out"] and "elsewhere" in found["other"]
    assert "could not be read" in found["gone"]
    assert len(lines) == 3 and all("louise-large-chat" in line and "beside another chat model" in line
                                   for line in lines)


def test_the_start_says_once_when_every_chat_model_is_in_it():
    lines: list[str] = []
    get = _served({"a": f"name: a\nconcurrency_groups:\n  - {GROUP[0]}\n"})
    assert chat_group.say_outside(lines.append, server="http://m", models=["a"], get=get) == {}
    assert lines == ["one chat model at a time: a all in concurrency group louise-large-chat"]


def test_the_check_never_raises(monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(chat_group, "outside", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert chat_group.say_outside(lines.append, server="http://m", models=["a"]) == {}
    assert lines and "not checked" in lines[0]


def test_the_named_chat_models_are_the_modes_and_the_describer(monkeypatch):
    from app.store import config
    monkeypatch.setattr(config, "chat_model_for",
                        lambda mode: {"embed": "small", "query": "large"}.get(mode, "large"))
    monkeypatch.setattr(config, "image_to_text_model", lambda: "describer")
    assert chat_group.named() == ["small", "large", "describer"]
