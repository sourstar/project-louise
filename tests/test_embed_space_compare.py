"""tools/measure/embed_space_compare.py: two encoders' vectors of the same
texts, compared (Nemotron-3 against 3.5-Embed on the card)."""
from __future__ import annotations

import base64
import json
import struct

from app.vega import tag as vtag
from tools.measure import embed_space_compare as esc


class Answer:
    def __init__(self, status, body):
        self.status_code, self.content = status, json.dumps(body).encode()
        self.text = self.content.decode()


def backend(vector_of, *, drift=None):
    """A fake LocalAI: model -> text -> float list; `drift` = (model, text)
    answers differently the second time."""
    log = {"sent": [], "count": {}}

    def post(url, json, timeout):
        assert url == "http://localai:8080/v1/embeddings" and json["encoding_format"] == "base64"
        (tagged,) = json["input"]
        _id, _form, content, _window = vtag.parse_window(tagged)
        key = (json["model"], content)
        log["sent"].append(key)
        log["count"][key] = log["count"].get(key, 0) + 1
        v = list(vector_of(json["model"], content))
        if drift == key and log["count"][key] == 2:
            v[0] += 1e-3
        raw = struct.pack(f"<{len(v)}f", *v)
        return Answer(200, {"data": [{"index": 0, "embedding": base64.b64encode(raw).decode()}]})
    return post, log


ROWS = [{"lang": "en", "query": "whale", "passage": "the whale is white", "cpu_cos_passage": 0.99999,
         "cpu_cos_query": 0.99998},
        {"lang": "it", "query": "nave", "passage": "la nave era lontana", "cpu_cos_passage": 0.99999,
         "cpu_cos_query": 0.99999},
        {"lang": "de", "query": "Wald", "passage": "der Wald ist dunkel", "cpu_cos_passage": 0.99999,
         "cpu_cos_query": 0.99999}]
def topic(content: str) -> int:
    low = content.lower()
    return next(i for i, word in enumerate(("whale", "nave", "wald")) if word in low)


def model_vector(model: str, content: str) -> list[float]:
    """A query and its passage point the same way; B is A slightly turned."""
    v = [0.1, 0.1, 0.1, 0.1]
    v[topic(content)] = 1.0
    if content.startswith("passage: "):
        v[3] = 0.3
    if model == "B":
        v[3] += 0.01
    return v


def test_the_same_model_twice_is_one_space():
    post, log = backend(lambda m, c: model_vector("A", c))
    out = esc.measure(ROWS, url="http://localai:8080/", a="A", b="B", post=post, sleep=lambda s: None)
    assert all(abs(c - 1) < 1e-6 for c in out["cos_passages"] + out["cos_queries"])
    assert out["score_gap_b_on_a_vs_a_max"] < 1e-6 and out["score_gap_b_vs_a_max"] < 1e-6
    assert out["top1"] == {"a_on_a": 3, "b_on_b": 3, "b_on_a": 3}
    assert out["same_full_order_as_a"] == {"b_on_b": 3, "b_on_a": 3}
    assert out["a_differ"] == [] and out["b_differ"] == []
    # every text alone, with its prompt, twice per model
    sent = {c for _m, c in log["sent"]}
    assert sent == {"query: " + r["query"] for r in ROWS} | {"passage: " + r["passage"] for r in ROWS}
    assert len(log["sent"]) == 2 * 2 * 2 * len(ROWS)


def test_a_turned_model_is_measured_close_but_not_equal():
    post, _log = backend(model_vector)
    out = esc.measure(ROWS, url="http://localai:8080", a="A", b="B", post=post, sleep=lambda s: None)
    assert all(0.999 < c < 1 for c in out["cos_passages"])
    assert 0 < out["score_gap_b_on_a_vs_a_max"] < 0.01
    assert out["top1"]["b_on_a"] == 3 and out["same_top1_as_a"] == {"b_on_b": 3, "b_on_a": 3}
    text = esc.report(out)
    assert "cosine A vs B, passages" in text and "CPU min 0.9999900" in text
    assert "own bytes in both passes" in text


def test_a_model_that_does_not_give_back_its_own_bytes_is_named():
    post, _log = backend(model_vector, drift=("B", "passage: la nave era lontana"))
    out = esc.measure(ROWS, url="http://localai:8080", a="A", b="B", post=post, sleep=lambda s: None)
    assert out["a_differ"] == [] and out["b_differ"] == [len(ROWS) + 1]
    assert "B: NOT REPRODUCIBLE: [4]" in esc.report(out)


def test_the_shipped_texts_are_eight_languages_three_each_with_the_cpu_cosines():
    rows = esc.load_rows(esc.TEXTS)
    assert len(rows) == 24
    langs = [r["lang"] for r in rows]
    assert sorted(set(langs)) == ["de", "en", "es", "fi", "fr", "it", "nl", "pt"]
    assert all(langs.count(lang) == 3 for lang in set(langs))
    for r in rows:
        assert r["query"] and r["query"] in r["passage"]
        assert 0.99997 < r["cpu_cos_passage"] <= 1 and 0.99997 < r["cpu_cos_query"] <= 1
