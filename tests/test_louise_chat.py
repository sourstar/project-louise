"""`louise-chat` (app/plain_chat.py; operator, 2026-12-05: "Build louise-chat"):
the node's chat model itself on Louise's `/v1`, with no search. One model name
whatever the node's mode — the mode's chat model answers — through Louise's
own client (so its memory management), the client's messages and sampling
passed as sent, the answer naming the model that wrote it."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import api, config, db, llm, node_mode, plain_chat
from tests.test_mode_of_use import platform  # noqa: F401

CONVERSATION = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Ciao"},
                {"role": "assistant", "content": "Ciao!"}, {"role": "user", "content": "Come stai?"}]


@pytest.fixture
def client(isolated_config, platform, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    with TestClient(api.app) as c:
        yield c


ADMIN = {"X-Admin-Token": "sekrit"}


@pytest.fixture
def model(monkeypatch):
    """The chat client's calls, answered without a model; no search allowed."""
    seen: list[dict] = []

    def chat_ended(messages, temperature=0.3, max_tokens=1500, num_ctx=16384, *, sampling=None, **k):
        seen.append({"messages": messages, "temperature": temperature, "max_tokens": max_tokens,
                     "sampling": sampling, "model": config.CHAT_MODEL})
        return f"answered by {config.CHAT_MODEL}", "stop"

    def chat_stream(messages, temperature=0.3, max_tokens=None, num_ctx=16384, *, sampling=None, **k):
        seen.append({"messages": messages, "temperature": temperature, "max_tokens": max_tokens,
                     "sampling": sampling, "model": config.CHAT_MODEL, "stream": True})
        yield "Bene, "
        yield "grazie."
        return llm.StreamEnd("stop", True, None)

    def no_search(*a, **k):
        raise AssertionError("louise-chat searched")
    monkeypatch.setattr(llm, "chat_ended", chat_ended)
    monkeypatch.setattr(llm, "chat_stream", chat_stream)
    monkeypatch.setattr(api, "_run_search", no_search)
    return seen


def _events(text: str) -> list:
    return [json.loads(line[6:]) for line in text.splitlines()
            if line.startswith("data: ") and line != "data: [DONE]"]


def test_it_is_listed_beside_the_searches(client):
    ids = [m["id"] for m in client.get("/v1/models", headers=ADMIN).json()["data"]]
    assert ids[:2] == ["louise", plain_chat.MODEL_ID]


@pytest.mark.parametrize(("mode", "answers"), [("query", "chat-35b"), ("embed", "chat-9b")])
def test_one_name_whatever_the_mode_the_modes_model_answers(client, model, mode, answers):
    node_mode.switch(mode, by="test")
    r = client.post("/v1/chat/completions", headers=ADMIN,
                    json={"model": "louise-chat", "messages": CONVERSATION})
    assert r.status_code == 200
    got = r.json()
    assert got["model"] == answers and got["choices"][0]["message"]["content"] == f"answered by {answers}"
    assert model[-1]["model"] == answers


def test_the_conversation_and_the_clients_sampling_go_as_sent(client, model):
    client.post("/v1/chat/completions", headers=ADMIN,
                json={"model": "louise-chat", "messages": CONVERSATION, "temperature": 0.8, "top_p": 0.9,
                      "max_tokens": 200, "seed": 7})
    call = model[-1]
    assert call["messages"] == CONVERSATION, "the system message and every turn, unchanged"
    assert (call["temperature"], call["max_tokens"]) == (0.8, 200)
    assert call["sampling"] == {"top_p": 0.9, "seed": 7}


def test_what_the_client_leaves_out_the_models_file_decides(client, model):
    client.post("/v1/chat/completions", headers=ADMIN, json={"model": "louise-chat", "messages": CONVERSATION})
    call = model[-1]
    assert (call["temperature"], call["max_tokens"], call["sampling"]) == (None, None, None), \
        "not Louise's 0.3: a regular chat runs at its own model's sampling"


def test_a_stream_is_openais_and_names_the_model(client, model):
    node_mode.switch("query", by="test")
    r = client.post("/v1/chat/completions", headers=ADMIN,
                    json={"model": "louise-chat", "messages": CONVERSATION, "stream": True, "temperature": 0})
    events = _events(r.text)
    assert r.text.rstrip().endswith("data: [DONE]")
    assert {e["model"] for e in events} == {"chat-35b"}
    assert events[0]["choices"][0]["delta"]["role"] == "assistant"
    text = "".join(e["choices"][0]["delta"].get("content", "") for e in events)
    assert text == "Bene, grazie."
    assert events[-1]["choices"][0]["finish_reason"] == "stop"
    assert model[-1]["stream"] and model[-1]["temperature"] == 0


def _streamed(client, monkeypatch, end):
    def chat_stream(messages, *a, **k):
        yield "Bene"
        return end
    monkeypatch.setattr(llm, "chat_stream", chat_stream)
    r = client.post("/v1/chat/completions", headers=ADMIN,
                    json={"model": "louise-chat", "messages": CONVERSATION, "stream": True, "max_tokens": 1})
    events = _events(r.text)
    return "".join(e["choices"][0]["delta"].get("content", "") for e in events), \
        events[-1]["choices"][0]["finish_reason"]


def test_a_capped_answer_ends_as_openai_says_with_nothing_added(client, monkeypatch):
    """2026-12-05, live: a stream capped at the client's max_tokens carried
    "[answer cut: …]" in its text — in an Open WebUI title, say. The cap is
    `finish_reason` "length", the text the model's alone; streamed or whole."""
    assert _streamed(client, monkeypatch, llm.StreamEnd("length", True, None)) == ("Bene", "length")
    monkeypatch.setattr(llm, "chat_ended", lambda *a, **k: ("Bene", "length"))
    r = client.post("/v1/chat/completions", headers=ADMIN,
                    json={"model": "louise-chat", "messages": CONVERSATION, "max_tokens": 1})
    choice = r.json()["choices"][0]
    assert (choice["message"]["content"], choice["finish_reason"]) == ("Bene", "length")


@pytest.mark.parametrize(("end", "why"), [
    (llm.StreamEnd(None, False, None), "the stream closed before its end marker"),
    (llm.StreamEnd(None, True, "out of memory"), "the endpoint reported an error: out of memory")])
def test_a_broken_stream_says_so_in_its_text(client, monkeypatch, end, why):
    assert _streamed(client, monkeypatch, end) == (f"Bene\n[answer cut: {why}]", "stop")


def test_a_conversation_over_the_context_is_the_clients_error(client, monkeypatch):
    import httpx

    def chat_ended(*a, **k):
        req = httpx.Request("POST", "http://gpu:8080/v1/chat/completions")
        raise llm.ContextExceeded("400 Bad Request", request=req, response=httpx.Response(400, request=req),
                                  requested=40_000, available=32_768)
    monkeypatch.setattr(llm, "chat_ended", chat_ended)
    r = client.post("/v1/chat/completions", headers=ADMIN, json={"model": "louise-chat", "messages": CONVERSATION})
    assert r.status_code == 400 and r.json()["error"]["code"] == "context_length_exceeded"
    assert "40,000 of 32,768" in r.json()["error"]["message"]


def test_it_goes_through_louises_own_client(client, monkeypatch, platform):  # noqa: F811
    """The real `llm.chat`: loaded first by `warm` (the node's memory
    management), the mode's model in the body, the client's sampling in it,
    nothing of Louise's own (no 0.3, no 1500-token cap)."""
    sent: list = []
    monkeypatch.setattr(config, "CHAT_API", "openai")
    monkeypatch.setattr(config, "CHAT_URL", "http://gpu:8080")
    monkeypatch.setattr(llm, "warm", lambda level=None: sent.append(("warm", config.CHAT_MODEL)))

    class Answer:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}
    monkeypatch.setattr(llm, "_post_with_room", lambda post, answer: Answer())
    monkeypatch.setattr(llm.httpx.Client, "post", lambda self, url, json=None, **k: sent.append(("post", json)))
    node_mode.switch("embed", by="test")
    calls = []
    real = llm._request

    def request(*a, **k):
        url, body = real(*a, **k)
        calls.append(body)
        return url, body
    monkeypatch.setattr(llm, "_request", request)
    r = client.post("/v1/chat/completions", headers=ADMIN,
                    json={"model": "louise-chat", "messages": CONVERSATION, "top_k": 20})
    assert r.status_code == 200 and r.json()["model"] == "chat-9b"
    assert sent[0] == ("warm", "chat-9b"), "loaded through Louise before the request"
    body = calls[-1]
    assert body["model"] == "chat-9b" and body["messages"] == CONVERSATION and body["top_k"] == 20
    assert "temperature" not in body and "max_tokens" not in body


def test_a_search_model_still_searches(client, model):
    with pytest.raises(AssertionError, match="searched"):
        client.post("/v1/chat/completions", headers=ADMIN, json={"model": "louise", "messages": CONVERSATION})


@pytest.mark.parametrize("stream", [False, True])
def test_each_answer_says_its_line_in_the_nodes_event_log(client, model, stream):
    """The line is WRITTEN, not only attempted: the route opens the log
    connection, the threadpool or the stream's iterations write it (2026-12-05,
    live: every line refused, "SQLite objects created in a thread can only be
    used in that same thread")."""
    node_mode.switch("embed", by="test")
    client.post("/v1/chat/completions", headers=ADMIN,
                json={"model": "louise-chat", "messages": CONVERSATION, "stream": stream})
    lines = [r[0] for r in db.control().execute("SELECT message FROM events WHERE stage = 'chat'")]
    assert any(m.startswith("louise-chat: ") and m.endswith(" by chat-9b") for m in lines), lines


def test_a_requests_log_connection_is_written_from_another_thread(isolated_config):
    """Louise's own answer stream too: `answer_parts` writes its lines from
    whichever thread runs each iteration, on the connection its route opened."""
    from concurrent.futures import ThreadPoolExecutor
    con = api._log_con()
    with ThreadPoolExecutor(1) as pool:
        pool.submit(db.log_event, con, "info", "chat", "answer: from another thread").result()
    assert con.execute("SELECT COUNT(*) FROM events WHERE message = 'answer: from another thread'").fetchone()[0] == 1


@pytest.mark.parametrize(("dialect", "answer", "ended"), [
    ("openai", {"choices": [{"message": {"content": "Be"}, "finish_reason": "length"}]}, "length"),
    ("openai", {"choices": [{"message": {"content": "Be"}}]}, None),
    ("ollama", {"message": {"content": "Be"}, "done_reason": "length"}, "length")])
def test_the_client_reads_how_the_answer_ended(isolated_config, monkeypatch, dialect, answer, ended):
    monkeypatch.setattr(config, "CHAT_API", dialect)
    monkeypatch.setattr(config, "CHAT_URL", "http://gpu:8080")
    monkeypatch.setattr(llm, "warm", lambda level=None: None)

    class Answer:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return answer
    monkeypatch.setattr(llm, "_post_with_room", lambda post, answer: Answer())
    assert llm.chat_ended([{"role": "user", "content": "x"}], max_tokens=1) == ("Be", ended)
    assert llm.chat([{"role": "user", "content": "x"}], max_tokens=1) == "Be"
