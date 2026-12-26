"""THE FOLLOW-UP, STANDING ALONE (docs/notes/hands-free-voice.md §6 Decision
4A, §10.1; operator, 2026-12-09: "A"). "And his brother?" is searched as
"Who was Napoleon's brother?": rewritten by the chat model where the
conversation holds an earlier question, the reader's words otherwise, and
the result says which."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.surfaces import api
from app.ask import condense, query_service
from app.engines import llm
from app.rage.dispatch import Level

CONVO = [{"role": "user", "content": "Chi era Napoleone?"},
         {"role": "assistant", "content": "Napoleone Bonaparte fu imperatore dei Francesi [1]."}]


@pytest.fixture
def chat(monkeypatch):
    """The chat model: answers what `reply` holds (raises it if an exception);
    every call's messages and arguments kept in `calls`."""
    state = {"reply": '{"question": "Chi era il fratello di Napoleone Bonaparte?"}', "calls": []}

    def fake(messages, **kw):
        state["calls"].append((messages, kw))
        if isinstance(state["reply"], BaseException):
            raise state["reply"]
        return state["reply"]
    monkeypatch.setattr(llm, "chat", fake)
    return state


# ---- the step itself ---------------------------------------------------------

def test_a_follow_up_is_rewritten_from_the_conversation(chat):
    s = condense.standalone(CONVO, "E suo fratello?")
    assert (s.asked, s.text, s.by) == ("E suo fratello?", "Chi era il fratello di Napoleone Bonaparte?",
                                       "the conversation")
    assert s.changed
    messages, kw = chat["calls"][0]
    # the lowest of a question's steps, bounded, deterministic
    assert kw["level"] == Level.TRANSLATE and kw["timeout"] == condense.TIMEOUT_S
    assert kw["temperature"] == 0.0
    last = messages[-1]["content"]
    assert "User: Chi era Napoleone?" in last and "Last question: E suo fratello?" in last
    assert "[1]" not in last, "the answer's citations are noise to the rewrite"


def test_no_earlier_question_no_call(chat):
    assert condense.standalone([], "Who was Napoleon?").by == "no conversation"
    assert condense.standalone(None, "Who was Napoleon?").by == "no conversation"
    # an assistant turn alone is not a conversation the question can point into
    assert condense.standalone([{"role": "assistant", "content": "Hello"}], "Who?").by == "no conversation"
    assert chat["calls"] == []


def test_a_question_standing_alone_comes_back_unchanged(chat):
    chat["reply"] = '{"question": "When was the Treaty of Lisbon signed?"}'
    s = condense.standalone(CONVO, "When was the Treaty of Lisbon signed?")
    assert s.by == "the conversation" and not s.changed


@pytest.mark.parametrize("reply, why", [
    (httpx.ReadTimeout("slow"), "as asked: the rewrite did not come in time"),
    (RuntimeError("boom"), "as asked: the chat model did not answer (RuntimeError)"),
    ("no json here", "as asked: the rewrite could not be read: it is not the JSON asked for"),
    ('{"question": ""}', "as asked: the rewrite could not be read: it does not read as one question"),
    ('{"question": "line one\\nline two"}', "as asked: the rewrite could not be read: it does not read as one question"),
    ('{"question": "%s"}' % ("x" * 400), "as asked: the rewrite could not be read: it does not read as one question"),
    ('{"answer": "Giuseppe"}', "as asked: the rewrite could not be read: it does not read as one question"),
])
def test_a_failed_rewrite_searches_the_words_asked_and_says_why(chat, reply, why):
    chat["reply"] = reply
    s = condense.standalone(CONVO, "E suo fratello?")
    assert (s.text, s.by) == ("E suo fratello?", why)


HERE = [{"role": "user", "content": "I am near Hallstatt, Gmunden, Upper Austria, Austria. Around me, the nearest and best "
         "known first: Hallstatt (540 m, to the right); Obertraun (1.7 km, ahead)."},
        {"role": "assistant", "content": "Understood."}]


@pytest.mark.parametrize("reply, by", [
    ("no json here", "as asked, with the place: the rewrite could not be read: it is not the JSON asked for"),
    (httpx.ReadTimeout("slow"), "as asked, with the place: the rewrite did not come in time"), (None, "the place")])
@pytest.mark.parametrize("q", ["What happened here?", "Was ist hier passiert?", "Cosa è successo qui?",
                               "Que s'est-il passé ici ?", "ここで何がありましたか", "这里发生了什么"])
def test_here_is_never_searched_without_its_place(chat, reply, by, q):
    chat["reply"] = json.dumps({"question": q}) if reply is None else reply
    s = condense.standalone(CONVO + HERE, q)
    assert (s.text, s.by) == (f"{q} (Hallstatt, Gmunden)", by) and s.changed


def test_a_place_is_put_only_beside_a_question_of_here(chat):
    chat["reply"] = "no json"
    for turns, q in ((HERE, "When was the Treaty of Lisbon signed?"), (CONVO, "What happened here?"),
                     (HERE + CONVO, "What happened here?"), (HERE, "What happened here in Hallstatt?")):
        assert condense.standalone(turns, q).text == q
    chat["reply"] = '{"question": "What happened in Hallstatt?"}'
    assert condense.standalone(HERE, "What happened here?").text == "What happened in Hallstatt?"
    assert "put that place's name in it" in chat["calls"][-1][0][0]["content"]


def test_a_thought_before_the_json_is_read_past(chat):
    chat["reply"] = '<think>the brother {maybe}</think>{"question": "Who was Napoleon\'s brother?"}'
    assert condense.standalone(CONVO, "and his brother?").text == "Who was Napoleon's brother?"


def test_only_the_last_turns_are_read_each_cut(chat):
    turns = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn{i} " + "y" * 5000}
             for i in range(10)]
    condense.standalone(turns, "and then?")
    last = chat["calls"][0][0][-1]["content"]
    assert "turn3 " not in last and "turn4 " in last and "turn9 " in last
    assert last.count("y") <= condense.TURNS * condense.TURN_CHARS


def test_turns_of_a_chat_body_are_those_before_its_last_question():
    messages = [{"role": "system", "content": "be brief"}, *CONVO,
                {"role": "user", "content": [{"type": "text", "text": "E suo fratello?"}]}]
    assert condense.turns_of(messages) == CONVO
    assert condense.turns_of([{"role": "user", "content": "alone"}]) == []


def test_mark_and_searched():
    s = condense.Standalone("E suo fratello?", "Chi era il fratello di Napoleone?", "the conversation", 812.0)
    r = condense.mark({"hits": []}, s)
    assert r["searched_as"] == "Chi era il fratello di Napoleone?"
    assert r["condense"] == {"by": "the conversation", "ms": 812.0}
    assert condense.searched(r, "E suo fratello?") == "Chi era il fratello di Napoleone?"
    plain = condense.mark({"hits": []}, condense.Standalone("q", "q", "no conversation"))
    assert plain == {"hits": []} and condense.searched(plain, "q") == "q"


# ---- the routes --------------------------------------------------------------

@pytest.fixture
def client(isolated_config, monkeypatch, chat):
    from tests.test_web_pages import _patch_hash
    _patch_hash(monkeypatch)
    searched = []

    def fake_search(collections, query, *a, **kw):
        searched.append(query)
        return {"hits": [], "catalog": [], "timings": {"total": 1.0}}
    monkeypatch.setattr(query_service, "run_search", fake_search)
    monkeypatch.setattr(api, "_run_search", fake_search)
    prompts = []

    def words(messages, **kw):
        prompts.append(messages)
        yield "an answer"

        class End:
            whole = True
        return End()
    monkeypatch.setattr(llm, "chat_stream", words)
    with TestClient(api.app) as c:
        yield c, searched, prompts


def test_the_ask_search_searches_a_follow_up_standing_alone_and_shows_it(client):
    c, searched, _ = client
    r = c.post("/ask/query", json={"query": "E suo fratello?", "history": CONVO})
    assert r.status_code == 200
    assert searched == ["Chi era il fratello di Napoleone Bonaparte?"]
    assert 'id="searched-as"' in r.text and "Chi era il fratello di Napoleone Bonaparte?" in r.text


def test_the_ask_search_without_a_conversation_is_as_before(client, chat):
    c, searched, _ = client
    r = c.post("/ask/query", json={"query": "windmills"})
    assert searched == ["windmills"] and chat["calls"] == []
    assert 'id="searched-as"' not in r.text


def test_a_failed_rewrite_is_said_on_the_page(client, chat):
    c, searched, _ = client
    chat["reply"] = httpx.ReadTimeout("slow")
    r = c.post("/ask/query", json={"query": "E suo fratello?", "history": CONVO})
    assert searched == ["E suo fratello?"]
    assert "searched as asked: the rewrite did not come in time" in r.text


def test_the_answer_is_written_from_the_follow_ups_search_and_asks_its_standalone_form(client):
    """The kept search is keyed on the reader's words, which the answer's last
    message names; its sources turn asks what was searched, the turns before."""
    c, searched, prompts = client
    sid = c.post("/ask/query", json={"query": "E suo fratello?", "history": CONVO}).headers["x-louise-search"]
    r = c.post("/v1/chat/completions", json={"messages": [*CONVO, {"role": "user", "content": "E suo fratello?"}],
                                             "stream": True, "search_id": sid})
    assert "an answer" in r.text
    assert len(searched) == 1, "one question, one search"
    sent = prompts[0]
    assert [m["content"] for m in sent[1:3]] == ["Chi era Napoleone?", "Napoleone Bonaparte fu imperatore dei Francesi."], \
        "the conversation, before the sources, the earlier answer without its [n]"
    assert "Chi era il fratello di Napoleone Bonaparte?" in sent[-1]["content"]


def test_v1_with_a_conversation_searches_standing_alone(client):
    """Open WebUI's pipe, LocalAGI and the MCP send their conversation: their
    search was made on the last message alone."""
    c, searched, _ = client
    c.post("/v1/chat/completions", json={"messages": [*CONVO, {"role": "user", "content": "E suo fratello?"}],
                                         "stream": True})
    assert searched == ["Chi era il fratello di Napoleone Bonaparte?"]


def test_v1_with_one_message_makes_no_call(client, chat):
    c, searched, _ = client
    c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "windmills"}], "stream": True})
    assert searched == ["windmills"] and chat["calls"] == []


def test_the_sources_turn_keeps_the_standalone_question_when_the_turns_are_dropped(isolated_config):
    """`_fit_answer` drops prior turns when the prompt is too long: with the
    reader's own "and his brother?" in the sources turn, the answer would
    then be about nothing."""
    body = api.ChatBody(messages=[*CONVO, {"role": "user", "content": "E suo fratello?"}], speed=True)
    result = {"hits": [], "catalog": [], "searched_as": "Chi era il fratello di Napoleone Bonaparte?"}
    p = api._build_answer(body, "E suo fratello?", result, 1800, 0)
    assert p.history == 0
    assert "Chi era il fratello di Napoleone Bonaparte?" in p.messages[-1]["content"]


def test_the_page_sends_its_conversation_and_new_conversation_ends_it():
    """The Ask page (ask.html): both of a question's jobs carry the last turns;
    only a whole answer joins them; Ask (a new question) empties them, Follow up
    keeps them."""
    from pathlib import Path
    page = (Path(__file__).resolve().parents[1] / "app" / "templates" / "ask.html").read_text()
    assert "history:pick?[]:convoTail()" in page, "a picked suggestion stands alone (§10.2)"
    assert "messages:[...convoTail(),{role:'user',content:q}]" in page
    assert "end.state==='done'&&mine===goSeq){\n    convoAdd(q,answerSrc);" in page
    assert "function newConversation(){convo=[]" in page
    # Ask starts a new conversation, Follow up keeps it (operator, 2026-12-12)
    assert 'id="follow-btn"' in page and 'id="new-convo"' not in page
    assert "function askNew(){newConversation(); return go()}" in page, "Ask stands alone"
    assert "function askOrAbort(){return asking?abortAsk():askNew()}" in page
    assert "event.preventDefault();askNew()}" in page, "Ctrl/Cmd+Enter is Ask, never Abort"
    assert "function followUp(){if(!asking)return go()}" in page
    assert f"CONVO_TURNS={condense.TURNS}" in page, "the page sends as many turns as the rewrite reads"


def test_an_earlier_answers_citations_are_not_sent_to_the_answer(isolated_config):
    """Its [n] numbered ITS sources: copied into this answer, a "[1]" would link
    to this search's hit 1 — a link that looks right and opens the wrong
    document."""
    body = api.ChatBody(messages=[*CONVO, {"role": "user", "content": "E suo fratello? [1]"}], speed=True)
    p = api._build_answer(body, "E suo fratello? [1]", {"hits": [], "catalog": []}, 1800, 6)
    turns = p.messages[1:-1]
    assert turns == [CONVO[0], {"role": "assistant", "content": "Napoleone Bonaparte fu imperatore dei Francesi."}]
    assert CONVO[1]["content"].endswith("[1]."), "the body itself is not changed"


def test_the_measurement_of_the_rewrite_reads_right_and_wrong(chat, capsys):
    from tools.measure import condense_eval
    chat["reply"] = '{"question": "What happened in Hallstatt?"}'
    assert condense_eval.main() == 1
    out = capsys.readouterr().out
    assert out.startswith("ok ") and "WRONG" in out and f"of {len(condense_eval.CASES)} right" in out
