# Context on demand with a multimodal projector

STATUS (2026-12-26): BUILT AND CPU-TESTED, engine 0069 / llama.cpp 1064 (the
numbers 0068 / 1063 this note first named were already E1's tekken split, which
is inside the live engine `b0e3c81ba3cd`; 0069 goes after it). The operator
chose "Engine work", typed in the architecture session, after München's reading
that option 2A (one-nemotron-load.md §4 A) cannot load. The card build, the swap
and its gates are München's on the operator's word in its session.

## 1. What failed

At 06:38Z München added `context_on_demand` and `context_canary:true` to
`vega-nemotron-3-embed-1b-figures.yaml`. The engine refused every load:

> load_model: --context-on-demand does not support speculative decoding or a
> multimodal projector yet

That refusal is ours: inner patch 1011 (engine 0008, server-context.cpp
`load_model`). Its comment says "their contexts are bound to the one of the
model, see destroy()". Since the figures load serves all Nemotron text
(one-nemotron-load.md), Nemotron had no encoder until München's revert at
07:16Z. Everything deferred; nothing was written wrong.

So the one Nemotron load holds its 8192-token context (KV cache and compute
buffers) at rest. The text-only load did not: it gave the context back
between requests.

## 2. What is bound to the context: read in the tree, not assumed

Read in `q/pipeline/src/llama.cpp` (7c02357 with every inner patch through
1062) and in `localai/` (238b1cbd with the series through 0067):

| Object | Bound to | Under on-demand |
|---|---|---|
| `mctx`, made by `mtmd_init_from_file(mmproj, model_tgt, …)` | the MODEL (`llama_model`) and its own clip context. No `llama_context` | survives a release, as the weights do |
| `slot.mctx`, the per-slot `mtmd::batch` | `mctx` | unchanged |
| image chunk decode (`process_mtmd_chunk` → `mtmd_helper_decode_image_chunk(mctx, slot.ctx_tgt, …)`) | the context passed AT THE CALL | `slot.ctx_tgt` is re-set by `context_acquire` before any task runs |
| a slot's cached prompt, its image chunks included | the KV cache | cleared by `context_release`, as for text |
| `slot.tts.ctx.init(ctx_tgt, mctx)`, made at load | the LOAD's context | **stale after a release**: the one real binding |
| `server_realtime_slot(ctx_tgt, …)`, per request | the context at that request | made after the acquire |
| grpc-server `Embedding`'s Images (engine 0060) | `ctx_server.impl->mctx` only | unchanged |
| speculative draft context `ctx_dft` | the target context's life | stays refused (out of scope) |

So the projector is not bound to the context. Only the audio generation
(TTS) slot state is, and Nemotron has none.

## 3. The change

Inner patch 1064 (engine 0069), `load_model`:

- `--context-on-demand` with a projector is no longer refused.
- It is still refused with speculative decoding.
- It is refused with a projector that GENERATES audio (`has_cap_tts()`),
  because its slot state is made from the load's context. The message says
  which of the two it was.
- Nothing else changes. The canary is recorded on text, as before: the
  projector's clip context is never re-created, so what a new context can get
  wrong is the llama context, and the text canary is held to that.

The projector's own compute buffers (clip) stay resident. Freeing them too is
the next saving, not this one: it needs clip's allocator to give its buffers
back and make them again, which is a larger change upstream. It is written
here so it can be measured first: München reads the rest size of the figures
load with this patch, and the projector's share of it.

Standardised alternative: upstream llama.cpp's `--sleep-idle-seconds` frees
the whole model, projector included, and reloads it. That costs a full load
per wake, where on-demand costs one context creation (measured 2026-11-22: a
few ms on bge-m3). Upstream has no on-demand context; 1011 is offered as its
PR, and this change goes with it.

## 4. Tests (CPU, before any card)

`tools/server/tests/unit/test_context_on_demand.py`, with the server tests' own
small vision preset (`tinygemma3` and its projector; the PNG is made in the
test):

1. it loads with `--context-on-demand` and `--mmproj`, and the context is freed
   after each request (`keep_context_ms` 0);
2. an image embedding and a text embedding over three rounds, six contexts
   created, are the same bytes each round, and the bytes of a server without
   the option (the space must not move);
3. a projector that generates audio (`tinylfm3omni`) is still refused at start.

Measured 2026-12-26 on the CPU (llama.cpp 7c02357 + inner patches through 1062,
plus 1064, Release): the on-demand file 23 passed (21 before, 2 new), the vision
file 32 passed with the option off. The speculative refusal is unchanged code.

## 5. On the card (München, on the operator's word in its session)

1. Build the engine with the series through 0069. Swap it in (a deploy).
2. The model file change of 2A, again: `context_on_demand`,
   `context_canary:true` on the figures load (a model file change).
3. The gates:
   - its figures side, `hold embedder check … --figures`, exact (bit-exact is
     the default, invariant 12);
   - its text, by the V4 byte path (one-nemotron-load.md): 32 short requests
     per space. A space whose bytes differ gets a full gate.
4. Read the rest size of the figures load, against today's.

A new engine is a new run, so the text sides of every Nemotron space are held
to their statements again by step 3. Until they pass, text stays on the
text-only load, by V1.
