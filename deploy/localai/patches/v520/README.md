# Our LocalAI patches on v5.2.0

The operator, 2026-12-08: "I want to update localai to the latest version v5.2.0, port the patches then I will update".

| | base | patches | tree after the last |
|---|---|---|---|
| engine (`../staged/engine-520.series`) | LocalAI v5.2.0 `238b1cbd` (2026-12-05), llama.cpp `a4e5552d` (2026-12-04) | P1 + 34 | `23f6327d` |
| server (`server.series`) | the same | P1 + 9 | `bcb67a05` |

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

All 67 patches (LocalAI's 37 and our 30, 1039 included) apply to a clean `a4e5552d` with no fuzz (1039 at a one-line offset since 0036). The patched tree builds on a CPU: libllama, the server and `llama-server` (checked before 1039, which touches SYCL only).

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

## 0036: SYCL's top-k mask is upstream's kernel (the operator, 2026-12-08: "Use master's kernel")

Llama.cpp master has a SYCL top-k mask kernel of its own (#33697, `fd214da`), which replaced our port of the CUDA kernel (inner 1033) there. The two compute the same mask (each cell is −inf or a copy of the input). Both match the CPU on all 38 `test-backend-ops -o TOP_K_MASK` cases: ours on SYCL's OpenCL CPU device, master's on the B70. A tie at the cut-off, where the two could keep a different cell, is not in the test inputs. München's `test-backend-ops perf -o TOP_K_MASK` on the B70, µs per run, ours on engine-520 and master's on the master engine:

| n_kv, n_blk, n_pick, n_top, rows | ours | master's |
|---|---|---|
| 18432, 4, 4608, 512, 1 | 9.77 | 8.16 |
| 18432, 0, 18432, 2048, 1 | 9.46 | 7.58 |
| 18432, 4, 4608, 512, 2048 | 690 | 574 |
| 18432, 0, 18432, 2048, 2048 | 564 | 482 |
| 131072, 4, 32768, 512, 1 | 15.6 | 14.5 |
| 131072, 0, 131072, 2048, 1 | 14.8 | 12.9 |
| 131072, 4, 32768, 512, 2048 | 4,859 | 3,437 |
| 131072, 0, 131072, 2048, 2048 | 7,506 | 2,728 |

The card was serving in both runs, 28.5 GB in use during ours and 17.9 GB during master's; that may account for part of the gaps on single rows, not for the 2.75× at 131,072 keys and 2,048 rows.

`v520/engine/0036` makes engine-520 carry master's kernel too. Its inner `1033-sycl-top-k-mask-33697` is `fd214da` backported to `a4e5552d`: `top-k-mask.cpp` and `top-k-mask.hpp` are upstream's bytes (equal to master `7c02357`'s), and `ggml-sycl.cpp` takes the same three hunks, the include placed after `cross_entropy_loss.hpp` (the pin has no `xmx-compat.hpp`, the line upstream's context names). Its inner `1033-sycl-top-k-mask-switch` keeps `GGML_SYCL_DISABLE_TOP_K_MASK`, the same change as master's file of that name at this pin's lines. Our port's file leaves. The patched llama.cpp tree differs from the previous engine's in the top-k mask only (`backend.hpp`, `common.hpp`, `ggml-sycl.cpp`, `top-k-mask.cpp`, `top-k-mask.hpp`). Upstream's support check reads the output type only, as CUDA's; graph building enforces the rest.

The master series leaves `0036` out and stays byte for byte as it was, so its engine keeps its name. Engine-520's name becomes `e547963cc382`. Not built here, not run on a card: München's rebuild, `test-backend-ops -o TOP_K_MASK` and the gates owe it.

## llama.cpp master (`7c02357`, 2026-12-08)

The operator, 2026-12-08: "Llama.cpp switch to master and fix latest localai".

| | base | patches | tree after the last |
|---|---|---|---|
| engine on master (`../staged/engine-520-master.series`) | the same | P1 + 34 | `16f5b419` |

`engine-520-master.series` is `engine-520.series` plus one LocalAI commit, `0034`, listed last (after `0035`), and without `0036` (master has #33697 itself). It moves `LLAMA_VERSION` from `a4e5552d` to master `7c02357ab206` (111 commits later) and carries the patches onto it. All 67 apply to `7c02357` with no fuzz (1039 at line offsets only). The patched tree equals a hand merge of the same changes. Every changed C/C++ file outside SYCL and Metal passes a CPU syntax check. `engine-520.series` (`a4e5552d`) stays the fallback until master passes its gates.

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

The top-k mask: master's kernel runs on both engines (the operator, 2026-12-08: "Use master's kernel"; `0036` below).

Not checked here: the SYCL build, the gRPC server build and its tests, and `test-backend-ops` TOP_K_MASK on the card. München owes these, then every gate as for a new engine. Two behaviours are new and are measured, not assumed:
- the MoE cache's upload order: the RAM tier, then the streaming engine, then master's reader;
- master's chat path, where a media marker is now a part of the prompt.
