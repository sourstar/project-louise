"""The streamed answer's END is said (2026-10-13: "the answer was cut", and
nothing had recorded how it ended). `llm.chat_stream` returns a StreamEnd —
the endpoint's finish_reason, whether its end marker came, an error it
carried — and the answer prompt carries Qwen3's no-think switch, measured on
the node that day (app/ask/retrieval.py THINK_OFF)."""
import json

import httpx

from app.store import config
from app.engines import llm
from app.ask import retrieval


def _stream_client(monkeypatch, body: bytes, status: int = 200) -> None:
    def handler(request):
        return httpx.Response(status, content=body,
                              headers={"content-type": "text/event-stream"})
    real = httpx.Client
    monkeypatch.setattr(llm.httpx, "Client",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm, "warm", lambda level=None: None)


def _openai(monkeypatch) -> None:
    monkeypatch.setattr(config, "CHAT_API", "openai")
    monkeypatch.setattr(config, "CHAT_URL", "http://chat.test")
    monkeypatch.setattr(config, "CHAT_MODEL", "m")


def _sse(*objs: dict, done: bool = True) -> bytes:
    out = b"".join(f"data: {json.dumps(o)}\n\n".encode() for o in objs)
    return out + (b"data: [DONE]\n\n" if done else b"")


def _run() -> tuple[list[str], llm.StreamEnd]:
    ends: list[llm.StreamEnd] = []

    def gen():
        ends.append((yield from llm.chat_stream([{"role": "user", "content": "q"}])))
    pieces = list(gen())
    return pieces, ends[0]


def test_a_whole_openai_stream_ends_with_stop(monkeypatch):
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "Il "}, "finish_reason": None}]},
        {"choices": [{"delta": {"reasoning_content": "hidden"}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": "diritto"}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]}))
    pieces, end = _run()
    assert pieces == ["Il ", "diritto"], "reasoning is never shown"
    assert end == llm.StreamEnd(finish_reason="stop", done=True, error=None)
    assert end.whole and end.why() == "whole"


def test_a_capped_stream_says_so(monkeypatch):
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "Il diritto"}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}]}))
    _, end = _run()
    assert end.finish_reason == "length" and end.done and not end.whole
    assert "token limit" in end.why()


def test_a_stream_closed_without_its_marker_is_not_whole(monkeypatch):
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "Il diritto all'"}, "finish_reason": None}]},
        done=False))
    pieces, end = _run()
    assert pieces == ["Il diritto all'"]
    assert end == llm.StreamEnd(finish_reason=None, done=False, error=None)
    assert not end.whole and "closed before" in end.why()


def test_an_error_payload_in_the_stream_is_carried(monkeypatch):
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "Il "}, "finish_reason": None}]},
        {"error": {"message": "slot unavailable", "code": 503}}, done=False))
    pieces, end = _run()
    assert pieces == ["Il "]
    assert end.error == "slot unavailable" and not end.whole
    assert "slot unavailable" in end.why()


def test_the_ollama_dialect_reads_done_reason(monkeypatch):
    monkeypatch.setattr(config, "CHAT_API", "ollama")
    monkeypatch.setattr(config, "CHAT_URL", "http://chat.test")
    body = (json.dumps({"message": {"content": "Il "}, "done": False}) + "\n"
            + json.dumps({"message": {"content": "diritto"}, "done": True,
                          "done_reason": "length"}) + "\n")
    _stream_client(monkeypatch, body.encode())
    pieces, end = _run()
    assert pieces == ["Il ", "diritto"]
    assert end == llm.StreamEnd(finish_reason="length", done=True, error=None)
    assert not end.whole


def test_delta_still_answers_the_old_pair(monkeypatch):
    _openai(monkeypatch)
    assert llm._delta('data: {"choices": [{"delta": {"content": "x"}}]}') == ("x", False)
    assert llm._delta("data: [DONE]") == ("", True)
    assert llm._delta(": keepalive") == ("", False)


def test_the_answer_prompt_carries_the_no_think_switch():
    result = {"hits": [], "facts": [], "catalog": []}
    for kw in ({}, {"answer_lang": "it"}):
        system = retrieval.build_answer_messages("q", result, **kw)[0]["content"]
        assert system.endswith(retrieval.THINK_OFF), system[-60:]
    assert "ISO code 'it'" in retrieval.build_answer_messages("q", result, answer_lang="it")[0]["content"]


def test_the_citations_are_asked_last_and_by_example():
    """With the switch on the model stopped citing (0 markers in Italian,
    2026-10-13) and the page's [n] links went with it; a reminder written as
    "[n]" was copied literally ("[n4]"). The question is followed by the
    reminder with a concrete example of the shape the page links."""
    result = {"hits": [{"chunk_id": "normattiva:1:0:1", "book_id": 1, "text": "t", "title": "T",
                        "authors": "", "lang": "it"}], "facts": [], "catalog": []}
    user = retrieval.build_answer_messages("Diritto all'oblio", result, answer_lang="it")[1]["content"]
    assert "Question: Diritto all'oblio\n\n" in user
    assert user.endswith(retrieval.CITE_REMINDER)
    assert "like [2] or [2][5]" in retrieval.CITE_REMINDER and "[n]" not in retrieval.CITE_REMINDER
    system = retrieval.build_answer_messages("q", result)[0]["content"]
    assert system.endswith(retrieval.THINK_OFF)


# ---- a failure the server reports in mid-stream, then its ordinary end ------
#
# LocalAI (core/http/endpoints/openai/chat.go, read by the engine session,
# 2026-11-25): once chunks have gone out, a failure is `data: {"error":
# {"message", "type": "server_error", "code": "server_error"}}` and THEN
# `data: [DONE]`. A client that waits only for [DONE] sees a finished answer.

LOCALAI_ERROR = {"error": {"message": "no_room_on_device: m: the card has no room",
                           "type": "server_error", "code": "server_error"}}


def test_an_error_followed_by_the_end_marker_is_not_a_whole_answer(monkeypatch):
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "Il diritto "}, "finish_reason": None}]},
        LOCALAI_ERROR, done=True))
    pieces, end = _run()
    assert pieces == ["Il diritto "]
    assert end.error and "no_room_on_device" in end.error and not end.whole
    assert "the endpoint reported an error" in end.why()


def _translated(text: str = "x" * 500) -> tuple[list[str], BaseException | None]:
    pieces: list[str] = []
    try:
        for piece in llm.translate_stream(text, "it"):
            pieces.append(piece)
    except llm.StreamCut as e:
        return pieces, e
    return pieces, None


def test_a_translation_the_server_cut_raises_after_its_words(monkeypatch):
    """`translate_stream` read the stream's end and dropped it: a cut passage
    came back as a finished translation."""
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "La balena "}, "finish_reason": None}]},
        LOCALAI_ERROR, done=True))
    pieces, cut = _translated()
    assert pieces == ["La balena "], "the words written are still relayed as they come"
    assert isinstance(cut, llm.StreamCut) and "no_room_on_device" in str(cut)


def test_a_capped_translation_raises(monkeypatch):
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "La "}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}]}))
    assert "token limit" in str(_translated()[1])


def test_a_translation_whose_stream_closed_early_raises(monkeypatch):
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "La "}, "finish_reason": None}]}, done=False))
    assert "closed before" in str(_translated()[1])


def test_a_whole_translation_does_not_raise(monkeypatch):
    _openai(monkeypatch)
    _stream_client(monkeypatch, _sse(
        {"choices": [{"delta": {"content": "La balena."}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]}))
    assert _translated() == (["La balena."], None)


# ---- the answer's language (operator, 2026-11-25) ---------------------------
#
# "I made a search with a query in italian and the answer was in french":
# "Parlami della vita di Dante Alighieri" over gutenberg, the first source a
# French history of Italian literature, the small chat model, no answer
# language chosen on the page.

DANTE = {"hits": [{"chunk_id": "gutenberg:31432:0:1", "book_id": 31432, "lang": "fr", "authors": "Ginguené",
                   "title": "Histoire littéraire d'Italie (1/9)", "text": "Dante naquit à Florence en 1265."},
                  {"chunk_id": "gutenberg:71218:0:1", "book_id": 71218, "lang": "it", "authors": "Dante",
                   "title": "La vita nuova", "text": "In quella parte del libro de la mia memoria."}],
         "facts": [], "catalog": []}
Q = "Parlami della vita di Dante Alighieri"


def test_a_question_with_no_language_chosen_is_answered_in_its_own_language_named(monkeypatch):
    system, user = (m["content"] for m in retrieval.build_answer_messages(Q, {**DANTE, "query_lang": "it"}))
    assert "The question is written in Italian (ISO code 'it'): write your whole answer in that language, " \
           "whatever language the sources are in." in system
    # ...and again AFTER the sources and the question, where a small model still reads it
    tail = user[user.index("Question: " + Q):]
    assert "Write the answer in Italian (ISO code 'it'), not in the language of the sources." in tail
    assert user.index("Histoire littéraire") < user.index("Write the answer in Italian")
    assert user.endswith(retrieval.CITE_REMINDER), "the citation reminder stays last (2026-10-13)"
    assert system.endswith(retrieval.THINK_OFF)


def test_a_language_chosen_on_the_page_wins_over_the_questions_own():
    system, user = (m["content"] for m in retrieval.build_answer_messages(
        Q, {**DANTE, "query_lang": "it"}, answer_lang="en"))
    assert "Write your whole answer in English (ISO code 'en'), whatever language the question or the " \
           "sources are in." in system
    assert "Write the answer in English (ISO code 'en'), not in the language of the sources." in user
    assert "Italian" not in system and "Italian" not in user[user.index("Question: "):]


def test_where_nobody_knows_the_questions_language_the_prompt_still_says_whose_it_is():
    system, user = (m["content"] for m in retrieval.build_answer_messages(Q, {**DANTE, "query_lang": None}))
    assert "answer in the user's language" in system
    assert "Write your whole answer in the language the question is written in" in system
    # a name alone is answered in the reader's default (operator, 2026-12-16)
    assert "write that answer in English (ISO code 'en')" in system
    tail = user[user.index("Question: " + Q):]
    assert "Write the answer in the language of the question above, not in the language of the sources" in tail
    assert user.endswith(retrieval.CITE_REMINDER)


# THE CARD REFUSED THE ANSWER MEMORY BEFORE ITS FIRST TOKEN (architecture's
# review of #1090, 2026-11-30): LocalAI says `no_room_on_device` inside the
# stream after a 200, or as a 503 before it. Before any token, the response is
# closed, room is made (the question's models kept) and the stream opened once
# more; after a token, it stays a cut.

def _answers(monkeypatch, *responses) -> list[httpx.Request]:
    """A chat endpoint answering `responses` in turn: (status, body, headers)."""
    asked: list[httpx.Request] = []

    def handler(request):
        status, body, headers = responses[len(asked)]
        asked.append(request)
        return httpx.Response(status, content=body, headers={"content-type": "text/event-stream", **headers})
    real = httpx.Client
    monkeypatch.setattr(llm.httpx, "Client",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm, "warm", lambda level=None: None)
    return asked


def _room(monkeypatch, fits: bool = True) -> list[tuple]:
    from types import SimpleNamespace

    from app.engines import model_evict
    made: list[tuple] = []

    def room_for_refused(url, model, *, protect=()):
        made.append((url, model, list(protect)))
        return SimpleNamespace(fits=fits)
    monkeypatch.setattr(model_evict, "room_for_refused", room_for_refused)
    monkeypatch.setattr(model_evict, "question_models", lambda: [("chat.test", "m"), ("tr.test", "t")])
    return made


WHOLE = _sse({"choices": [{"delta": {"content": "Il diritto"}, "finish_reason": None}]},
             {"choices": [{"delta": {}, "finish_reason": "stop"}]})
REFUSED_503 = json.dumps({"error": {"message": "no_room_on_device: m: the card has no room",
                                    "type": "no_room_on_device"}}).encode()


def test_a_stream_refused_before_its_first_token_makes_room_and_is_asked_once_more(monkeypatch):
    _openai(monkeypatch)
    asked = _answers(monkeypatch, (200, _sse(LOCALAI_ERROR, done=True), {}), (200, WHOLE, {}))
    made = _room(monkeypatch)
    pieces, end = _run()
    assert len(asked) == 2 and pieces == ["Il diritto"], "nothing of the refused answer is shown"
    assert end.whole
    assert made == [("http://chat.test", "m", [("chat.test", "m"), ("tr.test", "t")])], \
        "room made once, the question's models kept"


def test_a_503_before_the_stream_makes_room_and_is_asked_once_more(monkeypatch):
    _openai(monkeypatch)
    asked = _answers(monkeypatch, (503, REFUSED_503, {"Retry-After": "2"}), (200, WHOLE, {}))
    made = _room(monkeypatch)
    pieces, end = _run()
    assert len(asked) == 2 and pieces == ["Il diritto"] and end.whole and len(made) == 1


def test_an_answer_refused_twice_is_asked_until_served(monkeypatch):
    """Operator, 2026-11-30: "The refusal of an answer summary must not
    happen" — refused before its first token, room is made and it is asked
    again, each time, until served (no longer "once more, never twice")."""
    _openai(monkeypatch)
    monkeypatch.setattr(llm, "ANSWER_ROOM_WAIT_S", 0.0)
    asked = _answers(monkeypatch, (200, _sse(LOCALAI_ERROR), {}), (200, _sse(LOCALAI_ERROR), {}),
                     (200, WHOLE, {}))
    made = _room(monkeypatch)
    pieces, end = _run()
    assert len(asked) == 3 and len(made) == 2 and pieces == ["Il diritto"] and end.whole


def test_where_no_room_can_be_made_it_waits_and_asks_again(monkeypatch):
    _openai(monkeypatch)
    monkeypatch.setattr(llm, "ANSWER_ROOM_WAIT_S", 0.0)
    asked = _answers(monkeypatch, (503, REFUSED_503, {"Retry-After": "2"}), (200, WHOLE, {}))
    _room(monkeypatch, fits=False)
    pieces, end = _run()
    assert len(asked) == 2 and pieces == ["Il diritto"], "nothing could give way: a wait, then served"


def test_only_a_spent_bound_says_the_refusal(monkeypatch):
    _openai(monkeypatch)
    monkeypatch.setattr(llm, "ANSWER_ROOM_WAIT_S", 0.0)
    monkeypatch.setattr(llm, "ANSWER_ROOM_TRIES", 2)
    asked = _answers(monkeypatch, (503, REFUSED_503, {"Retry-After": "2"}), (503, REFUSED_503, {"Retry-After": "2"}),
                     (200, WHOLE, {}))
    _room(monkeypatch, fits=False)
    try:
        _run()
    except llm.ChatRefused as e:
        assert e.retry_after_s == 2.0
    else:
        raise AssertionError("past its bound, the refusal is said")
    assert len(asked) == 2


def test_a_stream_refused_after_a_token_is_still_a_cut(monkeypatch):
    _openai(monkeypatch)
    asked = _answers(monkeypatch, (200, _sse(
        {"choices": [{"delta": {"content": "Il diritto "}, "finish_reason": None}]},
        LOCALAI_ERROR, done=True), {}), (200, WHOLE, {}))
    made = _room(monkeypatch)
    pieces, end = _run()
    assert len(asked) == 1 and made == [], "a word already shown is never asked again"
    assert pieces == ["Il diritto "] and end.error and not end.whole


def test_any_other_error_before_a_token_is_carried_as_before(monkeypatch):
    _openai(monkeypatch)
    asked = _answers(monkeypatch, (200, _sse({"error": {"message": "slot unavailable", "code": 503}},
                                             done=False), {}), (200, WHOLE, {}))
    made = _room(monkeypatch)
    _, end = _run()
    assert len(asked) == 1 and made == [] and end.error == "slot unavailable"


def test_a_whole_answer_is_asked_until_served(monkeypatch):
    """llm.chat: an answer (no shorter bound) is asked again until served."""
    import json as _json
    _openai(monkeypatch)
    monkeypatch.setattr(llm, "ANSWER_ROOM_WAIT_S", 0.0)
    ok = (200, _json.dumps({"choices": [{"message": {"content": "Il diritto"}}]}).encode(),
          {"content-type": "application/json"})
    refused = (503, REFUSED_503, {"Retry-After": "2"})
    asked = _answers(monkeypatch, refused, refused, refused, ok)
    _room(monkeypatch)
    assert llm.chat([{"role": "user", "content": "q"}]) == "Il diritto" and len(asked) == 4


def test_a_short_call_on_a_search_s_path_is_asked_once_more_at_most(monkeypatch):
    import json as _json
    _openai(monkeypatch)
    monkeypatch.setattr(llm, "ANSWER_ROOM_WAIT_S", 0.0)
    ok = (200, _json.dumps({"choices": [{"message": {"content": "Il diritto"}}]}).encode(),
          {"content-type": "application/json"})
    refused = (503, REFUSED_503, {"Retry-After": "2"})
    asked = _answers(monkeypatch, refused, refused, ok)
    _room(monkeypatch)
    try:
        llm.chat([{"role": "user", "content": "q"}], timeout=2.0)
    except llm.ChatRefused:
        pass
    else:
        raise AssertionError("a short call is asked once more, never on")
    assert len(asked) == 2
