# The reliability index

*Operator, 2026-12-07; the spec text is 09 §9.3 (`reliability`, Codex
version 14), §9.8 (the `reliability` check), 02 §2.10 and 05 §5.3. Drafted
with the Gutenberg-data and Image sessions, through München.*

## 1. The operator's words

- "As for the image collection, add a reliability index, based on the score
  of the language and the time frame of the language (correct over total)
  … this reliability index must be adopted globally. So far a non-fiction,
  non memory text book has reliability of 100%. A hand written entry let's
  assume 100% as well. A machine made entry has the reliability scoring
  resulting from our measurements."
- "Yes, the model and prompt in the key."
- "The index is stored in an annotation or a step-sister."
- On a disagreement with a 100 % source: "B: fold it under the fact."
- "Embed the default reliability index in the codex; anyway any peer can
  declare a different score after a review."

## 2. What R measures

R is the share of a machine method's claims that say what the SOURCE says.
It is the method's fidelity to the corpus it read, not the truth of that
corpus: a collection holds only what its corpus states (CLAUDE.md,
"A collection holds only the information contained in its corpus").

- A claim the source states itself (a record's own field, a book's own
  text) and a claim a person made (`method.kind = "human"`, a confirmed
  entry) are 1.0 by rule. Nothing is stored for them.
- A machine claim's R is its method's measured score for the claim's
  stratum. A method or stratum with no campaign reads "not measured". It
  never borrows another method's or another stratum's R.
- The source's KIND (non-fiction, fiction, memoir) is not a number in R. It
  is a label shown beside the claim ("from a novel"), read from the
  source's own record where the record states it. A novel's claim that a
  character died in 1815 is read correctly or not; whether the death
  happened is the label's question, not R's.

## 3. The key: method and stratum

- **The method** is the digest `H(canonical JSON)` of the WHOLE method
  object the claims carry: model with its quantisation, prompt, image size,
  decoding, max_tokens, correction rules. That is everything that can change
  an output. For a step-sister it is `step_of.method`. For an annotations
  collection it is a claim's `method` (09 §9.5, claim records). A new model or prompt has
  no index until its own campaign is scored.
- **RULE 1 carry.** A changed method whose outputs on the campaign's sample
  are byte-identical to the scored ones takes the scored counts, saying so
  (`carried_from`). No new campaign is needed.
- **The stratum** is a set of `field: value` conditions on the SOURCE
  record's own fields: language and its time frame for gutenberg-data, the
  department for the Met. It is read from the corpus, never from outside.
  - **Nested levels.** Every entry of a method names the same fields, or a
    superset of another entry's fields. A record takes the MOST SPECIFIC
    entry it matches. So `{department: "Asian Art", classification:
    "Sculpture"}` (the Image session's statues: all 30 drawn from Asian Art)
    applies to Asian Art sculptures. Every other Asian Art object takes
    `{department: "Asian Art"}`. A sculpture of another department takes its
    own department's entry, never the statues'.
  - **No ambiguity.** Two entries that name different field sets, neither
    containing the other, are refused when the Codex is written. No record
    can then match two entries at one level.

## 4. A chain

A chain (OCR then extraction) is measured END TO END: the final claims
are scored against the source. A product of the steps' scores assumes
their errors are independent, and one misread carried from OCR into an
extraction breaks that. A chain with no campaign of its own reads "not
measured".

## 5. What is stored: counts per sampled unit

The Codex stores COUNTS, never R or an interval. They are kept per sampled
UNIT (an object, a book), because the claims of one unit are not
independent: one image, one pass.

- R = Σ good / Σ (good + wrong + unsure). Unsure and unverifiable claims
  count in the total.
- Shown beside it: good / (good + wrong).
- **The interval** is a bootstrap over the units: 95 %, 10,000 resamples,
  the percentile interval. Its seed is fixed by `H(collection_id ‖ method ‖
  stratum)`, so every reader computes the same interval, as invariant 4 (5)
  asks of an order (the Image session, campaign 1, 2026-12-07: Arms and
  Armor 82.6 [77.3, 87.5]).
- With fewer than two units there is no interval, and the page says so
  ("1 object").

## 6. Where it lives

- **The default** is in the derived work's Codex (`reliability`, Codex
  version 14): its author's scored campaign, inside `collection_id`. It is
  fixed with the collection: a rescoring does not move it.
- **A later review**, the author's own included, is an ATTESTATION (09 §9.8,
  check `reliability`, result `declares`). It is signed by the reviewer and
  carried by the digest like any check. Two reasons:
  - Attestations are already the signed, attributed statements a peer makes
    about another's collection.
  - The default never moves, and a review is shown beside it as "by <peer>,
    n objects". It never replaces the default.
- The alternative was an annotations claim about the collection. It was not
  taken: it would make a reviewer hold an annotations collection to declare
  one score, and give claims a subject (a collection and a method) that no
  claim type has. Revisit it if reviews come to need their own evidence
  records.
- **Never in the described collection**: the index belongs to the derived
  work that made the claims (the operator: "stored in an annotation or a
  step-sister").

## 7. On the page (05 §5.3)

- A machine claim shows its R: "machine reading, 82 % (77–88 %, 14
  objects)", or "not measured". Declared reviews are listed under it.
- **R orders nothing.** It is shown, never used as a weight. Using it as one
  would need the five conditions of invariant 4.
- **The fold** (the operator's B). Where a 1.0 source states a fact and a
  machine claim disagrees with it, the claim is FOLDED under the fact as "1
  machine reading disagrees", and one click opens it. Nothing is removed, so
  invariant 4 (4) holds. "Disagrees" is the method's own test:
  - the describer's `check` rules (09 §9.3 `step_of.method.check`) for a
    step-sister;
  - the annotations method's disputed rule for gutenberg-data.

  A method that defines no test folds nothing. Two 1.0 sources that disagree
  are shown together, the disagreement highlighted.
