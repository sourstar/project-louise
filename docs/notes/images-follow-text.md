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

## 3. The design

**F1. The live chain follows its corpus at night.** A snapshot within the period is due when the
corpus holds documents the newest snapshot was not built beside:
- the manifest's stored count of documents in scope (`status.read_stored`, one indexed row, never a
  scan) differs from the count recorded at the newest snapshot's build;
- before the first build that records it, the count is compared with the snapshot's own `records`;
- and at most once every `UPDATE_FOLLOW_EVERY_S` (default 1 day, configurable), against
  WITHIN_EVERY's 7 days.

The count decides only WHEN to look again (CLAUDE.md, "a file's change is judged by its content").
The records build then judges each line by content. It carries every unchanged line without
reading an image (`rage.unit_parts`) and parses only what is new or changed. A build that finds
nothing changed makes no snapshot ("nothing changed", as today). It records the count it was built
beside, so a count that never matches the records cannot make a build every night.

**F2. The count is recorded with the build.** The live chain's records step stores `corpus_docs`, the
stored count read before it built. That count stays with the finished update's `last` line
(`_last_of`), the one F1 compares.

**F3. The card says what is left behind.** The figures row gains:
- `snapshot` (its id), `snapshot_records`, `corpus_docs` (with the time it was counted);
- `behind`: corpus_docs − snapshot_records, where positive.

It reads, for example: "485,449 documents are not yet in a snapshot: their images are embedded
after the next one". The live chain then adds "tonight", and a dated chain "with its origin's next
run". All of it comes from the cached snapshot (`seeder.cached_snapshot`) and the stored counts, so
the card reads no part.

**F4. A failed update is a defect on the card.** It is already one: `update.describe` names the step
and the error, and the badge is `err`. Nothing to build.

**The scan the operator asked for** is F1, run by the update keeper every night, plus the figures
keeper's `due` and its part cursor:
1. Every document the corpus holds that no snapshot lists is brought into the next one (F1).
2. Every image a snapshot lists and the table lacks is embedded by the next figures pass, which
   reads only the parts it has not finished (the cursor).

There is no hand step at either end.

## 4. Pros and cons

| | pros | cons |
|---|---|---|
| F1: nightly, when the count moved | images trail text by at most a night; no build when nothing moved | a records build each night the corpus grows: cost = its new records plus a check of each held line (to measure, §6) |
| keep WITHIN_EVERY's 7 days alone (today) | one build a week | an image trails its text by up to a week, and longer after any failure |
| embed images from the corpus, outside snapshots | no lag at all | a second home for figure bytes and ids beside D2/D3, figures unverifiable against a record; rejected |

## 5. Standard

The incremental build is the existing one: records build's carry by content, the delta snapshot.
Triggering on a cheap watermark and verifying by content is a change-data-capture high-water mark.
Not taken: a CDC log of the manifest (SQLite's session extension), which would name the changed
documents exactly. It is worth adopting if the nightly build's check of held lines proves costly.

## 6. scheduling.md §6

Numbers owed by München from the first live updates after c890353b (BEFORE):
- the records build's time and CPU on the Louvre's ~485k new records;
- the same on a night with few new records (the steady cost F1 adds).

AFTER: the nightly builds' lines. The update keeper runs at night, one collection at a time, as
before. Nothing new runs by day.
