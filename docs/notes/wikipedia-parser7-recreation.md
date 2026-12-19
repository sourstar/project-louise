# Wikipedia at parser 7: the re-creation (runbook for München, 2026-12-13)

**The operator's rule, 2026-12-13** (replacing "C"): "Then fucking go for cdc only for the new or updated
articles. Keep the old embeddings as long as the updated articles are not re-embedded with cdc chunker. The
articles remain searchable until then; the updated version is returned."

**Amended by the operator, 2026-12-15:** "Wikipedia rebuild: drop any embedding not fitting the smart embedding
profile if it requires rebuild effort, it will belong anyway to an outdated entry." An article the smart
selection declines (`embed_done = -1`, app/engines/embed_select.py) keeps its vectors only where keeping them costs
nothing:
- **unchanged** (step 7 `kept`): its vectors stay, as before;
- **revised** (step 7 `reset_declined`): its old vectors go, as every revised page's do, and it is NOT embedded
  again. It stays held and word-searchable (invariant 11);
- **degraded archive page of a declined twin** (step 11): no twin of it is ever embedded, so it no longer waits
  for one. It is retired as one whose twin is embedded is, once the decline is final.

*Earlier the same day: "Update wikipedia parser and proceed", then "Re-create", then "Run unattended". Steps 1–10
delete nothing of the archive layer. Step 10's forget, and step 11's retire, are deletions: each needs the
operator's own yes with its dry run's size. Run step to step without asking otherwise. Log each dry run's sizes
and report them with the outcome. STOP and report if:*
- *a command refuses or names a difference other than the one expected;*
- *step 5's dry run selects a document outside layer 1;*
- *a check of step 8 fails;*
- *a process is killed for memory (CLAUDE.md: not relaunched until its cause is known).*

## What changes

Parser 7 ([wikipedia-archive-refresh.md](wikipedia-archive-refresh.md)):
- **Tables:** a table is one line per row, each cell named by its column. A page with no table keeps parser 6's
  bytes.
- **Archive pages:** every page the dump run holds is read from the dump, with its tables and every extra, and
  cut by cdc (layer 2). Layer 1 keeps only the archive articles the run no longer holds.

What follows from it:
- The space does not move: the parser is not in `space_id`.
- Dump-layer pages without a table keep their vectors through `--reconcile`. Pages with a table embed their
  chunks again.
- **An archive page the dump holds is DEGRADED for its dump twin** (step 5), not deleted. Its vectors, text-index
  and catalogue entries stay. A search that reaches it answers with the twin's record (app/ask/superseded.py).
  `--reconcile` leaves it as it is. The records build leaves it out.
- The twin is embedded by cdc, in the collection's `embed_select` order. Once it is embedded, step 11 removes
  the archive page. A twin declined by `embed_select` gets its archive page removed by step 11 too, once the
  decline is final (operator, 2026-12-15).
- "New or updated" is every page the dump run lists. 93.5 % were revised since the archive's cut (run 1). The
  text of the other 6.5 % still differs from the archive's: tables, and the archive's own cut, 61.8 % of rows
  kept.
- Deploying parser 7 changes nothing held. `WikipediaSourceV6` (`at_parser_version(6)`) parses the live
  collection as before.

## The steps

Heavy passes (H) run under `deploy/supervise-pass.sh` in their own memory-capped container. The rest are
short (S).

**0. (S, read only) The facts:**

```bash
df -h /data /shards "$LOUISE_CACHE_DIR"
louise hold collection show wikipedia            # parser 6, snapshot S, its readers (wikipedia-articles…)
louise hold annotations derive wikipedia-articles --dry-run     # pinned to wikipedia S?
```

Also, per language: does the pinned run have its dump on disk? A language without one keeps its whole archive
layer.

**1. (S) Deploy** the image with parser 7. Then check the live collection, which still parses at 6:

```bash
louise hold check wikipedia --checks records-vs-origin --origin <wikipedia's corpus>
```

**2. (S) The new Codex:** the live one, with the parser and the image changed:

```bash
python -c "import json,sys; c=json.load(open(sys.argv[1])); c['parser']['version']=7; \
  c['toolchain']['platform_image']=sys.argv[2]; c.pop('collection_id',None); \
  json.dump(c,open('/tmp/wikipedia7.json','w'))" /data/collections/wikipedia/shard/codex.json <deployed image digest>
louise hold collection create --recipe /tmp/wikipedia7.json --name wikipedia.next \
  --encoder <url> --api <api> --embed-model <model>        # collections/wikipedia.toml [encoder]
```

**3. (S) Pause both:**

```bash
louise node pause wikipedia && louise node pause wikipedia.next
```

**4. (S) Carry the manifest, text index and vector table, MOVED:**

```bash
louise dev carry wikipedia wikipedia.next --rebuilt          # dry run: same space; parser and image differ
louise dev carry wikipedia wikipedia.next --rebuilt --yes
```

A refusal naming anything else means STOP.

**5. (S) The superseded archive documents are degraded for their twin, then a scan at 7:**

```bash
python -m tools.wikipedia_supersede --collection wikipedia.next                   # dry run: counts
python -m tools.wikipedia_supersede --collection wikipedia.next --apply --scan
```

- Each superseded archive document goes to `in_scope` 3, `degraded.by` its twin `wikipedia:<dump id>`.
- It writes the manifest only and deletes nothing.
- `--scan` then lists the pages the dump now reads, the twins.
- A stop exits 130, and a rerun takes the rest.

**6. (H) The records:** every page parsed at 7.

```bash
deploy/supervise-pass.sh louise hold records build wikipedia.next --corpus <wikipedia's corpus>
louise hold snapshot create wikipedia.next                       # (S)
```

- Time: the last full parse of wikipedia is the measure.
- A stop exits 130, and a rerun resumes.

**7. (S) The vectors:**

```bash
louise dev carry wikipedia wikipedia.next --reconcile          # dry run: the counts below, nothing moved
louise dev carry wikipedia wikipedia.next --reconcile --yes
```

Expect to keep: every dump-layer page whose `content_hash` did not move, declined ones included. Expect to embed
again:
- the pages with a table;
- the pages Wikimedia revised since S.

Of those, `reset_declined` are pages the selection declines (operator, 2026-12-15). Their vectors go and they are not
embedded again. They stay held and word-searchable. Report this count apart. It goes in the withdrawal counts by reason.

Expect `degraded`: step 5's count, left as they are, vectors kept. The twins are new documents and embed in
`embed_select` order.

Report the numbers.

*Done 2026-12-15 21:06:56Z, exit 0, last rowid 103,087,063 (München). Every count equals the dry run's:*

| kept | reset | reset_declined | rehashed | rederived | degraded |
|---:|---:|---:|---:|---:|---:|
| 30,865,510 | 22,506,939 | 157,945 | 22,326,962 | 22,506,939 | 21,877,657 |

*Speed.* The first build ran at 2,033 rowids/s and 52 resets/s. That projected about 30 h, with ~94 % of the
resets at rowid ≥ 80 M. A 60 s py-spy put 92 % of the time in the two tantivy commits paid per 500-rowid window:
`catalog.delete_rows` 65 % and `fts.delete_books` 27 %.

`reconcile-speed` (b505e982, live in dc1f5b2 at 20:27Z) closes a window at 20,000 rowids or 5,000 changed documents.
It also deletes up to 5,000 Lance ids at a time. After it:

| Region | Rowids/s | Resets/s |
|---|---:|---:|
| Sparse (46.6 → 81.1 M) | 57,436 | 570 |
| Dense (82.0 → 83.5 M) | 15,833 | 15,833 (every row reset) |

The run from cursor 41.66 M to the end took 38 min. The second py-spy, at 82 M:

| Frame | Share |
|---|---:|
| The window's read of its rows | 28.9 % |
| COMMIT | 17.6 % |
| Mark UPDATE | 11.6 % |
| `withdraw_many` | 11.3 % |
| `catalog.delete_rows` | 5 % |
| `fts.delete_books` | 5 % |
| Lance | not visible |

What is left is the pass's own reading and writing.

**8. (S) The checks, before use:**

```bash
louise hold check wikipedia.next --checks roots,records,chunks,records-vs-origin,vectors-sample \
  --origin <wikipedia's corpus>
```

Also check one record with a table by hand: the third form ("Column: value; …").

**9. (S) wikipedia-articles follows:** its claims are the method's own, run against wikipedia.next.

```bash
python -m tools.annotations_from_wikipedia wikipedia.next --count
python -m tools.annotations_from_wikipedia wikipedia.next --out /data/tmp/wikipedia-articles.next.claims.jsonl
louise hold collection create annotations --name wikipedia-articles.next --annotates wikipedia.next \
  --from-snapshot 2026-11 --snapshot <wikipedia-articles' latest snapshot id> \
  --claims /data/tmp/wikipedia-articles.next.claims.jsonl --dry-run
louise hold collection create annotations --name wikipedia-articles.next --annotates wikipedia.next \
  --from-snapshot 2026-11 --snapshot <wikipedia-articles' latest snapshot id> \
  --claims /data/tmp/wikipedia-articles.next.claims.jsonl
louise hold config apply wikipedia-articles.next --set method=wikipedia-versions
louise hold annotations derive wikipedia-articles.next --dry-run    # "not due", pinned to wikipedia.next 2026-11
```

- Why not the exported claims (corrected 2026-12-15, twice). Without `--repin` the dry run refused at line 439, a
  pin to text parser 7 moved. With `--repin` it refused 21,755,889 ends. Every end shown was an archive uid
  (`wikipedia:79599`, `wikipedia:10000000001`, …) that step 5 degraded for its dump twin. The records build leaves
  those pages out, so no snapshot of wikipedia.next holds them. The method, run again, claims the twins instead.
- The method could not run on main between 548f039c (2026-12-14) and `wiki-versions-held`.
  `wiki_versions.from_manifest` called a reader `embed_select` no longer has. Its reader now leaves out every
  degraded document (`wiki_versions.held_documents`).
- Then 2 ends refused out of 12,441,439 claims (wiki-versions-held, 22:09Z). Both were WITHDRAWN pages: frwiki's
  and eswiki's 20261101 runs no longer held them (in scope, an error, no text), so the records build left them out.
  The reader now keeps exactly what the records build plans, by one rule (`db.makes_a_record`, used by both):
  in scope (1 or HELD 2), not DEGRADED, no error. Run `--count` and `--out` again before the create.
- No `--repin` is needed: the method's claims carry no pins, and `create` pins each one against 2026-11.
- The twins have no length yet, because only the text index writes `tokens` (10b). An item whose versions are not
  measured shows English, the method's rule for an unknown length. Once the text index has nothing left, run the
  method again and `louise hold annotations update wikipedia-articles --claims <its output>`. That update is the
  collection's next snapshot (one update a period).
- If the dry run still refuses for ends the snapshot does not hold, stop and report its count and first eight.
  Nothing is written.
- The export of the old claims (/data/tmp) was deleted on the operator's yes (5,545,704,777 B).

**10. (S, the operator's yes with sizes) Forget, then take the names:**

```bash
louise hold collection forget wikipedia --dry-run       # old parts and snapshots; the corpus KEPT (.next reads it)
louise hold collection forget wikipedia-articles --dry-run
# then each with --yes, on the operator's word
louise hold collection rename wikipedia.next wikipedia
louise hold collection rename wikipedia-articles.next wikipedia-articles
louise hold config apply wikipedia --set embed=<the mode it had>
louise node resume wikipedia && louise node resume wikipedia-articles
```

**10b. (S, read only) English first, the rest once their lengths are known** (operator, 2026-12-14: "You fucking
start anyway from english articles, it is more than enough to keep the card busy until we don't know the dize of
the non English articles"; app/engines/embed_select.py).
- The scan added the ~21.9 M dump twins with no length: only the text index writes `tokens`.
- The encoder starts at once on every English article, and on what the lengths already decide.
- An item with an article still unmeasured holds back its non-English articles (`waiting`).
- The pass is redone by itself once the text index has nothing left. The waiting articles are then given back or
  declined on their lengths.

```bash
louise dev embed-select wikipedia            # waiting and length_unknown fall to 0 as the text index runs
```

Report `selected`, `declined`, `waiting` and `length_unknown` at the start, and again after the redo.
`--apply --redo` decides again by hand, though it is not needed.

**11. (S, later and repeatable; the operator's yes with sizes) Retire the archive pages whose twin is embedded or
declined:**

```bash
python -m tools.wikipedia_supersede --collection wikipedia --retire           # dry run: removed, waiting, vectors
python -m tools.wikipedia_supersede --collection wikipedia --retire --apply
```

- Removes, for each degraded archive document whose twin has `embed_done = 1`: its text-index entries, its
  catalogue entry, its vectors and its manifest rows.
- Removes the same for each one whose twin the selection declines (operator, 2026-12-15). Two conditions:
  - the decline is final: the selection has caught up and nothing waits for a length (10b's redo). Until then
    the line `declined twins: NOT retired yet — <why>` says so;
  - the twin is text-indexed, so the page stays word-searchable through it.
- Counted apart: `declined_removed`, with its entries (`declined_with_vectors`, `declined_text_entries`,
  `declined_catalogue_entries`). Report them separately for the operator's yes.
- Those still waiting for their twin keep answering for it. `waiting_declined` counts those whose twin is declined
  but not final yet.
- It needs the index writers: stop the worker (`louise node stop`, RULE 1) if it says so.
- Run it whenever disk is wanted back. Layer 1 is ~355 GB of the 389 GB vector table.

**12. (S, then the encoder) The Nemotron sister** (operator, 2026-12-14: "Finish before the current wikipedia
collection migration to cdc for the new embeddings, so that we have in the meantime a searchable collection. Then
make a wikipedia Nemotron sister, smart embedding profile, cdc chunker. I expect it to share the indexing."):

When: after step 10, once `wikipedia`'s embedding backlog of the new dump documents is empty (the card is not
shared between the two).

```bash
louise hold collection new wikipedia --name wikipedia-nemo --sister-of wikipedia --encoder-from wikidata --dry-run
louise hold collection new wikipedia --name wikipedia-nemo --sister-of wikipedia --encoder-from wikidata
```

- **An encoder-side sister** (new-collection.md, case J, as gutenberg-nemo): `wikipedia`'s records, cleaning and
  layers, and a new space with the encoder side of `wikidata`, the Nemotron space (2,048 dims, `"passage: "`).
  `--dry-run` names what she takes. Any difference other than the encoder side means STOP.
- **cdc:** her layers are `wikipedia`'s. Every page the dump run holds is in the dump layer, cut by cdc. The verbatim
  layer holds only the archive articles the run no longer holds (pages since deleted or merged).
- **The shared index:** her layers equal `wikipedia`'s, so she reads `wikipedia`'s text index by path
  (sister-shared-index.md). `hold collection show wikipedia-nemo` names it (`text_index`). If it says she has an
  index of her own, STOP.
- **Smart embedding:** wikipedia's default (`embed_select` absent = "smart"). Lengths are the shared index's token
  counts, so she selects what `wikipedia` selects. English first, the rest once their lengths are known, as at 10b.
- **Nothing carries:** a new space, every selected document embedded. Degraded archive documents are out of every
  stage, as in `wikipedia`.
- Time: English ~5.1 G tokens ≈ 3.9–4.4 card-days at 13,600–15,070 tokens/s (nemotron-embed.md). The other
  languages from the counts asked on 2026-12-14.

## What is deleted

| step | what | size |
|---|---|---|
| 7 | the vectors of revised pages the selection declines, not embedded again (`reset_declined`; ordered by the operator 2026-12-15, so reported, not asked) | the dry run's |
| 10 | wikipedia's parser-6 parts and snapshots; the old wikipedia-articles | their dry runs' |
| 11 | the archive documents whose twin is embedded or declined: manifest rows, index entries, vectors | the dry run's |

Not deleted: the corpus, archive shards included. Layer 1 still reads the articles the run no longer holds,
and the shards are the origin of record for what they gave.

## Rollback

- **Before step 10:** nothing is removed. To undo, run `dev carry wikipedia.next wikipedia --rebuilt` the
  other way. That direction is untested: STOP and ask first. The safer variant is step 4 with `--copy`, if
  there is room. A degraded row is revived by a scan at parser 6.
- **Step 11** removes, for good, the archive vectors of the pages it retires.
