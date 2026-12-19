"""A reader hears the voices their profile enables (operator, 2026-12-06:
"Users can use cloned voices now if they are enabled in their profile";
the Users tab, 2026-11-28; replacing 2026-11-16's "limit the cloned voices
to the admin account"). An admin — the admin token, or a user of role admin
— chooses among all the node's voices; every other reader among the voices
their account or the guests' entry enables, recorded or synthetic alike,
and hears none the profile does not enable, whatever the request or the
account names. Where no profile list applies, the synthetic voice of the
answer's language."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.surfaces import api
from app.store import config, platform_config
from app.ask import speech, users, voice

RECORDED = "localai://voice-profiles/aaaa1111"
SYNTH_IT = "localai://voice-profiles/5e1e0001"
SYNTH_EN = "localai://voice-profiles/5e1e0002"
TABLE = (f'[speech]\ntts_model = "omnivoice-cpp"\ntts_voice = "{RECORDED}"\n'
         f'synthetic_voices = "it={SYNTH_IT}, en-GB={SYNTH_EN}"\n')
ADMIN = {"X-Admin-Token": "sekrit"}
IT = "La guerra è finita e il poeta scrive della sua città con amore."
EN = "The war is over and the poet writes about the city that he loved."
FR = "La guerre est finie et le poète écrit sur la ville qui est la sienne pour toujours."


@pytest.fixture
def node(isolated_config, config_dir, monkeypatch):
    (config_dir / "platform.toml").write_text(TABLE, encoding="utf-8")
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    calls: list[dict] = []
    held = [{"name": "Recorded", "voice": RECORDED, "created_at": "2026-10-06"},
            {"name": "Synthetic it", "voice": SYNTH_IT, "created_at": "2026-11-16"},
            {"name": "Synthetic en", "voice": SYNTH_EN, "created_at": "2026-11-16"}]

    class R:
        status_code, content, headers = 200, b"RIFF", {"content-type": "audio/wav"}

        def json(self):
            return {"data": held}
    monkeypatch.setattr(speech.httpc, "get", lambda url, **kw: R())
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append(json) or R())
    monkeypatch.setattr(speech.model_pins, "hold", lambda url, model, holder: True)
    monkeypatch.setattr(speech.model_pins, "release", lambda holder: None)
    monkeypatch.setattr(speech, "_profiles", (0.0, []))
    monkeypatch.setattr(speech, "_clip_get", lambda key: None)
    monkeypatch.setattr(speech, "_clip_put", lambda key, data, ctype: None)
    return calls, held, config_dir


def test_the_synthetic_voices_are_read_by_language_and_a_wrong_entry_is_refused(node, config_dir):
    assert voice.synthetic() == {"it": SYNTH_IT, "en": SYNTH_EN}, "a language by its primary tag"
    for bad, says in (('"it"', "not language=voice"), ('"it=a, it=b"', "given twice"),
                      ('"italiano=a"', "not language=voice"), ('"it="', "not language=voice")):
        (config_dir / "platform.toml").write_text(f"[speech]\nsynthetic_voices = {bad}\n", encoding="utf-8")
        with pytest.raises(platform_config.schedule_mod.ScheduleError, match=says):
            platform_config.load()


def test_a_reader_who_is_not_an_admin_hears_the_synthetic_voice_of_the_language(node):
    calls, _, _ = node
    for text, want in ((IT, SYNTH_IT), (EN, SYNTH_EN), (FR, SYNTH_IT)):
        assert speech.synthesize({"input": text, "voice": RECORDED}, url="http://ai", admin=False)[0] == 200
        assert calls[-1]["voice"] == want, (text, "the language's voice, the first named for one with none")
    speech.synthesize_timed({"input": IT}, url="http://ai", account_voice=RECORDED, admin=False)
    assert calls[-1]["voice"] == SYNTH_IT, "an account's recorded voice is not used either"
    # THE SENTENCE'S OWN LANGUAGE, NOT THE REQUEST'S TAG (operator, 2026-11-25: "the language/country
    # tag must be aligned to the language to speak, otherwise the voice has always a thick italian
    # accent"): the page sends the language the answer was ASKED in; an English sentence is English
    speech.synthesize({"input": EN, "language": "it-IT"}, url="http://ai", admin=False)
    assert calls[-1]["voice"] == SYNTH_EN and calls[-1]["language"] == "en", "voice and tag: the sentence's"
    # the tag is what is left for a sentence too short to tell — as a LANGUAGE, never with its country
    speech.synthesize({"input": "Dante, 1321.", "language": "it-IT"}, url="http://ai", admin=False)
    assert calls[-1]["voice"] == SYNTH_IT and calls[-1]["language"] == "it"
    speech.synthesize({"input": "Dante, 1321.", "language": "en_GB"}, url="http://ai", admin=False)
    assert calls[-1]["voice"] == SYNTH_EN and calls[-1]["language"] == "en"
    # an admin: as before, the voice asked for, else the node's
    speech.synthesize({"input": IT, "voice": RECORDED}, url="http://ai")
    assert calls[-1]["voice"] == RECORDED
    assert all(c["voice"] != RECORDED for c in calls[:-1])


def test_a_german_sentence_with_few_common_words_is_read_in_the_german_voice(node, config_dir):
    """München, 2026-11-24, #721's first hour live: this sentence had no
    language (twenty words a language were known, "das" the only one here),
    so the first voice named read it — the Italian speaker. The page's
    `context` still names the language of a sentence too short to tell."""
    calls, held, _ = node
    synth_de = "localai://voice-profiles/5e1e0003"
    held.append({"name": "Synthetic de", "voice": synth_de, "created_at": "2026-11-24"})
    (config_dir / "platform.toml").write_text(
        TABLE.replace(f"en-GB={SYNTH_EN}", f"en-GB={SYNTH_EN}, de={synth_de}"), encoding="utf-8")
    german = "Das Dekret tritt am Tag nach seiner Veröffentlichung im Amtsblatt in Kraft."
    assert speech.synthesize({"input": german}, url="http://ai", admin=False)[0] == 200
    assert calls[-1]["voice"] == synth_de and calls[-1]["language"] == "de"
    speech.synthesize({"input": "Goethe, 1749.", "context": german}, url="http://ai", admin=False)
    assert calls[-1]["voice"] == synth_de, "too short to tell: the answer it is part of says"
    speech.synthesize({"input": "Goethe, 1749."}, url="http://ai", admin=False)
    assert calls[-1]["voice"] == SYNTH_IT, "nothing to tell it by: the first named, as designed"


def test_the_steps_of_a_synthesis_are_the_nodes_and_go_in_every_request(node, config_dir):
    """Operator, 2026-11-25: "add the steps to the admin settings". `[speech]
    tts_steps` is `params.flow_steps` of the request to the model, for an
    admin and for every other reader, over whatever the client sent; unset,
    no such parameter is sent and the model's own default stands."""
    calls, _, _ = node
    speech.synthesize({"input": IT}, url="http://ai", admin=False)
    assert "params" not in calls[-1], "unset: the model's own default, nothing sent"
    (config_dir / "platform.toml").write_text(TABLE + 'tts_steps = "24"\n', encoding="utf-8")
    speech.synthesize({"input": IT}, url="http://ai", admin=False)
    assert calls[-1]["params"] == {"flow_steps": "24"}
    speech.synthesize({"input": IT, "voice": RECORDED, "params": {"flow_steps": "64", "seed": "7"}}, url="http://ai")
    assert calls[-1]["params"] == {"flow_steps": "24", "seed": "7"}, "the node's steps, the client's other parameters kept"
    assert voice.settings().tts_steps == "24" and platform_config.tts_steps("24") == 24


def test_a_readings_first_sentence_is_made_at_half_the_steps(node, config_dir):
    """Operator, 2026-11-26: the first sentence at half the steps, the rest
    at full. Sentence 0 of a reading only — half the node's steps, or half the
    model's own default where the node sets none (his words: "the half of the
    samples"); a request outside a reading, and every later sentence, keep them."""
    calls, _, _ = node
    speech.synthesize_timed({"input": IT}, url="http://ai", reading="r0", n=0, admin=False)
    assert calls[-1]["params"] == {"flow_steps": "16"}, "unset: half the model's own 32"
    speech.synthesize_timed({"input": IT + " Due."}, url="http://ai", reading="r0", n=1, admin=False)
    assert calls[-1]["params"] == {"flow_steps": "20"}, "unset: the ramp still climbs to the model's own"
    speech.synthesize_timed({"input": IT + " Cinque."}, url="http://ai", reading="r0", n=4, admin=False)
    assert "params" not in calls[-1], "unset and ramped up: the model's own default, nothing sent"
    (config_dir / "platform.toml").write_text(TABLE + 'tts_steps = "24"\n', encoding="utf-8")
    speech.synthesize_timed({"input": IT + " Tre."}, url="http://ai", reading="r2", n=0, admin=False)
    assert calls[-1]["params"] == {"flow_steps": "12"}
    speech.synthesize_timed({"input": IT + " Tre."}, url="http://ai", reading="r2", n=1, admin=False)
    assert calls[-1]["params"] == {"flow_steps": "16"}, "the same words later in a reading: made again, ramped"
    speech.synthesize_timed({"input": IT + " Tre."}, url="http://ai", reading="r2", n=9, admin=False)
    assert calls[-1]["params"] == {"flow_steps": "24"}, "and at full once ramped up"
    speech.synthesize({"input": IT + " Quattro."}, url="http://ai", admin=False)
    assert calls[-1]["params"] == {"flow_steps": "24"}, "outside a reading: full"
    assert speech.first_steps(4) == 4 and speech.first_steps(5) == 4, "never under the lowest accepted"
    assert speech.first_steps(None) == 16
    # operator, 2026-11-26: "increase the encoding at steps of 4 (16, 20, 24, 28, 32)"
    assert [speech.reading_steps(n, 32) for n in range(6)] == [16, 20, 24, 28, 32, 32]
    assert [speech.reading_steps(n, None) for n in range(6)] == [16, 20, 24, 28, 32, 32]
    assert [speech.reading_steps(n, 24) for n in range(4)] == [12, 16, 20, 24]
    _, _, _, timing = speech.synthesize_timed({"input": IT + " Sei."}, url="http://ai", reading="r3", n=2,
                                              admin=False)
    assert ("steps", 20.0) in timing, "the steps a clip was made at, in its Server-Timing"


def test_the_clip_key_tells_half_steps_from_full():
    """The kept clip's key holds the steps: a half-step first sentence is
    never served for the same words at full steps."""
    out = {"model": "m", "voice": "v", "input": IT}
    half = speech._clip_key("http://ai", {**out, "params": {"flow_steps": "16"}}, "engine-1")
    full = speech._clip_key("http://ai", {**out, "params": {"flow_steps": "32"}}, "engine-1")
    assert half != full and full == speech._clip_key("http://ai", {**out, "params": {"flow_steps": "32"}}, "engine-1")


def _wav(ms: int, rate: int = 24000) -> bytes:
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(b"\x01\x00" * (rate * ms // 1000))
    return buf.getvalue()


def test_a_quotation_in_another_language_is_spoken_in_it(node, monkeypatch):
    """Operator, 2026-11-26: "words in quote marks that are in a different
    language and the pronunciation is not in that language". The quotation,
    where it reads clearly as another language, is its own segment in its
    language; the rest in the sentence's; one clip, joined."""
    calls, _, _ = node

    class W:
        status_code, headers = 200, {"content-type": "audio/wav"}
        content = _wav(500)
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append(json) or W())
    s = 'Il motto dei moschettieri era "Un pour tous, tous pour un", scritto da Dumas nel romanzo.'
    status, content, ctype, timing = speech.synthesize_timed({"input": s}, url="http://ai", reading="q1", n=0)
    sent = calls[-3:]
    assert status == 200 and [c["language"] for c in sent] == ["it", "fr", "it"]
    assert sent[1]["input"].startswith('"Un pour tous')
    assert all(c["params"] == {"flow_steps": "16"} for c in sent), "each at the piece's steps (n=0: 16)"
    assert ("segments", 3.0) in timing and ("steps", 16.0) in timing
    assert 1500 <= speech.audio_ms(content) <= 1700, "three clips of 500 ms and two gaps"
    # one word, or the sentence's own language: the sentence goes whole
    before = len(calls)
    speech.synthesize_timed({"input": 'Disse «addio» e partì da casa per sempre.'}, url="http://ai")
    speech.synthesize_timed({"input": 'Disse «resta con me, amico mio» e partì da casa.'}, url="http://ai")
    assert len(calls) == before + 2


def test_a_quotations_neighbours_keep_the_sentences_language_and_punctuation_is_no_call(node, monkeypatch):
    """Architecture's read, 2026-11-26: the lead-in and the tail were left to
    `context`, which holds the quotation ("per tutti" spoken English in the
    English voice); a "." after the guillemets was a third call; a format the
    node cannot join turned the sentence into a 502."""
    calls, _, _ = node

    class W:
        status_code, headers = 200, {"content-type": "audio/wav"}
        content = _wav(300)
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append(json) or W())
    s = 'Il giudice ha detto che «the law is the law and it must be obeyed» per tutti.'
    speech.synthesize_timed({"input": s, "context": "«the law is the law and it must be obeyed»"}, url="http://ai",
                            admin=False)
    sent = calls[-3:]
    assert [c["language"] for c in sent] == ["it", "en", "it"] and "context" not in sent[2]
    assert sent[0]["voice"] == SYNTH_IT and sent[2]["voice"] == SYNTH_IT, "the sentence's voice, not the quotation's"
    before = len(calls)
    speech.synthesize_timed({"input": 'Il motto era «Un pour tous, tous pour un».', "language": "it"}, url="http://ai")
    assert len(calls) == before + 2 and calls[-1]["input"].endswith("».") , "the stop goes with the quotation"
    # nothing says the sentence's language: nothing to tell a quotation from, it goes whole
    assert speech.quote_segments('Tom «Un pour tous, tous pour un»', None) == []


def test_a_quotation_the_pieces_cut_across_is_still_spoken_in_its_language(node, monkeypatch):
    """Architecture, 2026-11-26: at the first-sound budget the operator's own
    example goes as "…che «the" | "law is … obeyed» per tutti."; the second
    piece's closed half is the quotation, and the answer around is read
    without its quotations."""
    calls, _, _ = node

    class W:
        status_code, headers = 200, {"content-type": "audio/wav"}
        content = _wav(300)
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append(json) or W())
    ctx = 'Il giudice ha detto che «the law is the law and it must be obeyed» per tutti.'
    speech.synthesize_timed({"input": 'law is the law and it must be obeyed» per tutti.', "context": ctx},
                            url="http://ai", admin=False)
    sent = calls[-2:]
    assert [c["language"] for c in sent] == ["en", "it"] and sent[1]["voice"] == SYNTH_IT


def test_a_quotation_still_open_at_a_pieces_end_is_spoken_in_its_language(node, monkeypatch):
    """Architecture, 2026-11-26: the first half of a quotation the pieces cut
    across ("… che «the law is the law and"): the Italian lead-in in Italian,
    the open quotation in English."""
    calls, _, _ = node

    class W:
        status_code, headers = 200, {"content-type": "audio/wav"}
        content = _wav(300)
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append(json) or W())
    ctx = 'Il giudice ha detto in aula che «the law is the law and it must be obeyed» per tutti.'
    before = len(calls)
    speech.synthesize_timed({"input": 'Il giudice ha detto in aula che «the law is the law and', "context": ctx},
                            url="http://ai", admin=False)
    assert [c["language"] for c in calls[before:]] == ["it", "en"]


def test_a_segmented_sentence_keeps_keep_and_background(node, monkeypatch):
    """Architecture, 2026-11-26 (main's #944): each quoted-language segment is
    made as its sentence asks — keep=False writes no kept clip, background=True
    takes no question's claim (the phrases that cover the wait)."""
    seen, put = [], []
    monkeypatch.setattr(speech, "_synthesize_call",
                        lambda url, model, out, last=False, background=False:
                        seen.append(background) or (200, _wav(200), "audio/wav", [("synth", 10.0)]))
    monkeypatch.setattr(speech, "_clip_put", lambda key, data, ctype: put.append(key))
    monkeypatch.setattr(speech.model_load, "backend_of", lambda url, model, *a, **k: "engine-1")
    s = 'Il motto dei moschettieri era "Un pour tous, tous pour un", scritto da Dumas nel romanzo.'
    status, *_ = speech.synthesize_timed({"input": s, "language": "it"}, url="http://ai", keep=False)
    assert status == 200 and len(seen) == 3 and put == [], "keep=False: no segment is kept"
    seen.clear()
    speech.synthesize_timed({"input": s, "language": "it"}, url="http://ai", background=True)
    assert seen == [True, True, True], "background=True: every segment as background work"
    seen.clear(); put.clear()
    speech.synthesize_timed({"input": s, "language": "it"}, url="http://ai")
    assert seen == [False, False, False] and len(put) == 3, "a reader's sentence: kept, as a question"



def test_the_one_request_fallback_keeps_keep_and_background(node, monkeypatch):
    """Architecture's final read of 9460b920 (should-fix): segments that do
    not join send the sentence again as ONE request — and that request is
    made as its sentence asks too: keep=False reads and writes no kept clip,
    background=True takes no question's claim and marks no reading."""
    seen, put, got = [], [], []
    monkeypatch.setattr(speech, "_synthesize_call",
                        lambda url, model, out, last=False, background=False:
                        seen.append(background) or (200, b"ID3 not a wav", "audio/wav", [("synth", 10.0)]))
    monkeypatch.setattr(speech, "_clip_put", lambda key, data, ctype: put.append(key))
    monkeypatch.setattr(speech, "_clip_get", lambda key: got.append(key))
    monkeypatch.setattr(speech.model_load, "backend_of", lambda url, model, *a, **k: "engine-1")
    monkeypatch.setattr(speech, "_READINGS", speech.Readings())   # no other test's reading
    s = 'Il motto dei moschettieri era "Un pour tous, tous pour un", scritto da Dumas nel romanzo.'
    status, *_ = speech.synthesize_timed({"input": s, "language": "it"}, url="http://ai",
                                         keep=False, background=True)
    assert status == 200
    assert seen == [True] * 4, "three segments, then the fallback: every one as background work"
    assert put == [] and got == [], "keep=False: the fallback reads and keeps no clip either"
    assert speech.reading_quiet_s() == float("inf"), "background work marks no reading"

def test_a_quotation_the_node_cannot_join_goes_as_one_sentence(node, monkeypatch):
    calls, _, _ = node

    class Mp3:
        status_code, headers, content = 200, {"content-type": "audio/mpeg"}, b"ID3..."
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append(json) or Mp3())
    s = 'Il motto dei moschettieri era "Un pour tous, tous pour un", scritto da Dumas nel romanzo.'
    before = len(calls)
    status, content, ctype, _ = speech.synthesize_timed({"input": s, "response_format": "mp3"}, url="http://ai")
    assert status == 200 and len(calls) == before + 1, "another format: never segmented"
    before = len(calls)
    status, content, ctype, _ = speech.synthesize_timed({"input": s}, url="http://ai")
    assert status == 200 and content == b"ID3..." and calls[-1]["input"].startswith("Il motto"), \
        "clips that do not join: the sentence again, as one request, never a 502"


def test_a_kept_clip_takes_its_turn_in_order(node, monkeypatch):
    """A cache hit returns before the model's call; it still TAKES ITS TURN:
    marked done (unmarked, sentence n+1 waited TURN_ARRIVE_S for it), and
    only after n-1 is done (marked at once, n+1 overtook an n-1 still at the
    model — architecture, 2026-11-26)."""
    import threading
    import time
    turns = speech.Turns()
    monkeypatch.setattr(speech, "_TURNS", turns)
    monkeypatch.setattr(speech, "_clip_get", lambda key: (b"RIFF", "audio/wav"))
    order: list[str] = []
    entered = threading.Event()

    def sentence0():
        with turns.turn("rk", 0):
            entered.set()
            time.sleep(0.3)                     # n=0 still at the model
            order.append("0")
    t = threading.Thread(target=sentence0)
    t.start()
    entered.wait(2)
    t0 = time.monotonic()
    speech.synthesize_timed({"input": IT}, url="http://ai", reading="rk", n=1, admin=False)
    order.append("1")
    t.join()
    assert order == ["0", "1"], "the kept clip waits for the sentence before it"
    t1 = time.monotonic()
    with turns.turn("rk", 2) as waited:
        pass
    assert time.monotonic() - t1 < 0.5, "and is marked done: the next one does not wait"


def test_steps_that_are_not_a_number_in_range_are_refused_at_load(node, config_dir):
    for bad in ('"many"', '"3"', '"65"', '"2.5"', '"-8"'):
        (config_dir / "platform.toml").write_text(f"[speech]\ntts_steps = {bad}\n", encoding="utf-8")
        with pytest.raises(platform_config.schedule_mod.ScheduleError, match="tts_steps"):
            platform_config.load()
    for ok in ('"4"', '"32"', '"64"'):
        (config_dir / "platform.toml").write_text(f"[speech]\ntts_steps = {ok}\n", encoding="utf-8")
        assert platform_config.load().speech.tts_steps == ok.strip('"')


def test_a_synthetic_voice_no_longer_held_gives_way_and_none_held_reads_nothing(node, config_dir):
    calls, held, _ = node
    held[:] = [h for h in held if h["voice"] != SYNTH_IT]
    speech.synthesize({"input": IT}, url="http://ai", admin=False)
    assert calls[-1]["voice"] == SYNTH_EN, "the next one held"
    (config_dir / "platform.toml").write_text(
        f'[speech]\ntts_model = "omnivoice-cpp"\ntts_voice = "{RECORDED}"\n', encoding="utf-8")
    n = len(calls)
    status, body, _ = speech.synthesize({"input": IT, "voice": RECORDED}, url="http://ai", admin=False)
    assert status == 409 and b"no voice is enabled" in body and len(calls) == n, "never the recorded voice"


def test_the_routes_read_to_each_reader_by_role(node):
    calls, held, _ = node
    other = "localai://voice-profiles/bbbb2222"
    held.append({"name": "Other", "voice": other, "created_at": "2026-10-07"})
    c = TestClient(api.app)
    _, user = users.add("bea")
    _, admin_user = users.add("ada", role="admin")
    as_user, as_admin_user = {"Authorization": f"Bearer {user}"}, {"Authorization": f"Bearer {admin_user}"}
    # the users tab (2026-11-28) with no voice enabled: the node's default voice, every
    # reader's (operator, 2026-12-08: "at least one default voice shall be selected")
    assert c.post("/v1/audio/speech", headers=as_user, json={"input": IT}).status_code == 200
    assert calls[-1]["voice"] == RECORDED
    users.set_profile("bea", voices=[SYNTH_IT, SYNTH_EN])
    for h, want in ((as_user, SYNTH_IT), ({}, None), (ADMIN, other), (as_admin_user, other)):
        r = c.post("/v1/audio/speech", headers=h, json={"input": IT, "voice": other})
        if want is None:
            assert r.status_code == 401, "a guest, once a user exists: nobody"
            continue
        assert r.status_code == 200 and calls[-1]["voice"] == want, (h, calls[-1])
    users.set_voice("bea", other)                          # not enabled for her: not used
    c.post("/v1/audio/speech", headers=as_user, json={"input": EN})
    assert calls[-1]["voice"] == SYNTH_EN


def test_a_user_chooses_among_the_voices_the_users_tab_enables_and_the_nodes_default(node, config_dir):
    """Operator, 2026-11-28: "every voice disabled by default: if there is no
    voice, the read aloud feature is disabled (not shown)"; recorded or
    synthetic alike ("I don't want to keep track of synthetic vs cloned").
    Amended 2026-12-08: "at least one default voice shall be selected, and by
    default it's HAL" — the node's `tts_voice` is enabled for every reader;
    only a node that names none leaves a reader with no voice."""
    c = TestClient(api.app)
    _, token = users.add("bea")
    h = {"Authorization": f"Bearer {token}"}
    got = c.get("/ask/voices", headers=h).json()
    assert [v["voice"] for v in got["voices"]] == [RECORDED] and got["default"] == RECORDED
    assert c.get("/ask/voice", headers=h).json()["output"]["available"] is True
    assert 'id="speak"' in c.get("/ask", headers=h).text, "the node's default voice: read-aloud shown"
    assert c.post("/ask/voice", headers=h, json={"voice": RECORDED}).status_code == 200
    users.set_profile("bea", voices=[SYNTH_IT])
    assert users.voice_of("bea") == RECORDED, "the node's default stays enabled"
    assert [v["voice"] for v in c.get("/ask/voices", headers=h).json()["voices"]] == [RECORDED, SYNTH_IT]
    assert c.post("/ask/voice", headers=h, json={"voice": SYNTH_IT}).status_code == 200
    assert c.post("/ask/voice", headers=h, json={"voice": SYNTH_EN}).status_code == 403, "not enabled for her"
    users.set_profile("bea", voices=[])
    assert users.voice_of("bea") is None, "a chosen voice no longer enabled is dropped"
    (config_dir / "platform.toml").write_text(TABLE.replace(f'tts_voice = "{RECORDED}"\n', ""), encoding="utf-8")
    got = c.get("/ask/voices", headers=h).json()
    assert got["voices"] == [] and got["default"] is None and got["by_language"] == []
    assert c.get("/ask/voice", headers=h).json()["output"]["available"] is False
    assert 'id="speak"' not in c.get("/ask", headers=h).text, "no default and no voice: no read-aloud shown"
    (config_dir / "platform.toml").write_text(TABLE, encoding="utf-8")
    names = [v["name"] for v in c.get("/ask/voices", headers=ADMIN).json()["voices"]]
    assert names == ["Recorded", "Synthetic it", "Synthetic en"], "an admin chooses among them all"


def test_a_users_chosen_voice_reads_to_a_client_that_names_none(node, monkeypatch):
    """Open WebUI names no voice and its key is a user's (operator,
    2026-12-06: "I want to use Philippe voice in openwebui"). The voice the
    account chose on the Ask page reads every language to it while the Users
    tab enables it (operator, 2026-11-11: "every browser and client of the
    account hears it"); it was read for an admin only, so it reached the Ask
    page alone, which names it in each request."""
    calls, _, _ = node
    c = TestClient(api.app)
    _, token = users.add("bea")
    h = {"Authorization": f"Bearer {token}"}
    users.set_profile("bea", voices=[RECORDED, SYNTH_IT, SYNTH_EN])
    c.post("/v1/audio/speech", headers=h, json={"input": EN, "voice": ""})
    assert calls[-1]["voice"] == SYNTH_EN, "none chosen: the language's"
    assert c.post("/ask/voice", headers=h, json={"voice": RECORDED}).status_code == 200
    for text in (IT, EN):
        for body in ({"input": text}, {"input": text, "voice": ""}):
            assert c.post("/v1/audio/speech", headers=h, json=body).status_code == 200
            assert calls[-1]["voice"] == RECORDED, (body, calls[-1])
    c.post("/v1/audio/speech", headers=h, json={"input": EN, "voice": SYNTH_IT})
    assert calls[-1]["voice"] == SYNTH_IT, "a voice the request names still wins"
    from app.ask import fillers
    seen: list[dict] = []
    monkeypatch.setattr(fillers, "ready", lambda lang, **kw: seen.append(kw) or {"lang": lang, "voice": None,
                                                                                 "ready": []})
    c.get("/ask/voice/fillers", headers=h, params={"lang": "it"})
    assert seen[-1]["account_voice"] == RECORDED and seen[-1]["admin"] is False, \
        "the phrases that cover the wait are asked in the same voice"
    users.set_profile("bea", voices=[SYNTH_IT, SYNTH_EN])
    c.post("/v1/audio/speech", headers=h, json={"input": EN})
    assert calls[-1]["voice"] == RECORDED, "the node's default voice stays enabled for every reader (2026-12-08)"


def test_the_nodes_default_voice_is_the_fallback_before_any_other_recorded_voice(node, config_dir):
    """Operator, 2026-12-08: "Make HAL the fallback and default voice for
    everyone including admin". A reader
    whose language has no synthetic voice enabled is read to in the node's
    `tts_voice` where their profile enables it — not in the oldest recorded
    voice, which was Philippe for a Spanish sentence on the node. The
    language's own voice still comes first, and a reader who does not enable
    the node's voice still hears it: "Yes for everyone; at least one default
    voice shall be selected, and by default it's HAL"."""
    calls, held, _ = node
    hal = "localai://voice-profiles/4a10ba5e"
    held.append({"name": "HAL", "voice": hal, "created_at": "2026-12-08"})
    (config_dir / "platform.toml").write_text(TABLE.replace(f'tts_voice = "{RECORDED}"', f'tts_voice = "{hal}"'),
                                              encoding="utf-8")
    c = TestClient(api.app)
    _, token = users.add("bea")
    h = {"Authorization": f"Bearer {token}"}
    users.set_profile("bea", voices=[RECORDED, hal, SYNTH_IT])
    assert c.post("/v1/audio/speech", headers=h, json={"input": FR}).status_code == 200
    assert calls[-1]["voice"] == hal, "no French voice: the node's default, not the oldest recorded"
    c.post("/v1/audio/speech", headers=h, json={"input": IT})
    assert calls[-1]["voice"] == SYNTH_IT, "the language's own voice comes first"
    users.set_profile("bea", voices=[RECORDED, SYNTH_IT])
    c.post("/v1/audio/speech", headers=h, json={"input": FR})
    assert calls[-1]["voice"] == hal, "the node's default is every reader's, whatever their row lists"


def test_an_admin_hears_the_admin_voice_of_the_language_then_the_nodes_default(node, config_dir):
    """Operator, 2026-12-08: "Make HAL the fallback and default voice for
    everyone including admin; keep admin's choice of Philippe for italian".
    `[speech] admin_voices` names an admin's voice in a language, before
    `tts_voice`; a voice asked for still wins, and an entry naming a profile
    the server no longer holds gives way to `tts_voice`."""
    calls, held, _ = node
    hal = "localai://voice-profiles/4a10ba5e"
    held.append({"name": "HAL", "voice": hal, "created_at": "2026-12-08"})
    (config_dir / "platform.toml").write_text(
        TABLE.replace(f'tts_voice = "{RECORDED}"', f'tts_voice = "{hal}"\nadmin_voices = "it={RECORDED}"'),
        encoding="utf-8")
    assert voice.admin() == {"it": RECORDED}
    for text, heard in ((IT, RECORDED), (EN, hal), (FR, hal)):
        assert speech.synthesize({"input": text}, url="http://ai")[0] == 200
        assert calls[-1]["voice"] == heard, (text, calls[-1]["voice"])
    speech.synthesize({"input": IT, "voice": SYNTH_IT}, url="http://ai")
    assert calls[-1]["voice"] == SYNTH_IT, "a voice asked for wins"
    (config_dir / "platform.toml").write_text(
        TABLE.replace(f'tts_voice = "{RECORDED}"',
                      f'tts_voice = "{hal}"\nadmin_voices = "it={speech.PROFILE_PREFIX}gone"'),
        encoding="utf-8")
    speech.synthesize({"input": IT}, url="http://ai")
    assert calls[-1]["voice"] == hal, "a profile the server no longer holds gives way to tts_voice"
    (config_dir / "platform.toml").write_text(TABLE + 'admin_voices = "italiano=x"\n', encoding="utf-8")
    with pytest.raises(platform_config.schedule_mod.ScheduleError, match="speech.admin_voices"):
        platform_config.load()


def test_a_guest_is_read_to_only_in_the_voices_the_guests_entry_enables(node, config_dir):
    c = TestClient(api.app)
    assert c.get("/ask/voice").json()["output"]["available"] is True, "the node's default voice (2026-12-08)"
    (config_dir / "platform.toml").write_text(TABLE.replace(f'tts_voice = "{RECORDED}"\n', ""), encoding="utf-8")
    assert c.get("/ask/voice").json()["output"]["available"] is False, "no default: none until enabled"
    assert 'id="speak"' not in c.get("/ask").text
    users.set_guest(voices=[SYNTH_IT])
    assert c.get("/ask/voice").json()["output"]["available"] is True
    assert 'id="speak"' in c.get("/ask").text
    assert 'id="speak"' in c.get("/ask", headers=ADMIN).text, "an admin is read to in any voice"


def test_every_reader_route_says_who_is_asking():
    """A route that forgot to say would read a recorded voice to anyone (the
    library default is the admin's, for the node's own callers)."""
    root = Path(api.__file__).parents[1]
    watched = {"synthesize_timed", "synthesize", "voices", "offered", "choose"}
    missing = []
    for name in ("surfaces/api.py", "surfaces/web.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for call in ast.walk(tree):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr in watched
                    and isinstance(call.func.value, ast.Name) and call.func.value.id in ("speech", "voice")
                    and not any(k.arg == "admin" for k in call.keywords)):
                missing.append(f"{name}:{call.lineno} {call.func.value.id}.{call.func.attr}")
    assert not missing, missing


def test_no_recorded_voice_is_named_in_the_repository():
    """Which voices are recorded is the node's word, in its own platform.toml
    (2026-11-16): the code, the docs and the tests name none."""
    import subprocess
    root = Path(api.__file__).resolve().parents[2]
    out = subprocess.run(["git", "grep", "-n", "-i", "-I", "-E", "voice-profiles/1c834741|tools/voices/"],
                         cwd=root, capture_output=True, text=True, check=False)
    hits = [line for line in out.stdout.splitlines() if not line.startswith("tests/test_voice_roles.py:")]
    assert not hits, hits
