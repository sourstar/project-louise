# Images follow the text: no image left behind a snapshot

*Design note, 2026-12-24. Written before the code (operator: "Write the design note before any code").*

## 1. The order

The operator, 2026-12-24, relayed by München:
- "A for all the collections holding images, then it must become automatic to list both text and
  images".
- "I want that a scanning finds all the images left behind, to be in a "by the book" status. Then
  when the worker embeds also the images they will be embedded. What I want in the meantime is to
  start the indexing."

The meantime is the live updates of the Louvre and the Met, run once held-figures-kept c890353b
is live. This note is the rest: what makes it automatic.

## 2. Why the images fell behind (the code, read)

**Two paths.**
- Text is embedded from the corpus as the worker parses it, through the manifest.
- Images are embedded only from a SNAPSHOT. Their bytes reach the SHARD's figure containers at
  the records build (figure-embeddings.md D2/D3), and the figures keeper reads the newest snapshot
  (figures-embed-stage.md).
- So an image is embedded only once a snapshot lists its record.

**The Louvre on 2026-12-24.**
- The text side covered 500,693 objects.
- Its one snapshot (2026-11, made 12-17) held 15,244 records, with 36,635 images, all embedded.
- Its live update failed on the records step on two nights: "records with figures are not reused
  from held parts". The Met failed the same way.
- That error is fixed by e1b4cc8e/c890353b. After two more nights it would have waited for a
  human (MAX_TRIES = 3).
- Even working, the live chain makes a snapshot within the period only every 7 days
  (`update.WITHIN_EVERY`). So an image can trail its text by a week.

## 3. The operator's answer: one alignment by hand, no nightly rule

The operator, 2026-12-24, typed in the architecture session: "The Louvre and the Met nightly
snapshot: do it once manually to align the images; this is a one time alignment. The images are
behind only because their embedding has been added subsequently."

**One alignment, by hand.** Once held-figures-kept c890353b is live, München runs the live update
of the Louvre and of the Met once (`hold collection update <name>`). Its snapshot within the period
lists every document the corpus holds, and the figures keeper then embeds the new images, reading
only the parts its cursor has not finished.

**After that, the weekly cycle.** The live chain keeps its snapshot within the period every
WITHIN_EVERY (7 days), unchanged. A nightly snapshot that follows the corpus (F1/F2 of the first
draft, 75a0938c) was taken out: the lag was a one-time effect of adding the image embedding after
the text, not a recurring one.

**What stays.** The card's image line names the documents no snapshot lists yet
(`collection_card._images_behind`: the cached snapshot and the cached counts, never a part read),
for example "485,449 documents are not in a snapshot yet (…): their images are embedded after the
next snapshot". A failed update already shows on the card, with its step and error
(`update.describe`, the `err` badge).
