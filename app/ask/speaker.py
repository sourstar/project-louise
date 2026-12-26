"""SPEAKER RECOGNITION: which enrolled reader asked a spoken question
(docs/notes/speechbrain-stt-and-speaker-id.md §3.1 and §3.3; operator,
2026-12-09: "Build step 2").

IT IS NEVER A LOGIN. The node clones voices, and any replay plays "Anna", so
the token stays the only authority (07 §7.4; voice-greeting-and-speaker-id.md
§2). A name chooses only the greeting, the voice read in — among those the
TOKEN's account may hear (`users.voices_allowed`) — and the reader's own
toggles (`effects`). Never a role, a hidden collection or any access: nothing
here returns a viewer, and nothing here is read by app/ask/auth.py or
app/ask/viewing.py.

OFF UNTIL NAMED. `[models] speaker` in platform.toml names the encoder
(`settings`); unset, nothing is offered, called or logged, and a reader who
asks is told in plain words (`OFF`, CLAUDE.md RULE 2).

THE ENCODER (§3.3 item 1): LocalAI's `POST /v1/voice/embed`, its HTTP route
onto the backend's VoiceEmbed (localai.io/docs/models/capabilities/audio/
voice-recognition, LocalAI v5.2): `{"model", "audio"}` — audio a URL, raw
base64 or a data URI; here a `data:audio/wav;base64,` WAV of 16-bit samples
at 16 kHz, mono — answered `{"embedding": [float], "dim", "model"}`. The
vector is L2-normalised here whatever the backend says (`embed`).
LocalAI's register, identify and forget are NOT used: Louise keeps the
vectors itself (app/ask/voiceprints.py), and compares them itself — N ≤ 10
cosines.

IDENTIFICATION (§3.3 item 5) runs beside the STT, in a thread, bounded at
IDENTIFY_TIMEOUT_S, and NEVER DELAYS THE TRANSCRIPT: the transcript's answer
takes what the identification has by then, else "unknown"
(`Identification.decided`).

COMPARED ONLY ON A QUESTION (architecture's read of 08ccf934, R1). Whether an
utterance is a question addressed to the page is known only from its
transcript, so the EMBED runs on every utterance of 1.5 s or more that
hands-free overhears — the radio, other people in the room: one encoder
call per utterance, and the speaker model pinned while the microphone is
open. That is the accepted price of never delaying the transcript. The
thread keeps only that probe; it is COMPARED with the voiceprints — at most
ten cosines — in `decided`, which /ask/voice/heard calls for a question
only. An overheard utterance or a command is never compared, never named,
and its probe is dropped with the request.

A name is taken where the best cosine is at least `[speaker] threshold` and
beats the second by `[speaker] margin`; both provisional, favouring
"unknown" — a wrong name is the error a reader notices. One line per
question, names and scores only (`Decision.line`).
"""
from __future__ import annotations

import base64
import hashlib
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Sequence

from app.store import config, platform_config
from app.engines import httpc
from app.ask import speaker_texts, voiceprints

#: one enrolment clip's embedding: the model may have to load first
ENROL_TIMEOUT_S = 60.0
#: one question's embedding (§3.3 item 5)
IDENTIFY_TIMEOUT_S = 2.0
#: under this much speech a question is not compared (§3.3 item 5)
MIN_SPEECH_S = 1.5
RATE = 16000
JSON = "application/json"

#: what a reader is told where the node names no speaker model (RULE 2)
OFF = ("Speaker recognition is not set up on this node: it names no speaker model. "
       "An administrator sets one (platform.toml [models] speaker, or the System page's Models).")

#: THE CONSENT TEXT Settings shows before it records; its sha256 is kept with
#: the voiceprint, as a licence acknowledgement keeps its terms' (invariant 9).
#: Changing a word changes the hash: an enrolment must name the text in force.
#: THE CONSENT TEXTS, one per language the Ask page offers, at most three
#: short sentences each (app/ask/speaker_texts.py; §3.3 item 3, the guided flow,
#: 2026-12-10). English is the default; every language's text is accepted
#: and the voiceprint keeps the sha256 of the one shown.
CONSENT_TEXT = speaker_texts.CONSENT["en"]


def consent_sha256(text: str = CONSENT_TEXT) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def consents() -> dict[str, dict[str, str]]:
    """Every language's consent text and its sha256, as the page shows them."""
    return {lang: {"text": t, "sha256": consent_sha256(t)} for lang, t in speaker_texts.CONSENT.items()}


def companion_consents() -> dict[str, dict[str, str]]:
    """The text a companion agrees to, on the phone of the account that keeps the voiceprint."""
    return {lang: {"text": t, "sha256": consent_sha256(t)} for lang, t in speaker_texts.COMPANION.items()}


def consent_accepted(sha: str, companion: bool = False) -> bool:
    """Whether `sha` is the sha256 of one of the consent texts in force:
    a companion's own, or a reader's, never one for the other."""
    sha = (sha or "").strip().lower()
    return any(sha == c["sha256"] for c in (companion_consents() if companion else consents()).values())


class EmbedFailed(Exception):
    """The encoder gave no vector to read; the message says why (never audio)."""


@dataclass(frozen=True)
class Settings:
    model: str
    threshold: float
    margin: float
    enrol_min: float


def settings() -> Settings | None:
    """THE resolution of speaker recognition: None where `[models] speaker`
    names no model — then nothing is offered, called or logged."""
    model = config.speaker_model()
    if not model:
        return None
    s = platform_config.seen().speaker
    return Settings(model=model, threshold=s.threshold, margin=s.margin, enrol_min=s.enrol_min)


def server() -> str:
    """The model server the speaker encoder runs on: the speech models' own,
    CHAT_URL's (app/ask/voice.py `server`)."""
    from app.ask import voice
    return voice.server().rstrip("/")


# ---- the vectors --------------------------------------------------------------

def normalised(v: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    if not n or not math.isfinite(n):
        raise EmbedFailed("the vector has no length")
    return [x / n for x in v]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Of two L2-normalised vectors of one encoder: their dot product."""
    if len(a) != len(b):
        return -1.0
    return sum(x * y for x, y in zip(a, b))


def mean(vectors: Sequence[Sequence[float]]) -> list[float]:
    """The normalised mean of normalised vectors: the voiceprint (§3.3 item 3)."""
    n = len(vectors)
    return normalised([sum(col) / n for col in zip(*vectors)])


def _wav_uri(frames: bytes) -> str:
    from app.ask import transcribe
    return "data:audio/wav;base64," + base64.b64encode(transcribe.wav(frames)).decode("ascii")


def embed(frames: bytes, *, model: str | None = None, url: str | None = None,
          timeout_s: float = ENROL_TIMEOUT_S) -> list[float]:
    """THE ONE CALL OF THE SPEAKER ENCODER: `frames` (16-bit samples, 16 kHz,
    mono) as one L2-normalised voice vector. Raises EmbedFailed with a reason
    that names no audio and no vector."""
    if model is None:
        s = settings()
        if s is None:
            raise EmbedFailed("no speaker model is set")
        model = s.model
    url = (url or server()).rstrip("/")
    try:
        r = httpc.post(f"{url}/v1/voice/embed", json={"model": model, "audio": _wav_uri(frames)},
                       headers={"Content-Type": JSON}, timeout=timeout_s)
    except Exception as e:   # noqa: BLE001 — "unknown", with the reason in the line
        raise EmbedFailed(type(e).__name__) from None
    if r.status_code != 200:
        raise EmbedFailed(f"HTTP {r.status_code}")
    try:
        got = r.json()
        vec = [float(x) for x in got["embedding"]]
    except (ValueError, KeyError, TypeError):
        raise EmbedFailed("the answer has no embedding") from None
    if not vec or not all(math.isfinite(x) for x in vec):
        raise EmbedFailed("the embedding is empty or not finite")
    from app.engines import model_use
    model_use.touch(url, model)                 # a voice embedded (app/engines/model_use.py)
    return normalised(vec)


# ---- the decision -------------------------------------------------------------

@dataclass(frozen=True)
class Decision:
    #: the reader's account name, or None: "unknown"
    name: str | None
    #: why "unknown" (`margin`, `threshold`, `timeout`, `late`, `short`, `error`, `none`), "" for a name
    why: str = ""
    best: tuple[str, float] | None = None
    second: tuple[str, float] | None = None
    seconds: float = 0.0
    ms: float = 0.0
    #: the companion's name, where the voice is one's the asking account keeps:
    #: `name` is None then, for a companion is no account and has no settings
    companion: str | None = None

    def line(self) -> str:
        """The one line of a question (§3.3 item 5): the best and second
        scores, the decision, seconds of speech and ms. Accounts' names only:
        never a companion's, never a vector."""
        def score(x: tuple[str, float] | None) -> str:
            return f"{x[0]} {x[1]:.3f}" if x else "none"
        verdict = self.name or ("a companion" if self.companion else f"unknown ({self.why})")
        return (f"{time.strftime('%H:%M:%S')} [voice] speaker {verdict}: best {score(self.best)}, "
                f"second {score(self.second)}, {self.seconds:.1f} s of speech, {round(self.ms)} ms")


def decide(probe: Sequence[float], prints: Sequence[voiceprints.Voiceprint], threshold: float,
           margin: float) -> Decision:
    """The best enrolled voice, taken only at `threshold` or over and by
    `margin` over the second; else "unknown". A companion who has an account
    too, under the same name, is not their own rival."""
    ranked = sorted(((vp, cosine(probe, vp.vector)) for vp in prints), key=lambda x: -x[1])
    first = ranked[0][0] if ranked else None
    scored = [(vp.label, c) for vp, c in ranked if vp is first or not (
        (vp.owner or first.owner) and voiceprints.as_said(vp.name) == voiceprints.as_said(first.name))]
    if not scored:
        return Decision(None, "none")
    best = scored[0]
    second = scored[1] if len(scored) > 1 else None
    if best[1] < threshold:
        return Decision(None, "threshold", best, second)
    if second is not None and best[1] - second[1] < margin:
        return Decision(None, "margin", best, second)
    if first.owner:
        return Decision(None, "", best, second, companion=first.name)
    return Decision(first.name, "", best, second)


def candidates(model: str, owner: str | None = None) -> list[voiceprints.Voiceprint]:
    """The voiceprints a question is compared with: those in `model`'s
    vectors (another encoder's never compare) of ACTIVE accounts — a revoked
    or expired account is kept but never named — and, for a question of account
    `owner`, of the companions it keeps, no other account's."""
    from app.ask import users
    try:
        active = {u.name for u in users.load() if u.state() == "active"}
    except users.UserError:
        return []
    return ([vp for vp in voiceprints.every() if vp.encoder == model and vp.name in active]
            + [vp for vp in (voiceprints.companions(owner) if owner in active else []) if vp.encoder == model])


class Identification:
    """One spoken utterance's identification: `hear` hands it the speech
    (app/ask/transcribe.py calls it beside the STT) and returns at once; the
    thread only EMBEDS it. `decided` — called for a question only — compares
    the probe with the voiceprints, without waiting for the thread."""

    def __init__(self, s: Settings, prints: list[voiceprints.Voiceprint], url: str | None = None) -> None:
        self.settings, self.prints, self.url = s, prints, url
        self._done = threading.Event()
        #: the utterance's voice vector, once embedded; never compared until `decided`
        self._probe: list[float] | None = None
        #: why there is no probe: short, timeout, error
        self._why = ""
        self._t0: float | None = None
        self._seconds = 0.0

    def hear(self, frames: bytes) -> None:
        """Start, in a thread of its own: the question's speech embedded and
        compared. Never raises, never blocks."""
        if self._t0 is not None:
            return
        self._t0 = time.perf_counter()
        self._seconds = len(frames) / 2 / RATE
        if self._seconds < MIN_SPEECH_S:
            self._finish(None, "short")
            return
        threading.Thread(target=self._run, args=(frames,), name="speaker-id", daemon=True).start()

    def _run(self, frames: bytes) -> None:
        from app.ask import speech, transcribe
        url = (self.url or server()).rstrip("/")
        try:
            # the encoder stays loaded while a reader speaks, as the STT does
            with speech.pinned(url, [self.settings.model], transcribe.HOLDER):
                probe = embed(frames, model=self.settings.model, url=url, timeout_s=IDENTIFY_TIMEOUT_S)
        except EmbedFailed as e:
            self._finish(None, "timeout" if "Timeout" in str(e) else "error")
            return
        except Exception:   # noqa: BLE001 — a thread that dies says "unknown", never a name
            self._finish(None, "error")
            return
        self._finish(probe)             # kept, not compared: that is `decided`'s, on a question

    def _finish(self, probe: list[float] | None, why: str = "") -> None:
        self._probe, self._why = probe, why
        self._done.set()

    def decided(self) -> Decision:
        """THE COMPARISON, for a question only (the caller's to know): what
        the probe gives NOW — the transcript never waits for it. A question
        whose speech never came is "unknown (none)", one still being embedded
        "unknown (late)"."""
        ms = 0.0 if self._t0 is None else (time.perf_counter() - self._t0) * 1000.0
        if self._t0 is None:
            return Decision(None, "none")
        if not self._done.is_set():
            return Decision(None, "late", seconds=self._seconds, ms=ms)
        if self._probe is None:
            return Decision(None, self._why or "error", seconds=self._seconds, ms=ms)
        d = decide(self._probe, self.prints, self.settings.threshold, self.settings.margin)
        return Decision(d.name, d.why, d.best, d.second, self._seconds, ms, d.companion)


def identification(url: str | None = None, owner: str | None = None) -> Identification | None:
    """A spoken question's identification, or None where there is nothing to
    do — no speaker model, or no voiceprint of its encoder: then no call is
    made and no line is written (§3.3 item 5: "only where a voiceprint
    exists")."""
    s = settings()
    if s is None:
        return None
    prints = candidates(s.model, owner)
    return Identification(s, prints, url) if prints else None


def effects(viewer: Any, name: str) -> dict:
    """WHAT A NAME CHANGES (§3.3 item 6), and nothing else: the named reader's
    voice — only where the TOKEN's account may hear it (`voices_allowed` of
    the viewer, never of the name) — and the named reader's own toggles. The
    greeting takes the name itself. Never a role, a hidden collection or any
    access: the viewer is not changed, nor anything it reads."""
    from app.ask import users
    allowed = users.voices_allowed(viewer)
    v = users.voice_of(name)
    return {"voice": v if v and (allowed is None or v in allowed) else None,
            "phrases": users.phrases_of(name), "followups": users.followups_of(name)}
