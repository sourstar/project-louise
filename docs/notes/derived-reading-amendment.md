# The step-sister amendment — DRAFT for Architecture's review

> **2026-12-06: partly superseded, pending the operator's review**: the step-sister is tied to her
> embedder only, and each description carries its own two tags
> ([step-sister-authors-amendment.md](step-sister-authors-amendment.md) §9 names what it replaces).

*The operator, 2026-11-29: "Step sister it is, inform the image session.
Build both met and its step-sister, propose a name".*

*Drafted 2026-11-28 as the "derived reading"; revived 2026-11-29 as the
STEP-SISTER, from the operator's words to Architecture: "Then we need to
define a collection derived from another collection, like a sister but
actually processing the data. The use case is a collection with paintings,
and another one adding the text description of what's in a painting. A
step-sister?" It is the derived collection that docs/notes/wikidata-plugins.md
(open issues, item 6) left unspecified. It SUPERSEDES the `describes`
annotation route ([describes-annotations-amendment.md](describes-annotations-amendment.md)),
so invariant 4 needs NO exception. NOTHING IS APPLIED to docs/01–09 until
Architecture has reviewed it.*

## 0. What it is

A **step-sister** is a collection whose corpus is a METHOD's output over
another collection's records: for the Met, the text a frozen model writes on
reading each figure. Its relatives in 02 §2.7:

| relation | inherits | changes |
|---|---|---|
| daughter | the mother's space | the toolchain |
| sister | her sister's records, whole | the space and/or the schedule |
| **step-sister** | nothing of the records: it PROCESSES them | its corpus is the method's output, one record per unit read |

She has a space and is searched and ranked as any collection, so invariant 4
is untouched. She is shown labelled with her method, never as a fact of her
source's records, so the fundamental rule holds: her corpus is her method's
output, as an annotations collection's corpus is its claims.

## 1. 02 §2.7 — the relation

Text for 02 §2.7, after the corrective sister:

> A **step-sister** is derived from a SOURCE collection by a method that
> processes its records: a model reading each figure, for instance. Her
> Codex names the source (its `collection_id` and the snapshot read) and the
> method. Her records are the method's output, one per unit it read, each
> naming its source record. Her vectors are her own; nothing of the source
> is inherited, so she is a root of her own lineage, kin by `step_of` alone.
> She is never presented as her source: a hit from her says "described by
> <method>" and shows the source record by key, from the source's own
> collection.

01's vocabulary gains the row "step-sister".

## 2. 09 §9.3 — the Codex, version 13

Version 13 is the version-11 object with `step_of`, written for a
step-sister Codex and for no other, so no Codex, space or `collection_id`
already written moves. By the `>=` rule, `space.exactness` (since 10) and
`space.document` (since 11) are required as at 11. `step_of` is inside
`collection_id`. `space_id` is computed as any text space's: the method is
NOT in it, since the space is how text becomes vectors and the method is
upstream of that.

| key | type | meaning |
|---|---|---|
| `step_of.collection_id` | id | the source collection |
| `step_of.snapshot` | snapshot id | the source snapshot read; ABSENT below 13 |
| `step_of.method.kind` | `"model"` | what processes the source |
| `step_of.method.mode` | `"describe"` | a closed enum; `"ocr"` joins only with ocr-in-rage.md's own decision |
| `step_of.method.model` | `{weights: "sha256:…", precision: "F16", label}` | `weights` is the load's digest, the projector a `${WEIGHTS:MMProj}` member of it (Architecture, 2026-11-29, "A": no `projector` key); the precision is stated, never defaulted |
| `step_of.method.engine` | the engine block, as `space.encoder.engine` (build, image, args, env, device, slots) | the ONE engine that writes her records. Nobody re-runs it: an optional re-read is qualitative and is reported as such. Invariant 12 applies: its vendor mode is in the model's YAML `env` (`GGML_SYCL_ENABLE_DNN=0` on the B70) |
| `step_of.method.prompt` | `{sha256, text}` | byte-exact |
| `step_of.method.decoding` | `{temperature: 0, seed, max_tokens, top_k: 1}` | greedy; anything else is refused at create |
| `step_of.method.input` | `{max_side, format, resizer}` | the figure's deterministic resize, fixed byte for byte in 09 §9.3 (`input_sha256` over the RGB8 pixels, not the encoded file) |
| `step_of.method.set` | the read set's id | the gate's 16 figures (§4) |

Fixed:
- `plugin` is `"step"`, with uids `step:<n>`. `n` is a FUNCTION of the
  record's identity, never a counter: the first 63 bits of
  BLAKE2b-64(source uid ‖ figure sha256), an integer as the text index, the
  vector table and `_CHUNK_ID` require. A collision is refused at build. A
  counter would renumber on a re-run, a recovered build or a second
  producer, and `records_root` would move with it.
- `origin.spec` is `{source_id: "step", nonce}`, `unit` `"figure"` and
  `cutoff_rule` `"record-date"`.
- `record_line` is 1, and `modality` is `"text"`.
- `license` is the stricter CLASS of the source's and the weights' licences,
  which needs a precedence function in `app/engines/licensing.py`. She has two terms
  texts while 09 §9.13 carries one `LICENSE-TERMS` and the ack records one
  sha256. DECIDED (operator, 2026-11-29, "Option A"): BOTH terms texts
  travel in the SHARD, the source's and the weights', and one
  acknowledgement covers both sha256s. That changes 09 §9.13 and the ack
  record. A green source with an open-licence model needs no ack, but the
  format still states both texts.

§9.18: `louise-codex` 13.

## 3. 09 §9.5 — the record

- `title` is `""`. The hit names the source record at ask time, by key.
- `sections` is `[["", <the method's text>]]`.
- `origin` is the string locator `<source uid>#figure=<sha256>`.
- `origin_hash` is BLAKE2b-128, as everywhere, over the figure's bytes.
- `extra.source` is `{uid, content_hash, snapshot}`: the source record and
  its `content_hash` in the snapshot read.
- `extra.consistency` is `{input_sha256, output_sha256}`: the figure's input
  after `method.input`, and the text's sha256. These are two hashes the
  producer writes, so they prove consistency, not provenance. The provenance
  is the publisher's signature. It is called a RECEIPT only if VeGa issues
  its own signed receipt for a generative backend. It does not (Tensor,
  2026-11-29: Predict is forwarded as opaque bytes, with no per-answer
  digest), so the field is `consistency`.
- A record names no run: its method is the Codex's (option B, below).

**Stale, as an annotation is** (02 §2.10). A record read against a later
source snapshot is `current` while its source record's `content_hash` is
unchanged, and `stale` once it differs. A stale record is still shown,
labelled, and never silently dropped.

**A refusal is a result, not a deferral.** Under greedy decoding, a refusal
or an empty answer comes back the same on every re-run. It is recorded as
`unread: refused` or `unread: empty`, with its output's sha256, and is not
retried until the method changes ("did work" is not progress). Only an
unreachable or crashed engine DEFERS.

## 4. 03 — the read gate and the checks

**The read gate, before any record is written** (invariant 12 applied to a
generative method). The read set is 16 fixed CC0 figures from the Met's
public-domain set, shipped with their sha256 like `calibration/<set>.jsonl`.
They are read:
- one at a time, again in reverse order, over three fresh loads;
- as the producer runs, with its batch and slots.

On the producer's own card and build, every reading reproduces its own
BYTES. A run that does not FAILS.

**The automatic checks** (operator, 2026-11-28: "Our automatic check is only
about 1", the embedding; accepted by Architecture):
- consistency: `extra.consistency`'s input is the held figure's, and its
  output is the record's text;
- the publisher's signature;
- the vectors, within the space's tolerance (invariant 12, 03 §3.1).

They report "description not compared with the picture", never "verified".
There is no `model-agreement`: 03 §3.2's row says so by name, "step-sister
records: not model-agreement; the qualitative check instead, reported as
such". The origin check is `not-planned` for a step-sister, as for
annotations, since reproducing it would mean re-running the model. The plan
row says so beside the model-agreement exclusion. The qualitative check is a person looking, or an optional re-read
(`hold check <c> --re-read N`). It is recorded as "looked at by <who>, <n>
figures".

## 5. Updates — the cascade (collection-updates.md §4)

- `step_of` is a declared source, beside `annotates` and a method's inputs.
- A new source snapshot wakes her. The method re-runs on exactly the delta's
  added and changed figures, tombstones what the source tombstoned, and
  carries the rest by hash (RULE 1).
- The source's old run is kept until she has started reading the new
  snapshot (§3 of that note: "every collection that declares this one").
- She is never a partial reading presented as whole: a snapshot is
  published only when every figure of the pinned source snapshot is read or
  named unread.
  *Amended 2026-11-30* (the operator, met-described's grow options): she
  holds SLICES (her collection file's `slices`, 07 §7.8) — the objects on
  view or not, by department, one photo each or all — and "every figure" is
  every figure of the slices she holds, each slice whole: a pass is complete
  only over the slices held now (`read-progress.json` names them; the gate
  stays shut after a grow until the next pass has read what was added). A
  new step-sister holds none (`slices = []`) until the Library's grow adds
  some (`app/hold/read_run.py` `grow_options`, `/admin/library/<name>/grow/read`).
  The worker's read stage (`app/hold/read_stage.py`) and a hand read take
  the same slices (`read_run.walk_figures(..., slices=)`); a change of the
  slices held begins a stage pass of its own, which carries what is held
  and reads what was added. SLICES LIMIT WHAT IS READ, NEVER WHAT IS KEPT
  (Architecture, 2026-12-07, B2): a whole pass prunes only the readings of
  figures her source's snapshot no longer holds; a reading of a slice no
  longer held stays until the operator deletes it, told its size. Her
  collection file unreadable is a WAIT (the stage) or a refusal (a hand
  read), never "every slice" or "none" (B1). Every reading made before
  slices has no `slice` in its `source`: each is carried once, a rewrite
  of its file with no model asked, and her records' bytes change.

**Built (stage (d), 2026-11-29; Architecture's review the same day):**
- `step_of.snapshot` is her FIRST source snapshot, inside `collection_id`
  like `annotates.from_snapshot`; each record's `extra.source.snapshot` names
  the one it was read against.
- `cascade.declarations` holds the edge S → her (`step_of`), so Kahn's order
  and the cycle refusal cover her; the keeper marks her `woken.json`
  `waiting` on S's newest published snapshot and `done` once a pass read it
  whole (`cascade_keeper._one_step`).
- The read itself is NOT run inside the keeper's round: over a whole source
  it is days of a shared card, and where it runs is a scheduling decision
  (docs/notes/scheduling.md), still open. `louise hold collection read <name>`
  runs it meanwhile.
- THE CARRY: a reading is kept, only its `source` rewritten and the model not
  asked, under the same carry key — sha256 of the figure, the method's
  digest, and the record fields the prompt reads (none today). A field the
  prompt reads moving reads the figure again.
- A whole pass prunes the readings S dropped; her earlier snapshots keep
  them (nothing published is deleted), so they stay verifiable against S's
  older snapshot.
- `hold snapshot create` refuses her snapshot until the last pass read the
  source snapshot whole (`read_run.ready_to_snapshot`).

## 6. 05 / 08 — how she is searched and shown

- She ranks as her own list in the cross-collection merge (05 §5.6):
  calibrated relevance, else RRF. She is never a weight on the source's list.
- ONE HIT PER SOURCE RECORD: a record's figures are grouped, like 05 §5.3's
  one hit per work. The hit shows the SOURCE record by `extra.source.uid`,
  from the source's own collection (its title, its fields, its figure
  previews), with her texts beside it, labelled "described by
  <model.label>". A record found by both lists is shown once, saying both.
- Where the source is not held here, is offline, or is hidden from the
  viewer, her hit says "source not available here" and shows none of its
  fields.
- Her state (07 §7.8 `state`) is her own. When her source goes offline she
  keeps it, and the cascade waits, as it does for a locked source.
- Her text never fills a field the source's record lacks.

## 7. The build: staged PRs, each with its tests

The operator's rule for this work, in order: (a) the docs amendment;
(b) Codex 13, create and licensing; (c) the read gate and the read run;
(d) the cascade; (e) the Ask display. The items below fall into those
stages.

From the sweep ([derived-reading-sweep.md](derived-reading-sweep.md)), in the
step-sister's terms:

- `app/hold/codex.py`: `CODEX_VERSIONS` adds 13; `step_of` in the dataclass,
  in `to_dict` and in `_TOP_V13`; `_validate_step` (plugin, spec, unit,
  greedy decoding, method keys); `written_version` returns 13; `"figure"`
  added to `origin.unit`.
- `app/engines/collections.py`: a `step` platform plugin; `app/surfaces/louise.py`
  `cmd_create` gains `step`; `app/hold/template.py`'s `deposit` /
  `annotations` short-circuits gain `step`.
- `app/hold/refit.py` `_others`: re-keys `step_of`.
- `app/hold/cascade.py` and `cascade_keeper.py`: a `step_of` edge, and the
  read run.
- `app/hold/snapshot.py`: `unread` in the delta, and the pinned source
  snapshot.
- `app/hold/check.py` and `app/hold/copy_state.py`: the three automatic checks
  and the "not compared with the picture" wording.
- Ask: the hit shows the source record by key, with her text labelled.
- `app/engines/licensing.py`: the stricter of two licences.
- `app/hold/workflow.py` and new-collection.md: case K "a step-sister" (steps
  1, 2, 5, 7, 8, plus the read gate).
- The tests asserting "unsupported Codex version 13" move to 14. The deploy
  grep in `deploy/16f/deploy-louise-madlad-t5.sh:223` is named to München.
- Tests for Codex 13: round-trip; `step_of` refused below 13; greedy
  decoding enforced at create.

## 8. Reviewed by Architecture, 2026-11-29

Ten corrections, applied above:
1. the uid is a function of identity;
2. a refusal is a result;
3. "consistency", not "receipt", unless VeGa signs one;
4. nobody re-runs the method;
5. the origin check is `not-planned`;
6. invariant 12's vendor mode;
7. one hit per source record, and "source not available here";
8. her own state;
9. staged PRs;
10. the licence texts, the operator's call.

The three answers: the key is `step_of`; one record per figure, grouped at
ask time; the read set is `describe/<set>.jsonl` beside `calibration/`, its
figures' sha256 in `step_of.method.set`.

Settled since:
- the licence, by "Option A";
- the receipt: VeGa issues none for a generative answer (Tensor), so the
  check is `consistency` and the provenance is the signature.
- The names, Architecture's proposal, not changed by the operator: `met`
  ("The Met — Open Access") and `met-described` ("The Met — described by
  <model label>").

DECIDED (operator, 2026-11-29, first "1. A", then "I now coose B Louise
knows what's the fucking model"): a description is bound to its gated run
by option B. Architecture's reading: LOUISE'S OWN CONFIG NAMES THE MODEL,
and neither a VeGa loads route nor a per-answer trailer is built. Stage (c)
builds it app-side:
- `step_of.method.config` pins the describer's model file (its YAML) by
  sha256;
- the read run hashes that YAML before each batch and after it, and writes
  the batch only if both equal the pin the read gate passed; otherwise the
  batch DEFERS, never as an error;
- a record names no run: its method is the Codex's;
- the check stays "consistency", and the provenance is the signature.

The node's describer entry is `louise-describe-qwen3.6-35b-a3b` (München,
2026-11-29). Its YAML sha256 as written is
`56e0d6c1cabf4ce4feff0df87570c2d0f77168d34b3c9287c1f2fce3105f8ac8` — NOT
the one to pin: München's #1036 adds `concurrency_groups:
[louise-large-chat]` to it (operator, 2026-11-29, "Yes to all three"), and
since 15:34Z its sha256 is
`39541d74493ea19dfc02624e79795acf9bc8fe7df7d2b46f9324342c134ea19c`, as
`/api/models/edit` serves it and `sha256sum` reads the file (München). Its
engine is 2730aa92d06d since 13:59Z, so its VeGa run is not this morning's
45112dcc…. Both are read at create (stage (c)) from the node, never typed:
the file from `/api/models/edit`, the run from `/vega/loads`. And
its projector is `mmproj-F16.gguf`, sha256 `8971ee4f…887f`, verified on
disk.
- A (recommended, the default): the VeGa wrapper digests a Predict's input
  and output for greedy, seeded runs, as it does for an Embedding.
- B: Louise compares the published run before and after each answer.
- C: no binding.


## 9. The describer's settings, binding whatever the binding choice (Architecture, 2026-11-29)

The read gate needs these, so they bind under A, B or C alike. They go in the
describer's YAML and in `step_of.method.engine`:
- `seed` set;
- temperature 0;
- `parallel:1`, unless batch invariance is measured;
- the prompt cache off (`cache_prompt` false, PromptCacheAll off);
- `GGML_SYCL_ENABLE_DNN=0` in its env (invariant 12, the B70).

The read gate is built app-side, beside the embedding gate
(`app/hold/embedder.py`, `app/hold/runs.py` `passing`), and reads the describer's
published run before and after each answer (option B). Tensor reviews it.

## 10. Book summaries: a step-sister of gutenberg (operator, 2026-11-30)

*A NOTE ONLY: no implementation is planned (operator, 2026-11-30: "The design
note for the whole book summaries stays as a note, no implementation is
planned"). Nothing below is built, and nothing in step-read-stage.md waits
for it.*

The operator, verbatim: "The books' summaries can be a step-sister". `app/ask/summarize.py`'s book
summaries were cached in gutenberg's own manifest (`summaries`), which #1071 no longer allows ("never
written into the collection it was made from"). They become a STEP-SISTER of gutenberg, as
met-described is of met. The facts' summaries are gutenberg-data's (`community`, an annotation); a
BOOK's summary is hers.

- **Her name**: `gutenberg-summaries` unless the operator names her otherwise (a local name, RULE 2).
- **The amendment, named here**: 09 §9.3 `step_of.method.mode` gains `"summarize"` beside
  `"describe"`. It is a text mode: the input is the source record's text, not a figure.
  - `input` is `{chapters: "plugin", max_chapters: 120, max_chars: 24000}`: the source plugin's own
    `split_text` (deterministic, invariant 3), each chapter cut at `max_chars`.
  - `prompt` is `{map: {sha256, text}, reduce: {sha256, text}}`: summarize.py's two prompts, byte-exact.
  - A book under 45,000 characters goes straight to `reduce`, as summarize.py does.
  - Decoding is greedy, as `describe`'s is. The gate is the read gate's: the same book gives the same
    bytes over fresh loads, before any record counts.
- **Her record** (09 §9.5): one per source book.
  - `text` is the book's summary; the chapter summaries are her sections, in order.
  - `extra.source` is `{uid, content_hash, snapshot}`.
  - `consistency` is `{input_sha256, output_sha256}`: `input_sha256` over the chapters as cut,
    `output_sha256` over her text.
  - She is embedded in her own space (the default encoder, 02 §2.4), so a reader finds a book by what
    it is about.
- **The carry key** is (the record's content_hash, the method's digest): a book gutenberg did not change
  is carried, never summarised again (RULE 1).
- **Scope first**: modern English and Chinese books, every genre, by Qwen3.6-35B-A3B (the operator's
  model by language, wiki-gutenberg-amendments.md). Other languages join after the language tests.
- **The run**: the model pass of step-read-stage.md (R1–R6), her method a producer beside
  met-described's read and gutenberg-data's methods. Ten books are timed before the whole pass.
- **Ask's "summarise this book"** shows her record. Before she holds the book it says, in plain words,
  that it is not summarised yet and how far her pass is. The manifest's `summaries` table and its
  on-demand job are retired: a derived cache, nothing published holds it.

## 11. The attribution check (operator, 2026-12-06, "B")

The operator: "After tonight's testing, for the image description workflow, cross check that in the
description the name of the author and the date of the artefact, if any, match the metadata,
otherwise fix it", and, of three choices (cut only / check then the model corrects / the record's
values written in), "B".

**Why.** 2026-12-06's ten Met masterpieces: Carpeaux's *Ugolino and His Sons* (met:204812, 1865–67)
was read as signed "A. Cain" by Qwen4 and "A. Rodin" by the 11-30 describer. The prompt already
forbids naming anyone unless it is written in the image; a misread signature is written, wrongly.

**What it is** (09 §9.3 `step_of.method.check`, §9.5 `extra.check`; app/hold/attribution.py):

- The record's makers and date are read from the SOURCE record by the paths the Codex names (the
  source plugin's `attribution_fields`; the Met's artist and its begin and end years). Nothing outside
  the corpus is read (CLAUDE.md's fundamental rule): the check compares two things the corpus holds.
- A deterministic matcher, pure function of (text, record values): a quoted signature (its nearest
  cue a signature word) or an authorship phrase ("painted by", "the sculptor X") names a maker; a year,
  decade or century outside quotes, or inside a signature or a "dated" quote, names a date. A quote cued
  as a title, caption or plain text is never checked; what the record does not state is never
  contradicted. Initials agree when they are, in order, a maker's initials; "Carp." agrees with
  Carpeaux.
- On a disagreement the model is asked ONCE more, in the reading's own exchange (the method's prompt
  with the figure, its own text, then the correction prompt naming the record's values and what
  disagreed), greedy as the read. The correction prompt tells it to quote an inscription only as it
  can read it, and otherwise to say there is one without quoting it, and never to copy the record's
  values anywhere else: the record's values are the yardstick, never written into her text by Louise.
- What still disagrees is CUT, sentence by sentence (the operator's B, its failure path). A
  correction refused, empty or cut at `max_tokens` cuts from the first text.
- The reading file and her record keep the first text and what was done (`check`), so a verifier
  reproduces both answers and the cut (invariant 11).
- **The gate is unchanged.** It validates the RUN (03 §3.2); the correction is one more prompt on the
  same run, as deterministic as the first.
- **The carry (RULE 1).** A reading's `read_key` is its figure and the method without the check. Where
  only the record's maker or date moved (or the check changed), the FIRST text is re-checked: still
  agreeing, the reading is rewritten with no model asked (the bytes a fresh read writes — tested);
  disagreeing, the figure is read again.

**Cost, counted** (the ten masterpieces' twenty readings against the Met's own records, 2026-12-06,
the Met's `attribution_fields`): 1 of 10 for each describer disagrees — the Ugolino, "A. Cain" and
"A. Rodin" — and none of the other 18 (Rembrandt's "Rembrandt f.", Bruegel, Vermeer, the kouros and the
hippo with no maker stated). So one more call per ten readings here; the matcher itself is microseconds.

**Considered and not adopted.** NER and record linkage (spaCy, Fellegi–Sunter): the case is narrow (the
describer is told to name no one), and a second model would put its version inside every verdict.
Writing the record's values into the text (choice C) was not chosen: it is the record's information
re-stated as the describer's, which her method never read.

**Where it applies.** A step-sister created after this change, by `create step`: met-described's
re-creation (owed anyway, task #138) takes it, so no reading is redone for it.

## 12. The prompt per source (operator, 2026-12-07)

The operator: "I agree, each source supplies its own prompt, with an operator option. Test the
prompt only with the selected imager".

- **Her prompt** (09 §9.3 `step_of.method.prompt`, inside `collection_id`) is her source plugin's own
  `describe_prompt` (the Met's: an art object's materials, figures, inscriptions), the platform's
  `describe/method.json` where the source supplies none, or `create step --prompt-file FILE`
  (operators, the command line only: RULE 2, the Library never asks). `create step` says which.
- **No bytes move with the change** (RULE 1): the Met's own prompt is the platform's text every Met
  step-sister was made with, until the test names a better one.
- **The test** (München, the selected describer only: Qwen3.6-35B-A3B Q4, 1024 px, greedy): today's
  prompt against a candidate written against the shoot-out's mistakes (invented objects, figures
  miscounted, eyes misread, a misread signature), on the ten masterpieces and, held out, the read set's
  16 figures. The candidate is adopted as the Met's prompt only if it makes fewer invented or wrong
  details on both sets and loses no true detail that matters; met-described's re-creation (owed
  anyway) takes the winner, so no reading is redone for it.
- **A source with no prompt of its own** (EUR-Lex's figures: tables, diagrams, formulas) is read with
  the platform's until its plugin supplies one, measured on its own figures.
- **The test, counted** (München, 2026-12-07, the operator's "Run it"; Qwen3.6-35B-A3B Q4, 52 answers,
  all ended by the model; A's ten texts byte-identical to 12-06's): **A STAYS.** The ten masterpieces,
  which B was written against: B 4, A 3, parity 3, about 8 invented or wrong each. B kept the errors it
  targeted (the open box lid, six Ugolino figures, "appears to read A. Rodin", the closed kouros eyes,
  one cypress), and lost the armour's fleurs-de-lis and the Bruegel's drinkers. The 16 held-out
  figures: A 6, B 3, parity 7. B named an artist ("J. Constable"), misread an engraving's church, and
  saw motifs and arcs that are not there. B's own failure: told to say an inscription is there but
  unreadable, it invents unreadable inscriptions where none are. Speed is about even (masterpieces
  5.45 / 4.85 s, figures 3.45 / 3.40 s). A prompt alone does not fix the counting or the signatures;
  the attribution check (§11) is the tool for signatures.
