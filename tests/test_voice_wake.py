"""Hands-free, the node's side (docs/notes/hands-free-voice.md step 1;
operator, 2026-11-27: 1A, 2A, 3): the name on the text, the commands,
continuation, the echo guard, and the privacy and activity rules of
POST /ask/voice/heard."""
from __future__ import annotations

import io
import json
import wave

import pytest
from fastapi.testclient import TestClient

from app.ask import transcribe, voice_wake
from app.ask.voice_wake import heard


@pytest.mark.parametrize("text", ["Philippe, chi era Garibaldi?", "philip chi era Garibaldi?",
                                  "Filippo: chi era Garibaldi?", "Felipe chi era Garibaldi",
                                  "Hey Philippe, chi era Garibaldi?", "PHILIPPÉ chi era Garibaldi?"])
def test_the_name_in_its_written_forms_addresses_the_question(text):
    h = heard(text)
    assert h.addressed and h.command is None and h.text.startswith("chi era Garibaldi")


@pytest.mark.parametrize("text,cmd", [
    ("Philippe, wait", "wait"), ("Philippe hold on", "wait"), ("Philippe aspetta!", "wait"),
    ("Philippe, attends.", "wait"), ("Philippe un momento", "wait"),
    ("Philippe, go on", "resume"), ("Philippe continua", "resume"), ("Philippe vas-y", "resume"),
    ("Philippe, stop!", "stop"), ("Philippe basta", "stop"), ("Philippe arrête", "stop"),
    ("Philippe", "listen"), ("Philippe...", "listen"),
])
def test_the_commands_after_the_name(text, cmd):
    h = heard(text)
    assert h.addressed and h.command == cmd and h.text is None


def test_what_is_not_addressed_is_dropped_with_no_text():
    for t in ("chi era Garibaldi?", "the radio says the traffic is heavy", "Garibaldi Philippe"):
        h = heard(t)
        assert not h.addressed and h.text is None and h.dropped == "not addressed"
    assert heard("").dropped == "nothing said"


def test_continuation_takes_an_utterance_without_the_name():
    assert heard("e suo fratello?", follow=True).text == "e suo fratello?"
    assert heard("stop", follow=True).command == "stop"


def test_the_node_s_own_voice_is_dropped_whatever_it_starts_with():
    said = "Philippe Garibaldi was born in Nice in 1807. He led the expedition of the Thousand."
    assert heard("He led the expedition of the Thousand", said=said).dropped == "echo"
    assert heard("Philippe Garibaldi was born in Nice in 1807", said=said).dropped == "echo"
    assert heard("Philippe, stop", said=said).command == "stop", "a short command is never an echo"
    assert heard("Philippe, what about his brother?", said=said).text == "what about his brother?"


def test_another_name_set_by_the_node():
    assert heard("Louise, chi era Garibaldi?", name="Louise").text == "chi era Garibaldi?"
    assert not heard("Philippe, chi era Garibaldi?", name="Louise").addressed


# ---- the route --------------------------------------------------------------------------

def _wav(seconds=1.0) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x01\x00" * int(16000 * seconds))
    return b.getvalue()


@pytest.fixture
def route(isolated_config, monkeypatch):
    from app.surfaces.api import app
    from app.rage import dispatch
    said = {"text": "", "status": 200, "claims": 0}

    def fake(audio, filename, ctype, fields, url=None, deadline_s=None):
        said["timeout_s"] = deadline_s
        if said.get("gate") is not None:
            said["gate"].wait(10)
        return transcribe.Answer(said["status"], json.dumps({"text": said["text"]}).encode(), "application/json",
                                 "trimmed: 0.9 s of speech kept of 1.0 s", (("vad", 30.0), ("stt", 410.0)))
    monkeypatch.setattr(transcribe, "transcribe", fake)
    real = dispatch.question

    def counted(*a, **kw):
        said["claims"] += 1
        return real(*a, **kw)
    monkeypatch.setattr(dispatch, "question", counted)
    from tests.test_web_pages import _patch_hash
    _patch_hash(monkeypatch)
    return TestClient(app), said


def _post(c, **fields):
    return c.post("/ask/voice/heard", files={"file": ("u.wav", _wav(), "audio/wav")}, data=fields)


def test_the_route_answers_addressed_and_keeps_the_question_open(route, capsys):
    c, said = route
    said["text"] = "Philippe, chi era Garibaldi?"
    got = _post(c, language="it").json()
    assert got == {"addressed": True, "command": None, "text": "chi era Garibaldi?"}
    assert said["claims"] == 1
    line = [ln for ln in capsys.readouterr().out.splitlines() if "[voice] heard" in ln][-1]
    assert "1.0 s, vad trimmed, stt 0.41 s: addressed (question)" in line


def test_an_unaddressed_utterance_is_never_returned_logged_or_activity(route, capsys):
    c, said = route
    said["text"] = "the secret code is 4471 and my bank is Fineco"
    got = _post(c).json()
    assert got == {"addressed": False, "command": None, "text": None, "dropped": "not addressed"}
    assert said["claims"] == 0, "an open microphone is not activity"
    out = capsys.readouterr()
    assert "4471" not in out.out + out.err and "Fineco" not in out.out + out.err
    assert "dropped (not addressed)" in out.out


def test_a_failed_transcription_is_logged_by_its_length_and_outcome_only(route, capsys):
    c, said = route
    said["status"], said["text"] = 502, "Fineco"
    r = _post(c)
    assert r.status_code == 502
    out = capsys.readouterr()
    assert "[voice] heard 1.0 s" in out.out and "failed (HTTP 502)" in out.out and "Fineco" not in out.out + out.err


def test_the_echo_and_the_continuation_reach_the_route(route):
    c, said = route
    said["text"] = "He led the expedition of the Thousand"
    assert _post(c, said="He led the expedition of the Thousand.").json()["dropped"] == "echo"
    said["text"] = "e suo fratello?"
    assert _post(c, follow="1").json()["text"] == "e suo fratello?"


def test_the_name_is_the_node_s_and_the_command_line_sets_it(isolated_config):
    from app.surfaces import louise
    from app.store import platform_config
    from app.store.platform_config import SPEECH_KEYS
    assert "wake_name" in SPEECH_KEYS and platform_config.SpeechConfig().wake_name is None
    a = louise.build_parser().parse_args(["node", "speech", "set", "--name", "Louise"])
    assert a.wake_name == "Louise"
    assert voice_wake.forms_of(None) == voice_wake.FORMS["philippe"]


@pytest.mark.parametrize("text,said,cmd", [
    ("Philip, go on.", "Philip the Second would go on to rule Spain.", "resume"),
    ("Philippe, stop it", "Louis Philippe tried to stop it.", "stop"),
    ("Okay Philippe, wait a moment.", "Okay, so wait: a moment of history.", "wait"),
])
def test_the_name_and_a_command_are_never_taken_for_an_echo(text, said, cmd):
    """Architecture's read of 535b2f68, 2: each of these was dropped as an echo."""
    assert heard(text, said=said).command == cmd


def test_an_utterance_is_no_question_for_the_idle_clock_unless_addressed(route):
    """Architecture's read of 535b2f68, 4: a radio near the phone kept the web
    from ever trimming."""
    from app.engines import idle_trim
    assert not idle_trim.is_question("/ask/voice/heard") and idle_trim.is_question("/ask/query")
    c, said = route
    idle_trim._last = 0.0
    said["text"] = "the radio talks about the weather"
    _post(c)
    assert idle_trim._last == 0.0, "dropped: the web stays idle"
    said["text"] = "Philippe, chi era Garibaldi?"
    _post(c)
    assert idle_trim._last > 0.0, "addressed: a question"


def test_an_upload_over_the_bound_is_refused_before_the_form_is_read(route):
    c, _ = route
    r = c.post("/ask/voice/heard", content=b"x" * 10, headers={
        "content-type": "multipart/form-data; boundary=b", "content-length": str(64 * 1024 * 1024)})
    assert r.status_code == 413



def test_a_true_echo_name_included_is_dropped_and_the_same_words_out_of_order_are_taken():
    """The operator's default: a contiguous run of the reading, name included."""
    said = "As the king said: Philippe, stop the army at the river."
    assert heard("Philippe, stop the army", said=said).dropped == "echo", "the node reading it aloud"
    assert heard("Philippe, stop", said=said).command == "stop", "two words: never an echo (ECHO_MIN_WORDS)"
    assert heard("stop, Philippe", said=said).dropped == "not addressed"
    assert heard("Philippe stop", said="Philippe went home. Stop the army.").command == "stop", "not unbroken"
    assert heard("Philippe, please stop", said=said).command is None and \
        heard("Philippe, please stop", said=said).addressed, "a word not read: taken"



def test_one_clip_a_reader_is_written_down_at_a_time_and_the_others_answer_429(route):
    """Architecture's read of 394fbc0e, A: a hung STT, a clip a second."""
    import threading
    c, said = route
    said["text"], said["gate"] = "Philippe, chi era Garibaldi?", threading.Event()
    first = {}
    t = threading.Thread(target=lambda: first.update(r=_post(c)))
    t.start()
    import time
    for _ in range(100):
        from app.surfaces import web
        if web._heard_busy:
            break
        time.sleep(0.02)
    others = [_post(c).status_code for _ in range(3)]
    said["gate"].set()
    t.join(10)
    assert others == [429, 429, 429] and first["r"].status_code == 200
    assert said["timeout_s"] == 12.0, "one deadline, under the page's 15 s"
    said["gate"] = None
    assert _post(c).status_code == 200, "free again once it ended"


def test_a_clip_without_content_length_is_refused_before_it_is_parsed(route):
    c, _ = route

    def chunks():
        yield b"x" * 1024
    r = c.post("/ask/voice/heard", content=chunks(), headers={"content-type": "multipart/form-data; boundary=b"})
    assert r.status_code == 411



@pytest.mark.parametrize("text,said,follow,want", [
    ("Philippe.", "Louis Philippe abdicated in 1848.", False, "listen"),
    ("Stop.", "Nothing could stop the advance of the army.", True, "stop"),
])
def test_one_word_is_never_an_echo(text, said, follow, want):
    """Architecture's read of 3e13830d, 1."""
    assert heard(text, said=said, follow=follow).command == want


def test_readers_without_an_account_each_have_their_page_s_slot_under_a_cap(route, monkeypatch):
    """Architecture's read of 3e13830d, 3: two phones in one house."""
    from app.surfaces import web
    c, said = route
    said["text"] = "Philippe, chi era Garibaldi?"
    monkeypatch.setattr(web, "_relay_owner", lambda request: "nobody")
    with web._heard_lock:
        web._heard_busy.add("page:phone-a")
    try:
        assert _post(c, page="phone-b").status_code == 200, "another page: its own slot"
        assert _post(c, page="phone-a").status_code == 429, "the same page: one at a time"
        with web._heard_lock:
            web._heard_busy.update({"page:p1", "page:p2", "page:p3"})
        assert _post(c, page="phone-c").status_code == 429, "at most HEARD_PAGES_MAX pages at once"
    finally:
        with web._heard_lock:
            web._heard_busy.clear()


# ---- the reader's own name (operator, 2026-11-27: "the activation name can be customized") --

@pytest.mark.parametrize("name,ok", [("Louise", True), ("Hey Jarvis", True), ("D'Artagnan", True),
                                     ("Jean-Luc", True), ("Ana María", True),
                                     ("", False), ("R2D2", False), ("a, b", False), ("one two three four", False),
                                     ("x" * 33, False)])
def test_a_name_is_one_to_three_words_of_letters(name, ok):
    if ok:
        assert voice_wake.valid_name(name) == name
    else:
        with pytest.raises(voice_wake.NameError_):
            voice_wake.valid_name(name)


def test_a_name_of_two_words_is_matched_whole():
    assert heard("Hey Jarvis, chi era Garibaldi?", name="Hey Jarvis").text == "chi era Garibaldi?"
    assert not heard("Jarvis, chi era Garibaldi?", name="Hey Jarvis").addressed
    assert voice_wake.mentions("and then Louis Philippe abdicated", None)
    assert not voice_wake.mentions("and then Louis abdicated", None)


def test_the_account_keeps_its_name_and_the_clip_is_matched_on_it(route, monkeypatch):
    from app.ask import users
    from app.surfaces import web
    c, said = route
    kept = {}
    monkeypatch.setattr(users, "set_wake_name", lambda acct, n: kept.update({acct: n}))
    monkeypatch.setattr(users, "wake_name_of", lambda acct: kept.get(acct) if acct else None)
    monkeypatch.setattr(web.auth, "account", lambda v: "augusto")
    assert c.post("/ask/voice/name", json={"name": "Louise"}).json() == {"wake_name": "Louise"}
    assert c.get("/ask/voice/name").json() == {"wake_name": "Louise", "forms": ["louise"], "mine": True}
    said["text"] = "Louise, chi era Garibaldi?"
    assert _post(c).json()["text"] == "chi era Garibaldi?"
    said["text"] = "Philippe, chi era Garibaldi?"
    assert not _post(c).json()["addressed"], "the account's name, not the node's"
    assert c.post("/ask/voice/name", json={"name": "R2D2"}).status_code == 400


def test_without_an_account_the_browser_s_name_is_used_and_the_node_s_otherwise(route, monkeypatch):
    from app.surfaces import web
    c, said = route
    monkeypatch.setattr(web.auth, "account", lambda v: None)
    assert c.post("/ask/voice/name", json={"name": "Louise"}).status_code == 409, "the browser keeps it"
    said["text"] = "Louise, chi era Garibaldi?"
    assert _post(c, name="Louise").json()["text"] == "chi era Garibaldi?"
    assert not _post(c).json()["addressed"], "no name sent: the node's (Philippe)"
    assert c.get("/ask/voice/name", params={"asked": "Louise"}).json()["wake_name"] == "Louise"
    assert c.get("/ask/voice/name").json()["forms"] == list(voice_wake.FORMS["philippe"])


def test_users_toml_keeps_the_name(isolated_config, tmp_path, monkeypatch):
    from app.ask import users
    u = users.User(name="a", role="user", token_sha256="0" * 64, created="2026-11-27T00:00:00Z", wake_name="Louise")
    assert users._parse(users._dump([u]))[0].wake_name == "Louise"
    assert users._parse(users._dump([users.User(name="b", role="user", token_sha256="0" * 64,
                                                created="2026-11-27T00:00:00Z")]))[0].wake_name is None


# ---- a suggested follow-up picked by its number (§10.2, Decision 6) ----------

@pytest.mark.parametrize("said, n", [
    ("Philippe, la seconda", 2), ("Philippe, numero due", 2), ("Philippe, the second one", 2),
    ("Philippe, la deuxième", 2), ("Philippe, die zweite", 2), ("Philippe, la segunda", 2),
    ("Philippe, uno", 1), ("Philippe, the first", 1), ("Philippe, la première", 1), ("Philippe, eins", 1),
    ("Philippe, tre", 3), ("Philippe, die dritte", 3), ("Philippe, la tercera", 3)])
def test_a_suggestion_is_picked_by_its_number_in_five_languages(said, n):
    assert heard(said, choices=3).as_dict() == {"addressed": True, "command": "pick", "text": None, "pick": n}


def test_a_number_is_a_pick_only_while_that_many_show():
    assert heard("Philippe, la seconda", choices=0).text == "la seconda", "none showing: a question"
    assert heard("Philippe, la terza", choices=2).text == "la terza", "two showing: the third is no pick"
    assert heard("la seconda", follow=True, choices=2).pick == 2, "in the continuation window, no name"
    assert heard("la seconda", choices=2).addressed is False, "nor without the name outside it"
    assert heard("Philippe, la seconda guerra mondiale", choices=3).text == "la seconda guerra mondiale"


def test_the_route_reads_how_many_show(route):
    c, said = route
    said["text"] = "Philippe, la seconda"
    assert _post(c, choices="2").json() == {"addressed": True, "command": "pick", "text": None, "pick": 2}
    assert _post(c).json()["text"] == "la seconda", "the page says none show: a question"
    assert _post(c, choices="many").json()["text"] == "la seconda", "an unreadable count is none"
