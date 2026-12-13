# Wikipedia at parser 7: the re-creation (runbook for München, 2026-12-13)

**HELD (operator, the same day: "C").** The pages the archive covered are to be cut as the archive cut
them, a paragraph with its title, so their unchanged paragraphs keep their vectors. Step 5 below deletes
those vectors: do not run this runbook. It is rewritten once C is built (STATUS 2026-12-13).

*The operator: "Update wikipedia parser and proceed", then "Re-create", then "Run unattended". The yes covers the
deletions of steps 5 and 10, up to the whole archive layer of the languages whose dump run is held (the size
presented with the choice). Run step to step without asking. Log each dry run's sizes and report them with the
outcome. STOP and report, deleting nothing more, if:*
- *a command refuses or names a difference other than the one expected;*
- *step 5's dry run selects a document outside layer 1;*
- *a check of step 8 fails;*
- *a process is killed for memory (CLAUDE.md: not relaunched until its cause is known).*

## What changes

Parser 7 ([wikipedia-archive-refresh.md](wikipedia-archive-refresh.md)):
- **Tables:** a table is one line per row, each cell named by its column. A page with no table keeps parser 6's
  bytes.
- **Archive pages:** every page the dump run holds is read from the dump, with its tables and every extra.
  Layer 1 keeps only the archive articles the run no longer holds.

What follows from it:
- The space does not move: the parser is not in `space_id`.
- Dump-layer pages without a table keep their vectors through `--reconcile`. Pages with a table embed their
  chunks again.
- The superseded archive articles are new dump-layer documents and are embedded. Their archive vectors are
  deleted at step 5: no dump chunk repeats an archive chunk's text (`"<title>\n<paragraph>"`).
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

**5. (S/H) The superseded archive documents go, then a scan at 7:**

```bash
python -m tools.wikipedia_supersede --collection wikipedia.next                   # dry run: counts, vectors
python -m tools.wikipedia_supersede --collection wikipedia.next --apply --scan    # the operator's yes, with them
```

- It removes each superseded document's text-index entries, catalogue entry, vectors and manifest rows.
- `--scan` then lists the pages the dump now reads.
- It needs the index writers: stop the worker (`louise node stop`, RULE 1) if it says so.
- A stop exits 130, and a rerun takes the rest.
- **This step cannot be undone:** the archive vectors of those pages are gone.

**6. (H) The records:** every page parsed at 7.

```bash
deploy/supervise-pass.sh louise hold records build wikipedia.next --corpus <wikipedia's corpus>
louise hold snapshot create wikipedia.next                       # (S)
```

- Time: the last full parse of wikipedia is the measure.
- A stop exits 130, and a rerun resumes.

**7. (S) The vectors:**

```bash
louise dev carry wikipedia wikipedia.next --reconcile --yes
```

Expect to keep: every dump-layer page whose `content_hash` did not move. Expect to embed again:
- the pages with a table;
- the pages Wikimedia revised since S;
- the new dump documents of step 5.

Report the three numbers.

**8. (S) The checks, before use:**

```bash
louise hold check wikipedia.next --checks roots,records,chunks,records-vs-origin,vectors-sample \
  --origin <wikipedia's corpus>
```

Also check one record with a table by hand: the third form ("Column: value; …").

**9. (S) wikipedia-articles follows:** as in [wikipedia-page-origin.md](wikipedia-page-origin.md) step 8.
- Export the claims, then `create annotations --annotates wikipedia.next … --dry-run`.
- A claim on a superseded archive uid no longer resolves, since its page has a dump id now. If the dry run
  refuses for that, re-derive instead: `louise hold annotations derive wikipedia-articles.next`.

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

## What is deleted

| step | what | size |
|---|---|---|
| 5 | the superseded archive documents: manifest rows, index entries, vectors | the dry run's |
| 10 | wikipedia's parser-6 parts and snapshots; the old wikipedia-articles | their dry runs' |

Not deleted: the corpus, archive shards included. Layer 1 still reads the articles the run no longer holds,
and the shards are the origin of record for what they gave.

## Rollback

- **Before step 5:** nothing is removed. To undo, run `dev carry wikipedia.next wikipedia --rebuilt` the
  other way. That direction is untested: STOP and ask first. The safer variant is step 4 with `--copy`, if
  there is room.
- **Step 5 is the point of no return** for the superseded archive vectors.
