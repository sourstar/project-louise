"""A figures load refused on a crowded card makes room and asks once more
(München, 2026-12-17: HTTP 500 "failed to process mtmd chunk" deferred the
pass with the card full of idle models)."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.engines import embeddings, model_evict
from app.vega import tag as vtag

RECIPE = SimpleNamespace(url="http://localai:8080", model="nemotron-figures", api="openai")


def _response(status: int, text: str) -> httpx.Response:
    return httpx.Response(status, text=text,
                          request=httpx.Request("POST", "http://localai:8080/v1/embeddings"))


def test_the_mtmd_chunk_500_is_the_card_s_refusal_and_any_other_500_stays_busy():
    got = embeddings._endpoint_error(RECIPE, _response(500, '{"error":"failed to process mtmd chunk"}'))
    assert isinstance(got, embeddings.EndpointNoRoom)
    other = embeddings._endpoint_error(RECIPE, _response(500, '{"error":"backend crashed"}'))
    assert isinstance(other, embeddings.EndpointBusy) and not isinstance(other, embeddings.EndpointNoRoom)


@pytest.fixture
def image():
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(buf, format="PNG")
    return vtag.Image(text="", png=buf.getvalue())


def _asks(monkeypatch, answers):
    sent = []

    def fake(images, timeout, *, recipe, runs):
        sent.append(len(images))
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(embeddings, "_embed_texts", fake)
    return sent


def test_a_refused_figures_group_makes_room_and_is_asked_once_more(monkeypatch, image):
    refused = embeddings.EndpointNoRoom("no room", 500)
    sent = _asks(monkeypatch, [refused, [[1.0, 0.0]]])
    made = []
    monkeypatch.setattr(model_evict, "question_models", lambda: [("http://localai:8080", "chat")])
    monkeypatch.setattr(model_evict, "room_for_refused", lambda server, model, protect=(): (
        made.append((server, model, list(protect))) or SimpleNamespace(fits=True)))
    assert embeddings.embed_figures([image], recipe=RECIPE) == [[1.0, 0.0]]
    assert sent == [1, 1]
    assert made == [("http://localai:8080", "nemotron-figures", [("http://localai:8080", "chat")])]


def test_no_room_made_the_refusal_stands_and_nothing_is_asked_again(monkeypatch, image):
    sent = _asks(monkeypatch, [embeddings.EndpointNoRoom("no room", 500)])
    monkeypatch.setattr(model_evict, "question_models", lambda: [])
    monkeypatch.setattr(model_evict, "room_for_refused",
                        lambda server, model, protect=(): SimpleNamespace(fits=False))
    with pytest.raises(embeddings.EndpointNoRoom):
        embeddings.embed_figures([image], recipe=RECIPE)
    assert sent == [1]


def test_a_second_refusal_is_not_asked_a_third_time(monkeypatch, image):
    sent = _asks(monkeypatch, [embeddings.EndpointNoRoom("a", 500), embeddings.EndpointNoRoom("b", 500)])
    monkeypatch.setattr(model_evict, "question_models", lambda: [])
    monkeypatch.setattr(model_evict, "room_for_refused",
                        lambda server, model, protect=(): SimpleNamespace(fits=True))
    with pytest.raises(embeddings.EndpointNoRoom):
        embeddings.embed_figures([image], recipe=RECIPE)
    assert sent == [1, 1]
