# Empty documents settled in wide reads (D2b, 2026-12-24)

## 1. What is seen on the node

München's reading, 2026-12-24. Both manifests, rowids 27,545,000–27,565,000, in-scope rows:

| collection | empty rows already settled | empty rows still waiting | real articles pending |
|---|---|---|---|
| wikipedia (bge-m3) | 19,668 | 0 | 47 |
| wikipedia-nemo | 5,138 | 14,530 | 310 |

"Empty" here means `chunks` 0, `tokens` 0 and `fts_version` 1.

- wikipedia-nemo's rounds take 6,000–23,000 documents but embed only about 1,000–1,500 chunks.
- In the py-spy of 04:20Z, 3 of 10 samples of its producer were in `held_chunks` and 2 of 10 in `_backfill_rows`.
- wikipedia crossed the same redirect stretch on 10-30 and 11-01. wikipedia-nemo is crossing it now.

## 2. Why

The stream (`worker_embed._embed_parallel`) reads candidates one group at a time:
`group = max(window × 2, EMBED_BATCH_DOCS)`, about 128 documents.

Each group costs three things:
- one candidate read;
- one held read (`held_chunks`: a Lance search over the fragments the index does not cover yet);
- one `BEGIN IMMEDIATE` transaction to mark its empty documents done (`settle_empty`).

A group that is all redirects is settled and the loop reads the next one. So 14,530 empty rows cost about 113 of each, all on the stream's own thread. While that thread settles, it refills no slot: the documents in flight finish, their slots stay empty, and the encoder waits.

## 3. The change

The read widens while the reads come back mostly empty, and narrows the moment they do not:
- When at least three quarters of a read were empty and settled, the next read is twice as wide, up to `EMBED_SETTLE_READ_MAX` (4096, configurable).
- Any other read brings the width back to the group.
- Only the empties are marked: one held read and one transaction for each wide read.
- Of the real documents a wide read finds, the stream takes a group into its queue. The rest are given back to the selection (taken out of `seen`) and read again at the next refill. Nothing is held in memory beyond a group.

**What it costs, measured** (München, 2026-12-24, wikipedia-nemo read-only from rowid 27,545,408, warm; the
mark here on a 300,000-row manifest, `mark_embedded` in one `BEGIN IMMEDIATE`):

| one read of | the selection | `held_chunks` | the mark | for each empty row |
|---|---|---|---|---|
| 130 (today's group) | 0.000–0.002 s | 0.010–0.011 s | ~0.0014 s | ~0.2 ms with the stream's turn |
| 4,096 | 0.012–0.013 s | 0.125–0.129 s | ~0.035 s | ~0.04 ms |

So a stretch of 14,530 empty rows costs about 3 s of the stream's thread today and about 0.6 s after: about
113 rounds of reads and transactions become about 9 (130, 260, … 4,096, then 4,096 each). Against a 120 s
round, that is under 5 %. **It is not the card's idle** (65.7 % busy over the same hour, Nemotron the only
encoder): that needs its own reading. It is built anyway, because a known speed-up is built (CLAUDE.md,
performance), and it costs no correctness.

What a held read does for each document stays the same.
- A document that still holds vectors is never settled, so its delete still removes them (`settle_empty`'s own rule, unchanged).
- The candidate SQL is the same; only its LIMIT is larger. Its plan, read and timed at 128 and 4,096, goes in the commit message (scheduling.md §6.3).

**Why not a separate pass ahead of the stream.**
- A second writer would contend with the stream's writer for the manifest.
- It would need its own cursor, idle rule and pause handling (§6.6, §6.10).
- This change keeps one reader and one writer. A redirect stretch simply costs fewer round trips.

**Why not the sister's marks** ("sisters share everything").
- wikipedia-nemo's own rows already say they are empty, at the same `fts_version`, because the sisters share the text index. Nothing needs to be borrowed.
- What makes each settle cost is the held read and the transaction, and both belong to this collection's own table.

**The standard.** Batching, which spreads a fixed cost per call over many rows. The doubling is TCP slow start's (RFC 5681 §3.1): exponential growth to a cap, back to the start on the first read that is not mostly empty.

## 4. What it does not change

- What is selected, and in which order.
- What a real document goes through.
- The first group of a stream.
- The deferral and stop rules.
- A collection without empty documents: its reads stay one group wide, because no read is three-quarters empty.
