"""A PERSON'S SEARCH HOLDS THE MODEL PASS (app/rage/dispatch.py `question_held`,
`searching`; 2026-12-15, München's rows of 14:09–14:13Z): an API search holds
no question, only each model call's claim, so between its calls the
step-sisters' read gate loaded the 35B describer (24 GB, cold 37–85 s) and
evicted the search's reranker — 3 of 4 reranks missed their 13.76 s budget —
and when one sister's gate was given up for a call, the OTHER began hers at
once. The search now holds the pass from its start to QUESTION_LINGER_S after
its end; the claim, and corpus embedding that reads it, are unchanged."""
from __future__ import annotations

import sqlite3
import time

import pytest

from app.store import config, node_state
from app.rage import dispatch
from app.rage.dispatch import Level

from tests.hold.test_model_pass import Fake, _pass


@pytest.fixture
def node(isolated_config, monkeypatch):
    """A node store, a fresh board, no memo: each read is the store's."""
    node_state.connect().close()
    monkeypatch.setattr(config, "GATE_POLL_S", 0.0)
    monkeypatch.setattr(dispatch, "_board", dispatch._Board())
    monkeypatch.setattr(dispatch, "_searches", {"live": 0, "ended": float("-inf")})
    monkeypatch.setattr(dispatch, "_search_pruned_at", [])
    monkeypatch.setattr(dispatch, "_harness", False)
    dispatch._claim_seen.clear()
    yield sqlite3.connect(node_state.path(), isolation_level=None)
    dispatch._claim_seen.clear()


def _search_rows(con) -> dict[str, float]:
    return {k: float(v) for k, v in con.execute(
        "SELECT key, value FROM control WHERE key >= ? AND key < ?", dispatch._SEARCH_ROW_BOUNDS)}


def test_an_api_search_holds_the_pass_from_its_start_to_its_linger_and_takes_no_claim(node):
    assert not dispatch.question_held(), "nothing ran: nothing held"
    with dispatch.searching():
        with dispatch.interactive(Level.RERANK):
            assert dispatch.question_held()
        # BETWEEN TWO MODEL CALLS of the search: no claim — the gap the gate took
        assert not dispatch.interactive_active(), "the claim is the calls', as before"
        assert dispatch.question_held(), "the search holds the pass between its calls"
    at = time.time()
    [until] = _search_rows(node).values()
    assert at + dispatch.QUESTION_LINGER_S - 5 < until <= at + dispatch.QUESTION_LINGER_S
    assert dispatch.question_held(), "and for its linger after"
    node.execute("UPDATE control SET value=? WHERE key >= ? AND key < ?",
                 (repr(time.time() - 1.0), *dispatch._SEARCH_ROW_BOUNDS))
    assert not dispatch.question_held(), "the linger past: the pass runs again"


def test_the_claims_readers_never_see_a_search_row(node):
    """Corpus embedding, the GPU governor and the mode switch read the claim
    (`claims`, `interactive_active`, `live_anywhere`): a search changes
    nothing for them (operator, 2026-10-25: corpus fills a search's gaps)."""
    with dispatch.searching():
        assert dispatch.claims() == [] and not dispatch.live_anywhere()
    assert dispatch.claims() == [] and not dispatch.interactive_active()
    assert dispatch.question_held()


def test_a_keepers_warm_holds_nothing(node):
    """An interactive call outside a search — the keeper's warm in the
    worker — holds the claim while it runs, and the pass not a moment
    after: every re-warm after an eviction would otherwise hold it 5 min."""
    with dispatch.interactive(Level.TRANSLATE):
        assert dispatch.question_held()
    assert not dispatch.question_held() and _search_rows(node) == {}


def test_a_harness_or_a_search_made_ahead_holds_nothing(node, monkeypatch):
    with dispatch.ahead():
        with dispatch.searching():
            assert not dispatch.question_held()
    monkeypatch.setattr(dispatch, "_harness", True)
    with dispatch.searching():
        assert not dispatch.question_held()
    assert _search_rows(node) == {}


def test_an_ask_questions_hold_is_its_linger_never_twice(node):
    """The Ask page's relay holds a question (the claim's linger) around its
    search: the search's hold ends with it, not five minutes later."""
    with dispatch.question():
        with dispatch.searching():
            pass
    at = time.time()
    holds = list(_search_rows(node).values()) + dispatch.claims()
    assert max(holds) <= at + dispatch.QUESTION_LINGER_S


def test_the_second_sister_begins_no_gate_while_a_search_runs_or_lingers(node):
    """München, 15:12:25 CET: both sisters stood aside; at 15:12:30, between
    the search's calls, louvre-described began her gate and loaded the 35B."""
    gates: list[str] = []

    class Sister(Fake):
        def blocked(self):
            gates.append(self.name)                 # `_blocked` runs the read gate here
            return None

    met, louvre = Sister([1], name="met-described"), Sister([1], name="louvre-described")
    p, _s, said, _ = _pass([met, louvre], question=dispatch.question_held)
    with dispatch.searching():
        with dispatch.interactive(Level.TRANSLATE):
            pass
        assert not p.round()                        # between the search's calls
        with dispatch.interactive(Level.RERANK):
            pass
    assert not p.round()                            # in its five minutes after
    assert gates == [] and met.events == [] and louvre.events == []
    assert {n for n, w in said if w and "stands aside" in w} == {"met-described", "louvre-described"}
    node.execute("UPDATE control SET value=? WHERE key >= ? AND key < ?",
                 (repr(time.time() - 1.0), *dispatch._SEARCH_ROW_BOUNDS))
    assert p.round() and gates, "the linger past: the gate runs"


def test_a_gone_processs_search_row_is_pruned_and_read_by_its_range(node, monkeypatch):
    old = time.time() - dispatch.CLAIM_ROW_GONE_S - 10
    node.executemany("INSERT INTO control(key, value) VALUES(?, ?)",
                     [("search_held:99@1", repr(old)), ("search_heldX:1", repr(old)),
                      ("SEARCH_HELD:1", repr(old))])
    monkeypatch.setattr(dispatch, "_search_key", lambda: "search_held:7@5")
    dispatch._write_search_hold(time.time() + 1.0)
    keys = {k for (k,) in node.execute("SELECT key FROM control")}
    assert "search_held:99@1" not in keys, "a gone process's row pruned"
    assert {"search_heldX:1", "SEARCH_HELD:1", "search_held:7@5"} <= keys, "other keys never touched"
    plan = " ".join(r[-1] for r in node.execute(
        "EXPLAIN QUERY PLAN SELECT value FROM control WHERE key >= ? AND key < ?",
        dispatch._SEARCH_ROW_BOUNDS))
    assert "SCAN control" not in plan, plan


def test_the_search_row_is_the_processs_own(monkeypatch):
    monkeypatch.setattr(dispatch, "_claim_key", lambda: "interactive_until:12@345")
    assert dispatch._search_key() == "search_held:12@345"


def test_the_pass_still_stands_aside_for_a_question_and_says_search(node):
    a = Fake([1])
    with dispatch.question(linger=0.0):
        p, _s, said, _ = _pass([a], question=dispatch.question_held)
        assert not p.round() and a.events == []
    assert said[-1] == ("met-described", "stands aside: a person's question or search, or its five "
                                         "minutes after, holds the node")


# ---- when a person last asked, node-wide (2026-12-15, operator "A") ----------
# The describer and every chat model share one concurrency group: the reader's
# wake unloaded the chat model and the next question waited 70–240 s for it. It
# is woken only after 30 quiet minutes (app/hold/read_stage.py WAKE_QUIET_S),
# measured here.

def test_quiet_is_measured_from_the_last_question_or_search_anywhere(node):
    assert dispatch.question_quiet_s() == float("inf"), "none ran: quiet"
    with dispatch.question():
        assert dispatch.question_quiet_s() == 0.0, "a question running: not quiet"
    assert dispatch.question_quiet_s() == 0.0, "its five minutes after: held"
    # the question's END is the row, not its search's (an answer, a reading
    # aloud, run past the search)
    ended = time.time()
    [until] = _search_rows(node).values()
    assert ended + dispatch.QUESTION_LINGER_S - 5 < until <= ended + dispatch.QUESTION_LINGER_S
    # twenty minutes on: this process's row ended then; another process's,
    # newer, ended twelve minutes ago — the newest counts
    node.execute("UPDATE control SET value='0' WHERE key = ? OR (key >= ? AND key < ?)",
                 (dispatch.CLAIM_KEY, *dispatch._ROW_BOUNDS))        # the claim's linger past
    node.execute("UPDATE control SET value=? WHERE key >= ? AND key < ?",
                 (repr(until - 20 * 60), *dispatch._SEARCH_ROW_BOUNDS))
    node.execute("INSERT INTO control(key, value) VALUES(?, ?)",
                 (dispatch.SEARCH_KEY + ":999@1", repr(time.time() - 12 * 60 + dispatch.QUESTION_LINGER_S)))
    assert dispatch.question_quiet_s() == pytest.approx(12 * 60, abs=5)


def test_a_later_call_in_the_process_never_erases_when_the_question_ended(node):
    """The claim cannot say it: past the linger, a call that ends writes 0
    over the process's claim row (`_Board.leave`)."""
    with dispatch.question():
        pass
    dispatch._board.until = 0.0                   # its linger past
    with dispatch.interactive(Level.TRANSLATE):
        pass
    assert set(dispatch.claims()) == {0.0}, "the claim says nothing of the question now"
    node.execute("UPDATE control SET value=value-600 WHERE key >= ? AND key < ?",
                 dispatch._SEARCH_ROW_BOUNDS)
    assert dispatch.question_quiet_s() == pytest.approx(600, abs=5)


def test_a_probe_or_a_harness_question_says_nothing_of_a_person(node, monkeypatch):
    with dispatch.question(linger=0.0):
        pass
    assert _search_rows(node) == {}
    monkeypatch.setattr(dispatch, "_harness", True)
    with dispatch.question():
        pass
    assert _search_rows(node) == {} and dispatch.question_quiet_s() == float("inf")


def test_an_unreadable_store_is_a_person_here(node, monkeypatch):
    def broken():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(dispatch, "_node_con", broken)
    assert dispatch.question_quiet_s() == 0.0
