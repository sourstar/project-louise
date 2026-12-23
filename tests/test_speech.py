"""Speech for the programs that read Louise aloud (app/ask/speech.py; operator,
2026-11-06, 2026-11-07): nothing in square brackets read, in whatever shape
the answer's language writes its citations; one voice for every language;
the model kept loaded while sentences come."""
import time

import pytest
from fastapi.testclient import TestClient

from app.surfaces import api
from app.ask import speech
from tests.deposit.test_deposit_identity import node  # noqa: F401

VOICE_A = "localai://voice-profiles/aaaa1111"
PROFILES = [{"name": "Voice B", "language": "it-IT", "voice": "localai://voice-profiles/bbbb2222",
             "created_at": "2026-10-16T22:20:25Z"},
            {"name": "Voice A", "language": "it-IT", "voice": VOICE_A, "created_at": "2026-10-06T17:11:09Z"}]


@pytest.mark.parametrize("text, said", [
    ("Dante wrote it [3].", "Dante wrote it."),
    ("Dante [3] [4] [5] and Petrarch [7].", "Dante and Petrarch."),
    ("It is [3]-[5] there.", "It is there."),
    ("See [3,4] and [6-8].", "See and."),
    ("A record [gutenberg:1001], quoted.", "A record, quoted."),
    ("Chapter [IV] and a list [a] are not read either.", "Chapter and a list are not read either."),
    # French answers (operator 2026-11-07: "[7] the number is pronounced")
    ("Selon la loi [7], c'est vrai.", "Selon la loi, c'est vrai."),
    ("C'est vrai [7 ; 8].", "C'est vrai."),
    ("C'est vrai [7 et 8] et [9, 10 et 11].", "C'est vrai et."),
    ("C'est vrai [ 7 ].", "C'est vrai."),
    ("C'est vrai\u202f[7] !", "C'est vrai!"),
    ("C'est vrai [réf. 7] [source 8] [n° 9].", "C'est vrai."),
    ("C'est vrai \\[7\\].", "C'est vrai."),
    ("C'est vrai 【7】【8】.", "C'est vrai."),
    ("La legge [art. 3] resta.", "La legge resta."),
    ("Selon [Dupont, 1998, p. 7 ; voir aussi 9], c'est vrai.", "Selon, c'est vrai."),
    ("Avant [7]–[9], [10] ; après.", "Avant; après."),
])
def test_the_citations_are_not_read(text, said):
    assert speech.speakable(text) == said


def test_a_citation_before_a_bracket_or_a_parenthesis_gets_a_space_even_across_chunks():
    """Open WebUI reads "[3][4]" and "[3](…)" as links and speaks "3"."""
    assert speech.spaced_citations("Dante [3][4][5].") == "Dante [3] [4] [5]."
    assert speech.spaced_citations("[4] then", tail="Dante [3]") == " [4] then"
    assert speech.spaced_citations("Dante [3](art. 2).") == "Dante [3] (art. 2)."
    assert speech.spaced_citations("(art. 2)", tail="Dante [3]") == " (art. 2)"
    assert speech.spaced_citations("vrai [7][réf. 8] [7 ; 8](x)") == "vrai [7] [réf. 8] [7 ; 8] (x)"
    assert speech.spaced_citations("f. 7][8]", tail="vrai [ré") == "f. 7] [8]", "a citation split in two"
    assert speech.spaced_citations("[link][ref] and a[1]") == "[link][ref] and a[1]"
    assert speech.spaced_citations("a list (b) [Dante](x)") == "a list (b) [Dante](x)", "a link stays a link"


def test_a_stream_spaces_what_its_chunks_split():
    """The answer's stream through spaced_citations chunk by chunk, with the
    tail /v1 keeps, says what the whole text spaced at once says."""
    text = "Vrai [réf. 7][8] et [9](art. 2) ; [Dante](x) [10][11]."
    for size in (1, 2, 3, 5, 8):
        tail, out = "", []
        for i in range(0, len(text), size):
            v = speech.spaced_citations(text[i:i + size], tail)
            tail = (tail + v)[-speech.TAIL:]
            out.append(v)
        assert "".join(out) == speech.spaced_citations(text), size


@pytest.mark.parametrize("text, lang", [
    ("La Divina Commedia è stata scritta da Dante, ed è il poema della lingua italiana.", "it"),
    ("The Divine Comedy was written by Dante in the early fourteenth century.", "en"),
    ("Die Göttliche Komödie ist das Hauptwerk von Dante und wird in der Schule gelesen.", "de"),
    ("Dante.", None),
    # München, 2026-11-24, #721's first hour live: no language, so the Italian voice read it
    ("Das Dekret tritt am Tag nach seiner Veröffentlichung im Amtsblatt in Kraft.", "de"),
    ("Der Vertrag wurde 1957 in Rom unterzeichnet.", "de"),
    ("Goethe wurde 1749 in Frankfurt geboren.", "de"),
    ("Die Verordnung gilt ab dem ersten Januar.", "de"),
    ("Il decreto entra in vigore il giorno successivo alla pubblicazione.", "it"),
    ("L'articolo 5 stabilisce i diritti dell'interessato.", "it"),
    ("Dante nacque a Firenze nel 1265.", "it"),
    ("The regulation enters into force on the day after its publication.", "en"),
    ("Dante was born in Florence in 1265.", "en"),
    ("Le décret entre en vigueur le lendemain de sa publication au Journal officiel.", "fr"),
    ("Dante est né à Florence en 1265.", "fr"),
    ("El decreto entra en vigor el día siguiente al de su publicación.", "es"),
    ("O decreto entra em vigor no dia seguinte ao da sua publicação.", "pt"),
    # one word is no language: a title, a name, a place and a year
    ("Die Hard", None), ("The Guardian", None), ("Le Monde", None), ("Los Angeles", None),
    ("Roma, 1957.", None), ("OK", None),
    # a word two languages share does not decide between them
    ("They will die in the war.", "en"),
])
def test_the_language_is_told_by_its_commonest_words(text, lang):
    assert speech.language(text) == lang, speech.language_scores(text)


def test_no_sentence_is_given_the_wrong_language_for_want_of_words():
    """Too short to tell is None — the answer it is part of then says
    (`context`) — never a neighbour's language: a wrong language is a wrong
    voice and a wrong reading of every number."""
    close = ["Dante nació en Florencia en 1265.",                       # es 1.0, fr 1.0
             "L'article 5 fixe les droits de la personne concernée."]   # fr, with es close behind
    for text in close:
        assert speech.language(text) in (None, "es" if "nació" in text else "fr"), speech.language_scores(text)


def test_one_voice_for_every_language():
    """Operator, 2026-11-07: "Use the same omnivoice voice for all the
    languages" — French had no profile and got the model's own voice, a
    different speaker at every sentence."""
    assert speech.voice_for(VOICE_A, PROFILES) == VOICE_A
    assert speech.voice_for("localai://voice-profiles/bbbb2222", PROFILES) == "localai://voice-profiles/bbbb2222"
    assert speech.voice_for(None, PROFILES) == VOICE_A, "none asked: the first profile recorded"
    assert speech.voice_for("alloy", PROFILES) == "alloy", "a model's named voice is kept"
    assert speech.voice_for(None, []) is None, "no profile: the model's own"


@pytest.fixture
def server(monkeypatch):
    calls, pins = [], []

    class R:
        def __init__(self, status, content=b"", ctype="audio/wav", data=None):
            self.status_code, self.content, self.headers, self._data = status, content, {"content-type": ctype}, data

        def json(self):
            return self._data

    monkeypatch.setattr(speech.httpc, "get", lambda url, **kw: R(200, data={"data": PROFILES}))
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append((url, json)) or R(200, b"RIFF"))
    monkeypatch.setattr(speech.model_pins, "hold", lambda url, model, holder: pins.append(("hold", model, holder)) or True)
    monkeypatch.setattr(speech.model_pins, "release", lambda holder: pins.append(("release", holder)))
    monkeypatch.setattr(speech, "_profiles", (0.0, []))
    monkeypatch.setattr(speech, "IDLE_S", 0.2)
    return calls, pins


def test_a_sentence_is_relayed_clean_in_its_language_s_voice_and_the_model_stays_pinned(server):
    calls, pins = server
    for text in ("Buonasera, la Divina Commedia è di Dante [3][4].", "E il poema della lingua italiana [5]."):
        got = speech.synthesize({"model": "omnivoice-cpp", "input": text, "voice": VOICE_A}, url="http://ai:8080")
        assert got == (200, b"RIFF", "audio/wav")
    assert [c[0] for c in calls] == ["http://ai:8080/v1/audio/speech"] * 2
    assert calls[0][1] == {"model": "omnivoice-cpp", "input": "Buonasera, la Divina Commedia è di Dante.",
                           "voice": VOICE_A, "language": "it"}
    english = speech.synthesize({"model": "omnivoice-cpp", "input": "The poem was written by Dante [1].",
                                 "voice": VOICE_A}, url="http://ai:8080")
    assert english[0] == 200 and calls[-1][1]["voice"] == VOICE_A and calls[-1][1]["language"] == "en"
    for text in ("La Divine Comédie est le poème de Dante [7 ; 8].", "Elle est écrite en toscan [9]."):
        speech.synthesize({"model": "omnivoice-cpp", "input": text}, url="http://ai:8080")
    assert [c[1]["voice"] for c in calls[-2:]] == [VOICE_A, VOICE_A], "the same voice, sentence after sentence"
    assert calls[-2][1]["input"] == "La Divine Comédie est le poème de Dante."
    assert pins == [("hold", "omnivoice-cpp", "speech")] * 5, "pinned from the first sentence, not released between"
    time.sleep(0.5)
    assert pins[-1] == ("release", "speech"), "released once the sentences stop"


def test_a_reading_yields_its_pin_to_a_person_s_search(server, monkeypatch):
    """Operator, 2026-12-23: "the question goes first" — a Wikidata search's
    Nemotron waited on omnivoice "pinned by work in flight" while an answer
    was read aloud, each sentence pinning the voice again."""
    from app.rage import dispatch
    calls, pins = server
    monkeypatch.setattr(speech.model_pins, "node_event", lambda level, text: None)
    say = {"model": "omnivoice-cpp", "input": "La Divina Commedia è di Dante.", "voice": VOICE_A}
    speech.synthesize(dict(say), url="http://ai:8080")
    assert pins == [("hold", "omnivoice-cpp", "speech")]
    with dispatch.searching():
        assert dispatch.searching_now()
        speech.synthesize(dict(say), url="http://ai:8080")
        assert pins[1:] == [("release", "speech")], "no new pin; released at the sentence's end, not IDLE_S later"
        speech.synthesize(dict(say), url="http://ai:8080")
        assert pins[2:] == [("release", "speech")]
    assert not dispatch.searching_now()
    speech.synthesize(dict(say), url="http://ai:8080")
    assert pins[3] == ("hold", "omnivoice-cpp", "speech"), "the search over: the reading pins again"
    assert len(calls) == 4, "every sentence is still spoken"


def test_a_sentence_running_when_the_search_starts_keeps_its_pin_until_it_ends(server, monkeypatch):
    from app.rage import dispatch
    _, pins = server
    monkeypatch.setattr(speech.model_pins, "node_event", lambda level, text: None)
    with dispatch.searching():
        with speech.pinned("http://ai:8080", ["omnivoice-cpp"], yields=True):
            pass                                    # spoken unpinned, released at its end
    assert pins == [("release", "speech")]
    pins.clear()
    with speech.pinned("http://ai:8080", ["omnivoice-cpp"], yields=True):
        with dispatch.searching():
            assert speech.release_idle() == [], "a call running keeps its pin"
            assert pins == [("hold", "omnivoice-cpp", "speech")]
    assert pins == [("hold", "omnivoice-cpp", "speech")], "its search had ended first: the idle timer releases it"


def test_a_microphone_clip_does_not_yield(server, monkeypatch):
    from app.rage import dispatch
    _, pins = server
    with dispatch.searching():
        with speech.pinned("http://ai:8080", ["vad", "stt"], "microphone"):
            pass
    assert pins == [("hold", "vad", "microphone"), ("hold", "stt", "microphone")]


def test_a_text_that_is_only_citations_is_refused(server):
    calls, _ = server
    assert speech.synthesize({"model": "m", "input": "[3][4]"}, url="http://ai")[0] == 400 and calls == []


def test_the_route_answers_audio(node, server, monkeypatch):  # noqa: F811
    # as an admin: a recorded voice is read to an admin only (2026-11-16, tests/test_voice_roles.py)
    from app.store import config
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    r = TestClient(api.app).post("/v1/audio/speech", json={"model": "omnivoice-cpp", "input": "Dante [1].",
                                                            "voice": VOICE_A}, headers={"X-Admin-Token": "sekrit"})
    assert r.status_code == 200 and r.content == b"RIFF" and r.headers["content-type"] == "audio/wav"


@pytest.mark.parametrize("text, said", [
    ("La Gallia fu conquistata da G. Cesare nel 58 a.C. Poi tornò.",
     "La Gallia fu conquistata da G Cesare nel 58 a.C. Poi tornò."),
    ("J. R. R. Tolkien wrote it.", "J R R Tolkien wrote it."),
    ("Il Prof. Rossi e il Dott. Bianchi.", "Il Prof Rossi e il Dott Bianchi."),
    ("art. 5 della legge n. 3", "art. 5 della legge n. 3"),
    ("Fine. Inizio [3].", "Fine. Inizio."),
    ("e.g. Rome", "e.g. Rome"),
])
def test_an_initial_or_a_title_before_a_name_loses_its_stop(text, said):
    """Operator, 2026-11-08: "G. Cesare" read with a long pause after "G.":
    the model reads a full stop as a sentence's end."""
    assert speech.speakable(text) == said


def test_the_route_says_the_synthesis_time_and_the_clip_length(node, server, monkeypatch):  # noqa: F811
    """`Server-Timing` (W3C) on /v1/audio/speech: the model server's call and
    the clip's length, to measure the reading's start and its pauses."""
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00\x00" * 12000)

    class R:
        status_code, content, headers = 200, buf.getvalue(), {"content-type": "audio/wav"}
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: R())
    from app.store import config
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    r = TestClient(api.app).post("/v1/audio/speech", json={"model": "omnivoice-cpp", "input": "Dante wrote it.",
                                                            "voice": VOICE_A}, headers={"X-Admin-Token": "sekrit"})
    timing = dict(part.strip().split(";dur=") for part in r.headers["server-timing"].split(","))
    assert r.status_code == 200 and float(timing["synth"]) >= 0 and float(timing["audio"]) == 500.0


def test_a_synthesis_holds_the_interactive_claim_and_no_gate(server, monkeypatch):
    """München, 2026-11-08: OmniVoice made a clip in 0.81 of its length
    alone and in up to 1.49 beside the corpus embedders. A synthesis is a
    person's query's last step: it holds the claim (corpus work stands
    aside, the clock pinned), and takes no gate it would share with the
    chat that writes the answer."""
    from contextlib import contextmanager
    from app.rage import dispatch
    seen, gates = [], []

    @contextmanager
    def question(linger=None, *, voice=False):
        seen.append(("question", linger))
        yield
    monkeypatch.setattr(dispatch, "question", question)

    @contextmanager
    def interactive(level):
        seen.append(("enter", level))
        yield
        seen.append(("leave", level))
    monkeypatch.setattr(dispatch, "interactive", interactive)
    monkeypatch.setattr(dispatch, "gate", lambda *a, **k: gates.append(a))
    calls, _ = server
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: (
        seen.append(("post", None)), calls.append((url, json)))[0] or type("R", (), {
            "status_code": 200, "content": b"RIFF", "headers": {"content-type": "audio/wav"}})())
    speech.synthesize({"model": "omnivoice-cpp", "input": "Dante wrote it."}, url="http://ai")
    assert seen == [("question", None), ("enter", dispatch.Level.CHAT), ("post", None),
                    ("leave", dispatch.Level.CHAT)], "the reading holds the card past each sentence"
    assert gates == [], "no gate: speech never waits behind the answer being written"


def test_a_readings_sentences_reach_the_backend_in_its_order(monkeypatch):
    """München, 2026-11-08: two sentences sent at once, and the speech
    backend (one clip at a time) made the SECOND first — the first sound
    waited 25.6 s, 15.0 s of it for sentence 1. Sentence n now waits for
    n - 1, whichever reaches the node first."""
    import threading
    import time as _t
    turns, order = speech.Turns(), []

    def sentence(n, delay):
        _t.sleep(delay)
        with turns.turn("r1", n):
            order.append(n)
            _t.sleep(0.05)
    a = threading.Thread(target=sentence, args=(0, 0.15))
    b = threading.Thread(target=sentence, args=(1, 0.0))     # arrives first
    a.start(); b.start(); a.join(5); b.join(5)
    assert order == [0, 1]
    with turns.turn("r2", 0) as waited:                      # another reading: no wait
        assert waited < 50


def test_a_sentence_whose_predecessor_never_comes_goes_after_a_bound(monkeypatch):
    monkeypatch.setattr(speech, "TURN_ARRIVE_S", 0.2)
    import time as _t
    t0 = _t.monotonic()
    with speech.Turns().turn("r", 3) as waited:
        pass
    assert 0.15 <= _t.monotonic() - t0 < 2 and waited >= 150


def test_the_reading_header_is_read_and_a_malformed_one_ignored():
    assert speech.reading_turn("ab12_-/7") == ("ab12_-", 7)
    assert speech.reading_turn("r1/3/last") == ("r1", 3) and speech.reading_last("r1/3/last")
    assert not speech.reading_last("r1/3") and not speech.reading_last(None) and not speech.reading_last("r1/3/x")
    for bad in (None, "", "x", "a/b", "a b/1", "a/123456", "x" * 65 + "/1"):
        assert speech.reading_turn(bad) == (None, None), bad


def test_a_sentence_made_once_is_answered_from_the_fast_drive_after_a_stop(server, monkeypatch, tmp_path):
    """Operator, 2026-11-09: "keep the buffering available even when I
    stop/start the speech". The same request — model, voice, language,
    words — is answered from the fast drive (LOUISE_CACHE_DIR) without the
    model; without a fast drive nothing is kept."""
    calls, _ = server
    body = {"model": "omnivoice-cpp", "input": "Dante wrote it in 1321.", "voice": VOICE_A}
    monkeypatch.setattr(speech.model_load, "backend_of", lambda url, model, max_age_s=None: "louise-engine-aaaa")
    monkeypatch.setattr(speech.config, "CACHE_DIR", None)
    speech.synthesize(dict(body), url="http://ai:8080")
    speech.synthesize(dict(body), url="http://ai:8080")
    assert len(calls) == 2, "no fast drive: every sentence asked of the model"
    monkeypatch.setattr(speech.config, "CACHE_DIR", str(tmp_path / "cache"))
    first = speech.synthesize_timed(dict(body), url="http://ai:8080")
    again = speech.synthesize_timed(dict(body), url="http://ai:8080")
    assert len(calls) == 3, "the second came from the fast drive"
    assert again[:3] == first[:3] == (200, b"RIFF", "audio/wav") and ("cache", 1.0) in again[3]
    other = speech.synthesize_timed({**body, "input": "Another sentence entirely."}, url="http://ai:8080")
    assert len(calls) == 4 and ("cache", 1.0) not in other[3]
    assert len(list((tmp_path / "cache" / "speech-clips").rglob("*.wav"))) == 2


def test_a_kept_clip_is_answered_only_for_the_engine_that_made_it(server, monkeypatch, tmp_path):
    """2026-11-26: the last word of a sentence was faded away at a full stop, by the ENGINE (its fade-out ran
    over the word). The kept clips are keyed on the request alone; a fixed engine would have been answered with
    the old one's clips for every sentence already read. Now the key is the request and the engine, as LocalAI
    names the model's backend; where it cannot be known, nothing kept is served."""
    calls, _ = server
    body = {"model": "omnivoice-cpp", "input": "Dante wrote it in 1321.", "voice": VOICE_A}
    monkeypatch.setattr(speech.config, "CACHE_DIR", str(tmp_path / "cache"))
    engine = ["louise-sycl-f16-llama-cpp-ed93e3c1b2e2-stack-7c301a7ba437"]
    monkeypatch.setattr(speech.model_load, "backend_of", lambda url, model, max_age_s=None: engine[0])
    speech.synthesize(dict(body), url="http://ai:8080")
    assert ("cache", 1.0) in speech.synthesize_timed(dict(body), url="http://ai:8080")[3]
    assert len(calls) == 1
    engine[0] = "louise-sycl-f16-llama-cpp-0123456789ab-stack-7c301a7ba437"     # the engine swapped
    again = speech.synthesize_timed(dict(body), url="http://ai:8080")
    assert len(calls) == 2 and ("cache", 1.0) not in again[3], "the new engine makes the sentence again"
    assert ("cache", 1.0) in speech.synthesize_timed(dict(body), url="http://ai:8080")[3], "and keeps it"
    # the model not loaded: the engine unknown before the call, nothing read; kept under the one that answered
    seen = iter([None, engine[0]])
    monkeypatch.setattr(speech.model_load, "backend_of", lambda url, model, max_age_s=None: next(seen))
    cold = speech.synthesize_timed({**body, "input": "A sentence asked of a model not loaded."}, url="http://ai:8080")
    assert len(calls) == 3 and ("cache", 1.0) not in cold[3]
    monkeypatch.setattr(speech.model_load, "backend_of", lambda url, model, max_age_s=None: engine[0])
    assert ("cache", 1.0) in speech.synthesize_timed({**body, "input": "A sentence asked of a model not loaded."},
                                                     url="http://ai:8080")[3]
    # never known: nothing kept, nothing served
    monkeypatch.setattr(speech.model_load, "backend_of", lambda url, model, max_age_s=None: None)
    for _ in range(2):
        assert ("cache", 1.0) not in speech.synthesize_timed(dict(body), url="http://ai:8080")[3]
    assert len(calls) == 5
    assert len(list((tmp_path / "cache" / "speech-clips").rglob("*.wav"))) == 3


def test_every_sentence_the_last_included_keeps_the_question_open_five_minutes(server, monkeypatch):
    """Operator, 2026-11-09 (docs/notes/ask-card-workflow.md spec 6): corpus
    work resumes when the reading has ended AND five minutes pass with no
    activity — the question's linger after every sentence, the last one
    included (it replaced the reading's 30 s and the last sentence's 0)."""
    from contextlib import contextmanager
    from app.rage import dispatch
    lingers = []

    @contextmanager
    def question(linger=None, *, voice=False):
        lingers.append(linger)
        yield
    monkeypatch.setattr(dispatch, "question", question)
    speech.synthesize_timed({"model": "omnivoice-cpp", "input": "Uno."}, url="http://ai", reading="r", n=0)
    speech.synthesize_timed({"model": "omnivoice-cpp", "input": "Due."}, url="http://ai", reading="r", n=1, last=True)
    assert lingers == [None, None] and dispatch.QUESTION_LINGER_S == 300.0


@pytest.mark.parametrize("text, said", [
    # operator, 2026-11-12: "asterisks are read" — Markdown is layout, never words
    ("**Dante** wrote *the* Commedia [1].", "Dante wrote the Commedia."),
    ("## Le opere\n- **Inferno**: il primo [2]\n- _Purgatorio_", "Le opere\nInferno: il primo\nPurgatorio"),
    ("1. Inferno\n2. Purgatorio", "1. Inferno\n2. Purgatorio"),
    ("Vedi [Dante](https://it.wikipedia.org/wiki/Dante_(poeta)) e snake_case_name.", "Vedi Dante e snake_case_name."),
    ("| Opera | Anno |\n|---|---|\n| Inferno | 1314 |", "Opera, Anno\n\nInferno, 1314"),
    ("> Nel mezzo del cammin\n\n---\n`codice` e ***molto*** ~~no~~", "Nel mezzo del cammin\n\ncodice e molto no"),
    ("5 \\* 3 = 15 e un asterisco * da solo", "5 3 = 15 e un asterisco da solo"),
])
def test_markdown_is_not_read(text, said):
    assert speech.speakable(text) == said
    assert "*" not in speech.speakable(text) and "#" not in speech.speakable(text)


# ---- the language a recorded voice speaks (operator, 2026-11-23: "change it
# accordingly to the language they have to speak otherwise they have a thick
# italian accent"): LocalAI takes the profile's own tag where the request names
# no language, and the profile's tag is the recording's ---------------------------

def test_a_short_sentence_is_spoken_in_the_language_of_its_answer(server):
    calls, _ = server
    context = "The poem was written by Dante in the fourteenth century. It is read in every school."
    speech.synthesize({"model": "omnivoice-cpp", "input": "Dante.", "voice": VOICE_A, "context": context},
                      url="http://ai:8080")
    sent = calls[-1][1]
    assert sent["language"] == "en", "the answer's language, where the sentence alone cannot say"
    assert "context" not in sent, "the answer so far is Louise's alone, never relayed"


def test_a_recorded_voice_is_never_left_to_its_profile_s_own_tag(server):
    calls, _ = server
    speech.synthesize({"model": "omnivoice-cpp", "input": "Dante.", "voice": VOICE_A}, url="http://ai:8080")
    assert calls[-1][1]["language"] == speech.AUTO, "no language known: the engine's auto, not the recording's"
    speech.synthesize({"model": "omnivoice-cpp", "input": "Dante.", "voice": VOICE_A, "language": "de"},
                      url="http://ai:8080")
    assert calls[-1][1]["language"] == "de", "the page's language stands"


def test_the_sentence_s_own_language_is_sent_not_the_language_the_answer_was_asked_in(server):
    """Operator, 2026-11-25: "the language/country tag must be aligned to the
    language to speak, otherwise the voice has always a thick italian accent".
    The Ask page sends the language the answer was ASKED in as `language`;
    until that day it was sent on as it came, and an English answer on a page
    set to Italian reached the model tagged Italian."""
    calls, _ = server
    english = "The poem was written by Dante in the fourteenth century and it is read in every school."
    speech.synthesize({"model": "omnivoice-cpp", "input": english, "voice": VOICE_A, "language": "it"},
                      url="http://ai:8080")
    assert calls[-1][1]["language"] == "en", "an English sentence is spoken as English"
    italian = "Il poema fu scritto da Dante nel Trecento ed è letto in tutte le scuole."
    speech.synthesize({"model": "omnivoice-cpp", "input": italian, "voice": VOICE_A, "language": "en-US"},
                      url="http://ai:8080")
    assert calls[-1][1]["language"] == "it"


def test_a_tag_with_a_country_is_sent_as_its_language(server):
    # the engine knows "it", "en", "de": to it "it-IT" or "en-GB" is NO language, and a cloned
    # voice then speaks in its recording's (München, 2026-11-25, from the engine's language map)
    calls, _ = server
    for tag, want in (("en-GB", "en"), ("it_IT", "it"), ("DE-at", "de"), ("fr", "fr")):
        speech.synthesize({"model": "omnivoice-cpp", "input": "Dante, 1321.", "voice": VOICE_A,
                           "language": tag}, url="http://ai:8080")
        assert calls[-1][1]["language"] == want, tag
    assert speech.primary("") is None and speech.primary(None) is None


def test_the_answer_around_a_short_sentence_says_more_than_the_tag(server):
    calls, _ = server
    context = "The poem was written by Dante in the fourteenth century. It is read in every school."
    speech.synthesize({"model": "omnivoice-cpp", "input": "Dante.", "voice": VOICE_A, "context": context,
                       "language": "it-IT"}, url="http://ai:8080")
    assert calls[-1][1]["language"] == "en", "the answer it is part of is English, whatever was asked for"
    assert speech.spoken_language("Dante.", "", "it-IT") == "it", "nothing around it: the tag, as a language"
    assert speech.spoken_language("Dante.") is None


def test_a_model_s_own_voice_is_sent_as_before(server):
    calls, _ = server
    speech.synthesize({"model": "kokoro", "input": "Dante.", "voice": "alloy"}, url="http://ai:8080")
    assert "language" not in calls[-1][1], "no profile, no tag to override: nothing added"


def _no_room_answer():
    class R:
        status_code, content, headers = 503, b'{"error": {"type": "no_room_on_device"}}', {
            "content-type": "application/json", "Retry-After": "1"}

        def json(self):
            return {"error": {"type": "no_room_on_device", "message": "the device has no room for the speech now"}}
    return R()


def test_a_sentence_the_card_refused_memory_makes_room_and_is_asked_once_more(server, monkeypatch):
    """Philippe's sentences, 2026-12-08: the speech model's backbone context
    is made for each sentence (1,024 rows for a 27.75 s clip) and the card
    refused it; the engine now answers 503 no_room_on_device (0036), and the
    reader's sentence is asked once more after the oldest idle model gave way
    — the operator's rule B, as for the chat."""
    from types import SimpleNamespace

    from app.engines import model_evict
    calls, _ = server
    answers = iter([_no_room_answer()])
    ok = type("R", (), {"status_code": 200, "content": b"RIFF",
                        "headers": {"content-type": "audio/wav"}, "json": lambda self: {}})()
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append((url, json)) or next(answers, ok))
    asked = []
    monkeypatch.setattr(model_evict, "room_for_refused", lambda url, model, protect=(): asked.append(
        (url, model)) or SimpleNamespace(fits=True))
    got = speech.synthesize({"model": "omnivoice-cpp", "input": "Dante wrote it.", "voice": VOICE_A},
                            url="http://ai:8080")
    assert got == (200, b"RIFF", "audio/wav")
    assert len(calls) == 2 and calls[0] == calls[1], "the same sentence, asked once more"
    assert asked == [("http://ai:8080", "omnivoice-cpp")]


def test_a_refused_sentence_is_asked_only_once_more_and_work_for_no_reader_unloads_nothing(server, monkeypatch):
    """Never twice: a second refusal is the answer (a deferral the page
    retries). The fillers (`background`) take nobody's room: their refusal
    comes back as it came."""
    from types import SimpleNamespace

    from app.engines import model_evict
    calls, _ = server
    monkeypatch.setattr(speech.httpc, "post", lambda url, json, **kw: calls.append(url) or _no_room_answer())
    asked = []
    monkeypatch.setattr(model_evict, "room_for_refused", lambda url, model, protect=(): asked.append(
        model) or SimpleNamespace(fits=True))
    status = speech._synthesize_call("http://ai", "omnivoice-cpp", {"model": "omnivoice-cpp", "input": "x"})[0]
    assert status == 503 and len(calls) == 2 and asked == ["omnivoice-cpp"]
    calls.clear(), asked.clear()
    status = speech._synthesize_call("http://ai", "omnivoice-cpp", {"model": "omnivoice-cpp", "input": "x"},
                                     background=True)[0]
    assert status == 503 and len(calls) == 1 and asked == [], "a filler unloads nobody's model"
