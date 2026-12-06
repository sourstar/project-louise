# The step-sister, tied to her embedder only — DRAFT for the operator's review

*The operator, 2026-12-06, verbatim:*
- *"This kind of step sister is only tied to the model that embeds the
  description, not to the model that makes it, since the description can
  also be human made"*
- *"In Louise I shall choose the minimum specs for the machine made
  description only"*
- *"We shall add 2 tags per description: machine/human made, and the id of
  the model or human that did it."*
- *"The embeddings are numerically measurable and only on those the gating
  shall be made."*
- *On search, "A": a step-sister stays in her source's space, in her own
  vector table, and Ask searches the two as one list, one hit per source
  record. Nothing is fused into the source's collection.*

This note amends [derived-reading-amendment.md](derived-reading-amendment.md)
(02 §2.7, 09 §9.3 version 13, 09 §9.5, 09 §9.13, 03, 05) and
[step-read-stage.md](step-read-stage.md). NOTHING IS BUILT and nothing in
docs/01–09 changes until the operator has reviewed it. Until then München
holds steps 3–6 of R6 (no forget, no `image_to_text` change, no create, no
gate).

## 0. What changes, in one table

| | as written (2026-11-29) | amended |
|---|---|---|
| what her identity names | the source, its snapshot and the METHOD: weights, engine, prompt, decoding, resize, read set, model file | the source, its snapshot and her MODE (`describe`). No method. |
| who writes a description | the one describer her Codex names | any admitted model, or a person |
| what a description says about its author | nothing: the Codex's method | two tags: model- or human-made, and the id of the model or person (§2) |
| the gate | the READ gate (the describer's bytes over 16 figures, three loads) plus the EMBEDDER's gate | the embedder's gate alone, as for any collection (invariant 12) |
| the floor for a model | none beyond the read gate | the platform's admitted describers (§4) |
| search | her source's space, one list, one hit per source record (05 §5.1, §5.6) | unchanged (the operator's "A") |
| licence | the stricter of the source's and the method's weights', both terms texts in the SHARD | §6, the operator's question |

## 1. 09 §9.3 — the Codex, version 13 redefined in place

`step_of` is `{collection_id, snapshot, mode}`:
- `collection_id` and `snapshot` are unchanged.
- `mode` is `"describe"`, a closed enum (`"summarize"` joins with §10 of
  derived-reading-amendment.md, if that is ever built).

`step_of.method` and all its keys leave the Codex:
- `kind`, `model`, `engine`, `prompt`, `decoding`, `input`, `set`, `config`.

Two creators stay apart by `origin.spec.nonce`, as today. `space_id` is unchanged (the source's, byte for byte).

**RULE 1 amendment, named: version 13 is REDEFINED, not superseded by 14.**
No step-sister Codex has been written anywhere: there is no met-described on
the node (München, 2026-12-06), and RULE 1 says there are no other peers.
Minting 14 would leave a version nobody ever wrote.

## 2. 09 §9.5 — the record: the two tags

`extra.method` carries the two tags in the shape of the annotations claim's
`method` (09 §9.5; reused, not reinvented). It is one of:
- `{kind: "model", id: <label>, model: "sha256:<weights>", prompt: "sha256:<prompt text>"}`
  - `kind` is the first tag: made by a model.
  - `id` is the second tag. It is the label (the name of the weights file
    the describer loads, "Option C"), and it is what the hit shows.
  - `model` is the load's weights digest, the projector included. It is
    what makes the id exact: two files may share a name.
  - `prompt` is the prompt's hash. The same model with another prompt is
    another author.
  - Annotations' `version` and `temperature` are not carried: nobody re-runs
    a description to check it.
- `{kind: "human", id: <the person's id>}` (§6, question 1).

Other record fields:
- `extra.source` is unchanged: `{uid, content_hash, snapshot}`.
- `extra.consistency` is dropped. Its input hash is already the figure's
  sha256 in `origin` (`<source uid>#figure=<sha256>`). Its output hash is the
  record's own `content_hash`.
- The uid is `step:<n>`, `n` from BLAKE2b-64 over the canonical JSON of
  `[source uid, "sha256:<figure>", <extra.method>]`. So there is ONE record
  per figure PER AUTHOR. A person's description sits beside a model's and
  replaces nothing.

**The tags are not embedded.** A chunk is cut from the record's title and
sections only (`layers.chunks_for_document`), and `extra` is neither.
An author's name says nothing about the image. Embedded, it would pull every
query that names the model.

## 3. 03 — the gate and the checks

- **The gate is the embedder's**, as for any collection: the run that embeds
  her text passes invariant 12's calibration gate before any vector is
  written (03 §3.3). Nothing else is gated.
- **The read gate goes**: 16 figures, read again in reverse, over three
  loads, the bytes compared. So does option B's model-file pin
  (derived-reading-amendment.md §8–9).
  - The platform's own describer keeps its settings as DEFAULTS, unchecked:
    greedy decoding with a seed, `parallel:1`, no prompt cache,
    `GGML_SYCL_ENABLE_DNN=0` on the B70.
  - They make its own re-reads stable, so a refusal still comes back the
    same and is recorded (`unread: refused | empty`), not retried until the
    describer changes.
- **The checks**:
  - the publisher's signature;
  - the vectors, within the space's tolerance;
  - NEW: every model-made record's `model` digest is on the admitted list
    (§4). The issue code is `describer-not-admitted`, and the copy is
    quarantined like any failed check.
  - The `consistency` check goes with its field.
  - The origin check stays `not-planned`. The wording stays "description not
    compared with the picture".

## 4. The minimum spec for a model-made description

*Architecture's default, stated to the operator on 2026-12-06. The operator
said "Wait" and has not chosen otherwise.*

A model may describe only if its weights digest is on the platform's
ADMITTED DESCRIBERS list: `describe/admitted.json` beside `method.json`,
shipped with the platform. Each entry is `{label, weights, admitted_by,
bench}`.

The floor is MEASURED, not a parameter count: a model is admitted when it
passes the 100-image benchmark (image-describer-survey.md §6) against the
reference.
- The list starts with the reference alone: Qwen4-35B-A3B Q4_K_M, the
  describer staged by #1240. It meets the operator's 27B floor.
- The first candidates for 16 GB cards are Qwen3.5-9B and Gemma 4 12B.
- A 27B dense model at 4 bits is about 17 GB of weights, so the
  operator's "27B" floor and a 16 GB community card exclude each other.

The list is checked at two points:
- the read pass refuses to start with a describer that is not admitted. It
  says so in plain words and reads nothing.
- `hold check` checks a peer's copy (§3).

A person's description has no floor.

## 5. Snapshots, staleness, the cascade

- **A snapshot states its COVERAGE** and need not be whole: the figures
  described, by kind, out of the pinned source snapshot's figures. That
  replaces "published only when every figure is read or named unread".
  - Pro: a person's descriptions, or a pass that is still running, can be
    published.
  - Con: a snapshot can be partial. It says so, so it is never presented as
    whole.
- **Stale** is unchanged: `current` while the source record's
  `content_hash` is unchanged.
- **The cascade** is unchanged: a new source snapshot wakes her; the
  describer in force reads the added and changed figures; the rest is
  carried.
- **The carry key** becomes (figure sha256, `extra.method`).

## 6. Two questions for the operator

**Question 1: the id a person's description carries.** It travels in her
SHARD to every peer that holds her.

| | choice | pros | cons |
|---|---|---|---|
| **A** | the name the person chooses to sign with (default: their first name on the Users tab). The publisher's signature already names the node. | readable ("described by Anna"); the person chooses what is published (RULE 2) | a name the person chose travels to every peer; unique only with the node |
| B | a pseudonym: 16 hex of H(node key ‖ local user name) | no personal data published | unreadable: "described by 3f9a…" |
| C | the node alone | simplest | two people on one node are one author: not "the id of the human" |

Recommendation: A. If the operator says nothing, A.

**Question 2: her licence**, now that no single model is in her identity.
The status quo carries the source's terms and the method's weights' terms,
one acknowledgement over both (operator, 2026-11-29, "Option A").

| | choice | pros | cons |
|---|---|---|---|
| **A** | admit only describers whose weights' licence puts no terms on their outputs (Apache-2.0, MIT, …). Her licence is her source's, with one terms text. A person describes under that same licence and is told so. | her licence never moves. One acknowledgement, the source's. Qwen4, Qwen3.5, Gemma 4 and GLM-4.6V all qualify. | a model whose terms reach its outputs can never describe. It replaces the second text of 2026-11-29's "Option A". |
| B | keep two texts, one per model used. Her class is the stricter of the source's and every admitted model's in her records. | any model can be admitted | her class can change between snapshots, and each new model's text needs a new acknowledgement from every holder |

Recommendation: A. If the operator says nothing, A.

## 7. Ask (05)

- Search is unchanged: one list per space, one hit per source record, a
  record found by both collections shown once.
- `described.by` is each description's own `extra.method.id`, never the
  Codex's. The hit shows every description of the record, each with its two
  tags ("described by Qwen4-35B-A3B-Q4_K_M · model", "described by Anna ·
  person").
- A filter by the first tag (`made_by: model | human`, 05 §5.2) is the
  reader's choice and removes nothing by default.

## 8. What changes in the code, once approved

1. `app/hold/codex.py`: `step_of` is `{collection_id, snapshot, mode}`, and
   the method checks go. `app/hold/step_create.py`: no describer at create,
   and her licence is her source's (question 2 A).
2. `app/plugins/step/source.py`: the uid over `[source uid, figure, method]`;
   `extra.method` written; `consistency` dropped.
3. `app/hold/read_run.py`, `describer.py`, `read_set.py`: the read gate and
   the model-file pin go. The pass writes each record's `extra.method` from
   the load in force (VeGa's `/vega/loads`) and the model file's label
   (`step_create.describer_label`, kept). It refuses a describer that is
   not admitted.
4. `describe/admitted.json` and its check in `app/hold/check.py`.
5. `app/ask/pictures.py` and the result shape: `described.by` per record,
   and the `made_by` filter.
6. `app/licensing.py`: the two-terms path for a step-sister goes (question 2 A).
7. A person's description: a command first (`louise hold step describe
   <step-sister> <source uid> --figure <sha256> --text-file F`), the
   Library's page after, in its own short design.
8. docs/01–09 amended as above, with tests for each stage.

## 9. What this supersedes

- derived-reading-amendment.md:
  - §2's `step_of.method` rows;
  - §3's `consistency`;
  - §4's read gate;
  - §5's "whole snapshot" rule;
  - §8's option B;
  - §9 as a binding.
- 2026-11-29's "Option A" on the licence (if question 2 is A).
- step-read-stage.md:
  - the read gate (`--gate`, the streamed gate owed);
  - R6's "a new step-sister on the new describer". Under this amendment a
    new describer adds descriptions to the same step-sister.
