# The card's idle between two embedding decodes (2026-12-20)

**Status: options A and D ON HOLD** (operator, 2026-12-20, in München's
session: "Keep A and D on hold"). Nothing is built; the engine stays as it
is. Neither proceeds without his word.

## Measured (München, on the operator's "A")

Engine louise-sycl-f16-llama-cpp-3f11fb921e1b (LocalAI 238b1cbd + series,
llama.cpp 7c02357), vega-nemotron-3-embed-1b (`parallel:1`, ubatch 8192,
FA on, `threads:6`), eurlex5-nemo-1024 alone on the B70.
- ~30 texts/s, ~10,400 tokens/s, ~333 tokens a text, client concurrency 4;
  card busy 85 %, 225 of 230 W, act_freq 2,300–2,800 MHz (avg ~2,590).
- The client is not starving the server (py-spy: its 4 request threads in
  the HTTP read 98 % of the time; ~65 documents ready).
- The server's main thread never loses its core (schedstat over 30 s: on
  CPU 99.9 %, run-queue wait 0.09 %); the 5 pool threads ~0.9 % each.
  `threads:1` / cpu.weight would not help.
- perf (main thread, 999 Hz, 20 s): ~75 % the spin waiting for the card
  (sched_yield); **`set_input_attn_mask_impl<f16>` 8.85 % ≈ 2.9 ms a text**,
  of a ~5 ms idle a text; the rest fits graph rebuild (no reuse: every
  length differs), input preparation and uploads (~1.3–3.3 ms, read from
  the code). Data on the node: /root/measure/gapA/main.data.
- 230 W is the card's firmware maximum (node-runbook.md): the cap cannot
  be raised.

## Why the mask costs n²

llama-kv-cache.cpp:1726-1890 builds n_tokens × n_kv cells (n_kv padded to
256: 333 × 512 ≈ 170 k a text). PR #18842's reuse copies the previous row
but re-checks every cell in `idxs`, and for a fresh one-text sequence that
is every cell. Upstream master (checked by München, 2026-12-20) still
does; `block_uniform` (dspark) moves only the query index.

## The options

| Option | Gain a text | Pros | Cons |
|---|---|---|---|
| A. Fast path: one sequence, no ALiBi/2-D: first row built, copied (causal: one cell more per row); patch 0046 | ~2.85 ms: +9.5 % at constant clock, ~+6–8 % under the cap | Mask bytes identical → same kernels and inputs; ~20 lines; upstreamable on #18842 | New engine: build + gate; a byte-equality test against the general builder |
| B. Mask cached per (n_tokens, n_kv) | ~A after warm-up | Nothing computed on a hit | Memory per bucket (to 128 MB at 8192²), stale-cache risk; dominated by A |
| C. Mask over the 5 idle pool threads | ~2.2 ms | Generic | Threads on the hot path; dominated by A |
| D. Two contexts on the one in-order queue, staged async uploads, N+1 submitted before N's output (one sequence on the card at a time) | the whole ~5 ms: +11–13 % net | Hides graph rebuild and uploads too | Three layers, +1.3 GiB VRAM, days; new engine and gate |
| E. Status quo (in force) | 0 | No risk, no gate | ~6–8 % left on the card |

Not an option: padding texts to length buckets for graph reuse — it changes
the shapes, so it risks the bytes (invariant 12). Several texts per decode
(`parallel` > 1) changes the bytes (nemotron-embed.md, 2026-11-07) and the
VeGa wrapper refuses it.
