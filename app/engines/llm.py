"""Chat-model access (Oreste does the talking).

TWO PROTOCOLS, ONE CLIENT (`config.CHAT_API`):
- `ollama` — `/api/chat`, newline-delimited JSON, `think`, `keep_alive` and a
  per-request `num_ctx`. What the node has always run.
- `openai` — `/v1/chat/completions`, server-sent events. What llama-server
  serves, and so what the model pool serves (model-pool.md@c572c3b §4): the same Qwen3
  file Ollama holds, run by the node's model container. Thinking is turned
  off through the model's own chat template (`enable_thinking`, which the
  node's file knows — checked 2026-09-19); the context size is the
  server's, fixed at launch (operator, 2026-09-19), so `num_ctx` is sent to
  Ollama only. The model named is `config.CHAT_MODEL` either way; behind
  `/upstream/<model>` the URL has already chosen it.

Every request carries `Louise-Level` (docs/09-formats.md §9.12).

A CHAT REQUEST GIVES ITS CONTEXT BACK (operator, 2026-11-11: "Wire chat to
release the context after use: we already know that it is a one shot
operation"; docs/notes/idle-context-brief.md §10). To LocalAI every request
of this client — an answer, a round with tools, a warm — carries a keep of 0
in its `metadata` (app/rage/keep.py `one_shot_body`): a chat model loaded
with `context_on_demand` frees its context when the answer is complete and
keeps its weights; one loaded without the option ignores the key. Only to
LocalAI (`model_load.speaks_localai`): Ollama has its own `keep_alive`, and
another OpenAI-style service is sent nothing it did not ask for.
"""
import json
import math
import re
import time
from dataclasses import dataclass, field

import httpx
from ..store import config
from . import httpc, model_evict, model_load, model_use
from ..rage import dispatch
from ..rage import keep as rage_keep
from ..rage.dispatch import Level

#: ASK'S BUDGET for one request, AT MOST the chat model's context (every
#: louise-chat-* model file's context_size: 16,384 until 2026-12-05, 131,072 for
#: the 9B and the 35B since, operator "Go 131072 for both", so that a client such as Open WebUI
#: can send a whole web page; Ask's own requests kept their size, so its
#: answers did not change — tests/test_answer_context.py), the
#: room kept for the answer and for the template's own tokens, and the
#: characters per token a request is sized with: low on purpose, so the
#: estimate errs large (European text runs ~4). An estimate can still be beaten
#: — Sanuto's diaries ran denser (2026-11-16) — so the answer path also shrinks
#: on the server's own count (`ContextExceeded`). One definition, read by
#: app/ask/chat.py and the answer path (app/surfaces/api.py).
CONTEXT_TOKENS = 16384
ANSWER_TOKENS = 1500
MARGIN_TOKENS = 512
CHARS_PER_TOKEN = 3.0
#: how much of a refused request's body its error carries: the server's reason
ERROR_BODY_CHARS = httpc.ERROR_BODY_CHARS

#: LocalAI's (llama.cpp's) words for a prompt over the model's context
_CONTEXT_WORDS = re.compile(r"request \((\d+) tokens\) exceeds the available context size "
                            r"\((\d+) tokens\)")


class ChatRefused(httpc.ModelRefused):
    """The chat endpoint answered an error: the status AND the server's reason
    (the first ERROR_BODY_CHARS of its body), where `raise_for_status` gave a
    bare "400 Bad Request" (München, 2026-11-16: the reason was "exceeds the
    available context size", and the reader saw only the status)."""


class ContextExceeded(ChatRefused):
    """The prompt is over the chat model's context, by the server's own count:
    `requested` tokens against `available`."""

    def __init__(self, message: str, *, request, response, requested: int,
                 available: int) -> None:
        super().__init__(message, request=request, response=response)
        self.requested, self.available = requested, available


def refuse_on_error(r: httpx.Response) -> None:
    """`r.raise_for_status()`, carrying the server's reason: a streamed body is
    read first. A prompt over the context is a `ContextExceeded`. It wraps
    httpx's own check, so whatever that calls an error, this does."""
    try:
        r.raise_for_status()
    except httpx.HTTPStatusError:
        pass
    else:
        return
    message, text = httpc.refusal(r)
    m = _CONTEXT_WORDS.search(text)
    if m:
        raise ContextExceeded(message, request=r.request, response=r,
                              requested=int(m.group(1)), available=int(m.group(2)))
    raise ChatRefused(message, request=r.request, response=r)

_THINK = re.compile(r"<think>.*?</think>\s*", re.S)

def strip_think(text: str) -> str:
    return _THINK.sub("", text).strip()


#: the sampling values a caller may send with a request (`sampling`); both
#: dialects name them alike (LocalAI's request fields, Ollama's options)
SAMPLING_KEYS = frozenset({"temperature", "top_p", "top_k", "min_p", "presence_penalty",
                           "frequency_penalty", "repeat_penalty", "seed"})


def _request(messages: list[dict], *, stream: bool, temperature: float | None,
             max_tokens: int | None, num_ctx: int,
             sampling: dict | None = None, think: str | None = None) -> tuple[str, dict]:
    """(url, body) in the protocol CHAT_URL speaks. `temperature` None sends
    none: the model's own file decides, with the rest of its sampling.
    `sampling` overrides the file's values for this request only (the chat
    benchmark's arms, tools/measure/chat_eval.py), `temperature` included;
    a key outside SAMPLING_KEYS is refused, never sent to be ignored.

    `think` None: the model's file decides, and Louise's own answers think
    not at all (every chat model file turns it off). A level (`louise-chat`'s
    client, app/ask/plain_chat.py): the model thinks at it, "off" not at all.
    LocalAI v4.11.0 takes it from the request's `metadata`, which goes OVER
    the file's `reasoning.disable` (core/backend/options.go: "Client request
    metadata overrides the server-derived reasoning levers"); a request's
    `reasoning_effort` alone would not, since a file's explicit disable wins
    over it (core/config/model_config.go `ApplyReasoningEffort`), and the
    template would then refuse enable_thinking=false beside a level.
    `chat_template_kwargs` says the same for a server that reads them."""
    unknown = set(sampling or ()) - SAMPLING_KEYS
    if unknown:
        raise ValueError(f"sampling: not a sampling value: {', '.join(sorted(unknown))}")
    if config.CHAT_API == "openai":
        body: dict = {"model": config.CHAT_MODEL, "messages": messages, "stream": stream,
                      "chat_template_kwargs": {"enable_thinking": False}}
        if stream:
            # THE SERVER'S OWN COUNT OF A STREAMED ANSWER COMES ONLY WHEN ASKED (OpenAI's
            # `stream_options.include_usage`, the standard; LocalAI v5.x follows it,
            # core/http/endpoints/openai/chat.go: "emit only when the caller opted in").
            # Not asked, every trace of 12-11..20 held no prompt or answer tokens
            # (München, 2026-12-20): `Extra-Usage` adds the times, to a trailer that
            # never came. The trailer is a chunk with no choices and the `usage`
            body["stream_options"] = {"include_usage": True}
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        body.update(sampling or {})
        localai = model_load.speaks_localai(model_load.server_of(config.CHAT_URL))
        if localai:
            body.update(rage_keep.one_shot_body())      # the module's docstring
        if think is not None:
            on = think != "off"
            body["chat_template_kwargs"] = {"enable_thinking": on, "reasoning_effort": think}
            if localai is not False:            # unknown now: the client's level is not left to the file's
                body["metadata"] = {**body.get("metadata", {}),
                                    "enable_thinking": "true" if on else "false", "reasoning_effort": think}
        return f"{config.CHAT_URL}/v1/chat/completions", body
    options: dict = {"num_ctx": num_ctx}
    if temperature is not None:
        options["temperature"] = temperature
    if max_tokens is not None:
        options["num_predict"] = max_tokens
    options.update(sampling or {})
    return f"{config.CHAT_URL}/api/chat", {
        "model": config.CHAT_MODEL, "messages": messages, "stream": stream,
        "think": think is not None and think != "off", "keep_alive": config.LLM_KEEP_ALIVE,
        "options": options}


def warm(level: Level = Level.CHAT) -> None:
    """Load the chat model before a request when CHAT_URL's runner says it is
    not loaded (app/engines/model_load.py; operator, 2026-10-09: "Timeouts shall not
    include cold start"): a one-token answer, bounded by the model's load
    bound, so LLM_TIMEOUT is the answer's alone. Only the OpenAI dialect
    (LocalAI) — Ollama's runner has no `/system`. A load past its bound
    raises `model_load.LoadTimeout`, which says so."""
    if config.CHAT_API != "openai" or not config.CHAT_URL or not config.CHAT_MODEL:
        return
    def send(bound_s: float):
        # built here, once `ensure_loaded` has asked the runner what it is: a
        # warm to LocalAI carries its keep of 0 like every request
        url, body = _request([{"role": "user", "content": "OK"}], stream=False,
                             temperature=0.0, max_tokens=1, num_ctx=0)
        with dispatch.interactive(level):
            return httpx.post(url, json=body, timeout=bound_s, headers=dispatch.level_headers())

    model_load.ensure_loaded(config.CHAT_URL, config.CHAT_MODEL, send,
                             caller=level.name.lower(), max_age_s=0.0)


@dataclass(frozen=True)
class Piece:
    """What one streamed line carries: `text` for the reader, `over` when
    the line is the stream's end marker, `finish_reason` when the line
    states how the answer ended, `error` when it carries the endpoint's
    error instead of a delta."""
    text: str = ""
    over: bool = False
    finish_reason: str | None = None
    error: str | None = None
    #: what the server said of its own work on this request (`_server_said`), where a line says it
    usage: dict | None = None
    #: the tool calls this line carries, OpenAI's delta form (`index`, `id`,
    #: `function.name`, `function.arguments` in pieces): only where the
    #: request declared tools (`louise-chat`'s client's own, app/ask/plain_chat.py)
    tool_calls: list | None = None
    #: the model's reasoning this line carries (`delta.reasoning_content`, LocalAI's `delta.reasoning`,
    #: Ollama's `message.thinking`): passed on only where the request asked the model to think
    reasoning: str = ""


@dataclass(frozen=True)
class Thought:
    """What `chat_stream` yields beside text for the model's reasoning: only a
    request that asked the model to think (`think`, `louise-chat`'s client,
    app/ask/plain_chat.py) gets one; Louise's own answers never do."""
    text: str


@dataclass(frozen=True)
class ToolDeltas:
    """What `chat_stream` yields beside text when the endpoint streams tool
    calls: OpenAI's `delta.tool_calls`, as the endpoint sent them. Only a
    request that declared tools gets one; Louise's own answers never do."""
    calls: list


@dataclass(frozen=True)
class Reply:
    """A whole answer (`chat_reply`): its text, the endpoint's own word for
    how it ended (`finish_reason`, Ollama's `done_reason`; None where it
    said none) and the tool calls it asked for, in OpenAI's form."""
    text: str
    finish_reason: str | None = None
    tool_calls: list = field(default_factory=list)
    #: the model's reasoning, where the request asked it to think (`think`)
    reasoning: str = ""


def openai_calls(raw: list | None, *, delta: bool = False) -> list:
    """Tool calls in OpenAI's form, whichever dialect gave them: OpenAI's as
    they came; Ollama's (`function.arguments` an object, no id) given an id
    and their arguments as the JSON text OpenAI carries — and, for a stream,
    each its `index`, since Ollama sends a call whole in one line."""
    out = []
    for i, tc in enumerate(raw or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function")
        if config.CHAT_API == "openai" or not isinstance(fn, dict):
            out.append(tc)
            continue
        args = fn.get("arguments")
        call = {"id": tc.get("id") or f"call_{i}", "type": "function",
                "function": {"name": fn.get("name"),
                             "arguments": args if isinstance(args, str) else json.dumps(args or {})}}
        if delta:
            call["index"] = i
        out.append(call)
    return out


def _server_said(obj: dict) -> dict | None:
    """The server's own count of a request, in one vocabulary — `prompt_tokens`,
    `prompt_ms`, `out_tokens`, `out_ms` — from whichever form its line uses:
    llama.cpp's `timings` (prompt_n, prompt_ms, predicted_n, predicted_ms),
    LocalAI's `usage` (prompt_tokens, completion_tokens, and with the
    `Extra-Usage` header timing_prompt_processing, timing_token_generation, in
    ms), Ollama's last line (prompt_eval_count, prompt_eval_duration in ns,
    eval_count, eval_duration). None when the line says none of it."""
    out: dict = {}

    def num(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    t = obj.get("timings")
    if isinstance(t, dict):
        for k, to in (("prompt_n", "prompt_tokens"), ("prompt_ms", "prompt_ms"),
                      ("predicted_n", "out_tokens"), ("predicted_ms", "out_ms")):
            if num(t.get(k)) is not None:
                out[to] = num(t[k])
    u = obj.get("usage")
    if isinstance(u, dict):
        for k, to in (("prompt_tokens", "prompt_tokens"), ("completion_tokens", "out_tokens"),
                      ("timing_prompt_processing", "prompt_ms"), ("timing_token_generation", "out_ms")):
            if num(u.get(k)) is not None and (to not in out or not out[to]):
                out[to] = num(u[k])
    for k, to, scale in (("prompt_eval_count", "prompt_tokens", 1), ("prompt_eval_duration", "prompt_ms", 1e-6),
                         ("eval_count", "out_tokens", 1), ("eval_duration", "out_ms", 1e-6)):
        if num(obj.get(k)) is not None:
            out[to] = num(obj[k]) * scale
    return out or None


def timings_said(t: dict | None) -> str:
    """An answer's times in words, for its log line (`chat_stream`'s
    `StreamEnd.timings`): where the seconds before its first word went —
    the chat model's load, the wait for the card's gate, the request to its
    first token — and the server's own count of the prompt and the answer.
    The Bug session's ask, 2026-11-26: "first word at 5.2 s" and nothing
    said why."""
    if not t:
        return ""
    parts = [f"before the request {t.get('before_s', 0.0):.1f} s (the model's load {t.get('load_s', 0.0):.1f}, "
             f"the gate {t.get('gate_s', 0.0):.1f})"]
    if t.get("first_s") is not None:
        parts.append(f"first token {t['first_s']:.1f} s after it")
    if t.get("prompt_tokens") is not None:
        parts.append(f"prompt {int(t['prompt_tokens']):,} tokens"
                     + (f" in {t['prompt_ms'] / 1000:.1f} s" if t.get("prompt_ms") is not None else ""))
    if t.get("out_tokens") is not None:
        parts.append(f"{int(t['out_tokens']):,} tokens written"
                     + (f" in {t['out_ms'] / 1000:.1f} s" if t.get("out_ms") is not None else ""))
    if t.get("prompt_tokens") is None and t.get("out_tokens") is None:
        parts.append("the server counted nothing")
    return "; ".join(parts)


@dataclass(frozen=True)
class StreamEnd:
    """How a streamed answer ended — the value `chat_stream` RETURNS, so a
    caller that reads it (`end = yield from chat_stream(...)`) can say
    whether the reader saw the whole answer. Before 2026-10-13 nothing
    recorded it: the operator saw an answer cut and no line said whether
    the endpoint capped it, failed, or closed the stream."""
    finish_reason: str | None      # "stop" is the only whole answer; "length" a cap
    done: bool                     # the end marker came ([DONE], Ollama's done)
    error: str | None              # an error payload the stream carried
    #: where its time went (`timings_said`): kept out of the comparison, a
    #: stream's end is how it ended
    timings: dict | None = field(default=None, compare=False)

    @property
    def whole(self) -> bool:
        return self.error is None and (self.finish_reason == "stop"
                                       or (self.finish_reason is None and self.done))

    def why(self) -> str:
        if self.error is not None:
            return f"the endpoint reported an error: {self.error}"
        if self.finish_reason == "length":
            return "the token limit was reached"
        if self.finish_reason not in (None, "stop"):
            return f"the endpoint ended it with finish_reason={self.finish_reason}"
        if not self.done:
            return "the stream closed before its end marker"
        return "whole"


def _piece(line: str) -> Piece:
    if config.CHAT_API == "openai":
        if not line.startswith("data:"):
            return Piece()                      # a comment, an event name, a blank
        data = line[5:].strip()
        if data == "[DONE]":
            return Piece(over=True)
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            return Piece()
        if not isinstance(obj, dict):
            return Piece()
        if obj.get("error") is not None:
            err = obj["error"]
            msg = err.get("message") if isinstance(err, dict) else err
            return Piece(error=str(msg)[:300])
        choice = (obj.get("choices") or [{}])[0]
        delta = choice.get("delta") or {}
        return Piece(text=delta.get("content") or "",
                     finish_reason=choice.get("finish_reason") or None, usage=_server_said(obj),
                     tool_calls=delta.get("tool_calls") or None,
                     reasoning=delta.get("reasoning_content") or delta.get("reasoning") or "")
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return Piece()
    if not isinstance(obj, dict):
        return Piece()
    if obj.get("error") is not None:
        return Piece(error=str(obj["error"])[:300])
    done = bool(obj.get("done"))
    message = obj.get("message", {})
    return Piece(text=message.get("content", ""), over=done,
                 finish_reason=(obj.get("done_reason") or None) if done else None,
                 usage=_server_said(obj) if done else None,
                 tool_calls=openai_calls(message.get("tool_calls"), delta=True) or None,
                 reasoning=message.get("thinking") or "")


def _delta(line: str) -> tuple[str, bool]:
    """(the text one streamed line carries, whether the stream is over)."""
    p = _piece(line)
    return p.text, p.over


def chat(messages: list[dict], temperature: float | None = 0.3, max_tokens: int | None = 1500,
         num_ctx: int = 16384, *, level: Level = Level.CHAT,
         timeout: float | None = None, sampling: dict | None = None) -> str:
    """`level`: CHAT, or TRANSLATE when the chat model stands in for the
    translation model — the two meet at CHAT_URL's gate, where chat goes
    first (docs/notes/scheduling.md §12). `timeout`: the answer's bound,
    `LLM_TIMEOUT` unless the caller sits on a search's path and needs a
    shorter one (a cold model's load is bounded apart, by `warm`).
    `temperature` or `max_tokens` None sends none (the model file's own);
    `sampling`: this request's other sampling values (`_request`)."""
    return chat_reply(messages, temperature, max_tokens, num_ctx, level=level, timeout=timeout,
                      sampling=sampling).text


def chat_reply(messages: list[dict], temperature: float | None = 0.3, max_tokens: int | None = 1500,
               num_ctx: int = 16384, *, level: Level = Level.CHAT, timeout: float | None = None,
               sampling: dict | None = None, fields: dict | None = None,
               think: str | None = None) -> Reply:
    """`chat`, whole: the text, how it ended — the endpoint's own word for
    it (OpenAI's `finish_reason`, Ollama's `done_reason`): "stop" whole,
    "length" a token cap, "tool_calls" — and the tool calls it asked for.
    `fields`: this request's protocol fields beyond the sampling (`tools`,
    `tool_choice`, `parallel_tool_calls`: `louise-chat`'s client's own,
    app/ask/plain_chat.py), sent as given. `think` as `_request`'s: the reply then
    carries the model's reasoning apart from its text."""
    warm(level)
    short = timeout is not None                   # a call on a search's path: once more at most
    timeout = config.LLM_TIMEOUT if timeout is None else timeout
    url, body = _request(messages, stream=False, temperature=temperature,
                         max_tokens=max_tokens, num_ctx=num_ctx, sampling=sampling, think=think)
    body.update(fields or {})
    with dispatch.call(config.CHAT_URL, level, timeout=timeout), \
            httpx.Client(timeout=timeout) as client:
        # the card refused the chat its memory: room made, asked again — an
        # ANSWER until room is made (operator, 2026-11-30), a short call once more
        r = _post_with_room(lambda: client.post(url, json=body, headers=dispatch.level_headers()),
                            answer=not short)
        refuse_on_error(r)
        got = r.json()
        model_use.touch(config.CHAT_URL, config.CHAT_MODEL)       # a real answer (app/engines/model_use.py)
        if config.CHAT_API == "openai":
            choice = got["choices"][0]
            msg = choice["message"]
            text, reasoning = _text_and_reasoning(msg, think, choice.get("finish_reason"))
            return Reply(text, choice.get("finish_reason"), openai_calls(msg.get("tool_calls")), reasoning)
        msg = got["message"]
        text, reasoning = _text_and_reasoning(msg, think, got.get("done_reason"))
        return Reply(text, got.get("done_reason"), openai_calls(msg.get("tool_calls")), reasoning)


_OPEN, _CLOSE = "<think>", "</think>"


def _text_and_reasoning(msg: dict, think: str | None, finish: str | None) -> tuple[str, str]:
    """A whole answer's (text, reasoning). Asked to think, the reasoning is the
    field the server put it in, else what its content holds before `</think>`
    (`InlineThought`'s case: the template opened the block, so only its close is
    in the content); with no close, all of it where the cap cut the thinking,
    none of it otherwise (the model did not think)."""
    content = msg.get("content") or ""
    said = msg.get("reasoning_content") or msg.get("reasoning") or msg.get("thinking")
    if think is None or think == "off" or said:
        return strip_think(content), (str(said) if said and think is not None else "")
    if _CLOSE in content:
        head, tail = content.split(_CLOSE, 1)
        return strip_think(tail), head.replace(_OPEN, "", 1).strip()
    if finish == "length":
        return "", content.replace(_OPEN, "", 1).strip()
    return strip_think(content), ""


class InlineThought:
    """A thinking stream whose server left the reasoning in the content. Qwen's
    template opens `<think>` in the prompt itself, so the content is the
    reasoning, `</think>`, then the answer. LocalAI v4.11.0 takes it apart only
    where the model's file does not disable reasoning (pkg/reasoning
    `ExtractReasoningWithConfig`), and `louise-chat`'s files do, so the request
    can turn it on; or where the engine's own parser does (its ChatDeltas, as
    `reasoning`). This splits it where neither did: `feed` gives `Thought`s up
    to `</think>`, holding back what may be the start of the tag, then text.
    A server that sends the reasoning apart (a `Thought` came first) passes
    through untouched. With no `</think>` by the end, the content was the
    answer (the model did not think) and `flush` gives all of it again as text,
    shown twice rather than lost; where the cap cut it, it stays the thought."""

    def __init__(self) -> None:
        self.apart = False        # the server sends the reasoning in its own field
        self.begun = False        # the content's lead read: an opening tag dropped
        self.closed = False
        self.answered = False     # the answer's first characters given (after the close)
        self.held = ""
        self.said = ""            # the reasoning given so far, from the content

    def feed(self, text: str) -> list:
        if self.closed and not self.answered:
            text = text.lstrip()                            # the blank line after `</think>`
            self.answered = bool(text)
        if self.apart or self.closed:
            return [text] if text else []
        self.held += text
        if not self.begun:
            lead = self.held.lstrip()
            if len(lead) < len(_OPEN) and _OPEN.startswith(lead):
                return []                                   # maybe the opening tag, not whole yet
            self.begun = True
            if lead.startswith(_OPEN):
                self.held = lead[len(_OPEN):]
        if _CLOSE in self.held:
            head, tail = self.held.split(_CLOSE, 1)
            self.closed, self.held = True, ""
            self.said += head
            tail = tail.lstrip()
            self.answered = bool(tail)
            return ([Thought(head)] if head else []) + ([tail] if tail else [])
        keep = next((n for n in range(len(_CLOSE) - 1, 0, -1) if self.held.endswith(_CLOSE[:n])), 0)
        give, self.held = self.held[:len(self.held) - keep], self.held[len(self.held) - keep:]
        self.said += give
        return [Thought(give)] if give else []

    def flush(self, finish: str | None) -> list:
        if self.apart or self.closed:
            return []
        rest, self.held = self.held, ""
        if finish == "length":
            return [Thought(rest)] if rest else []
        whole = (self.said + rest).strip()
        return [whole] if whole else []

@dataclass(frozen=True)
class ToolCall:
    """One call the model asked for: `id` in the OpenAI dialect, None in
    Ollama's; `arguments` parsed to a dict (an unreadable one is `{}`)."""
    id: str | None
    name: str
    arguments: dict


def _arguments(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            got = json.loads(raw)
            return got if isinstance(got, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def chat_tools(messages: list[dict], tools: list[dict] | None, temperature: float | None = None,
               max_tokens: int = 1500, num_ctx: int = 16384, *,
               level: Level = Level.CHAT,
               sampling: dict | None = None) -> tuple[str, list[ToolCall], dict]:
    """One round with function tools declared (`ask chat`, 05 §5.4):
    `(content, calls, assistant_message)` — the assistant message as the
    protocol wants it appended before the tool messages. `tools` None
    declares none, and the model must answer.

    NO TEMPERATURE OF ITS OWN (2026-11-03): each chat model runs its
    maker's sampling, from its own model file. This sent 0.2 to every
    model; Qwen3.6-35B-A3B's pilot looped ("Rouge-Profond ? Non, …" to the
    token bound) at that near-greedy setting, which Qwen's card warns
    against, and the cards say 0.7. A caller that wants one passes it;
    `sampling` sets any of SAMPLING_KEYS for this request (`_request`)."""
    warm(level)
    url, body = _request(messages, stream=False, temperature=temperature,
                         max_tokens=max_tokens, num_ctx=num_ctx, sampling=sampling)
    if tools:
        body["tools"] = tools
    with dispatch.call(config.CHAT_URL, level, timeout=config.LLM_TIMEOUT), \
            httpx.Client(timeout=config.LLM_TIMEOUT) as client:
        # the card refused the chat its memory: room made, asked again (an answer)
        r = _post_with_room(lambda: client.post(url, json=body, headers=dispatch.level_headers()),
                            answer=True)
        refuse_on_error(r)
        got = r.json()
        model_use.touch(config.CHAT_URL, config.CHAT_MODEL)       # a real answer (app/engines/model_use.py)
    msg = got["choices"][0]["message"] if config.CHAT_API == "openai" else got["message"]
    raw_calls = msg.get("tool_calls") or []
    calls = [ToolCall(tc.get("id"), tc["function"]["name"], _arguments(tc["function"].get("arguments")))
             for tc in raw_calls if isinstance(tc, dict) and isinstance(tc.get("function"), dict)]
    content = strip_think(msg.get("content") or "")
    assistant: dict = {"role": "assistant", "content": msg.get("content") or ""}
    if raw_calls:
        assistant["tool_calls"] = raw_calls
    return content, calls, assistant


def tool_message(call: ToolCall, content: str) -> dict:
    """A tool's answer, as the protocol wants it back."""
    if config.CHAT_API == "openai":
        return {"role": "tool", "tool_call_id": call.id or call.name, "content": content}
    return {"role": "tool", "content": content, "tool_name": call.name}


def chat_stream(messages: list[dict], temperature: float | None = 0.3,
                max_tokens: int | None = None, num_ctx: int = 16384, *,
                level: Level = Level.CHAT, sampling: dict | None = None, fields: dict | None = None,
                think: str | None = None):
    """Yield content deltas; RETURN a `StreamEnd` saying how the answer
    ended (`end = yield from chat_stream(...)`): a caller that shows the
    answer can tell a whole one from one the endpoint capped, failed or
    closed early. The claim and the gate are held for the whole stream:
    the model is working until the last token. `fields` as `chat_reply`'s;
    a request that declared tools also gets `ToolDeltas`, as they come, and
    one that asked the model to think (`think`, as `_request`'s) its
    reasoning as `Thought`s, taken out of the content where the server left
    it there (`InlineThought`)."""
    inner = _stream(messages, temperature, max_tokens, num_ctx, level=level, sampling=sampling,
                    fields=fields, think=think)
    if think is None or think == "off":
        return (yield from inner)
    split = InlineThought()
    try:
        while True:
            try:
                got = next(inner)
            except StopIteration as s:
                yield from split.flush(s.value.finish_reason if s.value else None)
                return s.value
            if isinstance(got, Thought):
                split.apart = split.apart or not split.said
                yield got
            elif isinstance(got, str):
                yield from split.feed(got)
            else:
                yield got
    finally:
        inner.close()                         # a reader that stops early releases the claim now


def _stream(messages: list[dict], temperature: float | None, max_tokens: int | None, num_ctx: int, *,
            level: Level, sampling: dict | None, fields: dict | None, think: str | None):
    """`chat_stream`'s protocol: the server's deltas as they come."""
    t_call = time.monotonic()
    warm(level)
    t_warm = time.monotonic()
    url, body = _request(messages, stream=True, temperature=temperature,
                         max_tokens=max_tokens, num_ctx=num_ctx, sampling=sampling, think=think)
    body.update(fields or {})
    finish: str | None = None
    said: dict = {}
    clock: dict = {}

    def times() -> dict:
        """Where the answer's time went (`timings_said`)."""
        sent = clock.get("sent", time.monotonic())
        out = {"load_s": t_warm - t_call, "gate_s": sent - t_warm, "before_s": sent - t_call,
               "first_s": (clock["first"] - sent) if "first" in clock else None}
        out.update(said)
        return out
    extra = ({"Extra-Usage": "true"}    # LocalAI then gives its prompt's and answer's times
             if config.CHAT_API == "openai" and model_load.speaks_localai(model_load.server_of(config.CHAT_URL))
             else {})
    def room_made() -> bool:
        """THE CARD REFUSED THE ANSWER MEMORY BEFORE ITS FIRST TOKEN (operator,
        2026-11-29 "B", extended 2026-11-30; architecture's review of #1090:
        LocalAI says `no_room_on_device` INSIDE the stream, after a 200): the
        oldest idle model unloaded, the question's own kept. Never raises."""
        try:
            return bool(model_evict.room_for_refused(config.CHAT_URL, config.CHAT_MODEL,
                                                     protect=model_evict.question_models()).fits)
        except Exception:   # noqa: BLE001 — no room made: the refusal stands
            return False

    with dispatch.call(config.CHAT_URL, level, timeout=config.LLM_TIMEOUT), \
            httpx.Client(timeout=config.LLM_TIMEOUT) as client:
        # AN ANSWER IS NEVER REFUSED FOR ROOM (operator, 2026-11-30: "The
        # refusal of an answer summary must not happen"): where the card
        # refused it its memory before a token went out, room is made — the
        # next oldest idle model unloaded each time — and it is asked again,
        # waiting where nothing could give way, up to ANSWER_ROOM_TRIES within
        # ANSWER_ROOM_BOUND_S; after a token, a refusal stays a cut, as before
        t_room = time.monotonic()
        tries, bound = answer_room()
        for attempt in range(1, tries + 1):
            again = False
            last = attempt == tries or time.monotonic() - t_room > bound
            clock["sent"] = time.monotonic()
            # the header is read HERE, in the step that makes the request and
            # INSIDE its call (the level is the call's): read before it, the answer
            # went out as the caller's level — "query" (#932, tests/test_louise_level.py);
            # a generator's later steps run in another copy of the context
            with client.stream("POST", url, json=body, headers={**dispatch.level_headers(), **extra}) as r:
                try:
                    refuse_on_error(r)
                except ChatRefused as e:
                    if not last and e.retry_after_s is not None:
                        _room_or_wait(room_made)
                        again = True             # this response closes with the block
                    else:
                        raise
                if not again:
                    model_use.touch(config.CHAT_URL, config.CHAT_MODEL)   # a real answer (app/engines/model_use.py)
                    for line in r.iter_lines():
                        if not line:
                            continue
                        piece = _piece(line)
                        if piece.usage:
                            said.update(piece.usage)
                        if piece.error is not None:
                            if not last and "first" not in clock and httpc.NO_ROOM in piece.error:
                                _room_or_wait(room_made)
                                again = True     # before any token: closed, and opened again
                                break
                            return StreamEnd(finish, False, piece.error, times())
                        if piece.finish_reason:
                            finish = piece.finish_reason
                        if piece.reasoning and think is not None:
                            clock.setdefault("first", time.monotonic())
                            yield Thought(piece.reasoning)
                        if piece.text:
                            clock.setdefault("first", time.monotonic())
                            yield piece.text
                        if piece.tool_calls:
                            clock.setdefault("first", time.monotonic())
                            yield ToolDeltas(piece.tool_calls)
                        if piece.over:
                            return StreamEnd(finish, True, None, times())
                    if not again:
                        return StreamEnd(finish, False, None, times())
    return StreamEnd(finish, False, None, times())

#: an answer the card refused memory before its first token: asked again this
#: many times at most, within this long, waiting this long where no model
#: could give way (operator, 2026-11-30: an answer must not be refused)
ANSWER_ROOM_TRIES = 8
ANSWER_ROOM_BOUND_S = 90.0
ANSWER_ROOM_WAIT_S = 3.0


def answer_room() -> tuple[int, float]:
    """(tries, bound) of the answer's room: ANSWER_ROOM_TRIES within
    ANSWER_ROOM_BOUND_S; IN EMBED MODE LATER (operator, 2026-12-17: "a late
    load of chat and query related models shall be absolutely tollerated";
    "Query timeouts shall be set accordingly"): the bound takes
    `model_evict.late_s` on top, and as many tries more as its waits fill."""
    late = model_evict.late_s()
    more = math.ceil(late / ANSWER_ROOM_WAIT_S) if late > 0 and ANSWER_ROOM_WAIT_S > 0 else 0
    return ANSWER_ROOM_TRIES + more, ANSWER_ROOM_BOUND_S + late


def _room_or_wait(room_made) -> None:
    """Room made for the answer (an idle model unloaded), else a short wait —
    a question's other call finishing frees the card too. Cancel-aware."""
    from ..ask import cancel
    if not room_made():
        cancel.checkpoint()
        time.sleep(ANSWER_ROOM_WAIT_S)
    cancel.checkpoint()


def _post_with_room(post, *, answer: bool):
    """`post()`, asked once more where the card refused it memory
    (model_evict.ask_once_more); an ANSWER is asked again after that, room
    made or a short wait each time, until it is served or the bound is spent."""
    from . import httpc, model_evict
    r = model_evict.ask_once_more(config.CHAT_URL, config.CHAT_MODEL, post)
    if not answer:
        return r
    t_room, n = time.monotonic(), 2
    while (httpc.no_room(r) is not None and n < ANSWER_ROOM_TRIES
           and time.monotonic() - t_room < ANSWER_ROOM_BOUND_S):
        _room_or_wait(lambda: bool(model_evict.room_for_refused(
            config.CHAT_URL, config.CHAT_MODEL, protect=model_evict.question_models()).fits))
        close = getattr(r, "close", None)
        if callable(close):
            try:
                close()
            except Exception:   # noqa: BLE001 — closed or not, the next call goes
                pass
        r, n = post(), n + 1
    return r


def translate_budget(query: str, n: int) -> int:
    """The answer's token cap for `n` translations of `query`. It grows with
    the list AND with the query (München, 2026-12-08: a 25-word query in 14
    languages was cut at 600 tokens mid-"sv", "zh" missing — 1,855
    characters of valid JSON, unreadable whole). Each language gets twice
    the query's own length in tokens (≈ 3 characters a token; a script
    like zh or el costs more tokens than the Latin query it renders) and
    16 for its key and quotes; never less than the cap it had (600, or 40
    a language: 19 languages measured 300 tokens, 59 measured 1,020). A cap
    is a bound, not a cost: the model stops at the closing brace."""
    per = 16 + 2 * -(-len(query) // 3)
    return max(600, 40 * n, n * per)


#: one `"code": "translation"` pair of the answer's object, complete
_PAIR = re.compile(r'"([A-Za-z][A-Za-z_-]{1,15})"\s*:\s*("(?:[^"\\]|\\.)*")')


def _pairs(raw: str) -> dict[str, str]:
    """Every complete pair of the answer's JSON object: the whole object
    where it reads, else the pairs before the cut (a reply the token cap
    ended keeps what it finished; one language lost, not all)."""
    try:
        obj = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
        if isinstance(obj, dict):
            return {k: str(v) for k, v in obj.items() if isinstance(v, str)}
    except ValueError:
        pass
    got: dict[str, str] = {}
    for key, literal in _PAIR.findall(raw):
        try:
            got[key] = json.loads(literal)
        except ValueError:
            continue
    return got


def translate_query(query: str, target_langs: list[str]) -> dict[str, str]:
    """One prompt, N translations, JSON out. Failure degrades to no fan-out
    for the languages it lost, and says so (`_said_lost`): never silently.

    NO CAP ON N. A search goes out in every language its text indexes hold
    (docs/05 §5.2; operator, 2026-09-18), and this used to keep the first
    twelve codes it was handed, silently. The budget grows with the list
    and with the query (`translate_budget`)."""
    targets = [l for l in target_langs if l]
    if not targets:
        return {}
    prompt = (
        "Translate the following search query into each of these ISO language "
        f"codes: {', '.join(targets)}.\n"
        f"Query: {query}\n"
        'Reply with ONLY a JSON object mapping language code to translation, '
        'e.g. {"fr": "...", "de": "..."}.'
    )
    budget = translate_budget(query, len(targets))
    try:
        reply = chat_reply([{"role": "user", "content": prompt}], temperature=0.0,
                           max_tokens=budget, level=Level.TRANSLATE)
    except Exception as e:  # noqa: BLE001 — the search goes on in the query's own language
        _said_lost(targets, targets, f"the chat model did not answer: {type(e).__name__}: {e}"[:300])
        return {}
    got = {k: v for k, v in _pairs(reply.text.strip()).items() if k in targets}
    lost = [t for t in targets if t not in got]
    if lost:
        why = (f"its answer was cut at the {budget}-token cap" if reply.finish_reason == "length"
               else "its answer did not hold them" + (f" (ended: {reply.finish_reason})"
                                                       if reply.finish_reason else ""))
        _said_lost(targets, lost, why)
    return got


def _said_lost(targets: list[str], lost: list[str], why: str) -> None:
    """One line where a query's translation lost languages (the query's text
    is not logged: the line says how much and why)."""
    print(f"[query] the chat model translated a query into {len(targets) - len(lost)} of "
          f"{len(targets)} languages; missing {', '.join(lost)}: {why}", flush=True)


# A query may limit its results to documents WRITTEN IN some languages
# ("… solo testi in tedesco"); every other query searches all of them
# (operator, 2026-09-18). The model names the instruction VERBATIM and the
# code checks it, because qwen3:8b asked only for codes (measured on the
# node that day) restricted "Russian novels about war" to Russian, "lingua
# latina grammatica" to Latin, a plain Italian query to Italian, and
# rarely removed the instruction from the query. Returning the phrase made
# those misses — "Geschichte des Walfangs" still came back as the phrase
# for German — and a phrase that is the whole query, or is not in it, is
# refused: the failure is then a search over every language, which is the
# default, never a silent narrowing.
_RESTRICT_SYSTEM = (
    "You find, in a search query, an explicit instruction limiting the results to "
    "documents WRITTEN IN certain languages, such as 'only texts in German' or 'solo "
    "fonti in francese'. A language, nation or people that is the TOPIC of the search "
    "is not such an instruction ('Russian novels', 'German history', 'Latin grammar' "
    "are topics), and neither is the language the query itself is written in, nor the "
    "language of the answer. Also name the language the query itself is written in. "
    # A NAME IS WRITTEN IN NO LANGUAGE (operator, 2026-12-16: "a query with
    # only the name of a painter cannot decide the language of the summary
    # using the painter's nationality"): "Caravaggio" read as Italian made
    # the AI summary Italian; empty, the reader's default language answers
    # (`language_plan.answer_default`)
    "A query that is only a name or names (a person, a place, a work), with no word of any "
    "language, is written in no language: its lang is empty, whatever country the name is from. "
    'Reply with ONLY JSON: {"phrase": "<the instruction copied verbatim from the query, '
    'or empty>", "only": [<ISO 639-1 codes it names>], "lang": "<ISO 639-1 code of the '
    'language the query is written in, or empty>"}.'
    # QWEN3'S OWN SWITCH, in the prompt. The node's chat model (Qwen3-8B on
    # LocalAI, 2026-10-09) ignores `chat_template_kwargs.enable_thinking`,
    # thinks first, and spent this call's whole token budget doing it: the
    # answer's `content` was "" with `finish_reason: length` and the
    # thinking in `reasoning` — on all 451 queries of
    # docs/notes/one-language-per-work.md, so no restriction was ever
    # honoured and no plan was ever cached. With "/no_think" the same
    # request answered the JSON in 25 tokens (measured on the node).
    " /no_think")
_RESTRICT_SHOTS = (
    ("German history of whaling", {"phrase": "", "only": [], "lang": "en"}),
    ("whaling history, only sources in German",
     {"phrase": "only sources in German", "only": ["de"], "lang": "en"}),
    ("romanzi russi sulla guerra", {"phrase": "", "only": [], "lang": "it"}),
    ("poesia dell'Ottocento, solo testi in francese o spagnolo",
     {"phrase": "solo testi in francese o spagnolo", "only": ["fr", "es"], "lang": "it"}),
    ("explain the causes of scurvy, answer in Italian", {"phrase": "", "only": [], "lang": "en"}),
    ("Caravaggio", {"phrase": "", "only": [], "lang": ""}),
    ("i dipinti di Caravaggio", {"phrase": "", "only": [], "lang": "it"}),
)
#: room for the JSON (≈ 30 tokens) and for a short thought where a model
#: thinks anyway; 120 was all thought on the node
RESTRICT_MAX_TOKENS = 400
#: the call sits on every translated search's path, before any leg runs:
#: its own bound, not LLM_TIMEOUT's 300 s (a cold load is bounded apart)
RESTRICT_TIMEOUT_S = 30.0
_readings: dict[str, "Reading"] = {}
_READINGS_MAX = 512


class Reading(tuple):
    """`(codes, core)` — what `language_restriction` has always returned,
    and equal to that pair — plus `lang`, the language the query is
    written in (an ISO 639-1 code), or None when the model did not say."""
    lang: str | None

    def __new__(cls, codes: list[str], core: str, lang: str | None = None) -> "Reading":
        obj = super().__new__(cls, (codes, core))
        obj.lang = lang
        return obj


def reset_readings() -> None:
    _readings.clear()


def _last_json_object(raw: str) -> dict | None:
    """The LAST parseable JSON object in `raw`: a reply may carry a thought
    before its answer (`<think>` left unclosed by a cut, or prose with
    braces in it), and the answer is what comes last."""
    raw = strip_think(raw)
    if "<think>" in raw:
        raw = raw[:raw.index("<think>")]          # a thought cut off by the budget
    end = raw.rfind("}")
    start = raw.rfind("{", 0, end + 1)
    while start != -1 and end != -1:
        try:
            obj = json.loads(raw[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        start = raw.rfind("{", 0, start)
    return None
_LANG_CODE = re.compile(r"[a-z]{2,3}")
#: what is left around a removed instruction: "whales, only in German" -> "whales"
_JOIN_EDGES = " \t\n,;:.-–—/|，、。；："


def strip_instruction(query: str, start: int, end: int) -> str:
    """`query` without `query[start:end]`, and the separators it leaves."""
    return re.sub(r"\s+", " ", query[:start] + " " + query[end:]).strip(_JOIN_EDGES)


def language_restriction(query: str) -> Reading | None:
    """(codes, the query without the instruction) when `query` limits its
    results to documents written in those languages; ([], query) when it
    does not; None when the model could not be asked or answered nothing
    parseable — the caller searches every language and says so. The pair
    is a `Reading`, whose `lang` is the language the query is written in
    (one hit per work shows a work in it, app/ask/works.py).

    Thinking off by the model's own switch (`/no_think`, above), room for
    a thought anyway, the last JSON object of the reply read, its own
    timeout, and every answer remembered per query text (a failure is not:
    the next search asks again)."""
    hit = _readings.get(query)
    if hit is not None:
        return hit
    messages = [{"role": "system", "content": _RESTRICT_SYSTEM}]
    for q, a in _RESTRICT_SHOTS:
        messages += [{"role": "user", "content": q},
                     {"role": "assistant", "content": json.dumps(a, ensure_ascii=False)}]
    messages.append({"role": "user", "content": query})
    try:
        raw = chat(messages, temperature=0.0, max_tokens=RESTRICT_MAX_TOKENS, num_ctx=4096,
                   timeout=RESTRICT_TIMEOUT_S)
        obj = _last_json_object(raw)
    except Exception:
        return None
    if obj is None:
        return None
    phrase = obj.get("phrase") if isinstance(obj.get("phrase"), str) else ""
    only = obj.get("only") if isinstance(obj.get("only"), list) else []
    lang = obj.get("lang").strip().lower() if isinstance(obj.get("lang"), str) else ""
    lang = lang if _LANG_CODE.fullmatch(lang) else None
    codes = sorted({c.strip().lower() for c in only if isinstance(c, str)
                    and _LANG_CODE.fullmatch(c.strip().lower())})
    phrase = phrase.strip()
    found = re.search(re.escape(phrase), query, re.I) if phrase else None
    if not codes or found is None:
        reading = Reading([], query, lang)
    else:
        core = strip_instruction(query, found.start(), found.end())
        # the whole query called an instruction: the topic, misread
        reading = Reading(codes, core, lang) if core else Reading([], query, lang)
    if len(_readings) >= _READINGS_MAX:
        _readings.clear()
    _readings[query] = reading
    return reading


# NAME THE LANGUAGE, NEVER JUST THE CODE. Asked to translate "into the
# language with ISO code 'it'", qwen3:8b answers {"1": "it", "2": "it", …}
# — it reads the code as the thing to emit. That parses as valid JSON with
# one non-empty string per passage, so the Ask page painted the literal
# text "it" over every snippet: the failure that passes every check and is
# wrong. With the name ("Italian (ISO code 'it')") the same 11 passages
# come back translated. Measured on the node, 2026-09-12: code → 5.0 s,
# 147 bytes, 11 × "it"; name → 56.1 s, 4569 bytes, 11 real translations.
# A code with no entry here degrades to the bare code, so
# tests/test_result_languages.py pins this table against the picker's.
LANGUAGE_NAMES = {
    "en": "English", "de": "German", "fr": "French", "it": "Italian",
    "es": "Spanish", "pt": "Portuguese", "nl": "Dutch", "pl": "Polish",
    "ru": "Russian", "ja": "Japanese", "zh": "Chinese", "tr": "Turkish",
    "fa": "Persian",
    # every language app/ask/query_language.py can guess, so Ask's loop names
    # the reader's language rather than its code (2026-11-03)
    "da": "Danish", "eo": "Esperanto", "fi": "Finnish", "hu": "Hungarian",
    "la": "Latin", "no": "Norwegian", "ro": "Romanian", "sv": "Swedish",
    "tl": "Tagalog", "el": "Greek", "ar": "Arabic", "he": "Hebrew", "ko": "Korean",
}


def language_phrase(lang: str) -> str:
    """How a prompt should name `lang` — the name plus the code, or the
    bare code when we have no name for it."""
    name = LANGUAGE_NAMES.get(lang.lower())
    return f"{name} (ISO code {lang!r})" if name else f"the language with ISO code {lang!r}"


_WS_RUN = re.compile(r"[ \t ]+")
_BLANK_RUN = re.compile(r"\n{3,}")


def flatten_whitespace(text: str) -> str:
    """Collapse the ORIGIN'S PAGE LAYOUT before handing a passage to the
    model. Runs of spaces become one, CRLF becomes LF, three or more
    newlines become two.

    NECESSARY, not tidying. A Gutenberg snippet carries the book's
    typesetting — centred title pages, indented verse, CRLF — and on that
    input qwen3:8b degenerates: it starts reproducing the whitespace and
    emits `\\n` until it stops, returning 92 bytes of truncated JSON and
    losing the whole batch. Measured on the node, 2026-09-12, the same 11
    passages with the language NAMED either way:

        raw      1.6 s     92 B   0/11 translated
        cleaned  56.5 s  4569 B  11/11

    An earlier A/B appeared to clear cleaning of any role; it compared
    raw-with-code against cleaned-with-name and never isolated
    raw-with-name, which is the combination that fails.

    Only what is SENT is flattened. The snippet on the page and the
    original in the provenance drawer are untouched, and a translation is
    still compared against the original the caller sent.
    """
    return _BLANK_RUN.sub("\n\n", _WS_RUN.sub(
        " ", text.replace("\r\n", "\n").replace("\r", "\n"))).strip()


def _parse_numbered(raw: str) -> dict[str, str]:
    """The model's numbered JSON, salvaging a truncated tail.

    `json.loads` on the whole object is the fast path. When it raises —
    the model ran out of tokens mid-value, or degenerated — every
    COMPLETE `"n": "…"` pair is still recoverable, and losing only the
    tail beats losing the batch: a single bad passage used to take all
    eleven with it (`failed=True`, nothing translated, observed live).
    """
    body = raw[raw.find("{"): raw.rfind("}") + 1]
    try:
        obj = json.loads(body)
        if isinstance(obj, dict):
            return {str(k): v for k, v in obj.items() if isinstance(v, str)}
    except Exception:
        pass
    out: dict[str, str] = {}
    for m in re.finditer(r'"(\d+)"\s*:\s*"((?:[^"\\]|\\.)*)"', raw):
        try:
            out[m.group(1)] = json.loads('"' + m.group(2) + '"')
        except Exception:
            continue
    return out


def translate_texts(texts: list[str], lang: str) -> list[str | None]:
    """Translate several passages into ISO language `lang` in ONE prompt
    (STATUS 5j: the Ask page's "show results in"). Returns one entry per
    input — the translation, or **None** for a passage the model dropped —
    or [] when the whole call failed. Numbered JSON in and out keeps
    passages from bleeding into each other.

    NONE, NOT THE ORIGINAL, for a drop. This used to return the original
    text, which is indistinguishable from a translation that happens to
    match — so `/ask/translate` cached it as the translation for
    `(chunk_id, lang)` and that passage could never be translated again
    for the life of the process. Re-selecting the language could not
    repair it, which is precisely what the operator asked the switch to
    be able to do.

    THE FENCE IS `<<n>>`, not `[n]`. The batch used to be numbered `[1]`,
    `[2]` … and the Ask page's snippets already begin with their own rank
    marker `[1] `, so the model was handed `[1] [1] the lighthouse…` and
    had to guess which bracket was the protocol. A passage lost that way
    came back as a silent drop, which the caching above then made
    permanent. The marker has also left the snippet (see
    `_ask_results.html`), but the fence stays distinct so the two can
    never collide again — a citation `[3]` inside a passage is content and
    must survive verbatim.
    """
    items = [flatten_whitespace(t) for t in texts]
    if not items or not lang:
        return []
    numbered = "\n\n".join(f"<<{i + 1}>> {t}" for i, t in enumerate(items))
    prompt = (
        f"Translate each numbered passage below into {language_phrase(lang)}. "
        f"Each passage starts with a fence like <<2>> which is NOT part "
        f"of the text. Keep numbers, names, citations like [3] and formatting as "
        f"they are; do not summarise, do not add commentary.\n\n{numbered}\n\n"
        'Reply with ONLY a JSON object mapping each fence number to its '
        'translation, e.g. {"1": "...", "2": "..."}.'
    )
    try:
        raw = chat([{"role": "user", "content": prompt}], temperature=0.0,
                   # from the PRE-CLEAN lengths on purpose. The cap has to
                   # cover the OUTPUT, whose length tracks what the passage
                   # says and not how the origin laid it out, and 3279 —
                   # this formula over the uncleaned batch — is the value
                   # the 11/11 run was measured at. Deriving it from the
                   # flattened text would quietly tighten a budget nobody
                   # had re-measured.
                   max_tokens=max(600, 2 * sum(len(t) for t in texts) // 3 + 200),
                   num_ctx=16384, level=Level.TRANSLATE)
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            raw = raw[raw.find("{"):]
        obj = _parse_numbered(raw)
    except Exception:
        return []
    # NOTHING recovered is a whole-batch failure, not N misses: the page
    # says "translation into it unavailable — showing the originals",
    # which is the true account. A PARTIAL batch keeps the distinction —
    # those are misses, and the page names how many.
    if not obj:
        return []
    # An answer that is only the language's code or name is the echo
    # described above, not a translation. Belt and braces behind
    # `language_phrase`: it must surface as a MISS, never as content.
    out: list[str | None] = []
    for i, _original in enumerate(items):
        value = obj.get(str(i + 1))
        ok = (isinstance(value, str) and value.strip()
              and not _is_echo(value, lang))
        out.append(value if ok else None)
    return out


def _is_echo(value: str, lang: str) -> bool:
    echo = {lang.strip().lower(), (LANGUAGE_NAMES.get(lang.lower()) or "").lower()}
    echo.discard("")
    return value.strip().lower() in echo


def is_translation(value: str, original: str, lang: str) -> bool:
    """Whether a model's output for `original` may be shown and cached as
    its translation: not empty, not the language's name or code, and not
    the input handed back (compared as it was sent — flattened)."""
    return (bool(value.strip()) and not _is_echo(value, lang)
            and flatten_whitespace(value) != flatten_whitespace(original))


class StreamCut(RuntimeError):
    """A streamed answer that did not end whole (`StreamEnd.whole`): the
    endpoint reported an error in mid-stream, capped it, or closed it before
    its end marker. Its message is `StreamEnd.why()`."""


def translate_stream(text: str, lang: str):
    """ONE passage into ISO language `lang`, yielded as the model writes it.

    RAISES `StreamCut` WHERE THE TRANSLATION DID NOT END WHOLE (2026-11-25).
    The stream's end was read and dropped here, so a passage the model server
    cut — an error event in mid-stream, which LocalAI follows with its
    ordinary `[DONE]` (Tensor's reading of core/http/endpoints/openai/chat.go,
    that day), a token cap, a stream closed early — came back as a finished
    translation: painted as one and KEPT as the passage's translation for
    every later reader. The entries are translated in full or shown in
    their original; a cut one is a miss, and its caller says so.

    The Ask page translates its entries IN FULL (operator, 2026-09-18),
    and a whole chunk measured 58.6 s on the node (3,819 characters, 1,266
    tokens at 22 tok/s) — so a page of them is minutes, and the only way
    the switch can act "immediately" is to show the words as they come:
    the first arrived after 1.96 s. Plain text, not numbered JSON: one
    passage has no neighbours to keep apart, and JSON cannot be painted
    until it closes. The budget is the input's length in tokens, which no
    measured language pair has approached (1,266 tokens for 3,819 chars).
    """
    prompt = (
        f"Translate the passage below into {language_phrase(lang)}. Keep numbers, "
        f"names, citations like [3] and paragraph breaks as they are; translate all "
        f"of it, do not summarise, do not add commentary. Reply with ONLY the "
        f"translation.\n\n{flatten_whitespace(text)}")
    end = yield from chat_stream([{"role": "user", "content": prompt}], temperature=0.0,
                                 max_tokens=max(600, len(text) + 200), level=Level.TRANSLATE)
    if not end.whole:
        raise StreamCut(end.why())
