# Sisters share the work: what is shared, what is still done twice

The rule (operator, 2026-12-20, non-negotiable; 02 §2.7): sisters share
everything they can share, and any pending work is done once, for rdf as
for every other function. wikipedia and wikipedia-nemo stay paused until
the rule and its fixes ship together in one deploy.

This note is the audit of `sisters-share-the-parse`, done 2026-12-20 by
reading the code. Each row names what decides "the same work". The test
`tests/test_sisters_share_the_work.py` (to be written) will hold this table
to the code: a stage or a pass that works per collection over a corpus a
sister also holds must appear here, either SHARED or OWN with its reason.

## Already shared

| Work | How | Same-work key |
|---|---|---|
| Acquisition, fetch | `recreate.share_origin` symlinks her origin folder to her sister's; `collections._one_acquirer` keeps one acquirer | the origin folder's resolved path |
| Files cache, derived packs | `derived.place`/`tag` and `plate_cache.place`, keyed on the resolved origin | `derived.tag` |
| Text index | `text_index.copy_marks` (2026-11-10) | `same_record` under the share's identity |
| The parse (rdf) | `text_index.copies_parse`, `worker_rdf.copy_round` (2026-12-20) | the same |
| Which issue carries a title's text (`one_text_pass`, 2026-12-26) | with the parse copy: the row's `work` carries the choice; a choice made on her own is the same function of the same records | the same |
| A step-sister's gate | `read_run.adopt_sister_gate` | its method |

## Still done twice: work (CPU, I/O)

| # | Work | Where | Same-work key | Fix |
|---|---|---|---|---|
| W1 **done** (app/engines/scan_share.py) | Discovery scan: each sister walks and hashes the same origin | `worker_scan._scan_worker`, `discovery.sync_collection` | the origin path; per file (path, mtime, size), then `txt_hash` | One scan of a resolved folder at a time, across processes (a flock; only the scan thread and an operator pass wait, the main loop and a request defer and owe the scan). The next takes her sister's `txt_hash` only where discovery's own gate would trust it (`_looks` false: same unit, same settled stamp, no cursor word), and an old run's unit (`_held_hash`) from a derived ledger keyed on its files' stat, settled. Each still walks with her own cursor |
| W2 **done** (app/hold/chunk_text.py `take`) | Embed-time text loading and chunk cutting; parses the origin for rows newer than her snapshot | `worker_embed._load_chunks`, `record_source.title_sections_and_source` | the chunk key (plugin, cleaning, layers), uid, `content_hash` | a reader takes a document's chunks from her writer's table where it holds them whole for the same `content_hash`: no record read, no cut; her own cut otherwise |
| W3 **done** (app/hold/parse_share.py) | The parse where the index is not shared: other layers, update or slices; and every collection that declares validity | `copies_parse` needs a placement and no validity | the parse lineage alone (plugin, origin, platform image, parser, cleaning, run) | a parse share on its own identity, not the index's; validity statements copied with the parse |
| W4 **done** (app/hold/maintain_share.py) | Maintainers per manifest: validity re-chaining and amendments, facets and edges per snapshot, content_hash fill, `_verify_cited`, `_refresh_anchor`, `_heal_origin_missing`, work_kind backfill | `worker_maintain` | uid, `content_hash`, the pass's version | amendments copied per same record version, a copier never re-derives; edges, part-read facet postings and a part's hashes by pieces root; the anchor once a day per URL. OWN, with reasons in sister_work.py: chains and the roll (proving a sister's chain hers reads what computing it reads), column facets, T4, the heal |
| W5 **done** (`pack.records.physical_key`, `ask/part_cache.store`, `record_source._verified`) | Record reader caches and the one-in-1000 sampled re-parse: the reader's index and frames keyed on CONTENT (`pack.records.content_key`): a stored part's root, read off its link, so two links to one stored part share them; any other file by the digest of the bytes each entry is decoded from, checked at every look; every promoted part is stored (`shard.promote`), and `migrate` stores every part; part caches in one directory per store, named by root and built only from bytes of that root; a sampled match kept per process by (parser, uid, origin_hash, content_hash) | `record_source`, `pack.records.cached_index`, `ask/part_cache` | the part's `pieces_root` | caches keyed on `pieces_root`, not on her SHARD path |
| W6 **done** (`update._records_from`, `parse_share.update_group`) | Update runs: where each sister acquires, each parses changed units | `hold/update.py` | origin run, `record_differences` = ∅ | the group's writer (the parse's rule, by the lineage key) builds the run's records; a sister takes them as `--records-from` does, only those read in her very run, and waits for them meanwhile, at most `SISTER_WAIT` (36 h) |
| W7 **done** (`describer.carry_across`, `read_run.figures_lock`) | Described step-sisters with the same method read the same figures twice; nothing stops two readers on one folder at once | `describer.carry`, `worker_models._sync_model_pass` | `describer.read_key` | a reading is carried to every step-sister of the same author (`reliability.author_of`) and `read_key`, her own check run again on it without the model; another author's is read again. One reader per figures folder: a flock keyed on the folder's resolved path (`derived.writing`), never waited for |

## Still held twice: bytes

| # | Bytes | Where | Note |
|---|---|---|---|
| B1 **done** (app/hold/part_store.py) | SHARD parts and figures containers, copied per sister: now held once in `<SHARDS_ROOT>/.parts/<root hex><suffix>`, each tree a relative symlink; a seed links, a verified fetch links, a forget reports what no tree names; `migrate(root, names, dry_run=)` for what is held twice today | `seed.seed_shards`, `seed.parts_of` | the earlier "choice B" of sister-shared-index.md; content-addressed storage (keyed on `pieces_root`) is a storage-format change, so the operator decides |
| B2 **done** (app/engines/chunk_text.py, app/hold/chunk_text.py) | Chunk text stored again in each sister's vector table | `held_chunks` reads `text` | a reader's text is NULL where her writer holds the same id and `source_hash`; every read resolves it there (strict for reuse and checks, lenient for what is shown); `migrate` (after `hold vectors source-hashes` where a table lacks the column) rewrites a held reader, `restore` gives the texts back; her record is read elsewhere (`elsewhere = "another"`, `change.broken` kind `chunk-text`); her `chunk_hashes` name each NULL text, so her next version carries its vectors; a shown text of another version is marked `text_version_differs`; 09 §9.6 amended |

## Her own, by rule (not duplicates)

These are keyed on her own rowids or on her own rules, so they are made
from the shared result, never recomputed from the corpus:
- catalogue rows;
- work_kind;
- issue rows and entity tags in her manifest (copied, not computed);
- her vectors and figure vectors, in her own space;
- her validity chains and `shown` (from her own version tables; the statements are copied with the parse);
- live-count triggers.

The genesis archive and bundle imports belong to a space: across encoders
they are not the same work.

## B1 and B2: the operator's choice A (2026-12-20, "3. A")

Bytes held twice are held once too. Both changes are REST forms only:
nothing hashed, signed or moved changes. Bundles still travel as Parquet
with their text, and a part keeps its pieces root.

- **B1.** One node-local store per filesystem, `<root>/.parts/<pieces_root>.<ext>`. Each sister's SHARD tree names its part by a symlink, the form `recreate.share_origin` already uses; never a hard link (operator, 2026-11-27). A forget removes her links only. A stored part that no tree names is reported with its size, and deleted only on the operator's yes (RULE 1). Figure containers go the same way.
- **B2** (revised 2026-12-20 after München's sizes: wikipedia's `chunks` is 381 GB against 431 GiB free on ssd4). The text store is the WRITING sister's own `chunks` table, which keeps `text` and is never rewritten. A reading sister with the same layer content key drops `text` and joins on the chunk id against the writer's table. A forget of the writer hands her table over, as the text index does, or is refused while a reader depends on it. Only readers are rewritten: the largest is gutenberg-nemo at 43.7 GB, so the peak extra on ssd4 is under 45 GB. A sister whose layers differ cuts different chunks and keeps her own text (OWN). docs/09 §9.6 is amended for the rest form.
- **Migration.** Runs with the node stopped, as one resumable step with a journal.
  - B1 needs no extra space: the first copy is renamed into the store, on the same filesystem.
  - B2's peak extra is the largest chunks table rewritten without `text`, plus one copy of the text per layer key.
  - München measures the sizes per pool first.
  - The command (app/hold/sisters_migrate.py): `louise hold sisters migrate` prints the plan (B1 and B2 bytes freed, B2's peak extra, the readers kept apart as OWN) and changes nothing. Where it names tables it cannot size (`unsized`: a reader's or her writer's vector table without `source_hash`), `--prepare` adds the column first and deletes nothing, and `--apply` refuses until it has. `--apply --confirm-bytes N` runs it only when N equals the freed bytes the plan computes at that moment (the operator's yes, with its size: RULE 1), each collection under its write lock, B1 first, then B2 per reader; a second run resumes from the journals. `louise hold sisters unreferenced` lists stored parts no tree names; `--delete --confirm-bytes N` deletes them on the same terms.

**ETA for the one sha:** about 10 working days.
- W1–W7: ~5 days.
- B1: ~1.5 days.
- B2: ~2.5 days.
- Migration: ~1 day.

### Measured (München, 2026-12-20, read-only; files in /root/measure/sisters-space/ on the node)

- **B1, tank** (2.1 TiB free). Same-path duplicate bytes across the true sister pairs: **~298 GB**, with Normattiva counted once.
  - wikipedia/-nemo: 81.6 GB.
  - gutenberg/-nemo: 111.0 GB, of which 101.9 GB are figures.
  - EUR-Lex5/eurlex5-nemo-1024: 99.7 GB, of which 90.8 GB are figures.
  - Normattiva and its two sisters: 2.2 GB each; legi_F 1.2 GB; NeuRIS 39 MB.
  - A same path is not proof of the same bytes. The store keys on `pieces_root`, so only parts that are really identical collapse.
- **B2, ssd4** (431 GiB free). `text` in the reading tables, Arrow uncompressed (the bytes on disk are smaller):
  - gutenberg-nemo 20.8 GB, normattiva-nemo-1024 9.8, Normattiva-DAR 6.8, eurlex5-nemo-1024 3.6, legi_f-nemo-1024 2.3, neuris-nemo-1024 0.1;
  - wikipedia-nemo 0.05 GB now, ~75 GB once fully embedded (wikipedia's own `text` is 75.7 GB).
  - What B2 saves on ssd4 is therefore **~43 GB now, ~120 GB at wikipedia-nemo's completion**.
  - **Corrected by the first dry run (München, 2026-12-21, deploy 45372aa).** The 43 GB above is Arrow's uncompressed text; on disk, gutenberg-nemo's `text` is 13.1 GB (of a 43.7 GB table) and wikipedia-nemo's 28 MB (100,056 rows embedded). And the dry run counted B2 at 0.36 GB, 0 for both: the WRITERS' tables (wikipedia, 150.6 M rows; gutenberg, 10.5 M) predate `source_hash`, so no reader's text could be shown to be theirs. The dry run now names such tables (`unsized`, for the reader and for her writer), `--apply` refuses while any is named, and `louise hold sisters migrate --prepare` backfills the column on them first (`hold vectors source-hashes`: a column added, nothing deleted). The yes is then given to the size the dry run counts after it — before this, `apply` backfilled a READER's missing column itself and then deleted more than the plan had stated.
  - **Corrected by the second dry run (München, 2026-12-21 14:23Z, deploy 1c091eb).** It named louvre-described met-described's writer: the chunk key holds plugin, cleaning and layers, and the two step-sisters share all three over two corpora. No row of theirs matches (0 bytes), but `--apply` would have written met-described's reader record, and louvre-described's rename, forget, carry and refit would then refuse while she "depends" on her. The writer is now elected among the collections of one chunk key AND one origin (`chunk_text.group_key`, the Codex's `origin` as the parse share and the text index read it); a recorded writer of another origin is OWN. Records keep the chunk key, so those W2 wrote stand.
  - Only readers with the same layer content key are eligible. The migration's dry run computes the key from each Codex and lists the ones that differ as OWN. Row counts cannot decide it: a reader may be partly embedded, and eurlex5-nemo-1024 has 2.94 M rows against EUR-Lex5's 0.13 M.
- **Verdict: go on both.** The space saved is 298 GB on tank and up to 120 GB on ssd4, against a peak extra under 45 GB on ssd4 during B2. Neither is close to a pool's free space.

## Sisters not aligned (2026-12-20)

Two sisters need not hold the same state. One may be behind or ahead on her run, hold slices the other does not, or be paused.

The rule is the one build systems use for shared caches: **work is keyed on its input, not on who is the writer**.
- **Memoization by input digest.** Bazel's action cache and remote cache key an action on the digest of its inputs. Nix's store keys a build on its derivation's hash. Mokhov, Mitchell & Peyton Jones, "Build systems à la carte" (ICFP 2018), call these constructive traces.
- **In-flight deduplication.** A second asker of a key that is being computed waits for it: a lease (Nishtala et al., "Scaling Memcache at Facebook", NSDI 2013 §3.2.1), or Go's `singleflight`.

What it gives here, per item:

| Item | Key | Misaligned case |
|---|---|---|
| parse (W3) | uid + record version (`same_record`) | A version **no sister holds** is hers to parse, once (`text_index.parse_split`, her own-parse queue). The same version pending at a sister is in flight and waited for. Fixed 2026-12-20: before, a copier waited forever on a slice her writer did not hold. |
| text index (fts) | the index identity, slices, update and run included | Sisters that are not aligned are withheld and index on their own (unchanged). |
| scan (W1) | resolved file + settled stamp | A file that differs is hashed by her. |
| embed chunks (W2) | chunk id + `content_hash` | A version the writer does not hold is cut by her, and she keeps its text. |
| update (W6) | the run, and `record_differences` empty | Another run: she builds her own. |
| amendments (W4) | record version | Not the same record: her own parse states them. |
| facets, edges, parts, caches (W4, W5, B1) | pieces root | Content-addressed: nothing to align. |
| readings (W7) | `read_key` + author | Another key: read by her. |

A sister that later reaches a version another already parsed copies it: each member's copy round runs before her own parse.
