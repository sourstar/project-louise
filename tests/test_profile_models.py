"""tools/profile_models.py: what it derives from a profile (the load bounds
app/engines/model_load.py reads) and the texts it sends."""
from tools import profile_models as pm


def test_a_bound_is_three_times_the_slowest_load_never_under_30_s():
    profile = {"models": {
        "vega-granite": {"cold": [{"s": 6.7, "status": 200}, {"s": 6.9, "status": 200}]},
        "louise-translate-madlad": {"cold": [{"s": 38.0, "status": 200},
                                             {"s": 16.8, "status": 200}]},
        "broken": {"cold": [{"s": 1.0, "status": 500}]},
    }}
    got = pm.bounds(profile, "x.json")["models"]
    # granite: the earlier first load from disk (9.2 s) is the slowest -> 27.6 -> floor 30
    assert got["vega-granite"] == {"cold_max_s": 9.2, "load_timeout_s": 30}
    # madlad: 38.0 s today -> 114 -> rounded up to 115
    assert got["louise-translate-madlad"] == {"cold_max_s": 38.0, "load_timeout_s": 115}
    assert "broken" not in got, "no successful cold start, no bound: the node default applies"


def test_texts_are_cut_to_the_size_asked():
    texts = pm.Texts()
    for n in (20, 300, 1000, 3000):
        for t in texts.take(4, n):
            assert 0.8 * n <= len(t) <= n


# ---- today's models (München, 2026-12-21: the 10-09 list refused them) ----------

def test_every_model_of_today_has_its_kind_by_the_name_rule():
    assert pm.kind_of("vega-nemotron-3-embed-1b") == "vega-embed"
    assert pm.kind_of("vega-medcpt-article-ov") == "vega-pairs"
    assert pm.kind_of("louise-rerank-nemotron-1b") == "rerank"
    assert pm.kind_of("louise-rerank-nemotron-1b-q8") == "rerank"
    assert pm.kind_of("louise-chat-qwen3.5-9b-q4-p0") == "chat"
    assert pm.kind_of("louise-chat-qwen3.6-35b-a3b") == "chat"
    assert pm.kind_of("louise-describe-qwen3.5-9b") == "chat"
    assert pm.kind_of("louise-translate-madlad") == "translate"
    assert pm.kind_of("louise-speech-b70") == "stt"
    assert pm.kind_of("louise-tts-omnivoice") == "tts"
    assert pm.kind_of("silero-vad") is None, "an operator's own or the VAD: not profiled unasked"


def test_unasked_every_known_model_listed_is_profiled_the_voice_last_tts_before_stt():
    listed = ["louise-speech-b70", "silero-vad", "louise-tts-omnivoice", "vega-nemotron-3-embed-1b",
              "louise-chat-qwen3.5-9b-q4-p0", "louise-rerank-nemotron-1b"]
    assert list(pm.chosen(listed, [])) == [
        "vega-nemotron-3-embed-1b", "louise-rerank-nemotron-1b", "louise-chat-qwen3.5-9b-q4-p0",
        "louise-tts-omnivoice", "louise-speech-b70"]
    assert pm.chosen(listed, ["louise-speech-b70", "x"]) == {"louise-speech-b70": "stt", "x": None}


class _Api:
    def __init__(self, answer: bytes = b"{}") -> None:
        self.sent: list[tuple] = []
        self.answer = answer

    def post(self, path, body, timeout=600):
        self.sent.append((path, body))
        return 200, self.answer

    def post_form(self, path, fields, file, timeout=600):
        self.sent.append((path, fields, file))
        return 200, b'{"text": ""}'


def test_speech_to_text_hears_the_speech_just_synthesized_and_says_which():
    texts = pm.Texts()
    api = _Api()
    got = pm.call(api, "stt", "louise-speech-b70", {"seconds": 1}, texts)
    assert got["status"] == 200 and got["audio"] == "silence"
    speech = pm._wav(bytes(range(256)) * 50, rate=24_000)          # a synthesis' answer
    api.answer = speech
    pm.call(api, "tts", "louise-tts-omnivoice", {"chars": 60}, texts)
    path, body = api.sent[-1]
    assert path == "/v1/audio/speech" and body["model"] == "louise-tts-omnivoice"
    assert "voice" not in body, "unasked, the model's own voice"
    got = pm.call(api, "stt", "louise-speech-b70", {"seconds": 2}, texts)
    assert got["audio"] == "synthesized speech"
    path, fields, (name, clip, ctype) = api.sent[-1]
    assert path == "/v1/audio/transcriptions" and fields == {"model": "louise-speech-b70"}
    import io, wave
    with wave.open(io.BytesIO(clip)) as w:
        assert (w.getframerate(), w.getnframes()) == (24_000, 48_000), "the clip, repeated to 2 s"


def test_a_synthesis_that_is_no_wav_is_not_kept():
    texts = pm.Texts(voice="it-speaker")
    api = _Api(b"not a wav")
    pm.call(api, "tts", "louise-tts-omnivoice", {"chars": 20}, texts)
    assert api.sent[-1][1]["voice"] == "it-speaker"
    assert texts.speech is None and texts.audio(1)[1] == "silence"


def test_the_form_is_rfc_7578_as_a_parser_reads_it():
    from email.parser import BytesParser
    body, ctype = pm.form_data({"model": "m"}, ("clip.wav", b"RIFF\r\n--x", "audio/wav"))
    msg = BytesParser().parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
    parts = {p.get_param("name", header="content-disposition"): p for p in msg.get_payload()}
    assert parts["model"].get_payload() == "m"
    assert parts["file"].get_filename() == "clip.wav"
    assert parts["file"].get_payload(decode=True) == b"RIFF\r\n--x"


def test_a_profile_of_some_models_keeps_the_others_bounds_and_the_35b_load_from_disk():
    previous = {"source": "deploy/vega/profile/2026-10-09.json", "models": {
        "vega-granite": {"cold_max_s": 9.2, "load_timeout_s": 30},
        "vega-bge-m3": {"cold_max_s": 11.9, "load_timeout_s": 40},
        "louise-chat-qwen3.6-35b-a3b": {"cold_max_s": 99.2, "load_timeout_s": 300,
                                        "source": "the node, 2026-11-25"}}}
    profile = {"models": {
        "vega-bge-m3": {"cold": [{"s": 4.0, "status": 200}]},
        "louise-chat-qwen3.6-35b-a3b": {"cold": [{"s": 40.0, "status": 200}]},
        "louise-speech-b70": {"cold": [{"s": 20.0, "status": 200}]}}}
    got = pm.bounds(profile, "new.json", previous)["models"]
    assert got["vega-granite"] == {"cold_max_s": 9.2, "load_timeout_s": 30,
                                   "source": "deploy/vega/profile/2026-10-09.json"}
    assert got["vega-bge-m3"] == {"cold_max_s": 11.9, "load_timeout_s": 40}, \
        "measured now: the slowest of today's and the first load from disk"
    assert got["louise-chat-qwen3.6-35b-a3b"] == {"cold_max_s": 99.2, "load_timeout_s": 300}
    assert got["louise-speech-b70"] == {"cold_max_s": 20.0, "load_timeout_s": 60}


def test_today_a_measured_model_is_bounded_by_this_profile_alone():
    profile = {"models": {"louise-chat-qwen3.6-35b-a3b": {"cold": [{"s": 37.4, "status": 200},
                                                                   {"s": 8.0, "status": 200}]}}}
    got = pm.bounds(profile, "gen5.json", None, earlier=False)
    assert got["models"]["louise-chat-qwen3.6-35b-a3b"] == {"cold_max_s": 37.4, "load_timeout_s": 115}
    assert "load from disk" in got["rule"] and "vega.md" not in got["rule"]
