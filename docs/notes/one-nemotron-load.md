# One Nemotron load for text and figures

*Design, 2026-12-25. The operator's order was typed in München's session and
relayed to the architecture session, verbatim: "Do all the necessary tests to be
able to use vega-nemotron-3-embed-1b-figures for text as well: it is a waste of
space to have 2 models when we can have only one: the text only model shall be
used when no collection using images is in use." Then: "Do it".* This replaces
the cost that docs/notes/figure-embeddings.md D1 accepted: "a second model entry
holds the text weights twice while figures embed".

STATUS (2026-12-25, evening): the operator chose **1 A and 2 A**, typed in the
architecture session: "1 and 2 A. Do it tonight". The selection is BUILT
(app/engines/text_load.py, tests/test_text_load.py). It switches nothing by
itself: V1 holds it on the text-only load until the figures load's run has
passing statements for every space of the encoder, which only the gate run
on that load writes (`hold embedder check <collection> --model …-figures
--query-model …-figures --accept`, per collection, after München's three
measurements below pass). The on-demand context on the figures load (§4 A)
is a model-file change, München's on the operator's word in its session.

AS BUILT:
- `collections.recipe_for` returns `text_load.apply(...)`, so every reader
  names the chosen load. `collections.file_recipe_for` is the file's own
  recipe, for what writes or shows the file's models: a step-sister's held
  file, the effective config's FILES tier, a legacy space's components. A
  chosen load is never written into a file.
- The gate records the run it stated for each load
  (`runs.record_load`, `state/gate-twin/loads.json`, the file `run_check.gate_loads_file()` names); `text_load` holds the
  figures load to the statements of that run.
- The sweep names a collection's figure load only while its Images box is
  ticked (`figures_embed_of`), amending 0801846a: so with no images in use
  the figures load goes, and while it serves text the text-only load goes.
- The selection is read again at most every `TEXT_LOAD_LOOK_S` (30 s, env):
  the longest a switch waits.

## 1. What has to be true first (München, on the node)

The two loads use the same weights (`nemotron-3.5.1-embed-1b-f16.gguf`), the
same backend, ctx and batch 8192, `parallel:1` and mean pooling. The figures
load adds the projector (`mmproj`). It also lacks `context_on_demand` and
`context_canary:true`. So it is a different RUN (the run is defined in
app/hold/runs.py), and its text answers are a new run of every text space of
those weights.

| # | Measurement | What it must show |
|---|---|---|
| 1 | `hold embedder check … --model …-figures --query-model …-figures --remeasure`, without `--accept` | The run passes the gate for the document and query roles. It is **exact**, since bit-exact is the default (invariant 12). |
| 2 | `vega_repro_check` on the figures load over text: 3 loads × 2 orders, window 8192, sweep 512 | It reproduces its own bytes across loads, orders and lengths. |
| 3 | `cross_device_check` at sample 0.002 of gutenberg-nemo, louvre and met's stored text vectors | It is within the space's tolerance of the vectors already stored. If the bytes are identical, say so: then the two runs are one function, byte for byte. |

If any of the three fails, nothing below is built. The status quo stays: the
figures load embeds figures only, under its lease. The failure is recorded here.

## 2. The selection: one function, one load per weights

**S1. `embeddings.text_load(recipe, held) -> model name`.** It is the only place
that decides which load serves a text recipe's document and query sides.
- It returns `figures_model_of(recipe)` when some held, served collection with
  the same server and the same encoder model has a figures side and its Images
  box ticked (`embed_figures`, the operator's 12-24 boxes).
- Otherwise it returns `recipe.model`, the text-only load.
- The figures load is never used for collections of other weights, nor for
  another encoder.
- The decision is per encoder (server, model), not per node.

**S2. Every reader goes through it.** The rule "the effective value shown
anywhere comes from the same resolution function" (invariant 10) applies to:
- the request (`_request_sent` puts the selected name in the body);
- the query path;
- the sweep (`_sweep_unheld_embedders` names only the selected text load, so the
  other one is unloaded once nothing leases it);
- the keeper and the room order (only the selected load is preloaded);
- the gate and its twin (the twin is made from the selected load's config:
  `<model>--gate` or `<model>-figures--gate`, by `gate_twin.ensure`);
- `hold collection show` and the card, which name the load serving text and
  why.

**S3. "In use" means the Images box is ticked, not that figures are waiting.**

| Choice | Pros | Cons |
|---|---|---|
| **A. Box ticked on a held, served collection** (recommended) | Changes only when the operator acts or a collection is held, shelved or retired, so it never flaps. Every switch is a deliberate event. | The projector stays on the card after every figure is embedded. München to read its size. |
| B. Figures still to embed | The projector goes as soon as the last figure is in. | It flips with the work: each flip is a load (seconds) and a change of run. Text stalls on every flip. |
| C. Status quo (two loads) | Nothing to build. | Two copies of the weights while figures embed: the waste the operator named. |

If the operator says nothing, it is A.

**S4. A switch is a change of load, never two loads.** When the selection
changes, the next request names the new load. Requests already in flight finish
on the old one. The sweep then unloads the old one (its own rule, unchanged: a
`vega-` model that no held collection names goes). For the length of one request
both may be resident. That is the only overlap, and it is bounded.

## 3. Validation across the switch (invariant 1)

**Nothing new is needed.** Every answer names its run in its VeGa receipt.
`runs.check` writes a vector only if that run has a passing statement for the
collection's space and role. An unvalidated run is a deferral that starts the
gate at once (03 §3.3). A statement is the space's (`statements_for_space`), so
one gate per (space, run) covers every collection of that space. The gate is per
embedder (`gate_answers`), so the 15 collections of these weights cost the card
one embedder's fingerprints, not fifteen.

**V1. Gated before chosen.** `text_load` returns the figures load only once its
run has a passing statement for both roles of every held space of those weights.
Until then it returns the text-only load, and the card says "the figures load is
being gated for text". So the switch never puts a collection into deferral.

**V2. A failure keeps the status quo for all.** If the figures run fails any
space's gate, every collection of those weights stays on the text-only load. The
figures load is used for figures only, as today, and the card says which space
failed. Choosing per collection would put both loads on the card, which is the
thing the order removes.

**V3. Mixed runs in one collection are by design.** Stored vectors carry no mark
of their run: "any engine may contribute once its RUN passes the calibration
gate". Text vectors from the text-only run and from the figures run sit in one
table, as two peers' vectors do. They are held together by the same tolerance,
which measurement 3 measures here. Queries meet both. A query embedded by either
run is held to the same check before it is used.

**V4. THE FIGURES LOAD'S TEXT IS THE TEXT RUN'S (operator, 2026-12-25, in the
architecture session, verbatim: "Fucking rule 1: the fucking combined embedder
has been made to numerically match the text only embedder, now you fucking
consider the text embeddings like made by the fucking combined embedder").**
RULE 1's amendment of V1 and §1 row 1: the figures load is NOT gated again
for text. The gate of a space on the figures load (by `hold embedder check
--model …-figures`, or by a deferral) first asks the load the space's sixteen
fingerprint texts, one at a time, and again in reverse order (32 short
requests, seconds). When both passes give back, byte for byte, the
`fingerprint` of a passing statement of the text run for that space and role,
the figures load's run is the text run's function on text: its text answers
are held to that statement, and the text run's CPU reference and stored
vectors are its own. Recorded in the collection's `state/gate-same.json`
(`runs.record_same`: the figures run, the text run, the fingerprint, when),
read by `runs.statements_for_space`, so the write check, `text_load` (V1) and
the card admit the figures run by the text run's statement; a sibling of the
space borrows the record as it borrows statements. When the bytes differ the
full gate runs, as before, against the text weights' CPU reference (§5).

| Choice | Pros | Cons |
|---|---|---|
| **Same bytes on the sixteen carry the text run's statement (built)** | 32 short requests per space instead of a gate per space; RULE 1: the bytes are proven the same | The record is node state beside the statements, unsigned; the figures load's reproducibility across its own loads rests on München's measurement 2, not re-measured per space |
| A gate per space on the figures load (as designed before) | Every number measured on the load itself | Recomputes evidence the bytes already prove; the 15 gates |

**V4, amended 2026-12-26 (München's reading on live c720e98).** The one load
serves text-only spaces too (EUR-Lex5, NeuRIS, Normattiva, legi_F, the
`*-nemo-1024` ones), and those declare no figures side, so V4 and §5 did not know
its digest as their text weights': EUR-Lex5's check refused for want of a CPU
reference, and nothing was accepted. The figure loads of a space's text weights
are now the space's own and those of every collection held here whose space has
the same text weights and a figures side (`reference.figure_loads_of`); the
byte comparison and the CPU reference both use that set. A digest no held
collection's figures side explains is taken as given, as before.

Standardised alternative, written down: content-addressed identity (the run as
the digest of what it computes, not of how it is loaded) would make the two
loads one run with no record; it needs VeGa to state a text run without the
projector, an engine change.

## 4. `context_on_demand` and the canary on the figures load

Without `context_on_demand`, the figures load holds its context (the KV cache
and the compute buffers at ctx and ubatch 8192) from load to unload. The text
load gives its context back after each answer (`rage/keep.py`), and the room
counts it at its weights alone (`resident.ON_DEMAND_REST_FLOOR`). The figures
load is counted at its full rest. That idle context could eat the space the
order saves.

The canary (`run_check.canary_failed`) checks a context that is created afresh
on each request. Without on-demand, no context is recreated, so the canary has
nothing to check. Leaving it off then loses nothing, but it also guards nothing.

| Choice | Pros | Cons |
|---|---|---|
| **A. Add `context_on_demand` and `context_canary:true` to the figures load** (recommended, once measured) | The figures load at rest is its weights plus the projector: the saving is real. The text side keeps the guard it has today. | The projector's (mtmd) context under on-demand is unmeasured. It is a model-file change, which is the operator's word in München's session. It is a new run of the figures side, so the figures side is gated again (16 figures × 3 loads; the figure vectors already stored stay valid under their own run). |
| B. Leave the figures load as it is | No change of the figures run. | Its context is held at all times, and the text side loses the canary it has today. |

If the operator says nothing, it is B until A is measured. München's
measurement for A: measurements 1 and 2 again with the two options set, and the
figures gate (`hold embedder check … --figures`) exact with them.

## 5. The `-cpu` twins and the gate files

- **The text `-cpu` twin stays, unchanged.** A CPU reference is keyed on the
  weights and the space's inputs, not on a run (`run_check.no_cpu_reference`).
  The text reference made with `vega-nemotron-3-embed-1b-cpu` is therefore the
  figures run's text reference too. No new reference is needed.

  *Amended 2026-12-25 (München's reading on 5abb22a: the gate of
  gutenberg-nemo on the figures load exited 2, "no CPU reference for the
  document side's weights sha256:18bb3467…").* The line above was wrong as
  built: the key's weights are the weights the RUN STATES, and the figures load
  states the figure load's digest (09 §9.3 `figures_load_weights`: the text
  weights and the projector), not the text weights. So no reference was found.
  The fix is in the one resolution (`app/rage/reference.py` `resolve`): for the
  document and query roles, a run stating the space's own figure-load digest
  is held to the reference of the space's text weights. Why that is the same
  reference, not a weaker one:
  - the digest binds the text weights (it is `H` of them and the projector),
    so the statement proves the text file is the space's;
  - a text input never reaches the projector (the projector encodes image
    chunks only, figure-embeddings.md D4), so the CPU twin's answers on text
    are the text twin's;
  - and it is not assumed: the gate still holds every answer of the run to
    that reference at 0.999 and to its own bytes, so a load whose projector
    did move a text vector fails the gate. München's vectors-sample on the
    figures load re-embedded 1,143 stored text chunks at median cosine
    1.000000, 0 failed.

  | Choice | Pros | Cons |
  |---|---|---|
  | **Hold text runs of the figures load to the text reference (built)** | No CPU hours; one reference per text weights, as the store means it; the gate still measures | One more line in the resolution |
  | A CPU reference under the figure-load digest (`-figures-cpu` over the 512 text items) | No rule | Hours of CPU per space for bytes the text twin already gave; a second copy of one reference under another key |

  The figures ROLE is unchanged: it is keyed on the figure-load digest, as it
  always was.
- **`-figures-cpu` stays** for the figures reference, as it is.
- Both twins are pageable host loads, used only to make a reference once per
  node and never resident at rest. Merging them would save one model file and
  no memory.
- **The gate twins are made, not kept.** `gate_twin.ensure` writes
  `<model>--gate` from the selected load's config, then stops it. Under the
  selection, the twin is `…-figures--gate` while the figures load serves text.
- **No file is deleted.** The text-only load stays declared: it is the load
  when no figures collection is in use.

## 6. Tests, when built

- `text_load`:
  - none with figures → the text load;
  - one with the box ticked → the figures load;
  - the box unticked, or the collection shelved or retired → the text load;
  - another encoder is never affected;
  - not yet gated → the text load, and the reason given;
  - a failed space → the text load for every collection of those weights.
- The sweep names only the selected load and unloads the other; a lease still
  keeps a load.
- The keeper and the room order preload only the selected load.
- The request body, the query path, the gate twin and `collection show` all
  name what `text_load` returns: one function, by test over the readers' table.

The commit names the node's numbers: the projector's MiB at rest, and the card's
MiB at rest before and after.
