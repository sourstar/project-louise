"""A figures load warms with a figure (München, 2026-12-17): the cold-start
warm of `vega-nemotron-3-embed-1b-figures` sent the pair ("warm", "warm") —
every item not a text was taken for a pair — and failed HTTP 500 each time,
while the figures themselves embedded."""
import io
import json
from types import SimpleNamespace

from PIL import Image as PILImage

from app.engines import embeddings, httpc, model_load
from app.vega import client as vclient
from app.vega import tag as vtag


def _png() -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", (28, 28), (200, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


def _forms(body: dict) -> list[str]:
    """Each tagged input's form, its random id aside."""
    return [json.loads(x.split("\x1e", 2)[2])["form"] for x in body["input"]]


def _warm_sent(monkeypatch, batch):
    sent: list[dict] = []
    monkeypatch.setattr(model_load, "ensure_loaded", lambda url, model, warm, **kw: warm(5.0))
    monkeypatch.setattr(httpc, "post", lambda url, json=None, **kw: sent.append(json) or SimpleNamespace(
        status_code=200))
    recipe = SimpleNamespace(api=embeddings.VEGA, url="http://localai:8080", model="vega-figures")
    embeddings._warm_first(batch, recipe, {})
    return sent


def test_a_figure_batch_warms_with_its_first_figure_never_a_pair(monkeypatch):
    img = vtag.Image(text="passage: ", png=_png())
    sent = _warm_sent(monkeypatch, [img, vtag.Image(text="passage: ", png=_png())])
    assert len(sent) == 1 and len(sent[0]["input"]) == 1
    assert _forms(sent[0]) == _forms({"input": list(vclient.tag_batch([img]).inputs)})
    assert _forms(sent[0]) != _forms({"input": list(vclient.tag_batch([("warm", "warm")]).inputs)})


def test_a_text_batch_and_a_pair_batch_warm_as_before(monkeypatch):
    assert _forms(_warm_sent(monkeypatch, ["a text"])[0]) == ["text"]
    assert _forms(_warm_sent(monkeypatch, [("q", "d")])[0]) == _forms(
        {"input": list(vclient.tag_batch([("warm", "warm")]).inputs)})
