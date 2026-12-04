# Qwen4-35B-A3B on our engine (2026-12-04)

**The model.** `Qwen/Qwen4-35B-A3B`, released 2026-12-03, Apache-2.0. A 40-layer hybrid MoE:
- 35B parameters, 3B active;
- 256 experts, 8 routed plus 1 shared;
- 30 Gated DeltaNet layers and 10 Qwen Sparse Attention (QSA) layers;
- 4-branch hyper-connections;
- a 20B per-layer n-gram table (the "engram");
- one MTP layer and a vision tower.

llama.cpp runs it as the `qwen4exp` architecture, which both our engine bases already have. GGUFs converted for
Qwen4 need two later upstream commits:
- `7dca4a8d`, the PLE conv graph (#33380);
- `74e7f446`, "model: qwen4" (#33626, merged 2026-12-03): the tokenizer, chat template and parser, converter, and
  graph changes.

LocalAI's gallery has no entry yet (2026-12-04). Its master already pins a llama.cpp (`a4e5552d`) that has both.

**Staged** (the operator: "Add them to the upstream-chain candidate").

| | |
|---|---|
| patch | 0044 (inner 0032): the two commits unchanged, as their own mails with their authors |
| series | `engine-qwen4.series` = `engine-vision.series` (54eb61d89066) + 0044 + 0045 (the SYCL kernel, below) + 0046 (the card check, below) |
| name | `405662ffa9d3`; `790799dea196` before 0046 |

**Checked here.**

| check | result |
|---|---|
| both commits on top of every inner patch of the upstream chain | apply cleanly |
| applied with `patch -p1`, as LocalAI's `prepare.sh` does | the same 10 files, +462/−37, as the two commits |
| a CPU build of that llama.cpp | compiles: `llama-server`, `llama-quantize`, `test-chat`, 4 min 05 s on 8 threads |
| `test-chat`, with the Qwen4 template's new cases | "All tests passed!" |

**The fused top-k mask on SYCL (the operator: "evaluate writing the missing kernel").**

What the op does. `GGML_OP_TOP_K_MASK` builds a QSA layer's attention mask: each row filled with −inf, then
the cells of the live picked pools and of the tail copied from the mask. CPU, CUDA (141 lines), OpenCL, Vulkan and
Metal implement it. SYCL does not, in 8e23278c or in today's master.

What happens without it. At context creation llama.cpp probes the fused op (`llama-context.cpp`,
`llm_fused_op_top_k_mask_probe`). Where a backend lacks it, `build_qsa_sel` builds the same mask from generic ops:
fill, repeat, get_rows, clamp, scale, F32↔I32 casts, concat, cumsum, sub, mul, add, and set_rows with I32
indices. SYCL has every one of them (`supports_op`, 8e23278c), so nothing runs on the CPU.

What it costs (estimated, not measured):
- about 15 more kernels for each of the 10 QSA layers;
- for decoding, about 150 more launches per token. At 10–20 µs a launch on SYCL that is 1.5–3 ms, or about
  10–25 % of a token at 70–100 tok/s;
- a larger compute buffer, (n_kv + n_sel) × n_ubatch × 2 bytes, about twice over. That is about 70 MB at 32k of
  context and 0.3 GB at 128k, for 512-token ubatches. Upstream marks it "TODO: … reduce the large compute buffer".

vLLM (`34ea0d5`, 2026-12-04) runs Qwen4 on CUDA and ROCm only. It raises "Qwen4Exp currently supports CUDA and
ROCm only" on XPU and TPU. Its QSA does not mask a dense attention: it gathers the selected blocks and attends to
them alone, in fused CuTe-DSL, FlashInfer and Triton kernels. Its attention cost therefore follows the budget
(2048 tokens), where llama.cpp's follows the whole context. Nothing in vLLM ports to our engine. It does show the
larger lever for long contexts: a sparse gather attention, a much bigger job than this kernel.

**The kernel, written (the operator: "Write it"; staged 0045, inner 0033).**
- `ggml-sycl/top-k-mask.cpp` ports CUDA's `top_k_mask_kernel`. One work-group per row fills it with −inf, using
  16-byte stores where every row is aligned. A work-group barrier follows, then one work-item per pick or extra
  cell copies its cells. F16 and F32 masks.
- The `supports_op` case states the types the kernel takes.
- `GGML_SYCL_DISABLE_TOP_K_MASK=1` reports the op unsupported, so llama.cpp's probe falls back to the generic ops.
  One engine therefore measures both on the card.

| check | result |
|---|---|
| test-backend-ops `-o TOP_K_MASK`, SYCL backend (spir64) on the OpenCL CPU device, against the CPU | **38/38 OK**: 19 cases each for F16 and F32 masks, broadcast included |
| the same with `GGML_SYCL_DISABLE_TOP_K_MASK=1` | every case "not supported" |
| 0032 then 0033 with `patch -p1` on the upstream chain | apply; the same bytes as the tested tree |

The test machine has no GPU platform, so ggml-sycl's device manager was taught locally to take the CPU device.
That workaround is in no patch, as for 0040.

**On the B70, before it goes live**, with the candidate's other checks:
1. The log says `fused top-k mask: supported`.
2. Qwen4's decode and prefill are timed with and without `GGML_SYCL_DISABLE_TOP_K_MASK=1`, at 8k and 32k of
   context.
3. The same prompt gives the same tokens both ways, under greedy decoding.

## The two arms (the operator, 2026-12-04: "1 as default and prepare 2 for speed comparison")

| arm | model file | weights | on the card (estimated) |
|---|---|---|---|
| 1, the default | `louise-chat-qwen4-35b-a3b` | bartowski's Q4_K_M (37.3 GB with its n-gram table), pinned to Hub commit `33a60f7aedffa60a622991c2356900ca24506920` with its sha256 (`deploy/vega/stage/gallery/louise-chat-qwen4-35b-a3b.json`) | ~23 GB |
| 2, the comparison | `louise-chat-qwen4-35b-a3b-hc16` | arm 1's file byte for byte, but its 160 hyper-connection tensors at F16 instead of Q8_0 | ~23.6 GB |
| 3, drafting | `louise-chat-qwen4-35b-a3b-mtp` | arm 1's file and settings, plus `spec_type:draft-mtp`: Qwen4's own MTP block drafts tokens and the model verifies them in one batch | ~23 GB + one QSA layer's KV |

- **Why arm 3** (the operator, 2026-12-04, on "our model files don't use it": "why?"):
  - No reason but scope. Arms 1 and 2 copied the 35B's model file, which drafts nothing, so that their quick test
    measures the hyper-connections' precision alone.
  - MTP needs nothing new. llama.cpp's qwen4exp has the MTP graph, bartowski's file carries the block (blk.40), and
    the server builds the MTP context on the main model's weights (`draft_model` stays empty): no draft file, no
    download.
  - The project's earlier MTP arm (Lightning's, 2026-11-28, a separate 2.2 GB head) was installed for the operator to
    try, never measured.
  - Its MTP block is Q4_0, as bartowski made it; a low acceptance would point there first.
  - Measured in the same quick test as a third arm. Drafting changes the GPU's work per token, so its busy share is
    reported, not required to match.
- **Thinking off is `reasoning_effort: "off"`, not the 35B's `"none"`.** The node's first quick-test run failed with
  HTTP 500: "Unexpected reasoning effort none. Supported efforts are xhigh, high, low and off".
  - With `enable_thinking: false`, Qwen4's template takes "off" or no effort at all. Either gives an empty think block,
    `<think></think>`.
  - Tested on the template the pinned file carries (`tests/fixtures/qwen4/chat_template.jinja`).
- Both arms are the 35B's file but for their name and weights: 16k context, the SYCL set, thinking off, Qwen4's
  non-thinking sampling.
- Both load only on `engine-qwen4` (`790799dea196`, now `405662ffa9d3`) or later.
- The hyper-connections at 16-bit are the measured quality win: −25–29 % KL divergence for ggml-org, with the gates
  and the PLE conv.

**How arm 2 is made: `tools/qwen4_hc16.py`, on the node.**
- Inputs, pinned in `deploy/vega/stage/quant/qwen4-hc16.json`: arm 1's file, and bartowski's own BF16 conversion at
  the same commit, four shards, 113 GB.
- With `--bf16-url` only each shard's header and the hc tensors' bytes are fetched, with HTTP ranges into sparse
  files: **about 1.1 GB**.
- The ranges go in pieces of 8 MiB, eight in flight (`--workers`). A dropped connection is asked again from the
  first missing byte, and a ledger beside each sparse file (`<shard>.pieces`) lets a rerun ask only for the rest.
  - Why: the first run on the node (2026-12-04) failed after 584 s. Hugging Face's CDN dropped its single 64 MB
    header range after 9.4 MB, and nothing was kept.
  - Measured the same day: one connection ~3 MiB/s, eight ~16 MiB/s together.
  - Checked from the cloud against the real shard 4: its header and one hc tensor in 2.2 s.
- What is swapped: the hc tensors the base holds at Q8_0, which are the four hc matrices of each of the 40 layers,
  160 tensors, 645 MiB in BF16. Read from the pinned file's own header
  (`tests/fixtures/qwen4/bartowski-Qwen4-35B-A3B-Q4_K_M.tensors.tsv`, 912 tensors). Left as bartowski made them:
  - the 82 hc norms, at F32: F16 would lose precision;
  - the MTP block's hc tensors (blk.40 and `nextn.hc_head_*`, Q4_0): only llama.cpp's MTP graph reads them, and our
    model files don't ask for it.
  - The first count was taken from bartowski's recipe, which sets blk.40 by a prefix and leaves 1-D norms at F32 by
    default. The node's run refused: 246, not 160. Nothing was written.
- BF16 → F16 is exact for every value in F16's normal range. A value under it is counted as inexact; one over it
  stops the tool.
- Every other tensor keeps its bytes, and every metadata key is copied by gguf-py's own `copy_with_new_metadata`.
- The manifest `…-hc16.gguf.json` gives the base's and the output's sha256, and each swapped tensor's.
- A range cannot be checked against the shard's whole-file sha256; the manifest is what makes the result
  reproducible.

```
python3 tools/qwen4_hc16.py --gguf-py <llama.cpp at 74e7f446 or later>/gguf-py \
  <models>/llama-cpp/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M.gguf \
  <models>/llama-cpp/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M-hc16.gguf \
  --bf16-url <the four "bf16" uris of qwen4-hc16.json> --cache /data/louise-cache/qwen4-bf16-ranges
```

**The speed comparison, on the B70, engine-qwen4.** Each arm is loaded alone, the node paused.
1. Decode and prefill, in tok/s, for the same fixed prompts at 8k and 32k of context, three runs each.
2. Memory on the card for each arm.
3. The same prompts' greedy answers side by side. This is not a quality verdict: the hc16 arm is the more precise by
   construction.

The comparison shows what the 16-bit hyper-connections cost in speed. The default stays arm 1 until the operator
decides.

## The quick test (the operator, 2026-12-04: "1. Paused node 2. Warm load 3. Same workload for each one, keep them busy for 5 min, monitor that the GPU load in both cases is comparable. 4. Report time to first to token and overall tok/s")

Tool: `tools/measure/chat_speed_ab.py`. `chat_eval` times whole Ask answers and has no time to first token, so this
replays Ask's own prompts directly.
- **Record, once:** `python -m tools.measure.chat_speed_ab record --out DIR`.
  - It runs Ask's loop at production settings on the first two questions in each of the operator's five languages,
    and writes every model round's messages to `DIR/prompts.jsonl`.
  - That gives real production shapes: system prompt, sources, question, tool rounds.
- **Run, node paused:** `python -m tools.measure.chat_speed_ab run --out DIR --models <arm 1>,<arm 2>,<arm 3> --seconds 300 --max-tokens 256`.
  - It refuses a node that isn't paused.
  - Each arm runs alone. The other arms are unloaded before it and it is unloaded after; what else held the card
    is said ("loaded beside"). The first run had arm 2's load refused (`no_room_on_device`) because arm 1 was still
    loaded under its pin.
  - For each arm, pinned, it does one load request and one warm replay, both left out of the timing.
  - Then 5 minutes of the recorded prompts round robin, one at a time, streamed and greedy, with the same
    `max_tokens` and `ignore_eos`, so both arms decode the same tokens for the same prompts.
  - `cache_prompt` is false, as the describer's: no prefix the prompts share is reused from the slot, so each
    time to first token is its whole prompt's prefill.
  - Tools are not sent on replay.
  - It records per request: time to first token, tokens, and decode time.
  - It also takes the probe's GPU busy share over each window.
- **Report:** `DIR/report.md` gives per arm:
  - time to first token, median and p90;
  - overall tok/s (all output tokens over the window);
  - decode and prefill tok/s;
  - load time;
  - GPU busy share, with "comparable" when the two arms are within 5 points on the busiest card.

**Results (München, 2026-12-04):** engine-qwen4, node paused, 300 s per arm, 256 tokens with ignore_eos, 10
recorded prompts of ~4,300 tokens, card 0000:03:00.0. Each arm ran alone, the other twins shut down. Reports:
`/root/measure/qwen4-ab*/report.md` on the node.

| arm | requests | load s | TTFT median s | TTFT p90 s | overall tok/s | decode tok/s | prefill tok/s | GPU busy |
|---|---|---|---|---|---|---|---|---|
| 1, Q4_K_M | 36 | — | 5.308 | 6.774 | 29.98 | 75.81 | 806.9 | 95.2 % |
| 2, hc16 | 34 | 13.25 | 4.992 | 6.630 | 28.69 | 63.06 | 825.4 | 97 % |
| 3, MTP | 15 | 18.86 | 10.812 | 14.715 | 12.25 | 34.37 | 400.9 | 90 % |
| the 35B (Qwen3.6-35B-A3B), twin on engine-qwen4 | 41 | 11.43 | 4.939 | 6.074 | 34.81 | 102.52 | 893.6 | 100 % |
| the 35B, live, on the live engine (control) | 41 | 58.07 | 4.956 | 6.104 | 33.99 | 95.87 | 889.3 | 100 % |

- **Our 35B against Qwen4 arm 1, on the same engine** (the operator, the same day: "Compare our 35B in the same
  context"):
  - Qwen4 is slower on every figure: time to first token +8 % (5.31 s against 4.94), overall −14 % (29.98 tok/s against
    34.81), decode −26 % (75.8 against 102.5), prefill −10 % (807 against 894).
  - Qwen4 kept the GPU 95 % busy against the 35B's 100 %. Part of each token's time is off the card: its n-gram table
    is read from the host on demand, an untested guess.
  - Quality is not compared here.
- **engine-qwen4 itself gives the 35B +7 % decode and +2 % overall** over the live engine (95.9 → 102.5 tok/s). It
  carries a newer upstream llama.cpp (0037) and the staged chain after the live one. The 35B rows had loaded beside
  them silero-vad, qwen3.5-9b, parakeet, bge-m3, both medcpt, nemotron-3-embed-1b and qwen3-embedding-4b, all idle.
- **Arm 2 against arm 1:**
  - decode −17 %;
  - time to first token and prefill about equal (−6 % and +2 %, within run to run);
  - overall −4 %, because at Ask's prompt sizes prefill takes ~60 % of each request;
  - busy shares within 2 points: comparable.
- **Why the 17 %:**
  - The hc matrices are dense in every layer, so every token reads all of them: ~645 MiB at F16 against ~343 MiB at
    Q8_0.
  - Decode is bound by memory bandwidth, and ~300 MB more per token is about the share lost.
- **Arm 2's quality is not measured here.** ggml-org's −25–29 % KL divergence was for the hc tensors together with
  the gates and the PLE conv, so the hc tensors' own share is unknown.
- **Arm 3 halves every figure, prefill included.**
  - With MTP, llama.cpp computes the MTP block's hidden state at every prompt position, and the drafts cost more
    than they save.
  - LocalAI's log has no "draft acceptance rate" line. The server logs it at INFO; the streamed answer's final
    `timings` (`draft_n`, `draft_n_accepted`) would carry it.
  - Arm 3 stays off. Its Q4_0 MTP block is the first suspect if it is measured again.
- The default stays arm 1 until the operator decides. Neither arm is live: Ask uses the 35B, and engine-qwen4 is not
  the live engine.

**On the node:** the arms run on a build of `engine-qwen4` beside the live engine, through twins that name that
backend. The live engine and the live models are untouched; this is a test, not a swap, so there are no gates.

## The card check that stopped the swap (2026-12-04, 0046)

The operator ordered the swap of every model to engine-qwen4 ahead of the Qwen4 against 35B comparison. München ran
engine-vision's card checks on the B70 first (vision-encoder-sycl.md). Check 1a,
`test-backend-ops test -o FLASH_ATTN_EXT -b SYCL0` with the deployed env, ended the process: exit 139 after 4,224 OK
cases, `GGML_ABORT` at `fattn-tile.hpp:1228`. Nothing was swapped, and the node kept running.

**The shape:** DKQ 576 / DV 512 (DeepSeek's MLA) with a mask and a GQA ratio of 2 or 3. test-backend-ops covers it
since llama.cpp #33045.
- SYCL's selection takes 576 at any GQA ratio from 2.
- Its tile kernel has only the ratio 4, 8 and 16 variants, so a ratio of 2 or 3 falls through
  `launch_fattn_tile_switch_ncols2` to the abort.
- #33045 fixed CUDA's selection; SYCL's is unchanged in 8e23278c and in today's master.
- 0040 has no part in it: it moves only unmasked GQA-1 shapes.

We run no MLA model. A shape that ends the process is still a defect, and a gate stops on it.

**The fix, 0046 (inner 0034):** as CUDA's, in the selection: 576 with a GQA ratio not divisible by 4 is reported
unsupported, so the graph sends it elsewhere and the process lives. MKL still takes 576 at a ratio of 20 (GLM's MLA),
and no other shape changes kernel. The engine's name is now `405662ffa9d3`.

**Checked here** (the OpenCL CPU device, deployed env, the local CPU-device workaround in no patch):
| check | result |
|---|---|
| `-p hsk=576`, the 576/512 cases at GQA ratios 2 and 3 (#33045's) | all 32 "not supported", where `790799dea196` took them and aborted |
| the next case, 576 at a ratio of 4, on the tile kernel | SIGFPE in the host's launch setup, `launch_fattn_tile_switch_ncols2<576, 512>` |
| the same check on another tile shape, 128/128 at a ratio of 4 | the same SIGFPE |

The SIGFPE is the CPU device's, not the patch's. Any tile launch fails there, so the tile kernel cannot be checked
here at all; on the B70, 1a passed 4,224 cases, tile ones among them, before the abort. On the B70 the 576 cases at
ratios 4 and 20 have never run: the abort came first. 1a on `405662ffa9d3` is their first run, then the rest of the
card checks, then the swap.
