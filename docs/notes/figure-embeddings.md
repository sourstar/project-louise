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
| louvre (line 3) | yes, admitted pictures, origin-only | ~520k (demo 1,329) | none |
| wikipedia | **no**: wikitext names Commons files (`extra.images`) | — | — |
| neuris | inside the manifestation zips, listed in `extra.members`, not as figures | — | — |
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
- rejected: a second space per collection (breaks invariant 1); a `modality =
  "image"` collection of its own (an image would be split from its record).

**D2 — the unit.** One vector per carried figure of a record, id
`<uid>:f<seq>` (`seq` the figure's own), its input the figure prepared by the
describer's rule (`prepare`, unchanged) at `figures.input`, sent as
`document.instruction` + the image. No caption in the input: three of the four
collections have none, the fourth's is already in its text, and one form keeps
the function the same everywhere. A figure that is not carried on this node is
not embedded here (a slice a node may hold or not, embed or not: invariant 11).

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
is a parser bump of its own (invariant 11 says we should anyway), done after.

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
  `sha256:646fcaf1…dd723` (827.7 MB), the platform's for D8.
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
  restart. Swapping the engine needs the operator's own word, given to München.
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
