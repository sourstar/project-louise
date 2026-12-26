"""The storyteller's style (`style: "tale"`, app/ask/retrieval.py TALE_RULE;
07 §7.4): how a thing is told changes, never what may be told."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.ask import retrieval
from app.surfaces import api

RESULT = {"hits": [{"chunk_id": "gutenberg:1:0:1", "book_id": 1, "title": "Munich", "authors": "A", "lang": "en",
                    "text": "The Frauenkirche was built from 1468."}], "catalog": [], "facts": []}


def _said(**kw) -> tuple[str, str]:
    system, user = retrieval.build_answer_messages("What is the Frauenkirche?", RESULT, "de", **kw)
    return system["content"], user["content"]


def test_an_answer_is_as_before_and_a_tale_is_asked_for():
    system, user = _said()
    assert system.startswith(retrieval.ANSWER_SYSTEM + retrieval.WORK_RULE + " Write your whole answer in")
    assert retrieval.ANSWER_SYSTEM.startswith("You are a research assistant over") and "180 words" not in system + user
    assert _said(style="answer") == (system, user)


def test_a_tale_keeps_every_rule_of_the_sources_and_forbids_inventing():
    system, user = _said(style="tale")
    assert system.startswith("You are a guide travelling with the listener") and "research assistant" not in system
    rule = retrieval.ANSWER_SYSTEM[retrieval.ANSWER_SYSTEM.index("ONLY the numbered sources"):]
    assert rule in system and retrieval.WORK_RULE in system and "Invent nothing" in system
    assert "Write your whole answer in" in system and system.endswith(retrieval.THINK_OFF)
    # said last: the language, the telling, and the citations at the very end
    assert user.index("Write the answer in") < user.index(retrieval.TALE_REMINDER) < user.index(retrieval.CITE_REMINDER)
    # what may not be told comes before the telling: told last, a model given nothing told a history
    assert retrieval.TALE_REMINDER.startswith("If no source names the subject")
    assert retrieval.TALE_RULE.startswith(" Look first for the subject's own name")
    assert user.endswith(retrieval.CITE_REMINDER) and "built from 1468" in user


def test_the_request_carries_the_style_and_what_was_told():
    told = [{"role": "user", "content": "What is the Frauenkirche?"}, {"role": "assistant", "content": "It is a church [1]."}]
    body = api.ChatBody(messages=[*told, {"role": "user", "content": "And who built it?"}], style="tale", speed=True)
    messages = api._build_answer(body, "And who built it?", RESULT, 24_000, 6).messages
    assert "good storyteller" in messages[0]["content"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert "good storyteller" not in api._build_answer(api.ChatBody(messages=told[:1], speed=True), "q", RESULT, 24_000, 6).messages[0]["content"]
    with pytest.raises(ValidationError):
        api.ChatBody(messages=told, style="poem")
