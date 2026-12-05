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
(app/model_use.py) — what a client talking to LocalAI directly bypasses.

What the client sends is what the model gets: its messages as they are (a
system message included), its temperature and other sampling values, its
`max_tokens`; whatever it leaves out, the model's own file decides
(`llm._request`). The answer's `model` names the model that answered — the
mode's when the request came — as OpenAI names the snapshot behind an alias.

Not passed: `tools` (a client's NATIVE function calling; Open WebUI's
default, prompt-based mode works, since it is plain chat). Nothing of the
conversation is logged: one line per answer with its size, time and model.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx

from . import config, db, llm

log = logging.getLogger(__name__)

#: the model id on `/v1/models` (app/web.py `model_ids`)
MODEL_ID = "louise-chat"

#: while nothing has come (a cold load, a long prompt), a comment line goes
#: out so nothing on the way closes the connection (as `api.answer_parts`)
KEEPALIVE_S = 5.0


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
    temperature, max_tokens, other = sampling_of(fields)
    model = answered_by()
    t0 = time.time()
    try:
        text = llm.chat(messages, temperature=temperature, max_tokens=max_tokens, sampling=other or None)
    except (llm.ChatRefused, httpx.HTTPError) as e:
        _said(con, "warn", f"{MODEL_ID}: refused after {time.time() - t0:.1f} s by {model}: {e}")
        return refused(e)
    _said(con, "info", f"{MODEL_ID}: {len(text)} chars in {time.time() - t0:.1f} s by {model}")
    return 200, {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion",
                 "created": int(time.time()), "model": model,
                 "choices": [{"index": 0, "finish_reason": "stop",
                              "message": {"role": "assistant", "content": text}}]}


def parts(messages: list[dict], fields: dict[str, Any], con) -> Iterator[tuple[str, Any]]:
    """The answer as it comes: ("delta", text), ("keepalive", None) while
    nothing has arrived for KEEPALIVE_S, then ("end", finish_reason) — or
    ("cut", why) first when the stream ended short. The model runs in a
    thread, so a keepalive can go out while it loads; closing this generator
    stops it writing."""
    temperature, max_tokens, other = sampling_of(fields)
    model = answered_by()
    q: queue.Queue = queue.Queue()
    stop = threading.Event()

    def pump() -> None:
        it = llm.chat_stream(messages, temperature=temperature, max_tokens=max_tokens,
                             sampling=other or None)
        try:
            while not stop.is_set():
                try:
                    q.put(("delta", next(it)))
                except StopIteration as s:
                    q.put(("end", s.value))
                    return
        except BaseException as e:   # noqa: BLE001 — said to the reader, never lost in a thread
            q.put(("error", e))
        finally:
            it.close()

    threading.Thread(target=pump, name="louise-chat", daemon=True).start()
    t0 = time.time()
    chars, first, why, finish = 0, None, None, "stop"
    try:
        while True:
            try:
                kind, value = q.get(timeout=KEEPALIVE_S)
            except queue.Empty:
                yield ("keepalive", None)
                continue
            if kind == "delta":
                if first is None:
                    first = time.time() - t0
                chars += len(value)
                yield ("delta", value)
                continue
            if kind == "error":
                why = (refused(value)[1]["error"]["message"]
                       if isinstance(value, (llm.ChatRefused, httpx.HTTPError))
                       else f"{type(value).__name__}: {value}")
            elif value is None or not value.whole:
                why = value.why() if value is not None else "the stream said no end"
                finish = (value.finish_reason if value is not None and value.finish_reason else "stop")
            break
    except GeneratorExit:
        stop.set()
        raise
    secs = time.time() - t0
    if why is not None:
        _said(con, "warn", f"{MODEL_ID}: answer cut after {chars} chars, {secs:.1f} s, by {model}: {why}")
        yield ("cut", why)
    else:
        lead = f", first word at {first:.1f} s" if first is not None else ""
        _said(con, "info", f"{MODEL_ID}: {chars} chars in {secs:.1f} s{lead} by {model}")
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
            elif kind == "delta":
                yield chunk({"content": value})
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
