# Gutenberg at parser 13: the re-creation (runbook for München, 2026-12-07)

*The operator: "B1", and to München, "Include parser 13". NOTHING HERE RUNS WITHOUT THE OPERATOR'S WORD. Every
deletion is the operator's yes, with the size its dry run prints.*

## What changes

- Parser 13 adds `extra.marks` to every EPUB-form record (docs/notes/gutenberg-structure.md, "Version 2"). That is
  a new `extra` key, so a new `collection_id` (09 §9.5): a re-creation (RULE 1).
- `content_hash` is the title and `sections` only (app/hold/records.py `content_hash`), and parser 13's text is
  parser 12's byte for byte (159 books). So `dev carry --reconcile` keeps every vector, except for books whose
  file the mirror has changed since the last snapshot: those are embedded again, as a build by the book would.
- The space does not move: the parser is not part of `space_id` (09 §9.3).
- Deploying 10e73381 changes nothing by itself: `GutenbergSourceV12` (`at_parser_version(12)`) parses every
  Codex that names 12 as before.

## 1. Which collections

| collection | on parser 12? | what happens to it |
|---|---|---|
| gutenberg (Qwen3, Q4_K_M, not shareable) | yes | its index is read by gutenberg-nemo, see below |
| gutenberg-nemo (Nemotron, case-J encoder-side sister) | yes | re-created at 13 |
| gutenberg-book-editions (annotations) | no records of its own; its Codex names its target's `collection_id` | re-created against the new target (step 10) |

**The obstacle.** gutenberg-nemo reads gutenberg's text index where it lies (`gutenberg/index`, 54 GB, by her
placement; app/hold/text_index.py). The parser is part of the index identity, so the two must be on one parser for
her to read it.
- `dev carry gutenberg … --rebuilt` refuses to move an index a sister reads (hold/carry.py), and so does
  `rename`.
- `hold collection unshare gutenberg-nemo` resets her and re-indexes all ~79,658 books.
- No route is built that re-creates a writer and her reading sister together and places her on the new
  writer's index. Re-making her by case J from the new gutenberg embeds ~7.8 B tokens again (12-15 card-days).

**The route on built and tested steps** (the operator's choice, below): forget gutenberg (Qwen) first. Its
forget hands its index to gutenberg-nemo by RENAME (`text_index.hand_over`), which makes her its writer. Then
gutenberg-nemo is re-created alone by A1c, as wikipedia and pubmed were. This is the plan of 2026-11-08 ("we
re embed Gutenberg with nemo to get rid of one model in memory"), brought forward. It is safe once
gutenberg-nemo has embedded every document: until then, search loses the Qwen vectors of the books she has
not reached.

## 2. The steps

Heavy passes (H) run in their own memory-capped container under `deploy/supervise-pass.sh`, never by
`docker exec` in the worker. The rest are short (S).

**0. (S, read only) the facts this needs**

```bash
louise hold collection show gutenberg-nemo         # embedded n / N; parser 12; latest snapshot S_n; reads gutenberg/index
louise hold collection show gutenberg               # parser 12; its readers: gutenberg-nemo alone
louise hold collection show gutenberg-book-editions # its target and pin; its latest snapshot
louise hold collection forget gutenberg --dry-run   # what goes and its size; what is HANDED (index, origin)
df -h /data "$SHARDS_ROOT" "$LOUISE_CACHE_DIR"
```

Go on only if gutenberg-nemo shows every document embedded and the forget's dry run names her as the one
reader of the index.

**1. (S) After the deploy**, the live sister still parses at 12:

```bash
louise hold check gutenberg-nemo --checks records-vs-origin --origin <gutenberg's corpus>
```

**2. (S) Pause:**

```bash
louise node pause gutenberg && louise node pause gutenberg-nemo && louise node pause gutenberg-book-editions
```

Resume each with `louise node resume <name>`.

**3. (S) Keep book-editions' claims** (its Codex names gutenberg's `collection_id`):

```bash
louise hold annotations claims gutenberg-book-editions --out /data/tmp/gutenberg-book-editions.claims.jsonl
```

**4. (S) The corpus.** If step 0's dry run says gutenberg-nemo reads the corpus through `gutenberg/`:

```bash
louise dev carry gutenberg gutenberg-nemo --share-origin --yes
```

**5. (S, the operator's yes, with the sizes of step 0) Forget gutenberg:**

```bash
louise hold collection forget gutenberg --yes
```

- It removes gutenberg's parts and snapshots, its manifest, and its Qwen vector table (19 GiB on 2026-11-27).
- It hands gutenberg-nemo the 54 GB index by rename, and the corpus too, if step 4 linked it.
- Check: `louise hold collection show gutenberg-nemo` reads her own `index/` and is no longer "withheld".
- **This step cannot be undone.** That is why it comes after step 0's checks.

**6. (S) The new Codex**, gutenberg-nemo's own, with only the parser and the image changed:

```bash
python -c "import json,sys; c=json.load(open(sys.argv[1])); c['parser']['version']=13; \
  c['toolchain']['platform_image']=sys.argv[2]; c.pop('collection_id',None); \
  json.dump(c,open('/tmp/gutenberg-nemo13.json','w'))" /data/collections/gutenberg-nemo/shard/codex.json <deployed image digest>
louise hold collection create --recipe /tmp/gutenberg-nemo13.json --name gutenberg-nemo.next \
  --encoder <url> --query-encoder <query url> --api <api> --embed-model <m> --query-model <q>   # collections/gutenberg-nemo.toml [encoder]
louise node pause gutenberg-nemo.next
```

**7. (S) Carry the manifest, text index and vector table, MOVED:**

```bash
louise dev carry gutenberg-nemo gutenberg-nemo.next --rebuilt          # dry run: same space; differs in parser and image only
louise dev carry gutenberg-nemo gutenberg-nemo.next --rebuilt --yes
```

A refusal naming anything else means STOP. The carry also carries her collection file (`embed` off), her
`state/ack.json` and her origin link.

**8. (H) The records**, every book parsed at 13 from the corpus (there is no `line_moved_since` for
gutenberg: an EPUB line always moves, since it gains `extra.marks`):

```bash
deploy/supervise-pass.sh louise hold records build gutenberg-nemo.next --corpus <gutenberg's corpus>
louise hold snapshot create gutenberg-nemo.next                          # (S)
```

- Time: the parser-12 build of 2026-11-19 (79,658 books) is the measure. Its log is on the node.
- `records build` writes `validation.json` itself. A stop exits 130 and a rerun resumes.

**9. (S) The vectors:**

```bash
louise dev carry gutenberg-nemo gutenberg-nemo.next --reconcile --yes
```

Expect every document whose `content_hash` did not move to keep its vectors. "N to embed again" is only the
books the mirror changed since S_n; that N is the number to report.

**10. (S) The checks, before use:**

```bash
louise hold check gutenberg-nemo.next --checks roots,records,chunks,records-vs-origin,vectors-sample \
  --origin <gutenberg's corpus>
python -m tools.measure.gutenberg_structure_census --collection gutenberg-nemo.next --out /tmp/census13 \
  --expect tools/measure/gutenberg_structure_expected.json
```

- The record count equals S_n's, and each part's `chunks_root` equals S_n's, except the parts holding the
  books reconcile reset.
- The census must say 119 of 119 and 4 of 4. It reads `extra.marks` from the records now, not the EPUB.

**11. (S) book-editions against the new target:**

```bash
louise hold collection create annotations --name gutenberg-book-editions.next --annotates gutenberg-nemo.next \
  --from-snapshot <gutenberg-nemo.next's snapshot> --snapshot <gutenberg-book-editions' latest> \
  --claims /data/tmp/gutenberg-book-editions.claims.jsonl --dry-run
```

- The claims name gutenberg's records, whose uids gutenberg-nemo holds alike. The dry run says whether every
  pin resolves.
- If it refuses, the method re-derives them instead: `louise hold annotations derive
  gutenberg-book-editions.next`.
- Then run it without `--dry-run`, then `louise hold config apply gutenberg-book-editions.next --set
  method=gutenberg-editions`.

**12. (S, the operator's yes with sizes) Forget the old ones, then take the names:**

```bash
louise hold collection forget gutenberg-nemo --dry-run            # her old parts; the corpus KEPT (.next reads it)
louise hold collection forget gutenberg-book-editions --dry-run
# then each with --yes, on the operator's word
louise hold collection rename gutenberg-nemo.next gutenberg-nemo
louise hold collection rename gutenberg-book-editions.next gutenberg-book-editions
louise hold config apply gutenberg-nemo --set embed=<the mode it had>
louise node resume gutenberg-nemo && louise node resume gutenberg-book-editions
```

## 3. What is deleted

| step | what | size |
|---|---|---|
| 5 | gutenberg: parts, snapshots, manifest, Qwen vector table (19 GiB) | the dry run's (step 0) |
| 3 | nothing removed; `/data/tmp/gutenberg-book-editions.claims.jsonl` written, removable after step 11 | its file size |
| 12 | gutenberg-nemo's old parts and snapshots; the old book-editions | their dry runs' |

Not deleted: the corpus, the 54 GB index (handed over, then moved), and gutenberg-nemo's vectors (moved).

## 4. Rollback

- **Before step 5:** nothing has been removed. Resume the three collections and forget any `.next` that was
  made.
- **Step 5 is the point of no return.** Qwen's vectors are gone after it.
- **Steps 6-11:**
  - The old gutenberg-nemo keeps her parts and snapshots until step 12.
  - Step 7 moved her manifest, index and table into `.next`. If 8-10 fail, `louise dev carry
    gutenberg-nemo.next gutenberg-nemo --rebuilt --yes` would move them back. That direction (13 → 12) is NOT
    tested: STOP and ask rather than run it.
  - The safer variant: run step 7 with `--copy` if the room allows (the index, 54 GB, and her table). Then
    the old one stays whole until step 12.
- **Step 8** resumes after any stop.

## 5. Not built, or open

- The route that keeps gutenberg (Qwen) AND re-creates both sisters at once is not built: a writer and her
  reading sister re-created together, and her re-placement on the new writer's index.
- `line_moved_since` for gutenberg is not built. It would let step 8 take txt/rdf lines byte for byte, but
  most books are EPUBs, so it saves little.
