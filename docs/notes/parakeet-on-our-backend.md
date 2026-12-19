# Speaker diarization on our llama.cpp engine (2026-12-09)

*The operator, 2026-12-09: "I want to load a parakeet model in localai with our llama.cpp engine but there is
an error: … unknown model architecture: 'parakeet'", then: "I want to use our engine because of the many memory
management and performance improvements". Built and measured in this session's container, on the CPU and on
SYCL's OpenCL CPU device; nothing ran on the B70 or the iGPU, and nothing on the node changed. Sources:
mudler/parakeet.cpp `01abde80` (MIT, the library LocalAI v5.2.0's `parakeet-cpp` backend loads), its ggml
`e705c5fe`; our engine's inner tree (llama.cpp `7c02357a` + the 73 inner patches, `b15292e3`).*

## 1. Why the load failed

`nemotron-3-diarization-q8_0.gguf` is parakeet.cpp's own file: `general.architecture = parakeet`,
`parakeet.arch = diarization`, NeMo's tensor names. Only LocalAI's `parakeet-cpp` backend read it; llama.cpp
had no such architecture. Upstream llama.cpp has none either: mtmd's `parakeet` is the Nemotron Omni audio
tower and its `nemotron-transcribe` (#31471) a Sortformer *expert* inside that tower, not a standalone
diarizer. Our engine's improvements (parking in libllama, paging and the refusals in ggml-sycl) apply only to
what libllama runs, so the diarizer became a libllama model.

## 2. The design (inner patch 1046)

| piece | where | what |
|---|---|---|
| architecture `parakeet` | `src/llama-arch.*`, `src/llama-model.cpp` | encoder-only, no memory, NEOX rope, the seven `spk_*` tensors on the output layer's device |
| the file as shipped | `llama_model_loader::parakeet_adapt` | renames NeMo's tensors to llama.cpp's, states the hparams in llama.cpp's keys, drops the featurizer (the host reads it) and the unused activity head, refuses any variant it does not compute (conv blocks, qk-norm, xscaling, another attention) |
| the graph | `src/models/parakeet.cpp` | parakeet.cpp's `DiarizationEncoder::build_blocks` + `DiarizationHead::forward`, op for op |
| the host | `common/diarize.{h,cpp}` | ports of parakeet.cpp's mel + FFT, `run_streaming`, the AOSC speaker cache (`streaming_update`, `compress_spkcache`) and the segments, type for type |
| the tool | `tools/diarize` (`llama-diarize`) | prints parakeet.cpp's JSON; `--dump` writes the mel and the 10 ms probabilities |
| tests | `tests/test-diarize.cpp` | the settings and their refusals, the mel against a direct DFT, the WAV reader, the resampler |

- **One window = one ubatch.** A streaming step is `[speaker cache | FIFO | chunk]`, at most 528 steps of 80 ms
  for this checkpoint (264 + 0 + 264), processed in one non-causal `llama_process`. The head's convolution
  reads each step's neighbours, so the window cannot be split.
- **The cache holds mel rows, not projections.** Each input row is a step's 8 stacked mel frames (1,024 values)
  and a silence flag. The pre-encoder is linear without a bias, so projecting a cached row again gives the
  bytes parakeet.cpp cached — measured: the first q8_0 projection is bit-identical between the two engines.
  A flagged row is a reserved silence slot and takes the learned silence embedding (`x·(1−f) + sil·f`, exact
  for f ∈ {0, 1}).
- **Output.** 64 values per step: the 8 speakers' sigmoid probabilities at each of the 8 10-ms frames.
- **GELU.** parakeet.cpp computes the tanh GELU unless the file says `gelu_erf`; the shipped file says
  nothing, and the port does the same. NeMo's own is the erf GELU (§4).
- **Refused, not approximated:** per-feature normalization, offline checkpoints (`streaming_mode` false), a
  cache without the learned silence embedding, another upsampling than the subsampling.
- **The standard alternative**, not taken: a GGUF converted by `convert_hf_to_gguf.py` with llama.cpp's names.
  The operator's files are parakeet.cpp's, and RULE 2 says they load as they are. If upstream gains a
  standalone Sortformer, the adapter is what goes.

## 3. The gate against parakeet.cpp, CPU (`two_speakers.wav`, 23.6 s, 2 speakers, 2,360 frames)

The reference is parakeet.cpp's `DiarizationModel::run_streaming` path (whole-clip mel, one feed), dumped by a
20-line program on `libparakeet.a`.

| | mel | segments | max \|Δp\| | median \|Δlogit\| |
|---|---|---|---|---|
| f16, flash attention on | identical bytes | identical (5) | 0.00076 | 0.0015 |
| f16, flash attention off | identical bytes | identical (5) | 0.00079 | — |
| q8_0, flash attention on | identical bytes | one 10 ms edge: 10.82 against 10.81 | 0.0173 | 0.016 |
| q8_0, flash attention off | identical bytes | the same edge | 0.0172 | 0.016 |
| *for scale:* parakeet.cpp q8_0 against its own f16 | — | — | 0.0359 | 0.069 |

- **The q8_0 edge.** Speaker 1, frame 1081: parakeet.cpp 0.4953, ours 0.5005, against a 0.5 threshold.
- **Where q8_0's difference comes from.** The first q8_0 mat-mul (the projection) gives identical bytes.
  Over 31 blocks, float-order differences of ~1e-7 (online softmax against two-pass; flash attention on
  or off changes nothing) cross a rounding edge of the activations' q8_0 quantization (a step of max/127
  per 32 values), where f16's step is 2^-11. Encoder output after one window: mean |Δ| 0.0108 for q8_0
  against 0.00061 for f16 — 17.6×. It is the quantized file's own sensitivity: parakeet.cpp moving to
  another ggml, or either engine moving to a card, moves the same frames.

## 4. The rest of the engine's gate (CPU and SYCL's OpenCL CPU device)

| check | result |
|---|---|
| speed, 4 threads (the container's 4 cores, idle, 7 alternating runs, median) | f16 848 ms against parakeet.cpp's 833; q8_0 957 against 920 — ours counts the mel, theirs does not. ~28× real time |
| the erf GELU (NeMo's), the same file declaring `gelu_erf` | moves the f16 probabilities by ≤ 0.0037 (q8_0 0.021) and no segment; ours against parakeet.cpp with that file: f16 segments identical (0.00095) |
| SYCL, a 4 s cut (4.0–8.0 s, both speakers), oneDNN off, flash attention off | segments identical to the CPU's and parakeet.cpp's; f16 0.00053, q8_0 0.013 |
| SYCL, the same cut with `chunk_len` 13, `spkcache_len` 32, update period 13 (4 windows, the cache compressed) | segments identical to parakeet.cpp's with that file; f16 0.00045, q8_0 0.013 |
| SYCL, graph splits | 1 — after the flag column was made contiguous (SYCL's SCALE reads its source flat; before, a SCALE on the host made 3) |
| SYCL, the whole fixture (windows of up to 528 steps) | did not finish in 30 min on that device (a 50-step window takes 8 s). The card's to run |
| `test-diarize` | passes |
| `test-llama-archs` | stopped at OmniVoice (1012: its encoder reads a sequence in one ubatch; exit 255), so nothing after it was tested. Inner 1047 skips it as Kokoro's: all 162 pass |

- **Flash attention on that device.** Its host launcher traps (SIGFPE), as in every earlier SYCL CPU-device run:
  every SYCL row ran with it off. The card runs it on.
- **Determinism (invariant 12)** is an encoder rule for embedding spaces; diarization writes no vector. The Intel mode
  (`GGML_SYCL_ENABLE_DNN=0`) was on in every SYCL row anyway.

## 5. The LocalAI side (#70)

| piece | where | what |
|---|---|---|
| the backend's `Diarize` | `grpc-server.cpp`, `diarize_model.h`, `diarize_reply.h` (engine `0044`) | a parakeet file loads as a diarizer; a context per request, so the weights alone stay and can park; every other RPC answers "Diarize only" |
| the switch | `prepare.sh` → `LOCALAI_HAS_DIARIZE` | set when `common/diarize.h` exists; without it the file fails its load as before |
| the server | `core/config/backend_capabilities.go` (server `0016`) | llama-cpp lists `Diarize` and the `diarization` usecase; default stays chat |

- **The answer is parakeet-cpp's.** Segments merged per speaker within `min_duration_off`, then those shorter than
  `min_duration_on` dropped (NeMo's order), ids in start order; `num_speakers` counts the speakers present.
  `include_speaker_profiles` and `include_sounds` are refused by name (no speaker encoder, no sound model), never
  answered with empty lists; the speaker counts, `clustering_threshold`, `include_text` and `known_voices` are served
  and logged as ignored. No room for the context or a step is `RESOURCE_EXHAUSTED`, as for any model.
- **A model file** (RULE 2: the operator names it, nothing else):

  ```yaml
  name: nemotron-3-diarization
  backend: llama-cpp
  parameters:
    model: parakeet-cpp/nemotron-3-diarization-q8_0.gguf
  known_usecases: [diarization]
  ```

- **Checked end to end over gRPC** (`e2e_diarize.py` in this session's scratch, 24 checks): LoadModel twice; Diarize
  gives llama-diarize's 5 segments (f16 and q8_0); the filters; the refusals; `INVALID_ARGUMENT` for no file and for
  a file that is not a WAV; `NOT_FOUND` for another model's identity; Predict, Embedding, TokenizeString, TTS and
  AudioTranscription answer `UNIMPLEMENTED`; ModelMetadata, GetMetrics and Health `OK`; Free and Status as for a model
  that cannot park; SIGTERM ends it with 0. The same with the weights on SYCL's CPU device (a 4 s cut). The park cycle
  needs device virtual memory, which that device lacks (`GGML_SYCL_PARKABLE: this buffer … cannot park`): the card's.
- **Not run here:** LocalAI's HTTP route `/v1/audio/diarization` in front of it (the capability spec says it is
  offered; the route is LocalAI's own).

## 6. On the card (München, `sycl_f16-12008e68e3f4` on the B70, 2026-12-09)

| row | result |
|---|---|
| 1. the whole fixture, q8_0 | segments 0 0.50-5.52 · 1 6.85-10.81 · 1 11.38-13.49 · 0 14.78-18.75 · 1 20.10-23.60 — parakeet.cpp's, the 10.81 edge included (our CPU q8_0 gives 10.82); first request 9,119 ms (JIT), second 83 ms |
| 2. flash attention off | the same segments; 6,049 ms first, 63 ms second |
| 3. park cycle | `park_size` 108,511,488; Diarize while parked 173 ms; `unparks` 1 |
| 4. the other RPCs | `UNIMPLEMENTED`, as on the CPU |
| 5. the swap | armed with the operator's A (engine + server `0016`), after the wikipedia update and deploy-90a19d2 |

The GGUF is read by the engine's user through a ZFS ACL. The armed engine reads WAV only in `Diarize`; the live entry
stays on parakeet-cpp until the speaker engine (§7) moves, which reads any format through ffmpeg.

## 7. A speaker encoder beside the diarizer (#72, `engine-520-speaker`)

The live entry `parakeet-cpp-nemotron-3-diarization-speakers` names `speaker_model:voice-detect-wespeaker-resnet34.gguf`:
parakeet-cpp names known voices with it, gives speaker profiles, and answers `VoiceEmbed` and `VoiceVerify`. Moving
the entry to our engine without that would lose information the entry gives today, so the engine does the same.

- **Inner 1048, the architecture `voicedetect`.** voice-detect.cpp's WeSpeaker ResNet34 GGUF read as shipped: its
  keys restated, its opaque ONNX tensor names renamed through the file's own manifest, any other voice-detect model
  (ECAPA-TDNN, CAM++, ERes2Net) refused by name. The graph is voice-detect's portable path: stem conv, BasicBlocks,
  mean and unbiased standard deviation over time, `seg_1` minus the mean embedding; CLS pooling, one embedding per
  clip. The convolutions are `ggml_conv_2d_direct` (memory of the activations; an im2col grows with the clip by nine
  times the input channels); `LLAMA_VOICEDETECT_IM2COL=1` takes im2col. `common/speaker.{h,cpp}`: the Kaldi FBank
  (povey window, pre-emphasis, snip_edges, per-clip mean normalisation) and an embedding per clip in a context made
  for it and freed after, so the weights park between calls.
- **Backend `0046`.** `speaker_naming.h` is a port of parakeet.cpp's `speaker_identifier.cpp` and
  `speaker_registry.cpp` and of parakeet-cpp's Go: the registry (a name's vectors summed into a centroid of normalised
  vectors; family, dimension and weights fingerprints; strict mode), the offline naming (each slot's clean pieces of
  ≥ 0.2 s, ≥ 2 s in all, the newest 30 s, one embedding; the best voice must reach the accept cosine and lead the
  runner-up by the margin), the profiles JSON, the name score (`%.4f`, read back as float32), VoiceVerify (Go's
  `cosineDistance`, confidence 0-100). Options as parakeet-cpp reads them: `speaker_threshold` (a distance;
  accept = 1 − d), `speaker_margin`, `voice_verify_threshold`, `speaker_strict`; `speaker_component` refused.
  `audio_input.h`: a 16 kHz mono 16-bit WAV is read as is, anything else goes through LocalAI's own ffmpeg command.
  The two models park and come back together; a request holds both; Status names the encoder.
- **Server `0017`** (`v520/server-speaker.series`): llama-cpp lists `VoiceEmbed`, `VoiceVerify` and
  `speaker_recognition` (not `VoiceAnalyze`). `server.series` stays what is armed until this engine moves.
- **A model file** (RULE 2: the operator names it; the options are the live entry's):

  ```yaml
  name: nemotron-3-diarization-speakers
  backend: llama-cpp
  parameters:
    model: parakeet-cpp/nemotron-3-diarization-q8_0.gguf
  known_usecases: [diarization, speaker_recognition]
  options: [speaker_model:voice-detect-wespeaker-resnet34.gguf]
  ```

| check (CPU) | result |
|---|---|
| FBank against voice-detect.cpp `bca46bc`, three clips | identical byte for byte |
| embedding against voice-detect's `embed_path` | cosine 1.00000000 (network max abs 7e-7) |
| speed, 4 threads, a 3 s clip | direct 176 ms, im2col 134 ms (cosine 0.9999989), voice-detect 56 ms (its AVX-512 kernels) |
| `test-speaker`; `test-llama-archs` | pass; 162 tests |
| the naming against parakeet.cpp's own C++ (differential, 3,000 random recordings) | no difference |
| `speaker_naming_test`, `audio_input_test`, `diarize_reply_test` | 62, 12, 20 checks pass |
| end to end over gRPC against parakeet.cpp's C API, f16 diarizer | Status's identity, family, dimension; VoiceEmbed cosine 1.00000000 (3 clips and the 23.6 s file); VoiceVerify 0.197081 and 0.803867, equal; profiles equal with and without voices; names Ada and Bob equal; another family refused with the same words; names kept through the filters; MP3 44.1 kHz stereo; a loose threshold and margin equal |
| the same, q8_0 diarizer | 7 differences, all from the diarizer's CPU q8_0 edge (10.82 against 10.81, §3): slot 1's audio 10 ms longer, Bob 0.9809 against 0.9797, the profile at cosine 0.9967. On the B70 the edge is parakeet.cpp's (§6 row 1) |
| without a speaker model; bad options; a missing or wrong file | `FAILED_PRECONDITION`, profiles refused, Status `UNIMPLEMENTED`; each refused with parakeet-cpp's words |
| a build without the architecture | compiles; a `speaker_model` fails the load and says why |
| the series | 76 inner patches on `7c02357` with no fuzz; engine tree `a75dc8c7`, server tree `feb41561`; name `sycl_f16-2447394608c5` |

## 8. On the card, and the second cut (#73)

München, `sycl_f16-2447394608c5` on the B70, 2026-12-09, q8_0 diarizer, against the live parakeet-cpp binary on its
CPU path (clips cut from the fixture: A1 0.5-5.5 s and A2 14.78-18.75 s speaker 0, B1 6.85-10.8 s speaker 1):

| row | ours | parakeet-cpp |
|---|---|---|
| encoder | `voicedetect:wespeaker_resnet34:models/wespeaker_voxceleb_resnet34.onnx:256`, `sha256:72040372…29da`, 256 | the same |
| profiles, no voices | speaker 0 8.99 s clean, speaker 1 9.57 s; cosine 1.000000 | — |
| names, Ada (A1) and Bob (B1) enrolled | Ada 0.9417, Bob 0.9796 on every segment; 551 ms warm (first 6,414 ms, JIT) | identical; 1,898 ms |
| VoiceEmbed A1, B1, A2 | cosine 1.000000 each; 148-152 ms warm (first 3,864 ms) | 229-290 ms |
| VoiceVerify A1-A2; A1-B1 | 0.22521344, verified, 54.957314; 1.0065542, not | 0.2252134, 54.95732; the same |
| a 3 s clip, 5 warm runs | direct 100.0 ms; `LLAMA_VOICEDETECT_IM2COL=1` 15.6 ms; cosine 0.9999995 | — |
| park the pair | `park_size` 135,032,832 (diarizer 108,511,488 + encoder); Diarize with voices while parked 864 ms, the same names; `unparks` 1 | — |
| MP3 44.1 kHz stereo | ffmpeg reachable from the backend; 5 segments, VoiceEmbed 256 values, as parakeet-cpp's | — |
| refusals | as on the CPU; strict with a voice of unknown origin: the same words, `INTERNAL` | `UNKNOWN` |

Found on the way: **the live `vulkan-parakeet-cpp` backend aborts in VoiceEmbed on the iGPU** (SIGABRT in
`ggml_backend_sched_split_graph` from voice-detect's `ResNet34Encoder::forward`): the live `-igpu` entries cannot embed
a voice today. And neither backend reported `encoder_family`/`encoder_weights` in VoiceEmbed, so voices registered
through LocalAI carried no fingerprint.

**The second cut, `engine-520-speaker-im2col` (`sycl_f16-35690b244979`):**

- **im2col by default (inner 1049).** 6.4 times faster on the B70. Measured on the CPU, 4 threads, best of 3:

  | clip | direct: compute buffer, time | im2col: compute buffer, time |
  |---|---|---|
  | 3 s | 8.9 MiB, 183 ms | 22.4 MiB, 149 ms |
  | 23 s | 68.7 MiB, 1,431 ms | 172.9 MiB, 1,112 ms |
  | 60 s | 179.4 MiB, 3,660 ms | 451.2 MiB, 3,426 ms |

  Both grow with the clip; 1048's comment ("nine times") overstated im2col's cost, it is about 2.5 times. The direct
  convolution reproduces voice-detect.cpp's arithmetic; im2col, as `ggml_conv_2d` builds it, holds the input in F16
  (unless the kernel is BF16), and the embedding minus the model's mean embedding carries that rounding to cosine
  0.9999989 (*corrected 2026-12-09: first put down to the order of the sums; §10.2 found the F16 rounding in the
  recognizer's subsampling, where an F32 im2col cut the error three times; an F32 im2col for this encoder is not
  measured*): VoiceVerify distances move by about 1e-4 (0.197163 against 0.197081),
  names and profiles do not move. `LLAMA_VOICEDETECT_IM2COL=0` keeps the direct path.
- **VoiceEmbed's fingerprint (0048).** `encoder_family` and `encoder_weights` set, as the proto asks of a backend that
  can tell; LocalAI's registry keeps them, so registered voices are checked by family and weights, and pass strict mode.
- **`UNKNOWN` for "diarize failed" (0048)**, as parakeet-cpp's plain Go error; LocalAI answers 500 for either.
- Checked end to end against parakeet.cpp's C API (f16), with each path: all passed (names, profiles, VoiceVerify within
  1e-4 / 1e-7, the fingerprint, strict with and without it, `UNKNOWN`). 77 inner patches on `7c02357`, no fuzz; tree
  `4926a734`.

## 9. Open

- **`engine-520-speaker-im2col` (`sycl_f16-35690b244979`) on the B70** (München, 2026-12-09, against the live
  parakeet-cpp's CPU path; timed beside builds, so under load):
  - names and `name_score` equal on every segment, with and without voices; profile and VoiceEmbed cosine ≥ 0.9999993,
    the same with `LLAMA_VOICEDETECT_IM2COL=0`;
  - VoiceVerify same-speaker 0.225198 against 0.225213 (1.5e-5), different-speaker 1.006382 against 1.006554 (1.7e-4,
    a little over §8's ~1e-4);
  - Diarize with voices 81-85 ms against ~1,775 ms; VoiceEmbed 11-28 ms against ~280-300 ms, 23 s in 115 ms (direct
    376) against 1,397 ms; Diarize while parked 221 ms;
  - the fingerprint is returned and strict mode serves voices with it, refusing others with `UNKNOWN`; the pair parks
    at 135,032,832 B and comes back with the same names;
  - the compute buffer was not read (its `sched_reserve` line is in `GET /api/backend-logs/<model>`).
  
  The swap, and moving the live entries off parakeet-cpp, need the operator's word.
- **The live iGPU entries cannot embed a voice** (above): our engine on the B70 is the remedy on the table; an upstream
  report for voice-detect.cpp's Vulkan path is not yet written.
- **#71:** speech recognition (parakeet TDT 0.6B v3): built, gated on the CPU (§10) and on the B70 (§10.4,
  identical to the live parakeet-cpp). The live STT model moves only on the operator's word.

## 10. Speech to text on our engine (#74, route C): the design

*The operator, relayed by München on 2026-12-09: "I want VAD, STT and ASR, running on llama.cpp and if possible
in a single model". Of architecture's four routes (iGPU as now; the -b70 Vulkan file; parakeet.cpp on SYCL; a TDT
decoder in our engine), this is the last, the one that is "our engine". The file is the live one, read as
shipped: `parakeet-cpp/tdt-0.6b-v3-f16.gguf`, 1,441,046,400 B, sha256 `8ba47343…5abb22` (checked here).*

The file: `parakeet.arch = hybrid_tdt_ctc` (no CTC tensors in it; parakeet.cpp decodes such a file with TDT),
FastConformer 24 × d 1,024, 8 heads, FFN 4,096, conv kernel 9 with batch norm, 8× conv subsampling (256
channels), no xscaling; mel 128 at 16 kHz, n_fft 512, window 400, hop 160, preemph 0.97, **per-feature
normalization**; 8,192 SentencePiece pieces, blank 8,192; predictor 2-layer LSTM 640; joint 640; durations
0–4; max 10 symbols per frame.

| piece | where | what |
|---|---|---|
| encoder | libllama, arch `parakeet` (1046's), kind `tdt`/`hybrid_tdt_ctc` | the conv subsampling and the conformer blocks of **parakeet.cpp's batched path** at one clip (*corrected 2026-12-09: the design said mtmd's `mtmd_graph_parakeet`; the port follows parakeet.cpp's own graph, §10.2*), then the joint's encoder projection: 640 values per 80 ms frame. Batch norm folded as parakeet.cpp folds it (`w/√(var+1e-5)`, `b−mean·scale`). Full attention to 8,192 frames, the 128-frame local window beyond, as both do |
| one clip = one ubatch | the caller | an input row is 8 mel frames and a flag; one output row per 80 ms frame |
| mel | `common/` | 1046's port of parakeet.cpp's front end, plus its per-feature normalization |
| decoder | `common/transcribe.*`, CPU | parakeet.cpp's `tdt_greedy` line for line: LSTM predictor and per-step joint as small ggml graphs on the CPU backend, weights (~70 MB) read from the same file — where parakeet.cpp runs them too |
| text | `common/transcribe.*` | pieces to text, words with times and confidence, parakeet.cpp's JSON document |
| tool, tests | `tools/transcribe`, `tests/test-transcribe.cpp` | the gate's dump; refusals, mel normalization, the decoder on a toy model |
| backend | our LocalAI backend | `AudioTranscription` answered as parakeet-cpp's offline path answers: text, NeMo segments, words on request, tokens; the diarizer and speaker encoder as companions, as in the live entry |

- **Why libllama and not libmtmd.** mtmd's parakeet is an LLM's ear: its loader wants the converted `a.blk.*`
  file and always projects to an LLM. 1046 and 1048 already read parakeet.cpp's and voice-detect.cpp's files as
  libllama models, where the engine's parking, paging and refusals apply. The graph is parakeet.cpp's batched path,
  the arithmetic the gate compares against (*corrected 2026-12-09: "the graph code is mtmd's" was the design, not
  what was built*).
- **Why the decoder stays on the CPU.** ~17 M parameters, run step by step (one joint per frame advance, one
  LSTM step per token): small graphs, where a GPU pays its launch cost per step. parakeet.cpp runs them on the
  CPU on every backend. If the measured decode time shows otherwise, it moves (PERFORMANCE rule).
- **Gate:** against parakeet.cpp `01abde80` on the CPU, as for 1046 — the mel bytes, the encoder output, the
  token ids, the text and the word times — on its fixtures and on multilingual clips.
- **Then VAD** (Silero, parakeet.cpp's `silero-vad` GGUF) and the **single file** (parakeet.cpp's bundles
  carry ASR, VAD and diarization in one GGUF): designed after the STT gate.

### 10.1 What was built (`engine-520-stt`, `sycl_f16-8806d90cd2f7`, 2026-12-09)

Inner 1050 (outer 0049) and the backend (outer 0050), on `engine-520-speaker-im2col`, which is not touched; the server
is `server-speaker.series`, unchanged (llama-cpp already lists `AudioTranscription` and the transcript usecase).
`deploy/localai/patches/v520/README.md` has the series; 78 inner patches apply to `7c02357` with no fuzz (checked on
a clean export), and the two mails reproduce trees `bb000614` and `6803eeeb`.

### 10.2 The gate against parakeet.cpp `01abde80` (CPU, 4 threads)

Every clip gives the same text, token ids, token times and word times. On the 700 s clip, that holds over 2,701 tokens.
`dec_ref` runs our decoder on parakeet.cpp's own encoder output, so the "decoder alone" column separates our decoder
from our encoder:

| clip | frames | tokens | confidence, end to end | confidence, decoder alone | encoder: median relative error, lowest cosine |
|---|---|---|---|---|---|
| mls-dutch0 | 194 | 65 | 0.0017 | 0.0001 | 3.1e-04, 0.9999995 |
| mls-dutch1 | 127 | 46 | 0.0005 | 0.0001 | 3.1e-04, 0.9999971 |
| mls-french0 | 207 | 90 | 0.0002 | 0.0001 | 2.9e-04, 0.9999970 |
| mls-french1 | 242 | 114 | 0.0002 | 0.0001 | 2.9e-04, 0.9999952 |
| mls-german0 | 225 | 72 | 0.0003 | 0.0001 | 2.9e-04, 0.9999995 |
| mls-german1 | 180 | 62 | 0.0005 | 0.0001 | 2.8e-04, 0.9999964 |
| mls-italian0 | 212 | 86 | 0.0005 | 0.0002 | 3.0e-04, 0.9999930 |
| mls-italian1 | 247 | 90 | 0.0007 | 0.0001 | 3.1e-04, 0.9999983 |
| mls-polish0 | 228 | 106 | 0.0001 | 0.0000 | 2.6e-04, 0.9999992 |
| mls-polish1 | 232 | 110 | 0.0006 | 0.0001 | 2.9e-04, 0.9999967 |
| mls-portuguese0 | 250 | 98 | 0.0010 | 0.0001 | 2.9e-04, 0.9999896 |
| mls-portuguese1 | 250 | 97 | 0.0004 | 0.0001 | 3.1e-04, 0.9999994 |
| mls-spanish0 | 204 | 61 | 0.0002 | 0.0000 | 2.7e-04, 0.9999910 |
| mls-spanish1 | 233 | 82 | 0.0005 | 0.0001 | 3.0e-04, 0.9998370 |
| tts-design | 25 | 11 | 0.0001 | 0.0000 | 2.7e-04, 0.9999998 |
| tts-read | 47 | 22 | 0.0000 | 0.0000 | 2.8e-04, 0.9999998 |
| long700 (local attention, tiled) | 8,750 | 2,701 | 0.0024 | 0.0002 | 3.1e-04, 0.9997671 |
| two_speakers | 295 | 128 | 0.0002 | 0.0000 | 2.5e-04, 0.9999989 |

- **The confidence gap comes from the encoder, not the decoder.** With parakeet.cpp's encoder output, our decoder is
  within 2e-4 at the printed 4 digits on every clip. End to end, the encoder's rounding goes through the joint, and a
  low-confidence token (0.56) moves by up to 0.0024. The encoder's median error is the same on short clips and on the
  long one, and it is spread over the whole clip, not gathered at tile edges or at the local window. Its lowest cosine
  is on single frames (frame 540, 2.3e-2 relative). *Corrected 2026-12-10: the rounding is parakeet.cpp's. A float64
  NumPy reference was run on the same weights and the same mel. Our encoder output is within a median 5e-7 relative
  of it, and parakeet.cpp's within 3e-4 (tts-read, mls-dutch0; §11.3 for the 110m).*
- **The gate's bound is set from that split** (*first a flat 2e-3 on the end-to-end confidence, which long700
  crossed*). The decisions must be identical. The decoder alone must be within 5e-4. The encoder's median relative
  error must be within 5e-4. The end-to-end confidence is reported, not bound.
- **F32 im2col.** `ggml_conv_2d` builds its im2col in F16, unless the kernel is BF16. That rounds the subsampling's
  input to about 6e-4 relative, three times parakeet.cpp's error. `asr_conv_2d` builds it in F32. §8's speaker encoder
  uses the F16 one; that note is corrected above.
- **Long clips.** Past 8,192 frames the attention is local, (128, 128), as parakeet.cpp's. Past 1,024 frames (82 s) the
  subsampling runs in tiles with a 64-mel-frame halo, and the result is bit-identical to one pass. test-transcribe
  checks a toy model against a float64 reference: the local window at 6.6e-7, and the tiles. `LLAMA_PARAKEET_ATT_CONTEXT`
  and `LLAMA_PARAKEET_SUB_TILE` force either path.
- **Time** (CPU, 4 threads, 19.3 s of audio, the whole process including the model's load): ours 2.2–2.3 s
  (encode 2.0–2.1 s, decode 93–98 ms), parakeet.cpp 3.6–4.0 s. On 700 s: encode 109 s, decode 8.1 s.

### 10.3 The backend, end to end over gRPC (CPU)

The reference has two parts. parakeet.cpp's C API (`pk_asr_ref`) gives the transcription, the diarization, the
combined result and the profiles. The parakeet-cpp backend's own Go reply code, run on that output, gives the
expected replies.

The following answers are equal to the reference:
- **AudioTranscription:** plain, with words, with a segment gap, with diarize, and through a diarizer's `asr_model`.
- **Diarize with `include_text`:** plain, with the duration filters, and with profiles.
- **The other RPCs:** VoiceEmbed, MP3 input, the stream refusal, Predict and Free.
- **Refusals:** the ten load refusals.

In every load shape and at 1 or 4 threads, the diarizer's segments differ from parakeet.cpp's at one edge only. That
edge is §3's known 10 ms difference of the q8_0 diarizer on the CPU (10.82 against 10.81). parakeet.cpp gives 10.81 at
1, 2 and 4 threads. The check allows that one edge.

Deliberate differences from parakeet-cpp:
- **segment_gap_threshold:** a value that is not a whole number fails the load. parakeet-cpp reads it as 0.
- **Missing or bad audio:** a missing `dst`, or audio that cannot be decoded, is `INVALID_ARGUMENT`. parakeet-cpp
  returns `UNKNOWN`.
- **Naming in `Diarize include_text`:** uses the model's `speaker_threshold` and `speaker_margin`. parakeet-cpp uses
  the C defaults.
- **Options:** VAD, the word filter, bundle components and `sound_model` are refused by name. `batch_max_size`,
  `batch_max_wait_ms`, `diarization_latency` and the other `vad_*` options are logged as not used.

**RULE 1 shortcut:** the end-to-end build resumed the 1049 build tree, with 1050 and the backend's files copied in. It is
the same as a fresh `prepare.sh` tree, and the clean export above shows that.

### 10.4 Open

- **`sycl_f16-8806d90cd2f7` on the B70** (München, 2026-12-09, over gRPC against the live parakeet-cpp;
  `diarization_model` only, as the operator took WeSpeaker out of the live speech entries "for now"):
  - 21 clips plus a 799.9 s file (them, six times): text, segments (text, start, end, tokens) and words with their
    times identical on all 22, the long file's 1,847 words included; three repeats identical;
  - AudioTranscription with diarize, and Diarize `include_text`, on a 24.87 s clip and the long file: identical;
  - short clips 195-459 ms against 179-3,172 ms; the 799.9 s file in 6.4 s against 106.3 s; Diarize on it 6.2 s
    against 129.4 s;
  - the park: 1,480,186,624 B; a request while parked 910 ms, the same text; the diarizer (108,511,488 B) stays parked.
  
  The swap, and moving the live STT entry off parakeet-cpp, need the operator's own word.
- **VAD** is §11.2.

## 11. Voice activity detection on our engine (#74 route C, step 2, `engine-520-vad`, 2026-12-09)

**What runs today** (*corrected 2026-12-09, from München's look at the node*). `/v1/vad`, model
`audio-cpp-silero-vad`: LocalAI's audio-cpp backend runs audio.cpp's bundled `silero_vad_16k.safetensors` (sha256
`d7fb67a5…`), whose 16 kHz weights are byte-equal to silero-vad 6.2.0's `silero_vad.onnx` (sha256 `1a153a22…`), and
cuts it as silero-vad's Python `get_speech_timestamps`. The node has no silero-vad backend and no onnx-community ONNX.
**This section's gate below was taken against the wrong reference** (silero-vad-go on the v5 ONNX `a4a068cd…`); §11.2
is the one against what runs. `app/ask/transcribe.py` reads the segments.

**What was built.** Two engine commits and one server commit (`v520/README.md`):

- inner 1051, `common/vad`: a port of parakeet.cpp's `src/silero_vad.cpp` (MIT) that reads parakeet.cpp's GGUF layout.
  The DFT, the four convolutions and the LSTM's input projection run as one CPU graph over up to 1,024 windows; the
  recurrence runs window by window. The cut is silero-vad-go's Detector, in integer samples;
- backend `0052`: `VAD` answered as silero-vad answers it;
- server `0018`: llama-cpp lists `VAD`.

**The weights.** parakeet.cpp's own converter cannot read the live ONNX, for two reasons: its weights are If-branch
initializers, and its LSTM is ONNX's op with gates i, o, f, c. `tools/silero_vad_gguf.py` reads both. Its output is
byte-identical to the file gated below.

parakeet.cpp's published `silero-vad-f32.gguf` (sha256 `1398e5ce…`, "6.2.3", converted from the ONNX `1a153a22…`)
differs from the v5 file by up to 0.62 in probability. *Corrected 2026-12-09:* that made it "different" only from the
wrong reference. Its 16 kHz tensors are equal to the 6.2.0 conversion, so **it holds the live weights** (§11.2).

**The gate** (CPU, 4 threads). Reference: onnxruntime on the v5 ONNX, in silero-vad-go's loop (*not the live
entry*, above).

| check | result |
|---|---|
| 22 clips, 32 ms to 700 s (MLS in 7 languages, TTS, two speakers, silence, noise, 512 and 1,025 samples) | the same segments on every clip; probabilities within 2.5e-6 |
| 700 s of audio | 1.3 s (21,874 windows) |
| `test-vad`: random model against float64, 1,100 windows across the batch boundary | 4.1e-7 |
| end to end over gRPC: defaults, and threshold 0.3 / 250 ms / no pad | the same segments as silero-vad's |
| refusals: under 512 samples, a threshold outside (0, 1), other RPCs, VAD on another model | as specified |

**Deliberate differences from silero-vad.**

- A duration option past 37 hours is read as not parsed. In Go it overflows in samples.
- Every RPC but `VAD` answers `UNIMPLEMENTED`, with a message saying so. silero-vad answers its Go base's defaults.

**Not reinvented.** whisper.cpp has the standard alternative: a ggml Silero VAD (`whisper_vad_*`, its own
`ggml-silero-v5.1.2.bin`, converted from PyTorch's JIT model). Adopting it would mean linking whisper.cpp into the
llama-cpp backend and taking its file format. It would pay off if the speech models moved to whisper.cpp. Here,
parakeet.cpp's layout and port sit beside the recognizer that already uses them.

**Open.**

- Superseded by §11.2: no VAD rows are taken on `99eabaac03b9` or `e7ef06488d15`.
- **Weights: A, today's converted** (operator, 2026-12-09, "A"). Today's are silero-vad 6.2's (above), not the v5
  ONNX this section first named.

### 11.1 One model for speech (step 3, `engine-520-speech-one`, `sycl_f16-e7ef06488d15`)

Not parakeet.cpp's bundle GGUF. A speech model's `vad_model` names the Silero GGUF, as it already names its diarizer
(`0053`). One LocalAI entry, `known_usecases: [transcript, diarization, vad]`, then answers all three from one process.
The node already pins `[speech] stt_model` and `vad_model` separately and trims each clip itself
(`app/ask/transcribe.py`), so it gets the single model by naming that entry in both settings.

- **A deliberate difference from parakeet-cpp.** There, `vad_model` also cuts the transcription (it implies
  `vad: true`), and `VAD` uses libparakeet's own cut. Here the transcription is not cut, the load's log says so, and
  `VAD` gives the same cut as the standalone model. `vad: true` stays refused by name.
- **Checked over gRPC (CPU).** With `vad_model`, `AudioTranscription` and `Diarize` give the same answers as without
  it. The STT e2e (40 checks) still passes. Its `VAD` answers here were silero-vad-go's, the wrong reference: §11.2.

### 11.2 Speech as the live entries answer it (`engine-520-speech-vad62`, `sycl_f16-2e4a80fb0fc3`)

`engine-520-speech-one` + `0054` (inner 1052; tree `41946810`). `VAD` answers as `audio-cpp-silero-vad` does:

- **The cut:** silero-vad's `get_speech_timestamps`, as audio.cpp ports it. Every window is scored, and the last is
  completed with zeros. Speech shorter than 250 ms is dropped. A segment is split at `max_speech_duration_s`. The
  padding stays within the audio, and an open segment ends at the audio's end. Answers are in seconds, as audio.cpp
  converts samples.
- **The options:** audio-cpp's eight (`threshold`, `min_speech_duration_ms`, `max_speech_duration_s`,
  `min_silence_duration_ms`, `speech_pad_ms`, `neg_threshold`, `min_silence_at_max_speech_ms`,
  `use_max_poss_sil_at_max_speech`), with or without `session.`. Short audio is answered.
- **The companion:** a speech model's `vad_model` (`0053`) answers with the same cut.

**The weights.** Either of two files, with equal 16 kHz tensors:

- `tools/silero_vad_gguf.py` on silero-vad 6.2.0's ONNX (`--version "silero-vad 6.2.0"`; its output is
  byte-identical to the file gated);
- parakeet.cpp's published `silero-vad-f32.gguf` (`1398e5ce…`). *RULE 1: no conversion is needed; this file is
  identical where it is read.*

**The gate** (CPU, 4 threads). Reference: audio.cpp `f7698a7c`'s own `SileroRuntime`, built from its source, on its
bundled safetensors.

| check | result |
|---|---|
| 22 clips, 962 s (§11's, including 512 and 1,025 samples) | 287 segments, identical in samples; probabilities within 4.83e-6 |
| `test-vad`: the cut on synthetic probabilities (short speech, open speech, a dip, close segments, max speech, `neg_threshold`); the zero-completed last window | as `get_speech_timestamps` |
| end to end over gRPC: defaults, options with and without `session.`, max speech 3 s (292 segments on 700 s), short audio | as audio.cpp's |
| the companion `vad_model`: `AudioTranscription` and `Diarize` | unchanged |
| 80 inner patches on `7c02357` | apply with no fuzz |

**Deliberate differences from audio-cpp.**

- A value that does not parse fails the load. audio-cpp fails at the first request.
- Unknown option keys are ignored, as the backend's other options are. How audio-cpp treats them is not checked here.

**Live since 2026-12-10 07:00:27Z** (the operator, relayed by München: "Build step 2 and switch the voice engine").
`2e4a80fb0fc3` serves VeGa and every B70 voice entry; `12008e68e3f4` stays installed for rollback. München's gates:

- embedders exact, each fingerprint byte-equal to its `12008e` statement: bge-m3, medcpt-query, nemotron, qwen3-4b;
- STT equal to parakeet.cpp's CPU path, 67 of 67 over gRPC and 64 of 64 over HTTP. The live `-b70` Vulkan entry was
  not the reference: only 29 of its 64 answers matched the CPU's;
- `two_speakers.wav` identical to `12008e`; VAD 21 of 21; the STT park 1,480,186,624 B, its parked answer identical;
  chat, rerankers, TTS and MADLAD pass; no GPU reset.

Left on parakeet-cpp: `parakeet-cpp-nemotron-3-diarization-asr` (§11.3).

### 11.3 The diarizer with `tdt_ctc-110m` (`parakeet-cpp-nemotron-3-diarization-asr`), CPU, 2026-12-10

**The entry.** The diarizer `nemotron-3-diarization-q8_0.gguf`, with `asr_model:parakeet-cpp/tdt_ctc-110m-f16.gguf`.

**The recognizer's file.** 267,452,544 B, sha256 `7f9a6376…81faf1` (checked here). It is NVIDIA's English
`parakeet-tdt_ctc-110m`: `hybrid_tdt_ctc`, 17 layers × d 512, 80 mels, 1,024 pieces, a bias on every linear, and a CTC
head. Both parakeet.cpp and ours decode it with TDT. `2e4a80fb0fc3` reads it with no engine change.

| check (CPU) | result |
|---|---|
| §10.2's gate on 17 clips | 15 identical: text, token ids, token times, word times |
| | 2 differ at near-ties: mls-portuguese1 at one word ("Vedurisolis", parakeet.cpp "Vedurisolius"), long700 at a few |
| our decoder on parakeet.cpp's encoder output | identical decisions on all 17 |
| the encoder against a float64 NumPy reference | ours: median 4e-7 relative; parakeet.cpp: 2.7e-4 |
| the float64 encoder output, decoded (mls-portuguese1) | ours, not parakeet.cpp's |
| §10.3's gRPC check, the 110m as the recognizer: A, B, C (this entry's shape), D, the refusals | 40 of 40 |

- **long700 has no float64 decode.** It is 8,750 frames, so the attention is local.
- **The two clips are not English**, and the model is English-only. Its near-ties are where rounding decides, and the
  larger rounding is parakeet.cpp's.
- **A card pass is compared with our CPU answer.** Where it differs from parakeet.cpp's, the float64 reference
  decides.

**Decided (the operator, 2026-12-10, "A"): the 110m is replaced.** The entry's `asr_model` becomes `tdt-0.6b-v3`,
which is multilingual like the live STT, and the entry moves to our engine in the same step. That shape, the diarizer
with `asr_model` set to the 0.6B, already passes §10.3's section C on the CPU. On the card, a copy of the entry must
answer identically to the live STT entry before the live entry changes (München).

**Done (München, 2026-12-10).** The entry runs on `2e4a80fb0fc3` with the 0.6B. Before, it ran on the B70 through
Vulkan: `parakeet-cpp` is an alias of `vulkan-parakeet-cpp`, on device 0. *Corrected: §11.2 had its device as
unclear.*

- **Copy against the live `-b70` STT entry:** 88 of 88 identical.
  - Over HTTP, 84: 21 clips × plain, words, diarize and `include_text`.
  - Over gRPC, 4: the 799.9 s file in both shapes.
- **The load:** it accepted the `-b70` env and the live sampling parameters.
- **The park:** 1,480,186,624 B, and the parked answer is identical.
- **Times:**
  - the 84 HTTP requests took 24.1 s on the copy, against 19.9 s on the live STT entry. The copy's first request
    included its load (5.8 s); its other 83 took ~18.3 s. No per-request slowdown;
  - the long file over gRPC: plain 3.9 s, words 3.8 s, diarize 8.5 s, `include_text` 5.5 s.
- **The live entry changed in place:**
  - the backend, the env and the recognizer changed, and park is on;
  - its usecases and sampling parameters did not change;
  - the old YAML is kept for rollback;
  - a live `Diarize include_text` gives the same answer as the copy.

`tdt_ctc-110m` stays on disk. There is no CPU build of `2e4a80` on the node, because the SYCL package does not start
without a card. A CPU reference there would need one.
