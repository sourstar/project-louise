# Wikidata parser 4: `keys` sorted by bytes (runbook for München)

*2026-12-12. Operator: "B" (collection-fields.md D1: rewrite Wikidata's records now). Branch
`wikidata-keys-sorted`. NOTHING HERE RUNS WITHOUT THE OPERATOR'S WORD. Every deletion is named with its size
and is the operator's yes, given in München's session.*

## What changes, and what does not

09 §9.5 says a record's `keys` are "sorted by bytes". Parser 3 wrote the entity's own id first, then its
P31/P279 targets in statement order (Q3331: `["wikidata:Q3331", "wikidata:Q2354973"]`). Parser 4 sorts them.
Nothing else in a line moves.

`keys` is outside `content_hash` (09 §9.5 hashes `[title, sections]` only), so no `records_root`, chunk,
vector or claim pin moves. The line bytes do move, and with them the part digests, the snapshot, the parser
version and so the `collection_id`. That is a re-creation (RULE 1: no official daughters), done the way
parser 3's was ([wikidata-entity-origin.md](wikidata-entity-origin.md) "The steps"):

| what | how |
|---|---|
| the record parts | `hold records carry`: each line's `keys` rewritten in its bytes (`carried_keys`), every other byte taken; each part held to the old one (uids, `records_root`, counts). A line already in order is taken byte for byte |
| the snapshot | the same id as the old one, frozen from the carried parts: a build's by the book, part for part, line for line and byte for byte (tests/hold/test_wikidata_keys_sorted.py) |
| manifest, text index, vector table | `dev carry --rebuilt`, MOVED |
| the vectors' reconcile | from the carry's proof: 0 to embed again |
| `space_id` | unchanged (the parser is not part of it, 09 §9.3) |
| annotations collections that ANNOTATE wikidata | created again from their own claims against the new collection, every target named (step 7) |

`records build --records-from wikidata` takes the same lines the same way (`_from_parser` sorts the keys it
takes), so it remains the way round a part the carry refuses.

**The guard.** A build at the parser the image writes stops on a line whose `keys` are not sorted, naming 09
§9.5 (`app/pack/build.py` `_refuse_unsorted_keys`); nothing is skipped quietly. A kept older parser is exempt:
wikidata at parser 3 still builds the lines it always wrote, so **its monthly update runs at parser 3 until the
re-creation**. A peer's SHARD at parser 3 is read at parser 3, exempt the same way.

## When

After wikidata's current update has frozen its snapshot, and before the next one starts building. The carry
takes the latest snapshot; carrying while an update builds would race it. `carry` also refuses a target whose
parser is not the image's (4), so a parser-3 `wikidata.next` cannot be made by mistake.

## Sizes and times

Every part is rewritten (almost every part holds an entity whose P31 target sorts before its own id). The dry
run prints the parts, records, GiB and free space. **Peak extra space** is wikidata's latest snapshot's bytes
plus the new snapshot file plus each annotations collection's claims export. Time: the parser-3 carry's, same
parts and the same pool (`deploy/supervise-pass.sh`, the night profile).

## The steps

The steps of [wikidata-entity-origin.md](wikidata-entity-origin.md) "The steps", with these differences:

**0.** `louise hold collection show wikidata`: parser 3, its latest snapshot S, its run.

**1. Deploy** the image carrying parser 4. Wikidata keeps parsing at 3.

**2. The new Codex:** step 2's command with `c['parser']['version']=4`, written to `/tmp/wikidata4.json`.
`create` pins the run wikidata's Codex names. STOP if it says nothing of a run.

**3–4.** Pause both; `dev carry wikidata wikidata.next --rebuilt`, then with `--yes`. STOP if it names any
difference but `parser` and `toolchain.platform_image`.

**5. The parts:**

```bash
louise hold records carry wikidata.next --from wikidata --dry-run   # "`origin` and `keys` as parser 4 writes them"
louise hold records carry wikidata.next --from wikidata
```

The last line counts "line(s) rewritten": the lines whose keys were out of order. Its example line shows one
entity's keys before and after.

**6.** `dev carry wikidata wikidata.next --reconcile --yes` (expect `by line-carry`, 0 to embed), then the
checks of step 6, records-vs-origin included.

**7.** Each annotations collection that annotates wikidata (wiki-gutenberg; `show` gutenberg-data to see
whether it does) is created again against wikidata.next, as step 7.

**8. The forgets:** the operator's yes, with the sizes `forget --dry-run` prints.

**9.** Rename and resume, as step 9.
