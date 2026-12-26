"""The translator loaded as a person starts a question (operator, 2026-12-12:
"When a user starts typing a query, or recording an audio for a query, I
would like to preload MADLAD to be ready for the translation"): the page's
first keystroke and the microphone's tap say so (`POST /ask/active?starting=`),
the node takes the question's claim, pins the speech models for a clip on
its way, and loads the translator on a thread — one at a time, held back
where the node's mode preloads nothing, never failing anything."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.store import config
from app.ask import speech, transcribe, warmup
from app.engines import translate

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ahead(monkeypatch):
    """`translator_ahead` with a translator set, the mode preloading, and a
    `translate.warm` the test releases."""
    monkeypatch.delenv("LOUISE_WARMUP", raising=False)
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "madlad")
    monkeypatch.setattr(config, "TRANSLATE_URL", "http://localai:8080")
    monkeypatch.setattr(warmup, "held_by_the_mode", lambda: None)
    monkeypatch.setattr(warmup, "_ahead_running", False)
    gate, done, calls, lines = threading.Event(), threading.Event(), [], []
    result: dict = {"waited": 7.5}

    def warm():
        calls.append(1)
        gate.wait(5)
        if isinstance(result["waited"], Exception):
            raise result["waited"]
        return result["waited"]
    monkeypatch.setattr(translate, "warm", warm)
    monkeypatch.setattr(translate, "warm_request", lambda bound: calls.append(("touch", bound)))
    monkeypatch.setattr(warmup, "_log", lambda msg: (lines.append(msg), done.set()))
    return gate, done, calls, lines, result


def test_one_load_at_a_time_and_its_line_says_how_long(ahead):
    gate, done, calls, lines, _ = ahead
    assert warmup.translator_ahead("typing") == "started"
    assert warmup.translator_ahead("typing") == "in flight", "a second tab or tap joins the load in flight"
    gate.set()
    assert done.wait(5)
    assert calls == [1], "a load just made needs no second request"
    assert lines[0].startswith("madlad: ready after ") and lines[0].endswith("(ahead of a question: typing)")
    # once it ended, the next question's start asks again (the runner says whether it is loaded)
    _wait(lambda: not warmup._ahead_running)
    done.clear()
    assert warmup.translator_ahead("microphone opened") == "started" and done.wait(5)


def test_a_loaded_translator_is_brought_to_the_card_and_a_failed_load_fails_nothing(ahead):
    """München, 2026-12-12: loaded is not on the card — MADLAD at 3.5 GiB
    VRAM / 4.2 GiB GTT, "no load to wait for", and the search paid the
    page-in. A loaded translator gets one minimal request, which brings its
    weights back to the card."""
    gate, done, calls, lines, result = ahead
    gate.set()
    result["waited"] = None
    assert warmup.translator_ahead("typing") == "started" and done.wait(5)
    assert calls == [1, ("touch", warmup.PAGE_IN_BOUND_S)]
    assert "loaded; one request brought it to the card in" in lines[-1]
    _wait(lambda: not warmup._ahead_running)
    done.clear()
    result["waited"] = TimeoutError("load bound")
    assert warmup.translator_ahead("typing") == "started" and done.wait(5)
    assert "not warmed ahead of a question (typing): TimeoutError: load bound" in lines[-1]
    _wait(lambda: not warmup._ahead_running)
    assert warmup.translator_ahead("typing") == "started", "a failure does not leave it stuck"


def test_nothing_is_loaded_where_the_mode_holds_it_back_or_there_is_no_translator(ahead, monkeypatch):
    _gate, _done, calls, _lines, _ = ahead
    monkeypatch.setattr(warmup, "held_by_the_mode", lambda: "the node is paused")
    assert warmup.translator_ahead("typing") == "held: the node is paused"
    monkeypatch.setattr(warmup, "held_by_the_mode", lambda: None)
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "")
    assert warmup.translator_ahead("typing") == "no translator"
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "madlad")
    monkeypatch.setenv("LOUISE_WARMUP", "0")
    assert warmup.translator_ahead("typing") == "off"
    assert calls == []


# ---- the speech models keep their place while the clip is on its way --------

def test_the_microphone_pins_its_models_ahead_and_a_question_takes_them(monkeypatch):
    pins = []
    monkeypatch.setattr(speech.model_pins, "hold", lambda url, model, holder: pins.append(("hold", model, holder)))
    monkeypatch.setattr(speech.model_pins, "release", lambda holder: pins.append(("release", holder)))
    monkeypatch.setattr(speech.model_pins, "node_event", lambda *a, **k: None)
    monkeypatch.setattr(speech, "IDLE_S", 30.0)
    node = type("N", (), {"vad_model": "silero", "stt_model": "parakeet"})()
    monkeypatch.setattr(transcribe.voice, "settings", lambda: node)
    monkeypatch.setattr(transcribe.voice, "server", lambda: "http://localai:8080/")
    try:
        assert transcribe.expect_clip() == ["silero", "parakeet"]
        assert pins == [("hold", "silero", transcribe.HOLDER), ("hold", "parakeet", transcribe.HOLDER)]
        assert transcribe.HOLDER in speech._timers, "released IDLE_S later unless the clip re-arms it"
        # no call in flight: a question that starts takes them (`release_idle`)
        assert transcribe.HOLDER in speech.release_idle()
        assert ("release", transcribe.HOLDER) in pins
    finally:
        t = speech._timers.pop(transcribe.HOLDER, None)
        if t is not None:
            t.cancel()


def test_a_node_with_no_speech_models_pins_nothing(monkeypatch):
    monkeypatch.setattr(transcribe.voice, "settings", lambda: type("N", (), {"vad_model": "", "stt_model": ""})())
    monkeypatch.setattr(speech.model_pins, "hold", lambda *a: pytest.fail("nothing to pin"))
    assert transcribe.expect_clip() == []


# ---- the route --------------------------------------------------------------

def test_the_route_claims_pins_then_loads_and_the_plain_ping_is_unchanged(isolated_config, monkeypatch):
    from app.surfaces.api import app
    from app.rage import dispatch
    steps = []

    @contextmanager
    def question(linger=None):
        steps.append("claim")
        yield
    monkeypatch.setattr(dispatch, "question", question)
    monkeypatch.setattr(transcribe, "expect_clip", lambda: steps.append("pin") or [])
    monkeypatch.setattr(warmup, "translator_ahead", lambda why: steps.append(("load", why)) or "started")
    c = TestClient(app)
    got = c.post("/ask/active?starting=typing")
    assert got.json() == {"linger_s": 300.0, "translator": "started"} and steps == ["claim", ("load", "typing")]
    steps.clear()
    got = c.post("/ask/active?starting=mic")
    assert steps == ["claim", "pin", ("load", "microphone opened")], "pinned before the load can take their place"
    steps.clear()
    for plain in ("/ask/active", "/ask/active?starting=whatever"):
        assert c.post(plain).json() == {"linger_s": 300.0}
    assert steps == ["claim", "claim"], "audio playing, or anything else: the ping as it was"
    # a pin that fails costs the pin, never the recording nor the load
    steps.clear()
    monkeypatch.setattr(transcribe, "expect_clip", lambda: 1 / 0)
    assert c.post("/ask/active?starting=mic").json()["translator"] == "started"
    assert steps == ["claim", ("load", "microphone opened")]


def test_the_page_says_when_a_question_starts():
    page = (ROOT / "app" / "templates" / "ask.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "voice.js").read_text(encoding="utf-8")
    assert "fetch('/ask/active?starting=typing'" in page and "AHEAD_EVERY_MS=60000" in page
    assert "fetch('/api/ask/active?starting=mic'" in js
    start = js[js.index("async function start()"):]
    assert "starting();" in start[:start.index("getUserMedia")], "the tap that opens the microphone says so"


def _wait(cond, timeout: float = 5.0) -> None:
    import time
    t = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < t, "timed out"
        time.sleep(0.01)


def test_a_hands_free_clip_heard_addressed_starts_the_load():
    """A hands-free clip is a question only once heard addressed (the
    route's audio path is driven by the browser tests): the load starts in
    that branch, never for a clip dropped as not addressed."""
    import inspect

    from app.surfaces import web
    src = inspect.getsource(web.ask_voice_heard)
    branch = src[src.index("if out.addressed:"):]
    branch = branch[:branch.index("answer = out.as_dict()")]
    assert 'warmup.translator_ahead("a spoken question heard")' in branch
    assert src.count("translator_ahead(") == 1
