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
  convolution reproduces voice-detect.cpp's arithmetic; im2col reorders the sums and the embedding minus the model's
  mean embedding carries it to cosine 0.9999989: VoiceVerify distances move by about 1e-4 (0.197163 against 0.197081),
  names and profiles do not move. `LLAMA_VOICEDETECT_IM2COL=0` keeps the direct path.
- **VoiceEmbed's fingerprint (0048).** `encoder_family` and `encoder_weights` set, as the proto asks of a backend that
  can tell; LocalAI's registry keeps them, so registered voices are checked by family and weights, and pass strict mode.
- **`UNKNOWN` for "diarize failed" (0048)**, as parakeet-cpp's plain Go error; LocalAI answers 500 for either.
- Checked end to end against parakeet.cpp's C API (f16), with each path: all passed (names, profiles, VoiceVerify within
  1e-4 / 1e-7, the fingerprint, strict with and without it, `UNKNOWN`). 77 inner patches on `7c02357`, no fuzz; tree
  `4926a734`.

## 9. Open

- **München, `engine-520-speaker-im2col` (`sycl_f16-35690b244979`) on the B70:** rows 1b-1d and 3 again with the
  default (im2col), the VoiceEmbed fingerprint, strict mode with it; then the gates as for any new engine. The swap,
  and moving the live entries off parakeet-cpp, need the operator's word.
- **The live iGPU entries cannot embed a voice** (above): our engine on the B70 is the remedy on the table; an upstream
  report for voice-detect.cpp's Vulkan path is not yet written.
- **#71:** speech recognition (parakeet TDT 0.6B v3). Only then does the live STT model move, and only on the
  operator's word.
