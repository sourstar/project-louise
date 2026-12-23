"""Louise adopts what it finds, and a refused question encoder gets its room
(operator, 2026-11-29, "B" for both; app/engines/model_evict.py `hand_use`,
`room_for_refused`; app/engines/embeddings.py `embed_query`).

11:05Z that day: a Lightning arm loaded by hand sat beside the 35B; Louise
never touched a model it did not know, LocalAI's reclaimer is off where the
card pages, and Nemotron's pool was refused five times."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.engines import collections as collections_mod, embeddings, model_evict, model_load
from app.store import config
from tests.test_model_evict import MIB, S, H, _in_set, _known, _used, card  # noqa: F401 — `card` is a fixture
import tests.test_model_evict as base


def _hand(**first_ago_h: float) -> None:
    """Hand loads Louise saw first `h` hours before the test's NOW, idle since."""
    rec = {f"{S}|{m.replace('_', '-')}": {"first": base.NOW - h * H, "working": base.NOW - h * H}
           for m, h in first_ago_h.items()}
    path = model_evict.hand_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec), encoding="utf-8")


def _record() -> dict:
    return json.loads(model_evict.hand_path().read_text(encoding="utf-8"))


def test_a_hand_load_idle_since_seen_goes_as_the_oldest_use(card):
    r = card({"lightning": 19_000, "louise-x": 2_000}, extra_mib=9_500)
    _used(louise_x=1)
    _hand(lightning=2)
    _known(louise_chat=3_000)
    out = model_evict.make_room_for(S, "louise-chat", horizon=base.NOW)
    assert out.fits is True and r.unloaded == ["lightning"], "seen 2 h ago and idle: older than louise-x's use"


def test_a_hand_load_seen_working_counts_as_used_then(card, monkeypatch):
    """Its use is when it was seen working, and that use ages it as any use does: L, the room's
    inflation, rose between louise-x's use and its own (app/engines/room_order.py)."""
    from app.engines import room_order
    r = card({"lightning": 19_000, "louise-x": 2_000}, extra_mib=9_500)
    _used(louise_x=1)
    _hand(lightning=2)
    model_evict.hand_use(S, ["lightning"], {"lightning": 80.0}, now=base.NOW - 0.5 * H)   # the operator's chat
    monkeypatch.setattr(room_order, "inflation", lambda: [(base.NOW - 0.75 * H, 100.0)])
    _known(louise_chat=2_000)
    out = model_evict.make_room_for(S, "louise-chat", horizon=base.NOW)
    assert out.fits is True and r.unloaded == ["louise-x"], "used 30 min ago, after L rose: after louise-x's 1 h"
    assert _record()[f"{S}|lightning"]["working"] == pytest.approx(base.NOW - 0.5 * H)


def test_the_keeper_s_beat_records_hand_loads_only(card):
    r = card({"lightning": 19_000, "vega-nemotron": 2_000}, cpu={"lightning": 50.0})
    _in_set("vega-nemotron")
    model_load.loaded_models(S, 0.0)
    model_evict.note_hand_use([S])
    rec = _record()
    assert list(rec) == [f"{S}|lightning"], "a model of the resident set is Louise's, never a hand load"
    assert rec[f"{S}|lightning"]["working"] >= base.NOW
    r.models.pop("lightning")
    model_load.loaded_models(S, 0.0)
    model_evict.note_hand_use([S])
    assert _record() == {}, "unloaded: forgotten"


def test_a_pinned_hand_load_stays(card):
    r = card({"lightning": 19_000}, extra_mib=11_000, pinned={"lightning"})
    _hand(lightning=5)
    _known(louise_chat=3_000)
    model_evict.make_room_for(S, "louise-chat", horizon=base.NOW)
    assert r.unloaded == [], "LocalAI's pin is the operator's"


def test_a_refusal_makes_room_by_unloading_in_query_mode_too(card, monkeypatch):
    monkeypatch.setattr(model_evict, "query_mode", lambda: True)
    r = card({"vega-nemotron": 2_000, "louise-chat": 20_000, "omnivoice-cpp": 1_700,
              "louise-translate-madlad": 5_000}, extra_mib=2_300)
    _used(omnivoice_cpp=9, louise_translate_madlad=2, louise_chat=5, vega_nemotron=0.01)
    from app.engines import resident
    with resident._lock:                         # MADLAD is the node's translator: needed soon in query mode
        resident._last = {(S, "louise-translate-madlad"): resident.Resident(S, "louise-translate-madlad",
                                                                            ("translation",))}
    # a PERSON'S question's encoder was refused (2026-11-29, "B"): no tier keeps its room (B2 binds no question)
    monkeypatch.setattr(model_evict, "question_asked", lambda server, model: {(S, "vega-nemotron")})
    out = model_evict.room_for_refused(S, "vega-nemotron", protect=[(S, "louise-chat")])
    assert out.fits is True
    assert r.unloaded == ["omnivoice-cpp", "louise-translate-madlad"], \
        "what is not needed soon first, then the needed one: a context's worth"
    assert "louise-chat" in r.models and "vega-nemotron" in r.models, "the question's own and the refused one stay"
    assert any("refused vega-nemotron memory" in t for t in card.said)


def test_a_no_room_answer_is_its_own_deferral():
    resp = SimpleNamespace(status_code=503, text='{"error":{"type":"no_room_on_device"}}',
                           headers={"Retry-After": "2"},
                           json=lambda: {"error": {"type": "no_room_on_device", "message": "x"}})
    e = embeddings._endpoint_error(SimpleNamespace(url="http://localai:8080", api="openai"), resp)
    assert isinstance(e, embeddings.EndpointNoRoom) and isinstance(e, embeddings.EndpointBusy), \
        "still a deferral for a document"


@pytest.mark.parametrize("made", [True, False])
def test_a_question_s_refused_encoder_makes_room_and_asks_once_more(monkeypatch, made):
    asked, rooms = [], []

    def embed(texts, **kw):
        asked.append(texts)
        if len(asked) == 1:
            raise embeddings.EndpointNoRoom("no room", 503)
        return [[1.0, 0.0]]
    monkeypatch.setattr(embeddings, "_embed_texts", embed)
    monkeypatch.setattr(embeddings, "_side", lambda recipe, q: SimpleNamespace(url=S, model="vega-nemotron"))
    monkeypatch.setattr(collections_mod, "reranker_for", lambda c: None)
    monkeypatch.setattr(config, "CHAT_URL", f"{S}/v1")
    monkeypatch.setattr(config, "TRANSLATE_URL", "")
    monkeypatch.setattr(model_evict, "room_for_refused",
                        lambda server, model, protect=(): rooms.append((server, model, list(protect)))
                        or model_evict.Outcome(made))
    recipe = SimpleNamespace(url=S, model="doc")
    if made:
        assert embeddings.embed_query(object(), "q", recipe=recipe) == [1.0, 0.0]
        assert len(asked) == 2, "asked once more"
    else:
        with pytest.raises(embeddings.EndpointNoRoom):
            embeddings.embed_query(object(), "q", recipe=recipe)
        assert len(asked) == 1, "no room made: the refusal stands, never asked again"
    assert rooms and rooms[0][1] == "vega-nemotron"
    assert (model_load.server_of(f"{S}/v1"), config.CHAT_MODEL) in rooms[0][2], "the chat model is kept"
