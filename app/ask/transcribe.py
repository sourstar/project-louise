"""Speech to text for the Ask page's microphone, and for any client of
OpenAI's `POST /v1/audio/transcriptions` (operator, 2026-11-07: "voice
support in Louise's web GUI").

The upload is relayed to the node's model server (app/ask/voice.py `server`,
CHAT_URL's — LocalAI) with the node's speech-to-text model where the
request names none (`[speech] stt_model`), after what only Louise adds:

- SILENCE IS NOT SENT. Where the node sets a voice-activity model
  (`[speech] vad_model`), a clip in the page's own form — a WAV of 16-bit
  samples at 16 kHz, mono — is asked of LocalAI's `POST /v1/vad` first, and
  only its speech goes on: the segments in order, GAP_S of silence between
  two. A clip with no speech in it is answered with an empty text and the
  speech-to-text model is not called: Whisper writes words into silence
  ("Thank you for watching" is the known one), and a breath or a room's
  hum is not a question. Any other audio goes on untouched. The answer's
  `Louise-VAD` header says what was done.
- THE MODELS STAY LOADED WHILE A READER SPEAKS: both pinned
  (app/engines/model_pins.py) from the first clip and released speech.IDLE_S after
  the end of the last (`speech.pinned`, HOLDER).
- NO SPEAKER LABELS UNLESS ASKED: `diarize=false` is sent where the
  request does not say (`DIARIZE_DEFAULT`); a model file with a diarization
  companion otherwise runs it on every clip.
- A VAD THAT FAILS COSTS THE TRIM, NOT THE QUESTION: an error status (400
  for a model or audio it refuses, 500 for its backend), no answer or one
  that cannot be read sends the clip on whole — never an empty transcript —
  says why in the header and writes a warn line in the node's log
  (`models`, db.NODE_STAGES). The page's own energy check only ends a
  recording; what is speech is the node's VAD's to say.

LocalAI's VAD (localai.io/features/voice-activity-detection; its schema
core/schema/localai.go `VADRequest`/`VADResponse`, answered alike by the
silero-vad backend and the audio-cpp one, whose bundled Silero VAD 6.2 the
node's live entry `audio-cpp-silero-vad` runs):
`POST /v1/vad` (also `/vad`) `{"model", "audio": [float32 PCM, 16 kHz,
mono]}` → `{"segments": [{"start", "end"}]}` in SECONDS. A segment still open
when the clip ends has `end` 0 — silero-vad-go leaves it unset; audio-cpp
closes it at the clip's end — read here as "to the end of the clip".
`segments` is the one function that speaks it.

THE SPEAKER, BESIDE THE STT (docs/notes/speechbrain-stt-and-speaker-id.md
§3.3 item 5): a caller that passes `on_speech` is handed the clip's speech —
the trimmed clip where the VAD trimmed it, the clip whole where the node sets
no VAD or it failed — just before the STT is called, and returns at once
(app/ask/speaker.py `Identification.hear` starts its own thread). Nothing here
waits for it, and a hook that raises costs the transcript nothing.
"""
from __future__ import annotations

import io
import json
import struct
import sys
import time
import wave
from array import array
from dataclasses import dataclass
from typing import Any, Callable

from app.engines import httpc, model_pins
from app.ask import speech, voice

#: what the VAD takes, and the page sends
RATE = 16000
#: the silence put between two kept segments: their words stay apart
GAP_S = 0.2
#: OpenAI's own bound on an upload
MAX_BYTES = 25 * 1024 * 1024
#: one transcription, on a model that may have to load first
CALL_TIMEOUT_S = 180.0
#: the VAD of one clip (silero: milliseconds a second of audio, plus a load)
VAD_TIMEOUT_S = 60.0
HOLDER = "speech-input"
#: what is sent for `diarize` where the request says nothing
DIARIZE_DEFAULT = "false"
JSON = "application/json"
TEXT = "text/plain; charset=utf-8"


class VadFailed(Exception):
    """The VAD gave no answer to read: the clip goes on whole."""


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes
    content_type: str
    #: the `Louise-VAD` header: off, skipped, failed, silence or trimmed
    vad: str
    #: each step's wall time in ms, in order — the `Server-Timing` header
    #: (W3C Server Timing: a browser's devtools and any client read it)
    timing: tuple[tuple[str, float], ...] = ()


class _Clock:
    """The steps of one request, timed (`Answer.timing`)."""

    def __init__(self) -> None:
        self.steps: list[tuple[str, float]] = []
        self._t = time.perf_counter()

    def lap(self, name: str) -> None:
        now = time.perf_counter()
        self.steps.append((name, round((now - self._t) * 1000.0, 1)))
        self._t = now


def server_timing(steps: tuple[tuple[str, float], ...] | list[tuple[str, float]]) -> str:
    """`Server-Timing: settings;dur=0.4, vad-encode;dur=110.2, …` (W3C Server
    Timing, the standard header for a server's own step times)."""
    return ", ".join(f"{name};dur={dur}" for name, dur in steps)


def pcm16_mono_16k(data: bytes) -> bytes | None:
    """The sample bytes of a WAV in the page's form — 16-bit PCM at 16 kHz,
    mono — little-endian as the file holds them; None for any other audio."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getcomptype()) \
                    != (1, 2, RATE, "NONE"):
                return None
            return w.readframes(w.getnframes())
    except (wave.Error, EOFError, struct.error, ValueError):
        return None


def wav(frames: bytes) -> bytes:
    """`frames` (16-bit little-endian samples) as a 16 kHz mono WAV."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(frames)
    return buf.getvalue()


def floats(frames: bytes) -> list[float]:
    """float32 PCM as LocalAI's VAD takes it: each sample over 32768, exact."""
    a = array("h")
    a.frombytes(frames[: len(frames) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return [s / 32768.0 for s in a]


def ranges(segments: list[Any], n: int, rate: int = RATE) -> list[tuple[int, int]]:
    """LocalAI's segments (seconds) as sample ranges [lo, hi) inside [0, n),
    sorted, overlaps merged. An `end` of 0, or one not after its `start`, is
    a segment still open when the clip ended: it runs to the end."""
    out: list[tuple[int, int]] = []
    for s in segments:
        try:
            a = float(s.get("start") or 0.0)
            b = float(s.get("end") or 0.0)
        except (AttributeError, TypeError, ValueError):
            continue
        lo = min(max(round(a * rate), 0), n)
        hi = n if b <= a else min(max(round(b * rate), 0), n)
        if hi > lo:
            out.append((lo, hi))
    merged: list[tuple[int, int]] = []
    for lo, hi in sorted(out):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def trimmed(frames: bytes, spans: list[tuple[int, int]], gap: int | None = None) -> bytes:
    """The speech of `frames`, span after span, `gap` samples of silence
    (GAP_S) between two and none at either end."""
    pause = b"\x00\x00" * (round(GAP_S * RATE) if gap is None else gap)
    return pause.join(frames[2 * lo: 2 * hi] for lo, hi in spans)


def segments(url: str, model: str, frames: bytes, clock: "_Clock | None" = None,
             timeout_s: float | None = None) -> list[tuple[int, int]]:
    """THE ONE CALL OF LocalAI's `POST /v1/vad`: the clip's speech as sample
    ranges (`ranges`), [] for none. Raises VadFailed when there is no
    answer to read."""
    body = json.dumps({"model": model, "audio": floats(frames)}, separators=(",", ":"))
    if clock is not None:
        clock.lap("vad-encode")
    from app.ask import query_trace
    query_trace.asking(url, model)                   # an admin's question, traced
    try:
        r = httpc.post(f"{url}/v1/vad", content=body.encode(), headers={"Content-Type": JSON},
                       timeout=VAD_TIMEOUT_S if timeout_s is None else timeout_s)
    except Exception as e:   # noqa: BLE001 — the clip goes on whole, and the header says why
        raise VadFailed(f"{type(e).__name__}: {e}"[:200]) from None
    if r.status_code != 200:
        raise VadFailed(f"HTTP {r.status_code}")
    from app.engines import model_use
    model_use.touch(url, model)                 # a clip's voice activity (app/engines/model_use.py)
    try:
        got = r.json()
    except ValueError:
        raise VadFailed("the answer is not JSON") from None
    segs = got.get("segments") if isinstance(got, dict) else None
    if not isinstance(segs, list) and segs is not None:
        raise VadFailed("the answer has no segments list")
    return ranges(segs or [], len(frames) // 2)


def silence(fmt: str, language: str | None, seconds: float) -> tuple[bytes, str]:
    """The answer to a clip with no speech, in the response format asked."""
    if fmt in ("text", "srt"):
        return b"", TEXT
    if fmt == "vtt":
        return b"WEBVTT\n\n", TEXT
    if fmt == "verbose_json":
        return json.dumps({"task": "transcribe", "language": language or "",
                           "duration": round(seconds, 3), "text": "", "segments": []}).encode(), JSON
    return b'{"text":""}', JSON


def _error(status: int, message: str, vad: str) -> Answer:
    return Answer(status, json.dumps({"error": {"message": message, "type": "invalid_request_error"}},
                                     ensure_ascii=False).encode(), JSON, vad)


def expect_clip(url: str | None = None) -> list[str]:
    """The microphone is open: the node's VAD and speech-to-text models
    pinned for the clip on its way (`speech.hold_ahead`, HOLDER), so the
    translator loaded meanwhile does not take their place on the card.
    Returns the models pinned; none where the node sets none, or its
    platform file does not load (the clip then says why, as it does now)."""
    try:
        node = voice.settings()
    except voice.LOAD_ERRORS:
        return []
    models = [m for m in (node.vad_model, node.stt_model) if m]
    if models:
        speech.hold_ahead((url or voice.server()).rstrip("/"), models, HOLDER)
    return models


def transcribe(audio: bytes, filename: str, content_type: str, fields: list[tuple[str, str]],
               url: str | None = None, deadline_s: float | None = None,
               on_speech: Callable[[bytes], None] | None = None) -> Answer:
    """An OpenAI transcription request — the file and the form's other
    fields — relayed to the model server after the VAD's trim. `deadline_s`:
    ONE deadline for the whole clip, from this call, where a caller gives up
    sooner than VAD_TIMEOUT_S + CALL_TIMEOUT_S (a hands-free clip,
    app/surfaces/web.py): the STT is given what the VAD left of it (architecture's
    read of 3e13830d, 2: httpx's timeout is per call)."""
    clock = _Clock()
    until = None if deadline_s is None else time.monotonic() + deadline_s

    def left(default: float | None = None) -> float | None:
        """What is left of the deadline (at least a token 0.05 s), else `default`."""
        if until is None:
            return default
        return max(0.05, until - time.monotonic())
    url = (url or voice.server()).rstrip("/")
    try:
        node = voice.settings()
    except voice.LOAD_ERRORS as e:
        return _error(500, f"this node's platform file does not load ({e})", "off")
    clock.lap("settings")
    form: dict[str, Any] = {}           # a field given twice (timestamp_granularities[]) as a list
    for k, v in fields:
        if k == "file":
            continue
        if k in form:
            form[k] = (form[k] if isinstance(form[k], list) else [form[k]]) + [v]
        else:
            form[k] = v
    model = str(form.get("model") or "").strip() or node.stt_model
    if not model:
        return _error(400, "no speech-to-text model is set on this node: "
                           "`louise node speech set --stt <model>`", "off")
    form["model"] = model
    # NO DIARIZATION UNLESS ASKED: LocalAI runs a model file's diarization
    # companion on every transcription unless the request says
    # `diarize=false` — on the node's STT a Sortformer pass nobody read,
    # ~25 % of each clip (speechbrain-stt-and-speaker-id.md §4). A client
    # that asks for it (`diarize=true`) still gets it.
    form.setdefault("diarize", DIARIZE_DEFAULT)
    if not audio:
        return _error(400, "the upload holds no audio", "off")
    fmt = str(form.get("response_format") or "json")
    vad = "off"
    send = audio
    spoken: bytes | None = None         # the speech `on_speech` is handed
    with speech.pinned(url, [node.vad_model, model], HOLDER):
        clock.lap("pin")
        if node.vad_model:
            frames = pcm16_mono_16k(audio)
            clock.lap("decode")
            if frames is None:
                vad = "skipped: not a 16-bit 16 kHz mono WAV"
            else:
                spoken = frames
                n = len(frames) // 2
                try:
                    spans = segments(url, node.vad_model, frames, clock, left()) if n else []
                except VadFailed as e:
                    vad = f"failed: {e}"
                    model_pins.node_event("warn", f"voice activity: {node.vad_model} at {url} failed ({e}); "
                                                  f"a {n / RATE:.2f} s clip sent to {model} whole, untrimmed")
                else:
                    clock.lap("vad")
                    if not spans:
                        body, ctype = silence(fmt, form.get("language"), n / RATE)
                        return Answer(200, body, ctype, f"silence: no speech in {n / RATE:.2f} s",
                                      tuple(clock.steps))
                    kept = sum(hi - lo for lo, hi in spans)
                    spoken = trimmed(frames, spans)
                    send = wav(spoken)
                    filename, content_type = "speech.wav", "audio/wav"
                    vad = f"trimmed: {kept / RATE:.2f} s of speech kept of {n / RATE:.2f} s"
                    clock.lap("trim")
        elif on_speech is not None:
            spoken = pcm16_mono_16k(audio)
        if on_speech is not None and spoken:
            try:
                on_speech(spoken)
            except Exception:   # noqa: BLE001 — the speaker is "unknown"; the transcript goes on
                pass
        from app.ask import query_trace
        query_trace.asking(url, model)               # an admin's question, traced
        try:
            r = httpc.post(f"{url}/v1/audio/transcriptions",
                           files={"file": (filename or "audio", send, content_type or "application/octet-stream")},
                           data=form, timeout=left(CALL_TIMEOUT_S))
        except Exception as e:   # noqa: BLE001 — said to the reader, in plain words
            return _error(502, f"the speech-to-text model at {url} did not answer "
                               f"({type(e).__name__})", vad)
        if r.status_code == 200:
            from app.engines import model_use
            model_use.touch(url, model)                 # a clip transcribed (app/engines/model_use.py)
        clock.lap("stt")
    clock.lap("unpin")
    return Answer(r.status_code, r.content, r.headers.get("content-type", JSON), vad, tuple(clock.steps))
