# RAGE — the RAG Engine

*Named by the operator, 2026-11-01: "the collections common engine shall be
named RAGE: 'RAG Engine'. This name has been used in the past for VeGa, be
sure there will be no misunderstandings in the files. Make its api naming
accordingly."*

## 1. What it is

RAGE is Louise's own engine: the one code path that every collection's
embedding, and every question's encoder call, goes through — the same for
every collection and every model to come (operator, 2026-11-01: "a
testbench for all the collections and models to come"). It:

- **chooses** which documents to embed and when (the feed and its lanes);
- **fills** requests: up to `batch` texts a request, `concurrency` requests
  in flight, the texts of several documents in one request;
- **shares** the card between collections, and lets a person's query go
  first without breaking an embedding or a query in the middle;
- **admits** an answer only from a validated run (03 §3.3);
- **measures** itself: the card's busy share, who held it, the gaps, the
  query-under-load harness.

**The ingestion rule** (operator, 2026-11-26: "the RAGE ingestion API to be
extended for image OCR and adding of text layer to pdf … This is
architecture's call"; 2026-11-28, on EUR-Lex's figures written in its
plugin: "Why the fuck this is not a fucking part of RAGE API???", "I TOLD
YOU TO DO IT!"): what more than one collection does with its origin —
images, OCR, a PDF's text layer — is RAGE's, built once here and called by
the plugins. A plugin keeps only what is its origin's own (how its files
say where an image stands). A second copy in a plugin is a defect.

**The base rule** (operator, 2026-11-01, step 2 of the GPU programme: "these
optimizations are only part of the common collections backend (that is not
the localai backend, but louise's engine…)"): how collections are embedded is
improved in RAGE, for all of them at once, never in one collection's code and
never in the model server. A collection carries at most RECOMMENDED RAGE
settings (09 §9.19), which a node may take and its gate checks.

## 2. What it is not

- **Not a model server.** RAGE runs no model (invariant 7). The models run
  behind VeGa (the receipts) and LocalAI (the runner, which alone manages
  the card's memory).
- **Not an *engine* in 09's sense.** An engine (01; 09 §9.3) is always the
  ENCODER's: build, image, args, env, device, frozen in the Codex and inside
  `collection_id`. RAGE's settings — `batch`, `concurrency` — are how RAGE
  drives that engine; they are in no id, and the gate measures them before a
  batched vector is written (`run_check.contributing`).
- **Not the model pool.** See §5.

## 3. Vocabulary

| say | means | never say instead |
|---|---|---|
| RAGE | the RAG Engine, Louise's own, this note | — |
| engine | the encoder's engine (09 §9.3) | for RAGE |
| RAGE settings | `[encoder] batch` and `concurrency` (07 §7.8), recommended per card type in `rage-settings/` (09 §9.19) | "engine settings" |
| the model pool | the container that ran every model, 2026-09-20 → 2026-10-18 — named RAGE then — VeGa's predecessor (`model-pool.md`@c572c3b) | RAGE |

## 4. Its parts and its API

`app.rage` is RAGE's namespace. What already lives there is its own; the
rest is named here and moves in when its code is next changed (wrap, do not
rewrite — each still sits beside the code it calls).

| part | what it does | where |
|---|---|---|
| share and priority | a gate per encoder URL, levels CORPUS < TRANSLATE < QUERY < RERANK < CHAT, the interactive claim, standing aside | `app/rage/dispatch.py` |
| the family rule | which collections are one family — lineage and records carries, both ways, any depth — for what applies to all of them: annotations first (§5) | `app/rage/family.py` |
| settings in effect | the file's `[encoder]`, then the recommendation for this card, then the node's defaults | `collections.recipe_for` → `app/rage/settings.py`; the signed file `app/hold/rage_settings.py`; `louise hold rage-settings show\|record` |
| record | one line a second: the card's busy, each gate's seconds held per collection, backlogs, queries | `app/rage/card_record.py` (reads the GPU probe's `/busy`, `app/engines/gpu_busy.py`, `app/engines/gpu_pmu.py`) |
| feed | the documents, the lanes, the window of documents in flight | `app/node/worker.py` `_embed_producer`, `_embed_parallel` |
| fill | requests filled across documents | `app/engines/embeddings.py` `Coalescer`, `coalescing`, `batch_size` |
| admission | the gate, and the run check before each write | `app/engines/run_check.py`, `app/hold/runs.py` |
| CPU reference | the encoder's CPU twin's answers to the set, the model's and not a collection's: kept once in the node's store by the space's key and resolved there by every caller (the gate, `cpu-reference`, `collection new`, which inherits it); the twin's name determined (`<model>-cpu`) (operator, 2026-11-22) | `app/rage/reference.py`; the files `app/hold/cpu_reference.py`; near-exact-runs.md §2 |
| plates | what every collection does with its origin's images (operator, 2026-11-28: "Why the fuck this is not a fucking part of RAGE API???"): Gutenberg's proven rules made common — the plugin writes `SENTINEL` where an image stands and names it (`Ref`); RAGE makes the marker `[Illustration: …]`, the aligned `figures` entry (the Nth marker is `figures[N]`), the streamed SHA-256 and size, the "absent" and "unplaced" gaps, and reads the plates back one at a time for the container pass, which spools them (`hold.figures.FrameSpool`: one plate held, the same container bytes) | `app/rage/figures.py`; `plugin_io.figure_items` |
| batched read | a pass that decides per item from that item's row reads the whole batch's rows at once — sorted windows of 500 keys by `key IN (...)`, the index walked in order — never one point read per item (operator, 2026-12-09: "Add batched read to RAG"; wikidata's scan at 26k refs/min, every per-ref read a seek on a cold HDD index; ×2.0 warm). The ingestion passes (discovery, `app/rage/scan.py`, every plugin's `source.py`) hold no point `SELECT … .fetchone()` inside a loop: `tests/test_rage_rows.py` | `app/rage/rows.py` `by_key`; discovery's `_rows_of` |
| ask the origin again | what a fetch pass HOLDS BACK — a degraded unit (app/rage/degraded.py), a unit its origin said it does not serve (spec.UnitFetcher `unserved`), a file waiting out its backoff — asked once more on request (operator, 2026-12-10: "add to RAGE a manual trigger to force the check of the entries that it has not been possible to fetch from source and that have been held back. Add it to the collection's options"): the request in the collection's manifest, taken by its next pass (the bulk first as ever — the degraded units are handed to the fetcher's `prepare` with the pass's pending ones, so Cellar builds their language's newer Data Dump first — the endpoint's cool-down after a refusal kept), which says what it asked and what that gave; a degraded unit is never adopted from disk in that pass and its fetcher is told (`ask_again.asked`: the Met asks only the images it lacks when the JSON is the held one; Cellar does not answer it from disk); cleared when that pass runs to its end; a pass stopped or held back keeps it and records what it asked, and the next pass asks only the rest — once per press. The worker starts the fetch at once (node_state `request_ask_again`) | `app/rage/ask_again.py`; the Library's Options › "ask the origin again"; `louise hold collection ask-again` |
| the discovery gate | when a held document is fetched and hashed: its stamp moved (whole seconds, the racy rule: a stamp too recent is not recorded), its unit is another, the cursor says its container's bytes moved (`DocRef.look`), or — 2026-12-18 — its ref carries NO stamp and names another locator (`unstamped_move`: wikidata's 20261123 scan took every entity as relocated, never hashed, and the update built from the previous run's lines). The content decides whether it changed; a unit of the next dated run whose row never recorded a hash is compared with the line the row still names (`ORIGIN_MOVES_ALONE`, `_held_hash`: wikipedia, wikidata) | `app/rage/scan.py`; discovery's `_looks`; `tests/test_rage_scan.py` |
| the deletion signal | a dated-run origin (Wikimedia's dumps) says a unit is gone only by leaving it out of the next run: its scan yields a `withdrawn` deleted ref for every unit the run before held and this one lacks — the run before found by `previous_run` (its main file may be gone: the update's old-run deletes it, a pack or an index can stay), the units held as an `IdBitmap`, one error text for every plugin, an unreadable run before a container error that withdraws nothing. A unit the run before held as a record and this run holds under a written pruning rule (wikidata's D1: 799 entities reclassified scholarly articles between 20261012 and 20261123) is deleted with 09 §9.4's reason `pruned` (operator, 2026-12-18, B), its note naming the rule; `gone.tombstone_reason` reads the reason back for the records build. Wikipedia had it; wikidata had none until 2026-12-18 (29,459 entities 20261123 no longer listed stayed live and went into the 2026-11 snapshot). A plugin keeps only how its run lists its units: `tests/test_rage_gone.py` refuses the signal's text in a plugin | `app/rage/gone.py`; `WikipediaSource._gone_since`, `WikidataSource._gone_since` |
| bench | one collection's row for a window (busy, chunks/s, lost, gaps, alone); searches under corpus load; the card per minute | `app/rage/bench.py` (`louise dev schedule-report --bench`), `tools/measure/query_under_load.py`, `louise dev schedule-report --gpu` |

The standards it uses instead of its own inventions: dynamic batching as
Triton Inference Server's dynamic batcher and TEI do it (fill), the Linux perf
PMU for the card's busy share (record), deficit round robin for the card's
budget between collections (share, next step), the scheduling notes'
DRR/AIMD/CFS ([scheduling.md](scheduling.md)).

## 5. The family rule

*The operator, 2026-11-28: "An annotation refers to the corpus of a
collection, thus applies to all sisters and daughters, correct?" — asked
whether to follow the whole family or keep the target and its one carried
twin, "A"; then "Add this rule to RAGE".*

What applies to a collection's records applies to its WHOLE FAMILY: every
collection linked to it, in either direction and at any depth, by its Codex's
lineage — `continues` (a daughter's mother), `derived_from` (a sister's
sister), `replaces.codex` (a corrective sister's predecessor) — or by a records
carry (`carry.records_twin_of`), or by a RE-CREATION (case F,
`hold collection new --re-create`): it may change what a sister may not — the
parser, the record line (EUR-Lex 5 → 6, 2026-11-28) — so its Codex names no
lineage, and the make step records the collection it re-creates beside it
(`state/recreated-from.json`, `recreate.record_predecessor`); the folder, and
the link, move with the swap. Local to this node: a published lineage for a
re-creation (a fourth Codex relation) pays once one is published to peers —
there are none today. An id the node no longer holds (a mother
retired, the Codex a refit replaced) stays a link, so sisters meet through
it. One function decides it for every collection: `app.rage.family.family`.

Read today by: the annotations a search attaches (`ask/annotations.attach`,
05 §5.3), the graph walk over them (`ask/traverse`), and the annotations
card's naming of its target (`web`). Each claim is still judged against the
record it lands on (`annotations.state_of`): `current` where the relative's
record has the text the claim was checked against, `stale` where it changed
— a claim is never shown as a fact of text it was not made about.

## 6. The name's history

- **2026-09-20 → 2026-10-18.** RAGE named the model pool (before 2026-09-20
  "the model pool"), VeGa's predecessor: VeGa took its run identity and
  LocalAI its lifecycle, and it retired on 2026-10-18.
- **2026-11-01.** The name is the RAG Engine's alone. That day every file
  stopped calling the pool RAGE (operator quotations keep their words, with
  "[the model pool]" in place of the old name), and then (operator: "Rename
  or remove any old rage naming; rename vega where it fits, remove any
  retired code, it will survive only in the github past commits") the
  pool's notes, its names and every other retired piece of code left the
  tree. They are read in git: the pool's notes as `model-pool*.md@c572c3b`
  (docs/notes/README.md), its code before 6a4f517. What it named and VeGa
  now holds is named VeGa — the app `louise-vega`, its dataset
  `/mnt/ssd5/apps/louise-vega/` (renamed on the node after 2026-11-01). `tests/test_rage_name.py` keeps every old
  name out of the tree.

`louise-rag` is not RAGE either: it is Louise's own old name — the image,
the TrueNAS app, the dataset `/mnt/ssd4/apps/louise-rag`, and the signed wire
constants `louise-rag/bundle-sig/v1`, `louise-rag/vectors/v1`,
`louise-rag/beacon/v1`, which never change. The repository is renamed
`project-louise` (operator, 2026-10-25 and 2026-11-01); only its URL changed
in the code.
