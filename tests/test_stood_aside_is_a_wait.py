"""A LOOK THAT STOOD ASIDE FOR A PERSON WAITED FOR A PERSON (the node, 2026-12-11).

normattiva-nemo-1024's look began inside a question at 12:18:19Z. Its request
stood aside for the node's interactive claim — the question's 5-min linger
(`dispatch.QUESTION_LINGER_S`) — for its whole 300 s bound and ended on
`dispatch.GateTimeout`, an `httpx.ConnectTimeout`. The look booked it as a
request that TIMED OUT with the ENCODER AWAY, and as a slow look of the gate
(`_note_look`, `_note_gate`): "embedding waits for its encoder" at 12:23:19Z,
asked again FAIL_TTL_S later, validated at 12:28:25Z — 4 min 43 s after the
linger ended at 12:23:42Z, and doubled (600 s, 1,200 s) at each repeat.

A stand-aside is `dispatch.StoodAside` (still a GateTimeout for every caller
that defers on one). The look tells it apart: no backoff is set or cleared,
the query side does not wait again behind it, it is said as "waits for a
person's question" at info, and it is asked again PERSON_AGAIN_S later.
"""
from __future__ import annotations

import time

import pytest

from app.store import db
from app.engines import run_check
from app.rage import dispatch
from app.verify import backend_gate
from tests.test_heard_shared import _hung_clock
from tests.test_run_check import endpoint, node  # noqa: F401

STOOD = "vega: stood aside for a person's query for the whole 300s (level corpus)"


def _said(con, like: str) -> list[tuple[str, str]]:
    return [(r[0], r[1].split("] ", 1)[-1]) for r in con.execute(
        "SELECT level, message FROM events WHERE stage='run-check' AND message LIKE ?",
        (f"%{like}%",)).fetchall()]


def test_a_stand_aside_is_told_apart_wherever_it_is_in_the_chain():
    stood = dispatch.StoodAside(STOOD)
    assert isinstance(stood, dispatch.GateTimeout), "every caller that defers on a GateTimeout still does"
    try:
        try:
            raise stood
        except dispatch.StoodAside as e:
            raise RuntimeError("the encoder could not embed") from e
    except RuntimeError as wrapped:
        assert run_check.for_a_person(wrapped)
        assert not run_check._timed_out(wrapped), "a wait for a person is not a request that timed out"
    assert run_check._timed_out(dispatch.GateTimeout("vega: not admitted within 300s"))
    assert not run_check.for_a_person(dispatch.GateTimeout("vega: not admitted within 300s"))


@pytest.mark.parametrize("person", [True, False], ids=["stood aside for a person", "not admitted (as before)"])
def test_a_document_look_that_stood_aside_for_a_person_backs_nothing_off(node, endpoint, monkeypatch,
                                                                         person):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    mono = _hung_clock(monkeypatch)
    clock = [time.time()]
    monkeypatch.setattr(run_check.time, "time", lambda: clock[0])
    real, asked = run_check.answering_run, []
    exc = dispatch.StoodAside(STOOD) if person else dispatch.GateTimeout("vega: not admitted within 300s")

    def standing(recipe, query=False, **k):
        asked.append("query" if query else "document")
        if not query:
            mono[0] += 300.0                             # the whole bound, behind the question
            clock[0] += 300.0
            raise exc
        return real(recipe, query=query, **k)
    monkeypatch.setattr(run_check, "answering_run", standing)
    run_check._verdicts.clear()
    assert backend_gate.embed_allowed(con, collection) is False
    if not person:
        # AS BEFORE: a request that timed out holding its caller is the encoder's backoff
        assert run_check._slow, "the contrast: a timeout is still backed off"
        return
    assert run_check._slow == {} and run_check._gate_slow == {}, "no backoff for a person's question"
    assert asked == ["document"], "the query side does not wait again behind it"
    assert _said(con, "embedding waits for a person's question") == [
        ("info", f"embedding waits for a person's question: {STOOD}")]
    assert not _said(con, "waits for its encoder")
    # ASKED AGAIN PERSON_AGAIN_S LATER — not FAIL_TTL_S (12:23:19Z → 12:28:25Z)
    assert not run_check.verdict_outdated(collection)
    clock[0] += run_check.PERSON_AGAIN_S + 1
    assert run_check.verdict_outdated(collection)
    # the claim has ended: the look goes, and validates
    monkeypatch.setattr(run_check, "answering_run", real)
    assert backend_gate.embed_allowed(con, collection) is True


def test_a_query_look_that_stood_aside_is_asked_again_soon_and_never_put_off_longer(node, endpoint,
                                                                                   monkeypatch):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    mono = _hung_clock(monkeypatch)
    clock = [time.time()]
    monkeypatch.setattr(run_check.time, "time", lambda: clock[0])
    real, looks = run_check.answering_run, []

    def standing(recipe, query=False, **k):
        if query:
            looks.append(clock[0])
            mono[0] += 300.0
            clock[0] += 300.0
            raise dispatch.StoodAside(STOOD)
        return real(recipe, query=query, **k)
    monkeypatch.setattr(run_check, "answering_run", standing)
    run_check._verdicts.clear()
    assert backend_gate.embed_allowed(con, collection) is True, "the document side embeds meanwhile"
    assert run_check._slow == {} and run_check._gate_slow == {}
    kept = run_check._verdicts[run_check._where(collection)][5]
    assert kept[0] == run_check.QUERY_UNSETTLED and kept[3] == 0
    assert kept[1] + run_check.FAIL_TTL_S - clock[0] == pytest.approx(run_check.PERSON_AGAIN_S, abs=1)
    assert _said(con, "the query side waits for a person's question")
    # within PERSON_AGAIN_S: not asked
    for _ in range(5):
        backend_gate.embed_allowed(con, collection)
        clock[0] += 1
    assert len(looks) == 1
    # a person asking for an hour: asked again every bound + PERSON_AGAIN_S, never doubled
    start = clock[0]
    while clock[0] - start < 3600:
        backend_gate.embed_allowed(con, collection)
        clock[0] += 5
    gaps = [round(b - a) for a, b in zip(looks, looks[1:])]
    assert gaps and all(gap <= 300 + run_check.PERSON_AGAIN_S + 5 for gap in gaps), gaps
    assert run_check._slow == {} and run_check._gate_slow == {}
