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
