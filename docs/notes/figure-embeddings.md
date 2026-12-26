# Figure embeddings — images in a collection's own space (2026-12-13)

*DESIGN, building.* The operator, 2026-12-13, verbatim: "If the image
embedding work without changing the text embedding: 1. use the new embedder as
the default. 2. adapt VeGa to certify the image embedding. 3. Add the image
embedding to each collection holding images. The (described) collections stay
as they are (they do not hold images, but their descriptions). Gutenberg,
Wikipedia, The Met, The Louvre, and even the legal collections, if they hold
images they get them embedded." Then: "Run unattended".

**The condition** is measured by #93 (`tools/measure/embed_image_transplant.py`,
München): the live text model file with Nemotron-3.5-Embed-1B's image encoder
(its `mmproj`) beside it. Text vectors are the live ones by construction: a text
input never touches the projector, and the text file is the one in service. What
#93 measures is the IMAGES: how close the transplant's image vectors are to 3.5
whole, whether both reproduce their bytes, and whether a caption finds its image.
Nothing below is switched on before #93 passes; the code and the spec are built
meanwhile, and stay unused if it fails.

## 1. What exists (inventories of 2026-12-13)

| collection | image bytes in its records? | count | caption |
|---|---|---|---|
| gutenberg (with plates, record line 2) | yes, `figures` from the EPUBs | 739,771 plates, 47.8 GB | `alt`, 53 %, as `[Illustration: …]` in the text |
| EUR-Lex5 (parser 6, line 3) | yes, Formex TIFF/JPEG/PNG/GIF and page scans | 335,166 (+ 4,711 scans) | none from Formex |
| met (line 3) | yes, every image of an object | ~517k originals + ~262k small | none |
| louvre (line 3) | yes, admitted pictures, origin-only | ~520k objects, about 1.9 pictures each (demo: 1,329 pictures in 710 notices; corrected 2026-12-24, figures-embed-stage.md §7) | none |
| wikipedia | **no**: wikitext names Commons files (`extra.images`) | — | — |
| neuris | parser ≤ 5: inside the manifestation zips, listed in `extra.members` only; parser 6 (step 8): `figures` where the text places an `<img>` | owed from the node | `alt`, where written |
| legi, normattiva | no (dropped by JORF's open data; annexes not read) | — | — |
| met-described, louvre-described | step-sisters: descriptions, **stay as they are** | — | — |

A record's `figures` entry is `{hash, media_type, bytes, seq, carried}` (09 §9.5);
the bytes rest in `figures/<slice>/<NNNNN>.fig.zst` (09 §9.16, app/hold/figures.py).
The describer already fixes how a figure becomes model input, byte for byte:
`step_of.method.input` `{max_side, format, resizer}` (09 §9.3, app/hold/describer.py
`prepare`). VeGa today carries text and pairs only (app/vega/tag.py); the wrapper
does not touch `PredictOptions.Images`; only `calibration/text.jsonl` exists.

## 2. Decisions (run unattended: taken here, each with its reason)

**D1 — the figures side of a space.** The space block gains `figures` (Codex
version 16), beside `query`:
`{projector: "sha256:…", engine, input: {max_side, format, resizer},
calibration: {set, vectors}}` (the image set and the figure reference, D5).
A figure is embedded by the LOAD of `space.encoder`'s weights with the projector
(09 §9.3: a second file is `${WEIGHTS:MMProj}`, so the load's digest is
`H({"${WEIGHTS}": space.encoder.weights, "${WEIGHTS:MMProj}": projector})`),
prefixed with `space.document.instruction`. Inside `space_id` WHERE DECLARED:
a space without figures hashes as it always did, so no held collection moves.
- pros: one collection, one space (invariant 1) — a text query and a figure meet
  by cosine in the same function; the text side is untouched by construction.
- cons: a collection that adds figures gets a new `space_id`, so it is re-created
  (D7); a second model entry holds the text weights twice while figures embed.
  *Amended 2026-12-25* (the operator, through München: "it is a waste of space to have 2
  models"): one load serves both while a figures collection is in use
  (docs/notes/one-nemotron-load.md).
- rejected: a second space per collection (breaks invariant 1); a `modality =
  "image"` collection of its own (an image would be split from its record).

**D2 — the unit.** One vector per carried figure of a record, id
`<uid>:f<seq>` (`seq` the figure's own), its input the figure prepared by the
describer's rule (`prepare`, unchanged) at `figures.input`, sent as
`document.instruction` + the image. No caption in the input: three of the four
collections have none, the fourth's is already in its text, and one form keeps
the function the same everywhere. A figure that is not carried on this node is
not embedded here (a slice a node may hold or not, embed or not: invariant 11).

*Amended 2026-12-24* (the operator: "The met and the louvre collection types: when images are
embedded only the main one is. Delete the embeddings of the other ones."): a plugin that declares
`FIGURES_EMBEDDED = "main"` (the Met, the Louvre; `figure_embed.main_only`) embeds one figure per
record, its MAIN picture: the record's first figure that is not a smaller rendition of another (the
Met's primaryImage where it served one, the Louvre's picture of lowest `position`), where this node
carries it, never another in its place. Every picture stays held and shown (invariant 11); only
the embedding chooses. The rule is in the part cursor's rule identity, so the first pass under it
reads every part. A held vector of another picture is counted and kept, never dropped as stale: a
deletion is the operator's with its size (CLAUDE.md RULE 1), so `hold figures drop-left-out <name>
ROWS` deletes them only when ROWS is the count it finds over every part at that moment, and prints
their size; without ROWS it only counts. *Amended 2026-12-26 (the operator, through München: the
deletion tied to the embedding pass "is fucking wrong").* It was `hold figures embed --drop-left-out`,
which dropped part by part inside the pass: the Met's was refused by its embed setting ("embed is
off") before any drop, and the Louvre's, stopped once its pass began embedding, dropped only the
parts it had reached — after a line saying "dropped as confirmed". The verb asks no encoder, reads
no embed setting or Images box and starts no pass; it holds the figures lease while it counts and
drops, a commit of `DROP_LEFT_OUT_BATCH` rows at a time, a stop finishing the one it is in. The Louvre held 36,635 vectors for 15,244 records before it.

**D3 — where the vectors rest.** A second LanceDB table, `figures`, beside
`chunks` in the space's database: `id`, `book_id` (the uid), `seq`, `figure`
(its hash), `vector`. Separate so the figure leg is its own ranked list
(invariant 4) and the text table's schema and rows stay byte-identical.

**D4 — VeGa.** A third tag form, `image`: the tag carries the PNG's base64 and
its SHA-256; the input digest is the tag's as today (the base64 excluded, its
SHA-256 included). The wrapper checks the bytes against the SHA-256, forwards the
prefix in `Embeddings` and the PNG in `Images`, and issues the receipt as for
text. LocalAI is untouched: the tag travels in the string it already carries.
The engine's `Embedding` handler learns `Images` (series patch 0060): the
images follow the text, each where a media marker the ENGINE places stands
(llama.cpp's marker is random per process, so no text can carry one), as
llama-server's `/embeddings` reads an OpenAI content array `[text, image]`. Message sizes: 50 MB
both hops, a 1,120-px PNG a few MB.

**D5 — the gate for figures.** The calibration gate runs on a figure set as on
text (invariant 12, 03 §3.3): sixteen fingerprint figures by size rank, single
and reversed passes, three fresh loads, the stored CPU reference at 0.999, exact
by default. The set: `calibration/image.jsonl` + `calibration/image/<sha256>.<ext>`,
32 public-domain plates of eight illustrated Gutenberg books across sizes and
kinds (line art, halftone, colour, maps, 18 px to over 1,120 px), kept
byte-exact as published and prepared by `figures.input` at every use, so one
set serves 1,120 and 560 alike (09 §9.12 "The figure set").
One statement per role, as text: `figures` beside `document` and `query`.

**D6 — searching figures.** A figure leg: the query's vector (unchanged) against
the `figures` table, each hit mapped to its record; fused with the other legs by
RRF (invariant 4: the same question, its own list). The reranker reads a figure
hit as its record's title line over the figure's `[Illustration]` caption where
the text has one, else the record's first chunk. The hit shows the figure that
matched (app/ask/preview.py). The leg is OFF by default until measured on the
judged sets (gutenberg 490, the Met's) against the same search without it.

**D7 — the four collections.** gutenberg (with plates), EUR-Lex5, met, louvre:
each re-created with the figures side, its text vectors CARRIED (RULE 1:
identical bytes; hold/carry.py's A1 extended to "differs only by a declared
figures side", A1m — A1f is the query instruction's), then only figures embedded. Not wikipedia (no bytes held;
Commons is a separate acquisition), not legi or normattiva (none held). NeuRIS
holds images inside its zips without naming them: making its records carry them
is a parser bump of its own (invariant 11 says we should anyway), done after —
parser 6, step 8, built 2026-12-13.

**D8 — the default.** `default_space.SPACE` stays byte-identical for plugins
whose records carry no figures; for one that carries figures, `hold collection
new` adds the figures side with the platform's projector (RULE 2: nothing to
type). The figure model entry is the live text file plus the projector, the same
env (invariant 12, `GGML_SYCL_ENABLE_DNN=0`), `parallel:1`, loaded by the figure
stage only; a query never needs it.

**D9 — the size: `max_side` 1,120** (decided 2026-12-13 on #96, run
unattended; the operator can change it before the first figure run). Measured on
the B70, our engine, the 42 illustrations (docs/notes/nemotron-embed.md "Our
engine on the card"):

| `max_side` | pros | cons |
|---|---|---|
| **1,120** (chosen) | the projector's own preprocessing size; keeps the detail of large paintings and plates (the Met, the Louvre, scanned pages) that 560 discards for good; R@1 0.500, MRR 0.611 | median 156 ms (+13 %), p90 432 ms (2.8×): about 1–1.5 card-days more over ~2.1 M figures (the mean was not reported) |
| 560 | median 138 ms, p90 153 ms | below the projector's size; R@1 0.476, MRR 0.593; and fixed for the collection's life — `input` is inside `space_id`, so raising it later re-creates the collection and re-embeds every figure |

The quality gap on the 42 is one query (noise); the 42 are book illustrations,
mostly small, and do not test what 560 loses on the large images. The extra cost
is paid once, on the card; the loss would be permanent.

**D10 — the input is the image embedder's own** (operator, 2026-12-15,
relayed verbatim by München: "Match the model: bicubic at 1120, tell
Architecture and make is permanent: an image embedder must carry these
information so that a collection using it adopts the optimal setting
automatically. If the original image is smaller it shall not be upscaled since
no new details can be generated, only embedding time will increase"). The size
measurement on 100 pictures was cancelled by the operator; D9's 1,120 stands.

- WHAT THE ENGINE DOES (llama.cpp `7c02357`, `mtmd_image_preprocessor_longest_edge`,
  Nemotron 3.5.1's projector `PROJECTOR_TYPE_PIXTRAL`: `preproc_image_size`
  1,120, patch 14, spatial merge 2): if the longer side L > 1,120, r = L/1,120
  and each side is ⌊side/r⌋; each side is then rounded UP to a multiple of 28;
  the resample is BICUBIC (`resize_pillow`, Pillow-compatible); a figure
  already at its target size is COPIED, not resampled.
- WHAT LOUISE DOES: exactly that, with Pillow (`describer.fitted`,
  `prepare(..., filter="bicubic", grid=28)`). MEASURED (scratchpad harness, the
  engine's `resize_pillow` extracted verbatim against Pillow 12.3.0, the pinned
  one): 88 resizes, the figure set's 32 plates and 12 noise images from 5×300
  to 8192×5461, BICUBIC and LANCZOS, 0 bytes differ. So the figure is resampled
  ONCE, by us, the engine copies it, and `input_sha256` covers the pixels the
  model sees. Our Python transcription of the engine's arithmetic agrees on
  10,000 random shapes (tests/hold/test_figure_input.py).
- NEVER ENLARGED, but for the grid: a figure under 1,120 keeps its size,
  rounded up to the next multiple of 28 (at most 27 pixels a side) — the
  enlargement the engine itself makes to anything it is sent; nothing else.
- CARRIED BY THE EMBEDDER, keyed on the projector's digest
  (app/hold/image_embedders.py `NEMOTRON_351`: max_side 1,120, bicubic, grid
  28). `hold collection new`/`create` write it into the Codex where the
  recipe states no `input` (`template.figure_input`, RULE 2); the figure
  reference is built through the same function. The model entry gains no
  field and must NOT set `image_min_tokens`/`image_max_tokens` (the engine's
  defaults are the rule above). Readings (`step_of.method.input`) are
  unchanged: LANCZOS, no grid.
- STANDARD, WRITTEN DOWN: the GGUF projector states these values itself
  (`clip.vision.preproc_image_size`, `patch_size`, `spatial_merge_size`,
  `clip.projector_type`); reading them from the file pays once a second image
  embedder is served. Until then one entry, checked by test.
- Codex 16 amended in place (09 §9.3 `figures`: `resizer` admits `bicubic`,
  optional `grid`): no Codex with `figures` had been written (RULE 1).

## 3. Spec amendments (written when each part lands)

02 §2.4 (the figures side, A1m); 03 §3.3 (the figure gate); 05 (the figure
leg, its reranker text, the hit's figure); 06 §6.6 (the default with figures);
07 (`hold figures embed`, the stage); 09 §9.3 (`space.figures`, `space_id`),
§9.6 (the `figures` table), §9.12 (the image set, the `figures` role),
VEGA tag form `image` (09's tag section).

## 4. Build order

1. Codex `space.figures` + `space_id` + validation (version 16). Tests.
2. VeGa `image` tag form: client, wrapper (check, forward, receipt). Tests.
3. Engine: `Embedding` with `Images` (series patch), CPU-built and smoke-tested.
4. The figure gate: the image set, the CPU reference, the statement. Tests.
5. The figure stage: prepare, embed, write the `figures` table, idempotent per
   record (delete-then-insert by `<uid>:f*`), resumable. Tests.
6. The figure leg in ask, off by default; measured on the judged sets.
7. carry A1m; the four re-creations and their figure runs (München, the node).
8. NeuRIS' figures (parser bump).

## 5. Open, measured not assumed

- ~~#93: transplant against 3.5 whole~~ MEASURED 2026-12-13 (München, the B70,
  docs/notes/nemotron-embed.md "The transplant on the card"): image cosine to 3.5
  whole ≥ 0.9999991, own bytes, caption→image R@1 0.500 / MRR 0.611 on 42
  illustrations under both, ~0.15 s an image (median, 1,120 px). The projector is
  `sha256:646fcaf1…dd723` (827.7 MB), the platform's for D8 until 2026-12-14;
  since then its renamed twin, Nemotron 3.5.1's `sha256:4f0eace1…a34bf` (the
  same tensors byte for byte; §6, 2026-12-14).
- Parity of our image vectors with NVIDIA's own code (transformers, CPU).
- ~~Time per figure at 560 px; our engine's 0060 path on the card~~ MEASURED
  2026-12-13 (#96): D9.
- The figure leg's effect on the judged sets (it must not cost text queries).

## 6. Built

- 2026-12-13, step 1: `space.figures`, Codex 16 (app/hold/codex.py `Figures`,
  `figures_load_weights`, `_validate_figures`; tests/hold/test_codex_figures.py).
  Amended: 09 §9.3 (`version`, `figures`, `space_id`), §9.18; 02 §2.4. The
  Louvre's case is covered: 16 carries `license.origin_only` where declared.
- 2026-12-13, step 2: VeGa's `image` form (app/vega/tag.py `Image`, client
  batching under a 40 MiB bound, deploy/vega/vega_wrapper.py: a load with
  `${WEIGHTS:MMProj}` embeds it, the PNG checked against its SHA-256 and
  forwarded as `Images`; media beside a tag refused). Tests:
  tests/vega/test_tag_image.py, four in tests/vega/test_wrapper_grpc.py.
  Amended: 09 §9.12 (the form, its input digest), §9.18.
- 2026-12-13, step 3: the engine's `Embedding` with `Images`, staged as
  `v520/engine/0060` in `staged/engine-520-figures.series` (the live engine
  plus 0060, `sycl_f16-35b2f17b5952`; tests/test_localai_v520_figures.py).
  Built on the CPU from the live tree (llama.cpp `7c02357` + the 80 inner
  patches): with SmolVLM-256M and its projector, three PNGs after
  `"passage: "`, every vector byte-identical to llama-server's `/embeddings`
  on the same build and files, and to a repeat; token ids, a pair, no
  projector and an unreadable image refused. On the card (#96, München): built
  in 531 s; with the live text file + 3.5's projector, the 42 illustrations
  byte-identical to llama-server's and the figure set's 32 own bytes, across a
  restart. **Live since 2026-12-14 06:04:28Z** (the operator's yes in München's
  session): the VeGa wrapper's `backend` names
  `louise-sycl-f16-llama-cpp-35b2f17b5952-stack-7c301a7ba437`. No YAML or env
  changed. Gates, `hold embedder check` once per embedder, all PASS exact:
  - bge-m3 (wikipedia): CPU worst 0.999930;
  - nemotron (wikidata): CPU worst 0.999997;
  - qwen3-4b (gutenberg), document and query: CPU worst 0.991345;
  - medcpt-query (pubmed), document and query: CPU worst 0.999947.
  Every text fingerprint equals its `2e4a80` statement's (gutenberg
  `fe9ce5d0…`, wikipedia `e2e05bec…`), as 0060 runs no new code without
  Images. `2e4a80fb0fc3` stays installed: the chat, rerank, translate, TTS and
  parakeet YAMLs name it directly.
- 2026-12-13, step 4a: the figure set, `calibration/image.jsonl` + 32 plates
  (2.1 MB, `sha256:2922d3dd…b69fa`), drawn by `tools/build_image_calibration_set.py`
  from the illustrated epubs of 944, 3176, 28885, 30000, 41140, 59715, 60047,
  72830 (four ranks by pixel count each; `calibration/image.sources.json`);
  app/hold/calibration.py `load_images`/`verify_images`; tests/hold/
  test_calibration_images.py (every figure through `prepare` at 1,120 and 560).
  Amended: 09 §9.12 "The figure set". Limit: one plate past 1,120 px.
- 2026-12-13, step 4b: the figure reference. `create` embeds the figure set
  prepared by `figures.input` (the stage's own `describer.prepare`; another
  Pillow than the Codex's `resizer` is refused) with the figure run
  (`embed_figures`), writes `space.figures.calibration.vectors`, and the member
  carries `figure_vectors` [32, dim] with `figures_set/engine/weights`; the
  signature is body version 4 with `figures`. A recipe's `[space.figures]` names
  projector, engine, input (`max_side`) and the set; the resizer is the
  platform's. A space without figures: member and body byte-identical. Fixed on
  the way: `hold embedder calibrate`'s set lookup read `image.jsonl` as a text
  set. Tests: tests/hold/test_calibration_figures.py (10). Amended: 09 §9.12
  (`figure_vectors`, its headers, body 4), §9.18.
- 2026-12-13, step 4c: the gate's `figures` role (app/hold/embedder.py
  `ROLES`, `gate_set`, `figure_items`; `run_gate` over the set's own size):
  the 32 prepared by `figures.input` as `vtag.Image(text="")`, the client
  prefixing `document.instruction` (`embeddings._documents` now takes a
  figure); quorum 16 of 32; fingerprint by pixels (`calibration.item_size`);
  batches carry the largest figures; fresh loads sweep no prefixes; benchmark
  tokens estimated as 28-px squares. Statements `figures-<run>.json`, `set` the
  figure set (runs.py `ROLES`, `carrier`). Tests: tests/hold/test_gate_figures.py
  (9). Amended: 03 §3.3, 09 §9.12 (fingerprint, `role`). Not yet: the figure
  model entry and recipe (`figures_model`), `hold embedder check` and the
  worker asking the figure run, the CPU figure reference — with step 5.
- 2026-12-13, step 5: the figure stage, `louise hold figures embed <c>`
  (app/hold/figure_embed.py `build`, app/store/figure_vectors.py). Every carried
  figure a record names (renditions once, by sha256) is read from its part's
  figures container, prepared by `figures.input` on the parse threads (the
  node profile's cores), embedded by the figure load and written to the
  `figures` table beside `chunks` (`<uid>:f<seq>`, delete-then-insert on the
  id, every 256 figures and at a stop, each batch only after
  `run_check.guard(role="figures")`). Each row names the chunk that places it
  (its marker's, by app/ask/figures.py's rule, else the record's first): the
  ask leg's hit is that chunk, one text-index lookup. One read of the held
  ids per pass: a figure held at its sha256 for the same record is not asked
  again (nor its record cut again), a changed one replaced, one no record
  names dropped, and one whose record changed but whose bytes did not is
  MOVED (placed again, its vector kept: RULE 1); one that does not decode
  goes to `state/figure-faults.json` and is skipped until its bytes change.
  After a pass that wrote, the vector layer compacts the table and, from
  100,000 rows, trains its IVF index again (`vector_index.compact_table`). With it: `[encoder] figures_model` (default
  `<embed_model>-figures`, `embeddings.figures_side`); the figures role in
  `hold embedder check` and `cpu-reference` (twin `<figures_model>-cpu`, key
  with the figure load's weights and `figures.input`, a text key unchanged).
  Tests: tests/hold/test_figure_embed.py (26). Amended: 07 §7.3 (the command,
  `check`/`cpu-reference`), §7.7 (its unit), §7.8 (`figures_model`); 09 §9.6
  (the `figures` table, a rest form; bundles do not carry figure vectors).
  Not yet: the worker's stage (scheduling.md's checklist first; until then the
  command runs under `deploy/supervise-pass.sh`). Needed on the node, the
  operator's word to München: the `-figures` and `-figures-cpu` model entries
  (the live text GGUF + projector `646fcaf1…`, the same env, `parallel:1`;
  since 2026-12-14 Nemotron 3.5.1's two files, below).
- 2026-12-13, step 6: the figure leg (app/ask/retrieval.py `FIGURE_LEG`,
  `_figure_leg`; OFF). The vector leg keeps its query vector and the figure
  leg asks the `figures` table with it (IVF where built, `vector_index.
  query_table`), deep enough for its records (app/format/leg_depth.py); each hit is
  the row's placing chunk read from the text index in one lookup
  (`fts.chunk_rows_by_id`), restricted as every leg (book ids, version
  window, languages), fused by RRF as a fourth leg, last in the tie order.
  The record says the picture that found it (`matched_figure`, with its
  figure URL; never for a red class) and `legs.figure` only where the leg
  ran; the Ask page draws it as this node's view, linked to the file
  (app/surfaces/web.py `_attach_figures`, app/templates/_ask_results.html). With the
  leg off a search is byte for byte what it was (tests). Tests:
  tests/test_figure_leg.py (9), two in tests/test_ask_page_figures.py.
  Amended: 05 §5.1, §5.3. Open: its measurement on the judged sets (needs a
  collection with figures, step 7) and the reranker's reading of a figure
  hit (today the placing chunk with the record's title line above it, as
  any chunk).
- 2026-12-18: A1m HELD THE OTHER WAY TOO. `space_differences` never named
  the figures side — which is what let a side be added — and nothing else in
  `carry` asked about it, so `dev carry` by hand into a target with another
  projector, or with none, moved `lance/` whole, the `figures` rows with it
  (shown by a test on the code before the fix: it carried). Only a
  re-creation refused (`recreate.differences`). Now one function,
  `carry.figures_side_lost`, asked by both; a carry that takes the table
  refuses a side changed or removed, before anything moves. Found by moving
  every field of the Codex in turn and seeing which comparison notices
  (docs/notes/architecture-layout.md, stage 2). No collection on the node
  was carried that way: the four re-creations added their side. Tests: one
  in tests/hold/test_codex_figures.py, three in tests/hold/test_carry.py.
  Amended: 02 §2.4 (A1m).
- 2026-12-18: THE FIGURE REFERENCE IS INHERITED WITH THE TEXT ONE.
  `collection._same_reference` compares the text reference (the engine, the
  weights, the set, both hashes, the envelope) and `carry_calibration` took
  the member of the first source that had it: for a sister derived with
  `--space-from` a collection that embeds figures, her own sister's — no
  `figure_vectors` tensor, though her Codex pins its hash (shown by a test on
  the code before the fix). The text hashes were read back after the copy and
  the figure one was not. Now the source that holds her figure reference is
  taken first and the tensor read back (`calibration.read_figure_vectors`);
  where no source holds it, refused in words at the derive. Tests: two in
  tests/hold/test_calibration_figures.py.
- 2026-12-13, step 7 (code part): A1m. `space_differences` never named the
  figures side, so a carry into the same space with figures already finds
  no difference; `Codex.admitted_spaces` now admits the space without its
  figures (and, with a query instruction, without either), so the text
  bundles cross with the table as A1f's did. Tests: two in
  tests/hold/test_codex_figures.py. Amended: 02 §2.4 (A1m). The re-creations
  themselves wait for the node: the figure model entries
  (`<embed_model>-figures`, its `-cpu` twin) and engine 35b2f17b5952 live
  need the operator's word in München's session.
- 2026-12-13, step 7 (create): `create` could not make a figures space at
  all — `create_from` passed no figure run, so `create_from_recipe` refused
  every recipe with `[space.figures]` ("Name the figure run"). Now
  (app/surfaces/louise.py `_embed_figures_for_recipe`) the figure set is embedded by
  the figure load (`<embed_model>-figures`, `embeddings.figures_side`) and a
  VeGa endpoint's runs are held to `space.figures.engine` and the figure
  load's weights (text file + projector) before anything is written, as the
  text reference's are (G5; `check_reference_runs(figures=True)`). `new`
  reads that engine from the node's figure load where the recipe states none
  (`_figures_engine`, as `_default_engine` reads the text side's; refused
  where the load runs other files), so a recipe's `[space.figures]` names
  projector, size and set only. `--space-from` a figures space re-embeds its
  figure reference. Tests: tests/hold/test_create_figures_run.py (6).
- 2026-12-13, step 8: NeuRIS parser 6 (app/plugins/neuris/source.py
  `place_plates`, ldml.py `figure_token`). Each `<akn:img>` of the act, its
  other main texts and its annexes leaves RAGE's marker where it stands
  (`[Illustration]`, `[Illustration: <alt>]`) and one `figures` entry: the zip
  member its `src` names (the portal's URL, by its last segment), hashed from
  the bytes `fetch` read and `origin_hash` covered (`plates.Members`, new in
  app/rage/figures.py: a unit already in memory), never re-read. An image the
  text places that the zip lacks is `origin_gaps` "absent" and an Issue
  (`image-missing`); an image member no text places is "unplaced" (the
  fixture's `bild_1.png` beside the placed `bild_1.jpg`; RAGE's rule, operator
  2026-11-28). The container pass reads the plates from the zip in place
  (`iter_figures`, `plates.Unit`); an image member is never normalized, so its
  bytes are the origin's. Parser 5 kept (`NeurisSourceV5`) for the held
  collection's Codex: its records and every article without an image are
  byte-identical under 6 (test), so its re-creation on 6 carries their
  vectors. The recipe (docs/notes/neuris-recipe.toml): `record_line = 3`,
  "figures" in the checks, `[space.figures]` outside the shared legal block
  (the text space stays legi's and EUR-Lex's; A1m admits it, test). D8's
  default: `default_space.FIGURES` (projector, 1,120 px, the figure set) and
  `is_default` accepting a space with exactly that side, its engine aside.
  Tests: tests/test_neuris_figures.py (11), one in tests/hold/
  test_default_space.py; the token's separator is a private-use character
  (U+E002), not EUR-Lex's U+001E, which XML cannot carry through akn.py's
  re-serialized tree. On the node (München, 2026-12-13, central directories
  read): 446 of 5,679 zips hold image members, 2,518 jpg (in 441) and 39 gif
  (in 6); no png, svg, tif, bmp or webp, so every one decodes (no fault). `hold collection new` giving the figures side by
  itself (D8's 06 §6.6 amendment): built 2026-12-15 — `default_space.apply` adds `FIGURES` where the recipe's
  `record_line` ≥ 2 and says so in its line; a recipe stating its own [space] is untouched. Neither museum recipe states
  one (the Met's dropped its block 2026-12-15, byte for byte the default), so both take the figures
  side with no change (tests/hold/test_default_space.py, the museum recipes); its engine is the node's
  figure load (`louise._figures_engine`).
- 2026-12-14, Nemotron 3.5.1 (operator: "call it 3.5.1 because that is what it
  is, a bug fix of the 3.5"; "Rename inside, change the embedder under rule 1").
  The live text GGUF and the projector renamed inside by tools/gguf_rename.py
  (descriptive `general.*` keys only; every tensor's name, shape, type, offset
  and data byte for byte, read back before the file is kept), on the node by
  München in the operator's window:
  - text `nemotron-3.5.1-embed-1b-f16.gguf`
    `sha256:4674136052a25acb2e9aeaf6f6deaeefe9a5504224f696fba56aacd404c38bce`
    (was 09596ced…): name "Nemotron 3.5.1 Embed 1B", version 3.5.1, base models
    Nemotron 3 Embed 1B and Nemotron 3.5 Embed 1B (Ministral's left);
  - projector `nemotron-3.5.1-embed-1b-mmproj-f16.gguf`
    `sha256:4f0eace17a7ad68f10dfd65970ded4980a02a3f8f3ef715186e374ba049a34bf`
    (was 646fcaf1…): the same name and version, base model Nemotron 3.5 Embed 1B.
  The weights digest is the file's bytes (09 §9.3), so both moved; the held
  Nemotron collections take the new one in place, vectors carried
  (`hold collection refit-weights`, app/hold/reweigh.py, RULE 1). The creation
  default (app/hold/default_space.py, both sides) and the Nemotron recipes
  (eurlex, eurlex5, legi, met, neuris) name the new files, so a collection made
  or re-created now is in the refit space.
- 2026-12-15, D10: the image embedder's own input (app/hold/image_embedders.py,
  `describer.fitted`/`prepare_by_rule`, `template.figure_input`; Codex 16's
  `figures.input` admits `bicubic` and `grid`). Tests:
  tests/hold/test_figure_input.py (31), one in
  tests/hold/test_calibration_figures.py. Amended: 09 §9.3 `figures`.
- 2026-12-15, the figure CPU twin (München's step 3). Three findings:
  (1) The CPU engine (`louise-cpu-llama-cpp-ea2417d91dcc`, 2026-11-06)
  predates v520/engine/0060. Handed Images, it would embed the instruction
  and the media marker alone: one vector for every figure, reproducibly. So
  `cpu-reference` would have KEPT 32 copies of "passage: " as the figures
  reference. Guard: `calibration.ignored_inputs` (different inputs all
  answered by one vector, byte for byte) refuses in `cpu_reference.obtain`
  (`InputsIgnored`, handled as `NotReproducible`: nothing kept, exit 1), in
  `build_figure_member` (create) and in the gate. The CPU twin of
  bec12474de55, with the figures series, is the operator's A/B/C.
  (2) The CPU reference journal's `_digest` took only JSON, so the figures
  role raised TypeError on its first window. A figure is now digested as
  its text and its PNG's sha256.
  (3) The `-figures` entry cannot keep `context_on_demand` (llama.cpp:
  "--context-on-demand does not support speculative decoding or a
  multimodal projector yet"). München removed it from that entry only. The
  gate reads the option from the run (`embedder.on_demand`), so the figure
  run is gated without fresh contexts (statement version 5), and the keeper
  counts the figure load with its context. Tests:
  tests/hold/test_ignored_inputs.py (7).
- 2026-12-25: THE READER CHOOSES TEXT, IMAGES OR BOTH (the operator: "the
  search for text, images or both above the quality/speed switch box";
  docs/notes/text-image-search.md). `search_in` on every door (the Ask page,
  `/api/search`, `/v1/chat/completions`, `/api/ask/search`, the MCP's
  `louise_search`); Text is the search as it was, Images the figure leg
  alone (no text, catalogue or vector search; the query embedded once), Both
  the four fused. `FIGURE_LEG` stays off: the default is unchanged until the
  leg is measured. Found with it: a collection that embeds only its images
  had no figure search (the leg took its vector from a vector leg that
  embeds nothing without a text table); the leg now embeds the query itself
  there (`embeddings.query_vector`, the same run check).

