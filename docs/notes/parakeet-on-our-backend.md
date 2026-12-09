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

## 6. Open

- **München:** build `engine-520-speech` (`sycl_f16-12008e68e3f4`) and the server with `0016`, then on the B70: the
  whole fixture against these CPU rows, the park cycle (`GGML_SYCL_PARKABLE=1`, `E2E_PARK=1`), and the gates as for
  any new engine. The swap needs the operator's word, and so does the card that runs speech (B70, iGPU, or staying
  on parakeet-cpp — asked once, 2026-12-09).
- **#71:** speech recognition (parakeet TDT 0.6B v3) and WeSpeaker. Only then does the live STT model move, and only
  on the operator's word.
