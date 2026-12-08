# Our LocalAI patches on v5.2.0

The operator, 2026-12-08: "I want to update localai to the latest version v5.2.0, port the patches then I will update".

| | base | patches | tree after the last |
|---|---|---|---|
| engine (`../staged/engine-520.series`) | LocalAI v5.2.0 `238b1cbd` (2026-12-05), llama.cpp `a4e5552d` (2026-12-04) | P1 + 32 | `7532024f` |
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

## Inner llama.cpp patches: renumbered 1003–1034

LocalAI v5.2.0 ships 37 llama.cpp patches of its own, numbered 0001–0090. `prepare.sh` applies `patches/*.patch` in glob order.

Ours are therefore renumbered to the old number plus 1000. That way they apply after upstream's patches and never share a number with one.

All 66 patches apply to a clean `a4e5552d` with no fuzz. The patched tree builds on a CPU: libllama, the server and `llama-server`.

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

## llama.cpp master (`7c02357`, 2026-12-08) instead of `a4e5552d`

Tried on the same day. Master is 111 commits later.

- LocalAI's patches: 29 of 37 apply. `0080-moe-cache-disk-host` conflicts with master's rewrite of the same MoE cache (6–7 Dec: #33698, #33612, #33966). These are two designs for the same disk-to-device path. `0081`–`0084` and our 1017 build on it.
- Master holds fixes we would want: SYCL `get_rows` int overflow (#33657), in-place ops on a writable backend (#33716), our top-k mask upstream (#33697).

The pin stays LocalAI's tested one. A move to master waits for LocalAI's next bump, which will do its own merge of the MoE cache.
