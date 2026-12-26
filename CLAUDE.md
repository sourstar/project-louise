# Project: Louise — implementation rules

## RULE 1 — READ THIS BEFORE ANYTHING ELSE, NO MATTER WHAT

*(Operator, 2026-09-21. It stands until the operator changes this statement.)*

**This is a DEVELOPMENT system.** When the specifications, the code or the
artifacts need to change, take whatever shortcut minimises recomputing
time, as long as the final artifact is indistinguishable from one made by
the book. For example:
- reuse bytes that are provably identical;
- carry a space whose vectors already exist;
- resume a build instead of redoing it;
- re-create a collection nothing official was published from, instead of
  continuing it with a daughter (operator, 2026-10-24: "No official
  daughters so far, rule 1") — carrying what is identical;
- stop the node whenever that speeds up the work (operator, 2026-10-30:
  "this in not a production software, the node can be stopped any time it
  speeds up the developments"), and the peers the same ("Same for the
  peers, their only purpose is to test the architecture") — a tool that
  needs the worker's writers asks for a stop, not for code that works
  around one.

Tell the operator about each such intervention, but it is the default
choice, not an exception to ask about. A spec rule that forces a
recomputation where an identical result can be kept is changed, not
obeyed. Name the amendment.

**There are no other peers** (operator, 2026-11-30, verbatim: "this is a
development system there are no other peers and even if there are they are
test oeers and they can be wiped out"; added to this rule, the operator's
choice C). Nothing on this node is held back, slowed down or kept because a
peer might hold a copy. The peers that exist are the operator's own test
peers, and their data can be wiped out. A peer is never a con of deleting,
rebuilding or replacing something here, and never a question to ask first
("did a peer take that snapshot?"). "Nothing published is recalled" (01
promise 7) describes a production network, of which there is none. A
deletion still needs the operator's own yes, with its size: this takes the
peers out of the question, not the operator.

## RULE 2 — THE INTERFACES HIDE THE COMPLEXITY. EVERYTHING IS PLUG AND PLAY

*(Operator, 2026-10-20, verbatim: "Claude is too stupid to understand that
hiding complexity to the regular user is the main goal of the user
interfaces." It stands until the operator changes this statement.)*

A regular user chooses what only they can know — a local name — and
nothing else. Everything the system can determine, it determines: its
model server, the model names for a collection's encoder, what to take,
how to embed, which version. Where it cannot determine something, it does
not ask a form; it proceeds with what it has and says in plain words what
is missing and what would supply it. Choices for operators live in the
command line, not in the Library's dialogs. A dialog that asks for a
server address, a protocol, a model name or a Codex field is a defect.

## Before any work
- Read docs/README.md and the numbered documents it lists (01–09), in
  order. They are the specification; the vocabulary they fix (docs/01,
  docs/07) is the vocabulary of the code, and docs/09 fixes every byte
  that is hashed, signed or moved. If a task conflicts with them, stop
  and ask — the documents win until changed.
- docs/notes/ is the engineering record: measurements, postmortems,
  the design history. Read docs/notes/STATUS.md for where things stand
  and what cost time, and the note a task names, before changing the
  code that note is about.
- **The migration to the documented architecture is COMPLETE (2026-10-08).**
  Its plan was deleted, as it said it would be; the last version is
  `git show 7f84d44:docs/notes/migration-plan.md`. What it left open is
  in docs/notes/STATUS.md ("Open after the migration"). Changing code
  still means: wrap, do not rewrite; keep every pre-existing test green.
- **Touching WHAT RUNS WHEN — the round loop, a stage's selection or
  batching, archive passes, the pools, the maintainers — read
  docs/notes/scheduling.md FIRST and follow its checklist (§6).** It is
  the single reference: the model, the measured costs, and a catalogue
  of the pitfalls that have already cost six reworks. Measure with
  `louise dev schedule-report` before proposing anything; a scheduling
  change whose commit message has no numbers in it is a guess. A thread
  the worker starts gets a row in `app/stages.toml` (what it runs, how
  long it lives), and tests/test_stage_rules.py runs each rule of §3 over
  every row: a deferral, a stop, a stall said, a wait's bound.
- **Deploying, configuring or measuring an ENCODER — on any card, any
  vendor — read invariant 12 and docs/notes/approved-encoders.md
  ("Bitwise reproducibility, by vendor") FIRST.** The vendor's
  deterministic mode was documented there in August and missed in
  October on a new AMD peer and on the node's own SYCL LocalAI.
- **MEASURING, BENCHMARKING OR TESTING ANYTHING — read
  docs/notes/measuring.md FIRST and use its checklist (§6).** Use the
  harness that already exists (`llama-intel-arc-b70`,
  `llama-amd-rx-9060-xt`, `tools/vega_repro_check.py`), measure the
  DEPLOYED flags and env, check that a doc's number was counted rather
  than inferred, and watch free space — measurement is a writer.
- **TESTING A CHANGE — THE RELEVANT TESTS ONLY, IN EVERY SESSION, NEVER
  THE FULL SUITE BY HABIT** (operator, 2026-12-01, to München: "only the
  relevant tests are run before deployment"; 2026-12-26, after the
  architecture session ran four full suites for one day's deploys, about
  five hours: "make the rule such that this massive fuckup does not repeat
  again ever"). The tests a change and a GREEN rest on are the list
  `python -m tools.relevant_tests --base <live sha> --out <file>` writes,
  run as its docstring says; a GREEN names its base and how many files it
  ran. The full suite runs only where that tool says it is due, or after a
  deploy failed in an area the list left out, and then the tool's rule
  that left the area out is fixed. Where the tool calls for the full suite
  for a change narrower than its rule, the rule is narrowed in the tool,
  with its test, before the run (2026-12-26: the Dockerfile, read stage by
  stage). "Safer", "it only takes an hour", "the last one was green" are
  not reasons: an unneeded full suite is a defect that costs the operator
  hours.
- **ADDING A MODULE OR AN IMPORT — `app/layout.toml` FIRST** (operator,
  2026-12-18: "D plus import-linter"; docs/07 §7.4,
  docs/notes/architecture-layout.md). Every module under app/ has one row,
  in one of seven layers, and a module imports its own layer and the
  layers below it, inside a function as at the top of a file. A new module
  gets its row in the same commit. An import that points upward is not
  written: the function moves down, or the caller passes what is needed.
  The table's debt only shrinks, and nothing is added to it without the
  operator. `python -m tools.layout` checks it (import-linter, in the test
  image; tests/test_layout.py).
- **A NEW FILE IN A COLLECTION'S FOLDER, A NEW FIELD OF THE CODEX — ITS
  ROW FIRST** (docs/notes/architecture-layout.md, "Stage 2"). A file or
  folder written under `collections/<name>/` is a row of
  `app/collection_files.toml` in the same commit (what it is, who owns it,
  its kind, whether it states the collection's id or its space's): every
  test's collection folders are walked against it, and a test's own stray
  file is said with `@pytest.mark.own_files`. A field added to the Codex
  goes under one of the eight aspects of `app/hold/aspects.py`, and a new
  comparison of two Codexes asks `aspects.differing` for the aspect it
  means instead of listing fields. Below the node layer a function takes
  the root it works at; it does not call `louise_root()`
  (tests/test_loader_root.py).
- Read the existing code in app/ for conventions before writing new modules.

## Invariants (violating any of these is a blocking bug)
Each names how it is enforced — *boot* (refuse to start), *test* (a test
fails), or *review* (a human must notice). The ones enforced by review alone
are the ones that have drifted; prefer to add a test when you touch them.

1. SPACES. Never mix embedding spaces. One collection = one space; a node
   runs several spaces side by side. `space_id` is computed as docs/02 §2.4
   states and docs/09 §9.3 fixes byte for byte: the encoder's WEIGHTS
   digest, the collection's chunker LAYERS with their ids,
   versions and parameters (one chunker per layer, every document in
   exactly one layer by a declared rule, the layer list fixed at creation;
   a collection with one layer is the common case and its layer IS its
   chunker) and each layer's INPUT form (text, or a tokenizer pair),
   `cleaning_version`, the space block's dim, dtype, ctx, pooling,
   normalisation, its query side (the query encoder's weights and its
   `instruction`), its document `instruction` where the space declares one
   (Codex version 11, 2026-11-02: Nemotron's "passage: "), its `cut` where
   the space declares one (characters or tokens), and the epoch (09 §9.3's
   formula; a version-2 Codex still has its engine image inside). Not
   the ENGINE — the tested build, image, args, env and device are frozen
   in the Codex as `space.encoder.engine` (inside `collection_id`,
   outside `space_id`); any engine may contribute once its RUN passes
   the calibration gate, validated once, and a vector is written only from
   an answer whose run is a validated one — named by the answer's VeGa
   receipt for an `api = "vega"` encoder (bound to the input and vector
   digests), by its `Louise-Run` header otherwise — checked per answer,
   before the write (docs/03 §3.3, app/engines/embeddings.py). Not the tolerance, not the calibration.
   A vector table whose
   dim/space mismatches the Codex is a
   REFUSE-TO-START error FOR THAT COLLECTION, never a warning or
   auto-migration: the node keeps running its others, that one is not
   served, shared or searched, and `hold collection show` names the
   reason (docs/02 §2.4, docs/07 §7.8). *Enforced: per-collection refusal
   at start; layers by test (app/format/layers.py, tests/test_layers.py: one layer =
   the pre-layers space id byte for byte; every stage cuts a document
   through `layers.chunks_for_document`, never a plugin's chunker directly).*
2. IDEMPOTENCE. Every write is delete-then-insert keyed on uid / chunk id.
   Every stage is resumable and safe to re-run. A stage marks done only
   AFTER its durable commit, inside the same transaction — marking first is
   the one ordering that loses data. SIGTERM or SIGINT = finish the
   current unit, commit, exit 130 (docs/07 §7.7); `louise node stop`
   finishes its units and exits 0. The unit is a document where that is
   possible and smaller where it is not — acquisition checkpoints mid-file
   at byte granularity, bundle import stops between bundles; docs/07 §7.7
   fixes the unit per stage — lossless and truthful, always, and bounded
   in time. *Enforced: test + review.*
3. DETERMINISM. Chunking is a pure function of (cleaned text, chunker id,
   chunker version). Any change to chunking or cleaning bumps the version
   of the thing that changed, explicitly — never silently, and never via a
   global knob that re-pins collections whose chunker never changed.
   *Enforced: test (golden) + boot (space pin).*
4. FUSION TYPES AND WEIGHTS. ReferenceSource lookups are facts-by-key:
   they go into the LLM context as pinned blocks and NEVER enter a ranking
   as items or weights; a reader's normalisation of the text the reranker
   reads is a reorder under the WEIGHTS rule (operator, 2026-11-18: "Yes to
   both, replacing the words the reranker does not know with the words it
   knows, just enables it to do its job"; under Quality only — operator,
   2026-11-18: "Keep the word replacement under quality search only" —
   every hit it moved saying so in `moved_by`, docs/05 §5.6, app/ask/reading.py).
   Within a collection, the ranked lists of its legs that answer the same
   question ALWAYS go through RRF (their scores share no scale). Two ranked
   lists that answer different questions (docs/05 §5.1) are presented
   separately, never fused. Do not blend the types. Across collections, the
   reranked lists merge on calibrated relevance where every list has a
   calibration, by RRF otherwise (docs/05 §5.6; operator 2026-10-31, B). An
   identifier the query names pins its facts and restricts nothing unless
   the reader asks for it as the `keys` filter (docs/05 §5.2, operator
   2026-10-25).
   WEIGHTS (operator, 2026-10-31, replacing "nothing boosts": the fault of
   ENTITY_BOOST, removed 2026-10-25, was a weight nobody could see or
   measure, not weighting). A weight may reorder results only if:
     (1) it comes from a named, attributed source — an annotations
         collection, a calibration;
     (2) every result it moved shows what moved it and by how much;
     (3) it is the reader's choice, or a default measured on the judged
         query set (tools/measure/fusion_calibration.py) and approved by
         the operator;
     (4) it reorders and never removes — removing is a filter the reader
         asks for;
     (5) the same query, data and annotation versions give the same order.
   A point of view (a political lens, say) is the reader's choice only,
   never a default, and the page says it is applied: biased rankings shift
   undecided readers without their noticing (Epstein & Robertson, PNAS
   2015). Approved defaults in force: after the reranker, the record the
   catalogue leg ranks first takes position 1 and nothing else moves
   (operator 2026-10-25: "The final goal is the quality of the information
   retrieval"; docs/05 §5.6; titles MRR 0.782 against 0.720 fused by RRF
   and 0.578 reranked alone); the hit says so (`moved_by`).
   *Enforced: test + review.*
5. BANDWIDTH. No code path moves bytes without drawing from the central
   token-bucket budget (transfer manager). No per-tool rate limits as a
   substitute. *Enforced: test (tests/test_invariant_5_bandwidth.py: every
   app/ module doing network I/O draws from the budget or is on its named
   exemption list — model-server calls, each with its reason).*
6. STORAGE. /data is a local filesystem: SQLite WAL + LanceDB, no SMB/NFS
   assumptions. SQLite holds state (never travels); Lance holds vectors
   locally — a bundle travels as Parquet (docs/09 §9.7) and rests in the
   peer's LanceDB table (docs/09 §9.6; no per-part vectors file). Implicit rowids
   are load-bearing (the catalog index, `app/store/catalog.py`, is
   keyed on `documents.rowid`): nothing VACUUMs a manifest, and anything
   that renumbers rowids must rebuild it. DERIVED, re-creatable,
   random-access data — a plugin's pack, a label table — goes under
   `LOUISE_CACHE_DIR` (the fast drive) when set, keyed on the origin's
   physical identity (`app/store/derived.py`); the archive and the authoritative
   state never do (operator, 2026-10-20; docs/07 §7.8). *Enforced: test
   (tests/test_invariant_6_storage.py: no VACUUM in app/, tools/, deploy/;
   every write-open of a manifest sets WAL; only app/store/derived.py resolves
   LOUISE_CACHE_DIR, for named derived data) + review (SMB/NFS).*
7. GPU BOUNDARY. The app never imports torch/CUDA/SYCL. All model access is
   HTTP (CHAT_URL / TRANSLATE_URL / RERANK_URL, and each collection's own
   [encoder]). The default encoder is Nemotron (operator, 2026-11-29:
   "Nemotron is the default embedder now", choice A; 02 §2.4), applied at
   creation only, by `hold collection new` to a recipe with no [space]; a
   collection file naming no [encoder] is still refused at load, and no held
   collection changes. Embedding calls go through the existing client. *Enforced: test (tests/test_invariant_guards.py).*
8. SECRETS. Secrets — key material AND tokens — are referenced by filesystem
   path (`NODE_KEY_PATH`, `ADMIN_TOKEN_FILE`); never in logs, config values
   or error messages, and never in an env VALUE where a path is possible.
   *Enforced: test (tests/test_invariant_8_secrets.py: sentinel token and
   key files, real config loading in a fresh process, never in log, stderr,
   stdout or an HTTP answer over startup, bad tokens, an admitted request,
   bad key files and an unreadable token file; tests/test_invariant_guards.py)
   + review.*
9. LICENSE GATES. A yellow- or red-class source requires a recorded
   acknowledgement (timestamp + sha256 of terms text) before its data is
   USED — however the data arrived (docs/04 §4.4). Acquisition: before
   the first byte moves from the origin. Ingestion/exchange: a yellow- or
   red-class collection without an ack is not discovered, not
   imported, not exchanged — hand-populated folders and peer copies are
   not a bypass (observed live: a peer-copied part was indexed and
   imported ack-free). Terms text is byte-exact and never converted (a
   CRLF checkout would silently invalidate every recorded ack).
   SHARDs carry the origin's terms byte-exact (`LICENSE-TERMS`, docs/09
   §9.13), so one ack covers corpus, pre-embeddings and SHARD
   (`app/engines/licensing.py` is THE resolution — never re-implement the check).
   *Enforced: acquisition by
   test; ingestion by test (the worker withholds scan and archive, `pack
   build` and the create dialog refuse — tests/test_license_gate.py).*
10. CONFIG TIERS. Env = identity; TOML files = desired state; DB settings =
    runtime overrides that do NOT survive restart. Never write desired state
    into the DB. Concretely: every Tier-3 override either expires or is
    reset when the worker applies the files (boot, add, TOML edit), and the
    effective value shown anywhere comes from the same resolution function
    the worker uses (`collections.recipe_for`, `db.apply_desired_embed_mode`).
    ONE EXCEPTION, by operator decision (2026-09-13): the node's MODE
    (`worker_state` — paused / acquire-only / seed-only / running, in
    `state/node.sqlite`, app/store/node_state.py) SURVIVES a restart until it is
    changed. No file sets it, so there is nothing to reset it to, and an
    expiry would turn acquire-only back into running — starting the
    encoder — on every deploy. A paused COLLECTION (`node pause
    <collection>`) survives a restart for the same reason
    (app/store/node_state.py). So does the node's MODE OF USE (embed | query |
    custom, `node mode`, app/store/node_mode.py; operator, 2026-11-25: embed mode
    and chat mode, "selectable through the api as well for cron jobs"; the
    same day: "Add a 3rd mode custom", and "query" for chat mode, whose
    first word is still taken): which of them the node is in is state
    beside the run mode, while what each mode MEANS — its chat model, and
    embed and query mode's own network choice ("set for each embed/query
    mode, a cron job then simply switches that") and network budget — is
    desired state in platform.toml (`[models] chat_large|chat_small|chat`,
    `[modes]`). docs/07 §7.8 says the same. Do not "fix" it.
    *Enforced: test.*
11. CORPUS FIDELITY. A plugin's corpus may be PRUNED but never altered in
    a way that prevents verification against the original form, and
    **WE CANNOT END UP HOLDING LESS INFORMATION THAN THE ORIGIN GAVE US
    ABOUT AN ENTITY** — docs/01 promise 9, docs/06 §6.4, and 09 §9.5's
    `extra` row, non-negotiable for ANY collection. The only content that
    may be dropped is content that is not about the entity:
      (a) wrapping and markup — XML tags, wikitext syntax;
      (b) common headers and boilerplate — the Project Gutenberg licence
          header, a dump's page chrome, a provider's banner;
      (c) the date the entity entered OUR corpus (a date ABOUT the entity
          is entity information and stays);
      (d) what the PROVIDER wrapped around the entity and is not the
          entity — the file formats it offers, download counts, mirror
          bookkeeping.
    Everything else the origin asserts about the entity is KEPT: its ids,
    its dates, its authors and their identifiers, its subjects,
    categories and keywords, its classification, its publication
    details, its language, its structure. A §9.5 top-level key where
    there is a natural home, `extra.<name>` otherwise. "We do not use it
    yet" is NOT a reason to drop it — `extra`'s keys are fixed for a
    collection's life, so a field left out now costs a whole new
    collection to add later. If you cannot decide whether something is
    (d) or entity information, ASK; do not guess it away.
    Losing the ability to re-fetch the origin and reproduce what we kept
    is equally forbidden. EVERYTHING HELD IS VERIFIABLE (operator,
    2026-10-25): a superseded part version is kept where the origin keeps
    its history and dropped where it replaces in place, since it can no
    longer be checked against the source (01 promise 7, 06 §6.2
    `origin_versions`, app/hold/shard.py). The ORIGIN'S OWN FILES in the
    corpus are another matter (operator, 2026-11-17: "Delete the monthly
    snapshots once used, the peers can reasonably check the compliancy"):
    a provider that serves its runs only for a window may have an older
    run dropped from the corpus once used — after the snapshot built from
    the next run is published and the annotations cascade it triggers has
    started, never before; peers check compliance against the origin while
    it serves the run (06 §6.2, docs/notes/collection-updates.md §3).
    NOTHING IS PRUNED UNLESS WRITTEN (operator, 2026-10-24): "If not
    written explicitly in the guidelines a collection cannot prune any
    information from the corpus, in other words I cannot get from the raw
    corpus more information than those I can get from the parsed corpus
    and possibly from queries." A pruning rule (wikidata's scholarly
    articles, D1) is written in the plugin's guidelines and its Codex form
    before it applies; cost is answered by choosing what to EMBED, never by
    leaving entities out of the records.
    EVERYTHING THAT BELONGS TO A COLLECTION IS PART OF IT (operator, the
    same day): "everything belonging a collection must be part of the
    collection; if structurally independent it can be an optional download
    and/or embedding. As already happens, for instance, with languages in
    some collections." A structurally independent part — a language of
    Wikipedia, a family of Wikidata, Wikidata's lexemes — is a SLICE a node
    may hold or not and embed or not; it is never a separate collection and
    never left out. EU law follows the same rule (operator, 2026-11-08:
    "Eu laws are now one collection with multiple languages", replacing
    2026-10-28's one collection per language; "France, Germany, different
    countries. EU same entity, different languages"): ONE COLLECTION, each
    language a slice a node may hold or not and embed or not; one
    collection per NATION (France, Germany).
    Concretely: every record carries `origin_hash` — the hash of the origin
    unit it was parsed from — and `origin` locates that unit, while the
    Codex names the acquisition spec and parser version that produced it
    (docs/02 §2.3, docs/06 §6.4), so `records-vs-origin` can re-fetch a
    sample and reproduce it. A record with no `origin_hash` is REFUSED at
    build (`hold records build`; `pack build` is retired),
    never warned about: a SHARD whose records all verify
    internally while being permanently unverifiable against the source is
    the worst artefact we could ship, and it is published once and adopted
    by peers who cannot repair it.
    WE GET ALL THE SOURCE PROVIDES (operator, 2026-11-29, verbatim: "We get
    all the source provides, it is NOT a matter of choice; we can only
    choose the form that suits us better when there are equivalent
    alternatives, that all"). WHERE SEVERAL ORIGIN FORMS EXIST (epub vs
    plain text, XML baseline vs
    API, dump vs live), choose the one that best fits our goals and RECORD
    the choice with its reason beside the plugin — the form is part of what
    a verifier needs in order to reproduce our records. *Enforced: build +
    test (tests/pack/test_origin_fidelity.py); the form choice recorded by
    test (tests/test_invariant_11_origin_form.py: every registered plugin's
    source module carries "THE ORIGIN FORM, and why"), its content by
    review.*
12. ENCODER REPRODUCIBILITY. *(Operator, 2026-10-18: a fundamental
    pillar; amended 2026-11-01, operator's choice B: "considering that
    collections embedding is ideally distributed, that different hw
    produce slightly different vectors, and the acceptance policy is
    anyway a tolerance threshold, it makes not much sense to enforce local
    bit exactness in this scenario".)* Every encoder run must REPRODUCE
    ITSELF: the same input on the same card, build and flags gives answers
    within cosine 0.99999 of each other — across orders, fresh loads and
    batches — and reaches the stored CPU reference at 0.999; a run that
    does not FAILS, however good its cosines to the calibration member,
    because that is how a broken engine shows (oneDNN's SDPA: a NaN and a
    vector at cosine 0.09). A run that gives back its own BYTES is recorded
    **exact**, one within the bound **near-exact**, and the statement says
    which (docs/notes/near-exact-runs.md, 03 §3.3). BIT-EXACT IS THE
    DEFAULT (operator, 2026-11-02: "bit exactness is at best a 5% to pay,
    it is worth the price"; measured within +0.5 % of the speed mode for
    every live llama.cpp encoder): `exactness = "exact"`, bytes or nothing,
    unless a collection opts into `exactness = "near"`, where a near-exact
    run is admitted. Peers accept each other at the space's tolerance
    (03 §3.1): no two kinds of hardware give the same bytes, so local byte
    equality is evidence, never the condition of admission between peers.
    Each card still runs with its stack's reproducibility mode in the
    MODEL's YAML `env` until a setting without it is measured, one at a
    time, faster and within the bound
    (docs/notes/approved-encoders.md, "Bitwise reproducibility, by vendor"):
      - AMD ROCm: `ROCBLAS_DEFAULT_ATOMICS_MODE=0`;
      - Intel SYCL: `GGML_SYCL_ENABLE_DNN=0` (oneDNN chooses kernels by
        heuristic and drifts run to run; llama-intel-arc-b70);
      - NVIDIA CUDA: none to set — cuBLAS disallows atomics by default;
      - Vulkan, llama.cpp CPU: no mode offered — measure, do not assume.
    And it is MEASURED, never assumed: the gate embeds the sixteen
    fingerprint texts one at a time, again in reverse order, over three
    fresh loads with a sweep of lengths, and the way the peer contributes
    (its batch and concurrency), before any vector of the run is written.
    *Enforced: the VeGa wrapper states no card run whose model env lacks
    its vendor's mode, but for ONE setting the model's env declares measured
    near-exact on that very backend (`LOUISE_NEAR_EXACT_MEASURED`, 2026-11-02)
    (deploy/vega/vega_wrapper.py `DETERMINISM`, `near_exact_relaxed`,
    tests/vega/test_wrapper_logic.py); the gate's verdicts — exact,
    near-exact, fail — and the batch bound (app/hold/embedder.py,
    app/hold/runs.py `passing`, tests/hold/test_near_exact.py).* Open:
    torch (louise-python) and OpenVINO have their own controls
    (`torch.use_deterministic_algorithms`, CUBLAS_WORKSPACE_CONFIG) and are
    not yet checked by the wrapper.

## Engineering rules (blocking in review; each one was paid for)
- **A COLLECTION HOLDS ONLY THE INFORMATION CONTAINED IN ITS CORPUS — A
  FUNDAMENTAL RULE** (operator, 2026-10-18: "we would rely on another
  collection instead of on the source"; restated 2026-11-16, verbatim: "NO!
  A collection has only the information contained in its corpus", "THIS IS
  A FUNDAMENTAL FUCKING RULE"). Every field of a record, every fact a
  result shows (a title, a date, `first_published`, a language, a stage, a
  key) and every claim a build derives comes from the collection's OWN
  corpus — its records and its original files (an ebook's text, its
  catalogue entry, a dump's own tables) — or is ABSENT. Never from another
  collection, never from an outside source (Wikidata, Open Library,
  HathiTrust, a web lookup), however much better its coverage: a
  collection must be reproducible and verifiable from its own origin alone
  (invariant 11). Where the corpus does not state a fact, the result does
  not show it; the answer to low coverage is to look deeper INTO the corpus
  (2026-11-16: Gutenberg's first publication is stated only by its own
  marc520 summaries, ~12 % of books), never to import it. Collections meet
  at ASK time only — relations, keys, annotations claims read as facts —
  and an annotations collection's corpus is its claims. An ANNOTATIONS
  collection MAY take its claims from an outside source (operator,
  2026-11-16, choice A: Wikidata, for instance), each claim naming its
  method (09 §9.5 `method`) and shown labelled with it ("by Wikidata") —
  never as a fact of the annotated collection's own records or hits.
  Proposing an outside source for a collection's own data is itself the
  error: do not offer it as an option. ANY DERIVED WORK IS EITHER AN
  ANNOTATION OR A STEP-SISTER (operator, 2026-11-29, verbatim: "Any derived
  work is either an annotation or a step-sister"): what is made from a
  collection's corpus (a claim, a description of its figures) is held as
  an annotations collection or a step-sister (02 §2.7), each naming its
  method, never written into the collection it was made from. A RENDERING
  FOR DISPLAY IS A VIEW, NOT A DERIVED WORK (operator, 2026-11-30, "A, add
  the sentence"): what a node makes from the bytes it holds only to show
  them (EUR-Lex's TIFF figures rendered as PNG previews, app/ask/preview.py)
  is never held as information, published or shared, is kept only as
  derived data (invariant 6: under `LOUISE_CACHE_DIR` where a fast drive
  is named) and is made again on a miss.
- **EVERY MACHINE-MADE CONTENT NAMES ITS AUTHOR AND CARRIES A MEASURED
  RELIABILITY INDEX** (operator, 2026-12-12, verbatim: "This reliability
  index must become a design rule for all the machine generated contents
  (does not apply to embeddings) like text descriptions, tags,
  relationships, communities, and so on. The generally adopted index for a
  model should be derived by some profiling and not just guessed"; the same
  day: "Future models or human made descriptions will have an higher
  reliability index; for the same reason the author tag must be implemented
  as in the met described"). Whatever a model or a matcher writes — a
  description, a tag, a mention, a relation, a community and its summary, a
  stage — carries its AUTHOR (a model's weights and prompt, a matcher's id
  and version) and is shown with that author's R (02 §2.10, 09 §9.3,
  docs/notes/reliability-index.md). R is MEASURED by a profiling campaign
  (a drawn sample, a written rubric, counts per unit), never set by hand,
  guessed, read off a model card or borrowed from another author; an author
  with no campaign reads "not measured". A new model or prompt is a new
  author. What the source states and what a person wrote are 1.0 by rule. A
  maker's own `confidence` (09 §9.5) is not R and no page shows it.
  Embeddings are outside the rule: the calibration gate measures them
  (invariant 12). *Enforced: build (an index entry is counts from a
  campaign, never R, app/hold/reliability.py) + test
  (tests/test_reliability_rule.py: every claim and every step-sister method
  names its author, no page shows a maker's confidence) + review (a new
  machine producer).*
- **SISTERS SHARE EVERYTHING THEY CAN, AND ANY WORK IS DONE ONCE**
  (operator, 2026-12-20, non-negotiable: "le sorelle condividono tutto il
  materiale che possono condividere, e se ci sono lavori in corso da fare,
  questo viene fatto una sola volta … per l'RDF come per qualunque altra
  funzione"). On one node, no stage, pass or derived artefact is computed
  twice for sisters where its result is a function of what they share. One
  sister computes it; the others take it by `same_record` under the share's
  identity, and make only what is their own (02 §2.7). A new stage states
  SHARED or OWN-with-reason in docs/notes/sisters-share-the-work.md.
  *Enforced: test (tests/test_sisters_share_the_work.py).*
- **"Fix it after" is NEVER an option** (docs/01, promise 8). A known
  defect is fixed before anything else proceeds — before the feature it
  blocks, before the run already queued, before the deploy that is
  otherwise ready. Nothing published is deleted, so a wrong artefact is
  never recalled, only superseded, and every peer that adopted it
  meanwhile keeps it. The dangerous artefact is not the one that
  crashes; it is the one that passes every check and is wrong, whose
  halves are each internally consistent and honestly computed.
  **Offering the choice is itself the error**: do not present "proceed
  now, repair afterwards" as an option to the operator, and do not take
  it alone. Stop, fix, verify, then continue.
- **LEGAL COLLECTIONS: THE BULK FIRST, NO CHERRY-PICKING BEFORE IT IS FULLY
  USED. NO EXCEPTIONS** (operator, 2026-11-15: "until the bulk download is
  not fully used no cherry picking is allowed. No exceptions", after the
  EUR-Lex Italian fetch spent days asking Cellar unit by unit while the
  Data Dump gave 0 bytes). Where the origin of a legal collection offers a
  bulk download (EUR-Lex's Data Dump, NeuRIS's snapshot, Normattiva's
  export, a dump of any kind), every record that bulk can give is built
  from it FIRST, completely. No per-unit request to the origin's API — no
  notice, item or tree fetched one unit at a time — runs before that
  bulk is fully used. Only then may the API fetch what the bulk does NOT
  hold (repealed acts, past versions, what changed since it was cut), and
  only that. A pass that would ask the API for a unit the bulk holds, or
  that asks the API while the bulk is still unused, is a defect, stopped
  and fixed like any other. ONCE A DAY (operator, the same day: "Bulk
  first rule: no exceptions at the creation of a new law collection.
  Check maximum once a day for a new bulk availability. If a law is
  needed intra day use the API"): a collection being created takes its
  bulk first, always; afterwards whether a newer bulk is out is asked at
  most once a day, and a law needed within the day is fetched from the
  API.
- **Do not reinvent the wheel** (operator, 2026-10-19; restated
  2026-10-23). Before building a mechanism, use what already does it:
  an available solution PROVEN effective (the library's own call, a tool
  in use, the algorithm with a name), and preferably an existing STANDARD
  — and name it in the code and the commit. Within reason: a whole
  standard is not integrated for a single case. Then solve the case
  simply, and WRITE DOWN the standardized alternative (which standard,
  what adopting it would take, when it would pay) in the code's comment
  or the note beside it, so the choice can be revisited. Build our own
  only where nothing fits, and say why. Paid for: CPU weighting left
  to cgroups v2 `cpu.weight`, scheduling to DRR/AIMD/CFS
  (docs/notes/architecture-v2.md); bundles and attestations on the
  digest's existing messages, BitTorrent v2 and the mainline DHT
  (docs/notes/p2p-review-open-issues.md); a vector index refresh as
  Lance's own delta index, not a rebuild of ours.
- **Multi-threading is a must, not an option** (operator, 2026-10-30,
  the second time a records build ran on one core of the eight allowed).
  Every pass over a corpus or a collection uses the cores the node profile
  allows — the parse pool for per-document work, threads for I/O. A pass
  that runs in one process is a defect, found by measuring (`docker top`,
  one process at ~100 % of a core) and fixed like any other.
- **A fix that makes a running job faster is deployed NOW, and the job
  resumed** (operator, 2026-10-30: "what's the point of waiting 68 minutes
  when by stopping and updating you would likely end in 10 minutes?").
  Every stage is resumable (invariant 2) and the node can be stopped any
  time (RULE 1), so letting a slow run finish "because its bytes are the
  same anyway" is never the reason to wait: compare the finish times and
  take the shorter, without asking.
- **PERFORMANCE IS SECOND ONLY TO CONSISTENCY** (operator, 2026-10-30:
  "the consistency of the results is fundamental, but the performance is
  almost equally important to make this platform usable. ANYTHING can be
  postponed to deploy and test a performance improvement"). A known
  speed-up is never "written down for later" because the pass it speeds is
  short, one-off or rare — it is built, deployed and measured now, and
  whatever else was queued waits. The finish-time comparison above decides
  only WHEN a running job is restarted onto it, never WHETHER it is built.
- **LOUISE SURVIVES A CRASH WITHOUT AN AGENT** (operator, 2026-10-30, after
  the worker's OOM kill: "this must not happen without an automatic
  recovery not involving this agent. This applies to any worker";
  "Louise must survive without an agent surveying each crash"). Every
  long-running process has a memory cap and a restart policy (the app's
  containers: `mem_limit` + `restart: unless-stopped`); every operator
  pass runs under `deploy/supervise-pass.sh` (rerun until it completes,
  the pool halved after an OOM); a pool child the kernel kills never ends
  its pass (`parallel.each_part`, `parallel.compute`). A process that
  needs an agent to come back is a defect, fixed like any other. Memory
  kills are the exception, below.
- **AN OOM KILL IS NOT RELAUNCHED UNTIL ITS CAUSE IS KNOWN** (operator,
  2026-11-19, verbatim: "the very first time a worker is killed because of
  OOM, it is not relauched until the cause has been determined or
  diagnostics has been added"; after 43 OOM kills of the worker in one day,
  each restart meeting the same 180 MB EUR-Lex documents). It amends the
  rule above for memory kills only. The FIRST time the kernel kills a worker
  for memory — the worker, one of its pool children, or an operator pass —
  it is not relaunched: not by its restart policy, not by a chain, not by
  `supervise-pass.sh` halving its pool. It stays down and says why, until
  the cause is determined (what it was processing, the measured peak) or a
  diagnostic is added that will name it the next time, and is released
  naming which. Every other crash restarts on its own, as above.
- **AFTER AN UNGRACEFUL RESET, NO BACKUP IS DELETED UNTIL THE NODE HAS
  CHECKED ITSELF** (operator, 2026-12-25, verbatim: "upon start after an
  ungraceful reset of the node, take some customizable safety measures.
  This has to become part of the architecture ... no backup is deleted after
  an ungraceful reset before the scrub and the possible restire are
  completed"; after the fourth SYNC FLOOD reset left a damaged file on ssd3
  whose only clean copy the one-week retention would have pruned). A boot
  that follows no clean shutdown runs the measures `reset-guard.toml` names
  (deploy/reset-guard, docs/notes/ungraceful-reset.md):
  - every snapshot of the named backups is held first;
  - the named pools are scrubbed;
  - each file with a permanent error gets the newest snapshot whose copy
    reads clean, and is restored as the file says;
  - a damaged copy is set aside, never deleted.
  The holds are released only when the scrubs have finished and every
  damaged file is restored or decided. A measure that fails keeps them.
  *Enforced: test (tests/test_deploy_reset_guard.py).*
- A per-round cost scales with the work available, never with the size of
  a list or the corpus. If a per-item cost depends on how much has been
  processed so far, it is a bug however fast it looks at fixture scale.
- "Did work" is not "made progress": a stage that can succeed at doing
  nothing must not win the round from the stages behind it.
- Selection queries are plan-checked in tests — no `TEMP B-TREE`, no
  `LIST SUBQUERY`. A merely slow query passes every behavioural test.
  And a plan check is not enough: `SEARCH ... USING INDEX
  idx_documents_scope (in_scope=?)` reads as indexed while SQLite filters
  the rest of the corpus. TIME every new hot-path query against a real
  manifest (docs/notes/architecture-v2.md amendment 49 found three costing
  16–128 s PER ROUND that way);
  if no index can answer it, walk it in windows from a cursor and stop.
- Deferral is not failure: an unreachable endpoint or a locked manifest
  never writes an error to a document. An error removes the document from
  every selection until a human intervenes.
- A pipeline thread NEVER waits without a bound on an optional subsystem.
  The parse pool hung with its children gone and pubmed stopped dead for
  hours (docs/notes/architecture-v2.md amendment 51): every such wait takes
  a timeout and falls back to
  doing the work in-process, because a worker that cannot finish also
  cannot honour SIGTERM. *Enforced: test (tests/test_stage_rules.py: every wait
  written without a bound is named with what it is, and the nine on
  another process are a count that only goes down).*
- Caches, cursors and bookkeeping key on physical identity (a path), never
  on a name. Two objects can share a name and point at different files.
- **A FILE'S CHANGE IS JUDGED BY ITS CONTENT, NEVER BY ITS SIZE AND TICK**
  (operator, 2026-12-07: "Make the content-identity rule architectural
  now"; the Met's CSV, app/acquire/met.py `csv_identity`). Whatever a
  decision, a ledger or a record is judged against — "the file I saw last
  time" — is a hash of its bytes. Two files of one size land within one
  tick of a file system's clock (München's deploy gate of 7bae1059: an
  object whose row moved stayed left out), and an inode number is reused.
  Size and mtime may only decide WHEN to look again, or key a cache of
  something derived whose stale hit is verified or harmless — never whether
  the content changed. Amended 2026-12-24 (operator, "A", through München,
  confirmed in the architecture session): a part of a unit whose own file
  is unchanged by content is judged by its size (the Met's held figures,
  e1b4cc8e: "This problem has already been solved in the past without
  reloading"). *Enforced: review; the scan cursor by test
  (`tests/test_scan_cursor_content.py`, `tests/test_scan_unit_bounded.py`;
  operator, 2026-12-09, A); the discovery gate by test
  (`tests/test_rage_scan.py`, `tests/test_rage_scan_rules.py`); the existing size-and-mtime keys
  (app/engines/collections.py, app/hold/origin_run.py, app/plugins/*/source.py and
  others) are audited against it as they are touched.*
- **A PASS DOES NOT REPEAT WORK IT HAS ALREADY DONE** (operator,
  2026-12-24: "Implement a cursor: avoid repetitive operations if the cost
  is small (i.e. implementing a cursor), anyway a rescan can be manually
  triggered"; "Make it an implementation rule"). Where a cursor or a
  bookmark that avoids repeating work costs little, the pass keeps one and
  resumes from it; what it skips is judged by content (the rule below), and
  a full rescan stays available by hand. *Enforced: review; the figures
  pass by test (`state/figure-cursor.json`, `hold figures embed --rescan`,
  tests/hold/test_figure_embed.py).*
- Telemetry is published by someone other than the thread doing the work.
- **A COUNT TRAVELS WITH THE TIME IT WAS TRUE** (operator, 2026-12-08:
  "Fix it at the architecture level", after wikidata's card said
  "+13.717.055/h, ETA ~7 min" while it embedded ~16k/h). A rate divides a
  count's change by the time between the moments each count was TRUE —
  never by a clock borrowed from another source. The live counts are true
  when read, a scan's at its scan; dating the live ones by the scan's age
  divided hours of progress by a 1 s span and hid a 3.4 h stall. Where two
  sources are merged, which value came from which travels beside them
  (`collection_card._document_counts_dated`, `status.rates(live_stages=)`). *Enforced:
  test (tests/test_live_counts.py).*
- A writer that reads first takes `BEGIN IMMEDIATE`. Under WAL a deferred
  transaction that has read fails its upgrade to write INSTANTLY if anyone
  committed meanwhile — the busy handler never runs. Long non-DB work
  (an encoder call, a fetch) stays outside the transaction entirely.
- Every log line names its collection (db.ManifestConnection does it).
- Measure before optimising; the worker log read as a time series is the
  first benchmark. Read it before reading the code.

## Style
- **A question to the operator has ONE shape** (operator, 2026-10-20,
  after "Confirm or change work.tokens, 1.7 billion a month" went out
  bare): (1) one line saying what the thing IS, in plain words, no
  field name alone; (2) the choices as a short table with their effects;
  (3) the recommendation, and what happens if the operator says nothing.
  A question that does not fit that shape is not asked. Never re-ask a
  decision already presented; decide and proceed.
- **Always give the pros AND the cons** (operator, 2026-10-24: "Always
  give a pros cons"): every proposal, option and recommendation carries
  both — in a choices table, a pros column and a cons column per row,
  the status quo included. A benefit stated without its cost, or a
  recommendation without the cons of what it keeps, is not given.
- **Answer at one fifth the length that feels right.** MANDATORY, and it
  binds explanations hardest — the finding, not the retelling. State the
  outcome, anything that needs a decision, and stop. No recap of work the
  user just watched, no restating a point in a second register, no
  summary of a summary. Length that is genuinely owed goes in
  docs/notes/ with a link, never in the reply.
- Python 3.12, full type hints, dataclasses/Protocols as in the doc, pytest.
- Small modules; follow naming and layout of existing app/ code.
- Every task ships tests. New behavior without a test is unfinished.
- New dependencies, schema changes beyond the doc, or wire-format changes: ask first.

## Thinking guidance
- Think longer on: transaction boundaries, concurrency, crypto, statistics, migration.
- Don't overthink: templates, CRUD, config plumbing — implement and test.
