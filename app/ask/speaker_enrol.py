"""ENROLMENT: a reader's voiceprint made from their own recordings
(docs/notes/speechbrain-stt-and-speaker-id.md §3.3 item 3).

By the reader's own token only — consent is theirs, and an admin cannot
enrol anyone. Three to five clips of CLIP_S each, at least MIN_SPEECH_S of
speech in all after the node's VAD, and the sha256 of the consent text the
page showed (any language's, app/ask/speaker_texts.py). Each clip is embedded; the voiceprint
is their normalised mean; a clip under `[speaker] enrol_min` to the mean is
refused by its number — another voice, or noise — and nothing is kept.
The recordings themselves are never kept.

A COMPANION (operator, 2026-12-26, "B"): somebody with no account gives their
voice on a reader's phone. `owner` is that reader, by their own token; the
consent is the companion's own text, read and agreed to by them. The voice of
the owner, or of another companion of theirs, is refused: whoever holds the
phone does not read for somebody else.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from app.ask import speaker, transcribe, voiceprints

CLIPS = (3, 5)
#: one clip's length as recorded, seconds
CLIP_S = (4.0, 15.0)
#: the speech of all the clips together, after the VAD
MIN_SPEECH_S = 20.0
#: ONE clip's speech after the VAD, at least: identification's own floor
#: (speaker.MIN_SPEECH_S). Under it — a silent recording the VAD trims to
#: nothing — the clip is refused by its number BEFORE anything is embedded:
#: the encoder answered an empty clip with HTTP 400, which the reader was
#: told was a passing fault ("try again in a moment"; München's live check,
#: 2026-12-10)
MIN_CLIP_SPEECH_S = speaker.MIN_SPEECH_S
#: what one upload may hold: five clips of 15 s at 32 kB/s, and the form
MAX_BYTES = 5 * int(CLIP_S[1] * 32000 + 44) + 64 * 1024


class EnrolRefused(ValueError):
    """An enrolment that keeps nothing; the message is the reader's, in plain
    words. `clip`: the recording (1-based) it is about, said on that
    recording's own screen; `more`: one more recording would answer it (the
    speech in all was short)."""

    def __init__(self, message: str, *, clip: int | None = None, more: bool = False) -> None:
        super().__init__(message)
        self.clip, self.more = clip, more


@dataclass(frozen=True)
class Clip:
    #: the speech kept: the VAD's segments, else the clip whole
    frames: bytes
    seconds: float


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def speech_of(audio: bytes, n: int, url: str) -> Clip:
    """Clip number `n`'s speech: its VAD segments where the node sets a
    voice-activity model and it answers, else the clip whole (RULE 2: it
    proceeds with what it has)."""
    frames = transcribe.pcm16_mono_16k(audio)
    if frames is None:
        raise EnrolRefused(f"recording {n} is not a 16-bit 16 kHz mono WAV, as the page records", clip=n)
    length = len(frames) / 2 / transcribe.RATE
    if not CLIP_S[0] <= length <= CLIP_S[1]:
        raise EnrolRefused(f"recording {n} is {length:.1f} s long: each is {CLIP_S[0]:.0f} to "
                           f"{CLIP_S[1]:.0f} seconds", clip=n)
    from app.ask import voice
    vad = voice.settings_or_none().vad_model
    if vad:
        try:
            spans = transcribe.segments(url, vad, frames)
        except transcribe.VadFailed:
            return Clip(frames, length)
        kept = transcribe.trimmed(frames, spans)
        return Clip(kept, len(kept) / 2 / transcribe.RATE)
    return Clip(frames, length)


def _companion(name: str, owner: str) -> str:
    try:
        name = voiceprints.companion_name(name)
    except voiceprints.VoiceprintError as e:
        raise EnrolRefused(str(e)) from None
    if voiceprints.as_said(name) == voiceprints.as_said(owner):
        raise EnrolRefused("that is your own name: your own voice is given with your account")
    others = {voiceprints.companion_id(vp.name) for vp in voiceprints.companions(owner)}
    if len(others - {voiceprints.companion_id(name)}) >= voiceprints.COMPANIONS_MAX:
        raise EnrolRefused(f"Louise knows {voiceprints.COMPANIONS_MAX} voices beside yours: forget one first")
    return name


def _not_another(name: str, owner: str, voice_print: list[float], s: speaker.Settings) -> None:
    own = voiceprints.load(owner)
    for vp in ([own] if own else []) + voiceprints.companions(owner):
        if (vp.owner and voiceprints.companion_id(vp.name) == voiceprints.companion_id(name)) or vp.encoder != s.model:
            continue
        if speaker.cosine(voice_print, vp.vector) >= s.enrol_min:
            whose = f"{vp.name}'s voice" if vp.owner else "your own voice"
            raise EnrolRefused(f"this sounds like {whose}: {name} reads the sentences, nobody else")


def enrol(name: str, clips: list[bytes], consent: str, owner: str = "") -> voiceprints.Voiceprint:
    """Account `name`'s voiceprint — or companion `name`'s, kept by account `owner` — from `clips` (WAV bytes), kept; raises
    EnrolRefused naming what to do, and keeps nothing then."""
    s = speaker.settings()
    if s is None:
        raise EnrolRefused(speaker.OFF)
    if owner:
        name = _companion(name, owner)
    if not speaker.consent_accepted(consent, companion=bool(owner)):
        raise EnrolRefused("the consent text shown is not the one in force: reload the page and read it again")
    if not CLIPS[0] <= len(clips) <= CLIPS[1]:
        raise EnrolRefused(f"{len(clips)} recording(s): {CLIPS[0]} to {CLIPS[1]} are needed")
    url = speaker.server()
    got = [speech_of(audio, i + 1, url) for i, audio in enumerate(clips)]
    for i, c in enumerate(got):
        if c.seconds < MIN_CLIP_SPEECH_S:
            heard = "no speech" if c.seconds < 0.3 else f"only {c.seconds:.1f} s of speech"
            raise EnrolRefused(f"recording {i + 1} has {heard} in it: press Record and read the sentence aloud",
                               clip=i + 1)
    total = sum(c.seconds for c in got)
    if total < MIN_SPEECH_S:
        raise EnrolRefused(f"{total:.1f} s of speech in all: at least {MIN_SPEECH_S:.0f} s are needed — "
                           f"one more sentence makes enough" if len(got) < CLIPS[1] else
                           f"speak a little longer in each recording", more=len(got) < CLIPS[1])
    vectors = []
    for i, c in enumerate(got):
        try:
            vectors.append(speaker.embed(c.frames, model=s.model, url=url))
        except speaker.EmbedFailed as e:
            raise EnrolRefused(f"recording {i + 1} could not be read by the speaker model ({e}); "
                               f"try again in a moment", clip=i + 1) from None
    if len({len(v) for v in vectors}) != 1:
        raise EnrolRefused("the speaker model answered vectors of different sizes; try again in a moment")
    voice_print = speaker.mean(vectors)
    for i, v in enumerate(vectors):
        if speaker.cosine(v, voice_print) < s.enrol_min:
            raise EnrolRefused(f"recording {i + 1} does not sound like the others (another voice, or noise): "
                               f"record it again, alone and close to the microphone", clip=i + 1)
    if owner:
        _not_another(name, owner, voice_print, s)
    at = _now()
    vp = voiceprints.Voiceprint(name=name, encoder=s.model, dim=len(voice_print), vector=tuple(voice_print),
                                clips=len(got), seconds=total, enrolled_at=at, consent_at=at,
                                consent_sha256=(consent or "").strip().lower(), owner=owner)
    voiceprints.save(vp)
    return vp
