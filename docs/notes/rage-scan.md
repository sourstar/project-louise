# RAGE's scan: the Bug session's rules, made common

*The operator, 2026-12-09: "The improvement rules found by bug session must
become part of RAGE API"; then "Propose what makes sense". Under RAGE's
ingestion rule (rage.md §1), what more than one collection does with its
origin is built once in RAGE, and a second copy in a plugin is a defect.*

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

R3 and R4 are already common code. R1 and R2 each live in the one plugin
where they were found.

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

### A. `app/rage/origin.py`: the stamp and the identity (R1)

- `stamp(paths)` is the discovery gate, built one way for every plugin: the
  newest `mtime_ns`, the total size and the inodes of the files that decide
  the unit. No plugin reads `st_mtime` or `st_size` for the gate again.
- **The racy rule** follows git's index (`Documentation/technical/racy-git.txt`):
  - A stamp whose newest mtime is not older than the moment it was recorded,
    minus one tick, is not trusted. The unit is fetched and hashed again on
    the next scan, until a scan records it settled.
  - This closes the one case size and mtime cannot see: two writes within
    one tick.
  - It is `mark_if_settled`'s guard, carried down to every document.
- Content identity for containers is 64e2ff86's `content_digest`. A document
  inside a container is covered by its container's digest. So the gate needs
  no daily rehash per document: the racy rule alone closes the tick.
- **Carried (RULE 1).** A manifest row whose stored whole-second mtime equals
  the new stamp, truncated, is rewritten without a fetch. A deploy re-reads
  no corpus.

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

### C. Named, not moved (R3, R4)

They are already shared and tested. RAGE's table (rage.md §4) lists them so
that a new plugin finds them.

### The guard

`tests/test_rage_scan_rules.py`, shaped like invariant 5's guard:
- no module under `app/plugins/` reads `st_mtime`, `st_size` or `getmtime`
  except through `app.rage.origin`;
- every registered plugin's discover goes through `app.rage.scan`, or names
  its exemption with a reason.

**Two review points sent to the Bug session on 64e2ff86 (cost, not
correctness):**
- the daily scrub reads every held container once a day. Its bytes per day
  on this node and its read rate are owed before it runs; with `ctime_ns`
  and `ino` in the stat, as git's index keeps them, the period is the
  operator's call;
- a changed container is read three times (the hash, the walk, then
  `stage()`'s own hash). `stage()` could take the digest already made.

## 4. Costs

- **A** touches 13 plugins' discover. Each must give the same refs as
  before, under a test per plugin. It does not touch the cursor (64e2ff86).
  - After deploy there is no fetch for an unchanged row (the carry).
  - Racy units, those that landed in the last tick, are fetched once more.
- **B** asks each plugin to name its units. A plugin's first scan after
  deploy walks once, as today; after that, a restart resumes.
- **Not known yet:** the scan cost of each plugin other than wikidata.
  B's order waits on it, but B's build does not.

## 5. Choices

What this is: whether each collection writes its own check for "has the
origin changed?" and "where did the last scan stop?", or calls RAGE's one.

| choice | effect | pros | cons |
|---|---|---|---|
| status quo | the rules stay where they were found | no change | **Not offered.** The gate's blind spot (§2) is a known defect in every collection, and "fix it after" is never an option. Plugins keep copying whichever neighbour they start from. |
| **A** (defect fix) | one document stamp, the racy rule, the carry | closes R1 in all 13 gates; no corpus re-read | 13 plugins' discover touched; racy units fetched once more |
| **A + B** (recommended) | A, then the eight plugins without Progress (and legi's own cursor) moved onto it, plus the guard | every collection resumes after a restart and skips what is unchanged; the guard stops a new copy | the largest change: two PRs; B's order needs each plugin's scan cost measured |
| A + B + C | as above, and R3/R4 named in rage.md §4 | a new author finds all four rules in one place | naming only; nothing runs faster |

**Recommendation: A + B + C**, as two PRs: A (with C's two lines) first,
then B plugin by plugin in measured order. **If the operator says nothing:**
A is built now, because it is a defect fix; B waits for the word.
