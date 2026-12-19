"""A QUESTION'S CHAIN (operator, 2026-12-10, item 3 of
docs/notes/paging-bounded.md: "every module can be pre-loaded while the
previous is processing and unloaded afterwards. At the end the first model
of the chain is loaded again"; "Both: parked where possible, else paged";
app/ask/question_chain.py): what stays, in what order the rest gives way, and
the reload at the end."""
from __future__ import annotations

import time

import pytest

from app.engines import model_load, model_use
from app.ask import question_card, question_chain

S = "http://localai:8080"
V, STT, CHAT, MADLAD, Q1, Q2, RR, TTS = ((S, m) for m in ("vad", "stt", "chat", "madlad", "q1", "q2", "rerank",
                                                          "tts"))


@pytest.fixture(autouse=True)
def _fresh():
    question_chain.reset()
    yield
    question_chain.reset()


def _spoken(owner: str = "user:augusto", warms: dict | None = None) -> None:
    w = warms if warms is not None else {}
    question_chain.step(owner, "heard", [(V, w.get(V)), (STT, w.get(STT))])
    question_chain.step(owner, "search", [(CHAT, None), (MADLAD, None), (Q1, None), (Q2, None), (RR, None)],
                        {"answer": [(CHAT, None)], "voice": [(TTS, None)]})


def test_the_running_stage_and_the_next_stay_and_the_rest_gives_way_furthest_first():
    question_chain.step("user:augusto", "heard", [(V, None), (STT, None)])
    assert question_chain.protected() == {V, STT}, "the search is not known yet"
    _spoken()
    assert question_chain.protected() == {CHAT, MADLAD, Q1, Q2, RR}, "the search, and the answer's chat"
    assert question_chain.next_use(STT) is None, "the heard stage is done: it gives way first"
    assert question_chain.next_use(Q1) == 0 and question_chain.next_use(TTS) == 2
    question_chain.step("user:augusto", "answer", [(CHAT, None)], {"voice": [(TTS, None)]})
    assert question_chain.protected() == {CHAT, TTS}, "the query encoders are done: never kept for it"
    assert question_chain.next_use(Q1) is None and question_chain.next_use(TTS) == 1
    question_chain.step("user:augusto", "voice", [(TTS, None)])
    assert question_chain.protected() == {TTS, V, STT}, "after the last stage the next is the chain's first"
    assert question_chain.next_use(STT) == 1 and question_chain.next_use(CHAT) is None


def test_a_model_used_again_later_stays_between_its_uses():
    c = question_chain.Chain("o", stages={"heard": [CHAT], "search": [Q1], "answer": [RR], "voice": [CHAT]}, at=1)
    assert c.protected() == {Q1, RR, CHAT}, "used before the stage running and again two stages on"
    c.stages["voice"] = [TTS]
    assert c.protected() == {Q1, RR} and c.next_use(CHAT) is None, "not used again: it gives way"


def test_an_earlier_stage_starts_the_next_question_and_the_voice_after_the_end_is_the_same_one():
    _spoken()
    question_chain.step("user:augusto", "answer", [(CHAT, None)], {"voice": [(TTS, None)]})
    first = question_chain._chains["user:augusto"]
    question_chain.end("user:augusto", loaded=lambda k: True)
    question_chain.step("user:augusto", "voice", [(TTS, None)])
    assert question_chain._chains["user:augusto"] is first, "the answer read aloud: the same question"
    question_chain.step("user:augusto", "voice", [(TTS, None)])
    assert question_chain._chains["user:augusto"] is not first, "the same stage once ended: a new one"
    question_chain.step("user:augusto", "search", [(Q1, None)])
    assert question_chain._chains["user:augusto"].stages["heard"] == [], "an earlier stage: a new question"


def test_two_people_s_chains_keep_both_running_stages_and_the_nearest_use_orders():
    _spoken("user:augusto")
    question_chain.step("admin:admin", "answer", [(CHAT, None)], {"voice": [(TTS, None)]})
    assert question_chain.protected() == {CHAT, MADLAD, Q1, Q2, RR, TTS}
    assert question_chain.next_use(TTS) == 1, "the nearest of the two"
    assert question_chain.models() >= {V, STT, Q1, TTS}


def test_a_chain_with_no_step_for_its_idle_time_is_dropped():
    question_chain.step("o", "search", [(Q1, None)],
                        clock=lambda: time.monotonic() - question_chain.CHAIN_IDLE_S - 1)
    assert not question_chain.live() and question_chain.protected() == set()
    assert question_chain.next_use(Q1) is None


def test_at_the_end_the_first_model_is_loaded_again_as_louise_s_own_load():
    loads: list[tuple[str, bool]] = []
    warms = {V: lambda: loads.append(("vad", model_use.counts())),
             STT: lambda: loads.append(("stt", model_use.counts()))}
    _spoken(warms=warms)
    question_chain.step("user:augusto", "answer", [(CHAT, None)], {"voice": [(TTS, None)]})
    question_chain.end("user:augusto", background=False, loaded=lambda k: k != V)
    assert loads == [("vad", False)], "only what is off the card, as no use: no question's priority"
    assert question_chain.end("user:augusto", background=False) is None and len(loads) == 1, "once"
    assert {V, STT} <= question_chain.protected(), "kept from the voice's loads"


def test_a_typed_question_s_first_model_is_chat_and_a_parked_one_is_off_the_card(monkeypatch):
    loads: list[str] = []
    question_chain.step("o", "search", [(CHAT, lambda: loads.append("chat")), (Q1, lambda: loads.append("q1"))])
    monkeypatch.setattr(model_load, "loaded_models", lambda server, max_age_s=None: frozenset({"chat", "q1"}))
    monkeypatch.setattr(model_load, "parked", lambda server: {"chat": (1, 2)})
    question_chain.end("o", background=False)
    assert loads == ["chat"], "the first model only; parked, it is brought back"


def test_the_search_steps_the_chain_with_its_plan(monkeypatch, isolated_config):
    from tests.test_question_card import Card, _answer_setup
    card = Card(loaded=set()).install(monkeypatch)
    _answer_setup(monkeypatch, card)
    question_card.chain_search("user:augusto", ["gutenberg"])
    c = question_chain._chains["user:augusto"]
    names = {s: [k[1] for k in ks] for s, ks in c.stages.items()}
    assert names == {"heard": [], "search": ["chat", "madlad", "vega-4b", "bge-m3", "gate-q", "rerank"],
                     "answer": ["chat"], "voice": ["omnivoice"]}
    question_card.chain_answer("user:augusto")
    assert c.at == 2 and question_chain.protected() == {(S, "chat"), (S, "omnivoice")}


def test_a_long_answer_keeps_its_chain_and_an_ended_one_idles_out(monkeypatch):
    """Architecture's review of 71e8478e: counted from the last step, an answer written for longer than
    CHAIN_IDLE_S lost its chain, and its end reloaded nothing."""
    from app.rage import dispatch
    def old() -> float:
        return time.monotonic() - question_chain.CHAIN_IDLE_S - 1
    question_chain.step("o", "answer", [(CHAT, None)], {"voice": [(TTS, None)]}, clock=old)
    monkeypatch.setattr(dispatch, "quiet_s", lambda: 0.0)              # the answer is being written
    assert question_chain.live() and question_chain.protected() == {CHAT, TTS}
    question_chain._chains["o"].ended = True
    assert not question_chain.live(), "once ended, its idle time alone decides"
    question_chain.step("o", "answer", [(CHAT, None)], clock=old)
    monkeypatch.setattr(dispatch, "quiet_s", lambda: question_chain.CHAIN_IDLE_S + 1)
    assert not question_chain.live(), "no question step here either: the reader left it"
