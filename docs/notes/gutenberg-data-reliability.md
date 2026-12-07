# gutenberg-data: the blind test and the reliability tag (2026-12-07)

*The operator: "Compare qwen3 6 vs qwen4 then, make the test not biased by the previous fixes and keep it short, I
want an understanding of what is the confidence level. For this kind of collection it is better to find less but
correct than find more but mostly wrong. Add a reliability tag that grows when the entry is checked. The general
idea is that the community will contribute not only to the machine made extraction but also to the subsequent
review either with future better models or by hand."*

Built: `tools/measure/gdata_blind.py`, `tools/measure/gdata_reliability.py`, the pilot's `--seed` and `--exclude`
(tests/test_gdata_blind.py). The tag lives in the pilot's files only. Its place in the annotations format is a
**DRAFT for Architecture** (§3).

## 1. Why gdata-it8 could not decide

- The 8 chunks are the ones about 40 fixes were made on, by reading the 35B's mistakes.
- Its 10 hand-checked facts are the 35B's own earlier statements, 8 of them wrong. Another model not repeating them
  scored "not found".
- "Property id and label agree" measures memorised Wikidata codes, not whether a fact is right.

## 2. The blind test

1. **Fresh books.** Both models read Italian books by a new pick (`--seed gdata-blind-1`), with the tuned book
   excluded (`--exclude`): 5 books × 2 consecutive chunks = 10 chunks each. The flags are gdata-it8's.
   *Amended 2026-12-07:* the first run read each book's first two chunks, which were front matter. The chunks are
   now BODY chunks only, their runs drawn by seed anywhere in the body (docs/notes/gutenberg-structure.md).
2. **A random sample of what each run keeps.** 100 facts per run, drawn by a fixed seed from the facts not dropped
   by A. A fact left as an "unknown value" is not sampled.
3. **Blind.** Both runs' rows are shuffled together, with no model, run or book id; the key stays apart. Each row
   is the passage (the fact's sentences and the one before), the subject and object as written with their item,
   label and description, and the property.
4. **One rule.** A fact is RIGHT only when the passage states it AND the subject, property (with its direction) and
   object are the ones meant. Otherwise WRONG, naming the first part that fails. UNSURE counts for neither side.
5. **The judges.** A model independent of both (not Qwen) judges every row. The operator judges 30 random rows.
   Their agreement (Cohen's kappa) is the confidence in the judge.
6. **The result.** Precision per model with its 95 % interval (Wilson), and the gap with its own (Newcombe's
   hybrid score, 1998). Right facts per chunk are shown beside them, never instead.

**What the confidence will be.** At 100 facts a model, a precision is known to about ±10 points. The gap is
settled only when its interval excludes 0: about 14 points or more. A smaller gap reads "not settled". Another
100 facts each then narrows it to about ±10.

**What it cannot remove.** The prompts were written while reading the 35B.

## 3. The reliability tag (DRAFT for Architecture)

Each check of a fact is `{by: {kind: model|person, id}, verdict: right|wrong|unsure, part, at}`. The `by` shape is
the step-sister's two tags (2026-12-06). The level is computed from the checks, never stored apart:

| level | when |
|---|---|
| 0 extracted | made by a model, nothing checked |
| 1 auto-checked | passed Wikidata's constraints (A) |
| 2 model-confirmed | an independent model said right (the extractor's own weights confirm nothing) |
| 3 person-confirmed | a person said right |
| 4 people-confirmed | two or more people said right |

- **A wrong verdict never deletes.** The fact is *disputed*, shown labelled, while the deciding tier's wrong
  verdicts are at least its right ones. The deciding tier is people where any person checked, else models.
- **Each reviewer counts once**, with their latest verdict.
- **Shared across models.** A fact's key is its chunk, its ends' items and its property. Two models stating the same
  fact share it, so a check made once counts for both.

**Standards, written down.**
- A check is a W3C Web Annotation with motivation `oa:assessing`, its creator a PROV-O agent.
- A disputed fact is Wikidata's "deprecated rank" with a reason.

The JSON-LD form is to be adopted when checks travel.

**Open, for Architecture:**

| question | options |
|---|---|
| where a check lives | (a) a `review` claim in an annotations collection, targeting a claim by its key: anyone may publish one, and the level is computed at read time from the reviews held. (b) a field of the claim itself: only the publisher can raise it |
| whether the level orders results | if it does, it is a weight under invariant 4 and needs its five conditions; until decided it is shown, never ranked |
| a person's id | the same open question as the step-sister's (2026-12-06) |

(a) fits the operator's "the community will contribute… to the subsequent review". Its cost is a new claim type in
09 §9.5.

## 4. The reliability index (the operator, 2026-12-07; decided, the Codex change with Architecture)

*The operator: "As for the image collection, add a reliability index, based on the score of the language and the
time frame of the language (correct over total) … this reliability index must be adopted globally. So far a
non-fiction, non memory text book has reliability of 100%. A hand written entry let's assume 100% as well. A
machine made entry has the reliability scoring resulting from our measurements."*

- **What R measures: FIDELITY.** It says whether the machine read its source right, not whether the source is
  true (Architecture).
  - An entry made by hand counts as 1.0, and so does a source's own fact.
  - The source's kind (non-fiction, fiction, memoir) is a LABEL beside the claim ("from a novel"), not a number.
- **How it is counted.** correct / total on a blind sample (§2), unsure rows in the total, with good / (good +
  wrong) beside it. The interval is a bootstrap over the sampled BOOKS, n = their count: a book's claims are not
  independent.
- **The key: (method, stratum).**
  - The method is the digest of the WHOLE method block: the model with its quantisation and the prompt (the
    operator: "Yes, the model and prompt in the key"), plus size, decoding, max_tokens and the correction rules'
    version.
  - A new method has no index until its own campaign is scored. RULE 1: a method whose outputs on the campaign
    sample are byte-identical carries the measurement.
  - The stratum is read from the collection's own corpus: the language and its time frame here, the department
    for the Met.
- **A chain** is measured END TO END. A chain with no campaign reads "not measured", never a borrowed R.
- **Where it is stored.** The operator: "The index is stored in an annotation or a step-sister", and "Embed the
  default reliability index in the codex; anyway any peer can declare a different score after a review".
  - The COUNTS per stratum (good, wrong, unsure, units, sample id, date) go under the method's `reliability`, in
    the derived work's Codex (gutenberg-data's own annotations collection), never in the collection described.
  - R and its interval are computed, never stored.
  - A peer's reviewed score is declared beside them, attributed. Architecture is writing up the 09 §9.5 / Codex
    change.
- **When a 100 % source disagrees** (the operator: "B: fold it under the fact"). The page shows "1 machine reading
  disagrees" under the source's fact, and one click opens it. Nothing is removed, so invariant 4 holds.
- **A person's check.** A confirmed entry counts as hand-made (1.0). A wrong one is disputed, never deleted.
- **The image session** measures the same way: 88 objects and 1,735 claims of its describer, per department.

### Architecture's opinion (2026-12-07, relayed by München)

Agreed:
- The key is (method, stratum), the stratum read from the collection's own corpus.
- Chains are measured end to end; with no campaign the index reads "not measured".
- Unsure rows are in the total.
- The index is held on the derived work's method.

Corrected:
1. **R is fidelity, not truth.** It measures whether the machine read its source right. The source's kind
   (non-fiction, fiction, memoir) is a LABEL beside the claim ("from a novel"), not a number in R. That closes the
   fiction and memoir question.
2. **The interval is a bootstrap over the sampled books or objects**, with n their count. Claims of one book are
   not independent, so Wilson over claims is too narrow.
3. **The method is the digest of the WHOLE method block**: the model with its quantisation, the prompt, size,
   decoding, max_tokens and the correction rules' version. RULE 1: a changed method whose outputs on the campaign
   sample are byte-identical carries the measurement.
4. **Stored: the COUNTS per stratum** (good, wrong, unsure, units, sample id, date), under the method's
   `reliability` in the derived work's Codex. R, good/(good+wrong) and the interval are computed, never stored.

For the operator (put by München):
- (a) yes to the Codex change (09 §9.5);
- (b) when a 100 % source and a machine claim disagree:
  - A, hide the machine claim (invariant 4 amended);
  - B, fold it under the record's fact, "1 machine reading disagrees", one click opens it (Architecture's
    recommendation);
  - C, show both side by side.

Nothing is stored until (a).
