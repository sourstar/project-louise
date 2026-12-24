# Our LocalAI patches on v5.2.0

The operator, 2026-12-08: "I want to update localai to the latest version v5.2.0, port the patches then I will update".

| | base | patches | tree after the last |
|---|---|---|---|
| engine (`../staged/engine-520.series`) | LocalAI v5.2.0 `238b1cbd` (2026-12-05), llama.cpp `a4e5552d` (2026-12-04) | P1 + 33 | `7b3c4939` |
| server (`server.series`) | the same | P1 + 15 | `89fbd5e8` (`53b00359` before 0016, `bf476753` before 0015, `db6e0222` before 0014, `68ce6144` before 0013, `90d13fad` before 0012, `bcb67a05` before 0011) |

The engine is `engine-qwen4-fa.series` carried over line by line. The server is the node's server tree carried
over the same way. Applying the files with `git am` onto `238b1cbd` gives both trees byte for byte.

## What left, because upstream now has it

| ours | where upstream has it |
|---|---|
| 0029, the watchdog's settings update (P27, B24) | LocalAI `c02884fb` |
| 0037, llama.cpp moved to `8e23278c` | the new pin `a4e5552d` is later. LocalAI already carries the decision-audio fix (`a1937e98`) |
| 0044's inner patch, `qwen4_moe` | llama.cpp `a4e5552d` |
| inner 0032 (#33380, #33626) | llama.cpp `a4e5552d` |
| inside 0005: the `ggml-sycl.cpp` hunk | upstream keeps src1's strides after the flat copy. The test is kept |

## Inner llama.cpp patches: renumbered 1003–1039

LocalAI v5.2.0 ships 37 llama.cpp patches of its own, numbered 0001–0090. `prepare.sh` applies `patches/*.patch` in glob order.

Ours are therefore renumbered to the old number plus 1000. That way they apply after upstream's patches and never share a number with one.

All 66 patches (LocalAI's 37 and our 29, 1039 included) apply to a clean `a4e5552d` with no fuzz. The patched tree builds on a CPU: libllama, the server and `llama-server` (checked before 1039, which touches SYCL only).

## Merges that took a decision

### `Free()`

v5.2.0 added its own `Free()`. It saves the disk prompt cache within 3 s, stops the server loop, and answers Unimplemented so that LocalAI stops the process.

Ours (0023) parks a model that can park. Both now hold:

- **A model that can park** is parked. The process lives on and nothing is saved, because nothing is lost.
- **A model that cannot park** goes through upstream's save, then gets Unimplemented. Our message is kept: "this model cannot park, stop the process to free the device".
- **Without parking in the tree** (`LOCALAI_HAS_PARK` 0), `Free()` is upstream's own.

The shared part is `freeByStopping()`.

### Context on demand (0008)

`parse_options` takes the vocabulary, not the context, as before. Upstream's new code in `grpc-server.cpp` reads no `llama_context` either: there is no `get_llama_context()` left.

### `LoadModel`

Upstream added `configure_backend_sampling` and request priority. These now sit beside our `loaded_pooling_type` and keep-context lines. Each side is kept whole.

### Server

- `SystemInformations` takes upstream's fifth parameter, `remoteLoaded`.
- The model size is upstream's lazy `modelSize()`. A park's return registers it again.
- A load refused for room (`no_room_on_device`) records no load failure, inside upstream's new load goroutine.
- `withNodeEnv` (upstream's prompt-cache env) comes before our model-name env.
- `applyNoAvailableNodes` comes before our `applyNoRoomOnDevice`.
- `park_host_floor_bytes` is an instance setting (0010). v5.2.0's guard test asks every runtime setting for its scope in a cluster; the floor is the RAM a park leaves free on its own host, so each frontend keeps it, as every setting was kept before. München's build of the server tree found it: one `core/config` test failed, and it passes on the base.

## Server 0011: a clinfo that failed is asked again (B29)

After the 22:24:01Z restart of 2026-12-08, `/api/resources` listed the integrated GPU and not the B70. LocalAI asks
clinfo once, with a 2 s timeout, and keeps a failure for the life of the process; the first `clinfo --json` in the
container took 10.68 s, later ones 0.15 s (München). `0011` is the diff written out for upstream
(`../../upstream/localai-clinfo-failure-kept/`), unchanged: an answer is kept, a failure is asked again after 30 s,
doubling to 10 min, a run may take 15 s, and each caller gets its own copy of the list. `pkg/xsysinfo` passes 189
specs under `-race` with 0011 last. Until a server built with it is live, the B70 comes back with a LocalAI restart
in a container where clinfo has already run once (warm).

## Server 0012 and 0013: the B70 is discrete, and the iGPU stays out of the totals (B28, B27)

`/api/resources` on the node read 66.3 GB of GPU memory, "unified", device "AMD Raphael": the Raphael iGPU's
33.77 GB (its GTT pool, the host's RAM, #12058) added to the B70's 32.53 GB, and the B70 classified integrated by
its name, "Intel(R) Graphics [0xe223]". `0012` (B28) takes the memory kind from clinfo's `DedicatedMemory`, which
wins over the name; `0013` (B27) leaves an integrated GPU out of `totalVRAM`, `MinPerGPUTotalVRAM` and
`aggregateGPUInfo` when a discrete one is there. Both are the diffs written out for upstream
(`../../upstream/localai-integrated-gpu-beside-discrete/`, diff 1 and diff 2), unchanged. The iGPU's own entry
lists its pool until 0014 (below). `pkg/xsysinfo` passes 199 specs under `-race` on this series; `core/config`
and `pkg/model` pass too.

## Server 0014: Raphael reports its 512 MB (B30)

The operator: "AMD Raphael has only 512 MB", then "do it". amdgpu states the carve-out in `mem_info_vram_total`
and the GTT pool in `mem_info_gtt_total`, and LocalAI already reads both; it folded the pool into the entry's
`total_vram` (#12058). `0014` reports the carve-out as the entry's VRAM and the pool as `shared_pool_total` and
`shared_pool_used`. The totals (`totalVRAM`, `MinPerGPUTotalVRAM`, `aggregateGPUInfo`) and the addon's per-GPU
memory count both (`UsableVRAM`), so a host with only an APU sees the same totals as before; beside the B70 the APU
stays out of them (0013). `pkg/xsysinfo` passes 200 specs under `-race`, one new: Raphael's figures beside a B70;
without the fold in the totals 2 fail. `core/config` and `pkg/model` pass.

## Server 0015: another app's token cookie no longer refuses the administrator's tab (B31)

Since v5.2.0 the studio add-on could not be installed from the UI: "An administrator must make this change in this
browser. An API key or a tool cannot." That is the browser-session check (`ownTab`), not the deployment lock: it
refused any request carrying a non-empty `token` cookie unless the cookie was the launcher's legacy key. Open WebUI
runs on another port of the node's address and keeps its sign-in in a cookie named `token`; cookies do not isolate
ports (RFC 6265 §8.5), so every browser signed in to Open WebUI sent it to LocalAI. Checked live by München on
2026-12-09 (0001-0014): `Cookie: token=x` on a host-grants write answers `not_human_surface`; without it the write
reaches the owner. `0015` refuses the cookie only when it is a credential of this server (a legacy key, or a named
key in the account database, usable or not); where the auth middleware did not run, or the database cannot answer,
it counts as one, as before. The same check guards Studio's share and consent routes, and does the same with sign-in
on, so turning sign-in on would not have cured it. `core/http/endpoints/addons` and `core/http/auth` pass, 14 new
specs among them (`token_cookie_test.go`). Written out for upstream as
`../../upstream/localai-token-cookie-other-app/`. Live since 2026-12-09 01:13Z (München, image `04120e838a91`).

## Not done here

This container has no SYCL toolchain and too little disk for the Go build. These are owed by the build (München, Docker Desktop):

1. `build.sh sycl_f16` with `SERIES_FILE=deploy/localai/patches/staged/engine-520.series`.
2. A CPU build of the gRPC server with `-DLLAMA_GRPC_BUILD_TESTS=ON` and its standalone tests: `embedding_tokens`, `context_on_demand`, `tts_*`, `second_signal`, `park_reply`, `text_pair`.
3. The server tree:
   - `go build -tags nosqlite,purego_utp ./...`;
   - `go test` of `pkg/model`, `pkg/grpc`, `pkg/xsysinfo`, `core/config`, `core/services/voiceprofile`, `core/http/endpoints/localai`;
   - the endpoints suite whole, with Postgres.
4. Every gate of a new engine. On a CPU stand-in, the server's own parking and context-on-demand tests, as for 0037 (25 of 25).

## Upstream's new defaults and invariant 12

v5.2.0's own patches turn several things on by default. Each can be turned off by a `LLAMA_LOCALAI_*` variable or a `localai_*` model option:

- paged serving;
- automatic n-gram drafting (`spec_auto`);
- fast top-k sampling (0021);
- graph arenas;
- the warmup batch;
- `fit_stream` and the MoE prefetch (auto);
- backend sampling under load.

The operator's decision (2026-12-08, choice B): **upstream's defaults stay on**, and the engine is gated with them all on together. Nothing in our series or in the model files turns them off.

The options put to the operator:

- A: turn each one off until it is measured on its own;
- B: keep them and gate them together (chosen);
- C: stay on the previous LocalAI.

What B costs, and what the swap checks:

- A gate that fails does not say which default caused it. Find the cause by turning the defaults off one at a time (each `LLAMA_LOCALAI_*` variable or `localai_*` option) on the failing run only, never by switching them off for every model.
- The gates measure the engine as deployed, never assumed (invariant 12). `exactness = "exact"` collections still take bytes or nothing.
- Memory at load can change: paged serving, graph arenas and the warmup batch all do this. The keeper remembers a model's size as the smallest reading it has seen, and keeps it after an engine swap. So after the swap, each model's at-rest size under the new engine is compared with the remembered one. A larger one means the keeper under-counts that model until it learns the new size.

## 0035: SYCL's binary ops (München's ops gate, 2026-12-08)

München's `test-backend-ops -o ADD` on the card aborted on both engines: `ggml_sycl_op_bin_bcast: unsupported types: dst: f32, src0: f16, src1: f32` (`binbcast.cpp:319`). The case is upstream's `ggml_add_cast` (#32582, F16 + F32 into F32), which CUDA runs; SYCL's `supports_op` said yes to any types and its kernel aborted on the ones it lacks, so every ADD case after it went unrun. The fix was staged for the qwen4 candidate as `staged/0051` (PR #1221; inner 0039, built there with icpx and run on SYCL's OpenCL CPU device). `v520/engine/0035` carries it as inner **1039**: the kernel takes F16 with F32 into F32, as CUDA's does, and `supports_op` answers ADD, SUB, MUL and DIV with the combinations the dispatch runs (`ggml_sycl_bin_bcast_supports`); any other goes to another backend. The hunks are unchanged; they apply with no fuzz on `a4e5552d` and at line offsets only on master, whose dispatch is the same (BF16 included on both). Not built here, not run on a card: München's rebuild and ops gate owe it.

## llama.cpp master (`7c02357`, 2026-12-08)

The operator, 2026-12-08: "Llama.cpp switch to master and fix latest localai".

| | base | patches | tree after the last |
|---|---|---|---|
| engine on master (`../staged/engine-520-master.series`) | the same | P1 + 35 | `6a50f490` (`16f5b419` before 0036) |

`engine-520-master.series` is `engine-520.series` plus one LocalAI commit, `0034`, listed last (after `0035`). It moves `LLAMA_VERSION` from `a4e5552d` to master `7c02357ab206` (111 commits later) and carries the patches onto it. All 67 apply to `7c02357` with no fuzz (1039 at line offsets only). The patched tree equals a hand merge of the same changes. Every changed C/C++ file outside SYCL and Metal passes a CPU syntax check. `engine-520.series` (`a4e5552d`) stays the fallback until master passes its gates.

After `0034` come the fixes made on master alone, which the fallback does not carry: **`0036`** (inner **1040**, PR #1308). A speech step the device had no room for (OmniVoice's backbone context, made for each request, or a graph it could not allocate) failed as error `500`, "TTS prompt processing failed". It now answers `no_room_on_device` (`503`), the server keeps serving, and `app/speech.py` makes room and asks once more (rule B). München's card test (2026-12-08, `sycl_f16-9aac1aeea700`, card full): armed refusal → `503` in 59 ms from the same process; the next sentence `200` in 1.8 s.

What master brings that we want: SYCL `get_rows` int overflow (#33657), in-place ops on a writable backend (#33716), SYCL's top-k mask kernel (#33697).

| patch | what the move to master decided |
|---|---|
| LocalAI `0080-moe-cache-disk-host` (the RAM tier of the MoE cache) | Master rewrote the same MoE cache on 6–7 Dec: a pipelined direct I/O reader for the uploaded experts (#33698), and mmap'd experts pinned in place with `-lm auto` (#33612, #33966). Both paths stay. A group with the RAM tier uploads from its host cache. Every other upload goes through master's reader where master turns it on, or a plain copy. 0080 stays a pure rebase, as LocalAI's PATCHES.md asks of a backport. |
| 1035, new | A group with the RAM tier is not pinned in place: pinning would read all its experts into RAM, which the tier is there to avoid. Other groups are pinned as master pins them. |
| LocalAI 0082 (prompt streaming) | The copy callback asks the streaming engine first (file-backed experts), then master's reader, then copies. Both flush at its end. |
| 1017 (our MoE record) | The cache's constructor pins and opens master's reader first, then fills from the record. |
| 1033 | Master has the kernel, so our port is dropped and upstream's kernel runs. Only our switch stays: `GGML_SYCL_DISABLE_TOP_K_MASK=1` reports the op unsupported, so the generic path can still be measured against the kernel on the card (docs/notes/qwen4.md). |
| 0014, 1008, 1012, 1028 | The hunks moved; the change is the same. |

The MoE cache is **option A** (the operator, 2026-12-08: "keep option A"): both designs stay, and the memory decides which runs. Master's runs where the experts fit in RAM: they are left in the file, pinned where RAM allows, and uploaded from there. LocalAI's runs for a model larger than RAM: its own RAM cache, kept to a memory budget and sized by itself, with its faster prompt reads. The rejected options were master's design alone (B: LocalAI's RAM tier and its prompt speed-ups lost, and a fork of LocalAI's fit code to carry) and staying on `a4e5552d` (C). `LLAMA_LOCALAI_MOE_STREAM=0` runs master's design alone, so B can be measured on the card without a build. No model on the node uses the MoE cache today: they all fit on the card.

The top-k mask waits for München's `test-backend-ops perf -o TOP_K_MASK` on the card: master's kernel against the generic path. The two kernels compute the same mask (each cell is −inf or a copy of the input), and they differ only in threads per row (ours 256, master's 512, capped at the card's maximum).

Not checked here: the SYCL build, the gRPC server build and its tests, and `test-backend-ops` TOP_K_MASK on the card. München owes these, then every gate as for a new engine. Two behaviours are new and are measured, not assumed:
- the MoE cache's upload order: the RAM tier, then the streaming engine, then master's reader;
- master's chat path, where a media marker is now a part of the prompt.

## The live engine's launch patches, carried onto master (`engine-520-launches`, 2026-12-09)

| | base | patches | tree after the last |
|---|---|---|---|
| engine with the launch patches (`../staged/engine-520-launches.series`) | the same | P1 + 40 | `e89f2589` (`6a50f490` before 0037) |

The engine live before the v5.2.0 update, `54b5ded537bc` (`engine-qwen4-launches.series`), carried five patches that the v5.2.0 port left out: the port was made from `engine-qwen4-fa.series`, which never had them (found 2026-12-09, #64). `engine-520-launches.series` is `engine-520-master.series` plus `0037`-`0041`, one commit each, rebased onto `7c02357` and renumbered inner 1041-1045 (1035 and 1040 were taken):

| commit | inner | staged | what it does | switch |
|---|---|---|---|---|
| `0037` | 1041 | 0047 | SYCL fuses Qwen4's hyper-connection small ops | `GGML_SYCL_ENABLE_FUSION=0` |
| `0038` | 1042 | 0048 | a hybrid MoE's small decode launches, fewer and shorter; concat as CUDA's | `GGML_SYCL_DISABLE_MMVF=1` |
| `0039` | 1043 | 0049 | SYCL graphs, one executable kept per launch topology | `GGML_SYCL_GRAPH_EXECS` |
| `0040` | 1044 | 0050 | q8_1 block sum of the rounded values, as the CPU's | `GGML_SYCL_Q8_1_INPUT_SUM=1` |
| `0041` | 1045 | 0052 | a graph recording's copies are kernels, so `update()` takes them | — |

Each adds the very lines the live patch added. 1042 is the one exception: master already has CUDA's concat tests (#33463, #33389), so only the cases it lacks are added. Two inner patches of the live engine are not carried, because upstream has them: `qwen4_moe` (llama.cpp `a4e5552d`) and SYCL's top-k mask kernel (#33697), whose switch stays as 1033. Who needs what: the 35B (`GGML_SYCL_ENABLE_GRAPH=1`) needs `0039` and `0041`; Qwen4 and the 35B need `0037` and `0038`. Nemotron sets no graph switch, and München's raw bench found no engine regression on it.

Engine name `23c894a110b0` (`NAME_ONLY=1`): `sycl_f16-23c894a110b0`.

Checked here: the 73 inner patches apply to `7c02357` with no fuzz; the changed SYCL files and `test-backend-ops` build with icpx 2025.3 (spir64, JIT), oneDNN off and on. On SYCL's OpenCL CPU device:

| test-backend-ops | result |
|---|---|
| QWEN4_HC_SUBLAYER, fusion on and off | 12/12, 12/12 |
| DSV4_HC_POST (the q4_0 chain) | 19/19 |
| CONCAT, ADD, ADD_RMS_NORM_MUL, ADD_CHAIN_RMS_NORM_MUL, MOE_REDUCE | 285/285, 196/196, 28/28, 7/7, 11/11 |
| MUL_MAT_ID `type_a=f32` | 134/134 |
| MUL_MAT `type_b=f32`, `n=1`, mat-vec on and `GGML_SYCL_DISABLE_MMVF=1` | 633/633, 633/633 |
| `GGML_SYCL_ENABLE_GRAPH=1`: CPY, CONT, DUP, GET_ROWS | 430/430, 91/91, 10/10, 230/230 (CPY 430/430 with graphs off) |
| FLASH_ATTN_EXT | SIGFPE in its host launcher on that device (rc 136), f16 and q4_0 K alike: not runnable there |

Not checked here: flash attention, graph update and the switch between kept executables, and the reorder layout's q4_0 quantizer. These run only on a card. München builds it, then every gate, as for a new engine. The swap needs the operator's own word.

## Speaker diarization on our engine (`engine-520-speech`, 2026-12-09)

The operator, 2026-12-09: "I want to load a parakeet model in localai with our llama.cpp engine but there is an error:
… unknown model architecture: 'parakeet'", then "I want to use our engine because of the many memory management and
performance improvements".

| | base | patches | tree after the last |
|---|---|---|---|
| engine with diarization (`../staged/engine-520-speech.series`) | the same | P1 + 43 | `b91bef7c` (`e89f2589` before 0042) |

`engine-520-speech.series` is `engine-520-launches.series` plus three commits:

| commit | inner | what it does |
|---|---|---|
| `0042` | 1046 | the architecture `parakeet`: parakeet.cpp's Nemotron-3-Diarization GGUF read as shipped, its graph, the host side (`common/diarize.{h,cpp}`), `llama-diarize`, `test-diarize` |
| `0043` | 1047 | `test-llama-archs` skips OmniVoice (1012): it stopped there, exit 255, and tested nothing after it |
| `0044` | — | the backend's `Diarize` RPC: a context per request, so the weights can park; every other RPC answers "Diarize only" |

Server `0016` lists `Diarize` and the `diarization` usecase for llama-cpp. A model file declares `backend: llama-cpp` and
`known_usecases: [diarization]`; the backend's default usecase stays chat, and no other model changes.

Engine name `12008e68e3f4` (`NAME_ONLY=1`): `sycl_f16-12008e68e3f4`.

Checked here (`docs/notes/parakeet-on-our-backend.md` has every row): the 75 inner patches apply to `7c02357` with no
fuzz and give the tested tree. Against parakeet.cpp on its fixture, on the CPU: the same segments (f16), one 10 ms edge
(q8_0), the same speed on 4 threads. `test-diarize` passes, and `test-llama-archs` passes all 162 tests. End to end over
gRPC: the `Diarize` answers, the refusals and the other RPCs' answers, on the CPU and with the weights on SYCL's OpenCL
CPU device (a 4 s cut). The server's `core/config` passes.

Not checked here: the park cycle (that device has no virtual memory), the whole fixture on SYCL (it did not finish in
30 minutes on that device), and anything on a card. München builds it and runs the gates as for a new engine. The swap
needs the operator's own word, and so does the card that runs speech.

## A speaker encoder beside the diarizer (`engine-520-speaker`, 2026-12-09)

The live diarization entry (`parakeet-cpp-nemotron-3-diarization-speakers`) names voice-detect's WeSpeaker ResNet34
GGUF as its `speaker_model`: parakeet-cpp names known voices with it, gives speaker profiles and answers `VoiceEmbed`
and `VoiceVerify`. This engine does the same. It is a later engine than the armed `12008e68e3f4`, which is not touched.

| | base | patches | tree after the last |
|---|---|---|---|
| engine with a speaker encoder (`../staged/engine-520-speaker.series`) | the same | P1 + 45 | `a75dc8c7` (`b91bef7c` before 0045) |
| its server (`server-speaker.series`) | the same | P1 + 16 | `feb41561` (`89fbd5e8` before 0017) |

| commit | inner | what it does |
|---|---|---|
| `0045` | 1048 | the architecture `voicedetect`: voice-detect.cpp's WeSpeaker ResNet34 GGUF read as shipped (any other voice-detect model refused by name), its graph (direct conv; `LLAMA_VOICEDETECT_IM2COL=1` for im2col), the host side (`common/speaker.{h,cpp}`: the Kaldi FBank, an embedding per clip), `test-speaker` |
| `0046` | — | the backend: a diarizer's `speaker_model` loaded beside it and parked with it; `Diarize` names known voices and gives profiles; `VoiceEmbed`, `VoiceVerify`; the request's audio through ffmpeg unless it is a 16 kHz mono 16-bit WAV |
| server `0017` | — | llama-cpp lists `VoiceEmbed`, `VoiceVerify` and the `speaker_recognition` usecase (not `VoiceAnalyze`); default still chat |

A model file: `backend: llama-cpp`, `known_usecases: [diarization, speaker_recognition]`,
`options: [speaker_model:<voice-detect GGUF>]`, with parakeet-cpp's `speaker_threshold`, `speaker_margin`,
`voice_verify_threshold` and `speaker_strict` read as it reads them.

Engine name `2447394608c5` (`NAME_ONLY=1`): `sycl_f16-2447394608c5`.

Checked here (`docs/notes/parakeet-on-our-backend.md` §7): the 76 inner patches apply to `7c02357` with no fuzz. Against
voice-detect.cpp on the CPU: the FBank identical byte for byte, the embedding at cosine 1.00000000. The naming against
parakeet.cpp's own code on 3,000 random recordings: no difference. End to end over gRPC against parakeet.cpp's C API
(f16 diarizer): embeddings, distances, profiles and names identical; MP3 input. `speaker_naming_test`,
`audio_input_test`, `diarize_reply_test`, `test-speaker`, `test-llama-archs` (162) and the server's `core/config` pass.

Not checked here: anything on a card (the direct conv against im2col, the pair's park, the MP3 path in the container).
München builds it and runs the gates as for a new engine. The swap needs the operator's own word.

München's card rows on `sycl_f16-2447394608c5` (B70, 2026-12-09, q8_0 diarizer): the encoder's family and identity;
names (Ada 0.9417, Bob 0.9796), profiles (cosine 1.000000), VoiceEmbed (cosine 1.000000) and VoiceVerify (0.22521344
against 0.2252134) equal to parakeet-cpp's; the pair parks (135,032,832 bytes) and comes back once; an MP3 through the
container's ffmpeg; the refusals. A 3 s clip: direct 100.0 ms, `LLAMA_VOICEDETECT_IM2COL=1` 15.6 ms.

### The second cut (`engine-520-speaker-im2col`)

| | base | patches | tree after the last |
|---|---|---|---|
| speaker engine, second cut (`../staged/engine-520-speaker-im2col.series`) | the same | P1 + 47 | `4926a734` (`a75dc8c7` before 0047) |

| commit | inner | what it does |
|---|---|---|
| `0047` | 1049 | im2col by default (B70 6.4 times faster); `LLAMA_VOICEDETECT_IM2COL=0` keeps the direct convolution, voice-detect.cpp's arithmetic. The compute buffer is about 2.5 times the direct one's; a verification distance moves by about 1e-4 |
| `0048` | — | VoiceEmbed reports `encoder_family` and `encoder_weights` (LocalAI's registry keeps them: registered voices are checked, and pass `speaker_strict`); a failed diarization is `UNKNOWN`, as parakeet-cpp's |

Engine name `35690b244979` (`NAME_ONLY=1`): `sycl_f16-35690b244979`. Server: `server-speaker.series`, unchanged.

Checked here: the 77 inner patches apply to `7c02357` with no fuzz. End to end against parakeet.cpp's C API (f16), with
im2col and with the direct convolution: names and profiles identical; VoiceVerify within 1e-4 (im2col) and 1e-7
(direct) of parakeet.cpp's distances; the fingerprint; `speaker_strict` with and without it; `UNKNOWN`.
`test-speaker` passes with either path. The swap needs the operator's own word.

## Speech to text on our engine (`engine-520-stt`, 2026-12-09)

The live STT entry's file, `parakeet-cpp/tdt-0.6b-v3-f16.gguf` (Parakeet TDT 0.6B v3), read as shipped and served by
the llama-cpp backend as parakeet-cpp serves it, with the diarizer and the speaker encoder beside it as the live
diarization entry has them. A later engine than `35690b244979`, which is not touched.

| | base | patches | tree after the last |
|---|---|---|---|
| speech-to-text engine (`../staged/engine-520-stt.series`) | the same | P1 + 49 | `6803eeeb` (`bb000614` before 0050) |

| commit | inner | what it does |
|---|---|---|
| `0049` | 1050 | Parakeet TDT as a libllama model (`parakeet.arch` `tdt` or `hybrid_tdt_ctc`; streaming, prompted and ternary files refused by name): the encoder as a graph on any backend (local attention past 8,192 frames, the subsampling tiled past 82 s, an F32 im2col), the decoder on the CPU (`common/transcribe`), `llama-transcribe`, `test-transcribe` |
| `0050` | — | the backend: `AudioTranscription` as parakeet-cpp answers it offline (text, NeMo segments, tokens, words on request, speakers with `diarize`); `diarization_model` and `speaker_model` beside a recognizer, `asr_model` beside a diarizer; `Diarize` `include_text`; the stream `UNIMPLEMENTED`; VAD, the word filter, bundles and sounds refused by name |

A model file: `backend: llama-cpp`, `known_usecases: [transcript, diarization]`,
`options: [diarization_model:<diarizer GGUF>]`. `speaker_model` stays optional: the operator took WeSpeaker out of the
live speech entries on 2026-12-09 ("for now"). The server is
`server-speaker.series`, unchanged: llama-cpp already lists `AudioTranscription` and the transcript usecase.

Engine name `8806d90cd2f7` (`NAME_ONLY=1`): `sycl_f16-8806d90cd2f7`.

Checked here (`docs/notes/parakeet-on-our-backend.md` §10): the 78 inner patches apply to `7c02357` with no fuzz.
Against parakeet.cpp on the CPU, 18 clips from 2 s to 700 s in 8 languages: the same text, token ids, token times and
word times. End to end over gRPC against parakeet.cpp's C API and parakeet-cpp's own reply code: every
`AudioTranscription` and `Diarize` answer equal, but the q8_0 diarizer's known 10 ms edge (§3). `transcribe_reply_test`,
`diarize_reply_test`, `speaker_naming_test`, `audio_input_test` and `test-transcribe` pass.

Not checked here: anything on a card. München builds it and runs the gates as for a new engine. The swap, and moving the
live STT entry, need the operator's own word.

## Voice activity detection on our engine (`engine-520-vad`, 2026-12-09)

The live VAD entry's model (`silero-vad`: onnx-community's Silero VAD ONNX, sha256 `a4a068cd…`) run by the llama-cpp
backend as LocalAI's silero-vad backend runs it. A later engine than `8806d90cd2f7`, which is not touched.

**Wrong reference (found 2026-12-09):** the node's live VAD entry is `audio-cpp-silero-vad` (audio.cpp's bundled Silero
VAD 6.2, cut as silero-vad's `get_speech_timestamps`), not the silero-vad backend this engine answers as. Kept as
written; `engine-520-speech-vad62` below answers as the live entry does.

| | base | patches | tree after the last |
|---|---|---|---|
| VAD engine (`../staged/engine-520-vad.series`) | the same | P1 + 51 | `67272d47` (`988a7249` before 0052) |
| its server (`server-vad.series`) | the same | P1 + 17 | `c5750f12` (`feb41561` before 0018) |

| commit | inner | what it does |
|---|---|---|
| `0051` | 1051 | `common/vad`: Silero VAD v5 at 16 kHz from a GGUF in parakeet.cpp's layout (architecture `silero_vad`, F32), the DFT, convolutions and LSTM input as one CPU graph over up to 1,024 windows; the cut of silero-vad-go's Detector; `test-vad` |
| `0052` | — | the backend: `VAD` as silero-vad answers it (threshold, `min_silence_duration_ms`, `speech_pad_ms` read as it reads them; a threshold outside (0, 1) fails the load; under 512 samples `UNKNOWN`), the model held alone on the CPU; every other RPC `UNIMPLEMENTED` |
| server `0018` | — | llama-cpp's capability lists `VAD` and the `vad` usecase; the default stays chat |

The model file: `tools/silero_vad_gguf.py <the ONNX> silero-vad-f32.gguf --gguf-py <llama.cpp>/gguf-py` (numpy and onnx,
in a throwaway venv), then `backend: llama-cpp`, `known_usecases: [vad]`, the same `options` as today.

Engine name `99eabaac03b9` (`NAME_ONLY=1`): `sycl_f16-99eabaac03b9`.

Checked here (`docs/notes/parakeet-on-our-backend.md` §11): the 79 inner patches apply to `7c02357` with no fuzz.
Against onnxruntime running the ONNX model in silero-vad-go's loop, 22 clips from 32 ms to 700 s: the same segments,
probabilities within 2.5e-6. End to end over gRPC: the same segments with the defaults and with every option set, and
each refusal. `vad_reply_test`, `test-vad`, and the server's `go test ./core/config/` pass.

Not checked here: anything on the node. Swapping engines and moving the live VAD entry need the operator's own word.

## One model for speech (`engine-520-speech-one`, 2026-12-09)

`engine-520-vad` plus `0053`: a speech model's `vad_model` answers `VAD` beside it. Then one model answers
`AudioTranscription`, `Diarize` and `VAD` from one process. The transcription is not cut by it; the load's log says so,
since parakeet-cpp's `vad_model` would cut it.

| | base | patches | tree after the last |
|---|---|---|---|
| one-model engine (`../staged/engine-520-speech-one.series`) | the same | P1 + 52 | `6ef227aa` (`67272d47` before 0053) |

The model file: `backend: llama-cpp`, `known_usecases: [transcript, diarization, vad]`,
`options: [diarization_model:<diarizer GGUF>, vad_model:<Silero VAD GGUF>]`; the server is `server-vad.series`.

Engine name `e7ef06488d15` (`NAME_ONLY=1`): `sycl_f16-e7ef06488d15`.

Checked here, end to end over gRPC: `VAD` gives silero-vad's segments with `vad_model`, and `AudioTranscription` and
`Diarize` give the same answers as without it; the speech-to-text end-to-end checks (40) still pass.

## Speech as the live entries answer it (`engine-520-speech-vad62`, 2026-12-09)

`engine-520-speech-one` plus `0054`: `VAD` answers as the live VAD entry (`audio-cpp-silero-vad`, LocalAI's audio-cpp
backend with its bundled `silero_vad`): silero-vad 6.2's weights and the cut of silero-vad's `get_speech_timestamps`.

| | base | patches | tree after the last |
|---|---|---|---|
| speech engine (`../staged/engine-520-speech-vad62.series`) | the same | P1 + 53 | `41946810` (`6ef227aa` before 0054) |

| commit | inner | what it does |
|---|---|---|
| `0054` | 1052 | `common/vad`: every window, the last completed with zeros; the cut of `get_speech_timestamps` (250 ms minimum speech, a split at `max_speech_duration_s`, the padding kept within the audio, open speech ending at the audio's end), in samples. The backend reads audio-cpp's options (`threshold`, `min_speech_duration_ms`, `max_speech_duration_s`, `min_silence_duration_ms`, `speech_pad_ms`, `neg_threshold`, `min_silence_at_max_speech_ms`, `use_max_poss_sil_at_max_speech`, with or without `session.`); a value that does not parse fails the load; short audio is answered |

The model file: `tools/silero_vad_gguf.py silero_vad.onnx silero-vad-6.2-f32.gguf --gguf-py <llama.cpp>/gguf-py
--version "silero-vad 6.2.0"`, the ONNX from silero-vad 6.2.0's wheel (`silero_vad/data/silero_vad.onnx`, sha256
`1a153a22…`), whose 16 kHz weights are byte-equal to audio.cpp's `silero_vad_16k.safetensors`. Then `backend:
llama-cpp`, `known_usecases: [vad]`, or `vad_model:` beside a speech model; the server is `server-vad.series`.

Engine name `2e4a80fb0fc3` (`NAME_ONLY=1`): `sycl_f16-2e4a80fb0fc3`.

Checked here (`docs/notes/parakeet-on-our-backend.md` §11.2): the 80 inner patches apply to `7c02357` with no fuzz.
Against audio.cpp's own Silero runtime (`f7698a7c`, CPU), 22 clips, 962 s, 287 segments: every segment identical in
samples, probabilities within 4.8e-6. End to end over gRPC: the defaults on every clip, audio of 0 to 8,037 samples,
options with a 3 s maximum (292 segments on 700 s), and `vad_model` beside the recognizer, whose transcription and
`Diarize` answers are unchanged.

Not checked here: anything on the node. Swapping engines and moving the live VAD entry need the operator's own word.

## The card gate restored: server 0019 (2026-12-11)

The card gate is staged/0053: a load waits until no other model computes. The operator chose it ("B") on 2026-12-06,
and it was live on v5.0.1-11-g1c20602cb from that day. The v5.2.0 port (77daa3e5) carried "P1 + 8" of that tree and
left the gate out. The live binary, v5.2.0-18-g52726ec6f, has none of the gate's strings, and no gate line appears in
its log (München, 2026-12-10). Since the v5.2.0 switch, a load that Louise does not make could therefore page a model
that is computing: the DEVICE_LOST case of 2026-11-30. The operator approved restoring the gate.

| | base | patches | tree after the last |
|---|---|---|---|
| server (`server-card-gate.series`) | the same | P1 + 19 | `fdbfa5d1` (`c5750f12` before 0019) |

| commit | what it does |
|---|---|
| server `0019` | staged/0053 on v5.2.0. Three hunks moved: the loader's and the model's struct fields, and `cardGatedModel()` after `SetParks`, because v5.2.0 rewrote the size registration that followed it. The gated client wraps all 28 of v5.2.0's inference methods. |

Checked here (Go 1.26, the protobuf files generated as `make protogen-go` does):
- `pkg/model`: 360 of 360 specs pass under `-race`, the gate's 18 among them;
- `go vet` is clean on `pkg/model`;
- `core/application` type-checks. Its vet findings are upstream's copylocks warnings, in files 0019 does not touch.

**On the node (München, 2026-12-11): live since 07:47Z**, image `88e0fc20de50`, `--version` `v5.2.0-19-gb356875e7`.
The rollback is `27a992072e6e` (server 0018).
- Tests: `pkg/model` 360 of 360 under `-race`, vet clean, `core/config` passes. The embedding check before and after
  the swap was OK.
- Card check 3 passed (the 12-06 recipe, on a temporary second LocalAI). While the resident decoded, the twin waited
  1 m 56 s at the gate ("A load waited for the device's other models to be idle"), then loaded and answered 200. The
  decode and the rerank answered 200. No GT reset.
- Runs 1 and 2 failed on the check's own setup: the test server's host floor stayed at 12,288 MiB, so the twin was
  refused cleanly with `no_room_on_device` after the gate.
- Build from a standalone clone. In a git worktree, `--version` reads `dev`, because the Dockerfile's
  `COPY ./.git` copies only the gitlink file.

## One model of a concurrency group on the card: server 0020 (2026-12-14), 0021 (2026-12-15)

The operator: "Not more than one chat model is loaded a a time, make it permanent". Louise's chat models and the
describer share the group `louise-large-chat` (`concurrency_groups` in their model files). After the files gained
it, two members were loaded together on the node (München, 2026-12-14), in two ways:

- the watchdog enforced the groups of its start. `SyncModelGroupsToWatchdog` gives them to it only when it starts,
  so a group a reload of the model files (`POST /models/reload`), an edit or an install brought was shown by
  `config-json` and ignored by every load;
- a member that stayed busy through the retry window (30 × 1 s by default) let the load go on beside it
  ("enforcement incomplete after max retries"), and the card gate (0019) then started it beside the member once
  that member was idle.

| | base | patches | tree after the last |
|---|---|---|---|
| server (`server-groups.series`) | the same | P1 + 20 | `d00e3bee` (`fdbfa5d1` before 0020, `4ed0ed73` before 0021) |

| commit | what it does |
|---|---|
| server `0020` | The watchdog keeps where the groups come from (the model configurations) and reads them again at every decision: the group eviction, `NeedsRoom` with model swap off, `GroupConflicts`. Under the card gate no other model computes, so the group is checked there again: an idle member is stopped before the new model starts; a member that cannot go (pinned, or a stop that failed) refuses the load with `no_room_on_device` (503, `Retry-After`, nothing started); with model swap off nothing is stopped and a loaded member refuses the load the same way. A parked member's return is checked the same way. With the gate on, a member left only because it is busy no longer holds the load for the retry window; a pinned member and a failed stop are retried for the window as before. LocalAI's docs page on VRAM management says so. |
| server `0021` | A model is tracked again by the watchdog once its load answers. The group eviction can pick a member that is still loading (spawned, tracked, not yet in the loader); its stop waits 30 s for the load's lock and fails, the loader does not hold it yet, and the watchdog drops it. Its load then finished untracked, and the next member of its group loaded beside it (seen live on 0019: the other member started 1 s after the describer's load answered). A model whose load fails is untracked as before. |

Checked here (Go 1.26, the protobuf files generated as `make protogen-go` does):
- `pkg/model`: 370 of 370 specs, six full runs under `-race`; the group and gate specs 25 times under `-race`;
- without the check under the gate, 3 of the 10 new specs fail: the load that waited for a busy member starts
  beside it, the pinned member does not refuse the load, and a parked member's return comes back beside the
  loaded one;
- upstream's "stops a resident model that first refused to stop on a later attempt" passes with the gate on (a
  first cut that dropped the retry window whenever the gate was on failed it 5 times in 6 under `-race`);
- `go vet` is clean on `pkg/model`; `core/application` builds (tags `nosqlite,purego_utp`). Its own tests need
  testcontainers and were not run here.

For 0021, the same way:
- `pkg/model`: 372 of 372 specs in each of eight full runs under `-race`. Three of the runs exit 1 on a race inside
  upstream's `process_exit_test.go` alone (its cleanup sets the logger while its own backend's stderr is still read);
  it does so 20 times in 20 on the tree before 0021 too, and no report names the new specs;
- the two new specs replay the live sequence (a member still loading, its stop timed out, then the next member):
  without the call that tracks a loaded model the first fails at "tracked again", and with that assertion removed it
  fails at "never the two together" (the next member starts while the first is loaded);
- `go vet` is clean on `pkg/model`; `core/application` builds.

Not checked here: anything on the node. Owed after the build: the "evicting model" line when a chat model is asked
while the describer is loaded, the "tracking it again" line when an eviction met a load, never two members of the
group in `/system`, and the worker's next start.

## An embeddings answer states its tokens: server 0022 (live 2026-12-20)

The operator: the speed is shown in tokens a second ("C work on it"), for a collection and for the whole node. The
unit is the standard one, `usage.prompt_tokens` of an embeddings answer, and the node's answers carried none: the
backend sets `prompt_tokens` on its `EmbeddingResult` and the HTTP layer of v5.2.0 dropped it.

LocalAI fixed that itself: `1c60b399` on master (its #13671, 2026-12-08), released in v5.3.0 (2026-12-18). 0022 is
that commit, carried with `git cherry-pick -x` and not changed: `git patch-id --stable` gives `d36ceba72438a967` for
upstream's commit and for the one in this tree. The mail keeps its author and its trailers, upstream's sign-offs
among them: they are the humans' who wrote and merged it, and none is added here.

| | base | patches | tree after the last |
|---|---|---|---|
| server (`server-usage.series`) | the same | P1 + 21 | `8ed4caee` (`d00e3bee` before 0022) |

| commit | what it does |
|---|---|
| server `0022` | `ModelEmbedding` also returns the prompt tokens the backend reported. `/v1/embeddings` sums them over the request's inputs and returns them as `usage.prompt_tokens`; where the backend counted none it gives no `usage`, as before. The rerank endpoint reads its usage through the generated getters, so a backend that returns none no longer panics. No tokenizer is added and no vector changes: a run, its receipts and every space are as they were. |

Checked here (Go 1.26, tags `nosqlite,purego_utp`, the protobuf files generated as `make protogen-go` does):
- the 21 patches of `server-groups.series` applied with `git am` onto `238b1cbd` give `d00e3bee`, and 0022 after
  them `8ed4caee`;
- `core/backend`, `core/http/endpoints/openai` (upstream's `embeddings_usage_test.go` among its specs),
  `core/http/endpoints/jina` (its `rerank_usage_test.go`) and `core/http/endpoints/ollama` pass.

On the node (München, 2026-12-20, on the operator's word): built from this tree — in its words, "vet ok, pkg/model
-race 370/372 + 2/372, core/config, core/backend, endpoints openai/ollama/jina ok" — and swapped at 13:36 UTC:
image `965ae764437b`, `v5.2.0-22-g912973e4e`; the server before it is kept as
`louise-localai:rollback-0021-e8cb186aa962`. One tagged text each, through VeGa: nemotron-3-embed-1b 10 tokens,
qwen3-embedding-4b 11, bge-m3 15, medcpt-query 14.

THE SWAP MADE NO NEW RUN, AND OWED NO GATE. Every space kept the run it had. That is by design: a run is its driver,
its engine and its weights (docs/09 §9.3, §9.12), a backend engine is the BACKEND's tree and VeGa's wrapper, and the
model runner is outside it (operator, 2026-10-08: no pinning — "the runner fetches it, upgrades it and moves its
tags as it likes"). What a server could do to a vector is caught without it: a changed load option or env is a new
run by itself (the wrapper writes them from what it launched), and every answer is bound by its receipt to its
input and its vector, checked before the write. What nothing checks is a per-request field other than the text, and
0022 changes none: its diff in `core/backend/embeddings.go` is the return path alone. This section said the gates
were owed after the swap; that was wrong.

What 0022 cannot give: the count of a backend that sets no `prompt_tokens`. llama.cpp's sets it; our Python
backends did not (pubmed's document encoder answered with no usage) until they state it themselves
(deploy/localai/backends, 2026-12-20) — and THAT is a new backend tree, so new runs and their gates.
Not checked: that a batch of n texts states the sum. It leaves the series at the next base: v5.3.0 has it.

## Q8_0 past the 8-bit kernels through oneDNN (`engine-520-q8-dnn`, 2026-12-12)

`engine-520-speech-vad62` plus `0055`. The operator: "2 first then 3" (`docs/notes/translator-choice.md`, "The engine
change: Q8_0 through oneDNN's s8 weights"). A Q8_0 product wider than the 8-bit kernels take (more than XMX's 80
columns) goes to oneDNN's matmul on the s8 weights, in oneDNN's deterministic mode, instead of dequantizing every weight
to f16 at every product. It is behind `GGML_SYCL_Q8_0_DNN=1` in a model's YAML `env`, off by default: no live model's
bytes change.

| | base | patches | tree after the last |
|---|---|---|---|
| Q8_0 engine (`../staged/engine-520-q8-dnn.series`) | the same | P1 + 54 | `d777c737` (`41946810` before 0055) |

| commit | inner | what it does |
|---|---|---|
| `0055` | 1053 | `ggml-sycl`: under `GGML_SYCL_Q8_0_DNN=1`, a Q8_0 product that reaches `ggml_sycl_op_mul_mat_sycl` (past MMVQ and XMX) is oneDNN's matmul: src f16 `{M,K}`, weights s8 `{K,N}` read in place from the reordered layout, f16 scales per 32 along K (`set_scales` on `DNNL_ARG_WEIGHTS`, groups `{32,1}`), `fpmath f16`, `set_deterministic(true)`, f32 out. A weight is reordered at its first product. The scales are transposed once into a copy beside the weight (N·K/16 bytes), freed when the buffer is freed, reset or parked. One primitive per shape `{M,N,K,ldc}`, at most 4,096. A shape oneDNN has only `ref` for, or refuses, goes through the f16 route with a warning. Only a `MUL_MAT` of the weight itself: `MUL_MAT_ID`'s per-expert rows share the expert tensor's extra. No SYCL graph is recorded over it, whatever oneDNN's version. `GGML_SYCL_ENABLE_DNN` is not read. test-backend-ops: Q8_0 at 81, 128 and 268 columns, reordered first and not, src1 over a batch of two, and 268 × a 512 × 2048 weight |

Engine name `276c6daa661e` (`NAME_ONLY=1`): `sycl_f16-276c6daa661e`.

Checked here: the 80 inner patches and 1053 apply to `7c02357` with no fuzz; `ggml-sycl` and test-backend-ops build
with oneAPI 2025.3 (the live engine's toolchain: icpx 2025.3, oneDNN 3.9, oneMKL 2025.3), `GGML_SYCL_F16=ON`, with no
error or new warning. On the CPU SYCL device (oneAPI 2025.3's OpenCL CPU runtime, the reorder forced on there by a
local hack that is not in the patch), with `GGML_SYCL_Q8_0_DNN=1` and `GGML_SYCL_ENABLE_DNN=0`: every Q8_0 `MUL_MAT`
case at batch 1, 81/81 passed, the new wide ones included; the three reorder-then-wide cases (`ADD`, n = 81, 128,
268), 3/3. oneMKL's f16 GEMM fails on that device, so the switch-off route cannot be compared there: the card does it.

On the card (München, 2026-12-13): built from 039acbb9, the name above; test-backend-ops `MUL_MAT` q8_0 119/119 with
the switch off and on, `MUL_MAT_ID` q8_0 134/134 both ways, the reorder-then-wide cases 3/3; the reranker's Q8_0
copy with the switch gives the same bytes over 3 fresh loads, 49.6 ms a document against f16's 46.7 and 1,061 MB
less VRAM (`docs/notes/translator-choice.md`). Swapping engines and any model's `env` need the operator's own word.

## The engine pages its own overflow, on the live line (`engine-520-overflow`, 2026-12-13)

`engine-520-speech-vad62` plus `0056` (#85). Staged `0054` (`../staged/engine-qwen4-overflow.series`, inner 0041; the
operator's "A", 2026-12-06; `docs/notes/qwen4.md`, "The engine's part: A that keeps paging") was card-checked on the
Qwen4 line and never reached v5.2.0. Carried here as inner 1054, rebased onto `7c02357`: the very lines it added and
removed, file by file. Under `GGML_SYCL_HOST_OVERFLOW=1` a buffer is a reserved range in pieces, on the card as far as
its usable memory goes less `GGML_SYCL_HOST_OVERFLOW_MARGIN_MB` (1024), in Level Zero host physical memory
(`ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST`) after that, so the driver never evicts another process's memory; between two
graphs, at most once a second, host pieces go back to the card when it has room. Off by default.

| | base | patches | tree after the last |
|---|---|---|---|
| overflow engine (`../staged/engine-520-overflow.series`) | the same | P1 + 54 | `02354e99` (`41946810` before 0056) |

Engine name `793262e06443` (`NAME_ONLY=1`): `sycl_f16-793262e06443`.

Checked here: 1054 applies to `7c02357` with the 80 inner patches with no fuzz, and after 1053 too, at offsets;
`ggml-sycl` and test-backend-ops build with oneAPI 2025.3 and Level Zero 1.27's headers (the builder's loader; 1.9's
lack `ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST`) with no new warning; the rules' own test passes, 31 cases. On the CPU SYCL device
(no Level Zero) with the switch on, the engine says "SYCL0 is not a GPU on a Level Zero driver of API 1.11 or later,
nothing overflows to the host" and computes: test-backend-ops `ADD` 2/2, as with it off. The card checks are
`engine-qwen4-overflow.series`'s.

On the card (München, 2026-12-13 09:45–10:11Z, `/root/measure/overflow520/card/`): no GT reset. A 35B twin loaded
beside a busy resident in 196.2 s; the resident unloaded, "11636.00 MiB back on the card from the host, 27 pieces in
1003.5 ms", the twin's long prompt 14.9 → 919.3 pp and 7.31 → 107.67 tg t/s, the same text; SYCL graphs made again
after the move, same topologies; park and unpark, plain and refused, the same bytes; switch unset, the reranker's
scores identical to 2e4a80's. Two 35Bs loaded at once: one died at its warm-up with SIGBUS (exit 135). **The harness's,
not 0054's** (its core: `__kmp_register_library_startup`, writing into `/dev/shm/__KMP_REGISTERED_LIB_1_0`): the test
bind-mounted the host's whole `/dev/shm` into both containers for the lock file, both servers were pid 1, and libomp
names its registration file by pid and uid, so the second server truncated the file the first was writing into. Not
LocalAI's case (its backends share one pid namespace). Processes in different containers share the lock through ONE
directory bind-mounted for it and named by `GGML_SYCL_HOST_OVERFLOW_LOCK`, never through the whole `/dev/shm`.
Repeated that way (10:22–10:27Z, `card-c7r/`, each container its own `/dev/shm`, the lock in
`/run/ggml-sycl-lock/b70.lock`): both 35Bs up, every buffer of the first on the card, the second "2008.35 MiB: 454.00
MiB on the card, 1556.00 MiB on the host" and then the host, the same text (27.25 and 5.20 tg t/s). Check 2 at margin
65536: bge-m3 all on the host ("0.00 MiB on the card, 578.00 MiB on the host", 418 and the pool's likewise), the same
bytes as off. **Every check passes.** No startup line: this llama-server shows ggml's INFO lines only at verbosity 4, and the on-the-card lines,
printed only with the switch on, were there. Swapping engines and any model's `env` need the operator's own word.

## A full 8-bit reranker: F16 weights as s8 × s8 through oneDNN (`engine-520-w8a8`, 2026-12-13)

`engine-520-q8-dnn` plus `0057` (#86). The operator: "Test a full 8bit reranker" (`docs/notes/translator-choice.md`,
"A full 8-bit reranker"). An F16 weight's product wider than one column goes to oneDNN's s8 × s8 matmul in its
deterministic mode instead of oneMKL's f16 GEMM. Behind `GGML_SYCL_W8A8` in a model's YAML `env`, off by default: no
live model's bytes change.

| | base | patches | tree after the last |
|---|---|---|---|
| W8A8 engine (`../staged/engine-520-w8a8.series`) | the same | P1 + 55 | `8b35175b` (`d777c737` before 0057) |

| commit | inner | what it does |
|---|---|---|
| `0057` | 1055 | `ggml-sycl`: under `GGML_SYCL_W8A8=1`, an F16 weight's product that reaches `ggml_sycl_op_mul_mat_sycl` (more than one column) is oneDNN's matmul with s8 on both sides: the weight's s8 copy `{K,N}` with one f16 scale a row (`d` = max\|w\|/127 rounded to f16, `q` = round(w/d)), made from its f16 bytes at its first product and kept beside them (half the weight's f16 size), freed when the buffer is freed, reset or parked; the activations in s8 with one f32 scale a token, made at every product (`set_scales` on `DNNL_ARG_SRC`, groups `{1,K}`; on `DNNL_ARG_WEIGHTS`, mask `1<<1`); s32 sums, f32 out, `set_deterministic(true)`. `=2`: the same, tensors named `ffn_down` left in f16. A weight: an F16 tensor outside a compute buffer (its extra made only under the switch), not a view, one matrix; a `MUL_MAT` of it with f32 src1 of one matrix and no f32-precision request. One primitive per shape, at most 4,096, its own map; a shape oneDNN has only `ref` for, or refuses, goes through the f16 route with a warning. No SYCL graph is recorded over it. test-backend-ops: F16 at 2, 81 and 268 columns of 64 × 256, 268 of 512 × 2048, 76 of 256 × 8192 |

Engine name `17443616ab5e` (`NAME_ONLY=1`): `sycl_f16-17443616ab5e`.

Checked here: 1055 applies after the 80 inner patches and 1053 with no fuzz; `ggml-sycl` and test-backend-ops build with
oneAPI 2025.3, `GGML_SYCL_F16=ON`, with no new warning. On the CPU SYCL device, oneDNN has only `ref_int8:any` for this
matmul, so the route declines every shape and the f16 GEMM answers (`MUL_MAT` F16 258/258 with the switch on). With a
local hack admitting `ref` (not in the patch), every F16 `MUL_MAT` case wider than one column, 85 shapes through the
route: 139/139 with `=1` and with `=2`. One one-column case on a strided view (`m=129,n=1,k=1057,bs=[4,3]`) fails
(`ERR = inf`) or crashes intermittently on that device with the switch OFF as well.

On the card (München, 2026-12-13 11:43–11:51Z, `/root/measure/q8/w8a8/`): built 557 s, installed beside the live
engine; test-backend-ops `MUL_MAT` F16 258/258 with the switch unset and `=1`, no fallback, no refusal. The reranker's
f16 file: 40.1 ms a document with `=1` and 43.0 with `=2` against 46.8 (F16) and 49.3 (Q8_0 + `GGML_SYCL_Q8_0_DNN=1`);
the same bytes over 3 fresh loads in every arm; against F16, Kendall tau median 0.944 (min 0.600) and the same top 1 on
18 of 22 lists with `=1`, 1.000 (min 0.800) and 21 of 22 with `=2`; VRAM +952 / +694 MiB. Faster, but it ranks
differently (`docs/notes/translator-choice.md`, "A full 8-bit reranker"). Not proposed for use. Swapping engines and
any model's `env` need the operator's own word.

## Fused attention compiled per bucket of query lengths (`engine-520-fa-bucket`, 2026-12-13)

The live engine (`engine-520-speech-vad62`) plus `0058` (#87). The operator chose f16 with fused attention
(`GGML_SYCL_FA_ONEDNN=1`) for the reranker, "Measure first"; measured, its lists ran 3.7× slower per document, one
oneDNN SDPA compile per document length (`docs/notes/translator-choice.md`, "The reranker's choice: f16 plus fused
attention"). Behind `GGML_SYCL_FA_ONEDNN_BUCKET` in a model's YAML `env`, off by default: no live model's bytes change.

| | base | patches | tree after the last |
|---|---|---|---|
| bucket engine (`../staged/engine-520-fa-bucket.series`) | the same | P1 + 53 + 0058 | `882eaf91` (`41946810` before 0058) |

| commit | inner | what it does |
|---|---|---|
| `0058` | 1056 | `ggml-sycl`: under `GGML_SYCL_FA_ONEDNN_BUCKET=N` (N > 1), the oneDNN SDPA runs on Q padded up to a multiple of N rows: the padding's Q rows zeros (a `memset` before the f16 copy, which writes the real rows at their place in qb rows), the mask copied with q rows as the SDPA read it before and the padding's rows zeros (only when padded), the partition compiled and keyed for qb, the output permuted from qb rows with the padding's not read. The op's reservation (`ggml_sycl_fattn_get_extra`) sizes Q and the output for qb and adds the padded mask. 0 or 1: the exact length, as before |

Engine name `ff7e15f1e2d0` (`NAME_ONLY=1`): `sycl_f16-ff7e15f1e2d0`.

Checked here: 1056 applies after the 80 inner patches with no fuzz; `ggml-sycl` and test-backend-ops build with oneAPI
2025.3, `GGML_SYCL_F16=ON`, with no new warning. On the CPU SYCL device oneDNN has no optimized matmul, so the fused
path is never taken there; with a local switch admitting it (not in the patch), `FLASH_ATTN_EXT` F16, head sizes 64 /
128 / 256, 32 / 64 / 75 / 1,024 query rows: 48/48 with a mask and 8/8 without, with the switch unset, 64 and 256. The
cases that fall to the TILE or VEC kernel end in SIGFPE on that device whatever the switch (`nsm` = compute units / 16
= 0 there), as before this patch. Swapping engines and any model's `env` need the operator's own word.

On the card it was built (München, 478 s) but never measured: the operator stopped the run (2026-12-13 13:53Z). The
unbucketed fused attention's quality run had already shown that the per-length compile wears off as lengths repeat,
and that warm it is no faster than f16 on the reranker's lists (fa1 / f16 median list ms 0.99 after 150 lists). The
bucket removes only the warm-up, so it is not proposed (`docs/notes/translator-choice.md`, "The reranker's choice").

## Nemotron-3.5-Rerank-1B on our engine (`engine-520-nemo35-rerank`, 2026-12-13)

The live engine (`engine-520-speech-vad62`) plus `0059` (#89, the operator: "arrange the import of the newer nemo
reranker"). `nvidia/Nemotron-3.5-Rerank-1B` (`Mistral3ForSequenceClassification`, released 2026-11-30) is the
bidirectional Ministral 3 text tower of Nemotron-3.5-Embed, which upstream already converts, with a one-logit `score`
head on the mean of the last hidden states (`docs/notes/reranker-survey-2026-12.md`, "The port"). No live model
changes: the live reranker (1b-v2) is a llama-embed model with no `parse_special` key, and the mistral3 head is
optional.

| | base | patches | tree after the last |
|---|---|---|---|
| 3.5 reranker engine (`../staged/engine-520-nemo35-rerank.series`) | the same | P1 + 53 + 0059 | `41946810` + 1057 |

| commit | inner | what it does |
|---|---|---|
| `0059` | 1057 | conversion: `Mistral3ForSequenceClassification` (and its text config's `Ministral3ForSequenceClassification`) on a subclass of the Nemotron embed class: pooling RANK, classifier pooling MEAN, the rerank template `query: {query}\n\npassage: {document}`, `tokenizer.chat_template.rerank.parse_special = false`, `language_model.score.weight` → `cls.output.weight`, the vision tower left out; the conversion refuses a checkpoint whose chat template or tokenizer normalizer no longer says what the port reads. gguf-py: `CLS_OUT` among MISTRAL3's tensors. mistral3: the optional `cls.output` head. server: a rerank template's prompt is tokenized with control tokens parsed unless the model's `parse_special` key is false |

Engine name `9af7dde4f77e` (`NAME_ONLY=1`): `sycl_f16-9af7dde4f77e`.

Why `parse_special = false`: the checkpoint's chat template puts U+200C after every `[` and `<` of the query and of the
document, so a text never matches a control token, and its tokenizer's normalizer removes the U+200C again before BPE.
Both texts are therefore tokenized as plain text, which is what llama.cpp does with special parsing off; all 1,000
control tokens start with `[` or `<`. Inserting the U+200C without undoing it (the first cut) gave 67 tokens where
the checkpoint gives 57 on a text with `[INST]`, `<s>` and `</s>`, and a score of −0.130 against −0.007.

Checked here: 1057 applies with `patch -p1` after the 80 inner patches (and beside 1056). On the CPU (llama-server
built from that tree), a 2-layer random model with the checkpoint's own config, tokenizer and template, converted
at f32, against the checkpoint's own Transformers code in float32 (transformers 5.27.1): six pairs (a 688-token
Italian document, `[INST]`/`<s>`/`</s>` text, emoji and tabs, an empty query), token ids identical, scores within
1.4e-7 with an f32 KV cache and flash attention off (within 9e-5 with the f16 cache). `tools/measure/
nemotron_rerank_parity.py --variant 3.5` against that server, one slot: tau 1.0, the same top 1, and the engine
reproducing itself exactly (with llama-server's default four slots it did not; the node's entries run `parallel:1`).
Not done here: the real weights (a 3.11 GB checkpoint), the card. Swapping engines and any new model entry need the operator's own
word.

## Figure embeddings on our engine (`engine-520-figures`, 2026-12-13)

The live engine (`engine-520-speech-vad62`) plus `0060` (#96, the operator: "Add the image embedding to each
collection holding images", then "Run unattended"; `docs/notes/figure-embeddings.md`). The backend's `Embedding`
took text only; a figure is embedded as an image after its space's document instruction. No live model changes: a
request without `Images` is answered as before.

| | base | patches | tree after the last |
|---|---|---|---|
| figure engine (`../staged/engine-520-figures.series`) | the same | P1 + 53 + 0060 | `41946810` (no inner patch) |

| commit | inner | what it does |
|---|---|---|
| `0060` | — | `grpc-server.cpp`, `Embedding`: a request's `Images` (base64) are embedded after its text, each where a media marker stands, as llama-server's `/embeddings` reads an OpenAI content array `[text, image, …]` (`tokenize_oai_content_array`: the text parts and a marker per image joined, then `process_mtmd_prompt`), so a vector is the one that route gives for the same files and input. Refused (`INVALID_ARGUMENT`): images with token ids or a text pair, images to a model loaded without a vision projector, an image that is not base64 or that the projector cannot read |

Engine name `35b2f17b5952` (`NAME_ONLY=1`): `sycl_f16-35b2f17b5952`.

Checked here: the 80 inner patches apply to `7c02357` as for the live engine; `grpc-server` and `llama-server` built
from that tree on the CPU (`GGML_NATIVE`, no new warning in `Embedding`). SmolVLM-256M-Instruct Q8_0 with its
projector, pooling mean, three PNGs after `"passage: "`: every vector byte-identical to llama-server's `/embeddings`
on the same build and files, and to a second request; the refusals answer as above, and the model's bytes are the
same after them. Not done here: Nemotron-3-Embed-1B with 3.5-Embed's projector (#93's files, on the node), the card.
Swapping engines and any new model entry need the operator's own word.

## The CPU variants from the patched tree (`engine-520-figures-cpu`, 2026-12-15)

`engine-520-figures-mtmd` (`bec12474de55`, live on the card) plus `0062` (#232: its CPU twin segfaulted loading
bge-m3 and was rolled back). LocalAI's `cpu-variants` stage built `libggml-cpu-*.so` from the unpatched `7c02357`,
while `libggml-base`, `libllama` and `grpc-server` come from the tree `prepare.sh` patches. Inner `1015`/`1023` add
`park`/`unpark` to `ggml_backend_buffer_i`, which `ggml_backend_buffer` embeds by value: an unpatched variant reads
`buft` 16 bytes off, takes `CPU_REPACK` for an F16 `token_embd` and faults in
`ggml_backend_cpu_repack_buffer_set_tensor` (the node's gdb: `"token_embd.weight"` at `$rbx+0x100`). `0061`'s
readahead in `ggml-cpu.c` was missing from every engine's variants for the same reason. The SYCL engine ships the same
variants (its `token_embd` lands in SYCL host memory, so it did not fault): both twins change.

| | base | patches | engine name |
|---|---|---|---|
| figure engine, CPU variants patched (`../staged/engine-520-figures-cpu.series`) | the same | mtmd + 0062 | `771df3f8b1a0` (cpu and sycl_f16) |

| commit | inner | what it does |
|---|---|---|
| `0062` | — | `backend/cpp/llama-cpp/apply-patches.sh <src> <patches dir>`: `prepare.sh`'s loop (name order, `patch -p1`), now one script that `prepare.sh` calls; the `cpu-variants` stage mounts it and `patches/` and passes them to `llama-cpp-cpu-variants.sh` (as `Dockerfile.bonsai` does); the toolchain installs `patch`; the variants script writes `PATCHES` (sha256 of the `*.patch` files in name order, `none` without any) and `llama-cpp-cpu-all` refuses `CPU_VARIANTS_DIR` whose `PATCHES` is not that of its own `patches/`, beside the `LLAMA_VERSION` test |

Checked here: the series applies to `238b1cbd` (57 commits, tree `a3d0d10f`). `apply-patches.sh` on a fresh `7c02357`
applies the 80 inner patches and gives the same `ggml/src/ggml-cpu` and `ggml-backend-impl.h` as `prepare.sh`; the
variants' digest and the compile step's agree (`ce1c79f4…` for the 80), and the compile step refuses another or a
missing one. With `llama-embedding` and the patched libraries, bge-m3 F16 (`--pooling cls -c 512`): the patched
`zen4` variant embeds (exit 0), the unpatched one exits 139 at the frame above. Not done here: the image builds,
the twins' gates (a new engine name: invariant 12), run with the node in `node pause --acquire-only` until every
one has passed (approved-encoders.md, swap step 0, operator 2026-12-16). Swapping engines needs the operator's
own word.

## The one series (2026-12-19)

The operator, 2026-12-19: "The goal of the backend is to have one version that we carry on ... integrate everything
so that we keep maintaining one version only". `../series` is THE engine for every card, built by `build.sh` when
`SERIES_FILE` is unset: the node's engine (0001–0063, `engine-520-figures-grid`, `3f11fb921e1b`), then the candidates
that had stayed on branches of their own: 0055–0059 (SYCL, the Nemotron 3.5 reranker) and 0064–0065 (HIP). Every one
of them that changes a default is behind its switch, off unless a model's `env:` sets it, so a model that sets none
runs the code it ran on `3f11fb921e1b`; 0059 adds a model; 0064 touches CUDA/HIP builds only.

| patch | inner | switch |
|---|---|---|
| `0055` | 1056 (was 1053) | `GGML_SYCL_Q8_0_DNN=1` |
| `0056` | 1057 (was 1054) | `GGML_SYCL_HOST_OVERFLOW=1` |
| `0057` | 1058 (was 1055) | `GGML_SYCL_W8A8=1` |
| `0058` | 1059 (was 1056), refreshed: it applied with fuzz 1 after 1056–1058 | `GGML_SYCL_FA_ONEDNN_BUCKET=N` |
| `0059` | 1060 (was 1057) | — (a new model) |
| `0063` | 1053 | — (IntelLLVM compile flags, integer edge alignment) |
| `0064` | 1054 | — (`ggml_cuda_unroll` inlined, llama.cpp issue 32178; CUDA/HIP) |
| `0065` | 1055, refreshed: it applied with fuzz 1 after LocalAI's 0041 | `LOUISE_HIP_FATTN_TILE=1` |
| `0066` | 1061 | — (an empty KV cache places a task from cell 0) |
| `0067` | 1062 | — (RDNA4 flash attention accumulates V*softmax in float, not half: every Nemotron calibration text within 0.999995 with FA on, engine `cef7f6bd2bbc`, RX 9060 XT, ROCm 10.4, 2026-12-19; HIP RDNA4 only) |

Inner numbers: 0055–0057 took 1053–1055 on their branches and 0063–0065 took them again on theirs. 0061–0063 are
inside the deployed engines (`bec12474de55`, `771df3f8b1a0`, `3f11fb921e1b`), whose names are digests of their bytes,
so they keep theirs, and the candidates move. Checked here: the 65 mails `git am` onto `238b1cbd`, and the 88 inner
patches (LocalAI's and ours) apply to `7c02357` with no fuzz and no shared number.

The candidates' own series are records now, and their names changed with the renumbering (the code did not):
q8-dnn `sycl_f16-d98d0d17069f` (built as `276c6daa661e`), overflow `sycl_f16-4cdba79de9fe` (`793262e06443`), w8a8
`sycl_f16-7c0cf18bfc22` (`17443616ab5e`), fa-bucket `sycl_f16-b00ee13ac49d` (`ff7e15f1e2d0`), nemo35-rerank
`sycl_f16-c8c02a914ce6` (`9af7dde4f77e`). The staged Nemotron 3.5 reranker entry runs on the one engine.
A new patch is appended to `../series`; a candidate is a copy of it plus the patch, never a series of its own.

## A load's hold of the card gate is bounded: server 0023 (a candidate, 2026-12-23)

The operator's "4" (docs/notes/backend-recovery.md, R1). The card gate (0019) bounds how long a load waits FOR the
gate, and nothing bounded how long it HOLDS it: LoadModel ran with no deadline. Nemotron's ninth load hung in its
LoadModel (2026-12-23 18:22Z) and held every other model's requests behind it until it was killed by hand at 19:47Z.

| | base | patches | tree after the last |
|---|---|---|---|
| server (`server-recovery.series`) | the same | P1 + 22 | `5cbd0999` (`8ed4caee` before 0023) |

| commit | what it does |
|---|---|
| server `0023` | Under the card gate, a backend's LoadModel runs in a context ended at `LOCALAI_CARD_LOAD_HOLD` (5m unset, `0` unbounded). Past it the load is logged at error with the time held, its backend process is stopped, and the load fails as any failed load does (the loader's cooldown applies); the deferred release gives the gate back. A load that answers in time, and everything with the gate off, are unchanged. No backend, proto or model file is touched: no run and no space changes. |

Not needed, because upstream already has them (the note's R2 and R3):
- one load per model: the loader's loading-coalesce map and its failure cooldown (`pkg/model/loader.go`
  `loadModel`) already make concurrent loads of one model a single one, and a failed load a cooldown;
- a live process dropped from tracking: 0021 tracks a spawned backend again once its LoadModel answers, and with
  0023 a LoadModel that never answers is ended and its process stopped, so none runs on untracked.

Checked here (Go 1.24, the protobuf files generated as `make protogen-go` does):
- the 22 patches of `server-usage.series` applied with `git am` onto `238b1cbd` give `8ed4caee`, and 0023 after
  them `5cbd0999`;
- `pkg/model/card_gate_hold_internal_test.go`, three specs on the real spawn path (a stand-in process, the backend
  served in the test): a LoadModel that never answers is ended at the bound, nothing is loaded and a request takes
  the gate at once (without 0023 the spec hangs until the test's 40 s timeout); with the hold left unbounded the load
  waits for its answer; the variable's parsing;
- `pkg/model` under `-race`: ok; `go vet ./pkg/model/`: clean.

Owed on the node, after the build and the swap (München, on the operator's word): the worker's next embed of each
collection, and `/system` listing every model once.

