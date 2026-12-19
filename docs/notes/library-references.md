# The Library lists the reference sources (operator, 2026-11-30)

The operator, in München, after asking why TLIO and wikisource-readings appear neither as collections
nor as annotations: "List them as well". A reference source (06 §6.5) is a node-local table set in
`refs.db`, synced by `louise dev refs-sync`, consulted for facts by key and never ranked (invariant 4).
The Library shows it as a THIRD KIND beside collections and annotations: shown, read only, no form
(RULE 2). DESIGN; built by Architecture; deployed on the operator's word.

## What a row shows

| field | from |
|---|---|
| name, and one line saying what it is | the source's `source_id` and its module's first docstring line |
| what it answers | its `namespaces` (`celex:`, `eli:`, `urn:`/`akn:`, `wikidata:`, …): "facts by these ids"; or, for a readings source (TLIO, wikisource-readings), "readings of words and forms" |
| licence class and acknowledgement | the source's `license_class`, and the ack state from `app/engines/licensing.py` (THE resolution, invariant 9); the acknowledgement itself stays a command, never a dialog |
| version | `ref_version` (the source's code), beside the one the store last synced (`ref_meta`) |
| rows per table | `ref_meta.sync_info`'s `tables`, counted at the END of each completed sync (below), never at view time |
| last sync, and what it read | `ref_meta.synced_at`, and `sync_info`'s `src`: the folder the sync was given |
| shared | "local only": a reference source never travels (06 §6.5); TLIO adds its own note, "non-commercial use, pending clarification of its terms" |

A source registered but never synced shows "not synced yet" and what `refs-sync` would read. A source
whose input is missing says which input, and what would supply it (RULE 2).

## The counts: at sync time, never at view time

A `COUNT(*)` over refs.db's large tables ran past 60 s from the shell (München, 2026-11-30), so a page
never counts.
- `ref_meta` gains `sync_info`, a JSON `{"tables": {table: rows}, "src": <the folder the sync read>}`
  (as built, app/refs/store.py; the yellow and red sources' acknowledgement is read under that folder).
- It is written by the same statement that writes `synced_at`, from one `COUNT(*)` per table at the end
  of a sync that completed. That is once per sync, in the sync's own process, which runs far longer
  than its counts.
- A skipped sync (the version and input unchanged) keeps the counts it has.
- A store synced before the column shows "not counted yet (counted at the next sync)".
- The column is added the way `input_mtime` was: `ALTER TABLE` under `BEGIN IMMEDIATE`, checked again
  under the lock.

## Where it is served

- `GET /api/refs`, one row per registered source with the fields above. The Library's References
  section is its client (07 §7.4: the page and the API give the same list).
- It reads the registry and ONE small table (`ref_meta`): no join, no count, no scan of a source's
  tables.
- The same readers see it as see the Library. A reference source holds no record a reader could open,
  so there is nothing to hide per user.

## Tests

- The row's fields come from a fake registry and `ref_meta`.
- The counts are written at a sync's end and kept by a skipped sync.
- An old store without the column says "not counted yet".
- The route does no `COUNT(*)`: a test asserts no SQL statement but the `ref_meta` read.
- The page draws each kind's section.
