# Speech input on our llama.cpp engine: VAD, transcription, speakers

*Design note, 2026-12-09. Nothing is installed, changed or measured on the
node. Facts are read from llama.cpp's documentation, its PR #32329, and the
model cards on 2026-12-09, and are labelled as such. Figures marked
"modelled" are estimates.*

The operator, 2026-12-09:

> I want VAD, STT and ASR, running on llama.cpp and if possible in a single
> model

- STT and ASR are the same thing: speech to text. The third part is read
  here as **speaker recognition**, as in speechbrain-stt-and-speaker-id.md.
  That means who spoke when (diarization), then which enrolled reader each
  speaker is (naming).
- It is the same goal as "only one backend" (omnivoice-on-our-backend.md):
  speech on the engine we build, pin and qualify.

## 1. What llama.cpp can run (upstream, read 2026-12-09)

| part | in llama.cpp? | the model |
|---|---|---|
| **VAD** | **No.** No VAD model or feature is in llama.cpp. Silero runs in whisper.cpp, LocalAI's silero-vad backend, parakeet-cpp and audio.cpp. | — |
| **Speech to text** | Yes, through libmtmd's audio input. LocalAI's `llama-cpp` backend serves `/v1/audio/transcriptions` this way: "converted into a chat completion with the audio attached". | Qwen3-ASR 0.6B / 1.7B, Voxtral Mini 3B, VibeVoice-ASR, Ultravox, Qwen2.5-Omni, Qwen3-Omni, Gemma 4 E2B/E4B |
| **Who spoke when** | **One model: VibeVoice-ASR.** "jointly performs ASR, diarization, and timestamping" (its card). It is in llama.cpp since PR #32329, merged 2026-11-15. The reviewer: "VibeVoice gives correct timestamps and speakers". | VibeVoice-ASR |
| **Which reader** (names) | **No.** No speaker-embedding model (ECAPA, WeSpeaker) runs in llama.cpp. VibeVoice labels speakers in order of appearance, not by name. It takes hotwords, not reference voices. | — |

**Our master engine already has VibeVoice-ASR.** It is llama.cpp
`7c02357` (2026-12-08), later than the 2026-11-15 merge
(deploy/localai/patches/v520/README.md).
- Whether the fallback `a4e5552d` has it too is not checked.
- Qwen3-ASR is in upstream's list. Its GGUF card names PR #32571; whether
  our tree carries it is not checked.

**The single model that comes closest: VibeVoice-ASR.** It does speech to
text and who spoke when, with timestamps, in one pass. It does not do the
VAD, and it does not do the names.

## 2. The candidates (from the cards)

| | VibeVoice-ASR | Qwen3-ASR 0.6B | Qwen3-ASR 1.7B | today: parakeet bundle |
|---|---|---|---|---|
| does | text + speakers + timestamps, up to 60 min | text + language ID | text + language ID | text; with companions: speakers, names (not llama.cpp) |
| size (ggml-org GGUF) | Q4_K_M 4.68 GB, Q8_0 8.1 GB, BF16 15.2 GB; mmproj Q8_0 0.84 GB, BF16 1.43 GB | Q8_0 0.81 GB + mmproj 0.21 GB; BF16 1.51 + 0.38 GB | not checked | 0.6B f16, on the iGPU |
| languages | "over 50"; the list is an image, so Italian is **not confirmed** | 30 + 22 dialects; Italian listed | the same | 25 European; Italian |
| licence | MIT | Apache-2.0 | Apache-2.0 | CC-BY-4.0, OpenMDW-1.1 |
| published WER | in images only | Fleurs (multilingual) 7.57 % | Fleurs 4.90 %, CommonVoice 9.18 % (averages, no Italian split) | Italian: Fleurs 3.0 %, CoVoST2 3.69 % |
| tested upstream | English and French clips, through `/v1/audio/transcriptions` and the realtime session | not read | not read | measured here: 21/21 = CPU |

## 3. Where it would run

- **The B70 (SYCL, our engine as it is).** This is the only place our
  engine runs today.
  - The card is full at rest: 32,367 MiB of 32,656 (model-set-summary.md).
  - VibeVoice-ASR would add 5.5 GB at Q4_K_M, or 8.9 GB at Q8_0 with its
    mmproj. It is loaded while a reader speaks, by parking or evicting
    others.
  - The operator's word of 2026-11-17 was "STT stays on igpu".
  - Whether SYCL runs VibeVoice's audio encoder, or hands it to the CPU, is
    unmeasured.
- **The iGPU needs a second package of our engine: a Vulkan build** (RADV
  only, as today's parakeet: stt-on-igpu.md §5). It is omnivoice's choice A
  again: the same tree and patches, one more build.
  - Qwen3-ASR 0.6B (≈1 GB) fits where parakeet fits today: the 512 MB
    carve-out plus GTT.
  - VibeVoice-ASR on 2 compute units, modelled: decoding is limited by
    memory bandwidth, about 5–10 tokens/s from shared DDR5. A 10 s question
    would take roughly 10–20 s, an RTF of 1–2, against parakeet's 0.16. Too
    slow for a spoken question.
- **The CPU (our engine's CPU build).** Six Zen 4 cores, shared with the
  worker's passes. VibeVoice-ASR there is modelled at a few seconds per
  question.

**LocalAI's side.** LocalAI's `llama-cpp` backend turns a transcription
into a chat completion. Whether it fills each segment's `speaker` from
VibeVoice's structured output is not stated. If it does not, that is a patch
in `grpc-server.cpp`'s transcription path, the most rebased file
(omnivoice-on-our-backend.md §3, B).

**The VAD stays a separate small model in every case.** It is Silero on the
CPU, 0 MiB of the card. In Louise it guards against text written into
silence, and it trims the clip.
- It can go only if the speech-to-text model is MEASURED to answer silence,
  hum and a breath with nothing.
- VibeVoice's card says nothing about silence.

## 4. The choice

**What it is:** which model on our engine turns a spoken question into
text, with speakers where wanted. Nothing changes on the node before the
measurement in §5.

| choice | pros | cons |
|---|---|---|
| Status quo: parakeet bundle on the iGPU (LocalAI's parakeet-cpp backend) | Measured and live. Text, who spoke when and names in one file. 0.4 CPU cores, 0 MiB of the B70. | Not on llama.cpp. An engine we do not build, pin or qualify. |
| **A. VibeVoice-ASR on the B70 (recommended to measure first)** | The one model that gives text and who spoke when together, on our engine as it is, with no new build. MIT. Up to 60 min. | 5.5–8.9 GB on a card already full at rest. Against "STT stays on igpu". Italian is not confirmed. No VAD, no names: Silero stays, and a speaker encoder outside llama.cpp stays for names. LocalAI may drop its speaker labels (a patch). Speed and SYCL coverage unmeasured. |
| B. Qwen3-ASR 0.6B on the iGPU (a Vulkan build of our engine) | Small: about 1 GB, where parakeet sits now. Apache-2.0. Italian listed. Keeps the B70 free. | A second package of our engine to build and qualify. Text only: who spoke when needs a second model, so it is not a single model. Its published multilingual WER is above parakeet's Italian figures (different sets). Speed on 2 compute units unmeasured. |
| C. VibeVoice-ASR on the iGPU | A single model, and the B70 stays free. | Modelled at an RTF of 1–2: a 10 s question waits 10–20 s. Plus B's second package. |

**Recommendation: measure A and B before choosing.** Use test models
only; the live STT is untouched. VibeVoice-ASR is the only route to "a
single model", and the B70 is the only place it is fast enough. Qwen3-ASR on
the iGPU is the route if the card's room decides.

**If the operator says nothing:** nothing is installed and nothing changes.

## 5. The measurement (München, on the operator's word: model installs)

Read first: measuring.md §6 and stt-on-igpu.md §4. Free space is checked
before and after.

1. **The clips:** stt-on-igpu.md §6's 21 clips (it/en/fr/de). Add:
   - two two-voice clips, made with the TTS's two voices;
   - three without speech: silence, room hum, a breath.
   - The operator's own recorded questions where they agree.
2. **VibeVoice-ASR Q8_0 + mmproj Q8_0 on the B70**, as a test model on the
   master engine (precision stated, #84). Record per clip:
   - warm time and RTF, the first call after a load, the card's memory;
   - the transcript against parakeet's (word recall);
   - on the two-voice clips: does `/v1/audio/transcriptions` carry a
     `speaker` per segment, and are the turns right?
   - On the empty clips: nothing, or invented words?
   - Then the same at Q4_K_M.
3. **Qwen3-ASR 0.6B Q8_0 on the CPU build of our engine.** Its numbers
   bound what the iGPU would give, before anyone builds the Vulkan
   package. The same rows, without speakers.
4. **The log:** where each part ran. Did SYCL take VibeVoice's audio
   encoder, or the CPU?

Then the choice above, in the one shape, with these numbers in place of
"unmeasured".

## Sources

- llama.cpp multimodal: <https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md>
- llama.cpp PR #32329: <https://github.com/ggml-org/llama.cpp/pull/32329>
- VibeVoice-ASR: <https://huggingface.co/microsoft/VibeVoice-ASR>,
  GGUF <https://huggingface.co/ggml-org/VibeVoice-ASR-GGUF>
- Qwen3-ASR: <https://huggingface.co/Qwen/Qwen3-ASR-1.7B>,
  GGUF <https://huggingface.co/ggml-org/Qwen3-ASR-0.6B-GGUF>
- LocalAI audio to text: <https://localai.io/docs/models/capabilities/audio/audio-to-text/>
- LocalAI VAD: <https://localai.io/docs/models/capabilities/audio/voice-activity-detection/>
