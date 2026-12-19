"""The describer's STREAMED reading (app/hold/describer.py `read_stream`): the
read stage's R1 closes a figure's stream for a person's question, and the text
is the stream's pieces, byte for byte (docs/notes/step-read-stage.md §1)."""
from __future__ import annotations

import contextlib
import threading
import time

import pytest

from app.hold import describer as dsc
from tests.hold.test_codex_step import _step
from tests.hold.test_read_run import SSE

PREP = dsc.Prepared(encoded=b"png", input_sha256="0" * 64, size=(1, 1))


def _describer(stream):
    return dsc.Describer("http://m", "describer", _step()["step_of"]["method"],
                         post=lambda *a, **k: None, stream=stream)


def _one(resp, opened=None):
    @contextlib.contextmanager
    def stream(url, body, timeout):
        assert url == "http://m/v1/chat/completions" and body["stream"] is True
        if opened is not None:
            opened.append(body)
        r = resp() if callable(resp) else resp
        yield r
    return stream


def test_the_streamed_text_is_the_pieces_joined_and_the_unstreamed_body_otherwise():
    sent = []
    r = _describer(_one(SSE("A bronze figure of a horse."), sent)).read_stream(PREP, lambda: False)
    assert r.text == "A bronze figure of a horse." and r.unread is None and not r.cut
    body = dict(sent[0])
    body.pop("stream")
    want = _describer(None).body(PREP)
    want.pop("stream")
    assert body == want, "the same request as the gate's unstreamed one, streamed"


def test_a_reading_cut_at_the_limit_says_so():
    r = _describer(_one(SSE("half a sent", finish="length"))).read_stream(PREP, lambda: False)
    assert r.cut and r.text == "half a sent"


def test_an_empty_stream_is_unread_empty():
    r = _describer(_one(SSE(""))).read_stream(PREP, lambda: False)
    assert r.unread == "empty"


def test_a_question_before_the_figure_is_sent_sends_nothing():
    opened = []
    with pytest.raises(dsc.ReadCancelled):
        _describer(_one(SSE("x"), opened)).read_stream(PREP, lambda: True)
    assert opened == []


def test_a_question_mid_stream_closes_it_and_writes_nothing():
    asked = {"q": False}

    def before(i, resp):
        if i == 2:
            asked["q"] = True
            time.sleep(0.3)                  # the watcher closes it meanwhile
    resp = SSE("one two three four five six", pieces=6, before=before)
    with pytest.raises(dsc.ReadCancelled):
        _describer(_one(resp)).read_stream(PREP, lambda: asked["q"], poll_s=0.01)
    assert resp.closed, "the answer's stream is closed: the model server sees its client go"


def test_a_question_before_the_first_token_closes_the_waiting_stream():
    """The image's prompt is processed before any chunk: a blocked read is
    woken by the close."""
    gate = threading.Event()

    class Slow(SSE):
        def close(self):
            super().close()
            gate.set()

        def iter_lines(self):
            gate.wait(5)                     # nothing arrives until the close
            if self.closed:
                raise RuntimeError("closed under the reader")
            yield from super().iter_lines()
    t0 = time.monotonic()
    with pytest.raises(dsc.ReadCancelled):
        _describer(_one(Slow("late"))).read_stream(PREP, lambda: time.monotonic() - t0 > 0.05,
                                                   poll_s=0.01)
    assert time.monotonic() - t0 < 2


def test_no_room_on_device_makes_room_once_and_asks_again(monkeypatch):
    from types import SimpleNamespace

    from app.engines import model_evict
    refused = SSE('{"error": {"type": "no_room_on_device"}}', status=503)
    answers = iter([refused, SSE("read after room")])
    made = []
    monkeypatch.setattr(model_evict, "room_for_refused",
                        lambda server, model, protect=(): made.append(model) or SimpleNamespace(fits=True))
    monkeypatch.setattr(model_evict, "question_models", list)
    r = _describer(_one(lambda: next(answers))).read_stream(PREP, lambda: False)
    assert r.text == "read after room" and made == ["describer"]


def test_a_refusal_answer_and_a_broken_stream_defer():
    with pytest.raises(dsc.DescribeError, match="HTTP 500"):
        _describer(_one(SSE("boom", status=500))).read_stream(PREP, lambda: False)

    class Cut(SSE):
        def __init__(self):
            super().__init__("no end")
            self._lines = self._lines[:1]
    with pytest.raises(dsc.DescribeError, match="before its last chunk"):
        _describer(_one(Cut())).read_stream(PREP, lambda: False)


def test_an_error_chunk_defers():
    class Err(SSE):
        def __init__(self):
            super().__init__("x")
            self._lines = ['data: {"error": {"message": "the slot died"}}']
    with pytest.raises(dsc.DescribeError, match="the slot died"):
        _describer(_one(Err())).read_stream(PREP, lambda: False)
