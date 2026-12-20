# The layout of app/

*Architecture, 2026-12-18, measured on main 77aec6f. The operator: "Analyze
the whole architecture and propose a consistent and robust layout also at
the light of the recurring issues." §1 to §9 are the PROPOSAL as it was
put. **DECIDED the same day** — the operator: "D plus import-linter, but
not on the live node, I need it untouched until January". §10 is the
decision, how it is carried out, and where the work stands.*

## 1. The finding

`app/` has no layers the code can be held to. An import can be written at
the top of a file or inside a function; counting both, 364 of its 522
modules (217,210 of 261,951 lines, 83 %) import each other in one loop,
so that from any of them every other can be reached. Every document that
states a boundary states it in words, and almost none has a test (§3).

The code is nevertheless close to layered. Under the seven layers of §4,
2,970 of its 3,156 imports already point downward. 186 (6 %), in 98
modules, point upward. Without those 186 the loop of 364 falls apart into
loops inside single layers, the largest of 75 modules (the plugins,
acquisition and the flat modules between them) and 39 (the custody verbs
of `hold`, which call each other).

The record of incidents (§2) says what a layout can and cannot do. Of 230
catalogued:

- 95 (41 %) are outside any layout: a measurement mis-run, a dependency's
  behaviour assumed, a check that could not fail, an operations slip;
- 75 (33 %) are about what runs when: a cost that grows with the corpus,
  serial work, a race, memory without a budget, a wait without a bound;
- 48 (21 %) are a rule or a fact that lived in several places and was
  missing from one;
- 12 (5 %) are a declaration that did not match what ran.

Directories fix none of these. So the proposal has two parts:

- **layers**, with a check that refuses a new upward import (§4, §6);
- **eight things that get one place each**, each with a test that finds
  what was left out (§5). One of the eight is the table of the worker's
  stages, where the largest group sits.

Neither part rewrites anything: the existing code is wrapped and moved
when it is next touched, as CLAUDE.md requires.

## 2. The recurring issues, by cause

230 incidents were catalogued from the notes: `STATUS.md` (145), the
pitfalls of scheduling.md (34), measuring.md (22), lessons-learned.md
(17), CLAUDE.md's rules (9) and the amendments of architecture-v2.md (3).
The cause of each is the note's own sentence; the grouping of causes is
this note's. Two limits on the numbers. `STATUS.md` was read in full from
2026-11-27 on and sampled before that, so this is a sample, denser for
the last three weeks. And about a tenth of the incidents would fit a
second group as well.

| Cause | Incidents |
|---|---|
| **What runs when** | **75 (33 %)** |
| A cost that grows with the corpus or with progress, not with the work available | 21 |
| Serial work where the profile allowed many | 12 |
| A race, a lock's scope, the worker against itself | 11 |
| Memory or card room with no byte budget | 9 |
| A deferral or a refusal recorded as an error; one unit's failure taken as the pass's | 8 |
| A stall that nothing re-arms | 6 |
| A wait without a bound, a stop not honoured | 4 |
| A refusal or a fallback that said nothing | 4 |
| **A rule or a fact in several places, missing from one** | **48 (21 %)** |
| A rule, a fix or a guard on one path; a sibling path reached the same thing without it | 17 |
| One fact kept or counted in two places that disagreed | 10 |
| The signature of a change did not cover what changed | 9 |
| Identity by name, path or position | 8 |
| One large thing built by many threads at once, site after site | 4 |
| **What was declared is not what ran** | **12 (5 %)** |
| **Outside any layout** | **95 (41 %)** |
| A measurement mis-run or misread | 23 |
| A dependency's behaviour assumed, not read or measured | 22 |
| A check that could not fail for the defect | 13 |
| An operations slip: a deploy, a rollback, a signal | 11 |
| A fix that introduced or moved the defect | 8 |
| Corpus fidelity | 6 |
| Unclassed | 12 |

What the notes themselves say came back:

- **A large thing built by every thread at once**, at four sites:
  2026-10-30, 2026-11-08, and twice on 2026-12-07 ("THE SAME MISS, A THIRD
  SITE").
- **"No downloads" that did not reach the fetch in flight**, for three
  switches: seed-only (2026-09-13), the freeze, `acquire_enabled`
  (2026-11-26, "THE SAME OMISSION").
- **A cache or a cursor keyed on a name**, three times.
- **Four paths that deleted vectors and left the document marked
  embedded** (2026-11-07).
- **A status computed three times with three definitions** (2026-11-07),
  then a rate taken from a borrowed clock (2026-12-08).
- **The gate run once per collection**, twice in two days (2026-12-05,
  2026-12-06).
- **Two chat models loaded together**, by three ways (2026-12-14).
- **A records build on one core**, twice (2026-10-24, 2026-10-30).
- **OOM loops** of 13, about 150, 20 and 43 kills (2026-11-07 to
  2026-11-19).
- **Scheduling "reworked six times in one day"**, three of the reworks
  fixing what the previous one had introduced.
- And on 2026-12-18: a derived collection that lost an input of its cut
  (#253), and a step-sister that had no replacement step (#254).

Two readings of this table carry the proposal.

**The second group has one shape.** The rule was right and was applied
where its author was looking. The fix was the same each time, and it is
the notes' own: put the thing behind one function and add a test that
names every caller ("the test now names all of them", 2026-11-26). §5
does that before the next incident instead of after it.

**The first group has its rules already.** scheduling.md §3 states
eight and CLAUDE.md a dozen more, each paid for. Of the eight causes in
that group, the notes name a test that covers every case for one (query
plans). The others are tested at the site where an incident happened, or
reviewed. §5.6 gives one test over every stage to the rules a table can
test: a deferral recorded as an error, a stall, an unbounded wait, a
silent refusal, serial work (34 incidents). It cannot do the same for
the rest. A cost that grows with the corpus (21) shows only against a
real manifest, which is §5.7. A race and a memory budget (20) get a
declaration per stage, not a proof.

## 3. What was measured

The script is an AST walk of every `app/**/*.py`; imports inside
functions are counted separately from those at the top of a file.

| Package | Modules | Lines |
|---|---|---|
| flat, directly under `app/` | 168 | 112,586 |
| `hold` | 86 | 53,283 |
| `plugins` | 85 | 30,864 |
| `acquire` | 43 | 20,133 |
| `share` | 28 | 10,821 |
| `ask` | 24 | 8,667 |
| `refs` | 19 | 5,559 |
| `bundles` | 13 | 5,318 |
| `pack` | 9 | 4,520 |
| `rage` | 19 | 4,225 |
| `vega` | 13 | 2,617 |
| `verify` | 8 | 1,840 |
| `transfer` | 6 | 1,518 |
| **all** | **522** | **261,951** |

- **Imports.** 1,080 at the top of a file, 2,115 inside a function
  (66 %). With the top-level ones alone there is no loop: an import
  inside a function avoids the loop when the module loads, and the
  dependency is still there.
- **Four modules are a quarter of the code.** `louise.py` 11,585 lines,
  `worker.py` 9,627, `web.py` 6,803, `api.py` 2,072. Together they hold
  855 functions and import 291 of the other modules between them.
- **`louise.py` is not thin.** 07 §7.4 calls it "one function per command,
  calling the modules below". It has 136 command functions (5,032 lines;
  44 of them longer than 40 lines) and 151 helpers (3,906 lines), among
  them `_sister_new` (440 lines), `_recreate_carry` (146) and
  `_recreate_swap` (93). `share.accept`, `share.fetch` and `jobs` import
  `louise` to reach them; `hold.deposit`, `bundles.importer`,
  `bundles.genesis` and `run_check` import `worker`.
- **`hold` is three kinds of code.** Its docstring promises that "a script
  that computes a Codex id must not need a database, an encoder or a
  network". That is true of 15 of its 86 modules (7,576 lines): those
  import nothing above the format. Twelve are RAGE's model work (§4). The
  rest are the custody verbs.
- **A collection's files are named by hand.** 258 places in 89 modules
  join a collection's folder to `state`, `shard`, `vectors`, `index`,
  `parts`, `bundles`, `runs` or `figures` (a count of the literals, so
  approximate). The verbs that move or delete a whole collection each
  carry their own list of what a collection is made of.
- **The manifest is everyone's.** About 130 modules contain SQL, 60 read the
  `documents` table, 44 open a database themselves.
- **The node's root is ambient.** 53 modules call `louise_root()`;
  `collections._load_one` reads a collection's Codex from it whatever
  root the caller passed.
- **Two Codexes are compared in six modules**, by nine functions
  (`seed.record_differences`, `carry.space_differences`,
  `carry.layers_version_only`, `carry.origin_only_adds`,
  `refit.layers_refit_only`, `recreate.same_text_space`,
  `collection._same_reference`, and two in `louise.py`).
- **Three modules write a Codex file** (`hold/collection.py`,
  `hold/refit.py`, `hold/pin_run.py`), and twelve differently named
  journal files record a long verb's progress.
- **Tests.** 1,141 test files. Seven of them hold an architecture rule by
  reading the source (the GPU boundary, bandwidth, storage, the origin
  form, the backend templates, RAGE's names, no hard links). None reads
  the import graph.

### What the documents already decide

Most of this layout is already written down. What is missing is the
check.

| The documents say | Where | Held by a test? |
|---|---|---|
| Hold is "everything about keeping your own copy complete, current and checked, with no other peer involved" | 01, `hold/__init__.py` | No. 22 module-to-module imports go from `hold` into `share`. |
| "Everything under `share` is something under `hold` plus a transport, one to one" | 01, 07 §7.1 | No. |
| `louise.py` is "one function per command, calling the modules below", and a module that backs no command "never becomes the place a command's behaviour lives" | 07 §7.4 | No. |
| `hold` "imports nothing heavy" | `hold/__init__.py` | No. True of 15 modules of 86. |
| RAGE is "the one code path"; a part of it living elsewhere "moves in when its code is next changed" | rage.md §1, §4 | Its names only (`tests/test_rage_name.py`). |
| "Every writer stays in the worker; the pool only computes" | scheduling.md §3 | No. |
| "Every value has exactly one home" | 07 §7.8 | No. |
| "Architecture owns the template … A session never adds a mechanism the template lacks" | collection-template.md §1 | Review. |
| One resolution each for the licence gate, the configuration tiers, the document stages, the budget, the GPU boundary, the cache directory | CLAUDE.md invariants 5 to 10, `status.py` | Yes, each. |

The last row is the argument for §6. The boundaries that have a test are
the ones that held; CLAUDE.md says the same of its invariants ("the ones
enforced by review alone are the ones that have drifted").

Statements that are stale today, to be corrected with stage 0 (§7):

- `hold/__init__.py` lists `hold.index` and `hold.key`, which do not
  exist, as modules that "mirror the command tree one to one"; the
  package has 86 modules and 07 §7.4 names 19.
- `rage/__init__.py` lists five parts; `app/rage` has eighteen, and
  rage.md §4 names a different set.
- `pack/__init__.py` describes `pack build` and `pack verify`, retired by
  07 §7.6.
- Four docstrings (`bundles`, `transfer`, `verify`, `plugins/base`) give
  as their authority `architecture-v2.md`, superseded on 2026-10-25, and
  `verify` and that note still plan for a coordinator that 01's promise 6
  excludes.
- "The template" names two things that do not refer to each other: the
  storage templates of collection-backend.md (`app/engines/backend.py`) and the
  ten layers of collection-template.md.
- scheduling.md §8 cites `docs/architecture-v2.md` and `docs/STATUS.md`;
  both are under `docs/notes/`.

## 4. The layout: seven layers, and imports go down

A module imports its own layer and the layers below it, whether the
import is at the top of the file or inside a function. The names are the
documents' own (01, 07 §7.1, rage.md); only "format", "store" and
"engines" are new words, for things the documents describe without
naming.

| # | Layer | What it is | What is there today |
|---|---|---|---|
| 0 | **format** | Every byte 09 fixes, and the pure functions that make it: the Codex and its ids, record lines and roots, chunkers, cleaning and layers, bundle and envelope bytes, seals, the plugin protocols. No file of a node, no model, no network, no pool. | 15 `hold` modules (`codex`, `bundle`, `envelope`, `figures`, `vectors`, …), `verify/`, `bundles/format`, `chunking`, `layers`, `plugins/base` |
| 1 | **store** | A node's files: where each thing of a collection and of the node is on disk (07 §7.8), and the only code that opens it. The manifest, the node database, the Lance table, the text index, the derived caches, the locks, the three configuration tiers, the acknowledgements. | `db`, `node_state`, `config`, `platform_config`, `vector_*`, `fts`, `text_index`, `derived`, `licensing`, … |
| 2 | **engines** | The machines that do one kind of work for any caller and know no command. Four of them: `acquire` with `transfer` (bytes, under the budget); `plugins` (an origin into records, adapting a template); RAGE (rage.md: it chooses, fills, shares the card, admits and measures, and holds the ingestion every collection shares) with the model clients it feeds; `parallel` (the pools). | those packages, `vega`, twelve `hold` modules that are RAGE's model work (`embedder`, `runs`, `gate_answers`, `calibrate`, `describer`, `read_stage`, `read_run`, `model_pass`, `figure_embed`, `image_embedders`, `origin_run`, `cpu_reference`) and 41 flat modules (`embeddings`, `llm`, `model_*`, `gpu*`, `run_check`, `discovery`, `collections`, …) |
| 3 | **hold** | Custody "with no other peer involved": one module per `hold` noun, each verb a resumable change to one collection. | 58 `hold` modules, `bundles/`, `status`, `copy_state` |
| 4 | **share**, **ask** | `share`: "a Hold function plus a transport". `ask`: retrieval, reading, chat and voice. Neither imports the other (13 imports cross between them today). | `share/`, `ask/`, and 39 flat modules that are Ask's (`retrieval`, `reading`, `question_*`, `speech`, `voice*`, …) |
| 5 | **node** | The daemon: the rounds, the scheduler, the stages and maintainers, the job queue, health. It "adds no operation of its own" (07 §7.1). | `worker`, `jobs`, `health`, `node_show`, `scheduled_checks`, … |
| 6 | **surfaces** | The command tree, the HTTP routes, the pages, MCP. Each parses, calls one function below, and renders. | `louise`, `api`, `web`, `ask/api`, `ask/mcp`, `share/api` |

RAGE is an engine, not a layer above the engines. Its ingestion rule has
the plugins call it ("built once here and called by the plugins"), and
the model clients call its dispatch.

Where today's 186 upward imports are:

| From → to | Imports | What it shows |
|---|---|---|
| engines → hold | 52 | RAGE's gate and stages, the records build and the collection loader reach into custody: `hold.collection` (7), `hold.shard` (5), `hold.calibration` (5), `hold.check` (4). Some of these targets are format in substance and would move down. |
| store → engines | 38 | Storage modules load a whole collection (9), call the embedding client (9) and the pool (5). |
| hold → share, ask | 32 | Hold asks the seeder which snapshot is current (`seeder.current_snapshot`, eighteen calls): a custody fact kept in `share`. |
| engines → share, ask | 24 | The model clients and the warm-up know which questions are being asked (`query_trace`, `retrieval`, `speech`). |
| every other pair | 40 | |

Four consequences worth stating:

- **`hold` splits in three**, as the question of this morning proposed:
  its format modules are layer 0, RAGE's model work joins the engines,
  the custody verbs are layer 3. rage.md §4 already says of RAGE's parts
  that each "moves in when its code is next changed"; this gives the same
  rule to the format.
- **A whole collection is assembled above the store.** Today
  `collections.py` builds the object every stage receives from the Codex,
  the held file, the plugin and the recipe, and 91 modules import it,
  storage ones included. The store takes a root and a name; only the
  engines and what is above them need the plugin.
- **The 168 flat modules are not moved.** A module's layer is its row in
  a table (the appendix), and a new module without a row fails the check.
  Moving files gives a check nothing more to verify and breaks every open
  branch of the other sessions. A file moves when it is being split
  anyway.
- **Layers do not order what is inside one.** The engines are 236
  modules, and 75 of them still form a loop when every upward import is
  gone. An order among the four engines is a later refinement and is not
  proposed here.

## 5. Eight things that get one place

Each of these is a fact or a rule that several modules hold a copy of
today. For each: the one place, and the test that finds what was left
out. The test matters more than the place, because it is what stops the
next copy.

### 5.1 A collection's files

- **Today.** 07 §7.8 lists what is under `collections/<name>/` and the
  roots it may link to. The code has no such list: paths are joined by
  hand in 89 modules, and forget, rename, refit, re-create, carry and
  the shelf mover each know their own subset.
- **One place.** A table in the store, one row per thing: its path;
  whether it follows the collection's name, its id or its space; whether
  it travels; whether it can be made again; and what each whole-collection
  verb does with it (keep, move, set aside, re-key, delete).
- **The test.** A fixture collection is taken through the whole pipeline
  and its folder walked: a file no row claims fails. So does a verb that
  leaves a file its row says it moves.
- *Amended 2026-12-18 (stage 2).* Not one fixture: EVERY test that leaves
  a collection's folder behind has it walked, which is every state the
  suite reaches. And the verbs' column is not in the table yet: it is
  written when a verb reads it (stage 4), because a column nothing reads
  is one more list that drifts. See "Stage 2" below.

### 5.2 Changing what a collection is

- **Today.** Refit has the fullest version: it sets the old copy aside,
  re-targets the collections that refer to it, decides each attestation's
  fate, re-keys the quarantine, journals and resumes. Re-create's swap,
  rename, a sister's and a step-sister's creation and the pinned run each
  have part of it, two of them in `louise.py`. A step-sister had no
  replacement step at all, and #254 was finished by hand on the node.
- **One place.** One step in `hold`: plan, refusals, locks, snapshot or
  set-aside, rewrite by the table of §5.1, re-key what refers to it,
  checks, release; one journal. Each verb hands it a plan.
- **The test.** Every kind of plan runs on the same fixture against the
  same post-conditions: every check passes, nothing names the old id, no
  file is unclaimed.

### 5.3 Comparing two Codexes

- **Today.** Nine functions in six modules, each listing the fields it
  thinks matter. #253 was an input of the cut that the derive did not
  carry: the archive credits a layer rule reads.
- **One place.** One function beside the Codex, returning the differing
  fields per named aspect: records, cut, space, engine, travel, credits,
  description. A caller asks for an aspect. *Amended 2026-12-18 (stage
  2): EIGHT aspects. `lineage` is the eighth — what the collection comes
  from and refers to (22 fields: `continues`, `derived_from`, `step_of`,
  `annotates`, `replaces` and the like), which fits none of the seven.*
- **The test.** Every field of the Codex belongs to exactly one aspect. A
  field added without one fails.

### 5.4 Loading a collection

- **Today.** `louise_root()` is read in 53 modules, and the loader reads
  the Codex from it whatever root it was given, so a tool pointed at a
  copy would read the node's own Codex.
- **One place.** The loader takes the root. The surfaces and the
  daemon's entry read the environment and pass it down.
- **The test.** The number of modules below the node layer that read the
  ambient root may only go down. *Counted 2026-12-18 (stage 2): 52
  modules call it (the 53rd, `config`, defines it), 43 of them below the
  node layer.*

### 5.5 What a collection's card says

- **Today.** The document stages have had one definition since
  2026-11-07 (`status.py`, held by `tests/test_one_status.py`), made
  after the card, `node show` and `/api/status` gave three answers to one
  question. The rest of a card is still assembled by the page itself
  (`collection_card._collection_shelf`, 379 lines with its own SQL, and
  `collection_card._genesis_state`): the fetch, the archive, the queue, the pictures
  and descriptions. Nothing but the HTTP app imports that module, so no
  command prints that part from the same code.
- **One place.** The same move, finished: one function returns the whole
  card — the stages, each count with the time it was true, what is
  missing and what would supply it. The command prints it, the API
  returns it, the page renders it (07 §7.5 rule 6 already says a
  published state "is what that command shows"). The rows a card has
  (texts, pictures, descriptions) come from the collection template, so
  a collection with figures shows them without a page being edited.
- **The test.** The page and the API are rendered from that function's
  result and may not query.

### 5.6 A stage, and the rules it runs under

- **Today.** A third of the record is here (§2). scheduling.md §1 is a
  table of thirteen runners, what each owns and what it must never do.
  In the code the runners are 246 functions and 36 thread starts in
  `worker.py`, and each rule is tested where an incident happened.
- **One place.** That table as data: each stage, maintainer and pass
  declares its selection (bounded, from a cursor), its unit and where it
  stops (07 §7.7), what counts as progress, what it takes (the card,
  cores, the budget, a writer), its bound on waiting, its memory cap,
  what re-arms it and what it says when idle. The tests read the table
  first. The loop reads it later, if ever: nothing in `worker.py` moves
  for the tests.
- **The test.** One test per rule, run over every row. A deferral (an
  unreachable endpoint, a locked manifest, a pool that did not answer)
  writes no error on a document. A stop is honoured within its bound. A
  pass that did nothing does not report work. No wait is without a
  timeout. A pass uses the cores the profile allows. A row added without
  its declarations fails.

### 5.7 SQL on the manifest

- **Today.** 60 modules read `documents`. The rule that a selection is
  plan-checked and timed against a real manifest is applied query by
  query, by whoever remembers.
- **One place.** Named queries in the store: every selection and every
  count over the manifest is a function there, plan-checked and timed in
  one test.
- **The test.** The number of modules outside the store that name
  `documents` in SQL may only go down.

### 5.8 The doors that carry a rule

- **Today.** The largest cause in the second group (17 incidents): a
  rule on one path while a sibling path reached the same thing without
  it. Four paths deleted vectors and left the document marked embedded.
  Three switches that say "no downloads" each missed the fetch in flight.
  A plain chat called the model server directly, past the keeper. The
  pull answer served a never-shared collection by its id.
- **One place.** A thing with a rule is reached through one function, in
  the lowest layer that can hold the rule: deleting a document's vectors
  (the mark and the rows change together), starting or continuing a
  fetch (the node's mode), calling a model server (the keeper and the
  gate), serving bytes to a peer (the share rule), reading a deposit (the
  viewing rule).
- **The test.** The kind the tree already has for Lance, the embedding
  client, the cache directory and the licence gate: the thing is called
  by one module alone, and the test names it.

## 6. How it is enforced

Words did not hold these boundaries, so each rule gets a check that
fails a build.

- **The layers.** Every module has a layer; an import to a higher layer
  fails unless it is on a named list. The list starts as today's 186 and
  only shrinks: an entry whose import is gone must be removed.
- **The counts that only go down.** The ambient root (53 modules), paths
  joined by hand (258 places), modules reading `documents` (60), and the
  lines of `louise.py` that are not a command function (3,906).
- **The doors of §5.8**: each is called by one module alone.
- **The completeness tests of §5.1 to §5.3 and the rule tests of §5.6**,
  which are ordinary pytest.

For the layers there is a standard tool, and CLAUDE.md says to use it:
**import-linter** (2.18, its `layers` contract for §4 and its `forbidden`
contract for §5.8, over the `grimp` import graph). Tried on `app/` today
with the draft table: it reads imports inside functions, reports each
with its line, and runs in under a second. It found the same 186 upward
imports as our own walk, and one that walk had left out. Its
`unmatched_ignore_imports_alerting` setting is exactly the list that only
shrinks. It would be a development dependency, in the test environment
only, never in the app's image.

The alternative is about a hundred lines of AST walking in the style of
`tests/test_invariant_5_bandwidth.py`: no dependency, one more thing of
ours to maintain. A new dependency needs the operator's yes (§9).

## 7. How to get there

In order of incidents reached per unit of risk. Every stage is a set of
small branches, each with its tests, each reviewed and deployed by
München as usual.

| Stage | What | Touches the node? |
|---|---|---|
| 0 | The rule and its check. 07 §7.4 gains the layer table (an amendment, named), the stale statements of §3 are corrected, the layers check lands with today's list. | No. Documents and tests only. |
| 1 | The rule tests of §5.6, over a table of today's stages and passes. No code moves. | No. A test that fails on today's code names a defect, fixed before the next step. |
| 2 | The three small places: the Codex comparison (§5.3), the files table and its test, not yet read by the verbs (§5.1), the loader's root (§5.4). | No behaviour changes. The files test is expected to find omissions. |
| 3 | The remaining doors of §5.8, one at a time: vectors deleted in one place, a fetch stopped in one place, a model server called from one place. | Yes, small: each replaces several call sites by one. |
| 4 | The one change step (§5.2), then the verbs onto it one at a time: rename, a step-sister's replacement, re-create's swap, refit's modes. | Yes. These verbs can damage a collection: each move gets a dry run on the node and a ZFS snapshot first, as #253 had. |
| 5 | The surfaces made thin: `louise.py`'s helpers into their `hold` modules (`_sister_new` first), the whole card from one function (§5.5), the pages rendering it. | The pages change source, not content. |
| 6 | The loop reading the stage table, and the named queries (§5.7). | Yes, and it is what runs when: scheduling.md first, its checklist, numbers in every commit. Started only on a measured need. *(2026-12-19: what is built is 6a, 6b and 6c below — the runners' exclusions, the queries' table and cost test, the modules in their packages and the worker in its parts. The loop does not read the table: no need is measured, and none can be before January. Stage 6c, 5.)* |

## 8. What this does not do

- It changes no byte of 09, no wire message, no schema and no command.
- It does not rewrite: every step wraps what exists and moves a call
  site when that code is next touched.
- It does nothing for 41 % of the record. A measurement run on a busy
  node, a library whose behaviour was assumed and a test that could not
  fail are matters of method; measuring.md and the gate hold them, and
  this note adds nothing there.
- It does not by itself make the node survive an OOM kill or a card out
  of memory. Its contribution is §5.6: a memory cap, a wait bound and a
  re-arm declared per stage and tested, instead of remembered.
- It does not make `worker.py` small. Only stage 6 does.

## 9. The choice

How much of this layout to adopt now.

| | Choice | Pros | Cons |
|---|---|---|---|
| A | Nothing: today's state | No work, no risk. | Every boundary and most runtime rules stay words. The causes of §2's first two groups keep arriving. |
| B | Stages 0 and 1: the checks, no code moved | Two or three branches, nothing deployed. No new upward import from that day; the runtime rules a table can test are tested over every stage; every later move has a number. | Fixes nothing that exists, except what the new tests find. The 186 shrink only as code is touched. |
| C | Stages 0 to 5 | Covers the second group of §2 whole (48 incidents by cause) and the 34 of the first group that a table of stages can test. Each step is small and wraps what exists. | By estimate, twelve to fifteen branches over several weeks. Stage 4 is in the verbs that can damage a collection, so other work waits for its dry runs. Costs that grow with the corpus (21) are left to stage 6. |
| D | All seven stages, and the flat modules moved into packages | Adds the named queries, so every selection is plan-checked and timed in one place; the tree reads like the documents; `worker.py` shrinks. | The largest and the riskiest: it changes what runs when, which was reworked six times in one day, and the moves break every open branch. |

And inside B, C or D, the tool for the layers and the doors:

| | Choice | Pros | Cons |
|---|---|---|---|
| 1 | import-linter, in the test environment only | The standard tool; nothing of ours to maintain; a line number in every report. | One more development dependency. |
| 2 | Our own AST test | No dependency; the style of the architecture tests already there. | A wheel reinvented, about a hundred lines to keep. |

**Recommended: C, with import-linter.** If the operator says nothing,
nothing is written beyond this note, and branches are reviewed against
the documents as they stand.

This replaces the hold-layer question of the same day: the three kinds
of code it found in `hold` are layers 0, 2 and 3 of §4.

## 10. The decision, and where the work stands

**The operator, 2026-12-18: "D plus import-linter, but not on the live
node, I need it untouched until January".** All seven stages, the flat
modules moved into packages, import-linter as the tool.

**How "not on the live node" is kept.** München deploys `main`. Every
commit of this work is on ONE branch, `layout`, which is not merged to
`main` and not deployed before January — its tests and documents
included, so that nothing about the node changes, not even what a session
working on `main` is held to. `main` is merged INTO `layout` as it moves.
The cost of that reading: until January the check binds nobody on `main`,
so a session may add an upward import or a module with no row there, and
each merge of `main` into `layout` has to give it a row or a debt entry.
The landing itself is planned with München (dry runs on the node for the
verbs of stage 4, a ZFS snapshot first, the order of the merges).

**The order inside the branch.** Checks and new modules that wrap what
exists first; the large mechanical moves (helpers out of `louise.py`,
the flat modules into packages, `worker.py`'s stages) last and by
re-runnable script, just before the landing, because every one of them
conflicts with whatever `main` changed meanwhile. *Since stage 5
(2026-12-19)* a move no longer has to wait for that: the script exists,
and so does the merge of `main` across a move (below, stage 5, 1).

### Stage 0 — done on `layout`

- `app/layout.toml`, the table: 521 modules, each with one row, reviewed
  row by row against its docstring and its importers.
- `tools/layout.py` writes import-linter's contracts from it and runs
  them (`python -m tools.layout`, 0.7 s); `tests/test_layout.py` fails a
  build on a module with no row, an upward import, an import between
  `share` and `ask`, and a debt entry that is gone. The same code is run
  over a small package with each fault put in, so the check is known to
  fail.
- 07 §7.4 states the layers; the test reads the document against the
  table. `import-linter==2.18` is in requirements-dev.txt only.
- Corrected: `app/hold/__init__.py` (it named `hold.index` and
  `hold.key`, which do not exist), `app/rage/__init__.py` (five parts of
  eighteen; now all, and tested), `app/pack/__init__.py` (the retired
  commands), scheduling.md §8's two paths.

**The reviewed table against the draft of §4.** 51 rows moved. Under it,
145 imports point upward and 15 cross between `share` and `ask` (the
draft counted 186 upward, and 13 between the two).

| Layer | Modules |
|---|---|
| 6 surfaces | 10 |
| 5 node | 13 |
| 4 share / ask | 27 / 63 |
| 3 hold | 82 |
| 2 engines | 258 |
| 1 store | 29 |
| 0 format | 39 |

| From → to | Imports |
|---|---|
| engines → hold | 52 |
| hold → share | 26 |
| store → engines | 21 |
| engines → ask | 15 |
| ask → share (sideways) | 14 |
| hold → node, hold → ask | 5, 5 |
| engines → node, engines → share | 4, 4 |
| every other pair | 14 |

What moved, by kind: the pure functions only Ask calls went from format
to `ask`; the round's own tools (`lookahead`, `sizing`, `origin_missing`)
to `node`; `licensing`, `spaces`, `validity`, `slice_scope` from store to
the engines, because each needs the plugin and the acquisition spec;
`text_index`, `shelf`, `collection_lock`, `archive` to `hold`, because
each is a state or a share between sisters; `refs`, `vega` and `pack`
are whole packages in the engines; `verify/backend_gate` is an engine,
`bundles/ledger` and `bundles/writer_lock` are store.

### Left open by stage 0

- **The deploy gate does not carry import-linter.** The gate image is
  built from requirements.txt alone, on purpose (STATUS, "Where the
  roadmap stands"), so there the import tests are SKIPPED and only the
  table's own tests run (every module has a row). At the landing the
  gate needs one more step in the test image: `python -m tools.layout`.
  It is a change to München's runbook, to be put with the landing plan.
  *(CLOSED 2026-12-19, and the line above was wrong: that command needed
  grimp too. §11, "The evening of the landing".)*
- **Four docstrings still cite architecture-v2.md for their design**
  (`bundles`, `transfer`, `verify`, `plugins/base`). The file exists and
  the sections resolve; each is re-pointed at 01–09 when its package is
  moved.
- **"The template" names two things** (collection-backend.md's and
  collection-template.md's). A vocabulary question for the operator,
  asked when stage 2 reaches the files table.
- **Loops inside a layer** (75 modules in the engines, 39 in `hold`) are
  not touched by a layers contract. An order among the engines is set
  when the flat modules move.

### Stage 1 — done on `layout`

The rule tests of §5.6 over a table of today's runners and units of work.
No code moved. Two tests failed on the code as it was, and each named a
defect: both are fixed on branches of their own from `main`, because the
node does not have to wait for January for them.

- `app/stages.toml`, the table: every thread `app/node/worker.py` starts (36
  kinds, and the main loop), what each runs, whether it lives with the
  node, a collection or one piece of work; and the six units of work of a
  collection's two threads, with the unit a stop lets each finish (07
  §7.7) and whether the no-progress watch is told of it.
- `tools/stages.py` reads app/ with `ast` (nothing is imported): where a
  thread, a pool or a child is started (180 places in 83 modules), where a
  wait is written without a bound, how a loop learns of a stop. 3 s.
- `tests/test_stage_rules.py` (141 tests) and
  `tests/test_deferral_matrix.py` (49), one test per rule over every row.

| Rule | Over | Found |
|---|---|---|
| A deferral writes no error on a document | 17 kinds of deferral × the stages that can meet each | **A defect.** A vector table without its validity columns was a deferral in the embed stream and an error written on the document in the one-document path (`WORKER_EMBED_PRODUCERS=0`). The rule was in two places. Branch `deferral-one-rule`. |
| A stage that makes no progress is said | the six units | **A defect.** `stage_progress` was told of rdf and fts only. The embed stream, where the node as configured embeds every document, was noted by nobody: wikidata stood 3.4 h on 2026-12-08, read off the card. Branch `embed-stream-noted`. Three bounded passes (a bundle import, an archive pass, a reader's copy of index marks) stay not noted: a count that only goes down. |
| A runner with no row, a row with no runner | every thread of `app/node/worker.py` | scheduling.md §1 listed thirteen runners; the worker starts thirty-six kinds of thread. §1 now names each, and the test holds it to the table. |
| A stop never waits for a thread | the 97 threads of app/ | Holds: each is a daemon (two `Timer`s set it after they are made), the three processes started by hand are polled and ended at a stop. |
| A runner learns of the stop in its loop | the 29 runners that live with the node or a collection | Holds: each waits on the stop for a bounded time, or asks for it between two bounded sleeps. |
| No wait without a bound | every wait of app/ | 66 are written without one, in 60 places. 57 are not open: the future is done, the child was killed on the line above, the work is this process's own thread, the wait is the stop itself. Each is named with its kind, and four kinds are checked against the code. **9 wait for ANOTHER PROCESS with no bound** (`parallel.each_part` and `each_part_unordered`, `lance_child` twice, the part writer's answer, wikisource's count twice, two `cp`): a child the kernel kills ends the wait, a child that hangs does not. A count that only goes down. |
| The cores are counted in one place | every `os.cpu_count()` | Three places asked the host instead of `config.available_cpus()`: `figures embed`'s threads, a snapshot's figure roots, the text leg's searches at once. Changed on `layout`. |

**What stage 1 could not test, and §2's estimate corrected.** §2 said a
table of stages reaches 34 of the 75 incidents about what runs when. It
reaches 22. The other 12 are passes that ran on one core, and no static
test finds one: which functions a command can reach by name was tried (a
call graph over the 9,656 functions of app/), and 113 of the 136 commands
reach a pool that way, the ones that ran serially among them. A test that
cannot fail was not written. It stays a measurement, as CLAUDE.md says
(`docker top`). What would make it a check is the pass measuring itself —
its CPU seconds over its wall seconds against the cores it may use, said
after five minutes, as `stage_progress` says a stall: new behaviour, not
built, for the operator to want or not.

**The nine open waits are not called defects here.** No fixed time is
right for a copy of a terabyte or an index build of an hour, and none of
the nine has hung in the record. The bound they want is on progress. In
the worker `pool_progress` already says a part in flight after a minute;
an operator's pass has nothing that does.

### Stage 2 — done on `layout`

The three small places. No behaviour changes on `layout`. The tests found
four defects in the code as it is on `main`; each is fixed on a branch of
its own from `main`.

**1. Comparing two Codexes (§5.3).** `app/hold/aspects.py`, in the format
layer beside the Codex: its 129 fields, each under exactly one of eight
aspects (engine 31, lineage 22, travel 21, records 20, space 14,
description 11, credits 6, cut 4), and `differing(a, b)`, which returns
the fields that differ by aspect. One reading across aspects is stated:
the cut reads the credits through a layer's rule (#253).

- *How it was checked.* A Codex with every field set, and every field
  moved in turn: `space_id` moves for exactly the fields of the space, the
  cut and the cleaning, `collection_id` for everything but the
  description. Then each of the nine existing comparisons was asked the
  same 129 questions, and what it hears written down as a table
  (`tests/hold/test_aspects.py`, `HEARS`).
- *The nine comparisons are held, not rewritten.* Each is a rule with its
  own words, in messages and in tests, and one of them compares a derived
  form of the Codex, not its fields. They stay; the test fails when one
  stops hearing a field its row says it hears, and a function of two
  Codexes that is in no row fails too (37 exist). The identity-change step
  of stage 4 asks `aspects.differing` directly.
- *Found:* **two defects**, branch `carry-figures-side`. A carry by hand
  admitted a figures side changed or removed and moved the vector table
  with its figures in it: the space comparison hears 11 of the space's
  fields, and the two that say how figures are embedded are not among
  them. And a sister that takes her space from another collection copied
  the calibration member of the first source with the same TEXT
  reference, which need not hold the figure vectors her Codex pins.
  München read the node's 21 collections: three embed figures, all three
  hold their reference, nothing to repair.

**2. A collection's files (§5.1).** `app/collection_files.toml`, in the
store: 85 rows, one per file or folder a collection's own folder may hold
— its path, what it is, the module that owns it, its kind (the copy, the
origin, this peer's state, the vectors, derived, a verb's marker, a lock,
a log, set aside), whether it states the collection's id or its space's,
and where a document names it. 07 §7.8's tree names eleven of them.

Three nets hold it, because each misses what another catches:

| Net | Sees | Found |
|---|---|---|
| Every test's collection folders are walked at the test's end (`tests/conftest.py`): a path no row claims, or a file holding the collection's id or its space's in a row that does not say so, fails the test | what the code writes when it runs: 10,319 collection folders left by two runs of the suite, walked in 3.5 s | the rows themselves, 74 beyond the eleven of 07 §7.8's tree; four rows whose file holds an id that a reading of the code had not seen (`ack.json`, the calibration member's signature, the RAGE settings, the seals) |
| Every name app/ joins to a `state` or a `shard` folder is a row (`tests/test_collection_files.py`) | what the code names, run in a test or not | four more that no test leaves behind: an annotations build area, the plates of unpublished records, a freeze's delta buckets, the claim index beside the SHARD |
| The lists two verbs already keep, the pinned run's and the refit's, are held to the table | what somebody once read from the code | **a defect**: the pinned run's inventory says `state/ack.json` names no id. It does, so `dev pin-run` refused every collection acknowledged by its own record. Branch `pin-run-ack-kept` |

- *Not done, and why.* The table says what each thing IS. What each verb
  DOES with it (keep, move, set aside, re-key, delete) is not a column
  yet: nothing would read it, and the verbs' own lists stay where they are
  until stage 4 puts them onto this one, one verb at a time.
- *The node's own state folder has the same gap.* 07 §7.8 names two files
  in `<LOUISE_ROOT>/state/`. The code names nineteen
  (`THE_NODE_S_OWN` in the test). Outside this table, which is of a
  collection's folder; a row for each when a verb needs one.
- *Paths joined by hand: a count that only goes down (§6).* New code
  names a file with `collection_files.at(folder, "state/x.json")`, which
  refuses a path that has no row. The joins written before it are 311
  places in 88 modules (§3 said 258 in 89, by a looser count of
  literals); the test holds the two numbers and asks for them to be
  lowered when they fall.
- *For the landing.* `python -m app.collection_files <folder> …` is the
  same walk, read-only: run over the node's collections before anything
  else lands, it names what the node holds that no test ever made.

**3. The loader takes the root (§5.4).** `collections._load_one` takes the
`<LOUISE_ROOT>` it loads at; without one it reads the environment as
before, so nothing changes for a caller. Loaded at a copy of the node, a
collection is the copy's Codex with every path under the copy
(`tests/test_loader_root.py`). The 43 modules below the node layer that
still call `louise_root()` are listed by layer; none joins them, and one
that stops is struck off.

- *Not done.* `load_all` and what it calls (the lock, the one acquirer of
  a folder, the vectors' place) still read the environment: giving them a
  root is 43 modules of change, which is stage 5's (the surfaces pass it
  down), not a small place.

**What the whole suite said, and what that says about the gate.** The
suite, serial, on the stage 0 tree: 16,248 passed, 69 skipped, **4
failed, all four on `main` itself** since the sharing changes of
2026-12-17 (two defects of the code, two tests left stating the rule of
the day before). Branch `suite-green-1217`. München's deploy gate runs
the tests chosen for each change (the operator's rule of 2026-12-01), so
nothing ran these four. That is the gate working as decided; the cost is
that a rule test in a file nobody listed can stay red on `main`.

The suite again, on the stage 2 tree with the walk on: first 16,482
passed, 69 skipped, 7 failed and 33 teardowns refused by the walk (tree
0c91ddb); then, with what follows done, **16,682 passed, 69 skipped,
nothing failed and no teardown refused, in 1 h 14 min** (tree 10b8cc9,
which is stage 2 before `main` d3c2257 was merged into it). The merged
tree's own run (54075f8): **16,700 passed, 69 skipped, 1 failed, in
1 h 31 min** — `tests/test_gpu_governor.py`'s loop test, `int('')` in its
poll: the test's card is a file in tmp, the holder rewrites it
(truncate, then write) and the poll read it empty in between. A race in
the test's own reader, the same on `main`, where it is fixed on a branch
of its own (`governor-test-reads-whole`, d19cd44, taken here; that file
ten of ten, three runs). The 33 teardowns were in 13 files,
and they are of two kinds:

- *Thirty tests in eleven files write files of their own* into a
  collection's folder: a stray the verb under test must refuse
  (`state/left.txt`, `state/mystery.json`), a layout the test makes up
  (`fts/` and `lancedb/` at the folder's root). They say so now
  (`@pytest.mark.own_files(...)`), and the walk passes over what they
  name and nothing else.
- *Two left `state/manifest.sqlite-journal`* in a collection that held
  nothing. **A defect, and a second one behind it.** The node's lines
  live in `state/node.sqlite` since 2026-11-28 (operator, choice A). One
  writer was left on the FIRST collection's manifest (the pins', which
  also carries the card's and the resident set's lines) and under a
  test's root it made that manifest. Two readers were left there too: a
  question's trace, which therefore held no cold start after 11-28 (21
  on 11-27, 10 on 11-28, none on any later day: München's count of the
  trace files), and `louise node show`'s last round, which reads `[]` on
  the node. Each reader agreed with its own test, which wrote the lines
  where the reader read. Branch `models-lines-one-home`: one reader,
  `db.node_lines`. The journal has no row on purpose: on a quiet node it
  is a finding.

*What merging `main` d3c2257 brought, found by stage 1's rules and not by
the tests chosen for the merge:* the scan's new writer thread waits on two
futures with no bound (`discovery._Pipeline`). They are the batch's commit,
which the scan's own thread did itself until then, and the writer's
connection closed: named in the list of waits as work of this process's
own threads, like twenty others — not a defect, and exactly what the list
is for.

### Stage 3 — the doors (§5.8), on `layout`

**Door 1. A document's vectors are removed in one place:
`app/engines/vector_removal.py` (engines).** `remove(con, collection, uids=…,
chunk_ids=…)`.

- *What was there.* Rows were deleted from twelve places in five modules,
  and the marks that must change with them were written in five ways: the
  worker in a CASE of its own, `louise dev unindexable` unconditionally,
  share's withdraw after its delete, carry and refit before theirs and
  again after, and discovery's retraction and `hold.identity` only half
  (`embed_done`, never the version).
- *What changes with the rows* — the manifest says four things about a
  document's vectors, and the door moves all four: `embed_done`,
  `embed_version`, the rows' provenance (`chunk_verification`, which only
  carry removed), and the text hashes where every row goes
  (`chunk_hashes`, 06 §6.3).
- *The order: the mark never says more than the table holds.* Invariant
  2's "a stage marks done only after its durable commit", read for a
  removal: (1) not embedded and the provenance gone, committed; (2) the
  rows, under the vector write lock; (3) the table asked what is left —
  version 0 where nothing is, and `embed_done = 0` written again, which is
  what makes step 1 safe beside a running worker (a document it embedded
  between 1 and 2 lost those rows in 2). Each step is repeatable; a
  caller stopped anywhere calls again. Called with a write transaction
  open it refuses and touches nothing.
- *Through it now:* the not-indexable withdraw and its four callers (the
  worker, `dev unindexable`, discovery's retraction, `hold.identity`),
  share's withdraw of a faulty bundle, the erasure of a deposit. The worker's and the command's own copies of the marks are
  gone.
- *The test* (`tests/test_vector_removal.py`, 14): the order seen from a
  second connection while the delete runs, a delete that fails, a worker
  that embeds in between, a document whose rows span two windows; and who
  may delete — every call of a method named `delete` in `app/` that is
  not a web route (12, in `embeddings` and four named modules), and every
  call of `embeddings`' three deleters from outside it (11 in six
  modules: the door, two REPLACE sites, the deleter share hands the door,
  and the debt).
- *The debt, named and only going down:* `hold/carry.py` (five calls and
  two filters of its own: reconcile, recut, drop-producer, drop-rows,
  `vectors check --drop`) and `hold/refit.py` (one). Both already write
  the three steps in this order; carry's first step also clears a declined
  document's mark, which the door keeps. They move in stage 4, with the
  verbs.
- *Not a removal, and not through it:* a writer's delete-then-insert of
  rows it is about to write (invariant 2); the store removed whole
  (`forget --kinds vectors`, one function already); the queues of work.
- *Found on `main` by building it, fixed there on a branch of its own*
  (`withdraw-leaves-nothing`): a retired document kept the version of
  rows it no longer held, and read as holding an older version's vectors
  when its origin listed it again; an archive or a bundle stayed credited
  with vectors that were gone. `layout` holds the door; `main` gets the
  same result written into the three paths.

**Door 2. Which switch holds which fetch is one table:
`app/fetch_switches.toml`, read by `app/store/fetch_switches.py` (store).**

- *What was there.* Six things say "not now" to a download — the process
  stopping, the collection's pause, its retirement, the node's mode, its
  freeze, `acquire_enabled = false` — and eight things on the node
  download: the corpus fetch, the archive pass, the intake from peers, the
  update by cadence, a question's history fetch, a deposit's sources (a
  refresh, a first fetch) and a certified collection's anchor. Each of the
  eight read the six in its own place: whether the mode fetches was asked
  in six places, and three stops were put together by hand in the
  worker. The same omission was made once per fetcher — a switch read
  where a fetch STARTS and not while it RUNS (seed-only's ten hours,
  09-13; the freeze and "do not fetch", 11-26; the update, the intake and
  the sources, 12-18), or not read at all.
- *The table.* Every fetcher answers for every switch twice, BEFORE it
  starts and IN FLIGHT: 8 × 6 × 2 cells, less the two switches that only
  end what runs (the stop, the retirement) before a start — 80 cells, each
  stated exactly once: 58 heeded, 1 `through`, 9 `not`, 8 `reading`, 4
  `open`. A cell is HEEDED (read through the door, or by the
  function's own reader, whose spelling the row names) or not, with the
  kind of reason as its first word: `through` another switch of the row,
  `not` (a document or a measured fact says why), `reading`
  (architecture's reading of a rule nobody wrote), `open` (nobody decided).
- *The door.* `held(fetcher, name)` names the first thrown switch of the
  fetcher's row, from one reading of the node's store per beat; switches
  that cannot be read are never a yes. The worker's stop is composed from
  the row in one function (`_fetch_stop`), in the row's order — the first
  event set is the one named afterwards, and a pause stands before the
  retirement it causes. Two switches are marked `leaves`: a unit that
  BEGINS something for a collection (applying a withdrawal, registering
  what landed) asks those two apart, so a frozen collection still applies
  its producers' withdrawals and one being paused or forgotten begins
  nothing.
- *Through it now:* the corpus fetch, the archive pass, the intake and a
  question's history fetch take their stop from their row; the intake's
  beat, the history server and a deposit's sources ask `held`; whether the
  mode fetches is asked in one place (one other reader is left, the
  settle, which asks what the MODE runs and not the node). The update by
  cadence and the anchor keep their own readers, named cell by cell.
- *The test* (`tests/test_fetch_switches.py`, 170): every cell
  answered once and none for a switch that does not exist; a heeded cell
  read where its row says — the function asks with the fetcher's name, or
  holds the spelling the row gives; the door against a real store, per
  fetcher, phase and switch; no stop on a switch's event built outside
  `_fetch_stop`; the mode's reader; and the cells nobody decided, pinned
  by name, which only go down.
- *What is not decided, counted:* 4 `open` — may a reader's question
  fetch a past version into a FROZEN collection, or from an origin the
  file turned OFF, before it starts and while it runs (`ask/history.serve`
  reads neither; asked of the operator). 8 `reading`, the operator's to
  overrule: a deposit's source never fetched is fetched once under a
  freeze (the `source add` a person typed); the anchor is fetched under a
  freeze (the certifier's word on the key, like a withdrawal), and its one
  bounded fetch is not interrupted.
- *Not in the table, each with a door of its own:* the licence
  acknowledgement, the free-space floor, the cutoff hold, the bandwidth
  budget. And a command a person types, which a freeze does not stop.
- *Found on `main` by building it, fixed there on branches of their own.*
  Filling the cells meant measuring the ones nobody could answer.
  `fetchers-heed-switches`: the intake from peers and a deposit's sources
  went on under a pause or a freeze thrown while they ran. Then
  `fetchers-heed-retirement`: a deposit collection forgotten at the first
  source of a tick had its other due sources downloaded and refused at the
  write (three pages fetched, two refused); a question's history fetch
  landed its versions in a collection forgotten meanwhile and made its
  folder again. Its fix is the second half of this door: what is at work
  for a collection registers BEFORE it asks its stop, and the retirement
  sets the stop and then waits for what is registered
  (`app/store/at_work.py`, Go's `sync.WaitGroup` keyed by collection). Both
  wait for the operator's word; `layout` holds them with the door.

**Door 3. Who calls a model server, and which rules its call keeps, is
one table: `app/model_calls.toml`.**

- *What was there.* Six rules stand between Louise and a model server,
  each written after an incident and each one function already: the pooled
  client, the server's gate (or the node's claim), the request's level,
  the warm before the request, room made where the card refused, the real
  use counted. Fourteen kinds of request are sent from ten modules, and
  each caller put the six together by hand. The omissions came one caller
  at a time: the reranker's tokenizer called before its warm (10-27), the
  describer loaded with no room made (11-30), its use never counted
  (12-15), a plain chat past all of them (12-05).
- *The table.* A request that is the node's work answers for every rule:
  14 rows × 6 = 84 cells — 60 kept (each where its row says, in the
  spelling it gives), 8 `not`, 5 `reading`, 11 `open`. The
  node's own requests to a model (a warm, a ping: 7 functions) count no
  use. The runner's and the wrapper's management API (37 functions) is
  listed, so that every call is somebody's.
- *The net.* Every function of `app/` that names an HTTP client, in a
  module the bandwidth invariant exempts as a model-server caller — 64 in
  29 modules, found by that invariant's own detector — belongs to exactly
  one row. A new call fails the test until someone has answered the six
  rules for it. This is what "a model server called from one place" is
  here: not one `send()`, which would be a rewrite of the node's hottest
  paths for fourteen protocols and three kinds of refusal, but one place
  where each call answers.
- *The one rule the client keeps itself: the level.* 09 §9.12 says every
  request to a model endpoint carries `Louise-Level`; seven kinds sent
  none (the describer, the five of the voice path, the reranker's
  tokenizer). The pooled client now puts on its caller's level where the
  caller named none (`httpc._level`, httpx's own `event_hooks`), read at
  the send in the caller's thread. Advisory, as the spec says: no answer
  depends on it. The same hook is the standard alternative for `pool` and
  `use`, written down in the table's head with what it would take.
- *The test* (`tests/test_model_calls.py`, 165): the net; every
  cell answered once; a kept rule found where its row says; a pooled row
  sent by no client of its own; the node's own requests counting no use;
  the level put on and a caller's own level left alone; and the undecided
  cells pinned by name, which only go down.
- *What is not decided, counted.* 11 `open`:
  - **the voice path** (8 cells): a sentence spoken, a clip's voice
    activity, its transcription, the speaker's vector and a voice drawn
    are sent with a bound that holds the model's load ("on a model that
    may have to load first", five times), where the operator's rule is
    "timeouts shall not include cold start" and a cold model is loaded
    by the request itself with no room made — the keeper preloads them
    and a reading pins them, which is why it is rare. A clip's voice
    activity and its transcription make no room when the card refuses
    them, where a sentence spoken does. A voice drawn is counted as
    nobody's use;
  - **the chat's client** (2): built for each answer. 35 ms measured off
    the node; once an answer, which `httpc` calls the right use, but also
    on a question's short calls. Not moved here: 56 test stand-ins of
    `httpx.Client` would move with it;
  - **the translator's tokenizer** (1): its probe may be the request that
    loads the model.
- *Found on `main` by building it, fixed there on branches of their own.*
  `translate-pooled-client`: every request of the translator, each
  segment of a question's translation on its thread, built a whole HTTP
  client and threw it away — the cost the pooled client was written
  against in September, which the translator never moved onto (measured
  off the node, the model's time modelled, `tools/measure/
  client_per_request.py`: a client alone 35 ms; 40 segments on 7 threads
  at 400 ms an answer 3,571 ms against 2,431 ms; on the node, owed).
  `reading-use-counted`: a reading model's answer was the model's use to
  nobody, and the node has one configured for Latin and Greek. Both are
  on `main` since (b90a8bb, 96661a0); `layout` holds them with the door,
  which is why the table has 11 open cells and not 12.

**Door 4. What this peer gives another, and what each way asks first, is
one table: `app/peer_gives.toml`.**

- *What was there.* "Does this peer give the collection?" is one
  resolution already, `seeder.refusal` (the file's share, the space's
  precision, the Codex's privacy, the copy's use, the terms acknowledged
  here), written 2026-12-11 as "THE resolution". A collection leaves the
  node in twelve ways — named in the digest, said in an event, seeded,
  announced through the DHT, answered in a pull, read from the web's
  `/.well-known/` — and each asked its own
  part of it. The omissions came one way at a time: 12-06 (a pull served
  any held collection), 12-11 (a part patch; the digest), 12-17 (the
  corpus torrent).
- *The table.* A way this peer's collection reaches another answers five
  rules — `gives`, the member's narrowing, the freeze, the node's mode,
  the UP budget: 10 rows × 5 = 50 cells — 23 kept, 9 `not`, 8 `reading`,
  10 `open`. What is relayed or taken in (3 rows) is listed, so that every
  send and every answer is somebody's.
- *The net.* Every function of `app/` that makes a digest, an event or a
  pull, announces or puts through the DHT, adds a torrent to the session,
  sends to a neighbour, answers a route of the peer API or serves a
  `/.well-known/` document — 20, found by their own calls — belongs to
  exactly one row. (The certifier's anchor and pointer, 09 §9.11, are the
  web's routes and a peer's reading: the walk missed them until door 5
  listed every route.)
- *Not one function.* A signed digest, two kinds of event, libtorrent's
  session and its DHT, four HTTP answers: they share the question and
  nothing else. The door is the question's one answer, asked at each; the
  parts of it (`wants_serving`, `precision.shares`) are asked apart in six
  places, pinned by name, a list that only goes down. The standard
  alternative (a policy decision point: XACML, Open Policy Agent) is
  written in the table's head with when it would pay.
- *The test* (`tests/test_peer_gives.py`, 88): the net; the cells; a way
  that asks whether this peer gives asks the one resolution; and THE WAYS
  AGREE — for a collection shared, not shared, with its terms not
  acknowledged, with its copy not in use, the digest names it, the seeder
  publishes it, the DHT announces it and a pull answers it together or
  not at all.
- *What is not decided, counted.* 10 `open`:
  - **the certifier's pointer over HTTPS** (2 cells): 09 §9.11 publishes
    it "twice with the same bytes"; the DHT's put asks `seeder.refusal`
    and stops for a collection with `share = false`, and the web's route
    answers for any certified collection held, in any mode — while
    docs/notes/collection-hide.md §4 says "to keep it from peers, untick
    share". The anchor, beside it, keeps listing the collection's id (a
    `reading`: what a certifier certified is said, as an attestation is);
  - **a node whose mode does not seed** (4 cells): paused, it still sends
    its digest naming the members its seeder stopped serving, still states
    the benchmark that ranks it for parts, and still answers pulls, a part
    patch included. 04 §4.5 calls serving the share AND a mode that seeds;
  - **a bundle's event** (2): `serving` is resolved twice, by the worker
    and by the command, and neither is the resolution (the command reads
    the file's `share` itself and not the precision of 12-06); a `share
    --kinds` without vectors is not asked;
  - **the benchmark** (1): `leads` asks the share and the embed mode, not
    the copy's use;
  - **a frozen copy's patch** (1): not measured.
  And one thing outside the table: a fetch gives pieces back to its swarm
  while it runs, whatever the collection's `share`.
- *Found on `main` by building it, fixed there on branches of their own.*
  `pull-answers-ask-the-share`: a neighbour that named a collection's id
  was given its Codex, its snapshot and its attestations where the file
  says `share = false` and where the terms were never acknowledged — on
  the node, 13 collections of 14. `seeder-announce-asks-the-share`: a
  collection shared in its file with its terms not acknowledged had its
  torrents hashed and its key announced through the DHT. Both are on
  `main` since (450fbaf, 0a6f030); `layout` holds them with the door, and
  the agreement test stands on them.

**Door 5. What a reader is given of a collection, and what each way asks
first, is one table: `app/reader_gives.toml`.**

- *What was there.* "May this reader be given this collection?" is five
  questions, four of them one function each: is it **hidden** from them
  (`collections.hidden_from`, 07 §7.8), is it a deposit — **private**
  (`collections.is_private`, 02 §2.9), are its **terms** acknowledged
  (`licensing.state_for`, invariant 9), is the copy in use — **tested**
  (`query_service.withheld_reason`, invariant 1 and 03 §3.6), is it
  **red** (04 §4.4, 05 §5.3; no function). A reader reaches a collection
  over HTTP in eighteen ways, through six resolvers with five subsets of
  the five (`resolve_collections`; `load_public` with `_refuse_withheld`;
  `resolve_seen` with `state_on_disk`; the stores' `_store`; LocalAGI's;
  the claims' `_held` and `_withheld`). The omissions came one way at a
  time: 09-13 (the reader page and the catalogue never asked the terms),
  11-28 (the routes on disk never asked whether it was a deposit), 12-18
  (below).
- *The table.* 18 rows × 5 = 90 cells — 62 kept, 18 `not`, no `reading`,
  10 `open`. What a search already gave and is given again (a kept
  result, a PDF), the depositor's own routes, a reference source's fact
  and the routes that give nothing of a collection (8 rows) are listed,
  so that every route is somebody's.
- *The net.* Every HTTP route the web mounts — 166 in five modules, and
  the seven routers `app/surfaces/api.py` includes, pinned — is behind the admin
  gate (66), a peer's (2, door 4), or one of the 98 that belong to
  exactly one row.
- *The way there.* A cell names the function that keeps the rule, which
  is seldom the route: each row says what its routes call (`asks`,
  `each`) and the hops from there (`through`, a module's `alias`, a
  router's `gate`), each held to the code, and the holder of a kept cell
  must be one of them.
- *Not one function — yet.* The door these converge on is
  may(viewer, collection) → why not, and moving ninety-eight routes onto
  it is stage 5's (thin surfaces); this table is what that move is
  checked against. The standard alternative (a policy decision point, or
  a framework's per-object permissions) is in the table's head with when
  it would pay.
- *The test* (`tests/test_reader_gives.py`, 258): the net; the cells; the
  way there; the depositor's routes behind the deposit token or an admin;
  the red class spelled in the seven functions it is, and a deposit told
  in two; and THE ROUTES DO WHAT THE TABLE SAYS, both ways — thirteen
  ways asked over HTTP as a guest, for a collection hidden, not
  acknowledged, in quarantine: each gives it exactly where its cell is
  not kept. A cell that claims too much fails, and so does an `open` one
  somebody closed without moving it.
- *What is not decided, counted.* 10 `open`:
  - **a copy no search enters** (5 cells): in quarantine or refused at
    start, it is left out of every search and every list of what a search
    may use — and is still read at `/read`, listed by `/api/books`,
    faceted, walked, and gives its plates, to whoever has its address.
    03 §3.6 says "using it waits for the tests"; invariant 1 says "not
    served, shared or searched". Architecture's lean: refuse through
    `withheld_reason`, as the stores now do;
  - **a red collection's text** (5): the machine search, a plate, a
    store's file and a hit's picture give the origin's page in its place;
    the Ask page, `/api/search`, chat, `/read`, the catalogue, a store's
    search and LocalAGI's give the text. Nobody is exposed: no plugin
    declares the class. 04 §4.4 names PubMed as red and its plugin says
    yellow — a document and the code disagree, the operator's to settle
    before the class is used.
  And three things beside the table: `/api/stats` gives any reader the
  last fifteen questions of every reader (07 §7.4 says so, and says of
  the trace that nobody else's question is read); the routes on disk
  answer a name nothing holds with the node's own path; `hidden` has two
  spellings — `hidden_from` of a loaded collection, `closed_names_here`
  of the Codexes on disk — which the test pins and stage 5 folds.
- *Found on `main` by building it, fixed there on a branch of its own.*
  `reader-routes-ask-the-terms` (6dc0e1a): facets, the graph walk and a
  vector store asked by its id gave the fields, the edges, the records'
  ids and sizes of a collection whose terms nobody had acknowledged — the
  search, the reader page and the catalogue refused it — and a plate
  asked the terms only of a collection the loader held. One judgement on
  disk, `licensing.state_on_disk`, which is `state_for` itself. It waits
  for the operator's word; `layout` holds it with the door, and the
  behavioural test stands on it.

### Stage 4 — the one change step (§5.2), on `layout`

Begun. What is built first is the ANSWER the step reads. The step itself
(one plan, one journal) and the verbs that are not a change of id come
after it, one at a time.

**1. What a change of id does with each file, said once.**

- *What it was.* Three verbs give a held collection another id in place —
  a refit of its layers, a refit of its weights, the pinned run — and each
  kept its own list of the files that name the id and what to do with
  each (`refit.disposition` with `_set_aside_rel` and `_skipped`,
  `reweigh._own_fate`, `pin_run._known`). Each list was somebody's reading
  of the code on the day it was written.
- *The table says it.* `app/collection_files.toml` has a column,
  `id_change`, on each of the 48 rows that name the id, of 90 (five rows
  are new: files the verbs leave that no test had left behind). rewrite
  3, rekey 5, resign 1, keep 1, retire 14, refuse 2, past 13, unknown 9.
  `retire` is "true of the old id alone": set aside by a verb that keeps
  the old copy, removed by one that does not — the manner is the verb's,
  the fact is the table's. `past` is what names an id the collection HAD,
  by design: a verb's own journal, what it set aside, its predecessors.
- *One answer.* `app/hold/change.py`: `word(path)`; `left(...)`, THE
  post-condition every such verb ends on (nothing in `shard/` or `state/`
  names the old id but what names it by design); `under_way(...)`, every
  change begun and not finished, by its own journal. The refit's three
  lists went into it (what it sets aside, what it passes over, what it
  re-keys), the pinned run's pass-over rows are the table's, and all
  three verbs end on `left` and refuse on `under_way`. One upward import
  went with the refit's list (`hold.refit → share.fetch`): 144 upward.
- *The verbs are held to it, both ways* (`tests/hold/test_change.py`,
  89). For every row, what the refit and the pinned run answer is what
  the table says, or a refusal. Where a verb refuses a row the table says
  to act on, the row is pinned with its reason: one for the refit (a
  seal, which only the weights refit writes again), seven for the pinned
  run (what a published or shared collection leaves, which it refuses
  whole). A verb may refuse where the table says to act; it may not act
  otherwise.
- *What is not decided, counted.* Nine rows are `unknown`, and each verb
  refuses a collection in which one names the id: the text index and its
  note (`index/`, `state/text-index.json`), the relations parts, a
  freeze's buckets, the gate's carried statement, a step-sister's
  method, and three places bundles pass through (`state/staging/`,
  `state/bundles.moved-<time>/`, `state/bundle-export-job…/`). Named in
  the test; the list only goes down. Two rows are `refuse` by rule: a
  certifier's anchor and pointer.
- *Found on `main`, fixed there on a branch of its own*
  (`changes-under-way-refuse`, 283ce7e):
  - a refit ran over a pinned run left half done — to "done", on a
    collection whose Codex was re-pointed and whose state was not. The
    sweep skips the pin's journal by name, so nothing told it;
  - a refit, a weights refit and the pinned run ran over a rename left
    half done: its plan, `state/rename.json`, was in no verb's list;
  - the pinned run refused every collection once refit: the refit's
    journal names the id it GAVE, and the pin had no word for it.
  München read the node on 2026-12-19: no `state/rename.json` anywhere,
  one pin journal (wikidata's, done). Nothing there ever met these.
- *Found on this branch.* Since `reader-routes-ask-the-terms` was merged
  the table's own test was red — `licensing.state_on_disk`, written on
  `main` where the table is not, joined a collection's folder by hand
  twice — and no selection had run it. And the count's pattern took
  `cf.at(folder, "state/…")` itself for a join by hand. Both fixed
  (618b5ef); 310 places in 88 modules now.

**2. What a collection reads elsewhere survives every remake** (operator,
2026-12-19, relayed by München: "tell architecture to ensure that the new
design covers it").

- *What happened.* gutenberg-nemo READ gutenberg's text index
  (`state/text-index.json`, since 11-28). On 12-17 it was remade through
  `gutenberg-nemo.next` (case F: carry, swap). The carry took its own
  `index/` — a catalogue and facets, no language group — and not the
  note. The proof compared the two folders: byte for byte the same. The
  manifest travelled with 79,866 documents marked indexed. For two days
  its text leg found nothing and said nothing: `fts.existing_groups` of
  an index with no group is empty, so the leg was skipped.
- *The cause is one, and it is not the carry's.* **A mark is a claim
  about a place.** `fts_done = 1` says "in the index this collection
  reads"; `embed_done = 1` says "in its vector table". The marks travel
  in the manifest. A verb that carries the manifest without what its
  marks are about — or with a copy of the wrong folder — leaves a
  collection that reads as whole. No list of verbs closes that: the next
  verb is not on the list.
- *The rule is on the result.* `hold.change.broken(root, name)`: a link
  that leads nowhere, a text index read at a sister's that is withheld
  or gone, marks over an index holding no group (or missing one the
  marks name), marks over a vector table holding no row — by KIND, in
  words. Bounded: a listing, index seeks, a row count; one seek per
  language (`idx_documents_lang`), the documents never read one by one.
  `hold.change.held_to` is the end of a verb: what it made holds what
  its marks say, or the verb ends in words and records nothing. A verb
  answers for what it LOST, not for what it met: the kinds broken before
  its first write are asked first (`known`; the carry keeps them in its
  marker, for a run that resumes).
- *Who is held to it now.* The carry (case F, `dev carry`), a sister's
  carry after her index is placed (case J), the rename — and so the
  swap, which is one — and the forget, for whoever read something of the
  forgotten. `hold.change.pointed_from(root, name)` finds those from the
  disk, whichever file says it; the forget and the rename no longer need
  to know which. The three in-place verbs (refit, weights refit, pinned
  run) come onto it with the step.
- *The proof reads what a search reads.* `recreate.prove_copy` compared
  two folders. Where one of the two reads its groups at a sister's and
  the other does not read them there, it now compares the index AS EACH
  READS IT (`text_index.index_digest`, the sister carry's proof since
  11-28). Alone, that refuses the copy of 12-17 — and it stops refusing
  a RIGHT one: since ecbcd9c4 a successor whose identity cannot be
  matched holds a copy of the groups, which the folders' comparison
  refused ("1 files against 5"). Found by running case F end to end. On
  `main` as a branch of its own (`copy-proof-reads-the-index`, 6ee54c3).
- *"A file that says read X elsewhere", in general.* The files table has
  a column, `elsewhere`: `placed` (the collection's own data, kept at
  another path: `lance/`, `state/bundles/`) or `another` (ANOTHER
  collection's data: `state/text-index.json`, `origin/` through a
  link). Checked one way, as `names` is: the walk at the end of every
  test (`collection_files.pointing`) fails a test that leaves a link or
  a small file naming a place outside the folder in a row that does not
  say so. Every `another` row must be in the matrix of
  `tests/hold/test_reads_elsewhere.py` (20): a reader and its writer,
  made by the real share, through case F end to end, the rename, the
  forget, on both sides; an heir of an origin directory the same; and
  for each verb a stand-in that loses the thing, which must end in
  words. A new row without its tests fails.
- *The search says it too* — on `main`, a branch of its own
  (`text-leg-says-empty-index`, 958421d; München's carry fix is
  ecbcd9c4, merged here). A collection whose marks are over an index
  holding no group is said by the search (`legs_withheld`), by `hold
  collection show` and by the boot, which names the sister holding the
  same index. 1–3 ms on the node's manifests (München, read-only).
- *Not done by this.* A re-created WRITER's reader is handed the groups
  by the forget and its successor holds a copy: both whole, the share
  not formed again (the boot names the twins; `hold collection new`
  forms it for a sister only). A manifest's stored paths under another
  collection's folder (`forget.read_through`) are in SQLite, which
  `pointing` does not read.

**3. The space is an identity too** (`hold.change`: `naming`,
`space_word`, `left_space`, `whole`).

- *What it was.* A refit of the layers or of the weights gives another
  SPACE, and some files name the space and no id: a gate statement, the
  measured tolerance, the seeder's served copy of the calibration set
  (`app/hold/runs.py` states no collection). The layers refit found its
  work by sweeping for the old id, so it never met them. gutenberg, refit
  on 2026-11-27, kept its old space's statements in place — München read
  the node on 12-19: e06a27ef… against its f8e9751a…, and no other of the
  19 folders — while the dry run said "set aside". Every reader compares
  the space, so they were ignored, never wrong. The weights refit had a
  step of its own for it.
- *One sweep.* `change.naming(root, name, [ids and spaces])`: every file
  of `shard/` and `state/` read ONCE, by eight threads, for every identity
  asked. It is the weights refit's sweep, moved where every verb reads
  it; the pinned run's and the weights refit's are now its callers, each
  with its own words for a file that cannot be read. A layers refit read
  the collection three times in one thread, and would have read it once
  more per identity; it now reads it three times for both (a test counts).
  The tail kept between two pieces is the window's, not the piece's: a
  piece shorter than an identity no longer loses a match (never met at
  8 MB a piece; found by the test that reads 7 bytes at a time).
- *One word.* A row that names the id and the space answers once: a space
  is inside the Codex, so a change of space is a change of id. The two
  rows that name the space and no id say their own (`space_change`):
  `shard/calibration/` and `lance/`, both `keep` — the signed statement
  names the space it was first made for, as a carry leaves it, and the
  vector table is the space's by the manifest's pin.
- *One post-condition.* `left_space`, beside `left`; `whole` asks both in
  one read. The layers refit plans for the space in the same table as
  for the id — the dry run names each file with what is done with it — and
  ends on `whole`; a file naming only the old space that no row knows
  refuses in the plan, as one naming the old id does. The weights refit
  keeps its own step (it re-keys its bundles in place first, and sets
  aside a named member's space and the old weights too) and ends it on
  `left_space`.
- *Tests.* `tests/hold/test_change.py` (+6, 95): the column, the sweep
  (one read a file, a match across pieces, a file that cannot be read),
  the post-condition, the refit's answer for every row that names a space.
  `tests/hold/test_refit_offline.py` (+3): the dry run's line, the
  refusal, the count of reads.

**4. Found beside it, not fixed here.**

- A layers refit left this node's RAGE settings signed for the old
  space; the worker set them aside at its next start. Fixed on `main`'s
  side (`refit-settings-follow-space`, 296dbcf, waiting). On the node
  nothing is in that state (München, 2026-12-19).
- After a layers refit the gate's statements of the OLD space stayed in
  place (3, above). Fixed on `main`'s side
  (`refit-sets-old-space-aside`, ec1d3e4, waiting): the three places such
  files lie are read for the old space and what names it is set aside.
  `layout` has the table's answer in its place. gutenberg's own are
  still where they were: moving them is a write on the node, the
  operator's word.
- After a rename, and after a forget, `node.sqlite` kept
  `publish:<old name>`: a renamed collection read as never published
  (`dev pin-run` no longer refused it), a later collection of the old
  name as published. Fixed on `main`'s side
  (`publisher-record-follows-name`, d060709, waiting): the row follows
  the rename and goes with the forget.

**5. What names a collection from outside its folder, said once.**

- *What it was.* A collection is named from outside `collections/<name>/`
  by its local name, its id, its folder's path — its collection file, the
  users tab's hide lists, platform.toml's quarantine list, rows of
  `node.sqlite`, other collections reading through it. Four verbs change
  what such a thing names (a rename; a change of id in place; a
  re-creation's successor; a forget) and each kept its own list of what
  to re-point. Reading them against each other found five things a list
  forgot, each fixed on `main`'s side and merged here:
  | what | named by | which verb forgot it | fixed |
  |---|---|---|---|
  | the publisher's record | name | rename, forget | d060709 |
  | a corpus another collection reads through this folder | path | rename | 71af9b1 |
  | a fetch trial's outcome | the manifest's path | rename | 71af9b1 |
  | the users tab's hide lists | id | refit, weights refit, pinned run, re-creation | b95dedf |
  | platform.toml's quarantine list | id | pinned run | b95dedf |
  The hide lists were live on the node: three readers each hid seven ids,
  and four of the seven were collections refit since (EUR-Lex5, NeuRIS,
  Normattiva, legi_F), shown to them from the day of the refit (München's
  read-only run of `louise user hides`, 2026-12-19; 729a655 names and
  re-points them, on the operator's word).
- *The table says it.* `app/collection_refs.toml`: one row for each such
  thing (28), with how it names the collection (`by`) and ONE WORD FOR
  EACH VERB — `rename` (move, keep, refuse, expire), `id_change` (follow,
  drop, keep, past, refuse, expire), `successor` (carry, new, past,
  expire), `forget` (drop, aside, hand, keep, refuse, past, expire) — each
  with its why. A word that DOES something names the function that does
  it and the tests that fail without it; `tests/test_collection_refs.py`
  resolves every function and finds every test. 112 cells: 21 are
  `unknown`, named in the test, and only go down.
- *An upper layer's state is followed by name.* The hide lists are the
  `ask` layer's and the verbs are `hold`: merged as they were fixed on
  `main`, `hold.refit` and `hold.recreate` imported `app.users`, and the
  layout did not hold. The row names its reader, its writer and its
  path as `module:attr` (`app.users:hides_naming`, `app.users:follow`,
  `app.users:path`); `app/store/collection_refs.py` (store) resolves them, and
  the verbs call `collection_refs.naming(ids)` and `follow(ids)`. The
  syntax is Python packaging's entry points; not adopted: installed entry
  points, which need the app installed as a distribution. A registration
  at import would not do — a command that never imports `app.users` would
  follow nothing, silently. The three calls up are named in the test;
  144 upward imports, as before.
- *The net.* Every test that leaves a collection behind has what names
  it from outside looked up (tests/conftest.py): a file under the test's
  folder holding its id or called by its name, and a value of a
  node-level SQLite file naming it — a `control` key ending `:<name>` or
  holding its path, a name in a key's JSON value, its id in any table —
  must be claimed by a row (`files`, `keys`, `tables`). In its first
  selection (749 tests) it found four things no list knew: the pause's
  and the freeze's own histories, `collections/<name>.toml.before-carry`
  (a carry's copy of the file it replaced: named by no verb — four
  `unknown`), the set-aside creation run, and `node.sqlite`'s
  `attestations_published` (the pinned run refuses on it; the two refits
  do not look: `unknown`).
- *The net over the whole suite* (its collecting mode,
  `LOUISE_REFS_COLLECT`; four shards). Six more rows: the collection file
  the Library's *remove* sets aside (`<name>.toml.removed-<time>`: no
  loader reads it, and a rename or a forget of the folder it leaves does
  not look — four `unknown`); the worker's `jobs`; its telemetry by name
  (`worker_stats`); the development watchdog's checkpoint
  (`state/working-state.json`: a restore skips a name that no longer
  holds the id it held at save); what peers said (`peers.digest`,
  `events_seen`); and exports (a bundle's `header.json`). Five tests'
  own files are marked. The same run found three slips of this branch,
  fixed with it: `hold/past_ids.py` joined a collection's folder by hand
  three times (313 places; 310 again); the fetch door's test counted
  `node_state.FETCH_TRIAL_KEY` as `node_state.FETCH`; and the walks read
  a Codex through the app's reader while a test's patch of it was still
  on (one test patches it to fail).
- *The post-condition, outside too.* `change.left` asks what still names
  the old id INSIDE the folder; nothing asked it outside, so a verb that
  forgot a thing still said "done". `collection_refs.left(ids, root)`
  reads back every row that names by id and says `follow` or `drop` —
  the collection files' `codex` lines, the hide lists, the quarantine
  list, each by the reader its row names (a test holds that each such row
  has one) — and the layers refit, the weights refit and the pinned run
  end on it (`change.outside_left`): not whole, the verb stops in words
  with every step marked and its journal kept, and ends once what is
  named is mended. Two tests run a verb whose follower does nothing — the
  code as it was — and see it refused.
- *The same for a rename and a forget, by name.* `collection_refs.
  left_named(name, verb)` reads back every row whose word is `move`
  (rename) or `drop`, `aside`, `hand` (forget): a row's keys of the node's
  `control` table by one generic reader (`node_state.control_naming`:
  `publish:<name>` the key itself, `fetch_trial:*` a key holding the
  folder's path, `paused_collections` a name in the value — the same
  patterns the net reads), a file by the reader its row names. `change.
  holding` asks it for the name the verb moved the collection away from:
  a rename or a forget that leaves the publisher's record, the pause, the
  collection file or a fetch trial's outcome under the old name ends in
  words (two tests, each with the mover of d060709 doing nothing). Six
  cells act and are not read back, named in the test with why: the heir's
  origin and the sister's index (asked by `holding` through `broken`),
  the acknowledgement handed on, the folders under the shared roots, the
  caches.
- *Not said by the table yet.* Another collection's Codex naming this
  one's id (an annotations collection's target, a step-sister's mother)
  lies INSIDE that collection's folder: `change.naming` sweeps it (1,
  above). `state/woken.json`'s `sources` of an annotations collection
  names the ids of the collections it read (found on the node: an id of
  a 2026-10 source, in gutenberg-book-editions) — a row of
  `collection_files.toml` to check against a change of the SOURCE's id.

**6. The step** (`app/hold/step.py`): the frame, and the six verbs on
it.

- *What it was.* Each verb refuses, writes down what it is about to do,
  does it, and asks whether the collection is whole — in an order of its
  own. Read against each other, each order had a hole another had
  closed: three verbs refuse a change of another kind left half done and
  a rename never asked; each asks its own list at the end.
- *The frame.* A verb hands `step.run` a PLAN — the collections it starts
  and ends with, its own refusals, its journal, its acts, what each
  collection was (`Was`: the id and the space it leaves) — and `run` does
  the one order: the refusals, read only (another change left half done
  on any collection of the plan, then the verb's own); what was already
  broken (`change.known`); the journal opened; the acts, one the journal
  marks done not done again; the post-conditions of 2, 3 and 5, the same
  for every verb; the journal closed, by `run`. A post-condition that
  does not hold ends the verb in words with nothing undone and THE
  JOURNAL KEPT, so every other verb refuses and a rerun comes straight
  back to the checks. A journal keeps the verb's own format behind four
  calls (`open`, `done`, `mark`, `close`): no file of 09 changes. The
  standard is a saga (Garcia-Molina & Salem, 1987; Temporal, AWS Step
  Functions): not adopted, an engine is a service of its own and these
  verbs undo nothing.
- *Three journals, not one.* `change.under_way` read a refit's files as
  one kind, so `but="refit"` let a weights refit resume over a layers
  refit and the reverse. `refit.changes_under_way` names each: the layers
  (`refit.json`), the weights (`refit-family.json`), and the marker in a
  collection whose TARGET is being refit (`refit-target.json`), which is
  no verb's own to resume.
- *The rename on it.* It kept its plan file and its moves; three things
  change. It refuses a refit or a pinned run left half done. Its plan is
  removed by the frame AFTER the renamed collection is whole — before, it
  was removed first, and a rename that ended in words left nothing to say
  it was not finished. A rerun does not walk the manifest's paths again
  where the plan says the walk ended (44 min on wikipedia, 2026-12-16).
- *Measured on main's side* (729a655, throw-away tests; fixes on their
  own branch from main):

  | between a refit stopped half way and its rerun | what happens |
  |---|---|
  | the annotations collection is renamed | the rename runs; the rerun ends rc 2, `No such file … gb-editions/shard/codex.json`; the renamed collection is refused at every boot |
  | the annotations collection is forgotten, corpus too | the forget runs; the rerun ends rc 2 the same way and leaves a folder holding one `state/lock`; the target's journal never ends |
  | a layers refit, with a weights refit left half done | runs, rc 0, the id changes |
  | a layers refit, with its target's refit under way | runs, rc 0, the id changes |
  | a re-creation's swap, its rename cut after the folder moved | the rerun says done, rc 0: the rename's plan left, the manifest's paths and the collection file still under the interim's name |

  All five are fixed on main's side in `changes-refuse-each-other`
  (3129471, with the two refits asking the same of every annotations
  collection they re-key).
- *The forget on it*, as ONE act for now: `_forget` keeps its refusals
  and its order inside. Its question of a change left half done is
  narrower than every other verb's (`change.stranded`, the plan's
  `half_done`): a forget is the way out of a change of that collection
  alone — its own refit with nothing to re-target, its own pinned run —
  and refuses only one that names another collection or another name
  (the marker of its target's refit, its own refit re-targeting others,
  a weights refit, a rename). By kind the collection stays held, and any
  change left half done refuses.
- *The re-creation's swap on it* (`louise._recreate_swap`, which is also
  how a step-sister's `.next` replaces her): the name, the predecessor's
  collection file, the hiding — three acts; its journal is the run's own
  record of the step. Two things change. The swap found its collection
  by folder, so after a rename cut once the folder had moved it found it
  "already" under the name and renamed nothing: `rename.cut_short_from`
  reads the plan left there and the swap finishes the rename it began
  (`OWN["swap"] = "rename"`). And it ends on the outside read-back for a
  successor — the rows of `collection_refs.toml` that name by id and say
  `carry` (the collection file, the hide lists) name the predecessor's
  id no more — where a swap whose hide lists were not followed said
  done.
- *The net caught the kept plan.* A rename that ends in words now leaves
  `state/rename.json`, which names the collection file and the folders
  under the shared roots by path: its row says so (`elsewhere =
  "placed"`), found by the walk at the end of a test.

- *The three verbs that change an id in place on it.* Each keeps its
  journal's format behind the four calls: the layers refit's
  `state/refit.json` (seven acts), the weights refit's family journal
  (ten acts for each member in the family's order, then the node's
  lists), the pinned run's `state/pin-run.json` (four acts). The frame
  gives them what they did not have: the refusal over EVERY collection of
  the plan — a refit asks the annotations collections it re-targets too,
  the marker it left in each of them its own to resume — and the read
  back of what a remake is held to. The two refits rewrite an id by a
  sweep of the folder and ask whether anything still names it THERE, in
  the act that rewrites: a rerun re-does the step, where asked by the
  frame it would come back to a check with nothing left to run. They
  hand `ids` (outside the folders) and no `Was`; the pinned run, which
  has no such act, hands both. `refit.outside_whole` is gone: the frame
  asks it.
- *Main's side merged in* (3129471 into 544dcde): the refusals it wrote
  into each verb are the frame's here, and its tests pass on both
  wordings.
- *The test of §5.2* (tests/hold/test_step_verbs.py). Not one fixture:
  the verbs' preconditions exclude each other — a pinned run refuses a
  collection anything was published from, a refit asks for one with its
  snapshots, a weights refit for a family on real weight files — so each
  verb runs to its end on the fixture its own tests use. The
  post-conditions are one function, asked FROM OUTSIDE the frame, from
  what was held before and after and no verb's own list: the plan ended
  in `step.run`; no collection reads as a change under way; nothing its
  marks say is missing; after a change in place no file of ANY collection
  still held names the id or the space one of them had, but for the rows
  that keep one by design; nothing outside names a name that is gone or
  an id that changed. A verb is held to them whatever it handed the
  frame. A seventh verb put on the frame, or one that goes around it to
  `change.holding`, fails a test until it has its row.
- *Not on the frame, and why.* The carry (`hold.carry`) fills a NEW
  collection from another: a step of a creation, journalled by the run
  that makes it (`workflow.Run`). It keeps its own two calls
  (`change.known`, `change.held_to`). A sister's and a step-sister's
  CREATION likewise; a step-sister's replacement is the swap.

- *Counts.* tests/hold/test_step.py: 21 tests (the frame on a toy plan,
  the rename's and the forget's changes); tests/hold/test_step_verbs.py:
  7 (the six verbs, and that they are the six); two more for the swap in
  tests/hold/test_collection_recreate.py. The verbs' own files, 36 of
  them: 1240 passed in 281 s, before those 7. Hand joins 307 in 88
  modules (310): the rename names its plan and its manifest by the
  table. The layout holds, 144 and 15 as before.

- *What the net found over the whole suite* (2026-12-19, four shards,
  17,805 passed). Four errors at teardown, all the outside-references
  net's: the shelf's mover keeps two files by a collection's NAME
  (`state/shelf/<name>.back`, `.said`) that no row and no verb knew.
  Measured on `main`'s side: a forget left them, and a collection made
  later under the name read "coming back online" — not searched, nothing
  processed — until the mover's next beat; a rename left them under the
  old name; a forget cut once the folder went left the pause on its
  rerun. Fixed from `main` (`shelf-word-goes-with-the-name`, 62f1fba1:
  `shelf_mover.forget`, `shelf_mover.renamed`, `forget._end_by_name`),
  merged here as an act of the rename and inside the forget's, and said
  by two rows (a begun move: refuse, drop; the mover's word: move, drop),
  which the two verbs' post-condition now asks. The fourth error was a
  test's own file, marked.
- *What the post-condition found in that fix.* Its test of a forget
  after a rename cut short ended, here, in the step's words: "outside
  the collection's folder something still names what it was called".
  Read back on `main`: a forget of the OLD name of a cut rename removed
  the collection file the rename had still to move — the rename run
  again moved none, and the folder under the new name was held by
  nothing, its pause gone (measured). `main` refuses it now (d271a618,
  `rename.moved_away`); here the refusal is the frame's, for every verb:
  a name whose folder a cut rename moved away starts no plan but that
  rename's own (`step.refusal`).

**Stage 4 is whole.** What a change of id does with each file (1), what a
collection reads elsewhere (2), the space (3), what names it from outside
(5) and the one step (6). Left open, for the operator: the 9 undecided
`id_change` rows of 1, the 21 undecided cells of 5, and 4's findings.

### Stage 5 — the surfaces made thin (§5.5), on `layout`

**1. The mover, and merging `main` across a move.** §10 put the large moves
"last and by re-runnable script … because every one of them conflicts with
whatever `main` changed meanwhile". Both halves are built, so a move no
longer has to be last.

- *The mover* (`tools/layout_move.py`, rows in `tools/layout_moves.toml`):
  the roots a row names and everything of the source's top level they use
  go to the target, the imports are carried, and every use is re-pointed
  under `app`, `tests`, `tools`, `deploy` — `web.name`, `setattr(web,
  "name", …)`, `from … import name`, the dotted strings, the two spellings
  the tables give a function. It refuses a name of the row's `stay` list
  and a move that leaves a name unbound, and it is re-runnable. Python's
  `ast` and positional edits; the standard (rope's `MoveGlobal`, a LibCST
  codemod) is a development dependency, written down in the module.
- *The merge* (`tools/layout_merge.py`): the mover run on the merge base
  and on `main` in throwaway worktrees, then git's own three-way merge of
  the three moved trees. Measured on the real tree with a branch that
  edited the card where it used to be: git's plain merge conflicts in
  `app/surfaces/web.py`; the helper, 17 s, no conflict, the edit lands in the moved
  module. `--remade` re-makes a move whose row changed.
- *What it found in itself, on the second move.* A file that names a moved
  name ONLY to patch it (`monkeypatch.setattr(louise, "name", …)`) was
  passed over — six tests failed on an AttributeError; an import of the
  source that nothing uses any more stayed inside its function, where the
  layers check still counts it; and a name the source already left unbound
  (three annotations of `app/surfaces/louise.py` name `Any`, never imported:
  harmless under deferred annotations) refused the move. All three fixed,
  each with its test (`tests/test_layout_move.py`, 17; the merge's, 7).
- *What the whole suite found.* The deploy checks the tree it stages one
  `grep -q` a line, and its check of `_profile_held` still looked in
  `app/surfaces/web.py`: a deploy of the layout would have stopped at its first
  stage (`tests/test_deploy_stage1_checks.py`; the selections run until
  then did not hold that test). The mover re-points such a line now — a
  script's line that looks for a moved name in the source's FILE looks in
  the target's. And a run again counted as moved every name the target
  binds and the source does not, the card's own `card` among them, which
  the page never had: it rewrote `web.card` in the toy package of the
  mover's own tests. A run again counts what the row's roots reach in the
  target, nothing the target was given since. Two tests more (19). And
  `app/hold/held_file.py` read the node's root, as the command module it
  came from may and the hold layer may not start to (§5.4,
  `tests/test_loader_root.py`): the one function that did now asks
  `deposit.held_file`, the same rule, already written in that layer — two
  copies of it before, one now.

**2. The card, whole, from one function.**

- *The move.* `app/surfaces/web.py` → `app/node/collection_card.py` (node layer), by the
  mover: 127 names, 2,165 lines; the page 6,807 → 4,467 lines. The first
  run (126 names, 39 other files re-pointed) is the script's output on its
  parent commit, tree for tree; the 127th name (`_worker_stats`) came by
  re-making the move whole (`--remade`), not by appending to it.
- *The function.* `collection_card.card(collection)` returns the whole
  card; `cards` gives a page's, naming the ones that cannot be read;
  `annotations_card` an annotations collection's. The Library's two pages
  call them and nothing else in `app/` assembles a card.
- *The command.* `hold collection show --card` prints it under `card`
  (07 §7.3 "One card", 09 §9.3), which makes it `GET
  /api/hold/collection/show?card=true`. A COMMAND'S CARD ONLY READS: the
  page's process keeps the counts (the scan behind the request, the stored
  row, the rate samples, the best speeds); a command that did the same
  would write a manifest from outside the worker and the page, and
  `db.connect` would run the schema script on a collection it was asked to
  show. So `card(…, live=False)` opens every manifest read-only, begins no
  count, keeps nothing, and `not_counted` says what it could not count and
  what counts it (the documents where no count is stored yet; the p2p
  line, which takes minutes on a large collection).
- *The test* (`tests/test_collection_card.py`, 12): the command prints the
  card the page renders, key for key; a command's card opens no manifest
  for writing, begins no thread and changes no file or control row; the
  pages call the one function. §5.5's own — "the page and the API may not
  query" — as a list that only goes down: 7 functions of `app/surfaces/web.py` and
  7 of `app/surfaces/api.py` still run SQL, none of it the card.
- *One exception to §8, for the operator's word at the landing.* §8 says
  the layout changes no command; §5.5 says the command prints the card.
  The flag is the smallest reading of the second.

  | | Pros | Cons |
  |---|---|---|
  | `show --card` (built) | `show` without the flag is as fast and as it was; the card is one flag and one route away | one flag and one key more to keep in 07 and 09 |
  | the card always in `show` | nothing to ask for | every `show` counts the card's aggregates in a cold process; the cost on the large collections is not measured (no node access) |
  | no command prints it | §8 kept to the letter | §5.5's "the command prints it, the API returns it" not done; the card stays a thing only the page can say |

- *Not measured.* What `show --card` costs on the node's large
  collections: a cold process counts the fetch ledger and the card's
  aggregates itself. To be timed on the node before the landing (January).

**3. The command module's helpers.** `app/surfaces/louise.py` has 291 top-level
functions, counted by what a move of each would carry: 136 commands
(5,064 lines), 106 helpers free of the surface (2,032 lines) and 49 bound
to it (3,736: they take the parsed arguments, print, or exit — the parser
alone is 1,623).

- *Moved, by two rows.* What the layers below reached UP for: the file
  that holds a collection (`_write_held_file`, `model_keys`, the checks of
  its words → `app/hold/held_file.py`, 10 names, 249 lines) and creating a
  collection as a command or a job runs it (`create_from`,
  `create_deposit`, the selection → `app/node/node_create.py`, node layer, 19
  names, 500 lines). `jobs → louise` and `share.fetch → louise` are off
  the debt list: 144 upward imports → 142. The command module 11,745 →
  10,941 lines. The clock and the collections root are read in
  `node_create`, above `app/hold/`, as before: nothing under it reads
  either.
- *`_sister_new` is not a helper.* §7 named it first; measured, its
  closure is 59 names and 1,828 lines and reaches two commands, the
  printing and the CLI's locks: it is a command's body (448 lines) that
  takes the parsed arguments. Moving it is a split by hand — the workflow
  into `app/hold/workflow.py`'s steps with explicit parameters, the
  arguments and the printing left behind — not a row. Left for the
  landing's last weeks, with the 47 other bound helpers, each the same
  kind of split.
- *Left, mechanical.* The other 77 free helpers (about 1,280 lines): a
  row each group, once each has its owner. `share.accept → louise`
  (`run_check`) stays on the debt list until that one is split.

**4. What the stage found on `main`.** A wake of the annotations cascade
re-made the folder of a collection renamed under it and ran outside the
write lock every other writer takes (07 §7.7). Fixed from `main`, each on
its branch, waiting for the operator's word: `wake-writes-no-folder`
(5012fe9d) and `annotations-writers-take-the-lock` (f37be8af), merged
here. The class — a runner that writes a collection's folder and names
nothing that excludes a verb — is stage 6's first item: a column of
`app/stages.toml` for the 37 runners, held to the code.

### Stage 6a — what keeps a verb clear of a runner (§5.6), on `layout`

Stage 6's first item, taken before the loop itself because it needs no
change to what runs when: 07 §7.7 gives a collection ONE writer, a verb (a
rename, a forget, a carry) holds the collection's write lock — and the lock
means something only for a writer that asks it. Read against the 37 threads
the worker starts, about ten wrote a collection's folder and asked nothing.

**1. The column.** Every runner of `app/stages.toml` says `writes` (what it
writes under a collection's folder, or "nothing …") and `clear` (what keeps
a verb clear of it, as "kind module:function"):

| Kind | What it means | Runners |
|---|---|---|
| holder | it holds the lock for as long as the node runs the collection | the main loop |
| joined | a collection's own thread, started under that holding and waited for before the lock is given back | pipeline, embed, scan, acquire, archive |
| unit | each unit registers, THEN asks whether the node holds the collection; not held, it opens nothing | index maintainer, publisher, model pass, settling of runs, the two fetches asked again |
| working | registered, so a retirement waits for it; its own switch says whether it goes on | sources, peer intake, a question's fetch, a bundle export |
| writing | under the node's lock where the node runs the collection, else under the write lock taken for the time of the work | the seeder (stats publisher), deposits, an annotations update, a fetch from a peer, the claim index |
| lock | it takes the write lock itself | the shelf's mover |
| child | the work is a child process, the command, which takes its locks as the command line does | queued commands, scheduled checks, the update by cadence |
| maker | it makes a collection that was not there | a creation, an annotations creation |
| follows | the connections it keeps across cycles are to the FILE each opened | the main loop, the stats publisher, the resident keeper, the peer intake |
| none | it writes nothing under a collection's folder | 13: the watches, the card's record, the stop's two threads, … |
| open | debt: nothing keeps a verb clear of it | **0** |

**2. Held to the code** (`tests/test_stage_rules.py`): a row names a kind the table knows; the function a row names makes
the call its kind stands for (`at_work.unit`, `lock_mod.take`, a `Popen`, a
`.join(` on the table the thread is kept in …) AND is reached from what the
row runs; a row that names nothing to write under reaches no opening of a
manifest and no lock; the `open` count only goes down. "Reached" is
`tools/stages.py reach`, a call graph read with `ast`: it follows a call by
a plain name, through an imported module's name and through `self`, a
module's function named without being called, and a function handed to a
call by its name; it does not follow a table of functions or a callback
handed in from elsewhere (the model pass's door is said to be "handed", and
the test asks that the runner calls what it was given). Three wrong rows
were tried, and each fails: a writer said to write nothing, a door of
another kind, a thread said to be kept in another table.

**3. The net** (`tests/conftest.py`, `nothing_is_left_under_a_name_taken_away`).
A reading follows only the calls it can see; the net looks at the disk.
Every test that forgets or renames a collection is asked at its end whether
`<root>/<name>/` is there again with no Codex in it — what a writer leaves
when it writes behind the verb. A folder a maker made again is not one.
`LOUISE_HUSK_NET=0` switches it off, `LOUISE_HUSK_COLLECT` makes it a
measuring run. On the 691 tests of the forgets, renames, re-creations, steps
and deposits: nothing left.

**4. What it found on `main`**, fixed from `main` on
`only-a-maker-makes-the-folder` and merged here, waiting for the operator's
word like every branch since 2026-12-18:

- *Only a maker makes a collection's folder.* A connection, a lock, the
  update's marker and the keeper's memory record each made the folder
  again where it had gone (`db.FolderGone`, `lock.Gone`): the husk the net
  looks for, by four doors.
- *The unjoined writers ask.* The index maintainer, the publisher, the
  settling of runs and the two fetches asked again take a unit; the jobs,
  the claim index and the seeder's served tree go through `writing`; a
  retirement takes the name out first, then waits for what is registered,
  then lets the lock go; a forget run by the worker keeps the lock until
  the folder is gone.
- *A kept connection is to the file it opened.* The main loop, the stats
  publisher, the resident keeper, the peer intake and the seeder's
  annotations table kept one per collection NAME for the life of the
  process: a manifest replaced while its collection was paused was read
  and written through the file that left. `db.stale` (POSIX file identity
  of an open file) and `db.keep_open`; a thread beside the main loop no
  longer makes a manifest, which is the defect of 2026-10-13 and
  2026-12-04 by another door.
- *The start.* It opened every collection in one statement, so one folder
  gone stopped the node, and it asked nobody who held a collection, as the
  add path does.

**5. What is not closed, said.**

- A unit longer than the retirement's 60 s bound (an index build, a
  publish of a large snapshot) runs on after the lock goes; the worker says
  it by name. The bound is 07 §7.7's; making the unit smaller is the
  stage's, not a wait without end.
- The update keeper writes its child's memory record while the child holds
  the collection, and the note of its end right after: beside the lock, by
  the pass's own supervisor; neither makes the folder.
- A line in a collection's log (`db.log_event`) is written by every runner
  and is not counted as a write of the folder.
- The table is the worker's threads. The web process and a command are
  readers or verbs, and a verb's own exclusion is stage 4's.

### Stage 6b — the manifest's named queries (§5.7), on `layout`

§5.7 asked for every selection and count over the manifest in one place,
plan-checked and timed in one test. What is built is the table and the
test, over the statements WHERE THEY ARE; no statement moved and none
changed here.

**1. The table**, `app/manifest_queries.toml`: one row for every
module-level name in app/ bound to SQL on `documents` — 61 statements in 21
modules. A row says what `runs` it (a round of the worker, a pass somebody
starts, a page, or nothing) and what its `cost` follows:

| Runs it | the work | its window | the documents in error | the corpus |
|---|---|---|---|---|
| a round | 8 | 8 | **11** | 0 |
| a pass | 13 | 5 | 2 | 5 |
| a page | 6 | — | 0 | **1** |
| nothing (kept as the record) | — | — | — | 2 |

**2. The test is a cost test that cannot flake on load**
(`tests/test_manifest_queries.py`, 132 tests; `tools/sql_cost.py`). Timing
needs a real manifest and a quiet machine. Counting does not: SQLite's
progress handler counts the instructions a statement ran, the same number
whatever else the machine does. Each statement is run, filled as the code
fills it, on eight manifests with the real schema that differ in ONE thing
— four times the documents done, four times the documents in error, a
backlog waiting for embedding — each with nothing waiting and with three
documents waiting behind everything else. A count that more than doubles
names what the cost follows; the test fails on a row whose count says
otherwise, in either direction, so the table stays the record of what is
true. Beside it, per row: no TEMP B-TREE, no LIST SUBQUERY and no walk of
the documents unless the row allows the word and says why; a list of keys
is planned at the size the code sends (never under 50: pitfall 20 of
scheduling.md); a round's statement never follows the corpus or the
backlog; what the table says nothing runs is named by no code.

The standard alternatives, written in the tool: `sqlite3_stmt_status` is
the exact counter and names a full scan outright (apsw, a dependency, for
one number); `EXPLAIN QUERY PLAN` is what the 37 older tests read and is
read here too; `.scanstats` needs another build of SQLite.

**3. What the first run found.**

- *One statement did not cost what its comment said.* The embed
  selection's lookup of the documents inside a local archive's range
  (`worker_embed._RESIDUAL_SQL`), written "by primary key … never a walk", read
  every document waiting for embedding for each 500 keys: pitfall 20's
  sibling, left when the pitfall was fixed for the text lookup. `louise dev
  reindex` had the same shape. Fixed from `main` on
  `key-lists-keep-their-key` (a unary plus on the scope's columns; here, on
  a million waiting documents, 171.8 ms → 2.2 ms per 500 keys) and merged
  here; waiting for the operator's word like the others. Not measured on
  the node: whether any collection holds such residuals now.
- *Eleven of a round's statements follow the documents in error.* The
  scope index has no column for `error` or `retries`, so the documents in
  error or out of retries at a stage are walked — about ten instructions
  each — before fresh work is reached, every round. Pinned as a debt that
  only goes down. Whether it costs anything today is the node's to say (the
  harness below times them); ending it is an index, which is a schema
  change, or a cursor, which is what runs when: neither is made here.
- *One page follows the corpus*: the stats page's languages
  (`api._LANGS_SQL`), a grouped count of every document in scope. Pinned.
- *The node's harness kept its list by hand*, and the list lacked most of
  what a round runs — the residuals lookup among them. `python -m
  tools.sched_report --queries` now adds every `round` row of the table it
  does not already time (24 read; a statement that writes is never run
  from a report), at the node's versions, admitting the plan words a row
  allows.

**4. What is not closed, said.**

- 211 statements on `documents` are written inside functions, in 61
  modules (`hold.carry` 30, `discovery` 20, `worker` 17): no row, no cost
  test. Pinned; each is named and given a row as it is touched.
- §5.7's own test — the modules outside the store that run SQL on
  `documents` — is pinned at 61 and has not gone down: the named
  statements stay in the modules that run them. Moving them into the store
  is the mover's work, not a rewrite. *(Stage 6c did not make that move:
  below, 5.)*
- The count says what a cost FOLLOWS, never how long it takes on forty
  million rows; and the family has no `sqlite_stat1`, as the node's
  manifests have none (pitfall 20) — a manifest somebody ran ANALYZE on is
  planned otherwise.
- A statement that finds its row early in a walk counts the same on every
  manifest: the plan check for a walk of the documents is what catches it,
  and the family carries the browse index the worker builds at its start.

### Stage 6c — the mechanical moves, on `layout`

What §10 put last: the modules directly under `app/` into their layers'
packages, and the worker's one module into its parts. Both are a script's
output, re-made by the script after every merge of `main`; what a hand
wrote is in commits of its own. NOTHING HERE CHANGES WHAT RUNS WHEN: no
function's body changed but for the names it reaches, no thread, no
selection, no order.

**1. The modules.** Every module directly under `app/` that has a row in
the layout table is in `app/<its layer>/` (`tools/layout_modules.py`, the
last row of `tools/layout_moves.toml`): 177 of them — surfaces 7, hold 14,
ask 42, store 31, engines 54, format 14, node 15 — and 1,365 other files
re-pointed: imports in every spelling this code uses, `module:NAME` in the
tables, `app/x.py` in prose, scripts and CLAUDE.md, the layout table's own
rows and debts. 27 s.

- *No command changes* (§8). The name a module had still gives it
  (`app/_moved.py`, read by a meta path finder in `app/__init__.py`: PEP
  302/451, as setuptools' VendorImporter): `python -m app.louise`,
  `app.api:app`, `-m app.worker` in the Dockerfile and the compose files,
  an operator's `from app import db`. One object, never a copy. The mover
  leaves every command as it is said — a name after `-m`, a dotted name
  outside a `.py` or a table.
- *What is beside the code* (the tables, the templates, the word lists)
  is found from `app.APP_DIR`, not from a module's own `__file__`: twelve
  modules read it, and stay right wherever they are.
- *The rules the suites added to the mover*, each with its test on a toy
  tree (`tests/test_layout_modules.py`, 19): a folder reached from a moved
  module's file (`.parent` → `.parents[1]`; 128 of the first suite's 147
  failures were this one); a command's name said beside its `-m`; a file
  whose strings are about ANOTHER tree keeps them; a table's key whose
  value is a module; `.jsonl`; a function keyed as the tables key it, in
  the three tests that do; the movers' own sources, which are about a tree
  where nothing has moved.
- *Left to a hand, and failing loudly when it is:* a WHOLE string that is
  a bare file or module name (`"embeddings.py"`, `"fillers"`). Counted
  before the rule was refused: the same shape is a leg's name or a layer's
  word in forty files. What the mover cannot read was changed by hand, in
  commits of their own: ten files after the first suite, eight tests after
  the second.
- *The deploy gate's selector* (`tools/relevant_tests.py`) read the tree
  as flat in two places, and the move changed what a deploy would run (db
  323 → 364 test files, web 117 → 168). It reads `app/_moved.py` now;
  measured on ten changes, each selects exactly the files it selected
  before the move.

**2. The worker.** `app/node/worker.py`, 10,045 lines, is its loop and ten
parts, by ten rows of the def mover run in order (each row takes its roots
and what they use that the worker still held): 373 top-level names moved.

| Module | Lines | Names | What it holds |
|---|---|---|---|
| `worker.py` | 2,767 | — | the round, the rotation, the pipeline threads, the embed producers, the collections' sync, the stop, `STAGES` |
| `worker_shared.py` | 571 | 60 | what more than one part reads: the stop, the mode, the freeze, the licence gate, the locks, the pins, the selections two stages share |
| `worker_deferrals.py` | 386 | 32 | what is a deferral and not an error; the endpoint's pause |
| `worker_rdf.py` | 180 | 4 | the rdf stage |
| `worker_fts.py` | 615 | 29 | the text-index stage and its look-ahead |
| `worker_embed.py` | 1,617 | 55 | the embed stage: what is next, and the stream |
| `worker_models.py` | 448 | 25 | the models a mode of use keeps loaded |
| `worker_acquire.py` | 1,393 | 71 | the fetch and archive threads, their switches and retries, a discovery |
| `worker_scan.py` | 197 | 15 | the scan thread and the scans owed |
| `worker_maintain.py` | 1,084 | 42 | the index maintainer and the two keepers |
| `worker_publish.py` | 1,016 | 40 | the publisher, the statistics, the settle, the resident keeper |

- *No statement changed, counted* (`tools/layout_same.py`; its tests on the
  mover's toy package, 8). A diff of ten thousand moved lines is read by
  nobody; two multisets of syntax trees are equal or not. The 474
  top-level statements the worker held before the split are the 474 its
  eleven modules hold after it, each THE SAME TREE but for the module a
  name is reached through and for an import spelled absolute where it was
  relative (38 functions' own imports); and the 151 names one of them
  reaches through another are each bound at the top of the module the use
  points at. `python -m tools.layout_same c2539e02 71f25e66
  app/node/worker.py`; to be run again on the tree that lands.
- *The parts stand under the loop.* `worker` imports the ten; `worker_scan`
  imports the acquisition, the models and the shared; `worker_embed` the
  deferrals and the shared; `worker_shared` imports none of them; NO PART
  IMPORTS THE LOOP (`tests/test_stage_rules.py`). A stage is reached
  through `worker.STAGES` — the one upward import of a deposit is that.
- *The rule tests read the worker as its eleven modules*
  (`tools/stages.py` `worker_modules`): the stage table's runners, the
  fetch switches, the stage-progress watch, the deferral matrix. The SQL
  debt of §5.7 counts the eleven as one module, so it stays 61 and can
  still only go down.
- *What the mover learnt there*, each with its test
  (`tests/test_layout_move.py`, 26): the target's import goes where the
  module's opening imports end (the worker imports 2,600 lines down, and
  names its stages at line 319); the tables' bare spelling `worker:name`;
  a file that reaches the source through a name it never imported is left
  and NAMED, never a refusal of the whole move; a deploy check that looks
  for TEXT in the source's file follows the text (below, 4); a relative
  import of a moved name alone; prose — `worker.name` in a note, in
  CLAUDE.md or in a template's comment says the module the name is in
  now; a string that is code imports what its words now name (below, 4).
- *The static reach of a runner* (`tools/stages.py` `reach`) followed a
  bare called name to any function of that name in the module, a nested
  one included. In one module of ten thousand lines that was hidden; in
  parts it gave a runner a write it never makes. A bare name is followed
  to a function its caller can SEE: one at the module's top, or one
  written in the same top-level statement.

**3. `main` across the moves.** `tools/layout_merge.py` makes the moves on
the merge base and on `main` in throwaway worktrees and lets git merge the
three moved trees.

- *Several merge bases.* `main` had merged five branches the layout had
  merged itself: five bases. Over one of them the merge left 17 files in
  conflict that were nobody's; the tool merges the bases first, as git's
  own merge makes its virtual ancestor. The merge of `main` at b376c575:
  56 files, ONE conflict (the file the bases conflict in among
  themselves), 2 min 13 s.
- *A module `main` adds directly under `app/`* takes one row in the layout
  table and the mover does the rest (`gpu_amdsmi`, the 177th).
- *Every row makes on `main`'s own flat tree*: the thirteen def rows and
  the module move, on b376c575, 179 s, nothing refused, nothing left for a
  hand. That is the landing's rehearsal: the tree `main` would be if the
  moves were made there today.
- *What the mover leaves for a hand in a merge is said*, not found by a
  failing test afterwards.
- *The first merge across all fourteen moves* (the probe's test fix,
  05197923, from `main`): both sides re-made, no conflict, nothing for a
  hand, 7 min 42 s on four cores shared with a running suite. The cost of
  a merge is now the moves made twice, whatever `main` brought.

**4. What each run found.**

- *The first suite on the moved tree*: 147 failures, five rules (1), the
  move re-made by the mover from the commit before it.
- *The suite on the moved tree merged with `main`*: 18,181 passed, 69
  skipped, 11 failed — two known here (a load flake, and the probe's test
  that this container's own `sitecustomize` fails: fixed from `main` on
  `probe-imports-counted-from-its-own`), nine from eight tests that named
  a file by its bare name.
- *The deploy's first stage would have stopped.* Five of its seven `grep
  -q … app/node/worker.py` checks look for text that is now in a part.
  The same class as stage 5's, one step further: there the check named a
  moved NAME, here a line of the function's body. The mover asks grep
  itself, with the check's own pattern, whether the source still answers
  and the target does, and re-points the line
  (`tests/test_deploy_stage1_checks.py` held it).
- *A lazy import nobody runs in a short selection*: `from ..node.worker
  import vector_store_contended` inside a function of the genesis import,
  missed because the file never names `worker.` — six tests. The mover
  reads a file that says the source's last word and a moved name.
- *After the split, 34 tests*, none a behaviour: a name computed
  (`getattr(worker, f"stage_{stage}")`), a rule read off the worker's one
  file, the reach above. And one test that could no longer fail: `"stop=_stop"
  not in source` passes on any text once the name is spelled
  `worker_shared._stop`. Every `not in`, count and pattern that names a
  moved name was read for that (5); that one was vacuous and is a pattern
  over both spellings now.
- *The suite on the split tree*: 18,194 passed, 69 skipped, 6 failed. Two
  known here, as above. Three lists that say WHERE a thing is by a whole
  path or a module's word, which the mover does not read: the files
  table's writer of the update's memory log, who asks the precision
  resolution, and the count of modules that join a collection's folder by
  hand — 88 read 89 because the worker's six joins lie in two parts, so
  the worker's modules count as the one they were, as for the SQL debt.
- *And one I had on record as a load flake, which was not.* The index
  maintainer's priority test writes a script and runs it in a child. The
  mover re-pointed the words in the string and not the script's own
  import, a line of the STRING: a NameError in the child, a test failing
  alone on what it never reached. Counted before choosing a rule over a
  hand (every string that imports and names a target it does not import:
  this one), then a rule all the same, because `main` will write another:
  a string that is code imports what its words now name, asked of the
  text as it is, so a run again mends one left half done. The other
  failure called a flake was run alone again and is one (a 20 s timeout
  of a child under four shards).

**5. Decided, and not done.**

- *The loop does not read the stage table.* §7: "Started only on a
  measured need." There is no measurement of the node before January, and
  it is what runs when (scheduling.md, six reworks). The table is held to
  the code by the rule tests instead — 37 runners, what each excludes,
  what bounds it — which is what the incidents of §2 asked for.

  | | Pros | Cons |
  |---|---|---|
  | The table held to the code by tests (built) | nothing about what runs when changes; every rule of §5.6 is tested over every runner | two places say a runner — its code and its row — and a test keeps them equal |
  | The loop built from the table | one place | a rewrite of the round with no node to measure it on; scheduling.md's checklist cannot be followed from here |

- *The named statements stay in the modules that run them.* Stage 6b
  called their move into the store "the mover's work". It is a row each,
  and it is not made: 22 of the 61 are read by the worker's modules, where
  the selection and its batching are one reading (scheduling.md's
  checklist asks for them side by side), and the table and the cost test
  already reach them where they are. The debt stays pinned at 61.
- *`worker.py` is 2,767 lines, not small.* What is left is the round and
  the rotation themselves: splitting them is changing them.
- *Some names are where a closure put them, not where a reader would
  look*: the preload and busy holds, the effective embed mode and the
  embedder's release are in `worker_publish.py`; `_vector_writes_allowed`,
  `producers_enabled` and `_ingest_pending` in `worker_acquire.py`;
  `_embedding_allowed` and `_integrity_halts` stayed with the loop. One
  more row re-homes each; none changes behaviour either way.
- *The layout's debt is what it was*: 142 upward and 15 sideways imports.
  The moves added none and removed none. 211 statements on `documents`
  inside functions still have no row.

**6. What changes for whoever runs the node.** Nothing a command, a
container, a scheduled line or a peer can see. What a person sees:

- a traceback, a log's frame and `__name__` say `app/node/worker_embed.py`,
  `app.store.db`; a breakpoint or a `grep` goes to the new path;
- CLAUDE.md and the notes say the new paths (the mover wrote them; in
  CLAUDE.md only pointers changed, no rule);
- the layout is checked in every image: by import-linter where it is
  installed (`requirements-dev.txt`, never the app's image; `python -m
  tools.layout` answers in a second), and by the same command's own
  reading of the files where it is not (four seconds; it says which);
- a branch cut before the landing merges through `tools/layout_merge.py`:
  git's plain merge follows a file that moved whole, not a function that
  left its file (stage 5 measured the conflict; the tool, none).

The standard alternatives, written in the tools: rope's `MoveModule` and
`MoveGlobal`, a LibCST codemod (development dependencies, not granted;
neither rewrites strings, tables, scripts or prose, which is most of what
was re-pointed); import-linter is what checks the result; the merge's
virtual ancestor is git's own (`merge-tree`), not ours.

## 11. The landing

*(2026-12-19. Nothing here is done: the node is untouched until January,
and a landing is the operator's word in München's session.)*

**What is ready.** `layout` holds the seven stages and `main` as of
07a03637 (merged the same day: its three merges of branches the layout
already held changed two blank lines of one note here, and nothing the
suite reads). It is one tree, tested whole: 18,212 passed, 69 skipped, 1 failed — the
whole suite in five shards on four cores; the one is
`tests/test_engine_swap_undo.py::test_int_rolls_back`, a child's 20 s
timeout under that load, run alone again on this tree: 12 passed in
6.5 s. `python -m
tools.layout` holds (142 upward, 15 sideways, the two numbers of stage 0's
last day); the 551 modules under `app/` import and each of the 187 names a
module had gives the module itself; nothing says a name a module
no longer has (but two lines of a script nothing runs,
`tests/capture_golden.py`, wrong before the move too); the worker's 474 statements are counted the same across its
split (stage 6c, 2); and every move re-makes on `main`'s own tree in three
minutes with nothing left for a hand (stage 6c, 3).

**What the landing is.** A merge of `layout` into `main` — no line is
written at the landing — then München's gate and deploy as for any branch.
If `main` moved since: `python -m tools.layout_merge origin/main` on
`layout` first (under eight minutes on four busy cores, now that it
re-makes fourteen moves on two sides; it names what it could not follow).

**Before it, on the node or in its image — none of which I can do from
here:**

| | What | Why |
|---|---|---|
| 1 | ~~the gate's test image installs `requirements-dev.txt` (import-linter), or runs `python -m tools.layout` as a step~~ CLOSED in the tree, 2026-12-19: the rule is checked in every image ("The evening of the landing", below) | as written it was wrong: the command needed grimp, which the app's image has not |
| 2 | the whole suite in the gate's image | every number here is from a development container, not the node's image |
| 3 | `--dry-run` of a rename, a forget, a re-creation and the two refits on a held collection, and a ZFS snapshot before the first real one | stage 4: these verbs can damage a collection; each now ends on post-conditions that fail in words, which is new |
| 4 | `hold collection show --card` timed on the largest collections | a cold process counts the card itself; not measured (stage 5) |
| 5 | `python -m tools.sched_report --queries`, once, read-only | eleven of a round's statements follow the documents in error; what that costs today is the node's to say (stage 6b) |

**What changes on the node, and what does not.**

- *Nothing a command, a peer or a file can see:* no command, no wire
  message, no schema, no byte of 09 (§8). The exceptions are ONE flag,
  `hold collection show --card` (stage 5, for the operator's word), and
  the names in a traceback or a log's frame (stage 6c, 6).
- *Stricter, on purpose:* the six verbs that remake a collection refuse a
  change another verb left half done and end on what the files tables say
  must be true — nothing still names the old id, the old space or the old
  name, inside the folder or outside it (stage 4). A verb that used to end
  quietly on a half-followed change ends in words.
- *The same rule, now in one place:* a document's vectors are removed
  through one function, marks first (door 1); a fetcher asks one table
  which switch holds it (door 2); every request to a model server carries
  its level, seven kinds sent none (door 3).
- *No fix rides inside it any more:* the four that waited —
  `fetchers-heed-retirement` (08714876), `only-a-maker-makes-the-folder`
  (d486bb0b), `key-lists-keep-their-key` (7216fffd) and the test-only
  `probe-imports-counted-from-its-own` (05197923) — are on `main` since
  2026-12-19 (07a03637).
- *What runs when is untouched:* the round, the rotation, every selection
  and its batching are the statements they were (stage 6c).
- *Start-up is what it was, measured:* the four surfaces (`louise`, `api`,
  `worker`, `web`) import in 3.20 s on this tree and 3.22 s on `main`'s,
  and `louise --help` answers in 0.54 s against 0.58 s (best of seven,
  a warm bytecode cache, this container). An old name costs a
  dictionary look-up the first time it is imported and nothing after
  (`app/__init__.py`, the last finder asked).

**Not closed, and landing with it as debts that only go down:** 142 + 15
imports against the layers; 61 modules outside the store that run SQL on
`documents`, 211 statements with no row; 307 hand-joined paths; 9 + 21
undecided cells of the two files tables; the open cells of doors 2 to 5
(4, 11, 10, 10), each a question for the operator, none new behaviour.

**The choice: in how many steps.**

| | Choice | Pros | Cons |
|---|---|---|---|
| A | One landing: `layout` whole | One window, one gate run. The tree deployed is the tree tested. | About 1,600 files differ from `main`. A fault seen afterwards could be a door, a verb or a move, and the way back is the whole landing. |
| B | Two: stages 0 to 6b first, the moves (6c) some days later | A fault after the first is in code that still reads by the paths everyone knows. The second changes no statement — counted — so a fault after it has one cause, and its way back is one commit. | Two windows, two gate runs. The first tree (stage 6b's, with `main` merged) needs its own whole suite. A branch cut between the two merges through the tool. |
| C | Nothing lands; `layout` keeps following `main` | The node stays as it is. | The rules bind nobody on `main`; every day of `main` is a merge across the moves; the three fixes inside stay off the node unless merged alone. |

**Recommended: B.** If the operator says nothing, C: nothing lands, I go
on merging `main` into `layout`, and the fixes found meanwhile go to
branches of their own from `main` as before.

**DECIDED: A, one landing** *(operator, 2026-12-19, to the table above:
"A").* What that sets:

- *The tree that lands is the tree tested.* On the day, `main` is merged
  into `layout` by the tool, the whole suite runs on THAT tree, and that
  commit is the one named to München. Until then `layout` follows `main`
  merge by merge, as today's.
- *The landing is still the operator's word in München's session,* in
  January, after the five things above. "A" chose its shape, not its day.
- *The way back is the whole landing* — A's cost, taken knowingly: one
  commit, `git revert -m 1` of the landing's merge on `main`, and a deploy
  of it. Counted for it: of the 90 kinds of file the files table lists
  under a collection's folder and the 28 things the other table lists
  outside it, `main`'s own code (07a03637) names every one, so the layout
  writes no kind of file or key the reverted code does not know. Each verb
  keeps the journal it had, in its own format (the one step reads it
  through a protocol), so a change a verb of the layout left half done is
  one `main`'s verbs refuse or finish. NOT counted file by file: that no
  file both write gained a field (§8 says none did).
- *B's extra work is not owed:* no second tree, no backport of the merge
  tool to stage 6b's tree, no suite of its own.

**The evening of the landing** *(2026-12-19; the operator, in my session:
"Make a snapshot and deploy tonight", and "Yes" in München's).* What the
hours before it found — two things of mine, both said to the operator:

- *The check did not run where I said it would.* I told München `python -m
  tools.layout` "needs nothing installed"; in the live image it ended on
  `No module named 'grimp'`, and stage 0 had written the same wrong line.
  Relayed by München, the operator: "Tell architecture to adapt it before
  experimenting". Adapted: where the two tools are absent the command
  reads the imports from the files (`ast`) and gives the verdict itself,
  saying so; every test of the rule runs both ways, the files' way in
  every image; one test holds the plain reading to grimp's graph — 552
  modules, 3,478 imports, none differing — and one runs the command in an
  interpreter with no site directory, which is München's failure.
- *The tree to deploy was not the tree tested.* The node runs `main`
  without two changes the operator holds back (the listing windows, the
  describer's slots: 19 files); München's deploy tree is `layout` with
  the same two taken out. The files did not move, so the change applies —
  and the layout's tables name what is in them. The whole suite was run
  again ON that tree (München's candidate 1ecaa80; its recipe gives the
  same tree here), with the image's compiled parts built as the image
  builds them: 18,210 passed, 42 skipped, 2 failed. One is the child's
  20 s timeout under load, 12 passed alone. The other is the layout's:
  `WAITS`, the list of every wait written without a bound, exact both
  ways, named three waits of the two held-back changes — "named in WAITS
  and no longer written". A list that is exact cannot be true of two
  trees: the live line has its own, one commit on München's candidate
  (`layout-live-line` 150e4cb4, three lines of tests/test_stage_rules.py,
  no code), which goes back when the two changes are released. Every
  other table holds on the live line as it is. On that exact tree: 1,623
  passed of the layout's, the tables', the movers' and the held-back
  files' tests, the command with nothing installed, the three container
  commands, and the deploy scripts' 200 source checks, none failing.
  "Confirmed" went to München for that tree and no other, 20:40 UTC.
- *What this says about the rule lists.* A list pinned both ways is the
  right check on `main` and a recipe's trap on a line that leaves changes
  out: whoever builds such a line runs the rule tests on it, and the
  hunk belongs to the change held back. Written here so the next
  held-back change does not find it again.
- *What the suite cannot see, looked at for the first time:* the node's
  three container commands start by the names the node says and stop as
  07 §7.7 says (`python -m app.worker_guard` and under it `python -m
  app.worker`, exit 130; `python -m app.web_main app.api:app`, `/healthz`
  200; `python -m app.gpu_probe`, `/health` 200); the image's two build
  checks pass on this tree (the compiled textifier IDENTICAL on 20,000
  entities, the chunking extension IDENTICAL on 300 texts); no module's
  name is kept on disk or compared as a string (true of the node's own
  data, and blind to a name another program owns: the next paragraph),
  the two pickles hold
  plain data and live as long as their process; a log's tag is a literal
  (`[info:worker]` stays), so the schedule report reads what it read; the
  Dockerfile and the node's app definition changed in comments only.

**The deploy, and what it stopped on** *(2026-12-19, about 21:50 UTC;
München's report).* The gate passed on the live line's tree (834 test
files, 13,655 passed, 46 skipped, none failed, 1 h 18 min). The deploy
then stopped at the first helper its script runs on the host,
`set_mem_limits.py`: "Method does not exist", at `c.call("app.store.config",
APP)`. It rolled back, and the node runs the tree it ran. `main` had been
moved to the layout (bd6a7299) and carried the defect until the commit
that adds these lines.

- *The cause is the module mover's, and mine.* `app.config` is a method
  of the TrueNAS middleware — the host's apps service — and it was also
  the name of a module. The mover re-worded the string wherever a `.py`
  said it: seven calls in the five scripts of deploy/16f that read the
  app's configuration, and nine lines of the test that plays the
  middleware to one of them. Code and test moved together, so every test
  passed, the gate's too.
- *Why "confirmed" did not see it.* The line above — no module's name is
  kept on disk or compared as a string — was true of the node's own data
  and looked at nothing ANOTHER program owns the name of. And nothing run
  before a deploy executes what the deploy runs on the host: the suite
  plays the middleware with a double, re-worded with the script; the 200
  source checks are greps; the three commands were started, the helpers
  were not.
- *The audit München asked for: every string the movers changed.* Read
  two ways, neither by the mover's own rules: every place the tree says
  a moved module's new dotted name outside an import (136, one by one),
  and every code string of `main`'s tree (07a03637) this tree no longer
  says (75 distinct in app, tools and deploy; 130 in the tests), with
  every changed line of a file that is not Python. Four kinds of wrong
  rewrite, the first the only one the node met:

  | Re-worded | Where | What it does |
  |---|---|---|
  | the middleware's method `app.config` | 7 calls in 5 deploy scripts; 9 lines of their test | stops the deploy at its first helper, as it did |
  | the web server's target `app.api:app` | the command `louise node start` gives the web; the list the node's own processes are known by (`dev_processes._NODE`); 7 lines of 5 tests; the package root's own words | a web started under another command line than the container's; and the checkpoint's restore no longer refusing the web's process as "never a development step" |
  | comments in files whose BYTES are an identity | the VeGa wrapper (2 lines), two backends (1 each), a patches README | the wrapper's code and a backend's tree are an engine's `image`: at the next build, a new run for every encoder, for a comment |
  | comments in model files | 23 files of deploy/vega/stage/models | a model file changed without the operator's word |

  And one that is not a string: *a wrapper package built from this tree
  would have started no backend.* The package copies `app/__init__.py`,
  which since the move reads `app/_moved.py`, and neither list of the
  package's files carried it; the test of those lists follows absolute
  imports only. The node's deploy does not build that package, so it was
  not met.

  Everything else the two readings show names a module, a file of the
  tree or a table's key. Two are worth a line: a NEW node's platform.toml
  begins with a comment that names `node_init` by its new path, and the
  measuring tool `rerank_bench` keys its candidates on two paths that
  moved (it measures them again).
- *Fixed, in the tree and in the mover.* The seven calls and the test's
  nine lines, the two commands and their tests say what they said. The
  wrapper, the backends and the model files have `main`'s bytes again; a
  comment there names a file by the path it had until the file changes
  for its own reason. The package's two lists carry `app/_moved.py`. The
  mover re-words no dotted name in a file that speaks to the middleware
  (one that names its client or `midclt`), never the web server's target,
  and nothing in the files whose bytes stay (`BYTES_STAY`). Run again over
  the fixed tree, every mover changes nothing.
- *Held by tests that fail on the tree that was deployed.*
  tests/test_deploy_middleware.py: the methods deploy/ calls are the six
  the middleware has answered, both ways (München's request).
  tests/test_layout_modules.py: the three rules on the toy tree, and on
  the real one, outside the tests, a string that says a moved module is
  named with what reads it — one today, seven more on the deployed tree.
  tests/test_vega_stage_scripts.py: the package made as the build makes
  it, every module of it imported.
- *What a "confirmed" is worth.* It names what was RUN. What a deploy
  runs on the host is run by nothing but a deploy; a test can hold the
  names it calls, and no more. The rest was München's deploy itself, with
  its snapshot and its way back, and both worked.

**The landing, done** *(2026-12-20, 01:07 UTC; München's report).* The
fixed tree is deployed — deploy commit 4e885a51, tree ac79ed21: `layout`
c3997c86 without the two held-back changes — and `main` is c3997c86 since
the same hour. The gate: 13,655 passed, 46 skipped, none failed (1 h 33
min). Here, on the same tree, the whole suite: 18,237 passed, 42 skipped,
1 failed — the child's 20 s timeout under five shards, 12 passed alone.

- *What the node says after it* (München). The worker's container runs
  `python -m app.worker_guard` and under it `python -m app.worker`, as
  before. `python -m tools.layout` in the live image: the layout holds, by
  its own reading of the files, 142 + 15. The log's tags are the ones they
  were. No traceback in the first 16 minutes. Embedding resumed on the two
  collections that share the card. The snapshot `@pre-layout-20261219` and
  the image before the deploy are kept.
- *Not yet a like-for-like number.* The first 20 minutes against the day
  before, the same pair on the card: busier (78.4 % against 69 %), less
  time lost (13.0 s a minute against 18.5), eurlex5 at 8.8 chunks a second
  against 7.7 — and gutenberg at 3.3 against 11.9. Twenty minutes after a
  restart, on other documents: figures against text, or a scan still ahead
  of the stream, would each explain it, and neither is measured. *Read
  meanwhile, here:* every function of `app/` at 07a03637 against the
  layout's, the move itself set aside (imports at any depth, the split
  worker's qualifiers, a moved file's path or name inside a string,
  docstrings). 461 differ as text and 147 still differ then, with 13
  module-level values, 11 of them the folder a file is found from. None of
  them is in the embed stream: its selection, its cut, the encoder's call,
  the write and the mark are the statements they were. What the landing
  did change on the worker's side: which switches stop a fetch (stage 3);
  the request's level put on a model call that named none, a header no
  server of the node reads; the withdrawal of a not-indexable document
  through the one removal step, one more indexed read of the vector table
  a withdrawal. And no state of the split worker is assigned in one module
  and held as a copy in another. That is a reading of the code, not the
  node's number.
- *The number, from the node's own lines the same night* (München's three
  windows, branch `measure/layout-after-lines`, d2848637). Text against
  text over 24 minutes: 16.4 chunks a second the afternoon before, 11.9
  after the landing, 9.8 over its first hour. And the tree before the
  landing itself, the same pair for 76 minutes that evening (4b69fe9,
  22:49 to 00:05 UTC): 13.3, a 24-minute slice of it at 6.8, its
  ten-minute rates from 6.4 to 24.6. In both the corpus gate has its 4
  requests in service and as many waiting the whole time: the app stands
  in the queue, and the rate is the encoder's seconds a request — 2.3 to
  7.7 before the landing, 4.4 to 8.7 after, the last with gutenberg on one
  book for thirty-five minutes. Chunks per request-second held: eurlex5
  3.77 (the 76 minutes) and 1.29 (the slice) before, 3.74 and 2.12 after;
  gutenberg 3.26 and 2.26 before, 2.31 and 2.87 after. Requests are filled
  alike, 15.8 texts of 16. The afternoon's window was no baseline: two
  deploys lay between, and the files' concurrency stood at 1 for its first
  eight minutes. The encoder's file, re-written two minutes after the
  deploy, is the worker's pin, which the model server keeps in that file
  (app/engines/model_pins.py): its content is what it was. **No regression
  of the landing is shown, and these rows could not show one either way:**
  a row with two collections on the card is "not a setting's measurement"
  by the bench's own rule, and chunks a second does not compare two
  windows of other documents. *Six hours of the pair on the layout since*
  (01:10 to 07:10 UTC, 21,249 s; batch 16, concurrency 4, the card 80.2 %
  busy, no query; München): eurlex5 134,283 chunks of 6,705 documents in
  41,598 request-seconds, 3.23 a request-second; gutenberg 135,710 chunks
  of 1,031 documents in 41,213, 3.29; the pair 12.7 chunks a second,
  against 13.3 over the 76 minutes before. Both stand inside what the tree
  before gave the same evening (eurlex5 1.29 to 3.77, gutenberg 2.26 to
  3.26). **Closed, as far as these rows read:** a difference smaller than
  that swing they do not see — eurlex5's 3.23 against 3.77 is one, over
  other documents. What reads it is the bench that counts the characters
  sent (`bench-counts-characters`), from the deploy that carries it; the
  tokens the node's answers do not state (docs/notes/measuring.md §14).
- *What the AFTER found that is not the layout's.* `schedule-report
  --rates` printed nothing: it summed `documents` whole, twice, on every
  manifest, before its first line, and divided by the seconds asked for
  while its counts stood a pass apart. Fixed on its own branch
  (`rates-read-the-live-counts`, 3bb86a17): the live counts, one row a
  manifest, each rate over the time between its own two readings.
- *Still owed of the list above, now that it is live:* `sched_report
  --queries` once on the node (5); `show --card` timed on the largest
  collections (4); a dry run of each verb that remakes a collection before
  its first real use, with a snapshot (3).

## Appendix. The table

`app/layout.toml`. The draft that §4's numbers were counted with is in
this note's first version (`git show 341f322:docs/notes/architecture-layout.md`).
