# Correcting a part's vectors — DRAFT for the operator's review

*The operator, 2026-12-06. The proposal, verbatim in substance:*
1. *A peer that finds anomalies in a downloaded part re-embeds the whole
   part, creating a corrective "promotion".*
2. *Each other peer can get it and verify it themselves.*
3. *If the anomaly is confirmed, they adopt and propagate it; if not, it
   is dropped.*
4. *A peer that finds it only partly correct can signal it, or drop it.*
5. *That peer can seed its own correction from step 1.*

*"A peer can adopt an arbitrary blacklist to block peers known for being
malicious."*

*Then: "Your proposal 'an exact check for a corrective bundle' is what I
actually meant."*

*On silent dropping:*
- *"As a first action notify the mismatch to the seeder … the seeder might
  then compare with a CPU produced embedding only (a single CPU made vector
  is enough as a canary). A safety measure must be implemented to avoid that
  an heavily quantized embedder is producing a swarm of false alarms."*
- *"Second action after the full re-embedding of the part is to seed a
  corrective patch tagging the defective patch, so that a third peer can
  fetch the most recent and check (from the timestamp it is possible to
  judge if the first producer had the time to check and stop seeding or not
  (malicious vs unaware))."*
- *"The heavy quantization affects the CPU canary as we have already found
  out. Also a peer willing to notify an anomaly shall reembed a canary
  beforehand."*
- *Settled the same day: "anything below half precision is not shareable"*
  (04 §4.4, built: app/share/precision.py). So every space this note
  concerns is 16- or 32-bit.

NOTHING IS BUILT, and docs/01–09 do not change until the operator has
reviewed this note.

## 0. Terms

| term | what it is |
|---|---|
| part | a slice of a snapshot's records (02 §2.2) |
| bundle | one producer's vectors for a part, signed (09 §9.7) |
| **corrective bundle** | the operator's "corrective promotion": a bundle of a whole part, re-embedded, that names the bundle it corrects. It needs NO new snapshot, since the records do not change. |
| **canary** | ONE chunk named as wrong, embedded on the encoder's CPU twin (`app/rage/reference.py` `twin`) |
| **the line** | the CPU review line of the space's weights, `embedder.cpu_review_line` (near-exact-runs.md §2): 0.995 or stricter. Only 16- and 32-bit spaces are shared (04 §4.4), so no shared space has a quantized level's looser line. |
| notifier · seeder · producer | the peer that found the anomaly · the peer it fetched the bundle from · the peer whose key signed the bundle. The seeder may be the producer or a peer that adopted the bundle. |

## 1. What exists today, and what changes

| today (03 §3.5, 04 §4.5, 09 §9.8) | amended |
|---|---|
| Any peer may embed a part and publish its own bundle. | Unchanged. A corrective bundle is such a bundle that also names the one it corrects (§3). |
| T3 re-embeds 16 chunks of an incoming bundle. T4 re-embeds every chunk a search cites. | Unchanged. They are how a notifier finds an anomaly. |
| A second bundle for the same chunks is compared and attested, NOT stored, unless the first is flagged ("duplicates are checks"). | A corrective bundle that passes the EXACT CHECK (§4) takes the corrected bundle's place on that peer. |
| A reproduced miss is a `forgery` proof and burns the producer's key at once on that peer. | The bundle leaves search at once, as before. The key is burned only after a window, if the producer keeps offering the bundle (§5). |
| A peer whose own vectors are wrong publishes `withdraw`. | Unchanged. It is what an unaware producer does once told. |
| The trust list's deny (`hold key trust`, 07 §7.3) | Unchanged. It is the operator's "arbitrary blacklist". |

## 2. The canary, and why its bar is the space's line

For quantized weights, llama.cpp's CPU path rounds the activations to 8
bits before the dot product; a card's path does not
(near-exact-runs.md §2, measured): a correct card vector of a 4-bit
space sits about 0.991 from its CPU twin. That gap is why a space below
half precision is never shared (04 §4.4, operator 2026-12-06). So:
- every space a canary is judged in is 16- or 32-bit, and its line is
  0.995 or stricter, never one constant: the space's own
  `cpu_review_line`;
- the swarm of false alarms from a heavily quantized embedder cannot
  start: its vectors never reach a peer.

The verdict on one chunk compares cosines, never bytes. Two CPUs (AVX2
and AVX-512, say) need not give the same bytes.
- **confirmed** when the held vector falls below the line against the
  CPU vector, AND a card vector of a gated run reaches the line against it;
- **refuted** when the held vector reaches the line against the CPU vector.

The canary chunk is the SHORTEST of the chunks named, the cheapest to
embed on a CPU.

## 3. The sequence

1. **The notifier checks itself first** (operator: "shall reembed a canary
   beforehand").
   - Its T3, T4 or exact check finds chunks whose held vector misses its
     card vector at the space's tolerance.
   - Before sending anything, it embeds the canary chunk on its CPU twin.
   - If its OWN card vector misses the line, the fault is its own run. It
     sends nothing, and its run goes back to the gate (03 §3.3).
   - Otherwise it sends the NOTICE to the seeder. The notice is the
     failing `vectors-sample` attestation (it already names the failed
     chunk ids), with a new detail `canary`: `{chunk_id, cpu: <H of the
     CPU vector>, line, mine: <cosine>, theirs: <cosine>, twin: <the CPU
     twin's build>}`.
   - The notice is sent to the seeder first and published like any
     attestation.
2. **The seeder answers with its own canary.**
   - It embeds the same chunk on ITS CPU twin.
   - If CONFIRMED, it stops offering the bundle at once.
     - The producer publishes `withdraw`. Nothing is burned.
     - A peer that only re-seeded drops the bundle and forwards the
       notice to the producer. It is never burned: the bundle carries
       the producer's signature, not its own.
   - If REFUTED, it publishes its canary in answer, and ignores further
     notices from the notifier's run until that run passes the gate
     again. One broken or dishonest run costs each seeder at most one
     CPU canary.
3. **The notifier re-embeds the whole part** with its gated run and seeds
   the CORRECTIVE BUNDLE.
   - Its header names `corrects: <bundle id>` and the chunk ids found
     wrong (09 §9.7).
   - Re-embedding the whole part keeps one producer and one run per
     bundle, as every bundle has.
4. **Any third peer fetches the newest bundle first, and trusts it for
   nothing**: it runs the exact check (§4) before adopting it.
5. **The burn waits** (§5).

## 4. The exact check of a corrective bundle

1. Compare the corrective bundle with the bundle it corrects, chunk by
   chunk (cosine on the CPU, no model). Where they agree within the
   space's tolerance, the chunk is settled.
2. Where they disagree, re-embed the chunk with this peer's gated run.
   The vector this peer's run reaches settles it. At least one settled
   chunk is confirmed by a canary at the line before anything is
   adopted.
3. If EVERY disagreement settles for the correction, it takes the
   corrected bundle's place for search and serving.
4. If ANY disagreement settles for the corrected bundle, the correction
   is partly wrong (operator's step 4: "replacing some wrong vectors with
   other wrong vectors"). It is not adopted, its corrector gets a notice
   (§3 step 1, with this peer as the notifier), and this peer may seed
   its own correction (step 5).

The cost grows with the disagreement, never with the part. So a partly
wrong correction stops at the first peer that checks it (the operator's
"darwinism"). Today's 16-chunk sample cannot promise that: with 1 % of a
part's vectors wrong, it passes each peer about 85 % of the time
(0.99¹⁶).

## 5. Unaware or malicious: the window

- **Search is safe at once**: each peer drops the defective vectors
  from search when its own canary confirms them, as today.
- **The burn waits 24 hours** (Architecture's default, stated 2026-12-06).
  A peer burns the producer's key only if all of these hold:
  - the producer has signed something since the notice — a digest
    (09 §9.9) or an attestation — so the notice evidently reached it;
  - 24 hours after that, its signed digest still offers the bundle;
  - it has published neither `withdraw` nor a refuting canary.
- Timestamps are declared, and a notice may go undelivered, so they are
  EVIDENCE, never proof. The window only decides when the burn comes,
  never whether the vectors stay out of search.
- An unaware producer withdraws within the day and is never blamed. A
  re-seeder is never burned.
- `hold key trust --restore` still lifts a burn.

## 6. What the spec gains, once approved

- 03 §3.5:
  - the canary at the space's line, and the notifier's self-check;
  - the exact check;
  - the window replaces the immediate burn.
- 04 §4.5: a corrective bundle that passes the exact check replaces the
  one it corrects ("duplicates are checks" gains the settling).
- 09 §9.7: `corrects` in the bundle header.
- 09 §9.8: `canary` in the `vectors-sample` detail block.
- 07 §7.3: `hold vectors notices` lists the notices sent and received.
- Code, after approval, each with its tests:
  - the canary (CPU twin through `app/rage/reference.py`, line through
    `embedder.cpu_review_line`);
  - the notice and its answer;
  - the corrective bundle's header;
  - the exact check in the import ladder;
  - the window in the burn.
