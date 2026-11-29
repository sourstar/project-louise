# The step-sister amendment — DRAFT for Architecture's review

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
| `step_of.method.model` | `{weights: "sha256:…", projector: "sha256:…", precision: "F16", label}` | the precision is stated, never defaulted |
| `step_of.method.engine` | the engine block, as `space.encoder.engine` (build, image, args, env, device, slots) | the ONE engine that writes her records. Others verify; they never contribute |
| `step_of.method.prompt` | `{sha256, text}` | byte-exact |
| `step_of.method.decoding` | `{temperature: 0, seed, max_tokens, top_k: 1}` | greedy; anything else is refused at create |
| `step_of.method.input` | `{max_side, format}` | the figure's deterministic resize |
| `step_of.method.set` | the read set's id | the gate's 16 figures (§4) |

Fixed:
- `plugin` is `"step"`, with uids `step:<n>` and an INTEGER `n` (the text
  index, the vector table and `_CHUNK_ID` key on an integer). The identity is
  (source uid, figure sha256), so a re-run keeps each record's uid.
- `origin.spec` is `{source_id: "step", nonce}`, `unit` `"figure"` and
  `cutoff_rule` `"record-date"`.
- `record_line` is 1, and `modality` is `"text"`.
- `license` is the stricter of the source's and the weights' licences, which
  needs a precedence function in `app/licensing.py`.

§9.18: `louise-codex` 13.

## 3. 09 §9.5 — the record

- `title` is `""`. The hit names the source record at ask time, by key.
- `sections` is `[["", <the method's text>]]`.
- `origin` is the string locator `<source uid>#figure=<sha256>`.
- `origin_hash` is BLAKE2b-128, as everywhere, over the figure's bytes.
- `extra.source` is `{uid, content_hash, snapshot}`: the source record and
  its `content_hash` in the snapshot read.
- `extra.receipt` is `{input_sha256, output_sha256}`: the figure's input
  after `method.input`, and the text's sha256.

**Stale, as an annotation is** (02 §2.10). A record read against a later
source snapshot is `current` while its source record's `content_hash` is
unchanged, and `stale` once it differs. A stale record is still shown,
labelled, and never silently dropped.

A figure the model cannot read (a refusal, an empty answer, a crash) is
DEFERRED, never errored. It is named in the snapshot as unread, and a later
run reads it.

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
- the receipt: its input is the held figure's, and its output is the
  record's text;
- the publisher's signature;
- the vectors, within the space's tolerance (invariant 12, 03 §3.1).

They report "description not compared with the picture", never "verified".
There is no `model-agreement`: 03 §3.2's row says so by name, "step-sister
records: not model-agreement; the qualitative check instead, reported as
such". The qualitative check is a person looking, or an optional re-read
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

## 6. 05 / 08 — how she is searched and shown

- She ranks as her own list in the cross-collection merge (05 §5.6):
  calibrated relevance, else RRF. She is never a weight on the source's list.
- A hit shows the SOURCE record by `extra.source.uid`, from the source's own
  collection (its title, its fields, its figure preview), with her text
  beside it, labelled "described by <model.label>". A record found by both
  lists is shown once, saying both.
- Her text never fills a field the source's record lacks.

## 7. The build (one PR, each item with tests)

From the sweep ([derived-reading-sweep.md](derived-reading-sweep.md)), in the
step-sister's terms:

- `app/hold/codex.py`: `CODEX_VERSIONS` adds 13; `step_of` in the dataclass,
  in `to_dict` and in `_TOP_V13`; `_validate_step` (plugin, spec, unit,
  greedy decoding, method keys); `written_version` returns 13; `"figure"`
  added to `origin.unit`.
- `app/collections.py`: a `step` platform plugin; `app/louise.py`
  `cmd_create` gains `step`; `app/hold/template.py`'s `deposit` /
  `annotations` short-circuits gain `step`.
- `app/hold/refit.py` `_others`: re-keys `step_of`.
- `app/hold/cascade.py` and `cascade_keeper.py`: a `step_of` edge, and the
  read run.
- `app/hold/snapshot.py`: `unread` in the delta, and the pinned source
  snapshot.
- `app/hold/check.py` and `app/copy_state.py`: the three automatic checks
  and the "not compared with the picture" wording.
- Ask: the hit shows the source record by key, with her text labelled.
- `app/licensing.py`: the stricter of two licences.
- `app/hold/workflow.py` and new-collection.md: case K "a step-sister" (steps
  1, 2, 5, 7, 8, plus the read gate).
- The tests asserting "unsupported Codex version 13" move to 14. The deploy
  grep in `deploy/16f/deploy-louise-madlad-t5.sh:223` is named to München.
- Tests for Codex 13: round-trip; `step_of` refused below 13; greedy
  decoding enforced at create.

## 8. Open, for Architecture

1. `step_of` or `stepsister_of` as the key? `step_of` is proposed.
2. One record per figure, or one per source record with all its figures'
   texts? One per figure is proposed: the figure is what is read, and its
   hash keys idempotence.
3. Is the read set at `describe/<set>.jsonl` in the platform image, beside
   `calibration/`?
