# RAGE's scan: the Bug session's rules, made common

*The operator, 2026-12-09: "The improvement rules found by bug session must
become part of RAGE API"; then "Propose what makes sense"; then **"A+B+C"**
(§5). Under RAGE's ingestion rule (rage.md §1), what more than one collection
does with its origin is built once in RAGE, and a second copy in a plugin is
a defect.*

**Who builds what** (agreed with the Bug session through München, 12-09): the
Bug session owns the container cursor (below) and docs 02/07 for it;
architecture owns A (§3), B, C and these notes. One hash, SHA-256 (the
cursor's `content_digest`): A adds no hash of its own.

**Built by the Bug session (the operator chose its option A, 2026-12-09;
branch `ccr-97590d8f-j56u36`, which München deploys one commit at a time):**

- **64e2ff86 — the container cursor's content rule.**
  - Each cursor gets a sidecar, `<plugin>_scan_digests.json`, holding each
    entry's SHA-256 and when it was hashed.
  - The stat decides only when to look again. An entry is hashed when its
    stat moved, when it was written within 2 s of being hashed (git's racy
    rule), or when its daily period is due (a scrub, spread by key).
  - Entries up to 1 GiB are hashed on threads ahead of the walk.
- **8ee9c6bd — the bounded scan unit.**
  - `Progress.resume_at` and `stage_position` keep a position inside a long
    container, with the digest of the bytes walked.
  - Wikipedia's dump walk resumes at the first stream not committed.
  - `tests/test_scan_unit_bounded.py` binds every caller of `cursor.Progress(`.
- **7e524ed9 — the publisher.** A part's keys are cached by its content root.

These are R1 and R2 for the CONTAINER CURSOR. What follows is what they do not
cover. §3 A–C below are narrowed to it.

## 1. The rules

The Bug session found these between 2026-12-07 and 12-09. Each one cost a
measured fault.

| # | rule | found on | where it lives today |
|---|---|---|---|
| R1 | **Content decides a change.** Size and mtime decide only WHEN to look again (CLAUDE.md, 12-07). | Met: two CSVs of one size written within one tick read as one file, and an object whose row moved was left out. | `acquire/met.csv_identity` (Met only) |
| R2 | **A scan resumes at its last committed unit, at every depth, and does not walk an unchanged unit again.** | Wikidata, 12-09: 18.9 % of the worker's GIL went to one manifest read per ref, over a dump already scanned, because a restart began again at the first ref. | `cursor.Progress(root=)` (wikidata's chunk sub-cursor) |
| R3 | **A count travels with the time it was true** (CLAUDE.md, 12-08). | The Library card said "+13.7 M/h" while about 16 k/h were embedded. | `status.rates`; enforced by test |
| R4 | **A pass costs what changed.** Read only the keys you need; a beat over unchanged state costs nothing. | Publisher: 9.9 % of the GIL, and `line_keys` is 265× faster. Seeding: 8 % of the GIL. | `pack/records.line_keys`, `acquire/seeding` |
| R5 | **What a closed file yields is computed once, keyed by its content identity.** | Publisher: 14.6 % of the GIL re-reading every part's keys on every pass. | `share/contribute.part_keys`, keyed by the part's BitTorrent v2 root (32740191) |
| R6 | **A pass reuses what its caller loaded.** | Publisher: 5.8 % loading the newest snapshot again after the pass had loaded it. | `share/counting.view_kwargs(snapshot=)` (32740191) |

The Bug session adds, 12-09: R1 needs a periodic re-hash (a stat can stay
while bytes change: 64e2ff86's daily scrub, its cost the operator's call); R2
holds inside a file too (8ee9c6bd's position inside a container).

R3–R6 are already common code. R1 and R2 each lived in the one plugin where
they were found.

## 2. What the plugins do today (audit of main 005cbb7e)

- **The discovery gate.** A document is fetched and hashed only when its
  ref's `(mtime, size)` differs from the manifest's (`discovery.py`). Each
  plugin builds that pair itself: 13 plugins, each its own way.
  - Ten use whole seconds: pubmed, gutenberg, deposit, step, shard, neuris,
    wikipedia, wikisource, eurlex and met (met SUMS its files' mtimes).
  - The others (legi, normattiva, embedded) use their own values.
  - wikidata, git and wikipedia's archive give no mtime.

  The gate has no settled-time guard. So a unit rewritten in the same second
  with the same size is never looked at again. This is R1's fault, in the
  gate every collection uses.
- **The container skip** (`cursor.signature`, `(mtime_ns, size)`): its
  settled-time guard did not cover the timestamp tick. **Fixed by 64e2ff86**
  (SHA-256 sidecar, racy rule, daily scrub).
- **Copies of the cursor:**
  - legi keeps its own cursor file (`legi_scan_cursor.json`, all or nothing);
  - wikisource has its own `_signature` (whole seconds);
  - EUR-Lex has its own held stats;
  - Normattiva keys its open zips itself;
  - `work_trees._identity` and `eurlex_dump`'s identity are two more.
- **No resume at all** in eurlex, normattiva, neuris, met, deposit, git, step
  and wikisource. Every scan walks every unit, with one manifest read each:
  R2's cost. It has been measured only on wikidata.

## 3. The proposal: two RAGE parts and a guard

### A. `app/rage/scan.py`: the discovery gate, built once (R1) — BUILT

- `scan.stamp(paths)` / `scan.of_stats(stats)`: the newest whole-second
  mtime and the total size of the files that decide a unit. The 13 plugins'
  own formulas are replaced; where theirs were the same value
  (`int(max(st_mtime))`, the sum of sizes) the manifest keeps its stamps.
  Whole seconds, not `mtime_ns` and inodes: the manifest's two columns stay
  as they are (no schema change); the racy rule closes the tick.
- **The racy rule** (git's index, `Documentation/technical/racy-git.txt`):
  `scan.recorded(mtime, now)` stores a stamp only once it is more than
  `RACY_S` = 2 s behind the gate's own clock; until then the row keeps NULL,
  which equals no ref's stamp, so the next scan looks again. A new, revived
  or re-signed row recorded NULL gets its content hash at once, so that look
  finds the same bytes instead of an unhashed row read as "changed".
- **The cursor's word**, `DocRef.look`: a container plugin's refs carry the
  CONTAINER's stat, so bytes that moved under an unchanged stat (64e2ff86's
  digests) were seen by the cursor and dropped by the gate. `look` forces the
  fetch and hash. Set from `Progress` in B/1 (below).
- **Carried (RULE 1)**, `DocRef.carried_from`: a plugin whose stamp VALUE
  changed names the one it recorded before; a row holding exactly it, for the
  same unit, with no `look` and a settled new stamp, is re-stamped without a
  fetch. met (the SUM of its files' mtimes: never a time, so the racy rule
  would never settle it) and eurlex (seconds floored from nanoseconds, which
  can differ by one) carry theirs. A deploy re-reads no corpus.
- Archive member times (normattiva's zip DOS time, legi's tar header) are
  the origin's, not a stat; they stay.
- Tests: `tests/test_rage_scan.py` (the defect itself, racy units keep
  their stages, `look`, the carry and where it gives way).

### B. RAGE's scan for every plugin (R2)

- `cursor.Progress` (with 64e2ff86 and 8ee9c6bd) is RAGE's scan. It stays
  in `app/plugins/cursor.py`; rage.md §4 names it there (wrap, do not move).
- Units nest, dump → chunk → …, as wikidata's do now.
- Every plugin's discover yields through it:
  - legi's own cursor and wikisource's own signature move onto it;
  - the eight plugins with no cursor get it.
- Order: by each collection's measured scan cost, largest first:
  - the cost is read from the worker's "corpus scan" lines and a py-spy
    `--gil` sample, as wikidata's was;
  - each commit carries its plugin's before and after.

### B/1. The cursor's word, and what is derived from a container — MERGED (#1318, main cc9e3496)

- `Progress.moved(path)`, asked once `unchanged` answered False: True where
  the cursor recorded the container's digest and this scan did not read those
  bytes, or the scrub dropped the entry. False with no digest yet, for an
  entry recorded before members, and for one never recorded: the refs' own
  stamps judge, as before. A look at a row that never recorded a hash reads
  as changed, so "no digest = moved" re-derived a corpus moved to new inodes
  before its scrub (`test_gutenberg_scan_signature` caught it). THE RESIDUAL,
  chosen (the Bug session's review): an entry not yet scrubbed, rewritten in
  place with the same size within the same mtime second, is caught only from
  its first digest — its first walk, or its scrub within a week of the
  deploy. pubmed, gutenberg, shard, wikidata, wikipedia (dump,
  index, page_props), the wikipedia archive and embedded through it pass it
  as `DocRef.look`. The guard: every plugin that builds a `Progress` asks it.
- **A look must not read the old bytes.** pubmed's pack and wikipedia's
  page_props table were fresh by the container's (size, mtime): a forced
  fetch read the record out of a pack built before the bytes moved, and the
  gate found nothing changed. On the cursor's word the plugin passes
  `Progress.content(path)` (the SHA-256 the scan already read, its full
  stat, when; no second read), and `ContainerPack.ensure(content=)` keeps a
  pack only if it records that digest (`louise.source_sha256`), else
  rebuilds it. The digest is recorded only when the container's full stat
  (git's index fields) was the hashed one through the whole build and
  settled before the hash. Packs already built stay fresh (RULE 1): only a
  moved container's pack is rebuilt. A process notices a pack another one
  replaced by the pack's own inode and mtime and drops its row-group cache.
  pubmed's `.md5` check is cached per full stat and forgotten on the word.
- **A defect the look exposed**, reachable before it whenever a baseline
  file's stamp moved: walking a PubMed container again revived every article
  a later update file had retracted (the tombstone keeps the older locator
  and no hash). The gate's `_withdrawn_later`: a deletion tombstone is
  re-added only by a LATER unit in the origin's order.
- Tests: `tests/test_rage_scan_look.py` (15). Without the look, without the
  pack's verification, or without the tombstone rule, the end-to-end tests
  fail.

### C. Named, not moved (R3–R6)

They are already shared and tested. RAGE's table (rage.md §4) lists them so
that a new plugin finds them.

### The guard

`tests/test_rage_scan_rules.py`, shaped like invariant 5's guard:
- BUILT with A: no module under `app/plugins/` reads a whole-second time
  itself (`st_mtime`, nanoseconds floored to seconds, `getmtime`), except the
  two carried stamps, each named with its reason; an allowance whose line is
  gone fails. Every stamp discovery writes goes through `scan.recorded`.
  Nanosecond times kept whole key caches by physical identity and stay.
- With B: every registered plugin's discover goes through `Progress`, or
  names its exemption with a reason.

**Two review points sent to the Bug session on 64e2ff86 (cost, not
correctness):**
- the daily scrub reads every held container once a day. Its bytes per day
  on this node and its read rate are owed before it runs; with `ctime_ns`
  and `ino` in the stat, as git's index keeps them, the period is the
  operator's call;
- a changed container is read three times (the hash, the walk, then
  `stage()`'s own hash). `stage()` could take the digest already made.

## 4. Costs

- **A** touches 13 plugins' discover. Each gives the same refs as before
  (their tests unchanged); it does not touch the cursor (64e2ff86).
  - After deploy there is no fetch for an unchanged row (the carry).
  - A racy unit is hashed once when first seen and once when it settles.
    Few are: acquisition gives a landed file the origin's Last-Modified
    (#1268), so it is settled the moment it lands; only a file the node
    writes itself, or one rewritten in place, is ever racy.
- **B** asks each plugin to name its units. A plugin's first scan after
  deploy walks once, as today; after that, a restart resumes.
- **Not known yet:** the scan cost of each plugin other than wikidata.
  B's order waits on it, but B's build does not.

## 5. Decision

**The operator chose A + B + C (2026-12-09).** A is built (§3). B follows
plugin by plugin on top of the Bug session's cursor branch once it is in
main, normattiva first (20.9 % of the scan cost measured), then met (17.6 %),
each commit with its before and after. C is rage.md §4's rows.
