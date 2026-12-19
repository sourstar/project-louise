"""A question written in no language — a painter's name alone — is summarised
in the reader's default language, never in the language of the name's
country (operator, 2026-12-16: "Add to the settings a default language for
the AI summary to be used when the language of the query cannot be
determined (i.e. a query with only the name of a painter cannot decide the
language of the summary using the painter's nationality)").

The reader's choice (the Ask page's Settings, sent as `default_lang`) comes
first, the node's `[ask] answer_lang` (07 §7.8, "en") second; a question
whose language is known, and the page's "show results in", are unchanged."""
from pathlib import Path

import pytest

from app.ask import language_plan, retrieval
from app.engines import llm
from app.store import platform_config
from app.ask import chat

ROOT = Path(__file__).resolve().parents[1]


def _system(messages) -> str:
    return messages[0]["content"]


def test_a_question_in_no_language_is_answered_in_the_reader_s_default():
    m = retrieval.build_answer_messages("Caravaggio", {"hits": [], "catalog": [], "query_lang": None}, default_lang="de")
    assert "German" in _system(m) and "never in the language of the name's country" in _system(m)
    assert "German" in m[1]["content"], "said again after the sources, where the model reads last"


def test_without_the_reader_s_choice_the_node_s_default_answers(monkeypatch):
    monkeypatch.setattr(platform_config, "load",
                        lambda *a, **k: platform_config.PlatformConfig(ask=platform_config.AskConfig(answer_lang="fr")))
    m = retrieval.build_answer_messages("Caravaggio", {"hits": [], "catalog": [], "query_lang": None})
    assert "French" in _system(m)
    assert language_plan.answer_default("") == "fr"
    assert language_plan.answer_default("not a code") == "fr"
    assert language_plan.answer_default("IT") == "it", "the reader's own choice comes first"


def test_a_broken_platform_file_leaves_english(monkeypatch):
    def broken(*a, **k):
        raise ValueError("broken")
    monkeypatch.setattr(platform_config, "load", broken)
    assert language_plan.answer_default() == "en"


@pytest.mark.parametrize("query_lang, asked, want, not_want", [
    ("it", None, "Italian", "German"),     # the question's language, known: unchanged
    (None, "es", "Spanish", "German"),     # the page's "show results in": unchanged
])
def test_a_known_language_is_not_replaced_by_the_default(query_lang, asked, want, not_want):
    m = retrieval.build_answer_messages("Caravaggio", {"hits": [], "catalog": [], "query_lang": query_lang},
                                        answer_lang=asked, default_lang="de")
    assert want in _system(m) and not_want not in _system(m)


def test_the_chat_path_names_the_default_too():
    assert "Danish" in chat.language_rule(None, "da")
    assert "Danish" not in chat.language_rule("it", "da")


def test_the_language_reading_is_told_a_name_has_no_language():
    assert "is written in no language" in llm._RESTRICT_SYSTEM
    shots = dict(llm._RESTRICT_SHOTS)
    assert shots["Caravaggio"]["lang"] == "", "a name alone: no language"
    assert shots["i dipinti di Caravaggio"]["lang"] == "it", "a name inside a sentence: the sentence's"


def test_an_empty_lang_from_the_reading_is_no_language(monkeypatch):
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"phrase": "", "only": [], "lang": ""}')
    llm._readings.clear()
    got = llm.language_restriction("Jan van Eyck")
    assert got.lang is None
    llm._readings.clear()


def test_the_platform_key_is_checked_at_load(tmp_path):
    bad = tmp_path / "platform.toml"
    bad.write_text('[ask]\nanswer_lang = "Italian"\n')
    with pytest.raises(Exception, match="answer_lang"):
        platform_config._load_one(bad)
    good = tmp_path / "good.toml"
    good.write_text('[ask]\nanswer_lang = "it"\n')
    assert platform_config._load_one(good).ask.answer_lang == "it"


def test_the_ask_page_offers_the_choice_and_sends_it():
    page = (ROOT / "app/templates/ask.html").read_text("utf-8")
    assert 'id="summary-lang"' in page and "summary language" in page
    assert "default_lang:summaryLang()" in page, "sent with every answer"
    assert "navigator.languages" in page, "first the browser's own language: nothing to choose"


def test_the_answer_body_carries_it():
    from app.surfaces.api import ChatBody
    from app.ask.api import ChatBody as AskChatBody
    assert ChatBody(messages=[], default_lang="de").default_lang == "de"
    assert AskChatBody(question="q", default_lang="de").default_lang == "de"
