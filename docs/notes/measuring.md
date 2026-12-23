# Measuring, benchmarking and testing — the common guideline

Written 2026-08-29 after an encoder trial that produced good numbers slowly
and several wrong ones quickly; kept in a working copy and landed
2026-10-18, with that day's lessons added (§7). Read it before you measure
anything: a wrong measurement is worse than no measurement, because it gets
quoted. The order matters; §1 saves the most time.

## 1. Use the harness that already exists

| what you are measuring | the harness |
|---|---|
| encoder throughput, consistency, bit-stability on the Arc B70 | **`llama-intel-arc-b70`** — `scripts/bench.py`, `capture.py`, `compare.py`, `correctness.sh`, `hash_stability.sh`; curated `fixtures/`; thresholds in `config.env`; results in `baselines/` |
| the same, on the AMD RX 9060 XT | **`llama-amd-rx-9060-xt`** — the B70 harness with the same pools and `history.csv` columns, through LocalAI (`scripts/run_bench.sh`) |
| invariant 12: a `vega-` model bit-identical over fresh loads and orders | `tools/vega_repro_check.py` |
| which inputs a `vega-` model refuses to cut at a window | `tools/vega_cut_scan.py` |
| a collection's `vectors-sample` against a twin on another device | `tools/cross_device_check.py` |
| embed endpoint concurrency, safe settings | `louise dev embedder-profile` (tools/profile_embed.py: production-shaped texts, rejects a setting that wins on speed but drifts on cosine) |
| where one embedding request's time goes: VeGa's tag, the POST, the receipts read, the check, against a raw model server on the same texts | `louise dev embedder-profile --stages --model vega-X --model X-raw --pool <bakeoff dir>` (one request in flight, each model leased, worst cosine between the arms) |
| whether stored vectors still match the endpoint | `tools/vector_compliance.py` |
| tolerance for cross-backend comparison | `tools/calibrate_space.py` |
| scheduler cost and round timings | `louise dev schedule-report` (scheduling.md §7) |
| the card's busy time, idle gaps with work waiting, who held each encoder | `louise dev schedule-report --gpu` (the worker's per-second record, app/rage/card_record.py; the probe's GET /busy, app/engines/gpu_busy.py — not `/root/measure/gpu_busy.py` any more) |
| one collection's BEFORE/AFTER row: busy, chunks/s, lost, gaps, alone | `louise dev schedule-report --bench <collection> --since HH:MM --until HH:MM` (app/rage/bench.py, from the same per-second record; `--json` for the log) |
| an encoder's retrieval on a held collection's OWN judged queries (a pool of its chunks, its stored vectors scored without recomputing) | `python -m tools.encoder_bakeoff pool`, then `embed --from-collection C --stored-vectors` / `--query-like C` (gutenberg-encoder-bakeoff.md); `rerank --from-collection C` runs the whole search on the pool stage by stage (BM25 with the plan's translations, each encoder, fused, and the reranker over the top 10/40/50/100: tools/measure/pipeline_eval.py) |
| a candidate encoder's GGUF against the model as sentence-transformers runs it (the conversion check before its rows count) | `python -m tools.measure.st_parity pick / reference / compare` (the reference in a throwaway torch venv, the candidate through VeGa as the rows embed it; nemotron-embed.md step 5) |
| what a cast to f16 does to a bf16 checkpoint (values that become inf or 0) | `python -m tools.measure.f16_range <model.safetensors>` (no torch; nemotron-embed.md step 2) |
| reranker arms on IDENTICAL candidate lists: quality per set and kind, warm latency per list, paired p | `python -m tools.measure.rerank_bench capture / rerank / score / show` (reranker-survey-2026-11.md, "The harness") |
| a person's search under corpus load: each step's wait, failures, what the corpus loses | `python -m tools.measure.query_under_load` (an idle run first, then `--baseline` under load; `--card-record` for the corpus side; gpu-saturation-plan.md I4) |

**The incident.** An encoder A/B was run with a purpose-built harness while
`llama-intel-arc-b70` sat unopened in the same workspace: numbers that could
not be appended to its history, a hand-rolled chunk pool instead of the two
curated ones, and a "self-agreement" metric that re-derived — wrongly — what
the sibling project had already characterised (§3).

**A harness you did not write still needs reading.** Proposing
`MODEL=… ./scripts/bench.py` was wrong three ways: `bench.py` reads no
`MODEL`, starts no container (it benchmarks whatever is at `--url`), and
defaults to the gate pool when `config.env` says throughput uses
`BENCH_FIXTURES`. All three were in its first thirty lines.

## 2. Check before assuming — especially our own documents

- **Is the number counted or inferred?** scheduling.md stated "~4,000 chars =
  ~3,528 tokens per chunk". Counted with the production tokenizer over 40 real
  chunks: **980**. Everything derived from it was off by 3.6x — and the
  correction sat in a working copy for seven weeks while the notes kept the
  wrong figure (corrected there 2026-10-18).
- **Is the "known gap" still a gap?** STATUS said "no vector index"; an
  IVF-PQ index had been built two days earlier.
- **Is the alarm still true?** A build flagged "UNAPPROVED — found in
  production" had been chosen deliberately.
- **Does the file you append to have a column for what you measured?**
  `baselines/history.csv` tracks one model across builds; another model
  belongs in another file (`--history`).
- **When a doc and a measurement disagree, measure again before editing either.**

## 3. Measure the configuration that is deployed

Copy the flags **and the environment** from the deployed spec, not from memory.

- A benchmark that omitted `GGML_SYCL_ENABLE_DNN=0` read 1.7 % fast, on a
  path that is not bit-reproducible. The same variable was later dropped from
  the node's LocalAI altogether (found 2026-10-18; CLAUDE.md invariant 12).
- **Do not let a repeat be served from the slot prompt cache.** The same text
  three times to a single-slot server measures the cache (a vector differing
  by 1.26e-3 per component), not determinism.
- **One job at a time.** A concurrency probe taken while the worker held 2 of
  4 slots reported a flat curve; the flatness was the worker.
- **State the shape.** Throughput depends on chunk length, client
  concurrency, server slots and quantisation; a number without them is not
  reusable.

## 4. Watch the disk — measurement is a writer

- Check free space before you start and while you run (2026-08-29: the pool
  reached 0 bytes). On the dev PC everything lives on D: (C: is full).
- **Artefacts belong on a host path, never inside a container**: a removed
  container took hours of embedding with it.
- Every Lance commit is a version; `VECTOR_INDEX_KEEP_VERSIONS_H` bounds them,
  and `VECTOR_INDEX_MIN_FREE_GB` keeps maintenance from filling the pool.
- **A ZFS clone is a copy for the measurement, and for the backup too.** A
  clone costs nothing to make (copy-on-write, the same bytes — RULE 1's way
  to measure on a production table without touching it), but a clone made
  inside a pool that a TrueNAS periodic snapshot task and a recursive
  replication task cover is snapshotted at their next tick and replicated
  IN FULL. 2026-10-23: two clones of `ssd4/apps/louise-rag` for normattiva's
  refresh measurement; at 14:00 replication "ssd4 → tank/backup/ssd4" began
  sending clone A as a full stream (353 GiB of 1.1 TiB written to tank before
  it was stopped). So: make clones only on a dataset excluded from the
  recursive snapshot and replication tasks (`midclt call
  pool.snapshottask.query`, `replication.query` first), or create and destroy
  them between two ticks. To stop it once started: `core.job_abort` marks the
  job but leaves zettarepl's `zfs send`/`zfs recv` running — stop those too —
  and a clone's auto snapshot blocks a plain `zfs destroy` (`-r` on the clone
  only). TrueNAS also mounts `-o mountpoint=/x` at `/mnt/x` (its altroot).

## 5. Say where every number came from

Label each number **measured**, **modelled** or **published by its author**,
and keep them apart in the same table. A desk model of encoder speed was wrong
by ~5x both ways at once, from a baseline that was itself a pipeline figure
6.4x below the encoder. Cross-check against an independent measurement;
report the interval, not just the point; measure at the depth the system uses
(recall at the reranker's 40, not at 10).

## 6. Before you publish a result

- [ ] Ran on the deployed flags **and** env, stated in the write-up
- [ ] The engine named by reading the deployed wrapper's vega.json (`python3 -I deploy/vega/retired_backends.py --engine [WRAPPER]`), never from a note or a message. On 2026-11-07 a measurement ran on the retired louise-sycl-f16-llama-cpp-16acc89 while ea2417d91dcc was deployed (approved-encoders.md, "Retiring an engine after a swap")
- [ ] The vendor's deterministic mode on, and bit-exactness measured (invariant 12)
- [ ] Used the existing harness, or said why not
- [ ] Inputs are real production shapes, not synthetic stand-ins
- [ ] One job on the machine; nothing else contending — the node paused and every other pass (a calibration, a CPU reference, a build, a test run, a download) stopped or finished first, and the write-up says so (§10)
- [ ] Warm answers only: the model loaded and warmed up before the clock starts, pinned for the run, and any answer that paid a load counted and left out of the time (§10)
- [ ] Free space checked before and after
- [ ] Artefacts on a host path, and cleaned up — no container left running
- [ ] Numbers labelled measured / modelled / published
- [ ] A difference CLASSIFIED: wrong (a bug — finite but unrelated, a NaN, a value outside its definition) or arithmetic order (valid last bits): only the first is reported upstream; the second is controlled, never filed (approved-encoders.md "Bugs against arithmetic order")
- [ ] Written where it belongs
- [ ] A PILOT read before the whole run: the first 3 items of every category (§12)

## 7. Added 2026-10-18 (the AMD peer)

- **The vendor's deterministic mode is the first setting, not a tuning note**
  (CLAUDE.md invariant 12). The table had been in approved-encoders.md since
  August and was missed twice in one day.
- **`gpu_layers: 0` on a GPU build is not a CPU run.** llama.cpp still sends
  batched matmuls to the card; a CPU twin needs `no_op_offload:true` (and
  the device hidden). A GPU-vs-CPU cosine taken without it was invalid.
- **"Listed by the driver" is not "computing on the card."** amd-smi over
  WSL's /dev/dxg lists every process with a GPU context; the device is read
  from what the load did to VRAM (app/vega/dxg.py).
- **An offline count is not the live engine.** HF tokenizers cut 622 of 622
  over-long inputs exactly; LocalAI's llama.cpp refused 3 of them. Measure
  through the engine that will run.
- **A monitor's default view can lie.** Task Manager's GPU graphs show 3D;
  WSL compute lands on "Compute 0".

## 8. Added 2026-10-30 (the wikidata build)

- **Read a container's CPU from its cgroup (`cpu.stat` `usage_usec`), not
  from a sum over its processes.** A process that exits inside the window
  takes its CPU out of the second sample. With a pool replacing its
  children every few seconds, `/proc` deltas read 135 % and then −1866 %,
  while the cgroup read 982 %. `tools/sched_measure.sh` now reads the cgroup.
- **`ps`/`docker top` %CPU is a lifetime average.** The worker's "37 %"
  was its average since boot, not the window's. Use deltas: the cgroup
  for the whole container, `/proc/<pid>/stat` for one long-lived process.
- **The worker log's batch lines were throttled samples until #78.** A
  run's lines summed to 604 of its 2,000 books. Each line now carries
  the totals of the batches it stands for.

## 9. Added 2026-11-02 (gutenberg's CPU reference)

- **`docker pause` of the WORKER or the WEB for longer than its dead-man's
  switch ends it at the unpause** (app/format/deadman.py, 2026-11-24; exit 142,
  restarted by its policy): the switch's clock is the wall's. The worker's
  is 600 s, the web's 120 s. To free them for longer, `louise node pause`
  (the mode) or a stop; or `LOUISE_DEADMAN_S=0` for the time.
- **`docker pause` is not lossless for a VeGa client.** A request in flight
  comes back after the pause, but VeGa keeps a receipt for a limited time.
  A pause longer than that leaves the answer with no receipt, so it is not
  taken (`ReceiptDeferred: … expired`). The CPU reference lost 352 answers
  that way after a 5 h pause; the pass is now journalled
  (near-exact-runs.md §2).
  - To free a CPU for minutes, pause.
  - For hours, stop the pass: SIGTERM finishes its unit, and the next start
    resumes.
- **A supervisor restarts the image it captured.** After a deploy, a pass
  under `supervise-pass.sh` that restarts runs the OLD image until it is
  stopped and started again on the new one.
- **An armed step waits on a FILE MARKER its producer creates, never on a
  log grep.** On 2026-11-02 three armed steps fired early because a grep for
  a step's last line matched an older line of the same kind (`harrier:
  done$` matched "prof-harrier: done"; `end$` matched a stopped pass's end):
  - the approved old-data deletion ran at 18:13 instead of after the
    pipeline steps;
  - two BEFORE/AFTER rows (before-rows3d, lever3e) measured the wrong
    window and are invalid.
  The producing step writes its marker (as EVAL-OVER and NEMO-DONE do), and
  the armed step tests that file. A row whose trigger matched a stale line is
  rerun, never reported.
- **A model loaded before an in-place backend rebuild keeps its old
  process.** `/models/reload` does not stop it (localai-bugs B8 is the same
  family). Unload each one (`/backend/shutdown`) before the rebuild, and
  check that the first gate after it names a NEW engine and run. A repeated
  id means the gate ran on the old process.

## 10. Added 2026-11-03 (the chat model check) — a general rule

(The contest's results, and how to read its table: [chat-contest.md](chat-contest.md).)

The operator, 2026-11-03: "For your chat benchmark suspend all the parasite
tasks to test an unloaded system", "consider only warm model answers", and
"note it as a general benchmarking rule, this is not the first time it
happens".

- **An unloaded system.** Before a timed benchmark:
  - the node is paused (`node pause`; its mode restored after);
  - every other pass is finished or stopped: a calibration, a CPU reference,
    a records build, a deploy's test run, a download;
  - the write-up names what was stopped.

  Qwen3-8B's first row (prefill 180–190 tok/s, gen 20–23) ran beside
  wikidata's calibrate CPU lane (8 threads) and wikipedia's fts, and was
  discarded.
- **Warm answers only.** A request that loads its model pays the load in
  its time:
  - a time to the first token after `backend/shutdown` is load plus
    prefill, not a prefill rate;
  - the first Ask answer of a run carries the load of the chat model.

  So the model is loaded and warmed up with one throwaway request before
  the clock starts, and pinned for the run (app/engines/model_pins.py), so that
  nothing evicts it between answers. An answer during which its backend
  was (re)loaded is counted and left out of the time. The backend can be
  missing before the answer, or have another pid after it
  (`model_load.backend_pid`). tools/measure/chat_eval.py does this: the
  `warm` field, and the `cold (not timed)` column.
- **Fresh loads are for reproducibility, not for speed.** The "same bytes
  over three fresh loads" check reloads on purpose. Its answers are compared
  for bytes, and the speed is read from warm answers after each load.

## 11. Added 2026-11-03 — what is validated: an embedder, not a chat model

The operator, 2026-11-03: "Skip the cpu tolerance, it makes sense to
validate a new embedder, not a chat model. Fucking up embedding is BAD, we
assume that a chat model works, unless we patched llama.cpp ourselves to run
it and we must be confident."

- **An embedder is validated in full before any vector is written**:
  - the CPU reference and the tolerance (`hold embedder cpu-reference`,
    `hold embedder calibrate`);
  - the gate's reproducibility (invariant 12);
  - parity with the reference implementation.

  A wrong vector is stored, shared and searched; it is never recalled.
- **A chat model is assumed to work** when it runs on an engine as
  published. It gets no CPU tolerance and no same-bytes-over-fresh-loads
  check. What is measured is what decides the choice:
  - it loads on the card, and fits beside the embedders and the reranker;
  - no thinking text reaches the content;
  - warm speed (§10);
  - the task's own scores (tools/measure/chat_eval.py).
- **The exception is our patch.** When we patched llama.cpp ourselves to
  run a model, that model is checked until we are confident of the patch:
  - the same answer as the unpatched or reference runtime;
  - no garbage;
  - the same bytes where the engine promises them.

  P1–P5 on our engine are for embedding and T5; none of them was made to
  run a chat model.

## 12. Added 2026-11-03 — a pilot before every whole run

The operator, 2026-11-03: "Check the first 3 question/answer per test
category one by one before launching a whole test that may produce
garbage."

That day showed why. A whole run produced:
- a model whose answers were raw tool calls, in 17 of 20 questions;
- a checker that was ~2–5 % precise;
- rewrites that slowed every search 3×.

Each was visible in the first few answers.

- **Every whole run starts with a pilot:** the first 3 items of every
  category (for chat_eval, every language), run on exactly the settings
  of the whole run.
- **The pilot is read one item at a time:** the question, the answer, the
  sources it cites, the flags and the time. It is a reading, not a
  score.
- **The whole run starts only after the reading,** recorded with who read
  it and what they found. chat_eval enforces this:
  - `run --pilot 3` writes `runs/<name>/pilot-<tag>.md`;
  - `pilot-ok --name --tag --by --note` records the reading;
  - `run` without a recorded reading refuses.

  The pilot's answers are kept, and the whole run resumes after them
  (RULE 1).
- **A defect in the pilot is fixed before the whole run**, never "noted
  for the results".

## 13. Added 2026-11-06 — a measurement of a search is of every leg

The chat contest's recorded searches: 314 of 320 were text only. The node
was paused, and its worker had been restarted by each deploy. The worker
re-checks a run's kept statement only while the node's mode embeds
(app/node/worker.py, the search settle), so every search said "Searched on its
text only" and the vector leg waited. Every model was measured on the text
leg. Nobody read the sources block's last line, though it said so in every
answer.

- **A search that withheld a leg or its reranker is never recorded.**
  chat_eval's `SearchCache` raises `SearchWithheld`. The run stops at that
  question, with no row written and exit 3, and resumes there.
- **A file that holds such a search is refused whole:** record a new one.
- **Each `run` and `wire` settles the vector leg in its own process
  first.** It makes the worker's own check, `run_check.embed_allowed`, for
  the collections it searches, and says what it settled.
- **A whole run runs its pilot's code.** `settings.json` keeps the digest of
  app/ask/ (`ask_code`), and a resume on other code is refused. That day,
  four pilots answered at 13:38 and their whole runs at 18:19, on another
  image.
- **The general rule:** the pilot's reading includes what the tool said
  about itself, the sources block's own warnings first.
- **An API key on LocalAI stops chat_eval** (2026-11-06, 23:00). A key
  saved in LocalAI's Settings page at 21:56 made it answer 401 to every
  call without one, and Louise sends none. The settle said "NOT settled",
  the wire stopped with exit 3, and no pilot ran. Live Ask, reranking and
  translation failed the same way. Before a night's runs, check that
  `curl -s -o /dev/null -w '%{http_code}' <server>/v1/models` answers 200.

## 14. Added 2026-12-20 — two windows are compared by what they carried

The night the layout landed, the pair on the card read 16.4 chunks a second
over 24 minutes of the afternoon before and 11.9 after the deploy, 9.8 over
the first hour: "27 % down". Three hours went into it. The tree before the
landing, the same pair, the same evening: 13.3 over 76 minutes, 6.8 in one
24-minute slice of it, 6.4 to 24.6 by ten minutes (München's windows,
docs/notes/architecture-layout.md §11, "The number"). Nothing had regressed.

- **Chunks a second is not a unit across documents.** A chunk is one line
  of a recital or a page of prose; one book held gutenberg's four streams
  for thirty-five minutes. Compare by the characters sent: `--bench` prints
  characters a second, a chunk, and per request-second held (since
  2026-12-20; a record written before has none, and the row says so).
- **Per request-second held is the figure for a shared card.** The corpus
  gate had its 4 requests in service and as many waiting through both
  windows: each collection's rate was the other's documents. A row with
  another collection on the card is "not a setting's measurement", as the
  bench has always printed; §6's "one job on the machine" says the same.
- **The baseline is the tree before, on the same day.** The afternoon's
  window was two deploys old and had the files' concurrency at 1 for its
  first eight minutes. Ask first which windows the tree before the change
  ran in; if there is none, there is no comparison yet.
- **A past window's lines outlive the container.** `docker logs` starts at
  the deploy; `db.log_event` also writes every line into the manifest's
  `events` (the collection's stages) and the node's (the `sched` lines:
  gate, keep, parse pool), the last 5,000 rows of each. The gate's
  cumulative "admitted … served" of two lines gives the encoder's seconds a
  request for the time between them.
- **Read where the queue stands before reading the code.** Four in service
  and four waiting at the gate says the app is not the limit, and that was
  in the first `sched` line.
- **Tokens are the unit, and the node reads them where the server states
  them (2026-12-20; operator: chunks a second "is highly misleading because
  the chunk is not a unit that has the same size across the collections").**
  An embeddings answer's `usage.prompt_tokens` (Ollama: `prompt_eval_count`)
  is counted where the answer is read, kept per server, model and collection,
  and written each second into the card record under its gate. LocalAI
  v5.2.0 drops the backend's count in its HTTP layer; its own fix (#13671,
  in v5.3.0) is server patch 0022 of `server-usage.series`, live on the node
  since 2026-12-20. An answer of a server or a backend that states none is
  "untold", and the lines say so.
  - **Unknown is never zero.** A window's tokens a second is given only
    where every answer of it stated its tokens; otherwise the row says how
    many texts did, and gives tokens a text and per request-second over
    those. Characters stay beside them.
  - **The whole node, and by how many collections embed.**
    `schedule-report --throughput` gives the node's tokens a second over a
    window and sorts its minutes by the number of collections embedding in
    them. Read a level against the swing of its own minutes (the tenth and
    the ninetieth): a difference between two levels smaller than that is
    not one. A level's minutes are those with work waiting all through, no
    query and every answer stating its tokens; the rest are counted as left
    out, never averaged in.
  - **What a token count does not remove.** A token of one encoder is not
    the work of a token of another: the whole node's line names its
    encoders, and two windows on different mixes of them are not compared.
    Long texts run fewer tokens a second than short ones on the same card
    (a request is padded to its longest text, and attention grows faster
    than length): read tokens a text beside the rate.
  - **Not in the record:** what another process embeds (an operator's pass,
    a question's query in the web process). The record is the worker's.

## 15. Added 2026-12-21 — a production rate is compared with the same feed alone

The operator, verbatim: "About the stand alone embedding speed test vs the
real embedding scenario, the only comparison that makes sense is one with
EUR-Lex same embedding: 1. Run the real embedding, recording what has been
processed 2. Run the stand alone embedding of the very same feed. This
applies to any collection when an embedding performance improvement has to
be investigated."

The night before, the raw engine ran wikidata's 2,000 chunks at 13,588–
13,874 tokens a second and production read ~10,400 on other collections'
texts. Tokens a second is not one number across texts (§14: the cost of a
token grows with its text's length), so the two said nothing about the
production path.

- **Record the feed live.** `louise dev feed-record <collection> --minutes N`
  (app/engines/feed_record.py) writes every request the collection's embed
  stream sends, as sent — the body byte for byte, the untagged texts, the
  lane, the send time, the seconds to its answer, the tokens it stated — in
  a capped file, by its own thread. It starts within one rollover (~2 min).
- **Replay the same feed alone.** With the node paused (one job on the
  machine, §6): `python -m tools.measure.feed_replay FEED.jsonl` sends the
  same requests in the same order on as many lanes, through the same door
  (VeGa's wrapper), and prints both rates in tokens (characters where the
  answers stated none), production's share of the replay, and per lane the
  encoder's seconds against the seconds between an answer and the next
  send. `--raw URL --model M` replays the untagged texts straight to the
  engine: the wrapper's share against the app's.
- **A feed with holes is not the same feed.** The recorder never makes a
  request wait: a full queue drops a line and counts it in the last line;
  the replay refuses such a feed unless `--allow-holes`.
- **Any collection, any improvement.** A change to the embedding path is
  measured as its feed before and after, each against its own replay, never
  against a benchmark on other texts.

**One replay is not a baseline (2026-12-23, München's runs).** gutenberg-
nemo, recorded 02:43–03:13Z with no walk: production 13,058 tok/s, its
replay 15,430 (share 0.846), the card 41–43 % busy in production and 50 %
in the replay. Then the first 400 requests of the same feed, replayed twice
back to back with the node paused: 12,746 tok/s alone (the first after the
pause, below its own production rate of 13,166) and 16,717 tok/s with a
`GET /system` every 1.9 s beside it. The spread between two replays of the
same requests (~27 %) is wider than the gap being chased (15 %), and the
first run after a pause pays a warm-up. So: discard the first replay after a
pause (or warm with a few hundred requests first), and alternate the two
conditions at least three times each before reading a difference. What these
runs did show, above the noise: a corpus walk beside the stream costs far
more than anything else seen (EUR-Lex at 60 % of its replay during the
19:35Z walk, against 85 % for gutenberg-nemo with none; the walks are monthly
since 3d9058d), and `/system` polling does not slow the stream. LocalAI's
host thread waits on the card most of the time (perf: >¾ in yield, clock and
syscall paths; ggml/llama's own host work 3–4 %, IPC 0.84–1.01 whatever its
SMT sibling does). The card is NOT half busy alone: that figure was DRM
fdinfo, which reads half on this card (scheduling-log.md 2026-11-01, the
saturation test: xe's PMU 90.4–92.1 % where fdinfo read 45–46 %). On the PMU
the replay keeps the card ~96–100 % busy, and production ~82–86 %
(fdinfo 41–43 %). The levers left are more work per busy second within one
process (`n_ubatch`, `parallel`, texts per decode against the bytes), one
setting at a time. Card busy is read on the PMU (`/busy`, perf
`xe_0000_03_00.0`), never on fdinfo (corrected 2026-12-23).

**Two processes of one engine: +2.2 %, because the card was already full (2026-12-23,
sweep item 3, the operator's word; München, 16:56–17:38Z).**

The setup:
- The node was paused throughout. The feed was gutenberg-nemo's first 400
  requests: 6,400 texts, 4,805,197 tokens.
- `feed_replay` ffe4f500, 4 lanes, through the recorded door, 0 failed.
- The second process was a second LocalAI id on the same YAML, its name line
  the only difference. Before any replay it measured bit-exact
  (`vega_repro_check`: 528/528 over 2,112 vectors) and byte-identical to the
  first on the 16 fingerprint texts.
- Two warm-ups were discarded, then A1 B1 A2 B2 A3 B3, with the copy loaded
  and idle during A.

| | tok/s (three runs) | card busy: PMU, by fdinfo ×2 (fdinfo as read, 30 s bins) | VRAM |
|---|---|---|---|
| A, one process | 16,824 / 16,759 / 16,828 | ~96–100 % (48–50 %, the one pid) | 4,278 MiB |
| B, two processes, the same 4 lanes split | 17,183 / 17,195 / 17,212 | ~96–100 % (48–50 %, 24–25 % each) | 4,278 + 4,278 MiB |

B's slowest run beats A's fastest, so the difference is real, but it is
2.2 %. The card's busy time did not move because there was none left: on
the PMU one process already keeps it ~96–100 % busy, and a second splits
the same engine time. (First written from fdinfo as "the card's idle half";
fdinfo reads half on this card, so there was no idle half. The PMU was not
sampled in this sweep: the ×2 is scheduling-log's 2026-11-01 ratio, not a
reading.) Two processes are not adopted: 4.2 GiB more VRAM for 2 %. What is
left is more work per busy second within one process, one setting at a
time on the same feed.

Production of the same feed for reference: 13,166 tok/s, encoder busy share
0.945. The replays run about 28 % above it, with the node paused. Of the gap,
about 14 points are the card busy less often (~82–86 % on the PMU against
~96–100 %), 5 of them Louise's own gaps between requests (14–22 s per lane),
and about 9 points less work per busy second, not yet explained.

Files on the node: /root/measure/twoproc/.
