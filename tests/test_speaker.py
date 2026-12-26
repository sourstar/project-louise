"""Speaker recognition, voice step 2 (docs/notes/speechbrain-stt-and-speaker-id.md
§3.3; operator, 2026-12-09: "Build step 2"): off until `[models] speaker`
names a model; the encoder client on LocalAI's /v1/voice/embed; the
voiceprint store in state/, 0600, never in an answer or a log; enrolment by
the reader's own token; deletion by the reader, the operator, with the
account and by the start-up sweep; identification beside the STT, never
delaying the transcript; and a name that changes the greeting, the voice
within the token's and the reader's own toggles — NEVER a role or access."""
from __future__ import annotations

import io
import json
import math
import os
import stat
import threading
import time
import wave

import pytest
from fastapi.testclient import TestClient

from app.store import config, platform_config
from app.ask import speaker, speaker_enrol, speech, transcribe, users, voiceprints

MODEL = "wespeaker-resnet34"
#: a vector component no log, answer or file but the voiceprint may hold
SENTINEL = 0.8137264
RATE = transcribe.RATE


# ---- helpers ----------------------------------------------------------------

def frames(seconds: float, value: int = 1200) -> bytes:
    return (value.to_bytes(2, "little", signed=True)) * int(RATE * seconds)


def wav(seconds: float, value: int = 1200) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(frames(seconds, value))
    return b.getvalue()


def unit(*v: float) -> tuple[float, ...]:
    n = math.sqrt(sum(x * x for x in v))
    return tuple(x / n for x in v)


class R:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data

    def json(self):
        if self._data is None:
            raise ValueError("not JSON")
        return self._data


def write_platform(model: str | None = MODEL, extra: str = "") -> None:
    p = platform_config.platform_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    text = (f'[models]\nspeaker = "{model}"\n' if model else "") + extra
    p.write_text(text, encoding="utf-8")
    # a fresh mtime and size, whatever the last test wrote
    os.utime(p, ns=(time.time_ns(), time.time_ns()))


def enrolled(name: str, vector: tuple[float, ...], encoder: str = MODEL) -> voiceprints.Voiceprint:
    vp = voiceprints.Voiceprint(name=name, encoder=encoder, dim=len(vector), vector=vector, clips=3,
                                seconds=24.0, enrolled_at="2026-12-09T20:00:00Z",
                                consent_at="2026-12-09T20:00:00Z", consent_sha256=speaker.consent_sha256())
    voiceprints.save(vp)
    return vp


@pytest.fixture
def encoder(isolated_config, monkeypatch):
    """The model server: `/v1/voice/embed` answers `state["vectors"]` in turn
    (the last one again once they run out), or `state["error"]`; a `gate`
    holds the answer. Every call recorded. Pins are not the server's."""
    state: dict = {"vectors": [unit(1, 0, 0, 0)], "calls": [], "gate": None, "error": None}

    def post(url, **kw):
        state["calls"].append((url, kw))
        if state["gate"] is not None:
            state["gate"].wait(10)
        if state["error"] is not None:
            raise state["error"]
        vec = state["vectors"].pop(0) if len(state["vectors"]) > 1 else state["vectors"][0]
        return R(data={"embedding": list(vec), "dim": len(vec), "model": "sha256:" + "0" * 64})
    monkeypatch.setattr(speaker.httpc, "post", post)
    monkeypatch.setattr(speech.model_pins, "hold", lambda url, model, holder: True)
    monkeypatch.setattr(speech.model_pins, "release", lambda holder: None)
    monkeypatch.setattr(speech, "IDLE_S", 0.05)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    from tests.test_web_pages import _patch_hash
    _patch_hash(monkeypatch)
    return state


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---- OFF UNTIL NAMED (architecture, 2026-12-09) ---------------------------------

def test_without_a_speaker_model_nothing_is_offered_called_or_logged(encoder, monkeypatch, capsys):
    """Until `[models] speaker` names a model the build does NOTHING: no
    Settings entry, the endpoints say so in plain words, no identification
    call and no score line — even with a voiceprint on disk."""
    write_platform(None, '[speech]\nstt_model = "stt-x"\n')
    _, token = users.add("anna")
    enrolled("anna", unit(1, 0, 0, 0))
    assert speaker.settings() is None and speaker.identification() is None
    c = TestClient(_app())
    page = c.get("/ask", headers=bearer(token)).text
    assert "voiceprint-choice" not in page and "voiceprint.js" not in page, "no Settings entry"
    got = c.get("/ask/voiceprint", headers=bearer(token)).json()
    assert got["available"] is False and "not set up on this node" in got["why"]
    r = c.post("/ask/voiceprint", headers=bearer(token), files=[("clip", ("a.wav", wav(8), "audio/wav"))],
               data={"consent": speaker.consent_sha256()})
    assert r.status_code == 409 and "not set up" in r.json()["detail"]
    said = _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?")
    assert "speaker" not in said and encoder["calls"] == [], "no identification call"
    assert "[voice] speaker" not in capsys.readouterr().out, "no score line"
    # deletion stays the reader's, set up or not
    assert c.delete("/ask/voiceprint", headers=bearer(token)).json()["forgotten"] is True


def test_the_speaker_model_and_its_bounds_are_read_from_the_platform_file(isolated_config):
    write_platform(MODEL)
    assert config.speaker_model() == MODEL
    s = speaker.settings()
    assert (s.model, s.threshold, s.margin, s.enrol_min) == (MODEL, 0.60, 0.10, 0.70), "provisional defaults"
    write_platform(MODEL, "[speaker]\nthreshold = 0.7\nmargin = 0.15\n")
    assert (speaker.settings().threshold, speaker.settings().margin) == (0.7, 0.15)
    for bad in ("[speaker]\nthreshold = 1.5\n", "[speaker]\nmargn = 0.1\n", '[speaker]\nmargin = "x"\n'):
        p = platform_config.platform_path()
        p.write_text(bad, encoding="utf-8")
        with pytest.raises(Exception):
            platform_config.load()


# ---- the encoder client ------------------------------------------------------------

def test_the_encoder_is_localai_voice_embed_and_louise_normalises_the_vector(encoder):
    write_platform(MODEL)
    encoder["vectors"] = [(3.0, 4.0, 0.0, 0.0)]
    got = speaker.embed(frames(2.0))
    assert got == pytest.approx([0.6, 0.8, 0.0, 0.0])
    url, kw = encoder["calls"][0]
    assert url.endswith("/v1/voice/embed")
    body = kw["json"]
    assert body["model"] == MODEL and body["audio"].startswith("data:audio/wav;base64,")
    import base64
    clip = base64.b64decode(body["audio"].split(",", 1)[1])
    assert transcribe.pcm16_mono_16k(clip) == frames(2.0), "the page's own WAV form"
    encoder["vectors"] = [(0.0, 0.0)]
    with pytest.raises(speaker.EmbedFailed):
        speaker.embed(frames(2.0))
    encoder["error"] = TimeoutError("slow")
    with pytest.raises(speaker.EmbedFailed, match="TimeoutError"):
        speaker.embed(frames(2.0))


def test_a_name_needs_the_threshold_and_the_margin_else_unknown():
    anna, bob = enrolled_free("anna", unit(1, 0, 0, 0)), enrolled_free("bob", unit(0, 1, 0, 0))
    d = speaker.decide(unit(0.9, 0.1, 0, 0), [anna, bob], 0.60, 0.10)
    assert d.name == "anna" and d.best[0] == "anna" and d.second[0] == "bob"
    assert speaker.decide(unit(1, 1, 0, 0), [anna, bob], 0.60, 0.10).why == "margin"
    assert speaker.decide(unit(0.5, 0, 0.866, 0), [anna, bob], 0.60, 0.10).why == "threshold"
    assert speaker.decide(unit(1, 0, 0, 0), [anna], 0.60, 0.10).name == "anna", "one enrolled: no second"
    assert speaker.decide(unit(1, 0, 0, 0), [], 0.60, 0.10).why == "none"


def enrolled_free(name, vector):
    return voiceprints.Voiceprint(name=name, encoder=MODEL, dim=len(vector), vector=vector)


# ---- the store ------------------------------------------------------------------

def test_a_voiceprint_is_a_0600_file_in_state_never_in_users_toml(isolated_config):
    users.add("anna")
    vp = enrolled("anna", unit(SENTINEL, 0.2, 0.3, 0.4))
    p = config.louise_root() / "state" / "voiceprints" / "anna.json"
    assert p.is_file() and stat.S_IMODE(p.stat().st_mode) == 0o600
    assert stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    d = json.loads(p.read_text())
    assert set(d) == {"name", "encoder", "dim", "vector", "clips", "seconds", "enrolled_at", "consent"}
    assert d["encoder"] == MODEL and d["consent"]["sha256"] == speaker.consent_sha256()
    assert not list(p.parent.glob(".*.tmp")), "written whole, renamed"
    assert "vector" not in users.path().read_text() and str(vp.vector[0])[:6] not in users.path().read_text()
    assert str(vp.vector[0])[:6] not in repr(vp), "never in a repr"
    st = voiceprints.status("anna", MODEL)
    assert st == {"enrolled": True, "enrolled_at": "2026-12-09T20:00:00Z", "again": False}
    assert voiceprints.status("anna", "another-encoder")["again"] is True
    with pytest.raises(voiceprints.VoiceprintError):
        voiceprints.path("../etc/passwd")


def test_remove_deletes_the_voiceprint_revoke_keeps_it(isolated_config):
    users.add("anna"); users.add("bob")
    enrolled("anna", unit(1, 0, 0, 0)); enrolled("bob", unit(0, 1, 0, 0))
    users.revoke("anna")
    assert voiceprints.exists("anna"), "revoke keeps it: a reissued token finds it"
    users.reissue("anna")
    assert voiceprints.load("anna") is not None
    users.remove("bob")
    assert not voiceprints.exists("bob"), "deleted with the account"


def test_the_start_up_sweep_deletes_orphans_and_never_on_an_unread_users_file(isolated_config, capsys):
    users.add("anna")
    enrolled("anna", unit(1, 0, 0, 0)); enrolled("gone", unit(0, 1, 0, 0))
    assert users.sweep_voiceprints() == ["gone"]
    assert voiceprints.names() == ["anna"]
    assert "voiceprint of gone deleted" in capsys.readouterr().out
    enrolled("ghost", unit(0, 1, 0, 0))
    raw = users.path().read_bytes()
    users.path().write_text("not [ toml", encoding="utf-8")
    assert users.sweep_voiceprints() == [] and voiceprints.exists("ghost"), "an unread file is not 'nobody'"
    users.path().unlink()
    assert users.sweep_voiceprints() == [] and voiceprints.exists("ghost"), "nor is a missing one"
    users.path().write_bytes(raw)
    with TestClient(_app()):                     # the web's start sweeps
        pass
    assert voiceprints.names() == ["anna"]


def test_the_command_line_shows_and_forgets_never_the_vector(isolated_config, capsys):
    from app.surfaces.louise import main as louise_main
    write_platform(MODEL)
    users.add("anna")
    vp = enrolled("anna", unit(SENTINEL, 0.1, 0.1, 0.1))
    assert louise_main(["user", "voiceprint", "anna"]) == 0
    out = capsys.readouterr().out
    assert "anna: a voiceprint made 2026-12-09T20:00:00Z with wespeaker-resnet34" in out
    assert str(vp.vector[0])[:6] not in out
    assert louise_main(["user", "voiceprint", "anna", "--forget"]) == 0
    assert "voiceprint deleted" in capsys.readouterr().out and not voiceprints.exists("anna")
    assert louise_main(["user", "voiceprint", "anna"]) == 0
    assert "anna: no voiceprint" in capsys.readouterr().out


# ---- enrolment ---------------------------------------------------------------------

def _enrol(c, token, clips, consent=None):
    return c.post("/ask/voiceprint", headers=bearer(token),
                  files=[("clip", (f"c{i}.wav", a, "audio/wav")) for i, a in enumerate(clips)],
                  data={"consent": consent if consent is not None else speaker.consent_sha256()})


def test_a_reader_enrols_with_their_own_token_and_gets_no_vector_back(encoder, capsys):
    write_platform(MODEL)
    _, token = users.add("anna")
    encoder["vectors"] = [unit(SENTINEL, 0.1, 0, 0), unit(SENTINEL, 0.12, 0.01, 0), unit(SENTINEL, 0.09, 0, 0.02)]
    c = TestClient(_app())
    g = c.get("/ask/voiceprint", headers=bearer(token)).json()
    assert g["available"] and g["account"] and not g["enrolled"]
    assert g["consent"] == speaker.CONSENT_TEXT and g["consent_sha256"] == speaker.consent_sha256()
    r = _enrol(c, token, [wav(8), wav(8), wav(8)])
    assert r.status_code == 200 and set(r.json()) == {"enrolled", "enrolled_at"}
    vp = voiceprints.load("anna")
    assert vp.clips == 3 and vp.seconds == pytest.approx(24.0) and vp.encoder == MODEL
    assert math.isclose(sum(x * x for x in vp.vector), 1.0), "the normalised mean"
    g = c.get("/ask/voiceprint", headers=bearer(token))
    assert g.json()["enrolled"] is True and g.json()["enrolled_at"] == vp.enrolled_at
    shown = r.text + g.text + capsys.readouterr().out
    assert all(f"{x:.5f}"[:7] not in shown for x in vp.vector if abs(x) > 0.01), "no vector in an answer or a log"
    assert len(encoder["calls"]) == 3 and all(u.endswith("/v1/voice/embed") for u, _ in encoder["calls"]), \
        "LocalAI's register, identify and forget are never used"


def test_an_admin_token_enrols_nobody_and_a_wrong_consent_or_short_speech_is_refused(encoder, monkeypatch):
    write_platform(MODEL)
    _, token = users.add("anna")
    c = TestClient(_app())
    r = _enrol(c, "sekrit", [wav(8)] * 3)
    assert r.status_code == 403 and "your own account" in r.json()["detail"]
    assert c.delete("/ask/voiceprint", headers=bearer("sekrit")).status_code == 403
    assert _enrol(c, token, [wav(8)] * 3, consent="0" * 64).status_code == 422
    assert "2 recording(s)" in _enrol(c, token, [wav(8)] * 2).json()["detail"]
    assert "recording 2 is 3.0 s long" in _enrol(c, token, [wav(8), wav(3), wav(8)]).json()["detail"]
    assert "at least 20 s" in _enrol(c, token, [wav(5)] * 3).json()["detail"]
    # the VAD's speech, not the recording's length, is what counts
    write_platform(MODEL, '[speech]\nvad_model = "vad-x"\n')
    monkeypatch.setattr(transcribe, "segments", lambda url, model, f, *a, **k: [(0, RATE * 4)])
    assert "12.0 s of speech in all" in _enrol(c, token, [wav(8)] * 3).json()["detail"]
    assert not voiceprints.exists("anna") and encoder["calls"] == [], "nothing embedded, nothing kept"


def test_a_clip_unlike_the_others_is_refused_by_its_number(encoder):
    write_platform(MODEL)
    _, token = users.add("anna")
    encoder["vectors"] = [unit(1, 0.1, 0, 0), unit(0, 0, 1, 0), unit(1, 0.05, 0, 0)]
    r = _enrol(TestClient(_app()), token, [wav(8)] * 3)
    assert r.status_code == 422 and r.json()["detail"].startswith("recording 2 does not sound like the others")
    assert not voiceprints.exists("anna")


# ---- identification ---------------------------------------------------------------

def _app():
    from app.surfaces.api import app
    return app


def _heard(monkeypatch, c, token, text, speech_s=3.0, wait_for_id=True):
    """POST /ask/voice/heard with a fake STT that hands the hook the speech
    and, unless told not to, finishes only after the identification did (an
    STT slower than the encoder)."""
    done = threading.Event()
    real_finish = speaker.Identification._finish

    def finish(self, *a, **k):
        real_finish(self, *a, **k)
        done.set()
    monkeypatch.setattr(speaker.Identification, "_finish", finish)

    def fake(audio, filename, ctype, fields, url=None, deadline_s=None, on_speech=None):
        if on_speech is not None:
            on_speech(frames(speech_s))
            if wait_for_id:
                done.wait(5)
        return transcribe.Answer(200, json.dumps({"text": text}).encode(), "application/json",
                                 "trimmed", (("stt", 400.0),))
    monkeypatch.setattr(transcribe, "transcribe", fake)
    r = c.post("/ask/voice/heard", headers=bearer(token),
               files={"file": ("u.wav", wav(speech_s), "audio/wav")})
    assert r.status_code == 200
    return r.json()


def test_a_spoken_question_is_named_beside_the_stt_with_one_line_of_names_and_scores(encoder, monkeypatch, capsys):
    write_platform(MODEL)
    _, token = users.add("anna"); users.add("bob")
    enrolled("anna", unit(SENTINEL, 0.1, 0, 0)); enrolled("bob", unit(0, 1, 0, 0))
    encoder["vectors"] = [unit(SENTINEL, 0.12, 0, 0)]
    c = TestClient(_app())
    got = _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?")
    assert got["speaker"] == "anna" and got["text"] == "chi era Garibaldi?"
    assert set(got["speaker_settings"]) == {"voice", "phrases", "followups"}
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "[voice] speaker" in ln]
    assert len(lines) == 1 and "speaker anna: best anna 1.000" in lines[0] and "second bob" in lines[0]
    assert "3.0 s of speech" in lines[0] and " ms" in lines[0]
    assert f"{SENTINEL}"[:6] not in lines[0] and f"{SENTINEL}"[:6] not in json.dumps(got), "never the vector"


def test_unknown_where_the_margin_fails_the_speech_is_short_or_the_encoder_errs(encoder, monkeypatch, capsys):
    write_platform(MODEL)
    _, token = users.add("anna"); users.add("bob")
    enrolled("anna", unit(1, 0, 0, 0)); enrolled("bob", unit(0, 1, 0, 0))
    c = TestClient(_app())
    encoder["vectors"] = [unit(1, 1, 0, 0)]
    assert _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?") == \
        {"addressed": True, "command": None, "text": "chi era Garibaldi?", "speaker": None}
    assert "unknown (margin)" in capsys.readouterr().out
    n = len(encoder["calls"])
    assert _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?", speech_s=1.0)["speaker"] is None
    assert len(encoder["calls"]) == n and "unknown (short)" in capsys.readouterr().out, "under 1.5 s: no call"
    encoder["error"] = RuntimeError("down")
    assert _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?")["speaker"] is None
    assert "unknown (error)" in capsys.readouterr().out


def test_the_transcript_never_waits_for_the_speaker(encoder, monkeypatch, capsys):
    write_platform(MODEL)
    _, token = users.add("anna")
    enrolled("anna", unit(1, 0, 0, 0))
    encoder["gate"] = threading.Event()
    c = TestClient(_app())
    t0 = time.monotonic()
    got = _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?", wait_for_id=False)
    took = time.monotonic() - t0
    encoder["gate"].set()
    assert got["speaker"] is None and took < 1.5, "answered while the encoder still worked"
    assert "unknown (late)" in capsys.readouterr().out


def test_a_voiceprint_of_another_encoder_or_account_state_is_never_compared(encoder, monkeypatch, capsys):
    write_platform(MODEL)
    _, token = users.add("anna"); users.add("bob")
    enrolled("anna", unit(1, 0, 0, 0), encoder="ecapa-tdnn")
    assert speaker.identification() is None, "no voiceprint of this encoder: nothing to do"
    c = TestClient(_app())
    assert "speaker" not in _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?")
    assert encoder["calls"] == [] and "[voice] speaker" not in capsys.readouterr().out
    assert c.get("/ask/voiceprint", headers=bearer(token)).json()["again"] is True, "asked to enrol again"
    enrolled("bob", unit(1, 0, 0, 0))
    users.revoke("bob")
    assert speaker.identification() is None, "a revoked account is kept, never named"


def test_an_utterance_that_is_not_a_question_is_never_named_nor_logged(encoder, monkeypatch, capsys):
    write_platform(MODEL)
    _, token = users.add("anna")
    enrolled("anna", unit(1, 0, 0, 0))
    c = TestClient(_app())
    got = _heard(monkeypatch, c, token, "the radio talks about the weather")
    assert got["addressed"] is False and "speaker" not in got
    got = _heard(monkeypatch, c, token, "Philippe, stop")
    assert got["command"] == "stop" and "speaker" not in got
    assert "[voice] speaker" not in capsys.readouterr().out


# ---- WHAT A NAME CHANGES: never a role, never access (§3.3 item 6) --------------------

def test_a_name_never_changes_the_role_or_what_the_token_may_see(encoder, monkeypatch):
    """bob's token on a shared device, carol (an admin) speaking: the answer
    names carol, and bob is still bob — no admin route, his hidden
    collections still hidden, carol's voice only where bob's token may use it."""
    write_platform(MODEL)
    _, bob_token = users.add("bob")
    users.add("carol", role="admin")
    users.set_voice("carol", "carols-clone")
    users.set_phrases("carol", False)
    users.set_profile("bob", hide_collections=["sha256:" + "a" * 64], voices=["bobs-voice"])
    enrolled("carol", unit(1, 0, 0, 0)); enrolled("bob", unit(0, 1, 0, 0))
    encoder["vectors"] = [unit(1, 0.01, 0, 0)]
    c = TestClient(_app())
    got = _heard(monkeypatch, c, bob_token, "Philippe, chi era Garibaldi?")
    assert got["speaker"] == "carol"
    assert got["speaker_settings"] == {"voice": None, "phrases": False, "followups": None}, \
        "carol's toggles; her voice is not one bob's token may use"
    assert set(got) == {"addressed", "command", "text", "speaker", "speaker_settings"}
    me = c.get("/api/me", headers=bearer(bob_token)).json()
    assert me["name"] == "bob" and me["role"] == "user"
    assert c.get("/admin/api/users", headers=bearer(bob_token)).status_code in (401, 403)
    bob = next(u for u in users.load() if u.name == "bob")
    assert users.hidden_ids(_viewer(bob)) == frozenset({"sha256:" + "a" * 64}), "still hidden"
    users.set_profile("bob", voices=["bobs-voice", "carols-clone"])
    assert speaker.effects(_viewer(bob), "carol")["voice"] == "carols-clone", "within the token's voices"
    import inspect
    src = inspect.getsource(speaker)
    assert "request.state" not in src and "viewing.restored" not in src and "_viewer.set" not in src, \
        "nothing here sets who is looking"


def _viewer(u):
    from app.ask.auth import Viewer
    return Viewer(u.name, u.role)


# ---- the page and the System page ---------------------------------------------------

def test_settings_offers_a_voiceprint_only_with_a_model_a_microphone_and_an_account(encoder):
    write_platform(MODEL, '[speech]\nstt_model = "stt-x"\n')
    _, token = users.add("anna")
    c = TestClient(_app())
    page = c.get("/ask", headers=bearer(token)).text
    assert 'id="voiceprint-choice"' in page and "/static/voiceprint.js" in page
    assert 'id="voiceprint-choice"' not in c.get("/ask", headers=bearer("sekrit")).text, "the admin token: no account"
    write_platform(MODEL)
    assert 'id="voiceprint-choice"' not in c.get("/ask", headers=bearer(token)).text, "no microphone"


def test_the_transcription_hands_the_trimmed_speech_to_the_hook_before_the_stt(isolated_config, monkeypatch):
    p = platform_config.platform_path()
    p.write_text('[speech]\nstt_model = "stt-x"\nvad_model = "vad-x"\n', encoding="utf-8")
    order: list[str] = []
    got: dict = {}

    def post(url, **kw):
        if url.endswith("/vad"):
            return R(data={"segments": [{"start": 0.5, "end": 1.5}]})
        order.append("stt")
        return type("A", (), {"status_code": 200, "content": b'{"text":"x"}', "headers": {}})()
    monkeypatch.setattr(transcribe.httpc, "post", post)
    monkeypatch.setattr(speech.model_pins, "hold", lambda *a: True)
    monkeypatch.setattr(speech.model_pins, "release", lambda *a: None)

    def hook(f):
        order.append("speaker")
        got["frames"] = f
    clip = wav(3.0)
    transcribe.transcribe(clip, "u.wav", "audio/wav", [], on_speech=hook)
    assert order == ["speaker", "stt"], "handed before the STT is called"
    assert got["frames"] == frames(3.0)[2 * 8000: 2 * 24000], "the trimmed clip"

    def broken(f):
        raise RuntimeError("boom")
    assert transcribe.transcribe(clip, "u.wav", "audio/wav", [], on_speech=broken).status == 200, \
        "a hook that raises costs the transcript nothing"


# ---- architecture's read of 08ccf934 ----------------------------------------------

def test_an_overheard_utterance_or_a_command_is_embedded_but_never_compared(encoder, monkeypatch, capsys):
    """R1: whether an utterance is a question is known only from its
    transcript, so the embed runs on every one (the accepted price); the
    COMPARISON with the voiceprints is a question's only."""
    write_platform(MODEL)
    _, token = users.add("anna")
    enrolled("anna", unit(1, 0, 0, 0))
    compared: list = []
    real = speaker.decide
    monkeypatch.setattr(speaker, "decide", lambda *a, **k: compared.append(1) or real(*a, **k))
    c = TestClient(_app())
    _heard(monkeypatch, c, token, "the radio talks about the weather")
    _heard(monkeypatch, c, token, "Philippe, stop")
    assert len(encoder["calls"]) == 2, "embedded: addressing is known only from the transcript"
    assert compared == [], "never compared with a voiceprint"
    assert _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?")["speaker"] == "anna"
    assert compared == [1], "a question: compared once"
    ident = speaker.Identification(speaker.settings(), speaker.candidates(MODEL))
    assert ident._probe is None and not hasattr(ident, "_decision"), "the thread keeps the probe only"


def test_the_name_does_not_outlive_its_spoken_question():
    """R2: Carol speaks on Bob's phone, then Bob types: his answer is not read
    in Carol's voice with her toggles. The page's script forgets the name at
    any question that is not the one it was heard for."""
    from pathlib import Path
    from app.surfaces import web
    js = (Path(web.__file__).parents[1] / "static" / "voice.js").read_text(encoding="utf-8")
    forget = js[js.index("function forgetSpeakerUnlessHeard()"):js.index("function chosenVoice()")]
    assert "q.value.trim() === heardFor) { heardFor = null; return; }" in forget, "spent by its own question"
    assert "heardSpeaker = null; heardFor = null; window.louiseSpeaker = null;" in forget
    hook = js[js.index("    question(on) {"):js.index("    timeline() {")]
    assert "if (on) forgetSpeakerUnlessHeard();" in hook, "every question the page asks passes here"
    act = js[js.index("function hfAct(h, d)"):js.index("async function hfLock(h)")]
    assert "dictated = t; heardFor = t;" in act and "heardFor = dictated;" in act,         "only a hands-free question sets the text the name was heard for"
    page = (Path(web.__file__).parents[1] / "templates" / "ask.html").read_text(encoding="utf-8")
    running = page[page.index("async function running(fn){"):page.index("function go(){")]
    assert "louiseVoice.question(true)" in running, "typed, dictated and picked questions all run through it"


def test_a_voiceprint_is_keyed_on_the_model_name_and_says_so():
    """(a): a model file replaced under the same name is not detected."""
    doc = " ".join(voiceprints.__doc__.split())
    assert "a speaker model whose file is replaced under the same name is not detected" in doc
    assert "--forget" in doc


def test_two_enrolments_of_one_account_in_one_process_do_not_share_a_temporary_file(isolated_config):
    """(b): the temporary name carries the thread too."""
    import inspect
    assert "threading.get_ident()" in inspect.getsource(voiceprints.save)
    errors: list = []

    def many(v):
        try:
            for _ in range(30):
                enrolled("anna", v)
        except Exception as e:   # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=many, args=(unit(1, i, 0, 0),)) for i in range(4)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert errors == [] and voiceprints.load("anna") is not None
    assert not list(voiceprints.directory().glob(".*.tmp"))


def test_a_silent_clip_is_refused_by_its_number_before_anything_is_embedded(encoder, monkeypatch):
    """München's live check, 2026-12-10: a silent recording, trimmed to nothing
    by the VAD, reached the encoder, which answered HTTP 400, and the reader
    was told "try again in a moment". It is refused on its own screen, in plain
    words, and nothing is embedded."""
    write_platform(MODEL, '[speech]\nvad_model = "vad-x"\n')
    _, token = users.add("anna")
    spans = iter([[(0, RATE * 8)], [(0, RATE * 8)], [], [(0, RATE * 8)]])
    monkeypatch.setattr(transcribe, "segments", lambda url, model, f, *a, **k: next(spans))
    r = _enrol(TestClient(_app()), token, [wav(8)] * 4)
    assert r.status_code == 422
    assert r.json() == {"detail": "recording 3 has no speech in it: press Record and read the sentence aloud",
                        "clip": 3, "more": False}
    assert encoder["calls"] == [] and not voiceprints.exists("anna")


# ---- a companion: somebody with no account, on a reader's phone (operator, 2026-12-26, "B") ----

COMPANIONS = "/api/ask/voiceprint/companions"


def _companion(c, token, name, clips=None, consent=None):
    return c.post(COMPANIONS, headers={**bearer(token), "Louise-Client": "test"},
                  files=[("clip", (f"c{i}.wav", a, "audio/wav")) for i, a in enumerate(clips or [wav(8)] * 3)],
                  data={"name": name, "consent": consent or speaker.companion_consents()["de"]["sha256"]})


def test_a_companion_is_known_in_the_questions_of_the_account_that_keeps_them_alone(encoder, monkeypatch, capsys):
    write_platform(MODEL)
    _, token = users.add("anna"); _, other = users.add("bob")
    enrolled("anna", unit(0, 1, 0, 0))
    encoder["vectors"] = [unit(SENTINEL, 0.1, 0, 0)]
    c = TestClient(_app())
    r = _companion(c, token, "  Tante   Uschi ")
    assert r.status_code == 200 and set(r.json()) == {"id", "name", "enrolled", "enrolled_at"}
    assert r.json()["name"] == "Tante Uschi"
    base = config.louise_root() / "state" / "voiceprints"
    f = base / "companions" / "anna" / f"{r.json()['id']}.json"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and stat.S_IMODE(f.parent.stat().st_mode) == 0o700
    assert voiceprints.names() == ["anna"], "no account"
    said = _heard(monkeypatch, c, token, "Philippe, chi era Garibaldi?")
    assert said["companion"] == "Tante Uschi" and said["speaker"] is None and "speaker_settings" not in said
    theirs = _heard(monkeypatch, c, other, "Philippe, chi era Garibaldi?")
    assert theirs["speaker"] is None and "companion" not in theirs, "never in another account's question"
    g = c.get("/ask/voiceprint", headers=bearer(token))
    assert [x["name"] for x in g.json()["companions"]] == ["Tante Uschi"]
    assert c.get("/ask/voiceprint", headers=bearer(other)).json()["companions"] == []
    out = capsys.readouterr().out
    assert "speaker a companion: best a companion of anna 1.000" in out and "Uschi" not in out, "no log names them"
    assert f"{SENTINEL}"[:6] not in out + r.text + g.text
    # another account cannot delete it; the one that keeps it can
    gone = lambda t: c.delete(f"{COMPANIONS}/{r.json()['id']}", headers={**bearer(t), "Louise-Client": "test"}).json()["forgotten"]
    assert gone(other) is False and f.exists() and gone(token) is True and not f.exists()


def test_a_companions_consent_is_their_own_and_nobody_reads_for_them(encoder):
    write_platform(MODEL)
    _, token = users.add("anna")
    c = TestClient(_app())
    assert "consent" in _companion(c, token, "Heike", consent=speaker.consent_sha256()).json()["detail"]
    assert _enrol(c, token, [wav(8)] * 3, consent=speaker.companion_consents()["en"]["sha256"]).status_code == 422
    for name in ("", " . ", "x" * 41, "a\x07b"):
        assert _companion(c, token, name).status_code == 422, name
    assert "your own name" in _companion(c, token, "Anna").json()["detail"]
    assert _companion(c, "sekrit", "Heike").status_code == 403 and encoder["calls"] == []
    enrolled("anna", unit(1, 0, 0, 0))
    assert "your own voice" in _companion(c, token, "Heike").json()["detail"], "the owner read the sentences"
    encoder["vectors"] = [unit(0, 1, 0, 0)]
    assert _companion(c, token, "Heike").status_code == 200
    assert "Heike's voice" in _companion(c, token, "Uschi").json()["detail"]
    assert _companion(c, token, "heike").status_code == 200, "given again, it replaces the first"
    assert len(voiceprints.companions("anna")) == 1
    for i in range(voiceprints.COMPANIONS_MAX - 1):
        voiceprints.save(voiceprints.Voiceprint(name=f"P {i}", encoder="other", dim=1, vector=(1.0,), owner="anna"))
    assert "forget one first" in _companion(c, token, "Uschi").json()["detail"]


def test_a_companion_with_an_account_of_the_same_name_is_not_their_own_rival():
    her, account = unit(1, 0.01, 0, 0), enrolled_free("heike", unit(1, 0, 0, 0))
    kept = voiceprints.Voiceprint(name="Heike", encoder=MODEL, dim=4, vector=her, owner="anna")
    assert speaker.decide(her, [account, kept], 0.6, 0.1).companion == "Heike"
    assert speaker.decide(unit(1, 0, 0, 0), [account, kept], 0.6, 0.1).name == "heike"
    stranger = enrolled_free("bob", unit(1, 0.02, 0, 0))
    d = speaker.decide(her, [stranger, kept], 0.6, 0.1)
    assert (d.name, d.companion, d.why) == (None, None, "margin")


def test_companions_go_with_the_account_the_sweep_and_the_operator(isolated_config, capsys):
    from app.surfaces.louise import main as louise_main
    def keep(owner):
        voiceprints.save(voiceprints.Voiceprint(name="Heike", encoder=MODEL, dim=1, vector=(1.0,), owner=owner))
    users.add("anna"); users.add("bob")
    keep("anna"); keep("bob"); keep("gone")
    users.remove("bob")
    assert voiceprints.companions("bob") == [] and len(voiceprints.companions("anna")) == 1
    assert users.sweep_voiceprints() == ["gone"] and voiceprints.companions("gone") == []
    assert louise_main(["user", "voiceprint", "anna"]) == 0
    out = capsys.readouterr().out
    assert "keeps 1 voiceprint(s) of people with no account" in out and "Heike" not in out
    assert louise_main(["user", "voiceprint", "anna", "--forget"]) == 0
    assert voiceprints.companions("anna") == []
    assert not voiceprints.forget_companion("anna", "../../anna") and voiceprints.companions("../x") == []
