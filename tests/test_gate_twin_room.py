"""THE GATE TWIN'S ROOM IS THE PLATFORM'S (app/engines/gate_twin.py `make_room`).

The node, 2026-12-11, after the host's restart: wikidata's gate twin needed
~4.8 GB with ~1.7 GB free; the gate's own room-maker counted no other
model's twin and never the translator, and only unloaded. An idle MADLAD
held the room for ~90 min, until München unloaded it by hand. Now another
model's twin that no gate measures on goes first, and the rest gives way as
for any work load (`model_evict.make_room`): the oldest real use first,
whatever its role, parked where admitted, never pinned or busy, nothing
paged."""
from __future__ import annotations

import os

import pytest

from app.engines import gate_twin, model_evict, model_pins, run_check
from tests.test_model_evict import (MIB, S, _known, _now_is_taken_when_the_test_starts,  # noqa: F401
                                    _used, card)

NEMO = "vega-nemotron"
TWIN_4B = gate_twin.name_of("vega-qwen3-embedding-4b")
MADLAD = "louise-translate-madlad"
CHAT = "louise-chat"
TOTAL = 32_656


def _node(card, *, twin_mib: int, free_mib: int = 1_700, **kw):
    """The card of 2026-12-11, in small: Nemotron's main load embedding, the
    4B's twin, MADLAD idle for hours, the chat used minutes ago."""
    models = {NEMO: 4_400, TWIN_4B: twin_mib, MADLAD: 8_000, CHAT: 7_300}
    r = card(models, extra_mib=TOTAL - free_mib - sum(models.values()), **{"cpu": {NEMO: 90.0}, **kw})
    _used(vega_nemotron=0.0, louise_translate_madlad=3, louise_chat=5 / 60)
    _known(vega_nemotron=4_400)
    return r


def test_madlad_idle_for_hours_gives_way_while_a_gate_holds_the_other_twin(card, monkeypatch):
    """The 4B's twin is measured on by gutenberg's gate (its claim is held,
    in another process): it stays, and so do the main load embedding and the
    chat used minutes ago. MADLAD, used three hours ago, goes."""
    r = _node(card, twin_mib=3_000)
    claim = run_check._claim_twin(S, TWIN_4B, "gutenberg")          # gutenberg's gate, measuring
    try:
        size, given = gate_twin.make_room(S, NEMO, let_go_idle=run_check._let_go_idle_twin)
    finally:
        claim.release()
    assert (size, given) == (4_400 * MIB, [MADLAD])
    assert r.unloaded == [MADLAD], "the twin a gate measures on, the busy main load and the chat stay"
    assert any(t.startswith("card: unloaded louise-translate-madlad") and "the gate's own load of vega-nemotron"
               in t for t in card.said), card.said


def test_another_models_twin_no_gate_measures_on_goes_first(card, monkeypatch):
    """An idle twin serves nothing, and nothing else gives its room back (the
    keeper never counts a twin): it is stopped first, and where that is
    enough nothing else gives way."""
    r = _node(card, twin_mib=3_500)
    size, given = gate_twin.make_room(S, NEMO, let_go_idle=run_check._let_go_idle_twin)
    assert (size, given) == (4_400 * MIB, [TWIN_4B])
    assert r.unloaded == [TWIN_4B] and MADLAD in r.models


def test_then_the_rest_gives_way_as_for_any_work_load(card, monkeypatch):
    """The idle twin is not enough: it goes, and MADLAD after it."""
    r = _node(card, twin_mib=1_000)
    size, given = gate_twin.make_room(S, NEMO, let_go_idle=run_check._let_go_idle_twin)
    assert (size, given) == (4_400 * MIB, [TWIN_4B, MADLAD])
    assert r.unloaded == [TWIN_4B, MADLAD]


def test_nothing_gives_way_where_all_of_it_would_not_make_the_room_and_nothing_pages(card, monkeypatch):
    """MADLAD pinned by a pass, the chat busy: what may give way is short.
    The gate defers, nothing is given back for nothing, and nothing is let
    over the line in query mode either — the twin measures beside the main
    load's work."""
    r = _node(card, twin_mib=3_000, cpu={NEMO: 90.0, CHAT: 90.0})
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, MADLAD, "worker translate") is True
    monkeypatch.setattr(model_evict, "query_mode", lambda: True)
    monkeypatch.setattr(model_evict, "_page", lambda *a, **k: pytest.fail("the twin's room was paged"))
    claim = run_check._claim_twin(S, TWIN_4B, "gutenberg")
    try:
        with pytest.raises(gate_twin.RoomShort, match="needs ~4,912 MiB free on the card and 1,700 MiB are;"):
            gate_twin.make_room(S, NEMO, let_go_idle=run_check._let_go_idle_twin)
    finally:
        claim.release()
    assert r.unloaded == []


def test_a_twin_is_one_lock_whatever_url_form_names_its_server(isolated_config):
    """`…:8080` and `…:8080/v1/embeddings` are one LocalAI and one twin: a
    gate claiming it under one form holds it under the other, so the room
    maker never stops a twin a gate measures on."""
    assert run_check.twin_lock_path(f"{S}/v1/embeddings", TWIN_4B) == run_check.twin_lock_path(S, TWIN_4B)
    claim = run_check._claim_twin(f"{S}/v1/embeddings", TWIN_4B, "gutenberg")
    try:
        assert run_check._let_go_idle_twin(S, TWIN_4B) is False
    finally:
        claim.release()


def test_a_twin_is_never_stopped_on_a_lock_that_cannot_rule_out_another_process(isolated_config, tmp_path,
                                                                               monkeypatch):
    """The node's lock file cannot be opened: only this process's gates are
    ruled out, so the twin stays (another process's gate may measure on it)."""
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setattr(run_check, "twin_lock_path", lambda server, twin: blocker / "twin.lock")
    stopped: list[str] = []
    monkeypatch.setattr(run_check, "_let_go", lambda server, twin: stopped.append(twin))
    assert run_check._let_go_idle_twin(S, TWIN_4B) is False and stopped == []
    assert os.path.isfile(blocker)
