# A vision tower on SYCL (2026-11-29, llama.cpp #19543)

**The ask.** The operator, on #19543 (Qwen3-VL-class image encoders slow under SYCL on Arc, closed as stale): "FIX THE
FUCKING ISSUE", on our engine, not by Vulkan.

**What #19543 is now.** Its op fallbacks were fixed upstream in March. At build 8477 the reporter's CLIP graph ran as
"graph splits = 1", against 262 at 8007. What remained was speed: about 14 s an image on the A770, put down to the matmul
kernels. Our engines are both later:
- the live one, 78e0529;
- the staged upstream one, 8e23278c.

In both, SYCL's `supports_op` takes every op of the `qwen3vl` graph: UPSCALE bilinear with align-corners, ROPE, IM2COL, and
FA at D=72.

**On the node (München, one image, the live engine).** The describer `louise-describe-qwen3.6-35b-a3b` was given the Great
Wave (3859 × 2594). It reached the 4,096-token cap.

| measured | value |
|---|---|
| prompt processing | n_tokens 4073, 23.77 s (171 tokens/s) |
| request wall time | 26.3 s, 200 tokens out |
| host, first ~18 s | the main thread at ~100 % of one core |
| host, last ~8 s | 150–350 %, several threads |

The first phase is SYCL's spinning wait on the card, or host work on one core. The last is CPU compute, most likely part of
the LLM's prefill: the qwen35moe hybrid with its gated delta-net layers. The split per graph is being measured with
`GGML_SCHED_DEBUG=1`, on twins only.

**What the arithmetic says, before it is measured.** Qwen3-VL's vision tower attends every patch to every patch. At the
cap that is 16,384 patches, and one image is about 47 TFLOP: ~33 in attention (N² over 27 layers) and ~14 in the matmuls.

**What SYCL ran for that attention.** The dispatch (`fattn.cpp`, `ggml_sycl_get_best_fattn_kernel`) has these paths:
- oneDNN's SDPA, which is off: `GGML_SYCL_FA_ONEDNN=0`, invariant 12;
- MKL, which needs a mask, a GQA ratio ≥ 2 and D % 64 == 0, and so refused this shape three times over;
- VEC, which needs D % 64 == 0;
- TILE, the only one left. It has no XMX path.

**The fix, staged 0040 (inner 0030, `engine-vision.series`, `54eb61d89066`, = `engine-bounded` + 0040 + 0042; 0042 is the live engine's out-of-memory fix carried onto this chain, out-of-memory-refusal.md).** The MKL
pipeline already runs the shape:
- a null mask is read as none;
- a GQA ratio of 1 is one group;
- its GEMMs take any D;
- its KV loop takes a partial last chunk.

So only the dispatch changes. An encoder's attention takes MKL when all of these hold:

| condition | value |
|---|---|
| mask, sinks | none |
| GQA ratio | 1 |
| K, V | F16 |
| D | D == DV, D % 8 == 0, D ≤ 512 |
| rows | at least 1024 on both sides |
| ALiBi, softcap | none |

`GGML_SYCL_ENABLE_MKL_FA=0` still forces TILE. Nothing with a mask changes kernel, and every causal or embedding model has
one. Upstream's perf suite already carries this exact shape (Qwen3-VL-8B, #17012: 72/72, 16 heads, 5776²).

**Checked here.** test-backend-ops on the SYCL backend (spir64), run on the OpenCL CPU device with the deployed env
(`GGML_SYCL_ENABLE_DNN=0`, `GGML_SYCL_FA_ONEDNN=0`). Two local workarounds were needed, neither in the patch:
- ggml-sycl's device manager was taught to accept a CPU device;
- `SYCL_PROGRAM_COMPILE_OPTIONS=-w` replaced the GPU-only JIT option.

| case | kernel | result |
|---|---|---|
| D 40, 72, 80, 128 at 1030 × 1100, no mask | MKL | OK against CPU |
| D 72 at 1024 × 8300 (across the 8192-row chunk) | MKL | OK |
| two masked GQA cases (128, gqa 4) | MKL, as before | OK |

The inputs are drawn anew at each run, so no byte comparison was possible here.

**Before it goes live, on the B70, with the deployed env:**
1. `test-backend-ops perf -o FLASH_ATTN_EXT -b SYCL0 -p "hsk=72,hsv=72,nh=16"`, live engine against this one: the
   Qwen3-VL case's time.
2. `test-backend-ops test -o FLASH_ATTN_EXT -b SYCL0`: every case against the CPU, the new ones included.
3. The Great Wave through the describer: prompt processing t, and the `[FA-DISP]` lines naming MKL.
4. Invariant 12: the same image, answered twice on one load and once on a fresh load, gives the same bytes.

Then every gate of the engine, as for any engine. If the twins' `## SPLIT` lines show a CPU split in the LLM's prefill,
that is a second fix, measured on its own.
