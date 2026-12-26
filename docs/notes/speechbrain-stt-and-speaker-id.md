# SpeechBrain on the new backend: the speech-to-text, then the speaker

*Design note, 2026-12-09. Nothing here is built, installed or measured on
the node. Facts are read from LocalAI's documentation and from the
models' cards on 2026-12-09, and are labelled as such.*

The operator, 2026-12-09:

> with the backend under deployment speechbrain STT model can be run; I
> would like to replace the existing STT currently running on iGPU and, as
> a second step, be able to recognize the speaker. Is this model able to
> parse multiple speakers?

"The backend under deployment" is LocalAI v5.2.0 (#165, #166).

## 1. The answer, first

- **SpeechBrain in LocalAI is not a speech-to-text model.** LocalAI serves
  SpeechBrain's ECAPA-TDNN (`speechbrain/spkrec-ecapa-voxceleb`) through its
  `speaker-recognition` Python backend, for voice verify, register, identify
  and embed only. SpeechBrain is not among LocalAI's transcription backends
  (whisper.cpp, moonshine, faster-whisper, WhisperX, parakeet-cpp,
  llama-cpp, voxtral, NeMo-Speech.cpp, audio.cpp; LocalAI's audio-to-text
  page, read 2026-12-09).
- **It does not parse multiple speakers.** ECAPA turns a clip into ONE
  voice vector of 192 numbers. A clip with two voices gives a vector that
  is neither of them. It tells WHO spoke a clip, assuming one person spoke
  it. It never separates them.
- **"Who spoke when" is diarization**, a separate model. The node's live
  STT is already a diarization bundle by its name,
  `parakeet-cpp-multilingual-diarization-speakers-igpu` (stt-on-igpu.md
  §6). LocalAI's `-diarization-speakers-sounds` sibling is documented as
  four models in one:
  - Parakeet TDT 0.6B v3: the STT, 25 European languages;
  - Nemotron-3-Diarization: Sortformer, **up to 8 speakers**, streaming or
    offline, OpenMDW-1.1;
  - WeSpeaker ResNet34: a speaker encoder;
  - CED-Tiny: sound events.

  The live model's own file names both companions (§4.1).
- **Speech over speech is not resolved.** Sortformer can mark two people
  active in the same frame, but the transcript is one stream: words spoken
  over each other are lost or given to one of them. LocalAI says so:
  "Overlapping speech is not resolved."

## 2. Step 1: replacing the iGPU's STT

**What it is:** the model that turns a spoken question into text. Today it
is parakeet tdt-0.6b-v3 on the iGPU, through Vulkan. It went live on
2026-11-11, with 21 of 21 transcripts identical to the CPU's, RTF 0.16 and
0.40 CPU cores (stt-on-igpu.md §6).

**SpeechBrain's own STT models** (Hugging Face, read 2026-12-09):
- They are wav2vec 2.0 models, one per language: it, fr, de and en each
  have their own.
- The published Italian figures: `asr-wav2vec2-commonvoice-14-it` has a
  WER of 8.28–8.38 % on Common Voice 14, and the older
  `asr-wav2vec2-commonvoice-it` has 9.86 %.
- Parakeet v3's card gives 3.69 % on CoVoST2 Italian (Common Voice audio)
  and 3.0 % on FLEURS. The test sets are different versions, so this
  comparison is only indicative.
- Apache 2.0.

| choice | pros | cons |
|---|---|---|
| **Status quo: parakeet on the iGPU (recommended)** | Measured live. One model for 25 languages, and it detects the language itself. It punctuates. It uses 0.4 CPU cores, on silicon that was idle. Its bundle already carries diarization and a speaker encoder, which step 2 needs. | Through Vulkan, the iGPU is 1.8 times slower than the CPU (0.16 against 0.09 RTF). Its build is LocalAI's, pinned by digest, not built by us. |
| A. SpeechBrain's STT | Apache 2.0. | No LocalAI backend runs it. We would write, build and carry a Python/torch backend, the opposite of "only one backend" (omnivoice-on-our-backend.md). It needs one model per language, so the language must be known before it listens. Its published Italian WER is two to three times parakeet's. It runs on the CPU only: torch's ROCm builds do not list this iGPU (gfx1036). It has no diarization. |

**Recommendation: the status quo.** SpeechBrain gives nothing here that
parakeet lacks.

**If the operator says nothing:** nothing changes.

## 3. Step 2: recognising the speaker

**What it is:** telling, from the voice, which enrolled reader asked a
question. Its uses are to greet them, read in their voice and apply their
own settings (voice-greeting-and-speaker-id.md, part 2).

It is never a login. The node clones voices, and any replay plays "Anna",
so the token stays the only authority (that note §2, and 07 §7.4).

### 3.1 The design, whichever encoder

1. **Enrolment.** It is opt-in per account, in Settings: three to five
   sentences, about 20–30 s of speech.
   - The encoder's `/v1/voice/embed` turns them into one vector, of
     192–256 numbers.
   - **Louise keeps the vector, not LocalAI.** LocalAI's voice registry is
     in memory and global: "Registered names disappear when LocalAI
     restarts". Its pgvector store is "a tracked future enhancement".
2. **Identification.** The question's clip goes to the same encoder, beside
   the STT.
   - Louise compares it with the enrolled vectors itself: N ≤ 10 cosines,
     nothing to compute.
   - A name is taken only above a threshold and by a margin over the
     second. Otherwise the speaker is "unknown", and the token's settings
     apply. The threshold favours "unknown": a wrong name is the error a
     reader notices.
3. **Several speakers in one recording** (the car's guide,
   wikidata-plugins.md "Voice recognition"):
   - diarization gives the segments;
   - the enrolled vectors are passed with the request (`known_voices`,
     LocalAI's DiarizeRequest);
   - each segment comes back with `name` and `name_score`.
   - This works only with the encoder of the STT's own bundle (choice A
     below), since vectors from different encoders do not compare.
4. **Privacy** (voice-greeting-and-speaker-id.md §2.4):
   - the vector is biometric data (GDPR Art. 9);
   - it is taken only with consent, and never passively from a reader's
     questions;
   - it is never in a bundle, a SHARD or a peer exchange;
   - it is deleted with the account or on request.
   - Where Louise keeps it is new runtime state per account: a schema
     addition, so the operator is asked first.

### 3.2 The encoder

| choice | pros | cons |
|---|---|---|
| Status quo: no speaker recognition; the token is the reader | Nothing to build. No biometric data. No wrong names. | A shared device greets its token's owner, whoever speaks. The admin token greets nobody. |
| **A. The live STT bundle's own encoder (WeSpeaker ResNet34), recommended** | No new model, backend or process. It runs where the STT runs, on the iGPU, and its vector can come out of the same request (`include_speaker_profiles`). It names speakers inside diarization (§3.1 step 3). | Not the operator's named model. Its published EER on VoxCeleb1-O is 0.97–1.05 %, against ECAPA's 0.80 %; on 2–6 s questions in noise, both will be several times worse than that (inferred). CC-BY-4.0: attribution. The node's file carries it (§4.1); whether it runs on the iGPU or the CPU is unknown. |
| B. SpeechBrain ECAPA-TDNN on LocalAI's `speaker-recognition` (Python) backend | The operator's named model. Apache 2.0. The best published EER of the three (0.80 %). It also estimates age, gender and emotion. | A Python/torch backend image to install, pin and qualify beside ours. It runs on the CPU. It is a second call per question. Its vectors cannot name segments inside parakeet's diarization. |
| C. The same ECAPA weights on LocalAI's native `voice-detect` (ggml) backend | No Python. ECAPA's EER. | Another backend package. The newest of the three (June 2026), and unmeasured anywhere we know. |

**Recommendation: A, measured first.** It is the only choice that adds no
backend, and it is the one that names speakers inside diarization. B or C
only if A's measured wrong-name rate fails, and then C before B.

**The measurement before building** (measuring.md, the 2026-11-28 note
§2.3):
- the household's own voices: enrolment, then 50 spoken questions each,
  from the phone and from the car, through the deployed STT path;
- counted: wrong names, "unknown" and the time added.

**If the operator says nothing:** §4's read-only checks only. Nothing is
built and nothing is installed.

### 3.3 The contract, as built (the operator, 2026-12-09, ~20:00Z: "Build step 2 and switch the voice engine")

The order covers §3.1 and its per-account store. The measurement §3.2
asked before the build is made after it, with the household's own voices:
it sets the threshold and margin below, which ship provisional.

1. **The encoder.**
   - `[models] speaker` in platform.toml names it: choice A's WeSpeaker
     ResNet34 on our engine (München: equal to the CPU path, cosine ≥
     0.9999993).
   - One client, `app/ask/speaker.py` `embed(frames) -> list[float]`. It
     calls `POST /v1/voice/embed`: LocalAI v5.2's `voice_embed.go`, onto
     the backend's VoiceEmbed gRPC, the path 35690b244979 was measured
     through (München).
   - LocalAI's own `/v1/voice/register`, `identify` and `forget` are not
     used. Their registry is in memory and global (§3.1).
   - The vector is L2-normalised by Louise.
   - Model access stays HTTP (invariant 7).
2. **The store.** One file per account:
   `<LOUISE_ROOT>/state/voiceprints/<name>.json`, mode 0600, written
   atomically.
   - Fields: `name`, `encoder` (the model name), `dim`, `vector`,
     `clips`, `seconds`, `enrolled_at`, and `consent` (`at` and the
     sha256 of the consent text shown, as a licence ack is kept).
   - Not in users.toml: that is desired state the Users tab shows and an
     operator copies.
   - Never in a log, a bundle, a SHARD, a peer exchange or an API answer.
     `GET` says only whether a voiceprint exists and when it was made.
   - No SQLite table.
3. **Enrolment**, by the reader's own token only (consent is theirs; an
   admin cannot enrol for anyone).
   - `POST /ask/voiceprint`: multipart, 3 to 5 clips of 4–15 s each,
     ≥ 20 s of speech in total after VAD, with the consent text's sha256.
   - Each clip is embedded. The voiceprint is the normalised mean.
   - It is refused, naming the clip, where a clip's cosine to the mean is
     under `[speaker] enrol_min` (0.70, provisional): another voice, or
     noise.
   - `GET /ask/voiceprint` answers `{enrolled, enrolled_at}`.
   - The admin's CLI: `louise user voiceprint <name>` and `--forget`.
   - **The reader's flow is GUIDED** (the operator, 2026-12-10, of the
     first one: "It's shit" — an "agree" beside a "setup", a wall of text
     after setup and another agree, then recording with no instruction and
     nothing to read). One entry, then one screen at a time:
     1. *Consent*: at most three short sentences, in the page's language
        (what is kept — a voiceprint, not the recordings; that it stays on
        this node and never gives access, the token does; that it can be
        deleted here). ONE button, which agrees and starts. Each
        language's text has its own sha256, every one accepted, and the
        stored `consent` names the one shown.
     2. *Five clips*, one screen each: a sentence to read aloud, in the
        page's language; Record, a 3-2-1 countdown, the recording with its
        level shown, auto-stop (1.5 s of silence once 4 s have passed, 15 s
        in any case), then Redo or Next. Five, not three: read at a calm
        pace they give ~30–40 s of speech, so the ≥ 20 s after VAD is met
        without a second round. The server's rule is unchanged (3–5 clips,
        4–15 s each, ≥ 20 s after VAD).
     3. *A refused clip* (too short after VAD, or under `enrol_min`: the
        refusal names it) comes back on its own screen to be read again;
        the others are kept and sent again with it.
     4. *Done*: one line saying Louise will know the reader's voice, and
        where to delete it.
   - **The reading sentences**: five per language for EVERY language the
     Ask page offers (`web.RESULT_LANGUAGES`, 13 today; a test holds
     it), in one file beside the consent texts. Each takes ~7–10 s read
     aloud at a calm pace; plain everyday words, no names, numbers,
     abbreviations or foreign words (each is read differently by
     different people), nothing about the reader. Written for Louise, so
     no rights to clear.
4. **Deletion.**
   - By the reader (`DELETE /ask/voiceprint`) or the operator (`--forget`).
   - With the account: `users.remove` deletes the file.
   - At each start, a sweep deletes any voiceprint whose account is gone,
     logging the account's name only.
   - `revoke` keeps it: the account stays, and a reissued token finds it.
5. **Identification**, on the Ask page's spoken question, only where a
   voiceprint exists.
   - The trimmed clip (`transcribe.trimmed`) is embedded beside the STT,
     in a thread, within 2 s. A timeout, an error, under 1.5 s of speech,
     or a voiceprint of another `encoder` all give "unknown". It never
     delays the transcript.
   - A name is taken where best ≥ `[speaker] threshold` (0.60) and
     best − second ≥ `margin` (0.10), both provisional and favouring
     "unknown". A voiceprint of another encoder is not compared, and
     Settings asks that reader to enrol again.
   - The answer is `speaker` (name or null) in the Ask page's own JSON,
     not in OpenAI's `/v1/audio/transcriptions` body.
   - One log line per identification: the best and second scores, the
     decision, seconds of speech and ms. Names only.
6. **What a name changes.** It changes only:
   - the greeting (voice-greeting-and-speaker-id.md part 1);
   - the voice read in, where the token's `voices_allowed` admits it;
   - the reader's own toggles (phrases, follow-ups).

   **Never** role, hidden collections, or any access: the token stays the
   only authority (§3; 07 §7.4). Tests hold this, and they hold that no
   vector reaches a log or an answer (a sentinel, as invariant 8's tests
   do).
   **A companion** (operator, 2026-12-26, "B"; 07 §7.4): somebody with no
   account, known by the voice they gave on a reader's phone. It amends items
   2–5: one file each under `companions/<account>/`; the consent is the
   companion's, by a text that says whose node keeps it; compared with that
   account's questions alone. Pro: the guide knows a passenger. Con: another
   person's biometric data is kept by the account's holder, and a companion
   who wants it gone needs that phone, or the operator. An enrolment that
   sounds like the owner or another companion (`enrol_min`) is refused, so
   two very similar voices cannot both be companions. The same person with an
   account AND as a companion under another name reads "unknown" (margin):
   forget the companion.
7. **Not in this build.** Naming segments inside diarization (§3.1, step
   3): the parakeet YAMLs no longer name a speaker model, and the vectors
   must come from the diarization bundle's own encoder.
8. **After the build, with the operator.** §3.2's household measurement:
   enrolment, then 50 spoken questions each from the phone and the car.
   It is read from the identification lines, and it sets `threshold` and
   `margin` for ≤ 1 % wrong names.

## 4. Read on the node first (München, read-only)

1. **The live STT model's file**:
   - does it name a `diarization_model` and a `speaker_model` (or
     `speaker_component`), and which files?
   - If it names neither, A needs the `-diarization-speakers` companions
     installed: a model-file change, which needs the operator's word.
2. **If it names a diarization model**, LocalAI runs diarization on every
   transcription unless the request says `diarize=false`. Louise's request
   says nothing (app/ask/transcribe.py relays the page's fields).
   - So every spoken question may already pay a Sortformer pass it does
     not use.
   - To measure: the §6 clips of stt-on-igpu.md, with and without
     `diarize=false`.
   - If it costs time, Louise sends `diarize=false` until step 2 uses it.
     That is a one-line fix with its test, shipped at once
     ("performance second only to consistency").
3. **Whether the Vulkan build runs the companions on the iGPU**, read in
   the backend's log, and their memory beside the 516 MB carve-out (it is
   already full: stt-on-igpu.md §6).

### 4.1 Results (München, 2026-12-09; /root/measure/stt-diarize-check/ on the node)

1. **The file.**
   - `parakeet-cpp-multilingual-diarization-speakers-igpu`: backend
     `vulkan-parakeet-cpp`, RADV only.
   - `known_usecases` [transcript, diarization].
   - The model: `parakeet-cpp/tdt-0.6b-v3-f16.gguf`.
   - Both companions are named: `diarization_model`
     `parakeet-cpp/nemotron-3-diarization-q8_0.gguf` and `speaker_model`
     `voice-detect-wespeaker-resnet34.gguf`.
2. **Every question paid the Sortformer pass.** The 21 §6 clips, two warm
   rounds each (n = 42 per mode), with the node running:

   | | RTF median | RTF mean | segments |
   |---|---|---|---|
   | the default (as Louise sent it) | 0.306 | 0.333 | every one `"speaker": "0"` |
   | `diarize=false` | 0.230 | 0.255 | the same text and timings, no speaker |

   - About 25 % of each transcription went to a diarization nobody read.
   - Both modes ran in the same busy window (gutenberg-nemo embedding,
     scans), which is why both are above §6's 0.161.
   - **Fixed:** app/ask/transcribe.py sends `diarize=false` where the request
     says nothing, and a client that asks for it keeps it
     (`DIARIZE_DEFAULT`, tests/test_transcribe.py).
3. **Memory (amdgpu).**
   - Before: 29 MiB VRAM, 13 MiB GTT.
   - After either mode: 493 MiB VRAM and 1,258 MiB GTT, the same with
     `diarize=false`. The companions load with the model.
   - The backend's log names no device per companion, so whether
     Sortformer and WeSpeaker run on the iGPU or the CPU is still unknown.
   - Harmless noise at every load: LocalAI fails to read
     `/models/._gallery_parakeet-cpp-multilingual-diarization-speakers-{b70,igpu}.yaml`.

### 4.2 Step 1 on the card (München, 2026-12-09; /root/measure/voicetest/summary.txt)

- **STT, the 21 §6 clips, `diarize=false`:**

  | | RTF | median per clip |
  |---|---|---|
  | `-b70` | 0.081 | 482 ms |
  | `-igpu` | 0.154 | 931 ms |

  - The B70 runs at 1.9× the iGPU's speed.
  - 19 of 21 texts are identical. The two that differ are French:
    - fr-3: the B70 "pénales", the correct form, against the iGPU's
      "pénals";
    - fr-1: the B70 "crillo" against the iGPU's "crido", neither a word.
    Where a correct form exists, the B70 gave it.
  - No eviction and no 503. The B70's free memory went from 32,008 to
    ~31,700 MiB.
- **Diarization on 12008e:** segments identical to the CPU rows. 7.17 s
  cold, 0.129 s warm.
- **Step 2** waits for the operator's Q1/Q2. Decision 6 stays off by
  default until then.

## Sources

- LocalAI, voice recognition:
  <https://localai.io/docs/models/capabilities/audio/voice-recognition/>
- LocalAI, diarization:
  <https://localai.io/docs/models/capabilities/audio/audio-diarization/>
- LocalAI, audio to text:
  <https://localai.io/docs/models/capabilities/audio/audio-to-text/>
- SpeechBrain ECAPA: <https://huggingface.co/speechbrain/spkrec-ecapa-voxceleb>
- SpeechBrain Italian STT:
  <https://huggingface.co/speechbrain/asr-wav2vec2-commonvoice-14-it>,
  <https://huggingface.co/speechbrain/asr-wav2vec2-commonvoice-it>
- Parakeet v3: <https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3>
- Nemotron-3-Diarization: <https://huggingface.co/nvidia/Nemotron-3-Diarization>
- LocalAI's backend protocol: tests/fixtures/vega/backend.proto (Voice*,
  Diarize*, KnownVoice)
