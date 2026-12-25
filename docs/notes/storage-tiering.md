# What belongs on the fast disk, and what does not

*Proposal, 2026-08-28. Measured on the reference node, which had run out of
room by getting this wrong.*

The node has two pools: `ssd4`, 1.4 TB and fast, and `tank`, 8 TB of
mechanical disk. It reached **94% full on the SSD with 7.7 TB free on the
HDD**, which is not a capacity problem — it is a placement problem.

## 1. The rule

> **SSD** if the access is RANDOM and a query waits for it.
> **HDD** if the access is SEQUENTIAL and in bulk, or the bytes are written
> once and rarely read at all.

And the corollary this node proved the hard way:

> **Size follows from mutability.** A mutable store is 3–5× its logical
> content, because it carries versions, tombstones and merge debris. An
> immutable artefact is exactly its content.

So mutable stores are the ones that *belong* on the SSD and are also the
ones that *must be actively bounded* — pruning is not housekeeping, it is
the price of the tier. Immutable artefacts need no maintenance at all, which
is precisely why they can sit on slow disk and be forgotten.

## 2. Measured placement

| artefact | this node | access | tier |
|---|---|---|---|
| origin corpus (epub, XML.gz, dumps) | gutenberg **261 GB**, wikivec 525 GB, pubmed 49 GB | sequential, during parse; written once | **HDD** |
| pack record shards (`.jsonl.zst`) | gutenberg 6.5 GB | one zstd frame at a time; immutable | **HDD** |
| pack vectors (safetensors) | — | bulk read once on import | **HDD** |
| genesis archive shards (parquet) | pubmed 23 GB | 437 MB per shard, sequential (6.3 s) | **HDD** |
| derived parse caches (`PUBMED_PACK_DIR`) | 61 GB | sequential during parse; rebuildable | **HDD** |
| **SQLite manifests** | pubmed 19 GB, wikivec 5.6 GB | random reads + constant small WAL writes | **SSD** |
| **tantivy text index** | wikivec 71 GB, gutenberg 41 GB, pubmed 41 GB | random reads per query; merge-heavy | **SSD** |
| **Lance vector table** | wikivec 587 GB, pubmed 269 GB | random reads per query; delete+insert churn | **SSD** |
| acquisition staging | 303 MB | sequential write, then move | **SSD** |

## 3. The finding that pays for the whole exercise

Gutenberg's corpus sits on the SSD at **261 GB**. Its composition:

| | files | bytes | read by Louise? |
|---|---|---|---|
| `.epub` | 146,616 | **141.3 GB** | **no** |
| `.jpg` | 142,891 | | **no** |
| `.png` | 132,009 | | **no** |
| `.mobi` | 45,914 | | **no** |
| `.txt` | 77,756 | **28.3 GB** | **yes** — the only thing parsed |
| `.rdf` | 79,295 | | yes — metadata |

**About 230 GB of the fastest storage on the node holds files no code path
ever opens.** The Gutenberg plugin reads `.txt` and `.rdf`; epub, mobi and
the cover images arrive because the mirror ships whole book directories.

Moving that corpus to `tank` frees more than twice what the vector-version
leak did, costs nothing in query latency (it is only touched during parse,
sequentially), and needs no code change — `corpus_dir` is already a path in
the collection's TOML.

## 4. Why a pack cannot ship its Lance table

The same rule answers the question directly: **a pack is immutable and a
Lance dataset is a mutable database.** Concretely, measured here:

| collection | vectors (f16, raw) | Lance directory | ratio |
|---|---|---|---|
| wikivec (58.2M × 1024) | 119 GB | **587 GB** | 4.9× |
| pubmed (32.7M × 768) | 50 GB | **269 GB** | 5.4× |
| gutenberg (1.37M × 4096) | 11 GB | **33 GB** | 2.9× |

Where the excess goes: superseded versions (177 GB on wikivec, 522,650 of
them), index files (125 GB), transaction logs — and the `text` column, which
Lance stores beside every vector and which the pack **already carries in
`records/`**. Shipping the Lance table would ship the corpus text twice.

Four more reasons, each fatal on its own:

- **File count.** 115,528 `.lance` files on wikivec, 75,162 on pubmed,
  against 1,591 shards for the whole Gutenberg pack. A torrent of 100k+
  files is metadata-bound before it transfers a byte.
- **No cross-snapshot dedup.** Torrent v2 shares byte-identical files
  between snapshots; compaction rewrites data files, so a new snapshot
  would share almost nothing. Immutable per-shard safetensors dedup
  perfectly.
- **Format lock-in.** A pack should be readable in ten years by anyone; the
  Lance on-disk format is a moving target and would pin the whole community
  to one library version. Safetensors is a frozen, trivially parsed layout —
  the reason §9 chose it.
- **It breaks partial download.** The format's whole shape is slice × kind,
  so a peer can take German Wikipedia's vectors alone. A Lance dataset is
  one object whose manifest references every fragment; a subset is a broken
  dataset.

**The format already has the better version of what the question is after.**
§5.2 publishes the index's **centre points**, and §5.3 optionally publishes
the vectors re-sorted into buckets. The centres are the expensive part of an
index — the k-means training — so a peer that downloads them skips straight
to assignment. That is a portable index, without shipping a database.

So: **the Lance table is a local derived cache, exactly like the tantivy
index.** Both are rebuilt from published, immutable inputs; neither travels.
That is already doctrine for the ANN index ("indexes are local, built over
imported vectors, never shared"), and it generalises.

## 5. What to put in the architecture

Today every collection's TOML names absolute paths (`[paths] manifest`,
`fts`, `lancedb`) and a `corpus_dir`, and there are one-off knobs
(`ACQUIRE_STAGING_DIR`, `PUBMED_PACK_DIR`, `PACK_MOUNTS_DIR`). The mechanism
exists; the *policy* does not, so placement is decided per collection by
whoever creates it, and gets it wrong silently.

Proposed:

1. **Two named tiers in Tier-1 config**: `FAST_DIR` and `BULK_DIR`.
2. **Placement by artefact class, not by collection.** A collection that
   declares no explicit paths gets `FAST_DIR/<name>/{manifest.db,fts,lancedb}`
   and `BULK_DIR/<name>/` for corpus, packs and derived caches. Explicit
   paths keep overriding, for the cases that need it.
3. **The create flow shows which tier each artefact will land on**, with the
   free space on each — the moment an operator can still choose cheaply.
4. **A boot check**, not a boot refusal: warn when a bulk artefact is on the
   fast tier or the fast tier is under `VECTOR_INDEX_MIN_FREE_GB`. Placement
   is an operator's decision; a silent one is the problem.

The tiers are the honest generalisation of what this deployment already did
by hand (STATUS 5i moved pubmed/wikipedia/wikivec corpora to `tank` and left
gutenberg behind — which is exactly the 261 GB above).

## 6. Open questions

1. **Does the Gutenberg mirror have to bring epub/mobi/images at all?**
   `extras` exists for opt-in formats, but the corpus is fetched by rsync
   from the *epub* mirror, so they arrive regardless. A filtered rsync would
   avoid moving 230 GB that is never read — at the cost of no longer holding
   a faithful copy of the origin, which invariant 11 may care about.
2. **Should the vector table's payload and index be split across tiers?**
   The `text` column is bulk and cold; the ids and the IVF index are hot and
   small. Lance keeps them in one directory, so this is not available today —
   but it is the reason the vector store is simultaneously the biggest and
   the most latency-sensitive artefact, and worth revisiting.
3. **wikivec's `_indices` is 125 GB** for 58M vectors. IVF-PQ at 96 B/vector
   would be ~6 GB, so either the index is IVF-FLAT (storing the vectors a
   second time) or stale index versions are retained. Worth measuring before
   sizing any tier.

## 7. Decided, 2026-09-21

The operator: "export bundle should be done in tank only", and the DRAG
goes to tank too "unless the snapshot can be used in place of the existing
collection data". It cannot. Search reads the manifest, the text index and
the Lance table, and nothing reads `drag/` per query. The DRAG is what
REBUILDS those stores on a peer, not a substitute for them. (The one partial
exception is open question 2 in §6: records could supply chunk text
instead of the copies kept in Lance and tantivy, at the price of reading
from the HDD per query.)

- **Exports**: `EXPORT_DIR`, a Tier-1 path to bulk storage. The Library's
  download, `snapshot vectors`' default output and a contribution are
  built under `EXPORT_DIR/<name>/`. When `EXPORT_DIR` is set but not
  mounted, the export is refused, never created, because inside a container
  an unmounted path is the container's own storage. Unset means beside the
  manifest, as before (a single-disk node).
- **The DRAG**: a bulk dataset bind-mounted at `collections/<name>/drag/`,
  exactly as `origin/` is. The records build still stages under `state/`,
  on the fast pool, and `drag.promote` crosses the mount by copying to a
  hidden name next to the target, syncing it, and renaming. That is still
  all-or-nothing. The bare `os.replace` it replaces would have failed on
  the first shard with EXDEV.
- **Not automatic**: a new collection's `drag/` is on the fast pool until
  its mount is added. Add it before the collection's first `records build`.

## 8. ssd3, the 8 TB SSD pool: measured before deciding (2026-11-07)

The operator: "Check ssd3 speed before deciding and estimate the performance
loss if any". The proposal under decision: the Lance vector tables and the
derived cache (`LOUISE_CACHE_DIR`) on ssd3; the manifests and text indexes stay
on ssd4. Raw files: /root/measure/fio-ssd.txt, ssd-rerun.txt, real-ab.txt and
fio/*.json on the node.

**The disks.**

| pool | device | interface | NAND | written | rated | free (before) |
|---|---|---|---|---|---|---|
| ssd3 | Samsung SSD 870 QVO 8TB (fw SVQ02B6Q), single disk, ashift 12 | SATA 3.3, 6 Gb/s | QLC | 53 GB (103,444,305 LBAs), 5,765 h | 2,880 TBW (Samsung's rating for the 8 TB QVO) | 7.14 TiB |
| ssd4 | Kingston FURY Renegade 2 TB, SFYRDK2000G (fw EIFK51.2), single disk, ashift 12 | NVMe, PCIe 4.0 x4 (LnkSta 16 GT/s x4) | TLC | 36.4 TB, 2 % used, 1,653 h | 2,000 TBW | 592 GiB |

**Method.** Test datasets `ssd3/louise-fio` and `ssd4/louise-fio`,
primarycache=metadata (ARC holds no data), compression off, recordsize 128K,
atime off, incompressible buffers; created for this and destroyed after. Reads
use O_DIRECT (OpenZFS 2.4.4): buffered libaio does its read at submission, so
its latency and queue depth mean nothing (the first attempt measured 1 µs and
was thrown away). The ssd3 reads and its sustained write ran with the node
running (nothing of Louise is on ssd3); everything touching ssd4 ran with the
node paused.

**fio, two runs each (MEASURED).**

| job | ssd3 | ssd4 | ssd3 against ssd4 |
|---|---|---|---|
| a. randread 4K QD1 (point reads) | 1,676–2,033 IOPS; p50 424 µs, p99 2.7–4.0 ms | 2,500–2,596 IOPS; p50 399–403 µs, p99 0.51–0.83 ms | p50 the same; p99 5–8× worse |
| b. randread 64K QD4 (vector reads) | 76–123 MiB/s; p50 1.7 ms, p99 9.8–16 ms | 158–160 MiB/s; p50 1.6 ms, p99 1.9 ms | −23 % to −52 %; p99 5–8× worse |
| c. randread 4K QD32 × 4 (IOPS ceiling) | 3,894–3,960 IOPS | 9,718–9,945 IOPS | −60 % |
| d. seqread 1M QD8 | 460–473 MiB/s (SATA's ceiling) | 1,401–1,609 MiB/s | −68 % |
| e. seqwrite 1M QD8 sustained, O_DIRECT | 287 MiB/s the first minute; the cache cliff at 60 s after 18 GiB; then flat at **158 MiB/s** to 1 TiB (6,593 s) | 79–125 MiB/s over 143 GiB: ZFS's direct-write path, not the disk (below) | — |
| e'. seqwrite 1M, 120 s, BUFFERED (as Louise writes) | 535 MiB/s | 733 MiB/s | −27 % (both inside a cache) |
| e''. seqwrite 1M QD8, 120 s, O_DIRECT | 261 MiB/s | 260 MiB/s | the same: ZFS's direct path is the cap |

The 1 TiB written to ssd3 is 0.035 % of its rated 2,880 TBW. ssd3's QLC cache
had refilled by the buffered run (an hour later, after the file's delete), so
its 535 MiB/s is cache speed; the sustained rate is the 158 MiB/s.

**f. A manifest's WAL commit on ssd4 (4K randwrite, fsync each, QD1), 60 s
(MEASURED, noisy).**

| | buffered (SQLite's case), the rerun | O_DIRECT, phase 2 |
|---|---|---|
| alone | 56 IOPS; fsync p50 2.8 ms, p99 338 ms | 317 IOPS; fsync p50 2.3 ms, p99 21 ms |
| beside a seq write on ssd4 (today) | 23 IOPS; fsync p50 2.9 ms, p99 200 ms | 105 IOPS; fsync p50 4.9 ms, p99 31 ms |
| beside a seq write on ssd3 (the proposal) | **98 IOPS**; fsync p50 3.0 ms, p99 111 ms | 2 IOPS; fsync p50 422 ms, p99 1.28 s |

Buffered, which is how SQLite writes, moving the bulk write to ssd3 helps
ssd4's commits: 98 IOPS against 23. The direct-I/O collapse (2 IOPS) did not
repeat buffered; it is read as the O_DIRECT path waiting on the slow pool's
transaction group (`zfs_dirty_data_max` 4 GiB, one limit for every pool), not
as what a manifest sees. The two "alone" rows disagree (56 against 317 IOPS),
so these rows show direction, not a figure to plan on.

**Real workloads, identical copies on both (MEASURED).**

- **2a, a vector search:** normattiva's Lance table (19 GiB copied, the tree
  sha256 `991c35658d0c7966` on both), its own indices (IvfPq, BTree, Bitmap)
  and settings (nprobes 30, refine 30), k=50, 200 real queries (titles of 200
  random normattiva documents, embedded once through its query side, 768
  dims), node paused, four passes each:

  | | p50 | p95 |
  |---|---|---|
  | ssd3 | 352–384 ms | 415–479 ms |
  | ssd4 | 96–101 ms | 119–126 ms |
  | ssd3 against ssd4 | **×3.7–3.8** | ×3.5–3.8 |

- **2b, the derived cache:** wikidata's pack (there is no labels.sqlite; the
  cache is 122 GiB of Parquet files), 40 files (4.8 GiB, the tree sha256
  `8df8c2b1f81a02c1` on both), 200 random row groups read as the parse reads
  them (pyarrow `read_row_group`):

  | | 1 thread | 11 threads (the parse pool) |
  |---|---|---|
  | ssd3 | 72.5 row groups/s, 80 MB/s | 180.3 row groups/s, 204 MB/s |
  | ssd4 | 113.1 row groups/s, 125 MB/s | 296.2 row groups/s, 335 MB/s |
  | ssd3 against ssd4 | −36 % | −39 % |

**The estimate, one row per workload.**

| workload | ssd4 today | ssd3 | loss or gain | kind |
|---|---|---|---|---|
| a search's dense step, one collection, cold | ~98 ms p50, ~122 ms p95 | ~370 ms p50, ~450 ms p95 | **+~270 ms a collection, ×3.8**; a search over several collections pays it in each, in parallel | measured (2a) |
| embedding writes | card-bound: wikidata 34 chunks/s × 2,048 × 2 B ≈ 0.14 MB/s | 158 MiB/s sustained | none: ssd3's margin is ~1,000× | modelled |
| a 355 GiB table rewrite or carry copy (wikipedia's) | ~11 GiB/min measured (2026-10-31), ~32 min | 18 GiB at cache speed, then 158 MiB/s (9.3 GiB/min); a copy inside ssd3 also reads over the same SATA link (~465 MiB/s in all) | ~39–60 min against ~32 min: **+20 % to +85 %** | modelled from 1e and 1d |
| a label-bound wikidata parse | 296 row groups/s at the pool's width | 180 row groups/s | **−39 %** where the parse waits on the pack; nothing where it is CPU-bound | measured (2b) |
| a manifest commit under a vector copy | 23 IOPS, fsync p99 200 ms (buffered) | the copy on ssd3: 98 IOPS, p99 111 ms | **gain**: the commits stop sharing the NVMe with the bulk write | measured (1f), noisy |

**Reading.** ssd3 is a SATA QLC disk: 158 MiB/s sustained writes after an
18 GiB cache, about a third of ssd4's sequential reads and of its reads at
depth. The placement it costs visibly is the one the proposal puts first:
Lance tables on ssd3 make a cold dense search about 3.8× slower (+270 ms p50
per collection). The derived cache loses 36–39 % on pack reads, which matters
only while a wikidata parse waits on them. What the proposal gains is ssd4's
commits under bulk vector writes (1f) and 7 TiB of room. Vectors ARC already
holds would not pay the loss; ARC's size against the tables was not measured
here.

### Decided (operator, 2026-11-07): B, ssd3 as the build area

"I agree." The SEARCHED vector tables stay on ssd4: a cold dense search is
×3.8 slower on ssd3 (2a). ssd3 is the BUILD AREA: a table being built — a
collection `hold collection new` makes (case A) or re-creates under
`<name>.next` (case F), not yet the one people search — is written there,
which costs nothing (embedding writes ~0.1 MB/s against ssd3's 158 MiB/s
sustained), and moves to ssd4 when it takes over. The coming uses: the
Nemotron re-embeds of gutenberg and wikipedia (wikipedia's old table was
355.6 GiB; at 2,048 dimensions a new one is about twice that, beyond ssd4's
604 GB free) and the re-creation copies. The derived cache
(`LOUISE_CACHE_DIR`) stays on ssd4.

**Built** (app/store/vector_place.py; 07 §7.3 `vectors move`, §7.8):

- `LOUISE_BUILD_DIR` (identity tier), resolved by app/store/vector_place.py alone
  (invariant 6's guard, tests/test_invariant_6_storage.py). Unset: every
  path is today's.
- **A symbolic link**, the pattern of SHARDS_ROOT/ORIGINS_ROOT/BUNDLES_ROOT:
  `<name>/lance` → `<LOUISE_BUILD_DIR>/lance/<name>`. Every reader and writer
  keeps opening `<name>/lance` (`vector_place.table_dir`, the one function),
  so the caches keyed on that path — LanceDB connections, index state,
  writer registrations — stay right across a move: the key does not change
  and the bytes behind it are proven the same. LanceDB does not resolve the
  link (measured, lancedb 0.40.0 / pylance 9.0.1: a connection and a table
  opened before a switch answered the same rows and neighbours after it,
  the original deleted; a write after it landed behind the new link). The
  alternative, a placement recorded in the collection's state, would change
  `Collection.lance_dir` on a move and leave every other process's caches on
  a deleted path.
- `new` places the link before the collection's file exists; the carry
  copies onto the build area through it; case F's swap, after the
  operator's forget, moves the table to ssd4; `hold vectors move <c> --to
  hot|build` moves any table: copy (a file a unit, hashed as read, a
  journal), verify (tree digest both sides, rows), switch (one
  `renameat2(RENAME_EXCHANGE)` under the vector write lock), the source
  removed. Dry run by default, with the estimate at the rates above.
  `forget` and `rename` follow the link.
- **Amended 2026-11-14 (a defect, not a new decision):** those were the only
  ways off ssd3, so a collection that became the searched one by another
  path stayed there. Normattiva, renamed onto its name by hand on 11-13, was
  searched from ssd3 for a day: 2,031 ms against 180 on ssd4 (k=100), 5,012
  against 330 (k=400). The index maintainer now moves a build-area table to
  ssd4 itself once no write has touched it for a pass and the collection is
  not paused (`vector_index.take_over_due`); `rename` says when a table
  stays in the build area.

**Done 2026-11-07:** München created `ssd3/louise-build` with the
properties below (7.14 TiB free); `BUILD_HOST = "/mnt/ssd3/louise-build"`.

**For München, before the first use:** the dataset, then its name in
deploy/16f/flatten_mounts.py `BUILD_HOST` (or `LOUISE_BUILD_HOST=` to the
deploy), then a deploy, which mounts it at /build in web and worker and
sets `LOUISE_BUILD_DIR=/build`:

    zfs create -o atime=off -o compression=lz4 -o recordsize=1M \
               -o primarycache=metadata ssd3/<dataset>

- `atime=off`: reads never write.
- `compression=lz4`: f16 vectors barely compress, and lz4 gives up early on
  incompressible blocks; the text column does compress.
- `recordsize=1M`: what the build area sees is sequential — Lance writes
  whole data files and never rewrites one, a compaction or index build
  scans, and a move reads every file end to end at SATA's ceiling. Large
  records cut the metadata and the QLC's read-modify-write. The cost is on
  random reads of a table SEARCHED from ssd3 (case A before it takes over,
  or the hour of a swap's move): a 4 KiB vector read pulls a 1 MiB
  record. Those searches are the ones this decision keeps off ssd3.
- `primarycache=metadata`: a table on ssd3 is read once (built, moved); its
  data in the ARC would evict the searched tables' on ssd4. The cost: a
  table searched from ssd3 hits the disk each time — measured as such in 2a.

**Not measured yet:** `RENAME_EXCHANGE` on the node's OpenZFS 2.4.4 inside
the containers (supported on Linux by OpenZFS; where it is not, the switch
is three renames, a window of microseconds with no `lance`, finished by the
next run); the move's real rates, which its output reports.

## 9. Apps to ssd3: decided (operator, 2026-11-07): "A + all apps"

München's read-only inventory (2026-11-07, raw output on the node at
/root/measure/inventory.txt): ssd4 1.81 T, 663 G free (64 % used); ssd5 944 G,
139 G free (85 %). The choices put to the operator:

| choice | free after | pros | cons |
|---|---|---|---|
| A: what nothing reads | ssd4 ~806 G, ssd5 ~280 G | nothing slows | ssd5 still the tight one |
| **A + all apps (chosen)** | ssd5 ~480 G (~530 G once the backends' snapshots expire) | doubles ssd5's room | backends start from SATA (first start after a reboot); deploy builds and tests on ssd3; ~25 min outage for the move; writes past the 18 GB SLC cache at 158 MiB/s |
| nothing | ssd5 139 G | no work | ssd5 85 % full |

What moves:
- A: ssd4 louise-rag/rebuild (134 G, untouched since 09-21) and the
  measurement folders (~9 G); ssd5 apps/llama-cpp (39 G, unmounted) and old
  model folders (~9 G).
- All apps: the TrueNAS apps pool (Docker images, build cache, app_mounts,
  including the stopped ComfyUI, Jellyfin and Immich), localai/backends
  (87 G), open_webui_data.

What stays on NVMe: every LocalAI model (read at every model load, not only
at boot) and all of Louise's searched data (ssd4).

Datasets: ssd3/apps (recordsize 128K, primarycache all: programs need the
ARC) and ssd3/attic (recordsize 1M, zstd). Not louise-build, whose
primarycache=metadata is right for tables read once and wrong for programs.
ssd3 is already replicated to tank nightly (operator, 2026-11-07), the build
area included. That is worth keeping: a table being built there represents
days of card time.

Measured before and after (two runs each): a LocalAI model load, cold right
after a restart and warm; a deploy's total time and its test stage. If a model
load is more than ~2 s slower cold, or slower warm, localai/backends alone goes
back to NVMe.

**Done 2026-11-07 (München).** The operator said yes in München's session to
the moves and to the prune. The prune removed 44.13 GB of non-Louise images and
99.68 GB of build cache; every louise-rag and vega tag was kept.
- A: copied to ssd3/attic with rsync -aHAX, then each verified (file count,
  bytes, sha256 listing) before its source went. On ssd4: rebuild 195.9 GB,
  bakeoff 7.3, measure 1.3. On ssd5: apps/llama-cpp 41.7, bakeoff 7.4,
  dar-legal-it-models 1.2, dnabert2-models 0.9 and the small ones. data/staging
  (live: ACQUIRE_STAGING_DIR) and data/hub stay on ssd4.
- Apps:
  - ix-apps was moved by TrueNAS's own migration. It did not carry the local
    images; they were recovered from the old dataset, with the same image IDs
    (node-runbook.md §10).
  - localai/backends and open_webui_data were moved with zfs send, then an
    incremental after the stop. The engines' tree digests are equal on both
    sides (ea2417d91dcc 0e705989 / 32b0caf3, louise-python-20261021a
    dfb5e81a / 4724a9b9).
  - The sources are kept as `*.moved`; destroying them is the operator's yes,
    with their size.
  - Down 20:47–21:24 (37 min, the image recovery included). On start, the
    worker re-checked every kept run with the same ids.

Measured, first answer's wall clock, the node paused; BEFORE two runs, AFTER
three:

| | BEFORE | AFTER |
|---|---|---|
| LocalAI ready after a restart | 2.03, 1.02 s | 1.03, 1.02, 1.02 s |
| reranker, cold | 7.71, 6.80 | 6.92, 6.99, 6.89 |
| chat, cold | 5.81, 5.61 | 11.22 (the first read after the move), 5.60, 5.60 |
| reranker, warm | 5.03, 6.89 | 7.10, 6.89, 6.89 |
| chat, warm | 5.70, 5.60 | 5.79, 5.69, 5.59 |

No AFTER run is more than 2 s above the slowest BEFORE one, except the first
read after the move. **The backends stay on ssd3.** Free space right after,
before the snapshots expire and the `*.moved` datasets go: ssd4 594 G (~205 G
more once its 2-hour snapshots release), ssd5 107 G, ssd3 6.8 T.

## 10. The caches by speed (operator, 2026-11-14)

"For very fast caching (like embedding) use ssd5, for bulk caching use ssd3",
then "You need 2 caches, one for fast mmap operations (like vectors caching)
and one for things like files caching (a decompressed corpus archive to be
parsed)", and "When tank will be full I have another raidz hdd tank1 ready
with 24 TB" (its name is tank1: "rank1 is a typo, it is tank1"). The node's drives: ssd5 NVMe Gen5 1 TB (Lexar NM990, 944 G, ~517 G
free on 2026-11-14), ssd4 NVMe Gen4 2 TB (the data pool), ssd3 SATA SSD 8 TB
(Samsung 870 QVO), tank raidz HDD 16 TB, tank1 raidz HDD 24 TB (tank's
successor).

| what | read how | cache / setting | drive |
|---|---|---|---|
| wikidata's label table, legi's facts, the claim index, the part caches, the speech clips | at random by a key, or memory-mapped | the FAST cache, `LOUISE_CACHE_DIR` | **ssd5** |
| a measurement's embedding cache (the chunker mode's and bakeoff's vectors, memory-mapped) | random reads | the run's `--out` | **ssd5** |
| the packs: pubmed's (`PUBMED_PACK_DIR`, 84 G), wikidata's chunk files (122 G), legi's, wikipedia's page-props | a decompressed archive a parse streams through, a row group a record | the FILES cache, `LOUISE_FILES_CACHE_DIR` (pubmed's keeps its own setting) | **ssd3** |
| bulk: the build area (`LOUISE_BUILD_DIR`, §8), a measurement's scratch, downloads before they are archived | sequential, written once | | **ssd3** |
| the manifests, text indexes and SEARCHED vector tables | random, queries | | ssd4 |
| origins, SHARDs, bundles, exports | sequential, archive | | tank, then tank1 |

*Restated 2026-11-22* (the operator, choosing the claim index's seek table, B):
"we can consider 2 kind of caching on storage devices: 1. disk cache (ssd3,
SSD technology caching HDD, big but slower than nvem anyway much faster than
mechanical hdd; use it for things like parsing, indexing, anything that can
benefit from copying large amount of data from hdd) 2. RAM cache (ssd5, nvem
gen5, the fastest storage device we have. the indexing caching currently
stored in RAM for instance? But this is more your call)". So what a process
would otherwise hold decoded in its heap — an index it looks up at random —
goes to ssd5, mmapped, and its pages are the page cache's and the ARC's, never
the heap's. The first index moved out of the web's heap by it: the claim
index's seek table (app/hold/claim_index.py), which replaced every part's pack
index held decoded (+485 MiB a question, München).

**Which kind goes where** is app/store/derived.py's `FILES`, by how a kind is READ:
the four packs are decompressed archives; everything else is read at random or
memory-mapped. A pack on ssd3 costs a parse only where the parse waits on it:
measured, 180 random row groups/s at the pool's width against ssd4's 296 (§8,
2b), and a records build reads ~64 a second (~4.1 k records/s, 64 rows a
group). Since #133 (record_source) the embed and text stages read the SHARD's
records, not the packs: a pack is read by a records build.

**Wikidata's label table** is the one random-access piece inside a pack (~15
lookups a document; from tank it was 95 % of a parse). It is its own kind,
`wikidata-labels`, on the fast cache, whenever the two caches are named apart
(app/plugins/wikidata/pack.py `labels_path`). ONE place a configuration, never
a fallback a reader might take: a table not at its place DEFERS its reader, and
the pack's writer (the scan's `build`, the codes pass) carries it there under
the pack's writer lock with SQLite's online backup (the WAL's committed pages
included), renamed whole, then removes the old copy. A pack with chunks and no
table anywhere is refused in plain words, never written on.

**How the caches move** (deploy/16f/flatten_mounts.py `cache_areas`): two
datasets, each mounted only once it holds `READY`, written after its copy is
compared (count, bytes, a sha256 sample); never a missing subfolder, which
Docker would create empty.

| dataset | subfolder | container path | setting |
|---|---|---|---|
| ssd5 (`LOUISE_FAST_HOST`) | `cache/` | `/data/cache` (unchanged) | `LOUISE_CACHE_DIR` |
| ssd3 (`LOUISE_FILES_HOST`) | `cache/` | `/data/files-cache` | `LOUISE_FILES_CACHE_DIR` |
| ssd3 | `pubmed-pack/` | `/data/pubmed-pack` (unchanged) | `PUBMED_PACK_DIR` |

The fast area needs the files one beside it: without it the packs would be
built on ssd5. The files area alone is safe, and may start empty. A fast area
whose copy lacks one `<kind>/<tag>` of today's `/data/cache` (of its kinds) is
not mounted: the deploy names what is missing, which would otherwise be
rebuilt. A cache's tag is its origin's resolved path whatever the root,
so a kind moves as the same `<kind>/<tag>` bytes and nothing is rebuilt. The
pubmed pack never goes inside a cache dir: its files would share
`pubmed-pack/`, a kind name of derived.py's own tree, and `derived.held` would
list each. The ssd4 copies stay (hidden under the fast mount, or beside the
files one) as the way back; removing them is the operator's yes, with the
size.

**The packs only upon need** (operator, 2026-11-14: "don't permanently use the
solid state caching for them, only upon need"). A pack — a container pack file
(pubmed's, legi's, page-props'), a wikidata pack directory with its label table
— is stamped when used (`derived.used`, at most once an hour a process) and goes
once idle 24 h (`derived.evict_idle`: the worker's maintainer, once an hour;
`louise dev cache-evict [--idle-hours H] [--dry-run]` by hand). Never one being
built (its builder's lock is tried, not waited for) nor one a reader asked for.
Its reader builds it again upon need: the pack memo checks the file is still
there; a wikidata reader that finds its pack gone defers and writes `.wanted`,
and the next scan builds it although the dump is unchanged. The standard is a
time-to-live cache on last use (systemd-tmpfiles `Age=`, tmpreaper), done in the
app because a wikidata pack is ~1,300 files and a table that go together and the
datasets keep atime off. Measured cost of a rebuild: ~17 s a pubmed container in
the parse pool; a wikidata pack is a pass over the dump (hours).

**The copy, for München** (with the worker stopped, RULE 1):
1. ssd3: the dataset with `cache/` and `pubmed-pack/` EMPTY, then `READY`. The
   packs are not copied: they are built upon need.
2. ssd5: `cache/` ← every kind of `/data/cache` that is not a pack. Compare,
   then `READY`.
3. Deploy (`FILES_HOST` /mnt/ssd3/louise-files-cache and `FAST_HOST`
   /mnt/ssd5/louise-fast-cache, named by München 2026-11-14). The packs on ssd4
   (`/data/cache/{wikidata-pack,legi-pack,wikipedia-page-props}`,
   `/data/pubmed-pack`; measured 2026-11-14: wikidata 130.7 GB, pubmed 90.1, page-props 1.7, legi 0.8 = 223.3 GB) are then read by nothing: removing them is the
   operator's yes, with the size.

**tank1** (24 TB raidz HDD) takes over from tank as the archive pool when tank
is full: new collections' origins, SHARDs and bundles go there by pointing
`ORIGINS_ROOT`, `SHARDS_ROOT` and `BUNDLES_ROOT` at tank1's datasets; existing
collections keep their links into tank, and one that outgrows tank moves whole,
its link swapped. **To build BEFORE that switch:** `forget` and `rename` act on
a link's folder only when it sits under the CURRENT root (app/hold/forget.py
`shared_folders`, app/hold/rename.py `plan`), so a collection left on tank would
be forgotten with its folder left behind, or renamed with its folder keeping the
old name. They must know every archive root, tank's and tank1's.

**Tank, 2026-11-14 08:31Z (München, read-only):** 21.8 T raw, 14.0 T allocated
(63 %), 5.11 TB usable free. The largest datasets: backup 4.19 T (of the SSD
pools), media 2.74 T, louise-corpora 912 G (wikivec 525, wikidata 184), apps
890 G. Growth: +8.4 GB a day on louise-corpora, all of it the EUR-Lex fetch
(lz4 ~7.5× on its XML: the 23 other languages ≈ 200 GB on disk), plus the Data
Dump copies until 11-20/21. At that pace tank is not near full; a daily log
(/root/measure/tank-growth.log, 05:00) gives the rate from now on.

## 11. An origin's bulk files, read from ssd3: the norm (operator, 2026-11-15)

"Whatever reading is actively ongoing on bulk, you can use ssd3 as cache", then
"Make this kind of ssd3 caching the norm". An origin file a pass reads **at
random or more than once** is read from a copy in the files cache (ssd3):
`derived.staged(origin)`, kind `origin-copy`, keyed on the origin's resolved
path, current while its size and mtime are the origin's, made under the
builder's lock into a temporary name and renamed whole, stamped on use and
evicted after `IDLE_S` (24 h) idle like every files-cache unit. A cache without
room for it (10 % kept free after the copy), or a node that names no files
cache, leaves the reader on the origin, and the log says which. The origin on
tank is never touched; the downloads stay there without expiry (2026-11-14).

- **Staged:** EUR-Lex's Data Dump zips (`datadump.Dumps`: a central directory and a
  seek per member, unit by unit; LEG_MTD.zip for every unit's tree). Measured on
  the node by hand the same day: the Italian dump, 28 GB, copied tank → ssd3 in
  5 min.
- **Not staged, and why:** a file read once from start to end (a wikidata or
  wikipedia dump scanned into its pack, PubMed's baseline parsed into its pack):
  the copy would be that same sequential read, and the pack is what is read at
  random afterwards (already a files-cache kind). NeuRIS's snapshot is
  downloaded into the files cache directly.
- **The standard:** a whole-file read-through cache, the policy of cachefilesd /
  FS-Cache. FS-Cache itself does not apply: it caches network filesystems by a
  network file's cookie, and tank is a local pool.
- A new reader of a bulk file asks whether it reads at random or more than once.
  If it does, it opens the file through `staged`.

## 12. ssd4 is for LanceDB only (operator, 2026-11-22)

"Ssd4 is for lancedb only." Today ssd4 (`/mnt/ssd4/apps/louise-rag`) also
holds what §10's table puts there with the vector tables: every collection's
manifest (`state/manifest.sqlite`, the authoritative state, SQLite WAL), its
text indexes (`index/`, tantivy), the rest of its `state/` (the share caches,
the runs), the node's `state/` (`node.sqlite`, trust, `new/`,
`cpu-reference/`), acquisition `staging/` and `hub/`, and `config/` and
`secrets/`. Each of those moves off it. Where each goes is put to the operator
as options, from München's read-only inventory (sizes, free space on ssd3 and
ssd5, the manifests' write rate), with these constraints:
- the authoritative state never goes to a cache (invariant 6: the archive and
  the authoritative state never go under `LOUISE_CACHE_DIR`);
- ssd3 is QLC (Samsung 870 QVO, an 18 GB SLC cache, 158 MiB/s past it, §9),
  and a manifest is random small writes;
- a text index is derived but costs days to rebuild for pubmed: it moves as
  the same bytes (RULE 1), never rebuilt.

**The operator's choices (2026-11-22):**
- text indexes: "B but measure", to ssd3;
- SQLite state: "A but measure", to ssd3 in its own dataset at recordsize 16K;
- the rest: "Delete or move at your discretion". Done 23:13Z: `data/cache` deleted (808 MB); the measurement folders and `hub/` moved to `ssd3/attic/<name>`, each compared.

**Measured (München, 2026-11-23 00:49–01:31Z, the node and OCR paused; /root/measure/ssd3-trial2/).** A first run was invalid, and the reasons are kept as lessons:
- a copy of a text index mounted read-only cannot be searched, because tantivy takes its lock to read;
- a replay that sets a column to itself writes no page in SQLite.

M1, gutenberg's text index (51 GB), 72 searches each, 0 failed, the copy's text hits checked before each run:

| | fts p50 | fts p95 | total p50 |
|---|---|---|---|
| ssd4, live | 860 ms | 1,786 ms | 8,433 ms |
| ssd3 copy, primarycache=all | 406 ms | 1,162 ms | 6,353 ms |
| ssd3 copy, primarycache=metadata, page cache dropped | 405 ms | 1,749 ms (max 3,182) | 6,414 ms |

ssd4's own run gave 407 / 1,150 the night before, so it moves 2× between runs. The runs were made once each, in that order. **ssd3 is not slower than ssd4 for the text leg, uncached included; no gain is shown.** The total is the reranker's (3–5 s).

fio on ssd3:
- 30 GB sequential at 157 MB/s (942 for the first 5 s, the SLC, then a steady 155);
- 4k random writes with an fsync each: 523 IOPS, fsync p50 0.73 ms, p99 7.9 ms.

M2, wikidata's manifest (35.5 GB), copied by SQLite's online backup, caches dropped before each run. The replay was 2,000 commits of 500 random rows (updated_at+1), with a checkpoint every 100 (206 MB of WAL each), then 10 M rows in windows of 50 k:

| | commit p50 | p99 | checkpoint p50 / max | 10 M rows |
|---|---|---|---|---|
| ssd3, recordsize 16K | 119 ms | 1,214 ms | 3.26 / 3.63 s | 105 s (95 k/s), pool 8–90 MB/s |
| ssd4, the live pool | 124 ms | 2,469 ms | 4.09 / 20.8 s | 178 s (56 k/s), pool up to 256 MB/s |

The medians are equal; **ssd3 has the shorter tails and writes about a third of the bytes.** Confounds: the recordsizes differ, ssd4 ran second beside the live web and its snapshots, and each was run once.

The live write load on ssd4 (München, the evening before, 10 min in normal embedding): about 1.2 MB/s, 4.3 GB/h, Lance's writes included. That is far inside ssd3's 18 GB SLC cache.

The trial datasets and the ssd4 baseline (53.3 + 26.2 + 13 GB, and their copies on tank) are no longer needed for the decision.

**How the move is made** was put on 2026-11-23:
- A: one root for the searched vector tables on ssd4 (`LOUISE_LANCE_ROOT`), reached by a link from each collection's folder, which then moves whole to ssd3.
- B: per-collection bind mounts.
- C: code roots for state and index (128 and 14 hand-built paths).

**Decided (operator, 2026-11-23): "A".** Built (07 §7.3, §7.8; app/store/vector_place.py, tests/test_vector_place.py):
- `LOUISE_LANCE_ROOT`, identity tier, resolved by vector_place alone (tests/test_invariant_6_storage.py);
- a link into the root is `hot`, one into the build area `build`, so `take_over` leaves the first alone;
- `hold vectors move <c> --to hot --apply` adopts a table that is still the directory beside its collection by a RENAME: nothing copied (RULE 1), the name never absent, a stop between its two steps finished by the next run; two filesystems are refused;
- with the root set, a table made since goes there; `forget` and `rename` follow it.

**The procedure (the node, with the operator's word; each step checked before the next):**
1. `mkdir /mnt/ssd4/apps/louise-rag/lance`; set `LOUISE_LANCE_ROOT=/data/lance` in web and worker; deploy. Stage 6 checks it is a directory in both. The root is inside the /data dataset, so the adoptions are renames.
2. `node pause`; then, per collection, `hold vectors move <c> --to hot` (the dry run says "adopt"), then `--apply`. `find /mnt/ssd4/apps/louise-rag/collections -maxdepth 2 -name lance -type d` must print nothing: a table left as a directory would move to ssd3 with its folder. Searches answer as before, through the links.
3. The app stopped. One ssd3 dataset for all of /data (`atime=off`, `compression=lz4`, `recordsize=16K`: the operator's figure for SQLite). Copy everything but `lance/` and the caches already mounted elsewhere, keeping symlinks as symlinks (`rsync -aHAX --exclude=/lance/`). Compare the two sides by count, bytes and a sha256 sample.
4. Re-run M1 against the copy before the switch, since the copy is at 16K and M1's index copy may not have been. Text hits must be greater than 0.
5. Mount the new dataset at `/data` and `/mnt/ssd4/apps/louise-rag/lance` at `/data/lance`, in web and worker, with the nested mounts that exist today kept (`/data/cache` ssd5, `/data/files-cache`, `/data/pubmed-pack`). Start the app and run the deploy's stage-6 checks. Every collection must be served (`hold collection show`: no refusal), and each must answer a text and a vector search.
6. The old copies on ssd4 are deleted only after step 5 holds for a day, with the operator's word.

**Done (München, 2026-11-23; the operator: "B", all of it now; the website down 03:40–04:57Z):**
- Step 2: 11 tables adopted, each "by a rename (exchanged)". The row counts were unchanged, and each table answered a vector search through its link. `--apply` needs the collection paused BY NAME; `node pause` alone leaves the worker holding it.
- Step 3: the copy took 2,863 s (573 GB logical, 157 MB/s steady), and a second dry pass was empty. The two sides agree on 151,454 files and 574,784,082,677 bytes, and symlink targets hash equal. sha256 of 106 files (1 in 2000, plus every `.sqlite`/`.db` whole): 0 differ. The GPU governor writes `node.sqlite` every heartbeat, so it was stopped and `state/` copied again. On disk: 429 GB (lz4 1.24×).
- Step 4, the 16K copy (72 searches, 0 failed, text hits 20): fts p50 392.5 / p95 1,113 ms, against M1's 128K copy at 406 / 1,162. **Not slower at 16K.**
- Step 5: `/mnt/ssd3/louise-data:/data` and `/mnt/ssd4/apps/louise-rag/data/lance:/data/lance` in web and worker. The governor's `/data/state` was moved by stage 8's own code. There are no refusals, and every collection gives text hits and vector search with the same row counts.
- Since then the deploy owns the Lance root's bind (`flatten_mounts.lance_root`). Stage 6 checks that the containers' `/data/lance` IS the host's folder (device and inode), never the empty mount point under it.
- Left on ssd4 besides `data/lance`: `config/`, `secrets/`, `src/` (KB, and the deploy's code). Moving them changes the deploy's `ROOT` and ~25 host paths; that is not done yet.

## 13. The Met corpus on ssd3 (operator, 2026-12-02)

The operator, verbatim: "The Met fetch writing to tank during builds: use
ssd3, there's plenty of unused space, I bought that disk for this kind of
jobs". Measured before it (München, met.next's records build): tank was
seek-bound. A raidz1 of 4 HDDs gave 383–440 read ops/s (~95 IOPS a disk,
~110 KB an op) and 42–77 MB/s, all 8 parse children in ZFS I/O waits. The
Met fetch's and the build's writes took 143–151 ops/s of it.

The corpus moves, the PATH does not. The containers keep reading and writing
`/corpora/met`, backed by an ssd3 dataset instead of tank. The manifest's
locators are absolute paths and the derived caches are keyed on the resolved
path (app/store/derived.py), so both stay valid. The copy keeps every file's mtime
and size (`zfs send | zfs recv`, or `rsync -a`, never hard links). The unit
signature discovery compares is the sum of its files' mtimes and sizes
(app/plugins/met/source.py `discover`), so a copy that moved them would
make every object look changed and be parsed again.

The order: the fetch stopped at a unit (it resumes), the copy, the check
(files and bytes equal on both sides, then a discovery dry run reporting
nothing changed), the bind switched, the fetch resumed. The tank copy is
removed only on the operator's yes, with its size.

ssd3 is one QLC disk (§8): sustained writes past its cache are slower, which
the fetch, bound by the network, does not reach. Reads are fast, so the Met
records builds read their images from ssd3, and the plates kept for the
containers sit on ssd5 (app/pack/plate_cache.py).

## 14. The image builds on ssd4 (operator, 2026-12-08)

The operator, verbatim: "The builds moved because ssd3 write was saturated."
Measured before it (München, 2026-12-08):
- under the Met records build's ~4 GB txgs, every overlay hard link of an
  image build on ssd3 waited 36–49 s, and one dpkg step stalled 75 min;
- under the Wikipedia copy loop (~60 MB/s, fixed by b96321ce), 7af08a2's
  image build sat 38 min in dpkg: `zfs_link` → `txg_wait_synced`, 0 bytes
  written in 15 s.

**What stalls a build is ZFS's transaction-group latency, not the disk's
bandwidth.** A build creates and links many small files, and each link waits
for the open txg to sync; any large writer on the same pool makes that wait
long. So it is not cured by removing the futile writes: the legitimate large
writers stay on ssd3 (the Met records build, the build area's moves, an
origin's one-time staging copy, a deploy gate's /tmp, `docker load`).

The choice: a separate Docker daemon for builds on "the fastest drive with
space". ssd5 was too full (74 %; its build cache had reached 444 GB), so
ssd4 (PCIe 4). The image builds of 7af08a2 and b47fc64 took ~5 min there,
against 38+ min stuck on ssd3. It held 43 GB on 2026-12-09 (images 37.8 GB,
16.9 reclaimable; build cache 42.7 GB, 18.8 reclaimable), with 887 GB free on
ssd4.
The engine builds' trees are on ssd5 (`/mnt/ssd5/l520-build/out*`,
0.4–0.8 GB each).

**Asked again 2026-12-09** ("Without futile writes to ssd3, can the build
containers be moved back to ssd3?"): no, for the reason above. They stay on
ssd4 unless the operator says otherwise.

| | pros | cons |
|---|---|---|
| **ssd4 (kept)** | an image build in ~5 min; 887 GB free | a build's few minutes of I/O share ssd4 with the searched tables: an exception to §12's "ssd4 is for LanceDB only" |
| back to ssd3 | ssd4 holds the searched data alone again | builds stall whenever ssd3 has a large writer (38–75 min measured) |

If a build ever measurably slows a search, the standard remedy is the build
daemon's I/O weight (cgroups v2 `io.weight`, as `cpu.weight` already weights
the CPU), not a move. Not measured yet: installing an image still loads it
(~14 GB) into the app's daemon on ssd3, once per install, which may stall
the same way while ssd3 is busy.
