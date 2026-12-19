"""`louise-chat`: the node's chat model itself, with no search (operator,
2026-12-05: "Build louise-chat").

An OpenAI client (Open WebUI) that picks `louise-chat` on Louise's `/v1`
talks to the chat model of the node's MODE — `[models] chat_large` in query
mode, `chat_small` in embed mode, `chat` in custom (`config.chat_model_for`,
resolved on every request), so switching the mode needs nothing of the
person. It goes through the same client as Louise's own answers
(`llm.chat`, `llm.chat_stream`), and so through the node's memory
management: the model loaded before the request (`llm.warm`), room made on
the card where it was refused, the gate's level CHAT, its use counted
(app/engines/model_use.py) — what a client talking to LocalAI directly bypasses.

What the client sends is what the model gets: its messages as they are (a
system message included), its temperature and other sampling values, its
`max_tokens`; whatever it leaves out, the model's own file decides
(`llm._request`). The answer's `model` names the model that answered — the
mode's when the request came — as OpenAI names the snapshot behind an alias.
An answer the token cap ended says so as OpenAI does, by `finish_reason`
"length" and nothing else: a client that asked for 20 tokens (Open WebUI's
titles and tags) gets 20 tokens of the model's, never a note of ours in
them. A stream that broke (an error, no end) is the one that says so in its
text, since the protocol has no other way to.

NATIVE FUNCTION CALLING (operator, 2026-12-05, "B": passed, and streamed
word by word): the client's `tools`, `tool_choice` and
`parallel_tool_calls` go to the model as sent; the calls it asks for come
back as OpenAI's `tool_calls` — in a stream as the endpoint's own
`delta.tool_calls`, relayed as they come — ended by `finish_reason`
"tool_calls"; the client runs its tools and sends their results as `tool`
messages, which go as sent like every other turn. Nothing of the
conversation is logged: one line per answer with its size, time, model and
how many tool calls it asked for.

THINKING (operator, 2026-12-06: "Fix also the reasoning of the louise chat
through openwebui, and set the reasoning level to the recommended one for
'chat'"). Louise's own answers think not at all (every chat model file turns
it off: the hidden reasoning delayed and misled them, STATUS 2026-10). A
conversation here thinks as the model's own card recommends for common
tasks: `THINKING`, by the model's name, gives that level, the words its
template takes and the card's sampling for thinking. The client's
`reasoning_effort` (Open WebUI's "Reasoning Effort", per model or per chat)
wins; OpenAI's words a template lacks go to the nearest it takes (`NEAREST`),
and any other is refused with the levels named. Sampling the client did not
send is the card's for thinking; "off" keeps the file's. The reasoning comes
back as `reasoning_content` (in a stream, `delta.reasoning_content`), which
Open WebUI shows folded above the answer. A model `THINKING` does not name
answers as before, its file's thinking, and the log line says the client's
level was not applied.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from ..store import config, db
from ..engines import llm

log = logging.getLogger(__name__)

#: the model id on `/v1/models` (app/surfaces/web.py `model_ids`)
MODEL_ID = "louise-chat"

#: while nothing has come (a cold load, a long prompt), a comment line goes
#: out so nothing on the way closes the connection (as `api.answer_parts`)
KEEPALIVE_S = 5.0


@dataclass(frozen=True)
class Thinking:
    """A chat model's thinking in a conversation, as its own card states it."""
    default: str                          # the level the card recommends for common tasks
    levels: tuple[str, ...]               # the words its template takes
    sampling: dict[str, float | int]      # the card's sampling for thinking, SAMPLING_KEYS' names


#: each chat model's, by its name (Louise names every model file: the plain
#: file, its engine twins `--qwen4`, the `-hc16` and `-mtp` arms all carry it)
THINKING: dict[str, Thinking] = {
    # Qwen/Qwen4-35B-A3B's card, "Thinking Control": "`high`: for common tasks (default)"; the levels xhigh, high,
    # low, off. "Best Practices": "Thinking Mode: temperature=1.0, top_p=0.95, top_k=20, min_p=0.0,
    # presence_penalty=0.0, repetition_penalty=1.0" (llama.cpp's name for the last: repeat_penalty).
    "qwen4-35b-a3b": Thinking("high", ("xhigh", "high", "low", "off"),
                              {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0,
                               "presence_penalty": 0.0, "repeat_penalty": 1.0}),
}

#: OpenAI's level words a template may lack, to the nearest it takes:
#: medium to the card's "common tasks" level, minimal to its least thinking
NEAREST = {"none": "off", "minimal": "low", "medium": "high"}


class EffortRefused(ValueError):
    """A `reasoning_effort` the model's template does not take."""


def thinking_for(model: str) -> Thinking | None:
    """The model's `THINKING`, by its name; None where none is stated."""
    name = model.lower()
    return next((t for key, t in THINKING.items() if key in name), None)


def effort_of(fields: dict[str, Any], model: str) -> str | None:
    """The level this conversation's model thinks at: the client's, put in the
    template's words, else its card's for common tasks; None where `THINKING`
    names no thinking for the model (its file decides, as before)."""
    thinking = thinking_for(model)
    if thinking is None:
        return None
    asked = fields.get("reasoning_effort")
    if asked is None:
        return thinking.default
    level = NEAREST.get(str(asked).strip().lower(), str(asked).strip().lower())
    if level not in thinking.levels:
        raise EffortRefused(f"reasoning_effort {asked!r}: {model} takes {', '.join(thinking.levels)}")
    return level


def refusal(fields: dict[str, Any]) -> tuple[int, dict] | None:
    """The 400 a request's `reasoning_effort` earns before anything is asked of
    the model, or None: checked before a stream begins, so it is a status."""
    try:
        effort_of(fields, answered_by())
    except EffortRefused as e:
        return error(400, str(e), "unsupported_reasoning_effort")
    return None


def asked_of(fields: dict[str, Any]) -> tuple[float | None, int | None, dict[str, Any], str | None]:
    """(temperature, max_tokens, the other sampling values, the thinking level):
    what the client sent, the card's sampling for thinking where it sent none."""
    temperature, max_tokens, other = sampling_of(fields)
    model = answered_by()
    think = effort_of(fields, model)
    thinking = thinking_for(model)
    if think is not None and think != "off" and thinking is not None:
        card = dict(thinking.sampling)
        if temperature is None:
            temperature = card.get("temperature")
        other = {**{k: v for k, v in card.items() if k != "temperature" and fields.get(k) is None}, **other}
    return temperature, max_tokens, other, think


def _thought(think: str | None, fields: dict[str, Any], chars: int) -> str:
    """The log line's word on thinking."""
    if think is not None:
        return f", thinking {think}" + (f" ({chars} chars of reasoning)" if chars else "")
    if fields.get("reasoning_effort") is not None:
        return f", reasoning_effort {fields['reasoning_effort']!r} not applied (no thinking stated for the model)"
    return ""


def sampling_of(fields: dict[str, Any]) -> tuple[float | None, int | None, dict[str, Any]]:
    """(temperature, max_tokens, the other sampling values) the client SENT:
    `fields` holds only what the request carried (`ChatBody`'s fields set)."""
    temperature = fields.get("temperature")
    max_tokens = fields.get("max_tokens")
    if max_tokens is None:
        max_tokens = fields.get("max_completion_tokens")
    other = {k: v for k, v in fields.items()
             if k in llm.SAMPLING_KEYS and k != "temperature" and v is not None}
    return temperature, max_tokens, other


#: the protocol fields of a client's function calling, sent as given
TOOL_FIELDS = frozenset({"tools", "tool_choice", "parallel_tool_calls"})


def tools_of(fields: dict[str, Any]) -> dict[str, Any] | None:
    """The function-calling fields the client SENT, or None."""
    return {k: v for k, v in fields.items() if k in TOOL_FIELDS and v is not None} or None


def answered_by() -> str:
    """The chat model the node's mode names now (config.CHAT_MODEL)."""
    return str(config.CHAT_MODEL or "")


def error(status: int, message: str, code: str | None = None) -> tuple[int, dict]:
    return status, {"error": {"message": message, "type": "invalid_request_error"
                              if status < 500 else "server_error", "code": code}}


def refused(e: Exception) -> tuple[int, dict]:
    """A failed call as an OpenAI error: the prompt over the context is the
    client's (400, `context_length_exceeded`), the server's refusal keeps its
    status, an unreachable or slow server is 502 / 504."""
    if isinstance(e, llm.ContextExceeded):
        return error(400, f"the conversation is over the chat model's context ({e.requested:,} of "
                          f"{e.available:,} tokens)", "context_length_exceeded")
    if isinstance(e, llm.ChatRefused):
        return error(e.response.status_code if e.response is not None else 502, str(e))
    if isinstance(e, httpx.TimeoutException):
        return error(504, f"the chat model did not answer in time ({type(e).__name__})")
    return error(502, f"the chat model could not be reached ({type(e).__name__}: {e})")


def complete(messages: list[dict], fields: dict[str, Any], con) -> tuple[int, dict]:
    """One answer, whole: (status, the OpenAI body)."""
    refused_effort = refusal(fields)
    if refused_effort is not None:
        return refused_effort
    temperature, max_tokens, other, think = asked_of(fields)
    model = answered_by()
    t0 = time.time()
    try:
        reply = llm.chat_reply(messages, temperature=temperature, max_tokens=max_tokens,
                               sampling=other or None, fields=tools_of(fields), think=think)
    except (llm.ChatRefused, httpx.HTTPError) as e:
        _said(con, "warn", f"{MODEL_ID}: refused after {time.time() - t0:.1f} s by {model}: {e}")
        return refused(e)
    calls = reply.tool_calls
    finish = reply.finish_reason or ("tool_calls" if calls else "stop")
    message: dict[str, Any] = {"role": "assistant", "content": reply.text}
    if reply.reasoning:
        message["reasoning_content"] = reply.reasoning
    if calls:
        message["tool_calls"] = calls
        message["content"] = reply.text or None          # OpenAI's null beside the calls
    _said(con, "info", f"{MODEL_ID}: {len(reply.text)} chars in {time.time() - t0:.1f} s by {model}"
                       f"{_thought(think, fields, len(reply.reasoning))}{_calls(len(calls))}{_ending(finish)}")
    return 200, {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion",
                 "created": int(time.time()), "model": model,
                 "choices": [{"index": 0, "finish_reason": finish, "message": message}]}


def _ending(finish: str) -> str:
    return "" if finish in ("stop", "tool_calls") else f", ended by finish_reason={finish}" + (
        " (the token limit)" if finish == "length" else "")


def _calls(n: int) -> str:
    return f", {n} tool call{'s' if n != 1 else ''}" if n else ""


def parts(messages: list[dict], fields: dict[str, Any], con) -> Iterator[tuple[str, Any]]:
    """The answer as it comes: ("thought", the model's reasoning, where it
    thinks), ("delta", text), ("tools", the endpoint's
    `delta.tool_calls`), ("keepalive", None) while
    nothing has arrived for KEEPALIVE_S, then ("end", finish_reason) — the
    endpoint's, "length" for a cap — or ("cut", why) first when the stream
    BROKE (an error, no end marker). The model runs in a thread, so a
    keepalive can go out while it loads; closing this generator stops it
    writing."""
    temperature, max_tokens, other, think = asked_of(fields)
    model = answered_by()
    q: queue.Queue = queue.Queue()
    stop = threading.Event()

    def pump() -> None:
        it = llm.chat_stream(messages, temperature=temperature, max_tokens=max_tokens,
                             sampling=other or None, fields=tools_of(fields), think=think)
        try:
            while not stop.is_set():
                try:
                    got = next(it)
                    q.put(("tools", got.calls) if isinstance(got, llm.ToolDeltas)
                          else ("thought", got.text) if isinstance(got, llm.Thought) else ("delta", got))
                except StopIteration as s:
                    q.put(("end", s.value))
                    return
        except BaseException as e:   # noqa: BLE001 — said to the reader, never lost in a thread
            q.put(("error", e))
        finally:
            it.close()

    threading.Thread(target=pump, name="louise-chat", daemon=True).start()
    t0 = time.time()
    chars, thought, first, why, finish = 0, 0, None, None, "stop"
    called: set = set()                      # the tool calls asked for, by their index
    try:
        while True:
            try:
                kind, value = q.get(timeout=KEEPALIVE_S)
            except queue.Empty:
                yield ("keepalive", None)
                continue
            if kind == "thought":
                if first is None:
                    first = time.time() - t0
                thought += len(value)
                yield ("thought", value)
                continue
            if kind == "delta":
                if first is None:
                    first = time.time() - t0
                chars += len(value)
                yield ("delta", value)
                continue
            if kind == "tools":
                if first is None:
                    first = time.time() - t0
                called.update(c.get("index", i) for i, c in enumerate(value) if isinstance(c, dict))
                yield ("tools", value)
                continue
            if kind == "error":
                why = (refused(value)[1]["error"]["message"]
                       if isinstance(value, (llm.ChatRefused, httpx.HTTPError))
                       else f"{type(value).__name__}: {value}")
            elif value is None:
                why = "the stream said no end"
            elif value.error is not None or (value.finish_reason is None and not value.done):
                why = value.why()            # broke: said in the text, the protocol has no other way
            else:   # the endpoint's own end, a cap included
                finish = value.finish_reason or ("tool_calls" if called else "stop")
            break
    except GeneratorExit:
        stop.set()
        raise
    secs = time.time() - t0
    if why is not None:
        _said(con, "warn", f"{MODEL_ID}: answer cut after {chars} chars{_thought(think, fields, thought)}"
                           f"{_calls(len(called))}, {secs:.1f} s, by {model}: {why}")
        yield ("cut", why)
    else:
        lead = f", first word at {first:.1f} s" if first is not None else ""
        _said(con, "info", f"{MODEL_ID}: {chars} chars in {secs:.1f} s{lead} by {model}"
                           f"{_thought(think, fields, thought)}{_calls(len(called))}{_ending(finish)}")
    yield ("end", finish)


def chunks(messages: list[dict], fields: dict[str, Any], con) -> Iterator[str]:
    """`parts` in OpenAI's Server-Sent Events framing, ending `[DONE]`."""
    import json

    rid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    model = answered_by()

    def chunk(delta: dict, finish: str | None = None) -> str:
        return "data: " + json.dumps({"id": rid, "object": "chat.completion.chunk", "created": int(time.time()),
                                      "model": model, "choices": [{"index": 0, "delta": delta,
                                                                   "finish_reason": finish}]}) + "\n\n"
    yield chunk({"role": "assistant", "content": ""})
    it = parts(messages, fields, con)
    try:
        for kind, value in it:
            if kind == "keepalive":
                yield ": keepalive\n\n"
            elif kind == "thought":
                yield chunk({"reasoning_content": value})   # Open WebUI folds it above the answer
            elif kind == "delta":
                yield chunk({"content": value})
            elif kind == "tools":
                yield chunk({"tool_calls": value})     # the endpoint's own deltas, as they came
            elif kind == "cut":
                yield chunk({"content": f"\n[answer cut: {value}]"})
            elif kind == "end":
                yield chunk({}, value)
        yield "data: [DONE]\n\n"
    finally:
        it.close()                   # the reader left: the model stops writing


def _said(con, level: str, line: str) -> None:
    try:
        db.log_event(con, level, "chat", line[:900])
    except Exception as e:   # noqa: BLE001 — an answer never fails for its log line
        log.warning("%s (the event log refused it: %s)", line[:900], e)
