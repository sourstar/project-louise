# Out of device memory is a refusal, however SYCL wraps it (2026-11-29)

**What happened.** On the B70, 11:05–11:14Z, the operator's Lightning-dflash and the re-warmed qwen3.6-35b were both
resident. vega-nemotron-3-embed-1b exited five times, at the same point each time. Its first commit was 124 MiB, the
other four 216 MiB. München, from its backend log, verbatim:

    E alloc: the device FAILED committing 216 MiB for the pool, it did not refuse: level_zero backend failed with error: 39 (UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY) (sycl, 1)
    level_zero backend failed with error: 39 (UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY)Exception caught at file:…/ggml-sycl.cpp, line:6912
    Error OP FLASH_ATTN_EXT
    [vega] the backend exited with 1; stopping

**Why.** The live engine's pool (0013/0018) and its parkable buffers (0023) answer a refusal of memory as one: the graph
fails, or the buffer stays parked, and the backend goes on. They told a refusal from a fault by the errc alone:
`errc::memory_allocation` is the extension's word for a refusal. But the runtime raised the device's refusal as
`errc::runtime` (sycl, 1), with the cause in the message only.

**The rule (architecture, 2026-11-29).** `errc::memory_allocation` is a refusal. So are the runtime's
`UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY` (Level Zero's 39) and `UR_RESULT_ERROR_OUT_OF_HOST_MEMORY` (38), under any errc:
- the graph fails, and the request is answered "try again later", a deferral in Louise;
- a buffer stays parked;
- the backend lives.

A device fault (device lost, out of RESOURCES, anything else) still ends the process. The host's memory counts too: a
device that pages needs host memory to make room. ONE definition, `memory-refusal.hpp`, read wherever a refusal is told:
- the pool's commit;
- a parkable buffer's commit, at a load and at an unpark;
- on the upstream chain, an op's refusal too (0036's `op-refusal.hpp`).

**Staged.**

| patch | series | engine |
|---|---|---|
| 0041 (inner 0031), on the live chain | `engine-memory.series` = `engine-pace` (live `95d9f59679df`) + 0041 | `2730aa92d06d` |
| 0042 (inner 0031), the same fix carried onto 8e23278c | `engine-vision.series` = `engine-bounded` + 0040 + 0042 | `54eb61d89066` |

The test switches `GGML_SYCL_POOL_REFUSE` and `GGML_SYCL_PARK_REFUSE` now raise the refusal as the device raised it:
`errc::runtime` and Level Zero's words. A card test with them therefore walks the path the node met.

**Checked here.**

| check | result |
|---|---|
| `tests/test-sycl-memory-refusal.cpp`, standard library | 7 cases |
| the same with SYCL's headers (icpx): the node's exception thrown, (sycl, 1), and caught as the pool's commit catches it | 3 cases more |
| `tests/test-sycl-op-refusal.cpp` on the upstream chain | 7 cases, the host's now a refusal |
| `ggml-sycl.cpp`, the live chain and the upstream one | compiles with icpx |

**Before it goes live (architecture's c), on the B70, with `engine-memory.series`:**
1. `GGML_SYCL_POOL_REFUSE=1` with its arming file: the next pool grow is refused. The log says "the device refused N MiB
   for the pool", the request answers 503 with Retry-After, and the backend's pid is unchanged.
2. A natural full card, two large models resident as at 11:05Z: a pool grow is refused, the pid unchanged, and the next
   request is served once room exists.
3. `GGML_SYCL_PARK_REFUSE=1`: an unpark is refused and the buffer stays parked; served at the next request.

Then every gate of the engine, as for any engine.

**On the B70 (München, 2026-11-29, `engine-memory.series` 2730aa92d06d).** Run on twins of `vega-nemotron-3-embed-1b`
on the raw engine backend, never the live entries. Logs and YAMLs: `/root/measure/engine-memory/checks/` on the node.

| check | result |
|---|---|
| 1. POOL_REFUSE | PASS |
| 2. a natural full card | covered by check 1, natural state not reproduced (paged instead) |
| 3. PARK_REFUSE | PASS |

- **Check 1.** A 7,200-token input. The log: 'E alloc: the device refused 28 MiB for the pool (2 MiB committed):
  GGML_SYCL_POOL_REFUSE, refused for the test as the device refuses: level_zero backend failed with error: 39
  (UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY)'. The answer: HTTP 503, Retry-After 2, type no_room_on_device. pid 1301803
  unchanged; the next request 200.
- **Check 3.** With GGML_SYCL_PARKABLE=1, PARK_VERIFY=1, park: true.
  - POST /backend/park answered "model parked", size_host 2,281,971,712; the monitor said parked 1.
  - The next request: 503, Retry-After 2, "qual-oom-park: the weights cannot come back to the device now",
    no_room_on_device. The log: 'E commit: the device refused memory for a parkable buffer (1024 of 2026 MiB committed):
    GGML_SYCL_PARK_REFUSE, refused for the test as the device refuses: level_zero …
    (UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY) (sycl, 1)', then 'W ggml_backend_sycl_buffer_unpark: no room on the device
    for the 2024.24 MiB of SYCL0, it stays parked'. The monitor: parked 1, no_room 1; pid 1313225 unchanged.
  - The request again: 200, 'weights unparked in 692.72 ms'; the monitor: parked 0, unparks 1.
- **Check 2.** Not reproduced. With louise-chat-qwen3.6-35b-a3b AND louise-chat-nemotron-lightning-q4 (the plain arm)
  resident beside the twin, three 7,200-token inputs each answered 200, pid unchanged: the card paged instead of
  refusing. This morning's state had the dflash arm with its drafter. Architecture's call: check 1 is enough. It raises
  the device's own exception, errc runtime with Level Zero's 39, on the line where `phys.emplace` would raise it, and
  Tensor's three icpx cases threw the node's exact exception through the pool's catch. Only who throws differs, not the
  path that handles it. Recreating 11:05Z would put two 30B-class models and a drafter on a live card again, and once
  #1036's group (`louise-large-chat`) is on the node's files, those two cannot be resident together.

**The gates are the swap pass itself**, as for engine-pace (`pass-pace.sh`): the vega-louise-llama-cpp package rebuilt
in place to name the new engine, the byte check and the five llama.cpp embedder gates with fingerprints (a move or a
failure rolls back), 20 unloads, then step 5 (MADLAD t5waves, the nemotron reranker's parity and rerank_bench, the chat
9B's fixed prompts, the OCR smoke). It runs on the operator's own word.
