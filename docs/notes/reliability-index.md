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
- 2026-12-12: "the reliability index is to deal with the error rate of the
  machine made descriptions and derives from a profiling campaign we did.
  Future models or human made descriptions will have an higher reliability
  index; for the same reason the author tag must be implemented as in the
  met described" (§3: the key is the AUTHOR).
- 2026-12-12: "This reliability index must become a design rule for all the
  machine generated contents (does not apply to embeddings) like text
  descriptions, tags, relationships, communities, and so on. The generally
  adopted index for a model should be derived by some profiling and not just
  guessed" (CLAUDE.md's rule; §10).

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
  never borrows another author's or another stratum's R.
- The source's KIND (non-fiction, fiction, memoir) is not a number in R. It
  is a label shown beside the claim ("from a novel"), read from the
  source's own record where the record states it. A novel's claim that a
  character died in 1815 is read correctly or not; whether the death
  happened is the label's question, not R's.

## 3. The key: method and stratum

- **The method is the AUTHOR** (*amended 2026-12-12*, the operator's words
  in §1). R is an author's error rate, measured by a campaign. For a
  step-sister the key is `H(canonical JSON)` of her descriptions' author tag,
  `{kind: "model", id: <the describer's label>, model: <its weights digest>,
  prompt: <the prompts' digest>}` — step-sister-authors-amendment.md §2's
  `extra.method`, today read from `step_of.method` (`reliability.author_of`).
  For an annotations claim it is `{kind, id, model, prompt}` of a model's
  `method`, a matcher's whole `method` (its code is its author), and none for
  a source's or a person's claim (`reliability.claim_author`). Consequences:
  - The prompts are EVERY prompt the model answers while making the content:
    a step-sister's describe prompt and her check's correction prompt;
    gutenberg-data's seventeen. One prompt is its own sha256; several are
    `H` over `{name: "sha256:…"}` (09 §9.3).
  - A new model (a quantisation is another weights file) or a new prompt is
    a new author, with no index until its own campaign. A better model or a
    person scores higher by its own campaign, never by a borrowed one.
  - What the platform's CODE sets around the author — decoding, image size,
    the read set, the check's fields and cut, a claim method's `version` —
    moves no key (the operator's Louvre decision: her check reads other
    fields, the index is the Met's). Two step-sisters one author
    describes hold one index (louvre-described, §9).
  - The cost: the check corrects and cuts text, so it changes what is shown
    after the author wrote it. Its effect is in no R until a campaign scores
    a sister whose check differs; that campaign arrives as a review (§6).
  - *Read, never written*: 9151ab99's tag had the describe prompt alone;
    6087690d's successor adds the check's prompt. `keys_of` reads both.
  - *Superseded the same day*: the key was `H` of the WHOLE `step_of.method`
    (2026-12-07 to 12-12). met-described's entry was written with it (§8). A
    Codex keyed so is read, never written again; `hold collection refit
    <name> --reliability-of <name>` re-keys it. And 2ec14ec1's `adopted`
    key (an index adopted across methods) was withdrawn before any node ran it:
    one author is one index, nothing to adopt.
- **RULE 1 carry.** A new author whose outputs on the campaign's sample are
  byte-identical to the scored ones takes the scored counts, saying so
  (`carried_from`). No new campaign is needed.
- **Another sister's index** is taken by `hold collection refit <her>
  --reliability-of <sister>` where the two share the author: its pooled
  entries (`stratum` {}), byte for byte. A stratum names the other source's
  own record fields and is not taken. Another author is refused, naming the
  tags that differ.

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
  - **An entry's sample** is drawn from the records that TAKE it: its
    stratum minus its more specific strata. A sampled unit is counted in
    the most specific entry it matches, never in two (the Image session,
    2026-12-07: the 30 statues count in `{Asian Art, Sculpture}` only;
    `{Asian Art}` is drawn from the department's other objects).
  - **The value read.** A stratum's value is the one the source record
    stated in the snapshot the method read (`step_of.snapshot`; a claim's
    own source snapshot for an annotations collection). A department the
    source later renames is a new value with no index; no mapping between
    names is kept, and a claim keeps the R of the stratum it was read in.
  - **A derived field.** A stratum field may be a NAMED, versioned
    derivation over the source record's own fields, written
    `derive:<name>@<version>`, e.g. `derive:work-century@1`: the century of
    the work's year as app/ask/reading.py `year_of` reads it from the record
    (`first_published`, else the authors' dates and the summary's century).
    It lives in the platform image, is deterministic, reads the record
    alone, and a change bumps its version, so its values are a new key
    (invariant 3's rule, applied here). A free expression is never a field
    (the Gutenberg-data session's Q1, option a).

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
  the percentile interval. It is a pure function of the entry, fixed byte
  for byte in 09 §9.3 (`reliability`), so every reader computes the same
  interval, as invariant 4 (5) asks of an order (the Image session,
  campaign 1, 2026-12-07: Arms and Armor 82.6 [77.3, 87.5]).
  - Its seed is `H(method ‖ C(stratum) ‖ C(units))`, C being the canonical
    JSON text and `H` 09 §9.1's one concatenation: SHA-256 over the canonical
    JSON array of the three strings. *Fixed 2026-12-12* (gutenberg-data): the
    reader had joined the three byte strings end to end, the very form §9.1
    forbids; an interval recorded before that day was drawn under it. The
    same counts give the same interval in any collection and in a review. *Amended 2026-12-07 (Gutenberg-data's Q2):* the first text
    put `collection_id` in it, which moved the interval of counts carried
    unchanged into a re-created collection.
  - Its draws are an HMAC-SHA256 stream in counter mode, the construction
    of NIST SP 800-108's KDF in counter mode with its input reduced to two
    counters (the standard's label and length fields carry nothing here),
    and §9.1's sampler's own HMAC-SHA256: resample r's stream is
    HMAC-SHA256(seed, u32be(r) ‖ u32be(b)) for b = 0, 1, … (its message the
    eight bytes of the two counters, not §9.1's `H`), read as 8-byte
    big-endian words; draw j is word j mod m. Measured 2026-12-07 in plain
    Python: 0.3 s for 30 units, 14 s for 1,000. It is a pure function of
    the entry, so a reader computes it once and keeps it as derived data
    (invariant 6), keyed on the entry's bytes.
  - A unit with no claims is left out before the draw; m counts the rest.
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

- A machine claim shows its R: "accuracy 82.0 % (77.0–88.0 %, 14 units)",
  or "accuracy not measured" (*amended 2026-12-13*, the operator's word;
  built for a step-sister's text, `described.accuracy`, app/hold/reliability.py
  `accuracy`). Declared reviews are listed under it (not built).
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

## 8. met-described's default (2026-12-08)

The first entry written, whole in `docs/notes/reliability/met-described-2026-12-08.json`
(`hold collection refit met-described --reliability` reads it; its units are the golden
test's, `tests/fixtures/reliability/`):

- `method` sha256:0accbd10…9978, H of her `step_of.method` (check v3) as her
  Codex holds it on the node; `stratum` {} (the operator: "let's group all the
  scores and use that value"); `rubric` sha256 9eb43bdb…; `scored` 2026-12-08;
  `carried_from` null.
- `sample` "met-campaign-1+met-campaign-2", `seed` null: two draws, neither by
  §9.1's sampler. Campaign 1 (2026-12-07): 88 objects held on view, up to 10
  per department (4,469 candidates). Campaign 2: 133 public-domain objects, up
  to 10 in each of 14 departments (three drawn objects not held, replaced by
  the next drawn). `units` are campaign 1's in its draw order, then
  campaign 2's.
- WHAT WAS SCORED: her production readings over the 221 (the `--only` pass,
  snapshot 2026-11.01). Her first readings equal the campaign's, byte for byte,
  on all 219 objects that had one (two campaign-2 objects were read again).
  170 corrected texts equal the texts scored before: their counts are carried
  (RULE 1, per unit). The 51 others were scored afresh, with the same rubric,
  by a new scorer pass; part of their move (R 76.6 → 80.5) is the scorer's.
- R 80.9 [79.6, 82.1] (3533/4369; bounds 1178/1479, 3581/4361 under §5's
  seed; 3502/4399, 3681/4484 under the joined bytes before 2026-12-12, shown
  the same);
  good/(good+wrong) 89.9.

Pooled against weighted (Architecture, from the same counts; outside the
Codex, which holds the pooled entry alone):

| | R |
|---|---|
| pooled, 221 objects | 80.9 |
| mean of the 19 departments' R, equal weights | 81.1 |
| the same, weighted by objects sampled | 81.0 |
| departments' range | 76.4 (Egyptian Art) – 86.4 (European Sculpture and Decorative Arts) |

The difference, 0.2 points, lies well inside the interval.

Re-keyed on her author (2026-12-12, §3): `hold collection refit met-described
--reliability-of met-described`. Counts, sample, rubric and date unchanged.
R stays 3533/4369. The interval's seed takes `method` as its text (§5), so
the bounds are recomputed from the new key: under twelve other keys the
shown interval is [79.6, 82.1] every time.

## 9. louvre-described's default (2026-12-12): the same author

The operator, through München: "Use the same reliability index of the Met
described"; then the operator's words in §1 (the index is the author's).

- Her descriptions are written by the Met's describer with the Met's prompt:
  one author. Her entry is met-described's §8 entry, byte for byte, keyed on
  that author (`hold collection refit louvre-described --reliability-of
  met-described`). R 80.9 is the author's error rate, measured on the Met's
  objects.
- Her check reads the Louvre's own fields (makers, `extra.dateCreated.*`,
  `extra.displayDateCreated`). It moves no key (§3). A Louvre campaign scored
  with the same rubric would arrive as a review (§6), beside this default.

## 10. The rule for every machine-made content (2026-12-12)

The operator's words are in §1; the rule is in CLAUDE.md and 02 §2.10.
- It covers what a model or a MATCHER writes. A matcher is a program whose
  error rate is measured the same way. It covers content held and shown, not
  an answer composed at ask time.
- Embeddings are outside it: the calibration gate measures them.
- A maker's per-claim `confidence` (09 §9.5) stays in the bytes; it is not R.

What complies, and what does not yet (audit of main 31992c4d):

| Content | Author named | R measured | Gap |
|---|---|---|---|
| met-described, louvre-described descriptions | yes, in the Codex (one author per sister) | yes, the Met's 221-unit campaign (§8) | the per-record tag (step-sister-authors-amendment.md) before a second author writes into a sister |
| same-title claims (gutenberg-same-title v2) | yes, `method` | 60/60 read-through, held only as `confidence` | an index entry: annotations at version 14 |
| classical matcher tiers (tools/annotations_from_matches.py) | yes | right/checked per tier, as `confidence` | the same |
| gutenberg-editions (Wikidata tier) | yes | 30/30 hand-check, as `confidence` | the same |
| gutenberg-data statements and relations (models) | yes | the blind test (gutenberg-data-reliability.md), in the pilot's files | the same |
| language-stage (historical-markers matcher) | yes | NO: 0.8 / 0.9 set by hand (app/ask/historical.py) | a campaign; "not measured" until then |
| book summaries (app/ask/summarize.py, served by app/surfaces/api.py) | NO | NO | an author, a campaign; held in the source's manifest, not as a derived work (02 §2.7) |
| tags, communities | no producer yet | — | the rule applies when one is built |

Nothing shows a number today: no page shows `confidence`, and R is not yet
on the page (§7). Build order:
1. Annotations collections at version 14 (09 §9.3 keys them on the claim's
   `method`), so the measured campaigns above become index entries.
2. R on the page beside each machine-made item, "not measured" otherwise
   (§7).
3. Campaigns for the historical-markers matcher and the book summaries, and
   the summaries' author.
4. The per-record author tag in step-sisters.
