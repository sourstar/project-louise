"""PROPOSED FOLLOW-UP QUESTIONS AND THEIR SEARCHES MADE AHEAD (docs/notes/
hands-free-voice.md §6b Decision 6, §10.2; operator, 2026-12-09: "A", Q1 A,
Q2 A). The suggestions: one chat call, checked, never the question asked. The
pre-runs: at Level.AHEAD with no claim, its threads included; one at a time;
only while no person's work holds the card; cancelled by the reader's next
question; dropped if not started in time. The pick: reused, waited for
(promoted), or searched fresh; a typed question never reuses. Counted in the
query log under their own endpoints."""
from __future__ import annotations

import contextvars
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ask import cancel, followups, query_service, question_card, relay, users
from app.store import config, db
from app.engines import llm
from app.surfaces import web
from app.rage import dispatch
from app.rage.dispatch import Level
from tests.test_louise_level import (
    posts,  # noqa: F401 — the fixture: every model request, recorded
)

OWNER = "guest:None"          # the TestClient's reader


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    relay.reset()
    followups.reset()
    monkeypatch.setattr(followups, "POLL_S", 0.01)
    monkeypatch.setattr(web, "PICK_POLL_S", 0.01)
    yield
    relay.reset()
    followups.reset()


def _wait(pred, timeout=5.0):
    t0 = time.monotonic()
    while not pred():
        assert time.monotonic() - t0 < timeout, "timed out"
        time.sleep(0.01)


# ---- the level and the claim ------------------------------------------------

def test_the_levels_order_puts_ahead_between_the_corpus_and_a_persons_steps():
    assert Level.CORPUS < Level.AHEAD < Level.TRANSLATE < Level.QUERY < Level.RERANK < Level.CHAT
    assert dispatch.header_for(Level.TRANSLATE) == {"Louise-Level": "translate"}
    with dispatch.ahead():
        assert dispatch.header_for(Level.TRANSLATE) == {"Louise-Level": "ahead"}
        assert dispatch.header_for(Level.CORPUS) == {"Louise-Level": "corpus"}, "the corpus stays below it"


def test_inside_ahead_every_model_client_declares_ahead(posts, isolated_config, monkeypatch):  # noqa: F811
    """The embedding, the reranker, the translator — each through its own
    client — say `ahead`; promoted, the steps after say their own level."""
    from app.engines import collections as collections_mod
    from app.engines import embeddings, translate
    from app.ask import retrieval
    recipe = collections_mod.recipe_for(collections_mod.default_collection())
    rerank = collections_mod.RerankRecipe(url="http://nas:30437/upstream/bge-reranker/v1/rerank", api="jina")
    monkeypatch.setattr(config, "TRANSLATE_URL", "http://nas:30437/upstream/madlad")
    with dispatch.ahead() as handle:
        embeddings._embed_texts(["a question"], recipe=recipe)
        retrieval._rerank_list("whales", [{"text": "a whale"}], rerank, 5.0)
        translate.translate([("hello", "it")])
        handle.promote()
        embeddings._embed_texts(["picked"], recipe=recipe)
    assert [(u.rsplit("/", 1)[-1], kw["headers"][dispatch.LEVEL_HEADER]) for u, kw in posts] == [
        ("embed", "ahead"), ("rerank", "ahead"), ("tokenize", "ahead"), ("completions", "ahead"),
        ("embed", "query")], "the translator's shape probe too (09 §9.12: every request)"


def test_inside_ahead_no_claim_is_taken_nor_a_search_counted_in_any_thread(monkeypatch):
    """`question`, `interactive` and `searching` inside a search made ahead —
    in its own thread, a pool thread carrying the cancel token (cancel.carry,
    as retrieval's legs) and one running a copied context (question_kind) —
    write no claim and count no search; promoted, they do."""
    written = []
    monkeypatch.setattr(dispatch, "_write_claim", lambda until: written.append(until))
    seen = []

    def step():
        with dispatch.question(), dispatch.interactive(Level.QUERY), dispatch.searching():
            seen.append((dispatch.current()[0], dispatch._board.live, dispatch._searches["live"]))

    def all_threads():
        step()
        t = threading.Thread(target=cancel.carry(step))
        t.start()
        t.join()
        with ThreadPoolExecutor(1) as pool:
            pool.submit(contextvars.copy_context().run, step).result()

    with dispatch.ahead() as handle:
        all_threads()
        assert written == [] and seen == [(Level.AHEAD, 0, 0)] * 3, seen
        handle.promote()
        seen.clear()
        all_threads()
    assert [s[0] for s in seen] == [Level.QUERY] * 3 and all(s[1] >= 1 and s[2] >= 1 for s in seen), seen
    assert written, "promoted: the person's claim"


def test_a_gate_admits_a_call_made_ahead_at_ahead_and_a_persons_first():
    """At one server's gate a call made ahead is admitted at AHEAD: after a
    person's waiting call, before the corpus's."""
    g = dispatch.Gate("http://x", capacity=1)
    with dispatch.ahead(), g.admit(Level.CHAT):
        pass
    assert g.snapshot()["levels"] == {"ahead": {"admitted": 1, "waited_s": pytest.approx(0, abs=1),
                                                "served_s": pytest.approx(0, abs=1)}}
    order, hold = [], threading.Event()

    def one(level, ahead_):
        def run():
            if ahead_:
                with dispatch.ahead(), g.admit(level):
                    order.append("ahead")
            else:
                with g.admit(level):
                    order.append(level.name.lower())
        return threading.Thread(target=run)

    def holder():
        with g.admit(Level.CHAT):
            hold.wait(5)
    t0 = threading.Thread(target=holder)
    t0.start()
    _wait(lambda: g.snapshot()["busy"] == 1)
    ts = [one(Level.CORPUS, False), one(Level.QUERY, True), one(Level.QUERY, False)]
    for t in ts:
        t.start()
    _wait(lambda: g.snapshot()["waiting"] == 3)
    hold.set()
    for t in [t0, *ts]:
        t.join(5)
    assert order == ["query", "ahead", "corpus"]


# ---- the suggestions ---------------------------------------------------------

def test_the_reply_is_read_as_json_an_array_or_a_list():
    assert followups.parse('{"questions": ["Chi era Cavour?", "Quando morì?"]}') == ["Chi era Cavour?", "Quando morì?"]
    assert followups.parse('<think>…</think>["A question here?", "Another one?"]') == ["A question here?", "Another one?"]
    assert followups.parse("1. Chi era Cavour?\n2) Dove nacque Garibaldi?") == ["Chi era Cavour?", "Dove nacque Garibaldi?"]
    assert followups.parse("no list at all") is None


@pytest.mark.parametrize("questions, why", [
    (None, "no list in the reply"),
    (["Chi era Cavour?"], "1 questions"),
    (["a", "Dove nacque Garibaldi?"], "a question of 1 characters"),
    (["Chi era Garibaldi?", "Dove nacque Garibaldi?"], "a question is the one asked"),
    (["Dove nacque Garibaldi?", "dove nacque garibaldi"], "two questions are the same"),
    (["Q one is long enough?", "Q two is long enough?", "Q three is long enough?", "Q four is long?"], "4 questions"),
])
def test_what_is_not_shown_says_why(questions, why):
    assert followups.check(questions, "Chi era Garibaldi?") == ((), why)


def test_two_or_three_distinct_questions_are_shown_as_one_line_each():
    got, why = followups.check(["Dove nacque\n Garibaldi?", "Chi era Cavour?"], "Chi era Garibaldi?")
    assert why is None and got == ("Dove nacque Garibaldi?", "Chi era Cavour?")


@pytest.fixture
def chat(monkeypatch):
    state = {"reply": '{"questions": ["Dove nacque Garibaldi?", "Chi era Cavour?"]}', "calls": []}

    class Reply:
        def __init__(self, text):
            self.text = text

    def fake(messages, **kw):
        state["calls"].append((messages, kw))
        if isinstance(state["reply"], BaseException):
            raise state["reply"]
        return Reply(state["reply"])
    monkeypatch.setattr(llm, "chat_reply", fake)
    return state


def test_one_chat_call_at_chat_level_bounded_and_structured_where_the_server_speaks_openai(chat, monkeypatch):
    monkeypatch.setattr(config, "CHAT_API", "openai")
    got = followups.suggest("Chi era Garibaldi?", "Garibaldi fu un generale [1].", "it")
    assert got.questions == ("Dove nacque Garibaldi?", "Chi era Cavour?") and got.by == "the chat model"
    messages, kw = chat["calls"][0]
    assert kw["level"] == Level.CHAT and kw["timeout"] == followups.TIMEOUT_S and kw["temperature"] == 0.0
    assert kw["fields"] == {"response_format": followups.RESPONSE_FORMAT}
    assert "Italian" in messages[-1]["content"], "written in the answer's language"
    monkeypatch.setattr(config, "CHAT_API", "ollama")
    followups.suggest("Chi era Garibaldi?", "Garibaldi fu un generale.", "it")
    assert chat["calls"][-1][1]["fields"] is None, "Ollama is sent what it always was"


def test_a_slow_or_failed_model_shows_none_and_says_why(chat, capsys):
    chat["reply"] = httpx.ReadTimeout("slow")
    got = followups.suggest("q?", "an answer", "en")
    assert got.questions == () and got.by == "none: the chat model did not answer in time"
    chat["reply"] = "Sure! Here are some ideas."
    assert followups.suggest("q?", "an answer", "en").by == "none: the reply could not be shown: no list in the reply"
    assert "Sure" not in capsys.readouterr().out, "the model's words are never logged"


def test_the_offer_is_spoken_in_five_languages_and_shown_only_in_others():
    assert followups.spoken(("Chi era Cavour?", "Dove nacque Garibaldi?"), "it") == \
        "Vuoi sapere anche: uno, Chi era Cavour; due, Dove nacque Garibaldi?"
    assert followups.spoken(("Who was Cavour?",), "en-GB").startswith("Would you also like to know: one, ")
    assert followups.spoken(("¿Quién era Cavour?",), "es") == "¿Quieres saber también: uno, Quién era Cavour?"
    assert followups.spoken(("Quem era Cavour?",), "pt") is None
    # the numbers it says are the ones a pick is heard by
    from app.ask import voice_wake
    for lead, numbers in followups.SPOKEN.values():
        for n, word in enumerate(numbers, start=1):
            assert voice_wake.heard(word, follow=True, choices=3).pick == n, word


def test_the_weeks_count_reads_the_weeks_rows_only(isolated_config):
    con = db.control()
    now = time.time()
    for days, endpoint, n in [(9, "ask-suggested", 3), (8, "ask-pick", 0), (3, "ask-suggested", 2),
                              (2, "ask", 5), (1, "ask-pick", 0), (0.5, "ask-suggested", 3)]:
        con.execute("INSERT INTO query_log(ts,endpoint,query,n_results) VALUES(?,?,?,?)",
                    (int(now - days * 86400), endpoint, "q", n))
    con.commit()
    assert followups.week(con, now) == {"picked": 1, "made": 5}
    assert followups.week(con, now + 30 * 86400) == {"picked": 0, "made": 0}


# ---- the routes ----------------------------------------------------------------

@pytest.fixture
def node(isolated_config, monkeypatch, chat):
    """The Ask routes over a scripted search; `busy` is what holds the card for
    a person (None: nothing); `gate`, when set, holds a search until set."""
    state = {"busy": None, "searched": [], "levels": [], "gate": None}
    monkeypatch.setattr(dispatch, "person_busy", lambda quiet=5.0: state["busy"])
    for name in ("before_search", "after_search"):
        monkeypatch.setattr(question_card, name, lambda *a, **k: None)
    monkeypatch.setattr(question_card, "load_ahead", lambda *a, **k: question_card.Ahead())

    def search(collections, query, *a, **kw):
        state["searched"].append(query)
        state["levels"].append(dispatch.declared(Level.QUERY))
        g = state["gate"]
        while g is not None and not g.is_set():
            cancel.checkpoint()
            time.sleep(0.01)
        state["levels"].append(dispatch.declared(Level.QUERY))
        return {"hits": [], "catalog": [], "timings": {"total": 1.0}}
    monkeypatch.setattr(query_service, "run_search", search)
    with TestClient(web_app()) as c:
        yield c, state


def web_app():
    from app.surfaces.api import app
    return app


def _ahead(c, query):
    r = c.post("/ask/relay", json={"kind": "ahead", "search": {"query": query, "history": []}})
    assert r.status_code == 200, r.text
    return relay.get(r.json()["id"], OWNER)


def _search(c, query, reuse=None):
    body = {"kind": "search", "search": {"query": query, "history": []}}
    if reuse:
        body["reuse"] = reuse
    return relay.get(c.post("/ask/relay", json=body).json()["id"], OWNER)


def _result(job):
    return next(e.data for e in job.since(0) if e.kind == "result")


def _logged():
    return [tuple(r) for r in db.control().execute("SELECT endpoint, query FROM query_log ORDER BY id")]


def test_a_search_ahead_waits_for_the_persons_quiet_then_runs_at_ahead_and_is_kept(node):
    c, state = node
    state["busy"] = "an answer is being read aloud"
    job = _ahead(c, "Dove nacque Garibaldi?")
    time.sleep(0.15)
    assert followups.state_of(job.id) == "queued" and state["searched"] == [], "a person holds the card"
    state["busy"] = None
    _wait(lambda: job.state == relay.DONE)
    assert state["levels"] == [Level.AHEAD, Level.AHEAD]
    sid = _result(job)["search_id"]
    assert web.kept_search(sid, "Dove nacque Garibaldi?") is not None, "kept as any search's"
    from app.ask import kept
    assert kept.SEARCH_TTL_S == 600.0 and followups.KEEP_S == 600.0, "kept the note's 10 min"
    assert _logged() == [("ask-ahead", "Dove nacque Garibaldi?")], "never a person's question in the log"


def test_one_search_ahead_at_a_time_first_come_first_served(node):
    c, state = node
    state["gate"] = threading.Event()
    first = _ahead(c, "Dove nacque Garibaldi?")
    _wait(lambda: followups.state_of(first.id) == "running")
    second = _ahead(c, "Chi era Cavour?")
    time.sleep(0.15)
    assert followups.state_of(second.id) == "queued" and state["searched"] == ["Dove nacque Garibaldi?"]
    state["gate"].set()
    _wait(lambda: second.state == relay.DONE)
    assert state["searched"] == ["Dove nacque Garibaldi?", "Chi era Cavour?"]


def test_the_readers_next_question_cancels_their_searches_ahead(node):
    c, state = node
    state["busy"] = "a search runs"
    job = _ahead(c, "Dove nacque Garibaldi?")
    state["busy"] = None
    state["gate"] = threading.Event()
    running = _ahead(c, "Chi era Cavour?")
    other = _search(c, "Chi era Mazzini?")
    _wait(lambda: job.state == relay.DROPPED and running.state == relay.DROPPED)
    assert job.reason == running.reason == "the reader asked another question"
    state["gate"].set()
    _wait(lambda: other.state == relay.DONE)


def test_a_search_ahead_not_started_in_time_is_dropped(node, monkeypatch):
    c, state = node
    monkeypatch.setattr(followups, "START_MAX_S", 0.1)
    state["busy"] = "an interactive call runs on the node"
    job = _ahead(c, "Dove nacque Garibaldi?")
    _wait(lambda: job.state == relay.DROPPED)
    assert job.reason.startswith("not started within") and "an interactive call" in job.reason
    assert state["searched"] == []


def test_a_job_made_ahead_has_no_listen_grace(monkeypatch):
    monkeypatch.setattr(relay, "GRACE_S", 30.0)

    def work(job):
        while True:
            cancel.checkpoint()
            time.sleep(0.01)
    job = relay.start("ahead", "user:a", work, grace=False)
    job.attach()
    job.detach()
    relay.tick(now=time.monotonic() + 10_000)
    assert job.state == relay.RUNNING, "nobody listens to it: it is made for the next question"
    assert relay.jobs_of("user:a", "ahead") == [job] and relay.jobs_of("user:b", "ahead") == []
    relay.cancel_job(job.id, "user:a", "done with it")


def test_a_pick_of_a_finished_search_ahead_shows_it_at_once(node, capsys):
    c, state = node
    pre = _ahead(c, "Dove nacque Garibaldi?")
    _wait(lambda: pre.state == relay.DONE)
    pick = _search(c, "Dove nacque Garibaldi?", reuse=pre.id)
    _wait(lambda: pick.state == relay.DONE)
    assert _result(pick)["search_id"] == _result(pre)["search_id"]
    assert state["searched"] == ["Dove nacque Garibaldi?"], "searched once, ahead"
    assert _logged() == [("ask-ahead", "Dove nacque Garibaldi?"), ("ask-pick", "Dove nacque Garibaldi?")]
    assert "followups: pick reused, saved" in capsys.readouterr().out


def test_a_pick_of_a_running_search_ahead_promotes_it_and_waits(node, capsys):
    c, state = node
    state["gate"] = threading.Event()
    pre = _ahead(c, "Dove nacque Garibaldi?")
    _wait(lambda: state["levels"] == [Level.AHEAD])
    pick = _search(c, "Dove nacque Garibaldi?", reuse=pre.id)
    _wait(lambda: followups._runs[pre.id].handle.promoted)
    state["gate"].set()
    _wait(lambda: pick.state == relay.DONE)
    assert state["levels"] == [Level.AHEAD, Level.QUERY], "its steps after the pick at the person's level"
    assert _result(pick)["search_id"] == _result(pre)["search_id"] and len(state["searched"]) == 1
    assert "followups: pick waited" in capsys.readouterr().out


def test_a_pick_before_its_search_ahead_started_is_searched_fresh(node, capsys):
    c, state = node
    state["busy"] = "a search runs"
    pre = _ahead(c, "Dove nacque Garibaldi?")
    pick = _search(c, "Dove nacque Garibaldi?", reuse=pre.id)
    _wait(lambda: pick.state == relay.DONE)
    _wait(lambda: pre.state == relay.DROPPED)
    assert pre.reason == "picked before it started"
    assert state["searched"] == ["Dove nacque Garibaldi?"] and state["levels"] == [Level.QUERY] * 2
    assert _logged() == [("ask-pick", "Dove nacque Garibaldi?")]
    assert "followups: pick fresh (it had not started)" in capsys.readouterr().out


def test_a_pick_whose_result_is_gone_or_unknown_is_searched_fresh(node, monkeypatch, capsys):
    c, state = node
    pre = _ahead(c, "Dove nacque Garibaldi?")
    _wait(lambda: pre.state == relay.DONE)
    monkeypatch.setattr("app.ask.kept.SEARCH_TTL_S", -1.0)          # the kept result expired
    pick = _search(c, "Dove nacque Garibaldi?", reuse=pre.id)
    _wait(lambda: pick.state == relay.DONE)
    nothing = _search(c, "Chi era Cavour?", reuse="none")
    _wait(lambda: nothing.state == relay.DONE)
    assert len(state["searched"]) == 3
    out = capsys.readouterr().out
    assert "pick fresh (its result is gone)" in out and "pick fresh (no search made ahead)" in out


def test_a_typed_question_never_reuses_even_letter_for_letter(node):
    c, state = node
    pre = _ahead(c, "Dove nacque Garibaldi?")
    _wait(lambda: pre.state == relay.DONE)
    typed = _search(c, "Dove nacque Garibaldi?")
    _wait(lambda: typed.state == relay.DONE)
    assert state["searched"] == ["Dove nacque Garibaldi?"] * 2
    assert _result(typed)["search_id"] != _result(pre)["search_id"]
    assert [e for e, _q in _logged()] == ["ask-ahead", "ask"]


def test_suggest_answers_shows_logs_and_opens_the_readers_tally(node, capsys):
    c, _state = node
    r = c.post("/ask/suggest", json={"question": "Chi era Garibaldi?", "answer": "Garibaldi fu un generale.",
                                     "lang": "it"})
    assert r.status_code == 200
    got = r.json()
    assert got["suggestions"] == ["Dove nacque Garibaldi?", "Chi era Cavour?"] and got["lang"] == "it"
    assert got["spoken"] == "Vuoi sapere anche: uno, Dove nacque Garibaldi; due, Chi era Cavour?"
    assert _logged() == [("ask-suggested", "Chi era Garibaldi?")]
    assert followups._tallies[OWNER].made == 2
    # the next question closes it: one line, counts only
    _search(c, "Chi era Mazzini?")
    out = capsys.readouterr().out
    assert "followups: made 2, pre-run 0 (card 0.0 s), cancelled 0" in out and "Cavour" not in out


def test_a_law_named_without_its_year_adds_the_nodes_year_question_first(node):
    """Operator, 2026-12-11, A: "legge 104" pins every held act numbered
    104, "plus a follow up question (if enabled) 'did you mean another
    year?'" — the node's, first, three in all."""
    c, _state = node
    got = c.post("/ask/suggest", json={"question": "Parlami della legge n centoquattro.",
                                       "answer": "La legge n. 104 ...", "lang": "it"}).json()
    assert got["suggestions"] == ["Intendevi la legge n. 104 di un altro anno?",
                                  "Dove nacque Garibaldi?", "Chi era Cavour?"]
    assert got["node"] == 1 and got["spoken"].startswith("Vuoi sapere anche: uno, Intendevi la legge n. 104")
    plain = c.post("/ask/suggest", json={"question": "Chi era Garibaldi?", "answer": "Un generale.",
                                         "lang": "it"}).json()
    assert plain["node"] == 0 and len(plain["suggestions"]) == 2


@pytest.mark.parametrize("question,lang,want", [
    ("Tell me about l. 104", "en", "Did you mean legge n. 104 of another year?"),
    ("il d.lgs. 81", "it", "Intendevi il d.lgs. n. 81 di un altro anno?"),
    ("la legge 104/1992", "it", None),
    ("Mario legge 3 libri", "it", None),
])
def test_the_year_question(question, lang, want):
    assert followups.year_question(question, lang) == want


def test_the_year_question_stands_when_the_model_gives_none_and_keeps_three():
    none = followups.Suggested((), "none: the chat model did not answer in time")
    assert followups.with_node_questions("della legge 104", none, "it") == (
        ["Intendevi la legge n. 104 di un altro anno?"], 1)
    three = followups.Suggested(("a uno?", "b due?", "c tre?"), "the chat model")
    shown, n = followups.with_node_questions("della legge 104", three, "it")
    assert n == 1 and len(shown) == 3 and shown[1:] == ["a uno?", "b due?"]


def test_suggest_guesses_the_answers_language_when_the_page_has_none(node, monkeypatch):
    c, _state = node
    from app.ask import query_language
    monkeypatch.setattr(query_language, "guess", lambda text, held: "fr")
    got = c.post("/ask/suggest", json={"question": "Qui était Cavour ?", "answer": "Un homme d'État."}).json()
    assert got["lang"] == "fr" and got["spoken"].startswith("Voulez-vous savoir aussi: un, ")


def test_the_setting_is_kept_with_an_account_and_the_browser_keeps_it_without(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    c = TestClient(web_app())
    _, token = users.add("ada", role="user")
    h = {"Authorization": f"Bearer {token}"}
    got = c.get("/ask/followups", headers=h).json()
    assert got == {"on": None, "account": "ada", "picked": 0, "made": 0}, "not chosen: off by default"
    assert c.post("/ask/followups", headers=h, json={"on": True}).json() == {"followups": True}
    assert users.followups_of("ada") is True and "followups = true" in users.path().read_text()
    assert c.get("/ask/followups", headers=h).json()["on"] is True
    assert c.post("/ask/followups", headers={"Authorization": "Bearer sekrit"}, json={"on": True}).status_code == 409


# ---- a pick under the settings it was searched ahead with (text-image-search.md §4) ----

def _ahead_in(c, query, search_in):
    r = c.post("/ask/relay", json={"kind": "ahead", "search": {"query": query, "history": [],
                                                                 "search_in": search_in}})
    assert r.status_code == 200, r.text
    return relay.get(r.json()["id"], OWNER)


def _search_in(c, query, search_in, reuse):
    body = {"kind": "search", "search": {"query": query, "history": [], "search_in": search_in},
            "reuse": reuse}
    return relay.get(c.post("/ask/relay", json=body).json()["id"], OWNER)


def test_a_pick_under_other_settings_than_its_search_ahead_is_searched_fresh(node, capsys):
    """The reader switched Text to Images between the question and the pick:
    the ahead result was made under Text, so it is not the pick's."""
    c, state = node
    pre = _ahead_in(c, "Dove nacque Garibaldi?", "text")
    _wait(lambda: pre.state == relay.DONE)
    pick = _search_in(c, "Dove nacque Garibaldi?", "images", reuse=pre.id)
    _wait(lambda: pick.state == relay.DONE)
    assert _result(pick)["search_id"] != _result(pre)["search_id"]
    assert len(state["searched"]) == 2
    assert "pick fresh (the search's settings changed since it was searched ahead)" in capsys.readouterr().out


def test_a_pick_under_the_same_settings_is_reused_as_before(node, capsys):
    c, state = node
    pre = _ahead_in(c, "Dove nacque Garibaldi?", "images")
    _wait(lambda: pre.state == relay.DONE)
    pick = _search_in(c, "Dove nacque Garibaldi?", "images", reuse=pre.id)
    _wait(lambda: pick.state == relay.DONE)
    assert _result(pick)["search_id"] == _result(pre)["search_id"] and len(state["searched"]) == 1
    assert "followups: pick reused" in capsys.readouterr().out


def test_a_pick_of_a_running_search_ahead_under_other_settings_cancels_it(node):
    c, state = node
    state["gate"] = threading.Event()
    pre = _ahead_in(c, "Dove nacque Garibaldi?", "text")
    _wait(lambda: state["levels"] == [Level.AHEAD])
    pick = _search_in(c, "Dove nacque Garibaldi?", "both", reuse=pre.id)
    _wait(lambda: pre.state != relay.RUNNING)
    assert pre.reason == "picked under other settings"
    state["gate"].set()
    _wait(lambda: pick.state == relay.DONE)
