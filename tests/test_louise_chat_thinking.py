"""`louise-chat` thinks as its model's card recommends (operator, 2026-12-06: "Fix
also the reasoning of the louise chat through openwebui, and set the reasoning
level to the recommended one for 'chat' through openwebui"; app/ask/plain_chat.py
THINKING). Qwen4-35B-A3B's card: "`high`: for common tasks (default)", with its
thinking-mode sampling. The client's `reasoning_effort` (Open WebUI's "Reasoning
Effort") wins; the reasoning comes back as `reasoning_content`; LocalAI is told
through the request's `metadata`, which goes over the file's own
`reasoning.disable` — Louise's own answers still think not at all."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.surfaces import api
from app.store import config, db, node_mode
from app.engines import llm, model_load
from app.ask import plain_chat
from app.rage import keep as rage_keep
from tests.test_chat_stream_end import _openai, _sse
from tests.test_mode_of_use import platform  # noqa: F401

QWEN4 = "louise-chat-qwen4-35b-a3b--qwen4"          # the node's chat_large (platform.toml)
ASK = [{"role": "user", "content": "Perché il cielo è blu?"}]
ADMIN = {"X-Admin-Token": "sekrit"}
REAL_CLIENT = httpx.Client
CARD = {"top_p": 0.95, "top_k": 20, "min_p": 0.0, "presence_penalty": 0.0, "repeat_penalty": 1.0}


@pytest.fixture
def client(isolated_config, platform, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    platform(f'[models]\nchat_large = "{QWEN4}"\nchat_small = "chat-9b"\n')
    node_mode.switch("query", by="test")
    with TestClient(api.app) as c:
        yield c


@pytest.fixture
def model(monkeypatch):
    """The chat client's calls, answered with a thought and a text."""
    seen: list[dict] = []

    def chat_reply(messages, temperature=0.3, max_tokens=1500, num_ctx=16384, *, sampling=None,
                   fields=None, think=None, **k):
        seen.append({"temperature": temperature, "sampling": sampling, "think": think, "model": config.CHAT_MODEL})
        return llm.Reply("Per la diffusione.", "stop", [], "Rayleigh..." if think not in (None, "off") else "")

    def chat_stream(messages, temperature=0.3, max_tokens=None, num_ctx=16384, *, sampling=None,
                    fields=None, think=None, **k):
        seen.append({"temperature": temperature, "sampling": sampling, "think": think, "model": config.CHAT_MODEL})
        if think not in (None, "off"):
            yield llm.Thought("Rayleigh")
            yield llm.Thought("...")
        yield "Per la "
        yield "diffusione."
        return llm.StreamEnd("stop", True, None)
    monkeypatch.setattr(llm, "chat_reply", chat_reply)
    monkeypatch.setattr(llm, "chat_stream", chat_stream)
    return seen


def _post(client, **body):
    return client.post("/v1/chat/completions", headers=ADMIN, json={"model": "louise-chat", "messages": ASK, **body})


def _events(text: str) -> list:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]


def _lines() -> list[str]:
    return [r[0] for r in db.control().execute("SELECT message FROM events WHERE stage = 'chat'")]


# --- the level -------------------------------------------------------------------------------------------------

def test_the_cards_level_for_common_tasks_names_every_qwen4_chat_file():
    for name in (QWEN4, "louise-chat-qwen4-35b-a3b", "louise-chat-qwen4-35b-a3b-hc16", "louise-chat-qwen4-35b-a3b-mtp"):
        assert plain_chat.effort_of({}, name) == "high", name
    assert plain_chat.effort_of({}, "louise-chat-qwen3.6-35b-a3b") is None, "a model no card is stated for"


@pytest.mark.parametrize(("asked", "level"), [
    ("xhigh", "xhigh"), ("high", "high"), ("low", "low"), ("off", "off"), (" HIGH ", "high"),
    ("medium", "high"), ("minimal", "low"), ("none", "off")])
def test_the_clients_level_wins_in_the_templates_words(asked, level):
    """Open WebUI's field is free text and OpenAI's words are low/medium/high (and
    none, minimal): those the template lacks go to the nearest it takes."""
    assert plain_chat.effort_of({"reasoning_effort": asked}, QWEN4) == level


@pytest.mark.parametrize("stream", [False, True])
def test_a_level_the_template_does_not_take_is_refused_before_the_model_is_asked(client, model, stream):
    r = _post(client, reasoning_effort="maximum", stream=stream)
    assert r.status_code == 400, "a status, not a text inside a stream"
    error = r.json()["error"]
    assert error["code"] == "unsupported_reasoning_effort"
    assert "xhigh, high, low, off" in error["message"]
    assert model == []


# --- what goes to the model ------------------------------------------------------------------------------------

@pytest.mark.parametrize("stream", [False, True])
def test_none_sent_the_model_thinks_at_high_with_the_cards_thinking_sampling(client, model, stream):
    assert _post(client, stream=stream).status_code == 200
    call = model[-1]
    assert (call["model"], call["think"], call["temperature"], call["sampling"]) == (QWEN4, "high", 1.0, CARD)


def test_the_cards_sampling_fills_only_what_the_client_did_not_send(client, model):
    _post(client, temperature=0.6, top_p=0.8, reasoning_effort="low")
    call = model[-1]
    assert (call["think"], call["temperature"]) == ("low", 0.6)
    assert call["sampling"] == {**CARD, "top_p": 0.8}


def test_off_thinks_not_at_all_and_keeps_the_files_sampling(client, model):
    _post(client, reasoning_effort="off")
    assert model[-1] == {"temperature": None, "sampling": None, "think": "off", "model": QWEN4}


def test_a_model_no_card_is_stated_for_answers_as_before_and_its_line_says_the_level_was_not_applied(client, model):
    node_mode.switch("embed", by="test")                         # chat_small: "chat-9b"
    r = _post(client, reasoning_effort="high")
    assert r.status_code == 200
    assert model[-1] == {"temperature": None, "sampling": None, "think": None, "model": "chat-9b"}
    assert any("reasoning_effort 'high' not applied" in m for m in _lines()), _lines()


# --- what comes back -------------------------------------------------------------------------------------------

def test_a_whole_answer_carries_its_reasoning_apart(client, model):
    message = _post(client).json()["choices"][0]["message"]
    assert (message["content"], message["reasoning_content"]) == ("Per la diffusione.", "Rayleigh...")
    assert any("thinking high (11 chars of reasoning)" in m for m in _lines()), _lines()
    message = _post(client, reasoning_effort="off").json()["choices"][0]["message"]
    assert "reasoning_content" not in message


def test_a_stream_relays_the_reasoning_first_as_open_webui_folds_it(client, model):
    events = _events(_post(client, stream=True).text)
    deltas = [e["choices"][0]["delta"] for e in events]
    thought = [d["reasoning_content"] for d in deltas if "reasoning_content" in d]
    text = [d["content"] for d in deltas if d.get("content")]
    assert (thought, text) == (["Rayleigh", "..."], ["Per la ", "diffusione."])
    first_text = next(i for i, d in enumerate(deltas) if d.get("content"))
    assert all(i < first_text for i, d in enumerate(deltas) if "reasoning_content" in d)
    assert any("thinking high (11 chars of reasoning)" in m for m in _lines()), _lines()


# --- the client: the request's body ------------------------------------------------------------------------------

@pytest.fixture
def localai(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "CHAT_API", "openai")
    monkeypatch.setattr(config, "CHAT_URL", "http://gpu:8080")
    monkeypatch.setattr(model_load, "speaks_localai", lambda server: True)


def test_a_level_reaches_localai_in_the_metadata_beside_the_keep(localai):
    _, body = llm._request(ASK, stream=True, temperature=None, max_tokens=None, num_ctx=16384, think="high")
    keep = rage_keep.one_shot_body()["metadata"]
    assert body["metadata"] == {**keep, "enable_thinking": "true", "reasoning_effort": "high"}
    assert body["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "high"}
    _, body = llm._request(ASK, stream=True, temperature=None, max_tokens=None, num_ctx=16384, think="off")
    assert body["metadata"] == {**keep, "enable_thinking": "false", "reasoning_effort": "off"}


def test_louises_own_answers_send_no_thinking_of_their_own(localai):
    _, body = llm._request(ASK, stream=True, temperature=0.3, max_tokens=1500, num_ctx=16384)
    assert body["metadata"] == rage_keep.one_shot_body()["metadata"], "the file decides: thinking off"
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


def test_a_server_not_yet_known_still_gets_the_clients_level(localai, monkeypatch):
    monkeypatch.setattr(model_load, "speaks_localai", lambda server: None)
    _, body = llm._request(ASK, stream=True, temperature=None, max_tokens=None, num_ctx=16384, think="high")
    assert body["metadata"] == {"enable_thinking": "true", "reasoning_effort": "high"}
    monkeypatch.setattr(model_load, "speaks_localai", lambda server: False)      # llama-server: its kwargs
    _, body = llm._request(ASK, stream=True, temperature=None, max_tokens=None, num_ctx=16384, think="high")
    assert "metadata" not in body and body["chat_template_kwargs"]["enable_thinking"] is True


def test_ollama_thinks_by_its_own_switch(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "CHAT_API", "ollama")
    for think, on in ((None, False), ("off", False), ("high", True)):
        assert llm._request(ASK, stream=True, temperature=None, max_tokens=None, num_ctx=16384,
                            think=think)[1]["think"] is on


def test_the_metadata_goes_over_the_files_disable_and_qwen4s_template_takes_it(localai):
    """LocalAI v4.11.0, as tests/test_staged_qwen4_chat.py emulates it: the file's
    `reasoning.disable` gives enable_thinking=false, then the client's metadata
    goes over it (core/backend/options.go). Without the metadata the request's
    level would meet the file's false and the template would refuse it."""
    from tests.test_staged_qwen4_chat import ARM1, _localai_kwargs, _render
    _, body = llm._request(ASK, stream=True, temperature=None, max_tokens=None, num_ctx=16384, think="high")
    coerce = {"true": True, "false": False}
    sent = {k: coerce.get(v, v) for k, v in body["metadata"].items() if k in ("enable_thinking", "reasoning_effort")}
    kwargs = {**_localai_kwargs(ARM1), **sent}
    assert _render(**kwargs).endswith("<|im_start|>assistant\n<think>")
    with pytest.raises(ValueError, match="Conflicting thinking settings"):
        _render(**{**_localai_kwargs(ARM1), "reasoning_effort": "high"})


# --- the client: the answer ------------------------------------------------------------------------------------

@pytest.mark.parametrize(("line", "reasoning"), [
    ('data: {"choices": [{"delta": {"reasoning_content": "a"}}]}', "a"),
    ('data: {"choices": [{"delta": {"reasoning": "b"}}]}', "b"),          # LocalAI's own field
    ('data: {"choices": [{"delta": {"content": "c"}}]}', "")])
def test_a_stream_line_s_reasoning_is_read_from_either_field(isolated_config, monkeypatch, line, reasoning):
    monkeypatch.setattr(config, "CHAT_API", "openai")
    assert llm._piece(line).reasoning == reasoning


def test_ollamas_thinking_is_read(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "CHAT_API", "ollama")
    assert llm._piece(json.dumps({"message": {"content": "", "thinking": "hm"}, "done": False})).reasoning == "hm"


def _streamed(monkeypatch, think):
    _openai(monkeypatch)
    monkeypatch.setattr(model_load, "speaks_localai", lambda server: True)

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
            {"choices": [{"delta": {"reasoning": "Rayleigh"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "Blu."}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]}))
    monkeypatch.setattr(llm.httpx, "Client", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm, "warm", lambda level=None: None)
    return list(llm.chat_stream(ASK, temperature=None, think=think))


def test_the_streaming_client_yields_the_reasoning_only_where_it_was_asked(isolated_config, monkeypatch):
    assert _streamed(monkeypatch, "high") == [llm.Thought("Rayleigh"), "Blu."]
    assert _streamed(monkeypatch, None) == ["Blu."], "Louise's own answers: text only, as before"


@pytest.mark.parametrize(("message", "think", "reasoning", "text"), [
    ({"content": "Blu.", "reasoning_content": "Rayleigh"}, "high", "Rayleigh", "Blu."),
    ({"content": "Blu.", "reasoning": "Rayleigh"}, "high", "Rayleigh", "Blu."),
    ({"content": "<think>\nRayleigh\n</think>\n\nBlu."}, "high", "Rayleigh", "Blu."),   # left in the content
    ({"content": "<think>\nRayleigh\n</think>\n\nBlu."}, None, "", "Blu.")])
def test_a_whole_answer_s_reasoning_is_read_where_the_server_put_it(isolated_config, monkeypatch, message, think,
                                                                      reasoning, text):
    monkeypatch.setattr(config, "CHAT_API", "openai")
    monkeypatch.setattr(config, "CHAT_URL", "http://gpu:8080")
    monkeypatch.setattr(llm, "warm", lambda level=None: None)

    class Answer:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": message, "finish_reason": "stop"}]}
    monkeypatch.setattr(llm, "_post_with_room", lambda post, answer: Answer())
    reply = llm.chat_reply(ASK, think=think)
    assert (reply.text, reply.reasoning) == (text, reasoning)


# --- the reasoning left in the content (the template opened `<think>`; LocalAI's file disables its extraction) ---

def _split(pieces: list[str], finish: str | None = "stop") -> tuple[str, str]:
    split = llm.InlineThought()
    out = [g for p in pieces for g in split.feed(p)] + split.flush(finish)
    return ("".join(g.text for g in out if isinstance(g, llm.Thought)), "".join(g for g in out if isinstance(g, str)))


@pytest.mark.parametrize("pieces", [
    ["Rayleigh", " scatters</think>\n\nBlu."],
    ["Ray", "leigh scatters</", "thi", "nk>", "\n\nBlu."],                     # the tag across pieces
    ["<think>\n", "Rayleigh scatters", "</think>", "Blu."],                   # the opening tag in the content too
    ["<thi", "nk>Rayleigh scatters</think>Blu."]])
def test_a_streamed_answer_s_inline_reasoning_is_taken_out(pieces):
    thought, text = _split(pieces)
    assert (thought.strip(), text) == ("Rayleigh scatters", "Blu.")


def test_no_close_by_the_end_is_the_answer_and_a_cap_keeps_it_the_thought():
    assert _split(["Blu", "."])[1] == "Blu.", "the model did not think: shown again as the answer, not lost"
    assert _split(["Rayleigh sca"], "length") == ("Rayleigh sca", ""), "cut while thinking: no answer"


def test_a_server_that_sends_the_reasoning_apart_passes_through(isolated_config, monkeypatch):
    assert _streamed(monkeypatch, "high") == [llm.Thought("Rayleigh"), "Blu."]


def test_the_streaming_client_splits_what_the_server_left_inline(isolated_config, monkeypatch):
    _openai(monkeypatch)
    monkeypatch.setattr(model_load, "speaks_localai", lambda server: True)

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
            {"choices": [{"delta": {"content": "Rayleigh</th"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "ink>\n\nBlu."}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]}))
    monkeypatch.setattr(llm.httpx, "Client", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm, "warm", lambda level=None: None)
    ends: list = []

    def run(think):
        ends.append((yield from llm.chat_stream(ASK, temperature=None, think=think)))
    assert list(run("high")) == [llm.Thought("Rayleigh"), "Blu."] and ends[-1].finish_reason == "stop"
    assert "".join(run(None)) == "Rayleigh</think>\n\nBlu.", "Louise's own answers: as before, untouched"


@pytest.mark.parametrize(("content", "finish", "text", "reasoning"), [
    ("Rayleigh\n</think>\n\nBlu.", "stop", "Blu.", "Rayleigh"),
    ("Blu.", "stop", "Blu.", ""),
    ("Rayleigh sca", "length", "", "Rayleigh sca")])
def test_a_whole_answer_s_inline_reasoning_is_taken_out(isolated_config, monkeypatch, content, finish, text,
                                                          reasoning):
    assert llm._text_and_reasoning({"content": content}, "high", finish) == (text, reasoning)
    if finish == "stop":
        assert llm._text_and_reasoning({"content": content}, None, finish)[1] == ""
