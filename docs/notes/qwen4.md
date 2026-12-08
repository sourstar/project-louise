# Qwen4-35B-A3B on our engine (2026-12-04)

**The model.** `Qwen/Qwen4-35B-A3B`, released 2026-12-03, Apache-2.0. A 40-layer hybrid MoE:
- 35B parameters, 3B active;
- 256 experts, 8 routed plus 1 shared;
- 30 Gated DeltaNet layers and 10 Qwen Sparse Attention (QSA) layers;
- 4-branch hyper-connections;
- a 20B per-layer n-gram table (the "engram");
- one MTP layer and a vision tower: an unmodified Qwen3-VL ViT (0044's converter), 27 layers, head dim 72. Its
  projector is bartowski's `mmproj-Qwen4-35B-A3B-f16.gguf` at the same commit; the describer
  `louise-describe-qwen4-35b-a3b` loads it (the operator, 2026-12-06, "Option C"; step-read-stage.md).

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
| series | `engine-qwen4.series` = `engine-vision.series` (54eb61d89066) + 0044 + 0045 (the SYCL kernel, below) |
| name | `790799dea196` |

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
- **And `reasoning.disable: true`, or LocalAI turns thinking back ON** (2026-12-06, München's describe-ten-1206: all ten
  describer requests HTTP 500, "Conflicting thinking settings: enable_thinking=true with reasoning_effort=off").
  - LocalAI v4.11.0 maps only `"none"` to its own `reasoning.disable`. `"off"` it forwards to the template and leaves
    `reasoning.disable` unset.
  - Its load probe then fills the unset slot from the template (`applyDetectedThinkingConfig`: Qwen4 supports
    thinking, so disable = false), and its metadata `enable_thinking: true` goes OVER the file's `chat_template_kwargs`
    (`ResolveChatTemplateKwargs`). The 35B never met this: its `"none"` is LocalAI's word too.
  - The fix is `"reasoning": {"disable": true}` in all four Qwen4 files and both installs. `reasoning.disable` also
    stops LocalAI prefilling a `<think>` tag on the answer (pkg/reasoning).
  - The 12-04 test rendered the file's kwargs alone and could not see it. `tests/test_staged_qwen4_chat.py` now
    resolves them as LocalAI v4.11.0 does, and shows the shipped files raise the node's very error.
- Both arms are the 35B's file but for their name and weights: 16k context, the SYCL set, thinking off, Qwen4's
  non-thinking sampling.
- Both load only on `engine-qwen4` (`790799dea196`) or later.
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

## Card check 1a stopped the swap (München, 2026-12-04, 22:12Z)

`test-backend-ops test -o FLASH_ATTN_EXT -b SYCL0`, built from the engine-qwen4 tree: 4,224 OK, 0 FAIL, then exit
139 at `fattn-tile.hpp:1228` (GGML_ABORT), no summary. Nothing was swapped.

**The shape.** MLA, D 576 for K and 512 for V, at a GQA ratio of 2 or 3: llama.cpp 8e23278c's eval added those ratios
("MLA with a GQA ratio below 4"). The first such case is `hsk=576, hsv=512, nh=1, nr23=[2,1], kv=512, nb=1, mask=1,
sinks=1, max_bias=0, F16`. The dispatch (`fattn.cpp`) sends 576/512 to TILE whenever the GQA optimization applies, i.e.
at any ratio of 2 or more. TILE has that shape only at ncols2 = 4, 8 and 16, so at 2 or 3 its ncols2 switch ends in
GGML_ABORT. VEC takes no D above 512.

**Older than the test.** 78e0529 (the live engine ab5574's llama.cpp) and upstream master dispatch the same way. 78e0529's
eval had no such ratio, so its test-backend-ops would not show it. Building it proves nothing more. No model of ours is
MLA: the 11-21 fp8 abort (backend-qualification-2026-11-21.md) is another case.

**What the abort hid.** The cases after the loop never ran, 0040's five eval cases among them (the encoder on MKL).

**The fix, staged 0046 (inner 0034).** The 576/512 case also refuses a ratio that is not a multiple of 4. The shape
is then "not supported", like any shape no SYCL kernel has. A ratio of 16, 20 or 128 takes the same kernel as before.
The series is `engine-qwen4-fa.series` = engine-qwen4 + 0046, name `b243d7915ac2`. The hunk applies with `patch -p1`
after 0030 (fattn.cpp's blob d7b4d90). It was not built here.

**Owed from the B70:** card check 1a again on b243d7915ac2. Every case must print OK or "not supported" and the run
must end with its summary. Then 1b–1d, 2 and 3 as planned.

## Card check 1a passed (München, 2026-12-05)

`test-backend-ops test -o FLASH_ATTN_EXT -b SYCL0 -p "^(?!.*f8_e4m3)"`: exit 0, **4,357/4,357 passed**, 2/2 backends,
0 FAIL, 394 `hsk=576` lines, the summary printed (log `/root/measure/engine-qwen4/cards/1a-v4.log` on the node).

**What `-p` leaves out.** The five fp8 FA cases of 8e23278c's eval (head sizes 64, 128 and 256; F8/F8, F8/F16,
F16/F8) end in the SYCL fp8 abort that backend-qualification-2026-11-21.md accepted ("not ours, not new"; no model of
ours uses fp8). They are recorded as that abort, not as a pass. `-p` is `std::regex_search` (ECMAScript), so the
lookahead excludes them.

**The test tree.** The first rerun aborted again at `nr23=[2,1]`: its tree was LocalAI's at the series with `git am`,
but without the step that applies `backend/cpp/llama-cpp/patches/` to llama.cpp, so inner 0033 and 0034 were missing.
The passing run used that tree with 0034 applied by hand, which is equivalent for FLASH_ATTN_EXT. The engine was not
affected: `NAME_ONLY=1` build.sh names `engine-qwen4-fa.series` `b243d7915ac2`, and LocalAI's `prepare.sh` applies
every inner patch in `ls` order with `patch -p1`. A test tree is made as convert.sh makes it (its lines 83–99): the
series, then llama.cpp at the Makefile's LLAMA_VERSION with every inner patch.

**Next:** 1c, 1d, 2 and 3, then the pass and step 5 on b243d7915ac2.

## Why Qwen4 is slower (2026-12-05; the operator: "Focus on the qwen4 performance gap analysis")

The operator suspended the swap's qualifications and the six-language comparison until this is concluded: a backend
rebuild voids qualifications, so every engine change it calls for goes into one rebuild. München stopped the swap at
its last gate and rolled the node back to ab5574 by hand. The pass's EXIT trap did not run under `systemctl stop`, a
defect of the pass reported to architecture.

**Measured (München; qwen4fa-test-tree, patches 0001, 0003–0005, 0008, 0010–0034; icx, `GGML_SYCL_F16=ON`, JIT (no AOT arch),
as the deployed engine is: approved-encoders.md records the AOT build failing; `GGML_SYCL_ENABLE_DNN=0 GGML_SYCL_FA_ONEDNN=0`; node paused, the card's only
job; `llama-bench -fa 1 -b 2048 -ub 512 -t 6 -ngl 99 -p 4096 -n 128 -d 4096 -r 3`, f16 KV).**

| run | prefill t/s (pp4096 at d4096) | decode t/s (tg128 at d4096) | ms per decoded token |
|---|---|---|---|
| R1, the 35B (unsloth UD-Q4_K_M) | 994.1 ± 2.1 | 104.1 ± 3.2 | 9.61 |
| R2, Qwen4 arm 1 (bartowski Q4_K_M) | 879.2 ± 34.1 | 76.5 ± 1.2 | 13.08 |
| R2 again, `-lzm auto` (the default) | 937.7 ± 30.1 | 77.5 ± 0.6 | 12.90 |
| R2, `-lzm off`: the n-gram table read into host RAM at load | **1126.2 ± 4.8** | **80.3 ± 0.1** | 12.46 |
| R3, Qwen4 with `GGML_SYCL_DISABLE_TOP_K_MASK=1` | 884.0 ± 25.5 | 75.7 ± 0.1 | 13.21 |
| R4, the 35B with `GGML_SYCL_ENABLE_GRAPH=1` | 991.3 ± 1.9 | 108.5 ± 2.6 | 9.22 |
| R5, Qwen4 with `GGML_SYCL_ENABLE_GRAPH=1` | 962.9 ± 8.9 | 81.1 ± 1.9 | 12.34 |

- `-lzm auto`: 1,603,437 major page faults; `off`: 5,936. MemAvailable was 37,888 MiB before `off` and 52,826 after;
  the container has no memory limit.
- R4/R5: llama-bench silences INFO, so "enabling SYCL graphs" was not seen. R5 again with `GGML_SYCL_DEBUG=1` showed
  that they ran: its "Cannot update using a graph with a different topology. Mismatch found in the number of nodes"
  is upstream's caught refusal; the exception is caught and the graph finalized again. Graphs ran in both.
- The hc mat-vecs in `test-backend-ops perf` (8192×260 and 256×8192, Q8_0): 2.92 and 2.93 µs, the same as a
  well-shaped matrix of the same bytes (3.07 µs). At 2.2 MB in 2.9 µs the weights sat in L2, so this rules out the
  shape, not the bandwidth.

**The causes.**
1. **Prefill: the n-gram table, entirely.** `per_layer_token_embd` (20.5 B values, Q5_0, 14 GB in bartowski's file)
   is over 4 GiB, so llama.cpp reads it lazily: mapped from the file, each ubatch's rows `madvise(WILLNEED)`ed and
   faulted in (`llama_prefetch_rows`; on the CPU, `dequantize_row_q5_0` takes the faults). With the table in RAM,
   Qwen4 prefills 13 % faster than the 35B.
2. **Decode: the bytes.** From the GGUF headers (the tensor tables of both files), per decoded token:

   | | the 35B | Qwen4 |
   |---|---|---|
   | attention, DeltaNet, shared expert, router, norms | 1,597 MB | 1,597 MB |
   | experts, 8 of 256 | 612 MB | 614 MB |
   | LM head | 417 MB (Q6_K) | 540 MB (Q8_0) |
   | hyper-connections (160 matrices) | — | 362 MB |
   | QSA indexer, PLE, output hc | — | 57 MB |
   | **total** | **2,626 MB** | **3,170 MB** |

   With the table in RAM, the +544 MB and ~600 more small kernels cost 2.85 ms. R3 puts a small kernel at ~1 µs
   (≈150 more kernels, +0.13 ms), so the kernels are ~0.6 ms. The bytes are then ~2.2 ms, a marginal ~250 GB/s
   against the B70's 608 GB/s.
3. **Decode: the table**, 0.4–0.6 ms per token (R2 against `-lzm off`).
4. **SYCL graphs** take 0.74 ms off Qwen4 and 0.39 ms off the 35B, if they ran (above).

unsloth's quants are no lever. Their UD-Q4_K_M and UD-Q4_K_XL hold the hc tensors at Q8_0 like bartowski's and read
3.11–3.19 GB per token. They ship the table as its own file (IQ4_NL 11.5 GB with the Q4 quants; Q5_1, Q8_0 and BF16
beside them) and recommend `-ot per_layer_token_embd=CPU`, which is where llama.cpp puts it anyway (LAYER_INPUT).

**Large mat-vecs stream at the card's peak; Qwen4's small ones do not** (München, the same tree and env).
`test-backend-ops perf` with the LM head's shape, far beyond L2: Q8_0 540 MB in 916 µs = **590 GB/s**, Q6_K 417 MB
in 729 µs = **572 GB/s** (the B70: 608 GB/s). Q4_K's 59.8 ms is the first Q4_K ESIMD launch of the
process JIT-compiling into a scratch NEO cache, not a slow path: every such case totals the same ~5.7–5.9 s whatever
its size, and the same case run a second time in one process took 6.86 µs (m=4096, k=4096).

**A decoded token, kernel by kernel** (VTune 2025.10 `gpu-offload`, `llama-bench -p 0 -n 512 -d 0 -r 1`, 513 tokens;
Qwen4 with `-lzm off`; per token = total / 513; VTune slows the host, not the kernels: its LM-head row, 0.912 ms, is
M1's 0.916):

| | the 35B | Qwen4 | Qwen4 − 35B |
|---|---|---|---|
| kernel time per token | 8.29 ms | 10.66 ms | +2.37 ms |
| launches per token | 1,469 | 2,316 | +847 |
| of which ≤ 3 µs: time, launches | 1.48 ms, 918 | 2.33 ms, 1,615 | +0.85 ms, +697 |

Where the +2.37 ms goes:
- the 160 hc mat-vecs: 8192×260 at 6.05 µs and 256×8192 at 5.71 µs, 80 of each, **0.94 ms**. That is ~380 GB/s;
  at M1's 590 GB/s each would take ~3.8 µs;
- the hc's small ops: `dsv4_hc_pre` and `dsv4_hc_post` (80 each, ~1.8 µs), the 1/hc scales, silu, and twice the
  rms_norms, **~0.39 ms**;
- BF16 mat-vecs (the QSA indexer's projections, the output hc): **0.24 ms**;
- QSA's selection (lightning indexer, top-k, the mask, its gathers and casts): **~0.25 ms**;
- the LM head at Q8_0 against the 35B's Q6_K: **0.21 ms**.

Not in kernel time: the lazy table (0.4–0.6 ms, R2 against `-lzm off`), and the host's cost of submitting 847 more
launches.

**The levers, estimated per decoded token.**

| lever | saves | costs |
|---|---|---|
| the table in RAM (`--lazy-mode:off`; **in force**, below) | 0.4–0.6 ms; prefill +20–28 % | 14 GB of host RAM (11.5 GB with unsloth's IQ4_NL table) |
| an ESIMD Q8_0 mat-vec sized for 2.2 MB matrices (latency, not bandwidth) | ~0.3 ms | engine work, a rebuild |
| fusing the hc's small ops (the 1/hc scale into the mat-vec, silu into the next one's input, 2·sigmoid into hc_post) | ~0.25 ms | engine work, a rebuild |
| the LM head at Q6_K, as the 35B has it | 0.21 ms | precision |
| SYCL graphs | 0.74 ms in R5 | they run; each change of launch topology costs a full finalize (R5 with `GGML_SYCL_DEBUG=1`); staged 0049 keeps one executable per topology (below) |

The first four together bring Qwen4 from 76.5 to ~85 t/s, against the 35B's 104. The rest, ~15 %, is the architecture: 21 % more
weights read per token and 58 % more launches.

**The table in RAM, in force** (the operator, 2026-12-05: "Load it into RAM, our file (14 GB)"). The three arms and
arm 1's install carry `--lazy-mode:off`, upstream's own flag: LocalAI v5.0.1 has no option of its own for it (master's
`lazy_mode` came later, and v5.0.1 drops an option it does not know without a word), but it forwards any option whose
name starts with `-` to llama.cpp's parser, the value after the first `:` as its argument. It takes effect at Qwen4's
next load; nothing to build.
- **On the node there is no mmap.** LocalAI turns it off for any backend whose name holds "sycl" or "intel"
  (`core/backend/options.go`, LocalAI #9012: "Auto-disabling mmap for Intel SYCL backend"). llama.cpp's `auto` falls
  back to `off` without mmap only for a device that has no mmap support, and SYCL has it, so before the flag the table
  was still mapped and read on demand, as in R2's `auto`.
- **With `off` the table is read at load into the card's host buffer**: `sycl::malloc_host`, pinned
  (`GGML_SYCL_ENABLE_HOST_PINNED_MEM`, default 1), a plain allocation where pinning fails. 14 GB of the host's 63.4 GB
  while Qwen4 is loaded, which the kernel cannot reclaim under pressure. (An earlier version of this paragraph said a
  populated mapping, clean and reclaimable: that is what R2 measured with llama-bench's mmap, not what the node runs.)
- **Held, measured on the node** (München, 15:42Z, after `POST /models/reload`: LocalAI v5.0.1 reads a model's YAML
  only at start, on a gallery install or on that call, so the first load after the edit still ran the old options).
  The load took 12.6 s against 7.3 s; MemAvailable fell by 11.2 GB (the earlier loads: 0.7 GB) and the page cache by
  10.2 GB, while the backend's `RssAnon` (524 MB), `VmPin` and `Mlocked` did not move: Level Zero's host allocation is
  the xe driver's memory, charged to no process. So the check is MemAvailable around a load with nothing else
  loading, not the process's RSS. llama.cpp's own buffer lines sit below LocalAI's log level.
- **Speed on this buffer, measured** (München, the node's B70, llama-bench `-lm none` = no mmap as on the node,
  `-p 512 -n 128 -r 3`, the deployed env): `-lzm auto` prefill 710 ± 29, decode 79.98 ± 0.38 t/s (the table
  `CPU_Mapped`, 13,428 MiB, "lazy read enabled"); `-lzm off` **prefill 1118 ± 14 (+57 %), decode 85.25 ± 0.09
  (+6.6 %)**, the table in a 13,943 MiB `SYCL_Host` buffer. Without mmap the lazy table costs more than R2's mapping
  showed (R2: prefill 938 → 1126, decode 77.5 → 80.3).

**The engine fixes: staged 0047, candidate `10308a786ff6`** (`engine-qwen4-hc.series` = `engine-qwen4-fa` + 0047;
inner patch 0035, after 0034).
- **Two fusions, four launches fewer in each of the 80 sublayers, 320 launches a token.** (1) The hc down projection
  `{mul_mat, scale, silu}` in one ESIMD DMMV launch: Q8_0, one column, only where the unfused mul-mat takes that
  kernel (the decision moved, unchanged, into `ggml_sycl_mul_mat_use_dmmv()`); the same dot products in the same
  order, the scale where it stores, the SiLU of the down rows (the inject rows stay written for the post).
  (2) The post gate `{[scale,] sigmoid, scale}` inside `dsv4_hc_post`: upstream's Vulkan backend has it as
  HC_POST_GATE, ported here, plus the form without the leading scale that bartowski's GGUF builds (its merged
  `hc_*_down_inject` puts the 1/hc scale before the inject rows are split off, so Vulkan's 4-op pattern never fires
  on it). `graph_optimize` keeps the gate's input allocated until the hc_post reads it. `GGML_SYCL_ENABLE_FUSION=0`
  turns both off.
- **Expected:** a small launch costs ~1.44 µs of kernel time (VTune's ≤ 3 µs average) and ~1.04 µs between
  kernels ((13.08 − 10.66 ms) / 2,316), so 320 fewer save **~0.8 ms**: 13.08 → ~12.3 ms, 76.5 → ~81 t/s; with the
  table in RAM, ~85 t/s. To be measured.
- **The mat-vec retune is dropped.** Corrected for that ~1.4 µs floor, the hc mat-vecs move their 2.2 MB in
  ~4.3–4.6 µs, 490–510 GB/s, within ~15 % of M1's 590: at most ~0.1 ms a token to win, for a new reduction order
  in every small Q8_0 matrix of every model. Not worth it.
- **Checked here:** the inner patch applies with `patch -p1` on the 0034 tree; the four files and test-backend-ops
  build with icpx 2025.3 (spir64, JIT). test-backend-ops `QWEN4_HC_SUBLAYER` holds the model's own sublayer
  (merged and separate down/inject tensors; Q8_0, which the first fusion takes, and Q4_0, which it does not; one
  token and seven), compared whole; the existing gated `DSV4_HC_POST` cases now take the second fusion. The cases
  could not run on SYCL's OpenCL CPU device: there the one-column DMMV path and the unmodified f32 SiLU kernel fail to
  link (`UR_RESULT_ERROR_PROGRAM_LINK_FAILURE`; the f16 SiLU cases pass), so the eval is the card's.
- **For the card** (München): `test-backend-ops -b SYCL0 -o QWEN4_HC_SUBLAYER,DSV4_HC_POST` (eval), the same in
  `perf` with `GGML_SYCL_ENABLE_FUSION=1` and `=0`; llama-bench `-p 512 -n 128 -d 4096 -lzm off` (as deployed) against
  b243d7915ac2; llama-perplexity, the same text, b243d7915ac2 against 10308a786ff6, once at the default batch (the
  post gate in prefill) and once at `-b 1 -ub 1` (both fusions, decode shapes).

**Would the same levers speed up the 35B?** (the operator, 2026-12-05: "Evaluate if the same improvements would
speed up our qwen3.6 35B, then report to me before taking any decision".) From München's VTune table of the 35B
(`llama-bench -p 0 -n 512 -d 0 -r 1`, 513 tokens, the run behind the 1,469 launches above; per token = total / 513).
- **Qwen4's own levers do not apply.** The 35B has no table (its largest tensor, `token_embd`, is 540 MB, under
  `auto`'s 4 GiB), no hyper-connections, and its LM head is already Q6_K.
- **SYCL graphs apply, and run on the 35B:** 0.39 ms in R4 (+4.2 %, 104.1 → 108.5 t/s at d4096); with
  `GGML_SYCL_ENABLE_GRAPH=1 -v` the 35B logs "enabling SYCL graphs" and no exception (München); Qwen4's R5 logs the
  caught refusal of an update, and finalizes again (below, "Qwen4's graphs").
  A runtime switch, no rebuild; its correctness and its interplay with parking are not yet checked.
  **Decided** (the operator, 2026-12-05: "A"): checked in `01650f1089cd`'s card pass (the same tokens and perplexity
  as without graphs, a park and unpark under graphs), then `GGML_SYCL_ENABLE_GRAPH=1` in the 35B's model env if
  clean. That pass: the same tokens and perplexity, but no update ever ran (0052) and parking was not run; both
  again on `54b5ded537bc` before the switch.
- **The 35B's own small kernels**, by the same method, with upstream's answer where it has one:

  | kernel, per token | costs | what it is | the lever | saves, est. |
  |---|---|---|---|---|
  | `launch_bin_bcast3`, 160 × 1.99 µs | 0.32 ms | the MoE's chain of adds (the 8 experts, the shared expert), fused two at a time | an n-way add, upstream's: CUDA's bin-bcast `n_fuse` (≤ 8), Vulkan's `multi_add` | ~0.35 ms; bit-identical (the same left-to-right sums) |
  | oneMKL `sgemm_nocopy` + `level1_reduction`, 60 × 4.6 + 40 × 6.6 + 40 × 2.0 µs | 0.62 ms | the F32 mat-vecs: DeltaNet's alpha and beta (2048×32), the router (2048×256), the shared-expert gate (2048×1) | a mat-vec kernel for small F32/BF16 matrices, upstream's CUDA `mmvf` | ~0.3 ms; a new reduction order for the router (an expert can change on a near tie) |
  | `concat_T_sycl`, 30 × 7.7 µs | 0.23 ms | DeltaNet's conv state plus the new token, 4 × 8,192 floats, launched as 8,192 work-groups of 256 for 4 useful lanes each | a launch sized to its output | ~0.18 ms; bit-identical (a copy) |
  | `launch_topk_moe`, 40 × 6.1 µs | 0.24 ms | the router's top 8 of 256, on one subgroup | a faster selection | ~0.1 ms; uncertain |

  Together ~0.9–1.0 ms of the 35B's 9.61: 104 → ~114–116 t/s, before graphs. Qwen4 has the same MoE, DeltaNet layers
  and router, so it takes the same ~1 ms: these move both models, not the gap. (Staged 0048's mat-vec
  takes BF16 weights too: Qwen4's 0.24 ms of BF16 mat-vecs.) Each costs engine work, a rebuild, and every qualification on the engine redone.
- **The copies are load time.** VTune's 1.69 ms a token is the whole run's, the weights' upload and reorder
  included; in the decode window a token moves ~5.5 copies to the card (~180 KB) and 1.5 back, ≈ 0.05 ms (Qwen4:
  ≈ 0.08 ms). Not a lever.

**The 35B's small launches: staged 0048, candidate `01650f1089cd`** (the operator, 2026-12-05: "C": the two
bit-identical changes and the F32 mat-vec, in the same rebuild as 0047, one requalification; then "Write the Qwen4
graphs fix and the BF16 mat-vec": BF16 into 0048, the graphs into 0049, the same rebuild;
`engine-qwen4-launches.series` = `engine-qwen4-hc` + 0048 to 0051; inner patches 0036 to 0039, after 0035).
The first cut, `8967ead52d0d`, was never built for a card: München stopped before any card window. The second,
`a0e316bb4c8f` (0048 and 0049), stopped at the card's check 1 on upstream's q8_1 sum: 0050, below; its ADD run
ended on an abort of upstream's: 0051, below. `bc9b80c11219` (with 0050) was not built for a card either: this one
replaces it with CUDA's concat in 0048 (the operator's "A"), flash attention's quantizer in 0050, and 0051.
- **The expert sum in one launch.** A chain of 3 to 8 equal-shape F32 ADDs, each the src0 of the next (upstream
  orders the expert views before the adds for this), runs as one kernel: CUDA's n-way fused add, Vulkan's
  `multi_add`. It sums in the chain's order and stores F32: the unfused bytes. A pair stays with ADD+ADD, a chain's
  last ADD goes to ADD+RMS_NORM+MUL where that takes it, an operand that shares the output's memory other than
  element for element declines it. `GGML_SYCL_ENABLE_FUSION=0` turns it off. k = 8: 7 ADDs, 4 launches → 1.
- **The concat, CUDA's** (the operator, 2026-12-05: "A", in place of our own kernel for contiguous rows under 256,
  launched once per `i3`). Contiguous sources (dims 0–2, `ggml_is_contiguous_to_3`) take one flat walk over each outer
  slice whatever the row length, every outer slice in the same launch (#33463); non-contiguous rows of at most 128
  take a flat walk over the whole output with fast division (#33389); longer non-contiguous rows keep the row kernel.
  Each output element is copied from the same source element: the same bytes. DeltaNet's conv input at one token is
  contiguous (its transposed token has one column), so it takes the first. Unlike CUDA's grid, the range is held
  within an int, as DPC++ assumes by default (`-fsycl-id-queries-fit-in-int`): fewer slices at once when a slice is
  large.
- **The F32 and BF16 mat-vec.** One column against F32 weights (the router, DeltaNet's alpha and beta, the
  shared-expert gate) in upstream CUDA's `mmvf` kernel: one work-group a row, pair reads, one group reduction, F32
  sums. It takes BF16 weights too (Qwen4's lightning indexer and output hc, 0.24 ms a token): a BF16 pair is one 32-bit
  word, widened exactly. They went to DMMV, which in our F16 build converts the column to F16 in a launch of its own
  and sums in half2 (and a row not a multiple of 64 went to oneDNN). It is tried before DMMV; the DMMV question the
  fusions ask and the oneDNN one graphs ask decline what it takes. Deterministic, but not oneMKL's or DMMV's bytes.
  `GGML_SYCL_DISABLE_MMVF=1` sends both back. An odd row length, a row stride or view not aligned to a pair, or a
  batch is declined.
- **Expected, with the 35B's measured d0 (113.06 t/s, 8.85 ms; ~0.4 µs between kernels):** the chain ~0.23 ms
  (120 launches fewer), the mat-vec ~0.32 ms (140 launches from ~5 µs to ~2 µs), the concat ~0.19 ms (30 launches
  from 7.7 µs to ~1.5 µs): ≈ 0.75 ms, **113 → ~123 t/s**. Qwen4 has the same MoE, DeltaNet and router. To be
  measured.
- **Checked here:** the inner patch applies with `patch -p1` after 0035 and builds with icpx 2025.3 (spir64, JIT).
  On SYCL's OpenCL CPU device: `CONCAT` 278/278 (285/285 with CUDA's concat, below); `MUL_MAT` F32 one-column 33/33 with and without
  `GGML_SYCL_DISABLE_MMVF=1` (the 256 × 2048, 32 × 2048 and strided cases take the new kernel, the odd k, the misaligned
  view and the batch do not); `ADD` F32 68/68, `ADD_CHAIN_RMS_NORM_MUL` 7/7, `MOE_REDUCE` 11/11, `ADD_RMS_NORM_MUL`
  28/28, each with fusion on and off (`MOE_REDUCE` at one token: four chain launches, 9 ADDs as 8 + 1). binbcast.cpp's
  kernels link on that device only with `-fsycl-device-code-split=per_kernel`, a local link flag, not in the patch.
- **Checked here, BF16** (the same CPU device): the 10 one-column `MUL_MAT` cases the new kernel takes pass (Qwen4's
  128 and 2048 × 2048, 256 × 8192 and 8192 × 256, k = 64, 66 and 130, a row stride of 2050); the odd k, the stride of
  2051, the misaligned view and the batch are declined to the old paths, whose BF16 kernels do not link on that device
  (the card's to run). `MUL_MAT` F32 one-column 164/164 with and without `GGML_SYCL_DISABLE_MMVF=1`; `MUL_MAT_ID` F32
  100/100 (84 expert mat-vecs on the new kernel), BF16 one-column 7/7. On the final tree (0049 too): `ADD` F32 68/68,
  `MOE_REDUCE` 11/11, `ADD_CHAIN_RMS_NORM_MUL` 7/7, `CONCAT` F32 53/53. The three inner patches apply with `patch -p1`
  in order on the 0034 tree.
- **For the card:** test-backend-ops eval of `ADD`, `ADD_CHAIN_RMS_NORM_MUL`, `MOE_REDUCE`, `CONCAT` and `MUL_MAT`,
  also with `GGML_SYCL_ENABLE_FUSION=0` and `GGML_SYCL_DISABLE_MMVF=1`; their perf; 0047's list above; llama-bench of
  both models (d0, d4096) and llama-perplexity against R1–R5's engine `b243d7915ac2` (`10308a786ff6` was never built
  for a card either), at the default batch and at `-b 1 -ub 1`.

**Qwen4's graphs: staged 0049, in the same candidate.** R5 ran Qwen4 with graphs at +6 % (81.1 against 76.5 t/s).
Its `GGML_SYCL_DEBUG=1` log shows "Cannot update using a graph with a different topology. Mismatch found in the number
of nodes": the cgraph's nodes stayed, its launches did not (flash attention's combine and stream-k fixup kernels
follow the KV length, QSA's selection the context), so upstream's `update()` threw, the exception is caught and the
graph finalized again, rebuilding the command lists of its 2,316 kernels. A long decode, or requests of different
lengths in turn, comes back to the same few topologies again and again.
- **The change.** The executables of the topologies met are kept, up to `GGML_SYCL_GRAPH_EXECS` (default 4;
  `GGML_SYCL_GRAPH_EXECS=1` keeps one, as upstream), the most recently used first. A recording is fingerprinted
  (FNV-1a over the node count and each node's type and number of predecessors, in recording order, from
  `command_graph::get_nodes`); the executable of that fingerprint is updated in place, and only a topology not met
  before is finalized. The kernels themselves are not in the public API: an executable whose fingerprint matches but
  whose kernels differ is refused by `update()` and finalized, as today. A cost, never a wrong replay. An executable
  is updated before it is replayed, so a park and unpark (new weight pointers) is an update like any other.
- **What -v shows.** Each recording logs "SYCL graph finalized" or "updated", its time, the node count, the fingerprint
  and the counts so far: finalized or updated, and how long, can be read off a long decode.
- **Not known yet:** what a finalize costs on the B70, so what this saves. If finalizes are rare after the first
  few, it saves little; the log says which.
- **Checked here:** builds with icpx 2025.3. SYCL's OpenCL CPU device has limited graphs only (no update): every
  recording there is finalized, so the switch between kept executables is not reached. On it, with
  `GGML_SYCL_ENABLE_GRAPH=1`, two cgraphs sharing their first node run A,A,A,B,B,B twice with new input every call:
  they record, finalize and replay, every result equals the CPU backend's, -v logs each finalize (0.07–0.29 ms for
  3 and 6 nodes), and each topology's fingerprint is the same each time it returns; the same with
  `GGML_SYCL_GRAPH_EXECS=1`. The switch itself is the card's to exercise.
- **For the card**, beside 0048's list and the 35B's graph checks (the same greedy text and perplexity as without
  graphs, a park and unpark under graphs), the same for Qwen4, and: a decode of 4,096 tokens from a short prompt
  with `-v`, `GGML_SYCL_ENABLE_GRAPH=1`, once with `GGML_SYCL_GRAPH_EXECS=1` and once with the default, counting the
  finalized and updated lines and their times and the decode speed; the card's memory with 4 kept against 1.

**The q8_1 block sum: staged 0050, in the same candidate.** `a0e316bb4c8f`'s card pass stopped at check 1:
`DSV4_HC_POST(wtype=q4_0,n_embd=256,n_tokens=1,gated_pre=0,identity_post=0)`, ERR 5.27e-4 against 5e-4, all else
passing. München's diagnosis (one window, no rebuild): the case fails 16 of 210 runs, 1 to 3 of 30 in every arm
(default, fusion off, mat-vec off, reorder off, and `b243d7915ac2`'s tree): the same rate before 0047 and 0048. Only
`GGML_SYCL_PRIORITIZE_DMMV=1` (F16 activations) gives 0/30. Its two q4_0 mul-mats take MMVQ, which rounds the column to
q8_1; the six F32 ones take 0048's mat-vec.
- **The cause, SYCL's: a fix upstream made for CUDA only.** q4_0's dot is d4·(d8·Σ nibble·q8 − 8·s), s the q8_1
  block's sum. The format's reference (`ggml-quants.c`, `quantize_row_q8_1_ref`) stores s = d8·Σq, the rounded
  values; so do CUDA's quantizers since ggml-org/llama.cpp#31247 ("cuda: potential fix for Q8_1 correction sum",
  merged 2026-11-03, found from an intermittent Q4_1 `MUL_MAT` failure on a T4) and Vulkan's `quantize_q8_1.comp`.
  SYCL's still stores the sum of the unrounded inputs; no upstream SYCL PR or issue was found. The −8 then no longer
  cancels: the rounding errors enter weighted by the unsigned
  nibbles (mean 7.5) instead of by the weights. Measured here on the CPU, the chain with the card's arithmetic
  emulated, 1,000 inputs: against the exact product the card is at NMSE 3.0e-4 (median), the CPU at 8.4e-5; against
  the CPU the card fails 6.8 % of runs (München: 16 of 210, 7.6 %). With s from the rounded values: 8.5e-5 against the
  exact product, 6.4e-6 against the CPU, none over 5e-4. Everything else in the chain (0047's gate, 0048's mat-vec,
  the hc ops), run on SYCL's CPU device with F32 weights, equals the CPU backend to NMSE 2e-10.
- **The change: #31247 ported to SYCL.** s = d·Σq, a sub-group sum of the rounded ints, in both quantizers (plain
  and the reorder layout): one reduction a block, as before. `GGML_SYCL_Q8_1_INPUT_SUM=1` stores the inputs' sum, as
  before. Flash attention's own quantizer (`quantize_q8_1_to_shared`) had the same sum and takes the rounded one too,
  unconditionally: CUDA's fix for it (issue #33418, PR #33425, both open), ported with its test
  (`test_flash_attn_ext_q_sum`). It is read only by q4_0, q4_1, q5_0 and q5_1 K caches, never deployed (the caches are
  F16 or q8_0, whose dot reads only d); `GGML_SYCL_Q8_1_INPUT_SUM` does not reach it (device code).
- **Not addressed, open upstream:** s is stored as F16, so a block whose sum passes 65,504 overflows, before and after
  this change (Vulkan's #33155, store it unscaled; #21652; #22571, BF16 activations; all open).
- **What it moves.** Every product that reads s: the offset types q4_0, q4_1, q5_0, q5_1 and q2_0 (MMVQ, 1–8
  columns; MMQ, 9–32) and the minimums of q4_K and q5_K in MMQ. The K-quants' MMVQ already sums the rounded values
  (dp4a against ones), the XMX kernels ignore s, q8_0 and the IQ types read only d. A product closer to the exact
  one and to the CPU's, not the same bytes: requalified with the rest of the candidate.
- **Checked here:** builds with icpx 2025.3; the four inner patches apply with `patch -p1` in order on the 0034
  tree. On SYCL's OpenCL CPU device one q4_0 `MUL_MAT` (256 × 256, two columns) equals the emulated arithmetic of
  either sum to NMSE 1.5e-14. The chain at two tokens (one column takes DMMV on that device), 40 inputs: 6.7e-6
  against the CPU (median) with an F32 token table, as emulated; 2.2e-5 with the q4_0 one, because this F16 build
  dequantizes q4_0 rows in half (`dequantize_q4_0`'s `dfloat2`), which no deployed model does on the card
  (llama.cpp keeps token tables on the CPU, `llama-model.cpp`: "always keep it on the CPU"); 3.0e-4 with
  `GGML_SYCL_Q8_1_INPUT_SUM=1`. `MUL_MAT` q4_0, q4_1, q5_0, q5_1 at 2–8 columns 164/164 both ways; with q4_K and q5_K
  at 9–32 columns 187/187; q4_K and q5_K at 2–8 columns 122/122; `MUL_MAT_ID` of the four 193/193. The reorder
  layout's quantizer (the card's one-column q4_0) shares the changed function and runs only on a card.
- **For the card:** check 1 again, whole; `DSV4_HC_POST` 30 times with the default and with
  `GGML_SYCL_Q8_1_INPUT_SUM=1` (expected 0/30 and 2–3/30); `MUL_MAT` eval of q4_0, q4_1, q5_0, q5_1, q4_K and q5_K
  (the MMQ batches included) both ways.

**The ADD abort: staged 0051, in the same candidate.** München's check 1c on `a0e316bb4c8f` (ADD eval, unfiltered)
ended at `binbcast.cpp:319`, "unsupported types": test-backend-ops' `ggml_add_cast` case, F16 plus F32 into F32,
added upstream by ggml-org/llama.cpp#32582 (2026-11-25). Every ADD case after it went unchecked, 0048's chains among
them. Upstream's and older than our patches: SYCL's `supports_op` says yes to ADD, SUB, MUL and DIV of any types,
and its dispatch has no kernel for this combination; CUDA's runs it.
- **The change.** The kernel takes F16 with F32 into F32, as CUDA's `ggml_cuda_op_bin_bcast` does; `supports_op`
  answers the four ops with `ggml_sycl_bin_bcast_supports` (the `add()` kernel's set, F8 E4M3 with F32, and this
  one), so any other combination goes to another backend instead of the abort: the rule upstream applied to CUDA's
  and the CPU's `supports_op` in #33190. The fusions that take these ops check types inside that set, so none is
  declined by it.
- **Checked here:** on SYCL's OpenCL CPU device the `ggml_add_cast` case passes; F32 `ADD` 68/68, `SUB` 47/47,
  `MUL` 48/48, `DIV` 47/47; test-backend-ops' support mode offers all 615 ADD, SUB, MUL and DIV cases, none declined.
  On the final tree (0048 with CUDA's concat to 0051): `CONCAT` 285/285 (the 7 new cases with it; upstream's new perf
  shapes run); the four inner patches apply with `patch -p1` in order on the 0047 tree and give the tree built.
- **For the card:** ADD eval unfiltered, whole (the add_cast case passing), and SUB, MUL and DIV eval.

**`01650f1089cd` on the card** (München, 2026-12-05, 19:23–20:35Z; logs on the node in
`/root/measure/engine-0165/card/`). Against R1–R5's `b243d7915ac2`:
- **Correct.** Eval identical as is, with `GGML_SYCL_ENABLE_FUSION=0` and with `GGML_SYCL_DISABLE_MMVF=1`: ADD 190/190,
  ADD_CHAIN_RMS_NORM_MUL 7/7, ADD_RMS_NORM_MUL 28/28, MOE_REDUCE 11/11, CONCAT 285/285, MUL_MAT 2506/2506, MUL_MAT_ID
  1116/1116, QWEN4_HC_SUBLAYER 12/12, DSV4_HC_POST 19/19. The q8_1 case 0/30 failing (2/30 with
  `GGML_SYCL_Q8_1_INPUT_SUM=1`); ADD 196/196, SUB 148/148, MUL 149/149, DIV 148/148 unfiltered, no abort; flash
  attention 5/5, with `GGML_SYCL_FA_DPAS=0` too. Perplexity: the 35B 1.2705 and Qwen4 2.0975 for all three engines
  (with graphs too); at `-b 1` the 35B 2.6016 against 2.5903 (±0.07) and Qwen4 6.5679 against 6.6017 (±0.26).
- **Faster:** decode +10 % on the 35B (tg128 112.70 → 123.98 t/s) and +11 % on Qwen4 (85.41 → 94.86); prefill
  unchanged (±1 %). The concat at {3,8192}: 2.43 µs.

  | arm | pp4096 | tg128 | pp@d4096 | tg@d4096 |
  |---|---|---|---|---|
  | 35B, live `ab5574` | 1013.15 | 102.72 | 971.59 | 97.98 |
  | 35B, `b243d7915ac2` | 1025.69 | 112.70 | 985.43 | 92.74 ± 21.12 |
  | 35B, `01650f1089cd` | 1019.59 | 123.98 | 978.66 | 100.49 ± 24.71 |
  | 35B, `01650f1089cd` + graphs | 1022.23 | 122.64 | 983.33 | 115.03 ± 3.01 |
  | Qwen4, `b243d7915ac2` | 1153.61 | 85.41 | 1115.73 | 79.38 |
  | Qwen4, `01650f1089cd` | 1143.06 | 94.86 | 1118.76 | 88.41 |
  | Qwen4, `01650f1089cd` + graphs | 1143.81 | 94.25 | 1112.50 | 90.11 |

  (`GGML_SYCL_DISABLE_MMVF=1`: 35B 116.89, Qwen4 90.15; `GGML_SYCL_ENABLE_FUSION=0`: 105.38 and 81.29.)
- **Graphs:** the same 512 greedy tokens with and without, on both models, and the same perplexity. But **0049 never
  updated**: a 4,096-token Qwen4 decode with `-v` logged 17 finalized, 0 updated with `GGML_SYCL_GRAPH_EXECS=1`,
  and the same with 4 (the same fingerprint finalized again at recordings 2 and 3), +20 MiB. Below, 0052.
- **Parking under graphs: not run.** The test model was refused with 412 `cannot_park` "its backend does not park".
  The series carries the parking patches (0015, 0023, 0033); the engine answers a park only for a model whose env
  says `GGML_SYCL_PARKABLE: "1"` and that runs on context on demand (`vega-bge-m3.yaml`'s three lines), and the
  refusal is what a model without them gets. To be run again with them, on `54b5ded537bc`.

**The graphs that never updated: staged 0052, candidate `54b5ded537bc`.** The cause is in SYCL's graph extension,
and upstream has it too. Whole-graph `update()` takes kernel, host-task, barrier and empty nodes only
(sycl_ext_oneapi_graph, "Whole Graph Update"; updating memory copies is the extension's open issue "Update More
Command Types"), and DPC++ 2025.3 throws "… nodes are not supported for update" on any other. `ggml_sycl_cpy` records a
same-type contiguous copy as a memcpy, and every DeltaNet layer of both models stores its state that way
(`delta-net-base.cpp`, `ggml_cpy(new_state, …)`). So every update threw, was caught and finalized. R5's "different
topology" refusal was the other case, the one 0049 handles. CUDA has no such limit: `cudaGraphExecUpdate` takes
memcpy nodes.
- **The change.** `ggml_sycl_memcpy_d2d()` is the queue's memcpy as before, except while the queue records: then
  the copy is a kernel (16-byte units where both pointers and the size allow, else 4-byte, else bytes; one launch
  whatever the size). The bytes are the same. CPY, SET, ROLL and concat on dim 3 go through it. A recording that
  still holds a node update cannot take is finalized without trying. -v counts those nodes on each recording's line
  ("N nodes update cannot take (M memcpy, K memset)") and adds what `update()` threw when it refuses ("update
  refused: …"). The copies left are outside inference graphs: cross-entropy loss (training), and MUL_MAT_ID's
  fallback, which turns graphs off.
- **What it is worth.** Not measured: an update against a finalize, on each recording. Recordings come every
  256 tokens of KV (17 in 4,096) and on every change of request. -v will give both times.
- **Risk.** An update that leaves a stale value would replay wrong. So the card compares graphs on against off
  over a decode that spans many updates, not 512 tokens.
- **Checked here:** builds with icpx 2025.3; the inner patch applies with `patch -p1` after 0039. On SYCL's OpenCL
  CPU device (recording, no update), with `GGML_SYCL_ENABLE_GRAPH=1`, a cgraph of copies and the same with a
  cross-entropy loss run A,A,A,B,B,B twice with new input every call. The cgraph of copies has two state stores,
  one 4 bytes off the 16-byte alignment, an F16 copy of 510 bytes, a concat on dim 3, a roll by zero and a SET.
  - Every step's copied bytes equal the CPU backend's.
  - The recording of copies holds no node update cannot take.
  - -v counts the loss's 2 memcpys.
  - The same results with `GGML_SYCL_GRAPH_EXECS=1`.
  - Outside graphs: SET 6/6, ROLL 8/8, CONCAT 285/285, CPY 430/430.
- **On the card** (München, 2026-12-05, items 1–2; 3–5 after ~23:41Z):
  - Eval passes: CPY 392/392, SET 6/6, ROLL 8/8, CONCAT 285/285, and check 1's list as `01650f1089cd`'s.
  - **Updates now happen.** A 4,096-token decode with `GGML_SYCL_ENABLE_GRAPH=1 -v` logs 2 finalized and
    15 updated on both models. No "nodes update cannot take" and no "update refused" appears.

    | model, `GGML_SYCL_GRAPH_EXECS` | finalizes (ms) | updates (ms each, total) | tg | peak |
    |---|---|---|---|---|
    | 35B, 1 | 26.78, 11.39 | 4.03–4.72, ~64 | 101.60 | 22,057 MiB |
    | 35B, 4 | 23.25, 34.70 | 4.01–5.25, ~64 | 116.20 | 22,074 MiB |
    | Qwen4, 1 | 46.04, 17.05 | 6.18–8.14, ~102 | 92.94 | 22,526 MiB |
    | Qwen4, 4 | 34.48, 48.72 | 6.03–7.22, ~95 | 92.47 | 22,546 MiB |

  - An update costs 4–8 ms; a finalize costs 11–49 ms.
  - In a lone decode the second topology comes once and does not return, so the kept executables are not used.
  - The 35B's 101.6 against 116.2 was the first run of the window, not the setting. Six runs alternating
    `EXECS` 1, 4, 1, 4, 1, 4 (window 2, 23:31–23:39Z): 101.64, 116.41, 117.12, 116.39, 117.10, 116.43 t/s, each 2
    finalized and 15 updated.
  - Greedy 2,048 tokens, graphs on against off: identical on the 35B (8,194 bytes) and on Qwen4 (8,591 bytes).
    Perplexity with graphs on: the 35B 1.2705 ± 0.0085, Qwen4 2.0975 ± 0.0266, as without. (Windows 3–4 ran with the
    worker stopped: window 2 had stopped at the host-memory gate, MemAvailable 25,825 MiB against 28,672.)
  - Parking: with context on demand the engine takes the 35B as parkable (21,583,194,624 bytes), and the park is
    refused by the host floor. That is 412 "15871 MiB available … 20583 MiB to park, a floor of 12288 MiB", under
    LocalAI's 24 GiB cgroup limit, on any engine. The 35B's live YAML does not park either. Graphs with a park are
    checked on bge-m3 instead: a park cycle with and without `GGML_SYCL_ENABLE_GRAPH=1`, comparing the vectors'
    bytes before the park and after the unpark.
  - bge-m3's park cycle on this engine (München, vega-bge-m3.yaml as is): 8 texts byte-identical before the park
    and after the unpark (577 MiB of weights; parked in 298 ms, back in 377 ms). The same with
    `GGML_SYCL_ENABLE_GRAPH=1`, but that run proves no graph replay: 8 texts of 8 lengths are 8 shapes, so the
    warmup never completes, and LocalAI's log shows no SYCL graph line, nor ggml-sycl's init list.
  - **Graph replay after an unpark: clean.** The run (München, card7) used the candidate's own llama-server, bge-m3
    FP16 with `--context-on-demand`, `GGML_SYCL_ENABLE_GRAPH=1`, `GGML_SYCL_PARKABLE=1` and `-v`. It embedded one
    text 4 times, then `/park` (211 ms) and `/unpark` (404 ms), then the same text 4 times.
    - All 8 vectors are byte-identical (sha256 `a746c8b1…`).
    - The log shows "enabling SYCL graphs" and a finalize (827 nodes), then replays.
    - After the unpark the context is made again (context on demand). A fresh finalize follows, with the same
      topology and the moved weights in it.
  - At LocalAI's new 32 GiB limit the 35B's park is still refused: 24,064 MiB available − 20,583 to park = 3,481,
    under the 12,288 floor.
  - **Graphs on the 35B** (the operator's "A"): clean. They give the same tokens and perplexity as without graphs,
    and a park under graphs replays the same bytes. `"GGML_SYCL_ENABLE_GRAPH": "1"` goes into
    `louise-chat-qwen3.6-35b-a3b.yaml`'s `env` in the same change as the swap to this engine. The file names the
    backend `vega-louise-llama-cpp`, not an engine, so the line would reach the live engine too, which lacks
    0049 and 0052 and whose graphs were never card-checked.
  - Parking: München's test YAML had the three park lines but not context on demand, so the 412 was the expected
    refusal. The re-run adds `fit: off`, `context_on_demand` and `context_canary: true`.
- **For the card,** on `54b5ded537bc`. Outside a recording the engine runs as `01650f1089cd` (the same memcpy), so
  `01650f1089cd`'s rows stand for it (RULE 1); a short eval confirms the build.
  1. Graphs on, `-v`, 4,096-token decodes of both models: "updated" lines, no "nodes update cannot take", the times of
     an update against a finalize, `GGML_SYCL_GRAPH_EXECS=1` against 4, and tg@d4096.
  2. Greedy 2,048 tokens with graphs on against off, both models: the same tokens.
  3. Perplexity with graphs on: 1.2705 and 2.0975.
  4. Park and unpark under graphs with the three park lines, then decode again: the same tokens.

**The swap to `54b5ded537bc`: stopped at the paging check (2026-12-06, München).** Nothing was swapped: the live
engine is still `ab5574`, and the 35B's YAML has no graph line.
- **The failure.** In card check 3, a second copy of the 35B that must spill part of itself to host GTT while
  the first is busy lost the device twice: `UR_RESULT_ERROR_DEVICE_LOST` at 02:20:52Z and 02:21:58Z, with 16 GPU
  resets each (`guc_exec_queue_timedout_job`). The card came back.
- **Passed in the same checks:** flash attention's full eval 4367/4367 (twice); vision's same bytes; the pool and park
  refusals as 503 with the same pid.
- **Not known yet:** whether this is new. The check has not run on `ab5574` or on any Qwen4 engine.
- **What changed in the paging path since `ab5574`:**
  - 0037, the upstream move to `8e23278c`, which brought upstream's async memory ops (`GGML_SYCL_USE_ASYNC_MEM_OP`,
    default 1; upstream #31547: a hang on Xe3 that goes away with it off);
  - the new kernels' reads of weights that sit in host memory (0047, 0048).
  0049–0052 touch no allocation, and graphs are off in the check.
- **Bisect, one try an arm, worker stopped, stopping if the card does not recover:**
  1. `ab5574`;
  2. if `ab5574` passes, `54b5ded537bc` with `GGML_SYCL_USE_ASYNC_MEM_OP=0`;
  3. if that fails too, `54b5ded537bc` with `GGML_SYCL_DISABLE_MMVF=1` and `GGML_SYCL_ENABLE_FUSION=0`.
  Each arm records when the device was lost (load or first compute) and which process lost it, dmesg and the
  devcoredump, the job timeout, and the host memory and GTT.
- **Arm 1, live `ab5574`: the same fault** (München, 05:17Z), so arms 2–3 were not run. It is older than the Qwen4
  chain.
  - The twin's load answered 500 (EOF). The resident lost the device first, in its busy decode
    (`stream->wait()`), and the twin 0.28 s later, early in its load (before `load_tensors`).
  - The kernel log shows a kernel-owned VM job on the migrate queue ("in no process [-1]") that never started,
    timed out at the 5 s job timeout, and was followed by GT resets. The host had 38 GiB available and the floor
    was read.
  - The card recovered on its own.
  - The recipe: the resident 35B decoding 12,000 tokens, and 4 s in, a twin of the describer (the same GGUF, no
    concurrency group) asked to load.
- **Reading, to be confirmed.** The driver makes room in VRAM for the twin by evicting the busy resident's buffers.
  On a compute VM that needs the resident's queue preempted, and the move did not start within 5 s. 11-30's pass
  had an idle resident. If this holds, the fault is in page-instead-of-unload itself: a load that overcommits VRAM
  while another model on the card computes. Asked of München:
  - the same check with the resident idle;
  - the kernel and GuC versions, then against now (the node rebooted 12-05);
  - the hung job's section of the devcoredump;
  - whether the kernel log shows the timeout outside test windows;
  - the VRAM at the twin's load.
- **Confirmed** (München, 05:26Z and the journal):
  - **The trigger is the busy resident.** With it idle, the same twin load passes on live `ab5574`: VRAM full at
    32,187 MiB, ~14.9 GB paged to GTT, no reset.
  - **The stuck job** is the driver's own copy on `bcs1` (the migrate queue), "no process", never started.
  - **No version change:** kernel 6.18.52 since 10-07, GuC 70.72.1 at every boot (the driver asks for 70.49.4).
  - **Live operation has hit it** (kernel copy job timed out): 09-20, 10-09, 11-30 at a deploy swap, 11-30 at a
    35B load, and 12-04 at a worker restart while other models worked.
  - **Room:** the resident 35B at its new 131,072 context takes 24,093 of 32,656 MiB, so most loads beside it page.
  - **The fault:** when VRAM is overcommitted, the driver evicts another process's buffers. If that process is
    computing, the eviction never starts and the GT resets: every model on the card loses the device. Paging
    relies on that eviction.
- **The swap waits until this is fixed** ("fix it after" is never an option). It is a known defect that loses the
  device for every model on the card, live today, and it is the next work.

**The fix: a load waits for the card (staged 0053), the operator's B (2026-12-06).** The operator's words: "Option B
and work on the improvement of the paging to allow A keeping the paging".
- **What it does.** A LocalAI server patch, no engine change. A load waits until no inference call runs on any other
  model, and calls that arrive meanwhile wait behind it until it is done. A load here is a backend started and its
  LoadModel, or a parked model's return. A call whose model was parked or stopped while it waited is not sent.
- **When a load can't get the card.** A load still waiting after `LOCALAI_CARD_LOAD_WAIT` (5m unset) answers
  `no_room_on_device`, as does a call not sent: 503 with Retry-After, no cooldown. `0` turns the gate off.
- **How it's built.** It is the readers-writers lock with writer preference, on x/sync's weighted semaphore, and wraps
  clients the way LocalAI's own in-flight tracker does. Tests and numbers: the staged README's 0053 row.
- **Not covered**, because the server doesn't see it:
  - memory a backend allocates during a request: a context made on demand, a growing buffer;
  - the driver bringing a moved-out model back while another model computes.

  The engine's part closes both.
- **On the card (München, 2026-12-06): all passed.** Server `1c20602cb` (park39 + 0043 + 0053, tree `64bda637…`),
  `pkg/model` 301 of 301 under `-race`, `go vet` clean. A second LocalAI, the live one emptied, node paused, floor
  8 GiB, the setting unset:
  - **Resident busy.** The 35B decoded 06:40:18–06:42:24. The twin, asked at 06:40:22, logged "A load waited for the
    device's other models to be idle" (2 min 2 s), then paged and answered at 06:42:38. GTT went 1.25 → 20.6 GB, VRAM
    27.3 → 31.4 GB. Resets 84 → 84, no job timeout.
  - **A request held.** A reranker request sent during the wait was answered after the twin's load, at 06:42:38.
  - **Resident idle.** The twin loaded in 14 s, with no wait line.
  - **The host.** The paged twin left MemAvailable at 17 GB with the 8 GiB floor; the live floor is 12 GiB. Two 35Bs
    paged together is near the host's limit.
  - **The stack.** NEO 26.40.40196.8, loader 1.27; the build image's `ze_api.h` (1.15) has the host flag.

  0053 goes live, then the swap to `54b5ded537bc` with the 35B's graph line.
- **Both done (München, 2026-12-06; the operator: "Both, 0053 then the swap").**
  - **0053 is live.** Server `v5.0.1-11-g1c20602cb`; rollback image `…-p1-p13-p19-poll-park-0039`.
  - **`54b5ded537bc` is live** for every llama.cpp model since 08:12:42Z. The 35B has `GGML_SYCL_ENABLE_GRAPH: "1"`,
    added in the same change.
  - **Check 3 against live 0053.** The twin waited 2 m 28 s, then paged (GTT 566 → 17,497 MiB). No reset; both
    answered 200.
  - **Gates.** All pass, exact. Closest to CPU: NeuRIS and Normattiva 0.999997, PubMed 0.999947, Gutenberg 0.991345.
  - **Unloads.** 20, none of 1 s or more. Backout: `localai-backends-bak-54b5-202612060805`.
  - **Step 5:**
    - MADLAD: 374/379 solo against the old engine, 340/379 against torch, 624/626 groups, 615/626 wave against
      solo. The operator ACCEPTED 54b5's output as MADLAD's new reference
      (`cmp-t4-54b5ded537bc-2026-12-05.jsonl`).
    - The Nemotron reranker reproduces itself: max diff 0.03125, median 2,422 ms a list.
    - The 9B decodes at 85.2 and 83.1 tok/s, prefill 3,412 tok/s. The OCR smoke passed, with no card or OOM errors.
    - The six-language eval was not run (suspended).
  - **Next.** The operator said yes to 0054's seven card checks, 3 and 7 included. München runs them on
    `b5b219f2`'s series.
- **The engine's part: A that keeps paging (staged 0054, `engine-qwen4-overflow.series`).** The engine puts what does
  not fit the card's free memory in host memory itself, so the driver never has to move another process's memory.
  Unlike A as first offered, it moves it back to the card when room appears, so paging's sharing is kept.
  `GGML_SYCL_HOST_OVERFLOW=1`, off unset.
  - **The addresses stay put.** Every buffer is a reserved address range in pieces of at most 1 GiB, as parking's
    weights are (0015/0023). A piece is card memory while the card's usable memory holds it with a margin
    (`GGML_SYCL_HOST_OVERFLOW_MARGIN_MB`, 1024), else host memory mapped into the same range. The range, the card's
    pieces and every unmap are SYCL's (`sycl_ext_oneapi_virtual_mem`). A host piece is Level Zero's
    `zePhysicalMemCreate` with `ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST`, since SYCL has no host physical memory: one
    class with `physical_mem`'s interface (`ggml_sycl_host_physical_mem`) reaches it through SYCL 2020's
    `get_native`, and is the only Level Zero in the patch. It is on where the driver's API is 1.11 or later. NEO maps
    it (`mapPhysicalHostMemoryToVirtualMemory`, in 25.48 and later; the node runs 26.40). The host part stops at the
    host's floor, as paging does.
  - **What upstream has (checked 2026-12-06).** SYCL: nothing for host physical memory, even at intel/llvm HEAD.
    `physical_mem`'s one property is `enable_ipc` (#22113/#22115, May 2026), Unified Runtime's
    `ur_physical_mem_flag_t` holds `ENABLE_IPC` alone, and its Level Zero adapter creates with no host flag. No PR or
    issue asks for it (intel/llvm, unified-runtime, SYCL-Docs, level-zero-spec, compute-runtime). When a host property
    lands, a `physical_mem` made with it replaces the class. The request is drafted for the operator to file
    (upstream-reports/khronos-sycl-docs.md, a comment on the Khronos draft `sycl_khr_virtual_mem`, #1092, open;
    upstream-reports/intel-llvm.md, a feature request). LocalAI master (`498d0d1e`, after v5.2.0): nothing waits
    for a busy model before a load. `model_swap` and `concurrency_groups` decide WHETHER a load unloads another model,
    never WHEN it runs. llama.cpp's memory fit, now used when `gpu_layers` is unset (its patches 0060/0061), keeps a
    load inside the card's free memory by leaving layers to the CPU: no paging, and no card compute for those layers.
    On SYCL its reading misses what is allocated later (llama.cpp #27595, open). 0053 and 0054 have no upstream
    equivalent.
  - **The move back.** Before a graph is sent, at most once a second while something is on the host, the card is asked
    again. The pieces it holds with the margin go back, compute and KV buffers before weights. Every queue is waited
    for, a card piece is made, the bytes copied through a scratch range, and the card piece mapped where the host
    piece was. SYCL graphs are then made again: a command list collects the memory behind each address when it is
    built.
  - **Two processes, one card.** Reading the card's free memory and taking it is one step for all of them: an flock
    per card in `/dev/shm`, waited for 10 s at most, then a refusal of the moment. New card pieces are written once
    under it, so the card counts them before the next process reads.
  - **The pool (the second cut).** The virtual memory pool, on by default, grows by committing card memory whenever
    a graph needs more, and never gives it back. Asked of a full card, that is the driver's eviction again. Each
    growth is now overflowing memory at the pool's end, in the pool's own range: on the card as far as its room goes,
    on the host after that, and back with the rest between graphs, before the weights (the pool is not in use then).
    A growth whose card lock is not had within its wait goes on the host rather than failing the graph. The pool
    grows in the middle of a graph, perhaps while the device's queue records a SYCL graph, so the overflow's fills
    and copies go on an in-order queue of its own.
  - **Not covered.** The driver's own growth during a compute beyond the margin, a pool that is not the virtual
    memory pool (`GGML_SYCL_ENABLE_VMM=0`), and other programs on the card. It assumes one thread sends a device's
    graphs, as llama-server does.
  - **Checked here.** The rules' test, 31 cases. It builds with Level Zero 1.27's headers and without Level Zero.
  - **On the card: the first cut (`b5b219f2`, package `80dde8370bd9`, not installed; München, 2026-12-06). All 7
    pass, no GT reset, no new timeout in dmesg.** Raw llama-server and llama-bench in containers sharing `/dev/shm`,
    floor 8 GiB; files in `/root/measure/engine-0054/card/`.
    1. On: "GGML_SYCL_HOST_OVERFLOW: 1 (margin 1024 MiB)". bge-m3's embeddings are the same bytes on and off.
    2. a. WEAK: at margin 31000 bge-m3 still fit the card (1,350 MiB usable), so its all-host path did not run.
       b. Qwen4 at margin 31000: 1,350 MiB on the card, the rest on the host, the same text; 4.49 tg / 10.2 pp t/s
       (11.05 / 64.6 all on the card: the lazy table's first request, the second cut's A/B below).
    3. The 35B's twin loaded beside the busy resident, with no load wait (0053 off): its first buffer "1578.00 MiB
       on the card, 432.00 MiB on the host", the rest on the host. The twin ran at 4.61 t/s; the resident's request
       finished, then ran at 117.48 t/s.
    4. The resident unloaded: "11526.00 MiB back on the card from the host, 15 pieces in 959.0 ms"; tg 4.61 → 119.41,
       the same text. "pp stayed slow: 9.6 t/s (7.7 before)" was **a ~13-token prompt's figure, not a defect**: on
       the second cut, the same short prompt gives 9.5 and a 1,989-token prompt 916.2 (below). My first reading, that
       the pool's memory stayed where the driver put it, was never measured. The pool change stands on its own reason:
       on the second cut every pool growth during the busy phase went to the host, and on the first cut each would
       have asked a full card for memory, the eviction 0054 exists to avoid.
    5. Graphs made again after the move: same topology, the same text.
    6. Park and unpark, and `GGML_SYCL_PARK_REFUSE=1`: the same bytes; the refused piece came back at the next
       settle.
    7. Two 35Bs loading at once on an empty card: one 456 MiB on the card and the rest on the host, the other all on
       the card; the same text.
    - Sysman's free memory already excludes what other processes hold.
  - **On the card: the second cut (`2f16ea32`, package `c6d47f77c3ce`, not installed; München, 2026-12-06). All
    pass, no GT reset, no new timeout, no devcoredump; no "the card's memory lock was not had" line.** Files in
    `/root/measure/engine-0054b/card/`.
    - **Checks 3, 4 and 5, with `GGML_SYCL_MEMTRACE=1`.** The resident alone, a 1,989-token prompt: 722.7 pp / 66.84
      tg. The twin was up in 147.1 s during the busy decode. Every pool growth went to the host: "the pool grows by
      32.00 MiB: 0.00 MiB on the card, 32.00 MiB on the host", and about 12 of 2–6 MiB. The twin's long prompt ran
      at 12.3 pp / 7.31 tg. After the unload: "11650.00 MiB back on the card from the host, 27 pieces in 972.1 ms;
      0.00 MiB still on the host". fdinfo: vram0 22,292,808 KiB, gtt 538,024 KiB, system 0. The twin's long prompt
      then ran at **916.2 pp / 110.92 tg**, the same text. Graphs were made again (2 finalized, then 3), same
      topologies.
    - **Check 2a, margin 65536.** bge-m3 all on the host ("0.00 MiB on the card, 578.00 MiB on the host", 418 and
      the pool's 2 likewise): the same bytes as off, 1.79 s.
    - **Check 2b, Qwen4 all on the card, `-c 4096 -lm none`, overflow 0 against 1.** **0054 costs nothing.** With
      the lazy table off: long 996.8 / 90.33 (0) and 999.8 / 89.88 (1). The 11 t/s was the lazy table's first
      request (`-lzm auto`), not 0054. With it on, overflow 0 gave a long tg of 48.72 against 89.48 with 1; this is
      the same first-request effect, landing on another request. The texts were identical.
    - **Checks 6 and 7.** Park and unpark, plain and with `GGML_SYCL_PARK_REFUSE=1`: the same bytes. Two 35Bs
      loading at once: both up in about 98 s, the same text.
  - **The operator: "A" (2026-12-06).** Package `c6d47f77c3ce` goes live for every llama.cpp model, with
    `GGML_SYCL_HOST_OVERFLOW: "1"` in the env of each model on the card. The trade-off chosen: a model loaded onto a
    full card runs from host memory until room appears, rather than the driver moving idle models' memory out, and the
    driver is never asked for memory the card lacks. München installs it as it installed 54b5. That means a backup
    to roll back to, the env line, the encoders' gates (the env line makes a new run), MADLAD against 54b5's
    reference, and check 3 against live 0053.
  - **The swap STOPPED, 12:37Z (the operator: "Stop now").** The pass gated per collection again, against "the gate
    is per embedder, not per collection" (519b7ba9). The undo replayed: `54b5ded537bc` live, no model on
    `c6d47f77c3ce`, no `GGML_SYCL_HOST_OVERFLOW` line, the node acquire-only. Everything run before the stop
    passed:
    - check 3 against live 0053: the twin on 0054 overflowed, did not reset, and moved back;
    - the bytes: identical;
    - MADLAD: 379/379, equal to 54b5's reference; groups twice 623/626;
    - gates passed: EUR-Lex (540 s, worst 1.000000), gutenberg-nemo, legi_f, NeuRIS, Normattiva and wikidata.

    Not reached: the wikipedia, PubMed and Gutenberg gates, the reranker and the 9B. The package is kept, and so is
    the backout `/mnt/ssd3/apps/localai-backends-bak-0054-202612061252`. München fixed `pass-54b5.sh` to gate once per
    embedder; `pass-0054.sh` needs the same fix before the next attempt, which waits for the operator.

**Our fixes since Qwen4 against upstream** (checked 2026-12-05 against master `7f6ead10`, our base `8e23278c` of
2026-11-27, and the open PRs). Upstream's SYCL backend has five commits since our base, none in these areas.
| ours | upstream | same or different |
|---|---|---|
| 0045 fused top-k mask | a port of CUDA's `top-k-mask.cu`, which has not changed since | same |
| 0046 FA refuses DKQ 576 at a GQA ratio not a multiple of 4 | open SYCL PR #33323 (2026-11-30): the same condition, word for word; CUDA master refuses the same shape | same: drop ours when #33323 merges |
| 0047 `{[scale,] sigmoid, scale, dsv4_hc_post}` | a port of Vulkan's `HC_POST_GATE`, unchanged since | same |
| 0047 `{mul_mat, scale, silu}` on ESIMD DMMV | no backend has it | ours alone |
| 0048 chain of 3–8 ADDs | CUDA's n-way fused add and Vulkan's `multi_add`, unchanged; Metal fixed its own chain (#33217: packed addends reordered nodes by batch size), which ours does not do | same |
| 0048 F32/BF16 mat-vec | a port of CUDA's `mmvf`; its only change since is a HIP reduction path (#32215) | same |
| 0048 concat | CUDA's contiguous concat was already one thread an element for every row length at our base; since #33463 (2026-12-04) its `i3` slices go in one launch; since #33389 (2026-12-03) non-contiguous rows of `ne0` ≤ 128 take a flat kernel with fast division. Ours was contiguous rows under 256 only, the host loop over `i3` kept, 64-bit division: replaced by a port of CUDA's (the operator's "A", 2026-12-05), its tests with it | same, since the port |
| 0049 executables kept per topology | **different, no equivalent.** CUDA splits a graph into chunks of 512 nodes (`GGML_CUDA_GRAPH_CHUNK_SIZE`), one executable each, and re-instantiates a chunk whose update fails; neither CUDA nor SYCL keeps more than one per chunk or graph. Both share the warmup rule (no recording while the node properties hold) | ours alone |
| 0050 q8_1 sum | #31247 (CUDA, merged) ported; flash attention's from open PR #33425; open SYCL PR #33717 (Q2_0 MoE kernels) reads the same sum and is covered by it | same |
| 0051 binary ops offered for their types | the rule #33190 (2026-12-02) applied to CUDA's and the CPU's `supports_op` for BF16, not to SYCL | same rule |
| 0052 a recording's copies as kernels | **upstream has the defect.** SYCL's `ggml_sycl_cpy` records a memcpy, which whole-graph update refuses (sycl_ext_oneapi_graph, "Update More Command Types", open); no upstream PR or issue found (searched 2026-12-05). CUDA's `cudaGraphExecUpdate` takes memcpy nodes | ours alone |
- SYCL's `common.hpp` defines `GGML_SYCL_FA_ALL_QUANTS` (upstream's, at our base and on master), so the vec flash
  attention takes q4_0, q4_1, q5_0, q5_1 and q8_0 K caches: 0050's flash attention change reaches the four that read
  the sum, and #33425's five test cases run on SYCL (on a card: flash attention does not run on the OpenCL CPU device,
  an integer division by zero in `launch_fattn`'s host code, F16 too). On the B70, q4_0 and q8_0 K caches go to the
  DPAS kernel instead (Xe2, `GGML_SYCL_FA_DPAS`, default on), which does not use this quantizer: the card runs the
  cases also with `GGML_SYCL_FA_DPAS=0`. Corrected 2026-12-05: this line first said q4_1, q5_0 and q5_1 were not
  supported. Upstream's c7a9208f (since our base) applies the type check to V too, and before the MKL path.
