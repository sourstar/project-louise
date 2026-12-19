"""The chat model's query translation (llm.translate_query, the fallback
when the translation model fails or lacks a language): its token cap grows
with the query as well as the list, and a cut answer keeps the languages it
finished and says which it lost (München, 2026-12-08: WQ1157010-en, 25
words in 14 languages, cut at 600 tokens mid-"sv", every translation lost
in silence)."""
from __future__ import annotations

import json

import pytest

from app.engines import llm

LANGS = ["de", "fr", "es", "it", "pt", "nl", "pl", "ru", "el", "hu", "fi", "da", "sv", "zh"]
LONG = ("the political consequences of the abolition of serfdom for the landowning nobility "
        "and the peasant communes in the Russian empire after eighteen sixty one")


def _answer(langs):
    return json.dumps({l: f"{l} translation of a long query, about twenty-five words in all" for l in langs},
                      ensure_ascii=False)


@pytest.fixture
def model(monkeypatch):
    asked = []

    def reply(text, finish):
        def fake(messages, temperature=None, max_tokens=None, **kw):
            asked.append(max_tokens)
            return llm.Reply(text, finish)
        monkeypatch.setattr(llm, "chat_reply", fake)
    reply.asked = asked
    return reply


def test_the_cap_grows_with_the_query_and_never_falls_below_the_old_one():
    assert llm.translate_budget("whale", 14) == 600
    assert llm.translate_budget("whale", 59) == 40 * 59, "the list's own growth is kept"
    long = llm.translate_budget(LONG, 14)
    assert long > 600 and long >= 14 * 2 * len(LONG) // 3, long


def test_a_whole_answer_gives_every_language_and_says_nothing(model, capsys):
    model(_answer(LANGS), "stop")
    got = llm.translate_query(LONG, LANGS)
    assert sorted(got) == sorted(LANGS)
    assert model.asked == [llm.translate_budget(LONG, len(LANGS))]
    assert capsys.readouterr().out == ""


def test_a_cut_answer_keeps_what_it_finished_and_names_what_it_lost(model, capsys):
    whole = _answer(LANGS)
    model(whole[:whole.index('"sv"') + 12], "length")          # cut inside "sv"'s value, "zh" never begun
    got = llm.translate_query(LONG, LANGS)
    assert sorted(got) == sorted(LANGS[:-2]), "12 of 14 kept, not none"
    out = capsys.readouterr().out
    assert "12 of 14 languages; missing sv, zh" in out and "cut at the" in out
    assert LONG not in out, "the query's text is not logged"


def test_an_answer_that_is_not_json_or_no_answer_at_all_is_said(model, monkeypatch, capsys):
    model("I cannot help with that.", "stop")
    assert llm.translate_query(LONG, ["de", "fr"]) == {}
    assert "0 of 2 languages; missing de, fr: its answer did not hold them (ended: stop)" in capsys.readouterr().out

    def down(*a, **kw):
        raise llm.httpx.ConnectError("refused")
    monkeypatch.setattr(llm, "chat_reply", down)
    assert llm.translate_query(LONG, ["de"]) == {}
    assert "missing de: the chat model did not answer: ConnectError: refused" in capsys.readouterr().out


def test_a_fenced_answer_and_a_language_not_asked_for(model):
    model('```json\n{"de": "Wal", "xx": "?"}\n```', "stop")
    assert llm.translate_query("whale", ["de"]) == {"de": "Wal"}
