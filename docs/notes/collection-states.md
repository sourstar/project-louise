# Collection states: online and offline (operator's proposal, 2026-11-29)

Status: **decided (operator, 2026-11-29: "I agree with all Q1, 2 and 3
proposal")**. Step 1 of §5 is built: the `state` key (07 §7.8), `hold
collection state`, offline honoured by search, the worker, boot, sharing and
the Library (app/hold/collection_lock.py `set_state`, app/engines/collections.py `kept`,
tests/test_collection_states.py). Steps 2–5 are built too (§5): the bytes move, by the running
worker since 2026-12-07 (app/hold/shelf_mover.py).

## 1. The proposal, verbatim

> 1. Online: accessible for queries, hidden flag hides it only for non admin.
> 1A. Ready: vectors on fastest persistent memory (ssd4 for us)
> 1B. Lazy: vectors on slower (but ideally bigger) persistent memory (ssd3)
> 2. Offline: not accessible for queries by anyone
> 2A. Parked: vectors, indexes and corpus moved to the archive persistent storage; easy to roll back
> 2B. Retired: as parked but indexes are pruned.
>
> A collection or annotation can be either saved/imported in the equivalent of a parked or retired one (as long as the indexing is available for the backup).

Amended the same day: "1B slower persistent memory also for indexes".

## 2. Where each part lives on this node

| state | Lance table (vectors and their index) | text index | manifest and state | corpus | searched | stages run | seeds |
|---|---|---|---|---|---|---|---|
| Ready (1A) | ssd4, `LOUISE_LANCE_ROOT` | ssd3 | ssd3 | where it is now | yes | yes | yes |
| Lazy (1B) | ssd3, beside its collection | ssd3 | ssd3 | where it is now | yes | yes | yes |
| Shelved (2A) | archive root (tank1) | archive root | archive root | archive root | no | no | yes (Q3) |
| Boxed (2B) | archive root | pruned (Q2) | archive root | archive root | no | no | yes (Q3) |

1B's amendment holds with no extra mechanism:
- the vector index is inside the Lance table, so it moves with the vectors;
- `/data` has been on ssd3 since 2026-11-23, with only `data/lance` on ssd4
  (storage-tiering.md §12: "ssd4 is for LanceDB only"), so the text index is
  on ssd3 in both online states.

Lazy is therefore the whole collection on ssd3. Every table was in that place
before `vectors move --to hot` adopted it. The move back, `--to lazy`, is
what is missing. The largest corpora (pubmed, wikipedia, wikivec) are on tank already
(storage-tiering.md §5, STATUS 5i). For those, going offline moves only the
manifest, the text index and the Lance table.

## 3. Rules

- **The state is desired state** in the collection's file (07 §7.8), as
  `state = "ready" | "lazy" | "shelved" | "boxed"`, beside `locked` and
  `hidden`. The worker converges to it (invariant 10). With no `state`, a
  collection stays where its table is now, and that is what it shows.
- **`hidden` and `locked` stay separate flags** and apply while online.
  Offline also means paused and locked.
- **Offline means nobody searches it, the admin included.**
  - Boot does not read it.
  - The space check (invariant 1) runs on its way back online, before its
    first search.
  - An offline annotations collection's claims are not shown.
- **Moves reuse `vectors move`.** It already has a journal, an atomic
  exchange and resumes after a stop (invariant 2). Moving a manifest needs
  the collection's writers stopped, and RULE 1 lets the node stop for that.
- **The archive root goes on tank1.** `forget` and `rename` must know every
  archive root first (STATUS, "tank1, tank's successor").
- **Importing straight into Shelved or Boxed** passes the licence gate like
  any other import (invariant 9).
  - Boxed is the form a collection travels in: records and vectors, with no
    text index and no Lance index (storage-tiering.md §4). A peer's copy
    therefore lands there.
  - Shelved is our own whole copy.

## 4. The questions, decided (operator, 2026-11-29: all three as proposed)

- **Q1. Names.** Default: Shelved (2A) and Boxed (2B).

  | name | why not |
  |---|---|
  | "Parked" | already means a model held in host memory (the keeper, `/backend/park`) |
  | "Retired" | `retire-superseded`'s word |
  | "Archived" | the corpus archive on tank and the worker's archive passes |

- **Q2. What Boxed prunes.** Default B: every derived index (text, vector,
  catalogue), rebuilt on the way back. It never prunes the records, the
  vectors or the corpus. Note that PubMed's text index takes days to rebuild.
- **Q3. Seeding while offline.** Default: an offline collection still seeds,
  from the archive root, so peers do not see it go dormant (08 §8.6).
- **Lazy is slower, measured:** a cold dense search with the table on ssd3 is
  ×3.8 slower than on ssd4 (p50 352–384 ms against 96–101; storage-tiering.md
  §8, 2026-11-07). The text leg is not (§12).

## 5. Build, one PR per step

1. **Built (2026-11-29).** The state in the file. Search, the worker, boot and
   the Library honour offline. No bytes move yet. How: offline is a cause of
   KEPT beside the lock (`collections.kept`), so every reader of `load_all`
   leaves it out by the lock's one rule (docs/notes/collection-lock.md §1),
   and the lock's refusals guard the way in and out; the one difference, it
   still seeds, is the seeder's listing (`share.seeder.with_annotations`,
   `share.gossip`), which takes offline collections that are not also locked.
2. **Built (2026-11-29).** `vectors move --to lazy`, and `hold collection
   state <c> ready|lazy --apply` moving the table where the state says (the
   collection paused, as for every move). With a Lance root the directory
   beside a collection is now told apart as `lazy` (app/store/vector_place.py
   `tier`), so `--to hot` of it COPIES across two filesystems, where before
   it was judged already hot and the adoption refused it, naming itself as
   the way.
3. **Built (2026-11-29).** A whole-collection move to and from the archive
   root (`LOUISE_ARCHIVE_ROOT`, app/hold/shelf.py): the vector table first taken
   into the folder, then the folder copied, verified (tree digest, the
   table's rows), switched by one `renameat2` exchange so `<root>/<name>`
   becomes a link to `<archive>/<name>`, the source removed; back the same
   way. The record and journal are in the node's state, outside the folder.
   From the command line an OFFLINE pass: it moves a manifest, so it takes
   the node-wide worker lock (the node stopped); the running worker's mover
   does the same since step 5 (decided C). `forget` removes the archive
   folder; `rename` renames it and relinks. Paths the manifest stores keep
   resolving through the link.
4. **Built (2026-11-29), but the import.** Boxed: every derived index pruned
   before the folder is shelved, so it is never copied (app/hold/shelf.py
   `prune`) — the collection's own text index emptied (language groups,
   catalogue, facets) with its index marks reset, and every Lance index
   dropped by Lance's own `drop_index` and `cleanup_old_versions`; a reader
   of a sister's index keeps her groups and its marks. Rebuilt by the worker
   once online: the marks make the text stage index it again, the catalogue
   backfill and the facets find no index, and `vector_index.ensure` builds
   what a table lacks. OPEN: importing a peer's copy straight into Boxed.
5. **Built (2026-12-07): the Archive tab** (operator, verbatim: "Make an
   archive tab with the offline collections, shelved and archived. The
   online collections shall have an "shelf" button moving the collection in
   shelved state. The collection is not visible anymore in library but in
   archive. There the collection has "unshelf" and "box" buttons in shelved
   state, and unbox only in boxed state. Both unshelf and unbox bring the
   collection back to the online state and the library tab. Any change of
   state must be confirmed."). app/hold/archive.py, `GET /admin/archive`,
   `GET|POST /admin/library/<c>/state[/plan]`:
   - each button writes the state by `set_state`, the command line's
     writer, so both refuse alike; its confirmation is `plan`, the same
     refusals asked with nothing written (`set_state(dry_run=True)`), with
     what the act does and its sizes (the folder to move, the indexes a box
     deletes);
   - "the online state" is decided, not asked (RULE 2): `lazy` where the
     table is the directory beside the collection on a node with a Lance
     root, `ready` otherwise, so a shelf and an unshelf with nothing moved
     between leave the collection as it was;
   - the buttons move and delete NO bytes themselves: the worker does, in
     the background — decided below.

   **The bytes: the running worker (operator, 2026-12-07, "C", over A — the
   operator runs `--apply` with the node stopped — and B — the node stops by
   itself for it).** app/hold/shelf_mover.py, a thread of the worker
   (scheduling.md §1), a beat a minute, one collection at a time:
   - shelved: the folder to the archive root; boxed: the indexes pruned
     first, then the folder; online again: the folder back, then the vector
     table where `ready` puts it — the collection KEPT meanwhile
     (`collections.coming_back`: not searched, not run, on the Archive tab,
     not the Library), so nothing opens its manifest from the archive root;
   - nothing holds it open, proved before a byte moves: its own lock taken
     (no `hold` command meanwhile; `--apply` takes the node-wide lock and so
     never runs beside the worker); the seeder, its one reader, lists it
     without a manifest connection while it moves — its torrents go on — and
     the mover waits, bounded, for the one it held to close; then no SQLite
     file of the folder open in the worker (`/proc/self/fd`);
   - a SIGTERM, or its file turned the other way (a shelf undone while it
     moves), stops the copy within a block; the journal resumes it, or a
     move not yet switched is given up (`shelf.abort`: the partial copy
     removed, the folder untouched where it was);
   - a deferral (the lock held, the seeder's handle, no room, no mount) is
     said once and on the card, and asked again the next minute; an error,
     after an hour;
   - the thread says once that it runs, on which root, and where an offline
     folder goes (the archive root, or none); a beat that fails is said once
     per cause (2026-12-07: the first deploy logged nothing, and an idle
     mover read the same as a dead one).
   The cost: the copy is app/store/vector_place.py's, measured at ~11 GiB/min
   inside ssd3 (storage-tiering.md §5, 2026-10-31) and capped by ssd3's
   158 MiB/s sustained writes when it lands there; the Archive tab shows how
   far it is (the journal's bytes against the folder's).

   **First real boxings, read on the node (München, 2026-12-07).** The
   operator boxed four collections from the Archive tab (POST 20:02:01Z);
   the mover pruned them one a beat:

   | Collection | pruned at (Z) | text index | documents | Lance indexes dropped |
   |---|---|---|---|---|
   | Normattiva | 20:02:16 | 8.8 GiB | 342,082 | 3 |
   | legi_F | 20:04:05 | 3.8 GiB | 2,396,458 | 3 |
   | EUR-Lex5 | 20:06:08 | 28.1 GiB | 933,246 | 3 |
   | NeuRIS | 20:06:11 | 110.2 MiB | 5,536 | 0 |

   EUR-Lex5's `index/` reads 0 bytes after. No folder moved: the node names
   no archive root (`LOUISE_ARCHIVE_ROOT` unset), so the move's MiB/s, the
   seeder's let-go and the deferrals are still unread; RSS was not sampled.
